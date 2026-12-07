"""The local pipeline runner: idempotent stages, dead-letter, run manifests (AC-11.5.4).

This is the contract AWS Step Functions must later implement: a stage is a pure function
from one item to one output; the runner owns skipping, failure isolation, and the manifest.
Clock and run-id generation are injected, so runs are reproducible in tests.

Idempotency: the output key of an item is derived from its fingerprint (stage, stage
version, declared config keys, item id, input hash). A re-run finds the output present and
writes nothing. A failed item has no output, so a re-run retries it. A failing item is
dead-lettered and never fails the stage; a failing object store does fail the run: the
runner then makes a best-effort attempt to write a manifest with status ``aborted`` (the
outcomes so far and the error class only), logs it if that write fails too, and re-raises
the original error. Nothing is recorded as success that did not happen.

Memory: items are consumed one at a time and their payloads dropped after hashing and
processing; only the item ids and the small per-item outcomes are kept, bounded by
``max_items``. Duplicate ids and the cap are refused before any write when ``items`` is a
``Sequence``. A one-shot iterator cannot be checked in advance, so a duplicate or the
(max_items+1)th item is detected when it arrives: earlier items were already processed
(harmless, outputs are idempotent) and the run ends with an ``aborted`` manifest.

Precondition: one writer per stage at a time (see ``kras.runner.objectstore``).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.runner.deadletter import dead_letter_for, write_dead_letter
from kras.runner.manifest import (
    ItemOutcome,
    ItemStatus,
    build_manifest,
    config_fingerprint,
    input_fingerprint,
    item_fingerprint,
)
from kras.runner.objectstore import (
    ObjectConflict,
    ObjectStore,
    manifest_key,
    output_key,
    safe_name,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_ITEMS = 100_000


class RunConflict(Exception):
    """The run's own records collide with existing objects: the run id was already used
    (its manifest exists), or a dead-letter or manifest key holds different bytes. The
    run is refused or stopped; nothing existing is replaced. Use a fresh run id."""


class RunLimitExceeded(ValueError):
    """A run has more items than ``max_items`` (one manifest per run must stay bounded)."""


@dataclass(frozen=True)
class Item:
    """One unit of input: a stable id and its content."""

    item_id: str
    data: bytes


@dataclass(frozen=True)
class Stage:
    """A named, versioned transformation of one item into one output.

    Bump ``version`` when the code changes behaviour; list in ``config_keys`` every config
    key whose value changes the output (only those invalidate earlier outputs).
    """

    name: str
    version: str
    process: Callable[[Item], bytes]
    config_keys: Sequence[str] = field(default_factory=tuple)


@dataclass(frozen=True)
class RunResult:
    run_id: str
    manifest_key: str
    manifest: dict[str, Any]
    outcomes: tuple[ItemOutcome, ...]

    def count(self, status: ItemStatus) -> int:
        return sum(o.status == status for o in self.outcomes)


class PipelineRunner:
    """Runs stages against an object store under one active config."""

    def __init__(
        self,
        store: ObjectStore,
        cfg: LoadedConfig,
        *,
        clock: Callable[[], datetime],
        new_run_id: Callable[[], str],
        max_items: int = DEFAULT_MAX_ITEMS,
    ) -> None:
        """``max_items``: most items one run may process (one manifest lists them all);
        a larger input is refused with ``RunLimitExceeded``."""
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        self._max_items = max_items
        self._store = store
        self._cfg = cfg
        self._clock = clock
        self._new_run_id = new_run_id

    # traces: AC-11.5.4, AC-11.1.2
    def run_stage(self, stage: Stage, items: Iterable[Item]) -> RunResult:
        """Run ``stage`` over ``items`` and write the run manifest (also for a no-op re-run
        or when items failed).

        Refused before any write: ``RunConflict`` when the run id was already used,
        ``ValueError`` on a duplicate item id and ``RunLimitExceeded`` above ``max_items``
        (the last two up front only for a ``Sequence``; see the module docstring). When
        the store (or the input iterator) fails part-way, a best-effort ``aborted``
        manifest is written and the original error is re-raised. ``RunConflict`` is also
        raised when a dead-letter or manifest key already holds different bytes."""
        safe_name(stage.name, "stage")
        safe_name(stage.version, "stage version")
        if isinstance(items, Sequence):
            if len(items) > self._max_items:
                raise RunLimitExceeded(
                    f"{len(items)} items exceed max_items={self._max_items}"
                )
            if len({i.item_id for i in items}) != len(items):
                raise ValueError("duplicate item ids in one run")
        run_id = safe_name(self._new_run_id(), "run id")
        key = manifest_key(stage.name, run_id)
        if self._store.exists(key):
            raise RunConflict(
                f"run id {run_id!r} was already used for stage {stage.name!r}"
            )
        started = self._clock()
        config = config_fingerprint(self._cfg, stage.config_keys)
        outcomes: list[ItemOutcome] = []
        try:
            seen: set[str] = set()
            for item in items:
                if len(outcomes) >= self._max_items:
                    raise RunLimitExceeded(
                        f"more than max_items={self._max_items} items"
                    )
                if item.item_id in seen:
                    raise ValueError("duplicate item ids in one run")
                seen.add(item.item_id)
                digest = hashlib.sha256(item.data).hexdigest()
                outcomes.append(self._run_item(stage, item, digest, config, run_id))
        except Exception as exc:
            self._write_aborted(
                stage,
                run_id=run_id,
                key=key,
                started=started,
                config=config,
                outcomes=outcomes,
                exc=exc,
            )
            raise
        manifest = self._manifest(
            stage,
            run_id=run_id,
            started=started,
            config=config,
            outcomes=outcomes,
            aborted_error_class=None,
        )
        try:
            self._store.put_if_absent(key, canonical_bytes(manifest))
        except ObjectConflict as conflict:
            raise RunConflict(
                f"manifest {key} already exists with different content"
            ) from conflict
        logger.info("run %s stage %s: %s", run_id, stage.name, manifest["counts"])
        return RunResult(run_id, key, manifest, tuple(outcomes))

    def _manifest(
        self,
        stage: Stage,
        *,
        run_id: str,
        started: datetime,
        config: dict[str, str],
        outcomes: Sequence[ItemOutcome],
        aborted_error_class: str | None,
    ) -> dict[str, Any]:
        return build_manifest(
            cfg=self._cfg,
            run_id=run_id,
            stage=stage.name,
            stage_version=stage.version,
            config=config,
            fingerprint=input_fingerprint(
                stage=stage.name,
                stage_version=stage.version,
                config=config,
                items={o.item_id: o.input_sha256 for o in outcomes},
            ),
            started_at=started,
            finished_at=self._clock(),
            outcomes=outcomes,
            aborted_error_class=aborted_error_class,
        )

    def _write_aborted(
        self,
        stage: Stage,
        *,
        run_id: str,
        key: str,
        started: datetime,
        config: dict[str, str],
        outcomes: Sequence[ItemOutcome],
        exc: Exception,
    ) -> None:
        """Best effort: record the aborted run. A failure here is logged, never raised, so the
        caller's ``raise`` still delivers the original error. No message or item content."""
        error_class = type(exc).__name__
        try:
            manifest = self._manifest(
                stage,
                run_id=run_id,
                started=started,
                config=config,
                outcomes=outcomes,
                aborted_error_class=error_class,
            )
            self._store.put_if_absent(key, canonical_bytes(manifest))
        except Exception as write_exc:
            logger.error(
                "run %s stage %s aborted (%s); the aborted manifest could not be written (%s)",
                run_id,
                stage.name,
                error_class,
                type(write_exc).__name__,
            )
            return
        logger.error("run %s stage %s aborted (%s)", run_id, stage.name, error_class)

    def _run_item(
        self,
        stage: Stage,
        item: Item,
        input_sha256: str,
        config: dict[str, str],
        run_id: str,
    ) -> ItemOutcome:
        fp = item_fingerprint(
            stage=stage.name,
            stage_version=stage.version,
            config=config,
            item_id=item.item_id,
            input_sha256=input_sha256,
        )
        key = output_key(stage.name, stage.version, fp)
        if self._store.exists(key):  # HEAD: a finished output is never downloaded
            return ItemOutcome(item.item_id, input_sha256, "skipped", output_key=key)
        try:
            # The item boundary: any error in stage code is the item's failure, not the stage's.
            output = stage.process(item)
            if not isinstance(output, bytes):
                raise TypeError(
                    f"stage output must be bytes, got {type(output).__name__}"
                )
        except Exception as exc:
            return self._fail(stage, item, input_sha256, run_id, exc)
        try:
            self._store.put_if_absent(key, output)
        except (
            ObjectConflict
        ) as exc:  # different bytes under a fingerprint key: item failure
            return self._fail(stage, item, input_sha256, run_id, exc)
        # ObjectStoreError is infrastructure and propagates: the run fails, nothing is hidden.
        return ItemOutcome(item.item_id, input_sha256, "processed", output_key=key)

    def _fail(
        self,
        stage: Stage,
        item: Item,
        input_sha256: str,
        run_id: str,
        exc: Exception,
    ) -> ItemOutcome:
        letter = dead_letter_for(
            exc,
            item_id=item.item_id,
            stage=stage.name,
            timestamp=self._clock(),
            run_id=run_id,
            input_sha256=input_sha256,
        )
        try:
            dl_key = write_dead_letter(self._store, letter)
        except ObjectConflict as conflict:
            # Only a reused run id with different content can collide here.
            raise RunConflict(
                f"dead-letter record for item {item.item_id!r} already exists with "
                f"different content (run {run_id}); use a fresh run id"
            ) from conflict
        logger.warning(
            "run %s stage %s: item failed (%s)", run_id, stage.name, letter.error_class
        )
        return ItemOutcome(item.item_id, input_sha256, "failed", deadletter_key=dl_key)

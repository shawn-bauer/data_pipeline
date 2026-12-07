"""Run manifests and input fingerprints (AC-11.5.4, AC-11.1.2).

Every run writes one manifest, stamped through ``stamp_record`` with the active config
(version, section versions, VCS), so the object store itself says which configuration a
run used. Hashing is canonical JSON from ``kras.config.canonical``. A run cut short by an
infrastructure failure gets a best-effort manifest with status ``aborted``, the outcomes so
far and the error class (never the message or item content).

Scale: a manifest is one JSON object listing every item, so it is bounded by the runner's
per-run item cap (``PipelineRunner(max_items=...)``). Corpus-scale runs need chunked
manifests (one manifest per chunk of items plus an index); that is not built here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from kras.config.canonical import sha256_version
from kras.config.stamp import stamp_record
from kras.config.types import LoadedConfig

SCHEMA_VERSION = 1
ItemStatus = Literal["processed", "skipped", "failed"]
RunStatus = Literal["ok", "partial", "failed", "aborted"]


@dataclass(frozen=True)
class ItemOutcome:
    """What happened to one item in a run."""

    item_id: str
    input_sha256: str
    status: ItemStatus
    output_key: str | None = None
    deadletter_key: str | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "input_sha256": self.input_sha256,
            "status": self.status,
            "output_key": self.output_key,
            "deadletter_key": self.deadletter_key,
        }


def config_fingerprint(cfg: LoadedConfig, keys: Sequence[str]) -> dict[str, str]:
    """Version of each config key a stage declares it depends on (``{}`` for none)."""
    return {k: cfg.key_version(k) for k in sorted(set(keys))}


# traces: AC-11.5.4
def item_fingerprint(
    *,
    stage: str,
    stage_version: str,
    config: Mapping[str, str],
    item_id: str,
    input_sha256: str,
) -> str:
    """Identity of one unit of work: same stage, stage version, declared config and input
    give the same fingerprint, so the output key repeats and the item is skipped."""
    return sha256_version(
        {
            "stage": stage,
            "stage_version": stage_version,
            "config": dict(config),
            "item_id": item_id,
            "input_sha256": input_sha256,
        }
    )


# traces: AC-11.5.4
def input_fingerprint(
    *,
    stage: str,
    stage_version: str,
    config: Mapping[str, str],
    items: Mapping[str, str],
) -> str:
    """Identity of a whole stage input (``items``: item id -> input sha256), order-free."""
    return sha256_version(
        {
            "stage": stage,
            "stage_version": stage_version,
            "config": dict(config),
            "items": [[i, items[i]] for i in sorted(items)],
        }
    )


# traces: AC-11.5.4, AC-11.1.2
def build_manifest(
    *,
    cfg: LoadedConfig,
    run_id: str,
    stage: str,
    stage_version: str,
    config: Mapping[str, str],
    fingerprint: str,
    started_at: datetime,
    finished_at: datetime,
    outcomes: Sequence[ItemOutcome],
    aborted_error_class: str | None = None,
) -> dict[str, Any]:
    """The stamped run manifest (a plain JSON-able dict).

    ``aborted_error_class`` marks a run cut short by an infrastructure failure: status
    ``aborted`` and an ``error_class`` field (the class name only) are then added."""
    counts = {s: sum(o.status == s for o in outcomes) for s in _STATUSES}
    failed, total = counts["failed"], len(outcomes)
    status: RunStatus = (
        "aborted"
        if aborted_error_class is not None
        else "ok"
        if failed == 0
        else "failed"
        if failed == total
        else "partial"
    )
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "stage": stage,
        "stage_version": stage_version,
        "status": status,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "input_fingerprint": fingerprint,
        "config_keys": dict(config),
        "counts": {"total": total, **counts},
        "items": [o.to_record() for o in sorted(outcomes, key=lambda o: o.item_id)],
    }
    if aborted_error_class is not None:
        record["error_class"] = aborted_error_class
    return stamp_record(record, cfg)


_STATUSES: tuple[ItemStatus, ...] = ("processed", "skipped", "failed")

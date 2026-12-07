"""AC-11.5.4: every run writes a manifest; refused and aborted runs are explicit failures."""

from __future__ import annotations

import gc
import json
import logging
import weakref
from collections.abc import Iterator

import pytest

from kras.config.types import LoadedConfig
from kras.runner import (
    InMemoryObjectStore,
    Item,
    ObjectStoreError,
    PipelineRunner,
    RunConflict,
    RunLimitExceeded,
    Stage,
)
from kras.runner.deadletter import dead_letter_for
from kras.runner.objectstore import PutResult, deadletter_key, manifest_key
from tests.unit.runner.conftest import START, TickClock, run_ids

pytestmark = pytest.mark.unit

SECRET_TEXT = b"patient-secret-content"


class FlakyStore(InMemoryObjectStore):
    """Fails writes to keys containing any of ``fail_on`` (a store outage part-way)."""

    def __init__(self, *fail_on: str) -> None:
        super().__init__()
        self.fail_on = fail_on

    def put_if_absent(self, key: str, data: bytes) -> PutResult:
        if any(f in key for f in self.fail_on):
            raise ObjectStoreError("store down")
        return super().put_if_absent(key, data)


class CountingStore(InMemoryObjectStore):
    def __init__(self) -> None:
        super().__init__()
        self.gets = 0
        self.heads = 0

    def get(self, key: str) -> bytes | None:
        self.gets += 1
        return super().get(key)

    def exists(self, key: str) -> bool:
        self.heads += 1
        return super().exists(key)


def _outcome_key(store: InMemoryObjectStore, data: bytes) -> str:
    return next(k for k in store.objects if store.objects[k] == data)


def _runner(store: InMemoryObjectStore, cfg: LoadedConfig, **kw: int) -> PipelineRunner:
    return PipelineRunner(store, cfg, clock=TickClock(), new_run_id=run_ids(), **kw)


# --- finding 1: aborted manifest ------------------------------------------------------


def _fail_on_second_output(store: FlakyStore) -> FlakyStore:
    # Item "a" output lands; item "b" output write fails.
    real = store.put_if_absent
    n = {"outputs": 0}

    def put(key: str, data: bytes) -> PutResult:
        if key.startswith("outputs/"):
            n["outputs"] += 1
            if n["outputs"] == 2:
                raise ObjectStoreError("store down")
        return real(key, data)

    store.put_if_absent = put  # type: ignore[method-assign]
    return store


def test_store_failure_writes_an_aborted_manifest_and_reraises(
    cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    store = _fail_on_second_output(FlakyStore())
    items = [Item("a", SECRET_TEXT), Item("b", b"beta"), Item("c", b"gamma")]
    with pytest.raises(ObjectStoreError, match="store down"):
        _runner(store, cfg).run_stage(stage, items)
    raw = store.objects[manifest_key("parse", "run-001")]
    manifest = json.loads(raw)
    assert manifest["status"] == "aborted"
    assert manifest["error_class"] == "ObjectStoreError"
    assert [i["item_id"] for i in manifest["items"]] == ["a"]
    assert manifest["counts"] == {
        "total": 1,
        "processed": 1,
        "skipped": 0,
        "failed": 0,
    }
    assert manifest["config_version"] == cfg.version  # still stamped
    assert b"store down" not in raw and SECRET_TEXT not in raw  # class only, no content


def test_aborted_manifest_write_failing_too_reraises_the_original(
    cfg: LoadedConfig, stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.5.4
    store = FlakyStore("outputs/", "manifests/")  # everything fails, manifest included
    with caplog.at_level(logging.ERROR), pytest.raises(ObjectStoreError, match="down"):
        _runner(store, cfg).run_stage(stage, [Item("a", b"x")])
    assert not any(k.startswith("manifests/") for k in store.objects)
    assert "could not be written" in caplog.text and "ObjectStoreError" in caplog.text


def test_non_infrastructure_error_in_the_loop_also_aborts_visibly(
    cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()

    def broken() -> Iterator[Item]:
        yield Item("a", b"1")
        raise OSError("input vanished")

    with pytest.raises(OSError, match="vanished"):
        _runner(store, cfg).run_stage(stage, broken())
    manifest = json.loads(store.objects[manifest_key("parse", "run-001")])
    assert (manifest["status"], manifest["error_class"]) == ("aborted", "OSError")


# --- finding 2: reused run id, conflicts ----------------------------------------------


def test_reused_run_id_is_refused_before_any_write(
    cfg: LoadedConfig, stage: Stage, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()
    r = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=lambda: "run-const")
    r.run_stage(stage, items)
    before = dict(store.objects)
    with pytest.raises(RunConflict, match="already used"):
        r.run_stage(stage, [*items, Item("d", b"new")])
    assert store.objects == before  # nothing written, nothing replaced


def test_dead_letter_conflict_is_a_run_conflict(cfg: LoadedConfig) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()
    store.objects[deadletter_key("parse", "run-001", "bad")] = b"stale different bytes"

    def failing(item: Item) -> bytes:
        raise ValueError("nope")

    with pytest.raises(RunConflict, match="dead-letter"):
        _runner(store, cfg).run_stage(Stage("parse", "1", failing), [Item("bad", b"x")])


def test_manifest_conflict_is_a_run_conflict(cfg: LoadedConfig, stage: Stage) -> None:
    # traces: AC-11.5.4
    class Racy(InMemoryObjectStore):
        def exists(self, key: str) -> bool:
            return False  # the manifest appears after the up-front check

    store = Racy()
    store.objects[manifest_key("parse", "run-001")] = b"someone else's manifest"
    with pytest.raises(RunConflict, match="manifest"):
        _runner(store, cfg).run_stage(stage, [Item("a", b"x")])
    assert store.objects[manifest_key("parse", "run-001")] == b"someone else's manifest"


# --- finding 3: streaming and the cap -------------------------------------------------


def test_item_payloads_are_not_retained_during_or_after_the_run(
    cfg: LoadedConfig,
) -> None:
    # traces: AC-11.5.4
    refs: list[weakref.ref[Item]] = []
    seen_alive: list[int] = []

    def source() -> Iterator[Item]:
        for i in range(5):
            item = Item(f"i{i}", b"x" * 1000 + bytes([i]))
            refs.append(weakref.ref(item))
            yield item
            del item

    def process(item: Item) -> bytes:
        gc.collect()
        seen_alive.append(sum(r() is not None for r in refs))
        return item.data[-1:]

    _runner(InMemoryObjectStore(), cfg).run_stage(
        Stage("parse", "1", process), source()
    )
    assert seen_alive == [1] * 5  # only the current item is alive at any time
    gc.collect()
    assert all(r() is None for r in refs)


def test_sequence_over_the_cap_is_refused_before_any_write(
    cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()
    items = [Item(f"i{n}", b"x") for n in range(4)]
    with pytest.raises(RunLimitExceeded, match="max_items=3"):
        _runner(store, cfg, max_items=3).run_stage(stage, items)
    assert store.objects == {}
    assert (
        _runner(store, cfg, max_items=4).run_stage(stage, items).count("processed") == 4
    )


def test_iterator_over_the_cap_aborts_with_a_manifest(
    cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()
    stream = (Item(f"i{n}", b"x") for n in range(5))
    with pytest.raises(RunLimitExceeded):
        _runner(store, cfg, max_items=2).run_stage(stage, stream)
    manifest = json.loads(store.objects[manifest_key("parse", "run-001")])
    assert manifest["status"] == "aborted" and manifest["counts"]["total"] == 2
    assert manifest["error_class"] == "RunLimitExceeded"


def test_duplicate_in_a_one_shot_iterator_aborts_with_a_manifest(
    cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    store = InMemoryObjectStore()
    stream = iter([Item("a", b"1"), Item("a", b"2")])
    with pytest.raises(ValueError, match="duplicate"):
        _runner(store, cfg).run_stage(stage, stream)
    manifest = json.loads(store.objects[manifest_key("parse", "run-001")])
    assert manifest["status"] == "aborted" and manifest["counts"]["total"] == 1


def test_max_items_must_be_positive(cfg: LoadedConfig) -> None:
    # traces: AC-11.5.4
    with pytest.raises(ValueError, match="max_items"):
        _runner(InMemoryObjectStore(), cfg, max_items=0)


# --- finding 4: HEAD for the skip check -----------------------------------------------


def test_rerun_checks_existence_without_downloading_outputs(
    cfg: LoadedConfig, stage: Stage, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    store = CountingStore()
    r = _runner(store, cfg)
    r.run_stage(stage, items)
    store.gets = store.heads = 0
    assert r.run_stage(stage, items).count("skipped") == 3
    assert store.gets == 0
    assert store.heads == 3 + 1  # one per item plus the run-id check


# --- finding 11: str(exc) guard -------------------------------------------------------


class _BadStr(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no str for you")


def test_exception_whose_str_raises_is_dead_lettered_by_class_name() -> None:
    # traces: AC-11.5.4
    letter = dead_letter_for(
        _BadStr(),
        item_id="a",
        stage="parse",
        timestamp=START,
        run_id="r",
        input_sha256="0" * 64,
    )
    assert (letter.error_class, letter.message) == ("_BadStr", "_BadStr")

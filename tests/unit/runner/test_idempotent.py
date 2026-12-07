"""AC-11.5.4: a stage is an idempotent unit."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.runner import (
    InMemoryObjectStore,
    Item,
    ObjectStoreError,
    PipelineRunner,
    Stage,
)
from kras.runner.objectstore import PutResult
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import edit, load
from tests.unit.runner.conftest import TickClock, non_manifest_keys, run_ids, upper

pytestmark = pytest.mark.unit


def test_rerun_with_same_inputs_writes_no_new_outputs(
    runner: PipelineRunner,
    store: InMemoryObjectStore,
    stage: Stage,
    items: list[Item],
) -> None:
    # traces: AC-11.5.4
    first = runner.run_stage(stage, items)
    assert first.count("processed") == 3
    before = {k: store.objects[k] for k in non_manifest_keys(store)}
    assert len(before) == 3

    second = runner.run_stage(stage, items)
    assert second.count("skipped") == 3 and second.count("processed") == 0
    assert {k: store.objects[k] for k in non_manifest_keys(store)} == before
    # The no-op run still writes its own manifest, under its own run id.
    assert second.manifest_key != first.manifest_key
    assert second.manifest_key in store.objects
    assert second.manifest["input_fingerprint"] == first.manifest["input_fingerprint"]


def test_rerun_does_not_call_the_stage_for_finished_items(
    runner: PipelineRunner, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    calls: list[str] = []

    def spy(item: Item) -> bytes:
        calls.append(item.item_id)
        return item.data

    stage = Stage("parse", "1", spy)
    runner.run_stage(stage, items)
    runner.run_stage(stage, items)
    assert calls == ["a", "b", "c"]


def test_changed_input_reprocesses_only_that_item(
    runner: PipelineRunner,
    store: InMemoryObjectStore,
    stage: Stage,
    items: list[Item],
) -> None:
    # traces: AC-11.5.4
    runner.run_stage(stage, items)
    changed = [items[0], Item("b", b"BETA-2"), items[2], Item("d", b"new")]
    result = runner.run_stage(stage, changed)
    status = {o.item_id: o.status for o in result.outcomes}
    assert status == {
        "a": "skipped",
        "b": "processed",
        "c": "skipped",
        "d": "processed",
    }
    # The old output of "b" is kept (never overwritten); the new one sits beside it.
    assert len(non_manifest_keys(store)) == 3 + 2


def test_new_stage_version_reprocesses_everything(
    runner: PipelineRunner, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    runner.run_stage(Stage("parse", "1", upper), items)
    result = runner.run_stage(Stage("parse", "2", upper), items)
    assert result.count("processed") == 3


def test_order_of_items_does_not_change_the_fingerprint(
    runner: PipelineRunner, stage: Stage, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    a = runner.run_stage(stage, items)
    b = runner.run_stage(stage, list(reversed(items)))
    assert a.manifest["input_fingerprint"] == b.manifest["input_fingerprint"]
    assert b.count("skipped") == 3


def test_declared_config_key_change_reprocesses_but_unrelated_does_not(
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    items: list[Item],
    other_config: Path,
) -> None:
    # traces: AC-11.5.4
    root = other_config
    key = "operations.full_reindex_chunk_fraction"
    stage = Stage("parse", "1", upper, config_keys=(key,))
    r1 = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=run_ids())
    assert r1.run_stage(stage, items).count("processed") == 3

    # Unrelated key changes: a different config version, same declared key version.
    edit(
        root,
        "operations.toml",
        "full_reextraction_min_interval_months = 3",
        "full_reextraction_min_interval_months = 4",
    )
    cfg2 = load(FakeWorld(), root)
    assert cfg2.version != cfg.version
    r2 = PipelineRunner(store, cfg2, clock=TickClock(), new_run_id=lambda: "run-x2")
    res2 = r2.run_stage(stage, items)
    assert res2.count("skipped") == 3
    assert (
        res2.manifest["config_version"] == cfg2.version
    )  # stamped with the active config

    # The declared key changes: everything is reprocessed.
    edit(
        root,
        "operations.toml",
        'full_reindex_chunk_fraction = "0.20"',
        'full_reindex_chunk_fraction = "0.30"',
    )
    cfg3 = load(FakeWorld(), root)
    r3 = PipelineRunner(store, cfg3, clock=TickClock(), new_run_id=lambda: "run-x3")
    assert r3.run_stage(stage, items).count("processed") == 3


def test_empty_input_still_writes_a_manifest(
    runner: PipelineRunner, store: InMemoryObjectStore, stage: Stage
) -> None:
    # traces: AC-11.5.4
    result = runner.run_stage(stage, [])
    assert result.manifest["counts"] == {
        "total": 0,
        "processed": 0,
        "skipped": 0,
        "failed": 0,
    }
    assert result.manifest["status"] == "ok"
    assert result.manifest_key in store.objects


def test_duplicate_item_ids_are_refused_before_any_write(
    runner: PipelineRunner, store: InMemoryObjectStore, stage: Stage
) -> None:
    # traces: AC-11.5.4
    with pytest.raises(ValueError, match="duplicate"):
        runner.run_stage(stage, [Item("a", b"1"), Item("a", b"2")])
    assert store.objects == {}


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "a b", "é"])
def test_unsafe_stage_names_are_refused(
    runner: PipelineRunner, bad: str, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    with pytest.raises(ValueError, match="stage"):
        runner.run_stage(Stage(bad, "1", upper), items)


def test_unsafe_run_id_is_refused(
    store: InMemoryObjectStore, cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.5.4
    r = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=lambda: "../evil")
    with pytest.raises(ValueError, match="run id"):
        r.run_stage(stage, [])


class DownStore(InMemoryObjectStore):
    def put_if_absent(self, key: str, data: bytes) -> PutResult:
        raise ObjectStoreError("store down")


def test_store_failure_fails_the_run_instead_of_dead_lettering(
    cfg: LoadedConfig, stage: Stage, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    r = PipelineRunner(DownStore(), cfg, clock=TickClock(), new_run_id=run_ids())
    with pytest.raises(ObjectStoreError):
        r.run_stage(stage, items)

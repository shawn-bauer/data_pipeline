"""AC-11.1.2 (OC-1): the run manifest in the object store carries the config version."""

from __future__ import annotations

import json

import pytest

from kras.config.stamp import STAMP_KEYS
from kras.config.types import LoadedConfig
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from kras.runner.manifest import ItemOutcome, build_manifest
from tests.unit.runner.conftest import START, TickClock

pytestmark = pytest.mark.unit


def test_stored_manifest_is_stamped_with_the_active_config(
    runner: PipelineRunner,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    stage: Stage,
    items: list[Item],
) -> None:
    # traces: AC-11.1.2
    result = runner.run_stage(stage, items)
    stored = json.loads(store.objects[result.manifest_key])
    assert stored["config_version"] == cfg.version
    assert stored["config_sections"] == dict(cfg.section_versions)
    assert stored["config_vcs"] == cfg.vcs.to_record()
    assert stored == json.loads(json.dumps(result.manifest))


def test_failed_and_noop_runs_are_stamped_too(
    runner: PipelineRunner, store: InMemoryObjectStore, cfg: LoadedConfig, stage: Stage
) -> None:
    # traces: AC-11.1.2
    def boom(item: Item) -> bytes:
        raise ValueError("no")

    runs = [
        runner.run_stage(Stage("p", "1", boom), [Item("a", b"1")]),
        runner.run_stage(stage, []),
        runner.run_stage(stage, [Item("a", b"1")]),
        runner.run_stage(stage, [Item("a", b"1")]),
    ]
    for r in runs:
        stored = json.loads(store.objects[r.manifest_key])
        assert stored["config_version"] == cfg.version
        assert all(k in stored for k in STAMP_KEYS)


def test_manifest_content_and_layout(
    runner: PipelineRunner, store: InMemoryObjectStore, stage: Stage, items: list[Item]
) -> None:
    # traces: AC-11.5.4
    result = runner.run_stage(stage, items)
    assert result.manifest_key == "manifests/parse/run-001.json"
    m = result.manifest
    assert (
        m["run_id"] == "run-001" and m["stage"] == "parse" and m["stage_version"] == "1"
    )
    assert m["counts"] == {"total": 3, "processed": 3, "skipped": 0, "failed": 0}
    assert [i["item_id"] for i in m["items"]] == ["a", "b", "c"]
    assert m["started_at"] < m["finished_at"]
    assert m["input_fingerprint"].startswith("sha256:")
    for item in m["items"]:
        assert item["output_key"].startswith("outputs/parse/1/")
        assert item["output_key"] in store.objects


def test_stamp_clash_is_refused(cfg: LoadedConfig) -> None:
    # traces: AC-11.1.2
    # build_manifest never accepts a pre-stamped record: stamp_record refuses clashes.
    from kras.config.stamp import stamp_record

    with pytest.raises(ValueError, match="stamp key"):
        stamp_record({"config_version": "old"}, cfg)


def test_manifest_with_no_items_and_outcome_record(cfg: LoadedConfig) -> None:
    # traces: AC-11.5.4
    clock = TickClock()
    m = build_manifest(
        cfg=cfg,
        run_id="r",
        stage="s",
        stage_version="1",
        config={},
        fingerprint="sha256:00",
        started_at=START,
        finished_at=clock(),
        outcomes=[ItemOutcome("x", "h", "skipped", output_key="k")],
    )
    assert m["items"][0] == {
        "item_id": "x",
        "input_sha256": "h",
        "status": "skipped",
        "output_key": "k",
        "deadletter_key": None,
    }

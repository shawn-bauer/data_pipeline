"""AC-11.5.4: failed items go to the dead-letter folder with a reason; one bad item does not
fail the stage."""

from __future__ import annotations

import json

import pytest

from kras.config.types import LoadedConfig
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from kras.runner.deadletter import MAX_MESSAGE_CHARS
from kras.runner.objectstore import deadletter_key
from tests.unit.runner.conftest import START, TickClock, run_ids

pytestmark = pytest.mark.unit


def picky(item: Item) -> bytes:
    if item.data == b"bad":
        raise ValueError("cannot parse bad")
    return item.data


def test_bad_item_is_dead_lettered_and_the_rest_succeed(
    runner: PipelineRunner, store: InMemoryObjectStore
) -> None:
    # traces: AC-11.5.4
    result = runner.run_stage(
        Stage("parse", "1", picky),
        [Item("ok1", b"x"), Item("p/1", b"bad"), Item("ok2", b"y")],
    )
    assert {o.item_id: o.status for o in result.outcomes} == {
        "ok1": "processed",
        "p/1": "failed",
        "ok2": "processed",
    }
    assert result.manifest["status"] == "partial"
    key = deadletter_key("parse", result.run_id, "p/1")
    letter = json.loads(store.objects[key])
    assert letter["item_id"] == "p/1"
    assert letter["stage"] == "parse"
    assert letter["error_class"] == "ValueError"
    assert letter["message"] == "cannot parse bad"
    assert letter["run_id"] == result.run_id
    assert letter["timestamp"].startswith("2026-12-06T09:00:")  # injected clock
    assert letter["timestamp"] >= START.isoformat()
    failed = next(o for o in result.outcomes if o.status == "failed")
    assert failed.deadletter_key == key and failed.output_key is None
    assert key.startswith("deadletter/parse/run-001/")


def test_all_items_failing_still_writes_a_failed_manifest(
    runner: PipelineRunner, store: InMemoryObjectStore
) -> None:
    # traces: AC-11.5.4
    result = runner.run_stage(Stage("parse", "1", picky), [Item("a", b"bad")])
    assert result.manifest["status"] == "failed"
    assert result.manifest["counts"]["failed"] == 1
    assert result.manifest_key in store.objects


def test_failed_item_is_retried_on_the_next_run(
    store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    # traces: AC-11.5.4
    state = {"fail": True}

    def flaky(item: Item) -> bytes:
        if state["fail"]:
            raise TimeoutError("throttled")
        return item.data

    r = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=run_ids())
    stage = Stage("embed", "1", flaky)
    assert r.run_stage(stage, [Item("a", b"1")]).count("failed") == 1
    state["fail"] = False
    second = r.run_stage(stage, [Item("a", b"1")])
    assert second.count("processed") == 1
    assert len([k for k in store.objects if k.startswith("deadletter/")]) == 1


def test_long_message_is_truncated(
    runner: PipelineRunner, store: InMemoryObjectStore
) -> None:
    # traces: AC-11.5.4
    def boom(item: Item) -> bytes:
        raise RuntimeError("x" * 10_000)

    result = runner.run_stage(Stage("parse", "1", boom), [Item("a", b"1")])
    letter = json.loads(store.objects[deadletter_key("parse", result.run_id, "a")])
    assert len(letter["message"]) < MAX_MESSAGE_CHARS + 50
    assert letter["message"].endswith("[truncated]")


def test_non_bytes_output_is_an_item_failure(
    runner: PipelineRunner, store: InMemoryObjectStore
) -> None:
    # traces: AC-11.5.4
    stage = Stage("parse", "1", lambda item: "text")  # type: ignore[arg-type,return-value]
    result = runner.run_stage(stage, [Item("a", b"1")])
    assert result.count("failed") == 1
    letter = json.loads(store.objects[deadletter_key("parse", result.run_id, "a")])
    assert letter["error_class"] == "TypeError"


def test_unicode_item_id_is_dead_lettered(
    runner: PipelineRunner, store: InMemoryObjectStore
) -> None:
    # traces: AC-11.5.4
    result = runner.run_stage(Stage("parse", "1", picky), [Item("文献-é", b"bad")])
    letter = json.loads(store.objects[deadletter_key("parse", result.run_id, "文献-é")])
    assert letter["item_id"] == "文献-é"


def test_conflicting_existing_output_is_an_item_failure(
    runner: PipelineRunner, store: InMemoryObjectStore, stage: Stage
) -> None:
    # traces: AC-11.5.4
    first = runner.run_stage(stage, [Item("a", b"1")])
    out_key = first.outcomes[0].output_key
    assert out_key is not None
    # Simulate a store that lost the object between the existence check and the write.
    original_exists = store.exists
    calls = {"n": 0}

    def exists(key: str) -> bool:
        if key == out_key and calls["n"] == 0:
            calls["n"] += 1
            return False
        return original_exists(key)

    store.objects[out_key] = b"tampered"
    store.exists = exists  # type: ignore[method-assign]
    second = runner.run_stage(stage, [Item("a", b"1")])
    assert second.count("failed") == 1
    assert store.objects[out_key] == b"tampered"  # never overwritten
    dl = [k for k in store.objects if k.startswith("deadletter/")]
    assert json.loads(store.objects[dl[0]])["error_class"] == "ObjectConflict"

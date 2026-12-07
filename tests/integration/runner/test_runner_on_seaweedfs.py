"""The pipeline runner against the real SeaweedFS of the WU4 stack (unique project, removed on
teardown): idempotent re-run, dead-letter, stamped manifest and the never-overwrite rule."""

from __future__ import annotations

import json

import pytest

from kras.config.types import LoadedConfig
from kras.runner import (
    Item,
    ObjectConflict,
    ObjectStoreError,
    PipelineRunner,
    RunConflict,
    S3ObjectStore,
    Stage,
)
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load
from tests.integration.conftest import Stack
from tests.unit.runner.conftest import TickClock, run_ids

pytestmark = pytest.mark.integration


def _store(stack: Stack, secret: str | None = None) -> S3ObjectStore:
    return S3ObjectStore(
        f"http://127.0.0.1:{stack.ports['objectstore']}",
        "kras-it-runner",
        stack.env["OBJECTSTORE_ACCESS_KEY"],
        secret or stack.env["OBJECTSTORE_SECRET_KEY"],
    )


def parse(item: Item) -> bytes:
    if item.data == b"bad":
        raise ValueError("cannot parse bad")
    return item.data.upper()


# traces: AC-11.5.4, AC-11.1.2
def test_runner_on_real_object_store(stack: Stack) -> None:
    store = _store(stack)
    store.ensure_bucket()
    cfg: LoadedConfig = load(FakeWorld(), REAL_CONFIG)
    runner = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=run_ids())
    stage = Stage("parse", "1", parse)
    items = [Item("a", b"alpha"), Item("b", b"bad"), Item("c", "gamma é".encode())]

    first = runner.run_stage(stage, items)
    assert (first.count("processed"), first.count("failed")) == (2, 1)
    outputs = store.list_keys("outputs/parse/1/")
    assert len(outputs) == 2
    assert {store.get(k) for k in outputs} == {
        b"ALPHA",
        b"GAMMA " + "é".encode(),  # bytes.upper() leaves non-ASCII bytes alone
    }

    stored = json.loads(store.get(first.manifest_key) or b"")
    assert stored["config_version"] == cfg.version  # AC-11.1.2 end to end
    failed = next(o for o in first.outcomes if o.status == "failed")
    letter = json.loads(store.get(failed.deadletter_key or "") or b"")
    assert letter["error_class"] == "ValueError" and letter["run_id"] == first.run_id

    # Re-run with the good items only: no new outputs, a new manifest.
    second = runner.run_stage(stage, [items[0], items[2]])
    assert second.count("skipped") == 2
    assert store.list_keys("outputs/parse/1/") == outputs
    assert len(store.list_keys("manifests/parse/")) == 2

    # An existing object is never replaced with different bytes.
    with pytest.raises(ObjectConflict):
        store.put_if_absent(outputs[0], b"tampered")
    assert store.put_if_absent(outputs[0], store.get(outputs[0]) or b"") == "exists"

    # A reused run id is refused before any write.
    reuse = PipelineRunner(store, cfg, clock=TickClock(), new_run_id=lambda: "run-001")
    with pytest.raises(RunConflict):
        reuse.run_stage(stage, items)


def test_if_none_match_on_an_existing_key(stack: Stack) -> None:
    # traces: AC-11.5.4
    store = _store(stack)
    store.ensure_bucket()
    key = "outputs/ifnonematch/1/probe"
    assert store.put_if_absent(key, b"first") == "created"
    assert store.exists(key) and not store.exists(key + "-none")
    status, _ = (
        store._request(  # the raw conditional PUT, below the client's own checks
            "PUT",
            f"/kras-it-runner/{key}",
            body=b"second",
            extra={"If-None-Match": "*"},
        )
    )
    # The pinned SeaweedFS enforces the precondition; put_if_absent relies on this.
    assert status == 412
    assert store.get(key) == b"first"


def test_wrong_secret_is_refused(stack: Stack) -> None:
    # traces: AC-11.4.4
    with pytest.raises(ObjectStoreError, match="403"):
        _store(stack, secret="x" * 40).get("outputs/none")

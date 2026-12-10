"""Bronze objects and fetch records: bytes as received, metadata, idempotency (Step 1 Bronze).

Traces: ``AC-10.1.15`` where a test is about the fetch record that feeds the source snapshot,
``AC-11.5.4`` where it is about runner behaviour (idempotence, failed items to the dead-letter
folder with a reason). Tests of checksums, names and constructor validation carry no trace: no
acceptance criterion names them."""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import (
    IntegrityError,
    SourceFile,
    bronze_key,
    describe_file,
    meta_key,
    read_fetch_records,
    read_md5_sidecar,
)
from kras.connectors.pubmed import PubmedConnector, build_pubmed_snapshot
from kras.connectors.pubtator import PubtatorConnector
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, RunResult
from tests.support.source_files import (
    SOURCES,
    LocalSandbox,
    StepClock,
    stage_file,
    stage_pubmed,
    stage_pubtator,
)


def bronze_run(
    conn: PubmedConnector,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    items: list[Item],
    run_id: str,
) -> RunResult:
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: run_id)
    return runner.run_stage(conn.bronze_stage(), items)


def pubmed(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox, **kw: object
) -> PubmedConnector:
    return PubmedConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        sandbox=sandbox,
        **kw,  # type: ignore[arg-type]
    )


# traces: AC-10.1.15
def test_bronze_object_is_the_file_as_received_with_a_complete_fetch_record(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    original = (raw_dir / "pubmed" / name).read_bytes()
    conn = pubmed(raw_dir, store, sandbox)
    f = conn.describe(name, "baseline")
    result = bronze_run(conn, store, cfg, [f.to_item()], "run-b1")
    sha = hashlib.sha256(original).hexdigest()
    assert store.objects[bronze_key("pubmed", sha)] == original  # byte for byte
    record = json.loads(store.objects[meta_key("pubmed", sha, name)])
    assert record == {
        "schema_version": 1,
        "source": "pubmed",
        "file_name": "pubmed26n0001.xml.gz",
        "kind": "baseline",
        "sha256": sha,
        "size_bytes": len(original),
        "md5": None,
        "retrieved_at": record["retrieved_at"],
        "license_tag": "pubmed-abstract",
        "release": None,
        "identifiers": {"pubmed_year": 2026, "file_number": 1},
        "storage": "object",
        "bronze_key": f"bronze/pubmed/{sha}.dat",
        "raw_path": "pubmed/pubmed26n0001.xml.gz",
    }
    assert record["retrieved_at"].startswith("2026-12-08T09:00:")  # the injected clock
    # the stage output is the same record
    out = result.outcomes[0].output_key
    assert out is not None
    assert store.objects[out] == store.objects[meta_key("pubmed", sha, name)]


# traces: AC-11.5.4
def test_rerunning_bronze_writes_nothing_and_keeps_the_first_retrieval_date(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir)
    conn = pubmed(raw_dir, store, sandbox)
    items = [
        conn.describe(n, "baseline" if n < "pubmed26n0003" else "update").to_item()
        for n in names
    ]
    first = bronze_run(conn, store, cfg, items, "run-b1")
    snapshot = dict(store.objects)
    second = bronze_run(conn, store, cfg, items, "run-b2")
    assert [o.status for o in second.outcomes] == ["skipped"] * 3
    assert [o.status for o in first.outcomes] == ["processed"] * 3
    after = {k: v for k, v in store.objects.items() if not k.startswith("manifests/")}
    before = {k: v for k, v in snapshot.items() if not k.startswith("manifests/")}
    assert after == before


# traces: AC-10.1.15
def test_a_new_stage_version_does_not_rewrite_the_first_retrieval_record(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    conn = pubmed(raw_dir, store, sandbox)
    item = conn.describe(name, "baseline").to_item()
    bronze_run(conn, store, cfg, [item], "run-b1")
    (record_before,) = read_fetch_records(store, "pubmed")
    later = PubmedConnector(
        raw_dir=raw_dir,
        store=store,
        clock=lambda: StepClock()().replace(year=2030),
        run_id="run-002",
    )
    later_stage = dataclasses.replace(
        later.bronze_stage(), version="2"
    )  # re-runs the item
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b2")
    result = runner.run_stage(later_stage, [item])
    assert result.outcomes[0].status == "processed"
    (record_after,) = read_fetch_records(store, "pubmed")
    assert record_after == record_before and record_after["retrieved_at"].startswith(
        "2026-"
    )


# traces: AC-10.1.15
def test_two_names_with_identical_bytes_each_keep_their_own_fetch_record(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    """A renamed or duplicate-bytes file is one Bronze object but two fetch records, so the
    snapshot sees every file name (no spurious gap in the update numbering)."""
    n1, _n2, n3 = stage_pubmed(raw_dir, (1, 2, 3))
    n2 = "pubmed26n0002.xml.gz"
    original = (raw_dir / "pubmed" / n1).read_bytes()
    stage_file(raw_dir, "pubmed", n2, original)  # same bytes as file 1, other name
    conn = pubmed(raw_dir, store, sandbox)
    files = [
        conn.describe(n1, "baseline"),
        conn.describe(n2, "baseline"),
        conn.describe(n3, "update"),
    ]
    result = bronze_run(conn, store, cfg, [f.to_item() for f in files], "run-b1")
    assert [o.status for o in result.outcomes] == ["processed"] * 3
    records = read_fetch_records(store, "pubmed")
    assert [r["file_name"] for r in records] == [n1, n2, n3]
    assert records[0]["sha256"] == records[1]["sha256"]
    # one content-addressed object per distinct byte string
    assert len([k for k in store.objects if k.endswith(".dat")]) == 2
    # each stage output names its own file
    outputs = [json.loads(store.objects[o.output_key or ""]) for o in result.outcomes]
    assert [o["file_name"] for o in outputs] == [n1, n2, n3]
    snap = build_pubmed_snapshot(records, parsed=[n1, n2, n3])
    assert (snap.baseline_files, snap.update_files) == (2, 1)
    # a re-run is still a no-op
    again = bronze_run(conn, store, cfg, [f.to_item() for f in files], "run-b2")
    assert [o.status for o in again.outcomes] == ["skipped"] * 3


# traces: AC-11.5.4
def test_a_file_changed_after_it_was_described_is_not_stored(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    conn = pubmed(raw_dir, store, sandbox)
    item = conn.describe(name, "baseline").to_item()
    path = raw_dir / "pubmed" / name
    path.write_bytes(path.read_bytes() + b"tampered")
    result = bronze_run(conn, store, cfg, [item], "run-b1")
    assert result.outcomes[0].status == "failed"
    letter = json.loads(store.objects[result.outcomes[0].deadletter_key or ""])
    assert letter["error_class"] == "IntegrityError"
    assert not [k for k in store.objects if k.startswith("bronze/")]


# traces: AC-10.1.15
def test_a_file_above_the_object_size_rule_stays_on_the_share_with_its_checksum(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    name = stage_pubtator(raw_dir)
    conn = PubtatorConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        max_object_bytes=10,
    )
    f = conn.describe(name, "bulk", release="2026-11")
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b1")
    result = runner.run_stage(conn.bronze_stage(), [f.to_item()])
    record = json.loads(store.objects[result.outcomes[0].output_key or ""])
    assert record["storage"] == "share" and record["bronze_key"] is None
    assert record["sha256"] == f.sha256 and record["raw_path"] == "pubtator/" + name
    assert not [k for k in store.objects if k.endswith(".dat")]


# traces: AC-11.5.4
def test_a_big_file_that_changed_is_refused_too(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    name = stage_pubtator(raw_dir)
    conn = PubtatorConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        max_object_bytes=10,
    )
    item = conn.describe(name, "bulk", release="2026-11").to_item()
    (raw_dir / "pubtator" / name).write_bytes(b"other bytes")
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b1")
    assert runner.run_stage(conn.bronze_stage(), [item]).outcomes[0].status == "failed"


# --- checksums -----------------------------------------------------------------------------------


def test_md5_from_a_sidecar_file_is_verified_and_recorded(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    path = raw_dir / "pubmed" / name
    md5 = hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()
    (raw_dir / "pubmed" / (name + ".md5")).write_text(
        f"MD5({name})= {md5}\n", encoding="ascii"
    )
    f = pubmed(raw_dir, store, sandbox).describe(name, "baseline")
    assert f.md5 == md5


def test_md5_mismatch_is_an_integrity_error(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    (raw_dir / "pubmed" / (name + ".md5")).write_text(
        f"MD5({name})= {'0' * 32}\n", encoding="ascii"
    )
    with pytest.raises(IntegrityError, match="md5"):
        pubmed(raw_dir, store, sandbox).describe(name, "baseline")
    with pytest.raises(IntegrityError, match="md5"):
        describe_file(raw_dir, "pubmed", name, "baseline", md5="f" * 32)
    with pytest.raises(ValueError, match="md5 must be"):
        describe_file(raw_dir, "pubmed", name, "baseline", md5="xyz")


@pytest.mark.parametrize(
    "md5", ["0" * 33, "x" + "0" * 32, "0" * 32 + "x", "0" * 31], ids=repr
)
def test_a_malformed_md5_is_refused_by_describe_file(raw_dir: Path, md5: str) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    with pytest.raises(ValueError, match="md5 must be"):
        describe_file(raw_dir, "pubmed", name, "baseline", md5=md5)


def test_a_sidecar_without_a_digest_is_an_error(tmp_path: Path) -> None:
    bad = tmp_path / "x.md5"
    bad.write_text("nothing here", encoding="ascii")
    with pytest.raises(IntegrityError, match="no md5"):
        read_md5_sidecar(bad)


# --- paths and names ------------------------------------------------------------------------------


def test_describe_refuses_unknown_kinds_unsafe_names_symlinks_and_missing_files(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox, tmp_path: Path
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    conn = pubmed(raw_dir, store, sandbox)
    with pytest.raises(ValueError, match="kind"):
        conn.describe(name, "bulk")
    with pytest.raises(ValueError, match="file name"):
        conn.describe("../outside.xml.gz", "baseline")
    with pytest.raises(FileNotFoundError):
        conn.describe("pubmed26n0009.xml.gz", "update")
    outside = stage_file(tmp_path, "elsewhere", "pubmed26n0007.xml.gz", b"x")
    (raw_dir / "pubmed" / "pubmed26n0007.xml.gz").symlink_to(outside)
    with pytest.raises(FileNotFoundError):  # a symlink off the share is not followed
        conn.describe("pubmed26n0007.xml.gz", "update")


# traces: AC-11.5.4
def test_a_descriptor_for_another_source_is_refused_by_the_stage(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_pubtator(raw_dir)
    other = PubtatorConnector(
        raw_dir=raw_dir, store=store, clock=StepClock(), run_id="run-001"
    )
    item = other.describe(name, "bulk", release="2026-11").to_item()
    conn = pubmed(raw_dir, store, sandbox)
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b1")
    assert runner.run_stage(conn.bronze_stage(), [item]).outcomes[0].status == "failed"


def test_descriptor_round_trips_and_validates_hex() -> None:
    f = SourceFile(
        "pubmed", "pubmed26n0001.xml.gz", "baseline", "a" * 64, 3, "b" * 32, None
    )
    assert SourceFile.from_item(f.to_item()) == f
    with pytest.raises(ValueError, match="sha256"):
        bronze_key("pubmed", "nothex")
    with pytest.raises(ValueError, match="sha256"):
        meta_key("pubmed", "nothex", "x.xml.gz")
    with pytest.raises(ValueError, match="file name"):
        meta_key("pubmed", "a" * 64, "../x")


# traces: AC-11.5.4
def test_a_parse_stage_without_a_sandbox_fails_the_item_not_the_run(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    (name,) = stage_pubmed(raw_dir, (1,))
    conn = PubmedConnector(
        raw_dir=raw_dir, store=store, clock=StepClock(), run_id="run-001"
    )
    item = conn.describe(name, "baseline").to_item()
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-p1")
    assert (
        runner.run_stage(conn.parse_files_stage(), [item]).outcomes[0].status
        == "failed"
    )


def test_constructor_validation(raw_dir: Path, store: InMemoryObjectStore) -> None:
    with pytest.raises(ValueError, match="max_object_bytes"):
        PubmedConnector(
            raw_dir=raw_dir,
            store=store,
            clock=StepClock(),
            run_id="r",
            max_object_bytes=0,
        )
    with pytest.raises(ValueError, match="run id"):
        PubmedConnector(
            raw_dir=raw_dir, store=store, clock=StepClock(), run_id="../bad"
        )


# traces: AC-11.5.4
def test_a_file_rewritten_between_bronze_and_parsing_fails_the_item_with_no_output(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    """The bytes the parser read are not the bytes Bronze recorded: the item fails with an
    IntegrityError and no parse output is written. The replacement is a valid PubMed file, so
    only the checksum comparison can catch it."""
    (name,) = stage_pubmed(raw_dir, (1,))
    conn = pubmed(raw_dir, store, sandbox)
    item = conn.describe(name, "baseline").to_item()
    other = (SOURCES / "pubmed" / "pubmed26n0002.xml").read_bytes()
    (raw_dir / "pubmed" / name).write_bytes(gzip.compress(other, mtime=0))
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-p1")
    result = runner.run_stage(conn.parse_files_stage(), [item])
    (outcome,) = result.outcomes
    assert outcome.status == "failed" and outcome.output_key is None
    letter = json.loads(store.objects[outcome.deadletter_key or ""])
    assert letter["error_class"] == IntegrityError.__name__
    assert "changed between Bronze and parsing" in letter["message"]
    assert sandbox.calls == [item.item_id]  # the parser ran; its output was dropped
    assert not [k for k in store.objects if k.startswith("quarantine/")]


# traces: AC-10.1.15
@pytest.mark.parametrize(("delta", "storage"), [(0, "object"), (-1, "share")])
def test_the_object_size_rule_is_inclusive_at_exactly_the_limit(
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    delta: int,
    storage: str,
) -> None:
    name = stage_pubtator(raw_dir)
    size = (raw_dir / "pubtator" / name).stat().st_size
    conn = PubtatorConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        max_object_bytes=size + delta,
    )
    f = conn.describe(name, "bulk", release="2026-11")
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b1")
    result = runner.run_stage(conn.bronze_stage(), [f.to_item()])
    record = json.loads(store.objects[result.outcomes[0].output_key or ""])
    assert record["storage"] == storage

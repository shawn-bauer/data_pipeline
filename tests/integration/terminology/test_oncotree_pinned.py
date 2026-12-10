"""The OncoTree load through ``PipelineRunner``: Bronze, release identity, pinned reads (WU23).

Everything runs on the synthetic fixtures with the in-process sandbox and an in-memory object
store; only the last test needs the Postgres stack.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import replace
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from kras.config.canonical import canonical_bytes
from kras.connectors.bronze import (
    IntegrityError,
    SourceFile,
    meta_key,
    outputs_as_items,
    read_fetch_records,
)
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, RunResult, Stage
from kras.sandbox.harness import SandboxResult
from kras.terminology import model, service
from kras.terminology.loader import OncotreeConnector, load_from_items
from kras.terminology.model import VersionConflict
from kras.terminology.service import (
    InMemoryTerminology,
    PostgresTerminology,
    store_vocabulary,
)
from tests.integration.terminology.conftest import TerminologyDb
from tests.support.source_files import LocalSandbox, StepClock, stage_file
from tests.support.terminology_files import (
    ONCOTREE_DIGEST,
    ONCOTREE_FILE,
    ONCOTREE_FIXTURES,
    ONCOTREE_PINS,
    build_oncotree_loads,
    real_config,
)

pytestmark = pytest.mark.integration

RAW = (ONCOTREE_FIXTURES / ONCOTREE_FILE).read_bytes()
BRONZE = "bronze/oncotree/"


class Kit:
    """One store, one connector over one raw share, a runner with fresh run ids."""

    def __init__(
        self,
        raw_dir: Path,
        store: InMemoryObjectStore | None = None,
        **kw: Any,
    ) -> None:
        self.store = store or InMemoryObjectStore()
        self.raw_dir = raw_dir
        sandbox = kw.pop("sandbox", None) or LocalSandbox(self.store)
        self.connector = OncotreeConnector(
            raw_dir=raw_dir,
            store=self.store,
            clock=StepClock(),
            run_id="run-onc",
            sandbox=sandbox,
            **kw,
        )
        self._runs = count(1)

    def item(self, data: bytes = RAW, name: str = ONCOTREE_FILE) -> Item:
        stage_file(self.raw_dir, "oncotree", name, data)
        return self.connector.describe(name, "tumor_types").to_item()

    def run(self, stage: Stage, items: list[Item]) -> RunResult:
        runner = PipelineRunner(
            self.store,
            real_config(),
            clock=StepClock(),
            new_run_id=lambda: f"run-onc-{next(self._runs):03d}",
        )
        return runner.run_stage(stage, items)

    def bronze(self, item: Item) -> RunResult:
        return self.run(self.connector.bronze_stage(), [item])

    def bronze_keys(self) -> list[str]:
        return self.store.list_keys(BRONZE)

    def load(self, item: Item) -> model.VocabularyLoad:
        result = self.run(self.connector.concepts_stage(), [item])
        assert result.count("failed") == 0, result.manifest
        return load_from_items(
            self.store, "oncotree", outputs_as_items(self.store, result)
        )

    def dead_letter(self, result: RunResult) -> dict[str, Any]:
        (outcome,) = result.outcomes
        assert outcome.status == "failed" and outcome.deadletter_key
        data = self.store.get(outcome.deadletter_key)
        assert data is not None
        return json.loads(data)  # type: ignore[no-any-return]


def reordered(seed: int = 3) -> bytes:
    nodes = json.loads(RAW)
    random.Random(seed).shuffle(nodes)
    out = json.dumps([dict(reversed(list(n.items()))) for n in nodes], indent=2)
    assert out.encode() != RAW
    return out.encode()


@pytest.fixture
def kit(tmp_path: Path) -> Kit:
    (tmp_path / "raw").mkdir()
    return Kit(tmp_path / "raw")


def test_bronze_stores_the_raw_bytes_and_a_record_with_both_hashes(kit: Kit) -> None:
    # traces: AC-0.7.2
    result = kit.bronze(kit.item())
    assert result.count("processed") == 1
    (rec,) = read_fetch_records(kit.store, "oncotree")
    assert rec["storage"] == "object" and rec["license_tag"] == "CC-BY"
    assert rec["identifiers"] == {
        "version": "2026-11-20",
        "api_identifier": "oncotree_2026_11_20",
        "canonical_sha256": ONCOTREE_DIGEST,
    }
    assert kit.store.get(rec["bronze_key"]) == RAW  # put_if_absent: bytes as received
    assert rec["sha256"] != rec["identifiers"]["canonical_sha256"]
    assert kit.bronze_keys() == sorted(
        [rec["bronze_key"], meta_key("oncotree", rec["sha256"], rec["file_name"])]
    )


def test_a_reordered_refetch_adds_no_bronze_object_and_no_record(kit: Kit) -> None:
    # traces: AC-0.7.2
    kit.bronze(kit.item())
    before = kit.bronze_keys()
    again = kit.item(reordered())  # same release, different raw bytes and sha256
    result = kit.bronze(again)
    assert result.count("failed") == 0
    assert kit.bronze_keys() == before  # no new object, no new record
    (rec,) = read_fetch_records(kit.store, "oncotree")
    (outcome,) = result.outcomes
    assert outcome.output_key is not None
    # the stage output is the stored record, byte for byte
    assert kit.store.get(outcome.output_key) == kit.store.get(
        meta_key("oncotree", rec["sha256"], rec["file_name"])
    )


def test_the_reordered_refetch_loads_like_the_original(kit: Kit) -> None:
    # traces: AC-0.7.2, AC-0.7.3, AC-11.5.1
    first = kit.item()
    kit.bronze(first)
    original = kit.load(first)
    again = kit.item(reordered())
    kit.bronze(again)
    loaded = kit.load(again)
    assert loaded.version == original.version == "2026-11-20"
    assert loaded.source_sha256 == original.source_sha256 == ONCOTREE_DIGEST
    assert loaded.bronze_key == original.bronze_key
    assert loaded.concepts == original.concepts


def test_different_content_for_the_same_release_is_a_version_conflict(
    kit: Kit,
) -> None:
    # traces: AC-0.7.2
    kit.bronze(kit.item())
    before = kit.bronze_keys()
    changed = json.loads(RAW)
    changed[0]["name"] += " (edited)"
    result = kit.bronze(kit.item(json.dumps(changed).encode()))
    assert result.count("failed") == 1
    assert kit.dead_letter(result)["error_class"] == "VersionConflict"
    assert kit.bronze_keys() == before  # no new object, no new record


def test_version_conflict_is_one_class_in_model_and_service() -> None:
    # traces: AC-0.7.2
    assert model.VersionConflict is service.VersionConflict is VersionConflict
    assert issubclass(VersionConflict, Exception)


def test_two_equivalent_records_load_from_the_earliest(kit: Kit) -> None:
    # traces: AC-0.7.2
    item = kit.item()
    kit.bronze(item)
    (first,) = read_fetch_records(kit.store, "oncotree")
    earlier = {
        **first,
        "sha256": "e" * 64,
        "retrieved_at": "2026-12-01T00:00:00+00:00",
        "bronze_key": f"{BRONZE}{'e' * 64}.dat",
    }
    kit.store.put_if_absent(
        meta_key("oncotree", "e" * 64, first["file_name"]), canonical_bytes(earlier)
    )
    loaded = kit.load(item)
    assert loaded.bronze_key == earlier["bronze_key"]  # the earliest retrieval
    assert loaded.source_sha256 == ONCOTREE_DIGEST


def test_two_records_with_different_canonical_content_fail_the_load(kit: Kit) -> None:
    # traces: AC-0.7.2
    item = kit.item()
    kit.bronze(item)
    parsed = kit.run(kit.connector.concepts_stage(), [item])
    (first,) = read_fetch_records(kit.store, "oncotree")
    other = {
        **first,
        "sha256": "d" * 64,
        "identifiers": {**first["identifiers"], "canonical_sha256": "c" * 64},
    }
    kit.store.put_if_absent(
        meta_key("oncotree", "d" * 64, first["file_name"]), canonical_bytes(other)
    )
    with pytest.raises(VersionConflict):
        load_from_items(kit.store, "oncotree", outputs_as_items(kit.store, parsed))
    # and Bronze refuses to add to the contradiction
    result = kit.bronze(kit.item(reordered()))
    assert kit.dead_letter(result)["error_class"] == "VersionConflict"


def test_a_parsed_item_that_does_not_match_its_record_is_a_version_conflict(
    kit: Kit,
) -> None:
    # traces: AC-0.7.2
    item = kit.item()
    kit.bronze(item)
    parsed = kit.run(kit.connector.concepts_stage(), [item])
    (parsed_item,) = outputs_as_items(kit.store, parsed)
    stale = Item(
        parsed_item.item_id,
        parsed_item.data.replace(ONCOTREE_DIGEST.encode(), b"f" * 64, 1),
    )
    with pytest.raises(VersionConflict):
        load_from_items(kit.store, "oncotree", [stale])


def test_load_input_problems_are_refused(kit: Kit) -> None:
    # traces: AC-0.7.3
    item = kit.item()
    kit.bronze(item)
    parsed = kit.run(kit.connector.concepts_stage(), [item])
    (good,) = outputs_as_items(kit.store, parsed)
    with pytest.raises(ValueError, match="exactly one item"):
        load_from_items(kit.store, "oncotree", [good, good])
    with pytest.raises(ValueError, match="header"):
        load_from_items(kit.store, "oncotree", [Item(good.item_id, b'{"type":"x"}\n')])
    with pytest.raises(ValueError, match="no fetch record"):
        load_from_items(
            kit.store,
            "oncotree",
            [Item("oncotree:oncotree_tumor_types_2026-01-01.json", good.data)],
        )
    with pytest.raises(ValueError, match=r"not a OncoTree tumor types"):
        load_from_items(kit.store, "oncotree", [Item("oncotree:other.json", good.data)])
    # a record whose version disagrees with the file name
    (rec,) = read_fetch_records(kit.store, "oncotree")
    bad = {
        **rec,
        "sha256": "b" * 64,
        "identifiers": {**rec["identifiers"], "version": "2026-01-01"},
    }
    kit.store.put_if_absent(
        meta_key("oncotree", "b" * 64, rec["file_name"]), canonical_bytes(bad)
    )
    with pytest.raises(ValueError, match="expected 2026-11-20"):
        load_from_items(kit.store, "oncotree", [good])


def test_a_truncated_file_is_quarantined_with_a_message_naming_the_share_file(
    kit: Kit,
) -> None:
    # traces: AC-0.7.2
    result = kit.bronze(kit.item(RAW[: len(RAW) // 2]))
    assert result.count("failed") == 1
    letter = kit.dead_letter(result)
    assert letter["error_class"] == "ParserQuarantined"
    assert f"oncotree/{ONCOTREE_FILE}" in letter["message"]
    assert "operations.raw_download_path" in letter["message"]
    assert kit.bronze_keys() == []  # nothing stored


def test_a_file_over_max_object_bytes_is_refused_without_writes(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    (tmp_path / "raw").mkdir()
    small = Kit(tmp_path / "raw", max_object_bytes=100)
    item = small.item()
    with pytest.raises(ValueError, match="over the OncoTree limit"):
        small.connector.bronze_stage().process(item)
    assert small.store.list_keys("") == []
    assert small.dead_letter(small.bronze(item))["error_class"] == "ValueError"
    assert small.bronze_keys() == []


def test_a_file_must_be_the_oncotree_kind_and_name(kit: Kit) -> None:
    # traces: AC-0.7.2
    stage_file(kit.raw_dir, "oncotree", "tumor_types.json", RAW)
    with pytest.raises(ValueError, match="file name"):
        kit.connector.describe("tumor_types.json", "tumor_types")
    stage_file(kit.raw_dir, "oncotree", "oncotree_tumor_types_2026-02-30.json", RAW)
    with pytest.raises(ValueError, match="day is out of range"):
        kit.connector.describe("oncotree_tumor_types_2026-02-30.json", "tumor_types")
    with pytest.raises(ValueError, match="kind"):
        kit.connector.describe(ONCOTREE_FILE, "other")


class StubSandbox:
    """Returns a fixed output and a chosen ``input_sha256`` (the file's own when ``None``)."""

    def __init__(self, output: bytes, input_sha256: str | None = None) -> None:
        self.output = output
        self.input_sha256 = input_sha256
        self.calls = 0

    def run(
        self,
        parser: str,
        input_path: Path,
        *,
        item_id: str,
        run_id: str,
        stage: str,
    ) -> SandboxResult:
        self.calls += 1
        sha = self.input_sha256 or hashlib.sha256(input_path.read_bytes()).hexdigest()
        return SandboxResult(item_id, self.output, None, None, 0, None, sha)


def stub_kit(tmp_path: Path, stub: StubSandbox, **kw: Any) -> Kit:
    (tmp_path / "raw").mkdir()
    return Kit(tmp_path / "raw", sandbox=stub, **kw)


def test_a_sandbox_hash_that_differs_from_the_recorded_one_is_refused(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    stub = StubSandbox(ONCOTREE_DIGEST.encode(), input_sha256="0" * 64)
    k = stub_kit(tmp_path, stub)
    item = k.item()
    with pytest.raises(IntegrityError, match="changed between Bronze and hashing"):
        k.connector.bronze_stage().process(item)
    assert stub.calls == 1
    assert k.dead_letter(k.bronze(item))["error_class"] == "IntegrityError"
    assert k.bronze_keys() == []  # nothing stored


def test_a_share_file_rewritten_after_describe_is_refused_with_nothing_stored(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    # the stub echoes the recorded sha, so only the raw recheck can notice the rewrite
    stub = StubSandbox(ONCOTREE_DIGEST.encode(), hashlib.sha256(RAW).hexdigest())
    k = stub_kit(tmp_path, stub)
    item = k.item()
    tampered = RAW[:-1] + bytes([RAW[-1] ^ 0x01])
    assert tampered != RAW and len(tampered) == len(RAW)
    (k.raw_dir / "oncotree" / ONCOTREE_FILE).write_bytes(tampered)
    with pytest.raises(IntegrityError, match="no longer matches"):
        k.connector.bronze_stage().process(item)
    letter = k.dead_letter(k.bronze(item))
    assert letter["error_class"] == "IntegrityError"
    assert "no longer matches" in letter["message"]
    assert k.bronze_keys() == []


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (b"XYZ", "not a sha256 hex string"),
        (ONCOTREE_DIGEST.upper().encode(), "not a sha256 hex string"),
        (ONCOTREE_DIGEST[:63].encode(), "not a sha256 hex string"),
        (b"\xff" + ONCOTREE_DIGEST.encode(), "not ASCII"),
    ],
)
def test_a_sandbox_output_that_is_not_a_sha256_hex_string_is_refused(
    tmp_path: Path, output: bytes, message: str
) -> None:
    # traces: AC-0.7.2
    k = stub_kit(tmp_path, StubSandbox(output))
    item = k.item()
    with pytest.raises(IntegrityError, match=message):
        k.connector.bronze_stage().process(item)
    assert k.bronze_keys() == []


def test_a_file_of_exactly_max_object_bytes_is_accepted(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    k = stub_kit(
        tmp_path, StubSandbox(ONCOTREE_DIGEST.encode()), max_object_bytes=len(RAW)
    )
    assert k.bronze(k.item()).count("processed") == 1
    below = tmp_path / "below"
    below.mkdir()
    small = Kit(below, max_object_bytes=len(RAW) - 1)
    with pytest.raises(ValueError, match="over the OncoTree limit"):
        small.connector.bronze_stage().process(small.item())


def test_a_foreign_item_does_not_belong_to_the_oncotree_connector(
    kit: Kit,
) -> None:
    # traces: AC-0.7.2
    sha = "a" * 64
    for source, kind in (("mesh", "tumor_types"), ("oncotree", "other")):
        foreign = SourceFile(source, ONCOTREE_FILE, kind, sha, 1).to_item()
        with pytest.raises(ValueError, match="does not belong"):
            kit.connector.bronze_stage().process(foreign)
    assert kit.store.list_keys("") == []


def test_a_connector_without_a_sandbox_cannot_run_bronze(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    connector = OncotreeConnector(
        raw_dir=tmp_path,
        store=InMemoryObjectStore(),
        clock=StepClock(),
        run_id="run-onc",
        sandbox=None,
    )
    item = SourceFile("oncotree", ONCOTREE_FILE, "tumor_types", "a" * 64, 1).to_item()
    with pytest.raises(RuntimeError, match="no sandbox"):
        connector.bronze_stage().process(item)


def test_a_fetch_record_whose_meta_object_is_missing_is_an_error(kit: Kit) -> None:
    # traces: AC-0.7.2
    item = kit.item()
    kit.bronze(item)
    (rec,) = read_fetch_records(kit.store, "oncotree")
    real = meta_key("oncotree", rec["sha256"], rec["file_name"])
    data = kit.store.objects.pop(real)
    # the record is listed, but not where its own sha256 and file name say it is
    kit.store.put_if_absent(meta_key("oncotree", "a" * 64, rec["file_name"]), data)
    with pytest.raises(FileNotFoundError, match="missing"):
        kit.connector.bronze_stage().process(item)


def test_a_header_with_the_wrong_type_is_refused_even_with_a_valid_digest(
    kit: Kit,
) -> None:
    # traces: AC-0.7.3
    item = kit.item()
    kit.bronze(item)
    first = json.dumps({"type": "x", "canonical_sha256": ONCOTREE_DIGEST})
    with pytest.raises(ValueError, match="header"):
        load_from_items(
            kit.store, "oncotree", [Item(item.item_id, (first + "\n").encode())]
        )


def test_an_item_of_another_source_is_not_an_oncotree_item(kit: Kit) -> None:
    # traces: AC-0.7.3
    with pytest.raises(ValueError, match="not an oncotree item"):
        load_from_items(
            kit.store,
            "oncotree",
            [Item("mesh:oncotree_tumor_types_2026-11-20.json", b"{}\n")],
        )


def test_postgres_stores_and_reads_back_the_pinned_release(
    db: TerminologyDb, tmp_path: Path
) -> None:
    # traces: AC-11.5.1
    loads, _ = build_oncotree_loads(tmp_path)
    for load in loads:
        assert store_vocabulary(db.conn, load) is True
        assert store_vocabulary(db.conn, load) is False  # same bytes: a no-op
    onc = loads[0]
    with pytest.raises(VersionConflict):
        store_vocabulary(db.conn, replace(onc, source_sha256="1" * 64))
    pg = PostgresTerminology(db.conn, ONCOTREE_PINS)
    mem = InMemoryTerminology(loads, ONCOTREE_PINS)
    from_pg = list(pg.iter_concepts("oncotree"))
    assert from_pg == list(mem.iter_concepts("oncotree"))
    assert len(from_pg) == 17
    assert pg.get("ONCOTREE:LUNG") == mem.get("ONCOTREE:LUNG")
    # MONDO is pinned too and carries the same NCIt xref
    assert (
        pg.by_xref("NCIT", "C3512")
        == mem.by_xref("NCIT", "C3512")
        == ("MONDO:0005061", "ONCOTREE:AIS", "ONCOTREE:LUAD")
    )
    rows = dict(
        db.conn.execute(
            "SELECT vocab || '@' || version, source_sha256 FROM vocabulary_load "
            "WHERE vocab = 'oncotree'"
        ).fetchall()
    )
    assert rows == {"oncotree@2026-11-20": ONCOTREE_DIGEST}

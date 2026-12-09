"""PubMed parsing in the sandbox, deletions and the snapshot header (AC-10.1.15, AC-2.5.1)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import (
    ParserQuarantined,
    outputs_as_items,
    read_fetch_records,
)
from kras.connectors.pubmed import (
    ParsedFile,
    PubmedConnector,
    ResolvedCitations,
    SnapshotError,
    apply_deletions,
    build_pubmed_snapshot,
    deletions_key,
    iter_rows,
    parsed_file_from_item,
    resolve_citations,
    write_deletions,
)
from kras.runner import InMemoryObjectStore, PipelineRunner, RunResult
from tests.support.source_files import (
    SOURCES,
    LocalSandbox,
    StepClock,
    stage_file,
    stage_pubmed,
)


def connector(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox
) -> PubmedConnector:
    return PubmedConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        sandbox=sandbox,
    )


def parse_all(
    conn: PubmedConnector,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    names: list[str],
) -> tuple[list[ParsedFile], RunResult]:
    items = [
        conn.describe(
            n, "baseline" if n.endswith(("0001.xml.gz", "0002.xml.gz")) else "update"
        ).to_item()
        for n in names
    ]
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-001")
    result = runner.run_stage(conn.parse_files_stage(), items)
    outputs = outputs_as_items(store, result)
    parsed = [parsed_file_from_item(i) for i in outputs]
    return parsed, result


# traces: AC-10.1.13
def test_parse_extracts_the_fields_the_selection_needs(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir, (1,))
    parsed, result = parse_all(connector(raw_dir, store, sandbox), store, cfg, names)
    assert result.count("processed") == 1
    rows = list(iter_rows(parsed[0].data))
    first = rows[0]
    assert (
        first["pmid"] == 100001
        and first["version"] == 1
        and first["status"] == "MEDLINE"
    )
    # inline markup flattened, entities decoded, unicode kept
    assert first["title"]["text"].startswith("Covalent inhibition of KRAS G12C")
    texts = [p["text"] for p in first["abstract"]["parts"]]
    assert "about 13% of lung adenocarcinomas & other tumours" in texts[0]
    assert "IC50 < 10 nM" in texts[1] and "λ-phage" in texts[1]
    assert "über Nacht" in texts[2] and "β-actin" in texts[2]
    assert first["pub_year"] == 2021
    assert first["article_ids"] == {
        "doi": "10.0000/fixture.100001",
        "pmc": "PMC9000001",
        "pubmed": "100001",
    }
    assert first["mesh_descriptors"][0] == {
        "ui": "D009369",
        "name": "Neoplasms",
        "major": True,
    }
    assert first["supplementary_concepts"] == [
        {"ui": "C000000001", "name": "Synthetic supplementary concept"}
    ]
    assert first["publication_types"] == [{"ui": "D016428", "name": "Journal Article"}]
    # MedlineDate falls back to its first four digits; a missing date is null
    second = rows[1]
    assert (
        second["pub_year"] == 2019 and second["abstract"]["parts"][0]["label"] is None
    )
    assert json.loads(parsed[0].data.splitlines()[-1]) == {
        "type": "summary",
        "root": "PubmedArticleSet",
        "citations": 4,
        "deletions": 0,
        "books_skipped": 0,
    }


# traces: AC-2.5.1
def test_the_doctype_opt_in_is_what_lets_the_real_format_parse(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    """An unlisted DOCTYPE quarantines the file (XML_DTD_REFUSED); nothing is parsed."""
    text = (SOURCES / "pubmed" / "pubmed26n0001.xml").read_text(encoding="utf-8")
    bad = text.replace("pubmed_260101.dtd", "pubmed_260102.dtd")
    stage_file(
        raw_dir,
        "pubmed",
        "pubmed26n0001.xml.gz",
        gzip.compress(bad.encode("utf-8"), mtime=0),
    )
    conn = connector(raw_dir, store, sandbox)
    item = conn.describe("pubmed26n0001.xml.gz", "baseline").to_item()
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-001")
    result = runner.run_stage(conn.parse_files_stage(), [item])
    assert result.count("failed") == 1
    letter = json.loads(store.objects[result.outcomes[0].deadletter_key or ""])
    assert letter["error_class"] == ParserQuarantined.__name__
    quarantined = [k for k in store.objects if k.startswith("quarantine/")]
    assert len(quarantined) == 1
    assert json.loads(store.objects[quarantined[0]])["reason"] == "XML_DTD_REFUSED"


# traces: AC-10.1.15
def test_a_file_with_another_root_element_is_quarantined_with_the_reason(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    stage_file(
        raw_dir, "pubmed", "pubmed26n0001.xml.gz", gzip.compress(b"<Other/>", mtime=0)
    )
    conn = connector(raw_dir, store, sandbox)
    item = conn.describe("pubmed26n0001.xml.gz", "baseline").to_item()
    result = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(conn.parse_files_stage(), [item])
    assert result.count("failed") == 1 and result.outcomes[0].output_key is None
    rec = next(
        json.loads(v) for k, v in store.objects.items() if k.startswith("quarantine/")
    )
    assert "unexpected root element" in rec["message"] and "Other" in rec["message"]


# traces: AC-2.5.1
def test_a_named_entity_in_a_real_format_file_quarantines_it_loudly(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    text = (SOURCES / "pubmed" / "pubmed26n0001.xml").read_text(encoding="utf-8")
    bad = text.replace("(naïve", "(na&iuml;ve")
    assert bad != text
    stage_file(
        raw_dir,
        "pubmed",
        "pubmed26n0001.xml.gz",
        gzip.compress(bad.encode("utf-8"), mtime=0),
    )
    conn = connector(raw_dir, store, sandbox)
    item = conn.describe("pubmed26n0001.xml.gz", "baseline").to_item()
    result = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(conn.parse_files_stage(), [item])
    assert result.count("failed") == 1
    rec = next(
        json.loads(v) for k, v in store.objects.items() if k.startswith("quarantine/")
    )
    assert rec["reason"] == "PARSER_ERROR" and "named entity" in rec["message"]


# traces: AC-10.1.15
def test_update_file_rows_have_citations_deletions_and_skipped_books(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir, (3,))
    conn = connector(raw_dir, store, sandbox)
    item = conn.describe(names[0], "update").to_item()
    result = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(conn.parse_files_stage(), [item])
    rows = list(iter_rows(outputs_as_items(store, result)[0].data))
    assert [(r["type"], r["pmid"], r["version"]) for r in rows] == [
        ("citation", 100007, 1),
        ("citation", 100002, 2),
        ("deletion", 100006, 1),
        ("deletion", 999999, 1),
    ]


# traces: AC-10.1.15
def test_deletions_are_applied_in_file_order_and_recorded(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir)
    parsed, _ = parse_all(connector(raw_dir, store, sandbox), store, cfg, names)
    state = resolve_citations(
        reversed(parsed)
    )  # input order does not matter: file number does
    assert 100006 not in state.live  # deleted by update file 3
    assert state.deleted == {
        100006: "pubmed26n0003.xml.gz",
        999999: "pubmed26n0003.xml.gz",
    }
    assert state.deletions_recorded == 2
    assert state.live[100002] == (
        "pubmed26n0003.xml.gz",
        2,
    )  # the update replaced version 1
    assert state.live[100001] == ("pubmed26n0001.xml.gz", 1)
    assert state.live[100007] == ("pubmed26n0003.xml.gz", 1)
    assert sorted(state.live) == [100001, 100002, 100003, 100004, 100005, 100007]


# traces: AC-10.1.15
def test_a_pmid_deleted_and_republished_later_is_live_again() -> None:
    def pf(name: str, number: int, rows: list[dict[str, object]]) -> ParsedFile:
        cit = sum(r["type"] == "citation" for r in rows)
        dele = sum(r["type"] == "deletion" for r in rows)
        rows = [*rows, {"type": "summary", "citations": cit, "deletions": dele}]
        return ParsedFile(name, number, "\n".join(json.dumps(r) for r in rows).encode())

    files = [
        pf("a", 1, [{"type": "citation", "pmid": 1, "version": 1}]),
        pf("b", 2, [{"type": "deletion", "pmid": 1, "version": 1}]),
        pf("c", 3, [{"type": "citation", "pmid": 1, "version": 2}]),
    ]
    state = resolve_citations(files)
    assert state.live == {1: ("c", 2)} and state.deleted == {}
    # within one file, citations are applied before deletions
    both = pf(
        "d",
        4,
        [
            {"type": "deletion", "pmid": 1, "version": 2},
            {"type": "citation", "pmid": 1, "version": 3},
        ],
    )
    assert resolve_citations([*files, both]).live == {}


# traces: AC-10.1.15
def test_deletions_are_recorded_in_the_object_store_and_drop_superseded_decisions() -> (
    None
):
    state = ResolvedCitations(
        live={1: ("b", 2)}, deleted={2: "c"}, deletions_recorded=1
    )
    rows = [
        {
            "pmid": 1,
            "doc_id": "PMID:1#abstract",
            "file": "a",
            "version": 1,
            "allowed": True,
            "reason": "ok",
        },
        {
            "pmid": 1,
            "doc_id": "PMID:1#abstract",
            "file": "b",
            "version": 2,
            "allowed": True,
            "reason": "ok",
        },
        {
            "pmid": 2,
            "doc_id": "PMID:2#abstract",
            "file": "a",
            "version": 1,
            "allowed": True,
            "reason": "ok",
        },
        {
            "pmid": 3,
            "doc_id": "PMID:3#abstract",
            "file": "a",
            "version": 1,
            "allowed": True,
            "reason": "ok",
        },
    ]
    out = apply_deletions(rows, state)
    assert [(r["doc_id"], r["file"], r["allowed"]) for r in out] == [
        ("PMID:1#abstract", "b", True),  # only the live version's decision
        (
            "PMID:2#abstract",
            "c",
            False,
        ),  # deleted: one refusal row naming the deleting file
    ]  # PMID 3 is neither live nor deleted: it has no decision at all
    assert "DeleteCitation in c" in out[1]["reason"]
    store = InMemoryObjectStore()
    key = write_deletions(store, "run-001", state)
    assert key == deletions_key("run-001") == "bronze/pubmed/deletions/run-001.json"
    assert json.loads(store.objects[key]) == {
        "deletions_recorded": 1,
        "deleted": [{"pmid": 2, "file": "c"}],
    }
    with pytest.raises(ValueError, match="run id"):
        deletions_key("../x")


# traces: AC-10.1.15
def test_a_truncated_or_inconsistent_parse_output_is_refused() -> None:
    with pytest.raises(ValueError, match="no summary"):
        list(iter_rows(b'{"type":"citation","pmid":1}\n'))
    with pytest.raises(ValueError, match="does not match"):
        list(
            iter_rows(
                b'{"type":"citation","pmid":1}\n{"type":"summary","citations":2,"deletions":0}\n'
            )
        )


# --- snapshot header -----------------------------------------------------------------------------


def fetch_records(
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
    names: list[str],
) -> list[dict[str, object]]:
    conn = connector(raw_dir, store, sandbox)
    items = [
        conn.describe(
            n, "baseline" if n.endswith(("0001.xml.gz", "0002.xml.gz")) else "update"
        ).to_item()
        for n in names
    ]
    PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-b").run_stage(
        conn.bronze_stage(), items
    )
    return [dict(r) for r in read_fetch_records(store, "pubmed")]


# traces: AC-10.1.15
def test_snapshot_records_baseline_year_and_last_update_file_with_deletions_applied(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir)
    records = fetch_records(raw_dir, store, cfg, sandbox, names)
    snap = build_pubmed_snapshot(records, parsed=names)
    assert snap.to_header() == {
        "pubmed_baseline_year": 2026,
        "pubmed_baseline_files": 2,
        "pubmed_update_files": 1,
        "pubmed_last_update_file": "pubmed26n0003.xml.gz",
        "pubmed_deletions_applied": True,
    }


# traces: AC-10.1.15
def test_snapshot_refuses_when_an_update_was_not_parsed_so_its_deletions_are_not_applied(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir)
    records = fetch_records(raw_dir, store, cfg, sandbox, names)
    with pytest.raises(SnapshotError, match="deletions not applied"):
        build_pubmed_snapshot(records, parsed=names[:2])


# traces: AC-10.1.15
def test_snapshot_without_updates_has_no_last_update_file(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir, (1, 2))
    records = fetch_records(raw_dir, store, cfg, sandbox, names)
    snap = build_pubmed_snapshot(records, parsed=names)
    assert snap.last_update_file is None and snap.update_files == 0


# traces: AC-10.1.15
def test_snapshot_refuses_gaps_and_mixed_years_and_a_missing_baseline(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    names = stage_pubmed(raw_dir)
    records = fetch_records(raw_dir, store, cfg, sandbox, names)
    base = [r for r in records if r["kind"] == "baseline"]
    upd = [r for r in records if r["kind"] == "update"]
    with pytest.raises(SnapshotError, match="no PubMed baseline"):
        build_pubmed_snapshot(upd, parsed=names)
    with pytest.raises(SnapshotError, match="baseline files have gaps"):
        build_pubmed_snapshot([base[1], *upd], parsed=names)  # file 1 missing
    gapped = json.loads(json.dumps(upd))
    gapped[0]["identifiers"]["file_number"] = 5
    with pytest.raises(SnapshotError, match="continue the baseline numbering"):
        build_pubmed_snapshot([*base, *gapped], parsed=names)
    other_year = json.loads(json.dumps(upd))
    other_year[0]["identifiers"]["pubmed_year"] = 2027
    with pytest.raises(SnapshotError, match="several years"):
        build_pubmed_snapshot([*base, *other_year], parsed=names)


# traces: AC-10.1.15
@pytest.mark.parametrize(
    "bad", ["pubmed26n001.xml.gz", "medline26n0001.xml.gz", "pubmed26n0001.xml"]
)
def test_names_that_are_not_pubmed_files_are_refused(
    bad: str, raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox
) -> None:
    stage_file(raw_dir, "pubmed", bad, b"x")
    with pytest.raises(ValueError, match="not a PubMed file name"):
        connector(raw_dir, store, sandbox).describe(bad, "baseline")

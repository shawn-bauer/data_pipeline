"""PubMed host-side hardening (WU16 QA round 1): the abstract class is assigned by the host, every
refusal is logged in the gate's escaped format, deletions pick their surviving row
deterministically, and a deleted-then-re-added PMID is live again."""

from __future__ import annotations

import itertools
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.connectors import pubmed as pubmed_mod
from kras.connectors.bronze import outputs_as_items
from kras.connectors.license_gate import ABSTRACT_CLASS, LicenseGate
from kras.connectors.pubmed import (
    ParsedFile,
    PubmedConnector,
    ResolvedCitations,
    apply_deletions,
    decision_rows,
    resolve_citations,
)
from kras.runner import InMemoryObjectStore, Item, PipelineRunner
from tests.support.source_files import LocalSandbox, StepClock, stage_pubmed
from tests.unit.connectors.conftest import config_with_allowlist

GATE_LOGGER = "kras.connectors.license_gate"


def parse_output(*rows: dict[str, Any]) -> bytes:
    cits = sum(r["type"] == "citation" for r in rows)
    dels = sum(r["type"] == "deletion" for r in rows)
    summary = {"type": "summary", "citations": cits, "deletions": dels}
    return b"\n".join(canonical_bytes(r) for r in (*rows, summary)) + b"\n"


def citation(
    pmid: int,
    *,
    title: str = "T",
    text: str = "A",
    title_class: str = ABSTRACT_CLASS,
    abstract_class: str = ABSTRACT_CLASS,
    version: int = 1,
) -> dict[str, Any]:
    return {
        "type": "citation",
        "pmid": pmid,
        "version": version,
        "title": {"text": title, "license_class": title_class},
        "abstract": {
            "parts": [{"label": None, "category": None, "text": text}],
            "license_class": abstract_class,
        },
    }


# --- finding 6: the host assigns the abstract class ----------------------------------------------


# traces: AC-10.1.13
@pytest.mark.parametrize(
    "forged",
    [
        {"abstract_class": "CC0"},
        {"title_class": "CC0"},
        {"title_class": "CC-BY", "abstract_class": "CC-BY"},
    ],
)
def test_parse_rows_with_a_class_other_than_the_abstract_class_are_refused(
    forged: dict[str, Any], tmp_path: Path
) -> None:
    """The allowlist has CC0 but not ``pubmed-abstract``: a forged class on a parse row must not
    be able to get an abstract imported."""
    only_cc = config_with_allowlist(tmp_path, ["CC0", "CC-BY"])
    gate = LicenseGate(only_cc.get("selection.license_allowlist"))
    with pytest.raises(ValueError, match="license class"):
        decision_rows(gate, parse_output(citation(1, **forged)))


# traces: AC-10.1.13
def test_an_honest_row_is_decided_with_the_host_assigned_class(
    tmp_path: Path,
) -> None:
    only_cc = config_with_allowlist(tmp_path, ["CC0", "CC-BY"])
    gate = LicenseGate(only_cc.get("selection.license_allowlist"))
    (line,) = decision_rows(gate, parse_output(citation(1))).splitlines()
    assert b'"license_class":"pubmed-abstract"' in line
    assert b'"allowed":false' in line


# traces: AC-10.1.13
@pytest.mark.parametrize(
    ("title", "text"),
    [("", "An abstract."), ("A title.", "")],
    ids=["abstract-only", "title-only"],
)
def test_a_citation_with_only_a_title_or_only_an_abstract_is_decided_not_refused(
    gate: LicenseGate, title: str, text: str
) -> None:
    (line,) = decision_rows(
        gate, parse_output(citation(7, title=title, text=text))
    ).splitlines()
    row = json.loads(line)
    assert row["allowed"] is True and row["license_class"] == ABSTRACT_CLASS


# --- finding 7: every refusal is logged in the gate's format -------------------------------------


# traces: AC-10.1.4
def test_a_record_with_no_text_is_logged_like_a_gate_refusal(
    gate: LicenseGate, caplog: pytest.LogCaptureFixture
) -> None:
    parsed = parse_output(citation(4, title="", text=""), citation(5))
    with caplog.at_level(logging.INFO):
        decision_rows(gate, parsed)
    lines = [r.getMessage() for r in caplog.records if "not imported" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].startswith("license gate: not imported 'PMID:4#abstract'")
    assert ABSTRACT_CLASS in lines[0] and "no title and no abstract" in lines[0]


# traces: AC-10.1.15
def test_a_deleted_pmid_refusal_is_logged_like_a_gate_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    resolved = ResolvedCitations(
        live={}, deleted={2: "pubmed26n0003.xml.gz"}, deletions_recorded=1
    )
    rows = [
        {
            "pmid": 2,
            "doc_id": "PMID:2#abstract",
            "source": "pubmed",
            "part": "abstract",
            "license_raw": None,
            "license_class": ABSTRACT_CLASS,
            "file": "pubmed26n0001.xml.gz",
            "version": 1,
            "allowed": True,
            "reason": "license is on the allowlist",
        }
    ]
    with caplog.at_level(logging.INFO):
        out = apply_deletions(rows, resolved)
    assert out[0]["allowed"] is False
    lines = [r.getMessage() for r in caplog.records if "not imported" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].startswith("license gate: not imported 'PMID:2#abstract'")
    assert "DeleteCitation in pubmed26n0003.xml.gz" in lines[0]
    assert ABSTRACT_CLASS in lines[0]
    assert "\n" not in lines[0]


# --- finding 8: deterministic survivor for a deleted PMID ----------------------------------------


# traces: AC-10.1.15
def test_a_deleted_pmid_with_rows_from_several_files_is_resolved_the_same_in_any_order() -> (
    None
):
    resolved = ResolvedCitations(
        live={}, deleted={7: "pubmed26n0004.xml.gz"}, deletions_recorded=1
    )

    def row(file: str, version: int) -> dict[str, Any]:
        return {
            "pmid": 7,
            "doc_id": "PMID:7#abstract",
            "file": file,
            "version": version,
            "allowed": True,
            "reason": "license is on the allowlist",
        }

    rows = [
        row("pubmed26n0001.xml.gz", 1),
        row("pubmed26n0003.xml.gz", 2),
        row("pubmed26n0002.xml.gz", 3),
    ]
    results = {
        repr(apply_deletions(list(order), resolved))
        for order in itertools.permutations(rows)
    }
    assert len(results) == 1
    (out,) = apply_deletions(rows, resolved)
    # the highest file number survives: its version is the one that was last decided
    assert out["version"] == 2 and out["allowed"] is False
    assert out["file"] == "pubmed26n0004.xml.gz"  # the deleting file, as before


# --- finding 12: the public file-from-item helper and the re-added PMID ----------------------------


# traces: AC-10.1.15
def test_parsed_file_from_item_reads_the_name_and_number_from_the_item_id() -> None:
    pf = pubmed_mod.parsed_file_from_item(Item("pubmed:pubmed26n0012.xml.gz", b"data"))
    assert pf == ParsedFile("pubmed26n0012.xml.gz", 12, b"data")
    for bad in ("pubmed:other.xml.gz", "pubtator:pubmed26n0001.xml.gz", "nocolon"):
        with pytest.raises(ValueError, match="PubMed"):
            pubmed_mod.parsed_file_from_item(Item(bad, b""))


# traces: AC-10.1.15
def test_a_pmid_deleted_then_readded_is_live_again_and_its_decision_is_the_new_version(
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
    gate: LicenseGate,
) -> None:
    names = stage_pubmed(raw_dir, (1, 2, 3, 4))
    conn = PubmedConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        sandbox=sandbox,
    )
    files = [
        conn.describe(n, "baseline" if n < "pubmed26n0003" else "update") for n in names
    ]

    def runner(run_id: str) -> PipelineRunner:
        return PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: run_id)

    parsed_items = outputs_as_items(
        store,
        runner("run-001").run_stage(
            conn.parse_files_stage(), [f.to_item() for f in files]
        ),
    )
    parsed = [pubmed_mod.parsed_file_from_item(i) for i in parsed_items]
    before_readd = resolve_citations(parsed[:3])
    assert before_readd.deleted[100006] == "pubmed26n0003.xml.gz"
    resolved = resolve_citations(parsed)
    assert resolved.live[100006] == ("pubmed26n0004.xml.gz", 2)
    assert 100006 not in resolved.deleted
    assert resolved.deleted[100005] == "pubmed26n0004.xml.gz"
    assert 100005 not in resolved.live

    decided = outputs_as_items(
        store,
        runner("run-002").run_stage(conn.decisions_stage(gate, cfg), parsed_items),
    )
    rows = apply_deletions(
        [json.loads(line) for item in decided for line in item.data.splitlines()],
        resolved,
    )
    by_id = {r["doc_id"]: r for r in rows}
    readded = by_id["PMID:100006#abstract"]
    assert readded["allowed"] is True and readded["file"] == "pubmed26n0004.xml.gz"
    assert readded["version"] == 2
    removed = by_id["PMID:100005#abstract"]
    assert removed["allowed"] is False
    assert "DeleteCitation in pubmed26n0004.xml.gz" in removed["reason"]

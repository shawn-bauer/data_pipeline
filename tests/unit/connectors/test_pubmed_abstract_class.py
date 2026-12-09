"""PubMed titles and abstracts carry licence class ``pubmed-abstract``; abstract-only records are
imported; the abstract is tagged separately from any full text (AC-10.1.13)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.license_gate import ABSTRACT_CLASS, LicenseGate
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pmc_oa import decision_rows as pmc_decisions
from kras.connectors.pubmed import PubmedConnector, decision_rows, iter_rows
from kras.runner import InMemoryObjectStore, PipelineRunner
from tests.support.source_files import (
    LocalSandbox,
    StepClock,
    stage_pmc_list,
    stage_pubmed,
)
from tests.unit.connectors.conftest import config_with_allowlist


@pytest.fixture
def parsed_baseline(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> bytes:
    names = stage_pubmed(raw_dir, (1,))
    conn = PubmedConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        sandbox=sandbox,
    )
    f = conn.describe(names[0], "baseline")
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-001")
    result = runner.run_stage(conn.parse_files_stage(), [f.to_item()])
    assert result.count("processed") == 1
    return outputs_as_items(store, result)[0].data


# traces: AC-10.1.13
def test_title_and_abstract_parts_carry_the_pubmed_abstract_class(
    parsed_baseline: bytes,
) -> None:
    citations = [r for r in iter_rows(parsed_baseline) if r["type"] == "citation"]
    assert [c["pmid"] for c in citations] == [100001, 100002, 100003, 100004]
    for c in citations:
        assert c["title"]["license_class"] == ABSTRACT_CLASS
        assert c["abstract"]["license_class"] == ABSTRACT_CLASS


# traces: AC-10.1.13
def test_the_abstract_is_a_separate_part_from_full_text(parsed_baseline: bytes) -> None:
    first = next(r for r in iter_rows(parsed_baseline) if r["pmid"] == 100001)
    assert first["article_ids"]["pmc"] == "PMC9000001"  # the work has PMC full text
    labels = [p["label"] for p in first["abstract"]["parts"]]
    assert labels == ["BACKGROUND", "METHODS", "RESULTS"]
    # the record holds the abstract and title only: no full-text field of any kind
    assert (
        set(first) >= {"title", "abstract"}
        and "fulltext" not in first
        and "body" not in first
    )


# traces: AC-10.1.13
def test_abstract_only_records_are_imported(
    parsed_baseline: bytes, gate: LicenseGate
) -> None:
    rows = [
        json.loads(line) for line in decision_rows(gate, parsed_baseline).splitlines()
    ]
    by_id = {r["doc_id"]: r for r in rows}
    # 100003 has a title and no abstract; 100001 and 100002 have abstracts; none has full text here
    for pmid in (100001, 100002, 100003):
        d = by_id[f"PMID:{pmid}#abstract"]
        assert d["allowed"] is True and d["license_class"] == ABSTRACT_CLASS
        assert d["part"] == "abstract" and d["source"] == "pubmed"
    # a record with neither title nor abstract text has nothing to import
    empty = by_id["PMID:100004#abstract"]
    assert empty["allowed"] is False and "no title and no abstract" in empty["reason"]


# traces: AC-10.1.13
def test_a_work_with_non_commercial_full_text_keeps_a_pubmed_abstract_tagged_abstract(
    parsed_baseline: bytes,
    gate: LicenseGate,
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
) -> None:
    """PMID 100001's full text is CC BY-NC (non-commercial) in the PMC list; PMID 100002's is
    CC BY-NC-ND (not on the allowlist). Both works still have an abstract part of class
    ``pubmed-abstract``, decided separately from the full-text part."""
    name = stage_pmc_list(raw_dir)
    pmc = PmcOaConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-002",
        sandbox=sandbox,
    )
    f = pmc.describe(name, "file-list", release="2026-12-01")
    runner = PipelineRunner(store, cfg, clock=StepClock(), new_run_id=lambda: "run-002")
    parsed_list = outputs_as_items(
        store, runner.run_stage(pmc.parse_list_stage(), [f.to_item()])
    )
    rows = [
        json.loads(line)
        for line in (
            decision_rows(gate, parsed_baseline)
            + pmc_decisions(gate, parsed_list[0].data)
        ).splitlines()
    ]
    by_work: dict[str, dict[str, dict[str, object]]] = {}
    for r in rows:
        by_work.setdefault(r["work_id"], {})[r["part"]] = r
    nc = by_work["PMID:100001"]
    assert (
        nc["fulltext"]["license_class"] == "CC-BY-NC"
        and nc["fulltext"]["allowed"] is True
    )
    assert (
        nc["abstract"]["license_class"] == ABSTRACT_CLASS
        and nc["abstract"]["allowed"] is True
    )
    nd = by_work["PMID:100002"]
    assert (
        nd["fulltext"]["license_class"] == "CC-BY-NC-ND"
        and nd["fulltext"]["allowed"] is False
    )
    assert (
        nd["abstract"]["license_class"] == ABSTRACT_CLASS
        and nd["abstract"]["allowed"] is True
    )


# traces: AC-10.1.13
def test_the_abstract_class_is_a_normal_allowlist_class(
    parsed_baseline: bytes, tmp_path: Path
) -> None:
    """``pubmed-abstract`` is on the allowlist (display yes, AI processing yes), so taking it
    off the list is a config change and stops the import of abstracts."""
    without = config_with_allowlist(
        tmp_path, ["CC0", "CC-BY", "CC-BY-SA", "CC-BY-NC", "CC-BY-NC-SA"]
    )
    gate = LicenseGate(without.get("selection.license_allowlist"))
    rows = [
        json.loads(line) for line in decision_rows(gate, parsed_baseline).splitlines()
    ]
    assert {r["allowed"] for r in rows} == {False}
    assert "pubmed-abstract is not on the license allowlist" in rows[0]["reason"]


# traces: AC-10.1.13
def test_a_document_cannot_claim_the_abstract_class_through_its_license_string(
    gate: LicenseGate,
) -> None:
    d = gate.decide(doc_id="PMC:1", source="pmc_oa", license_raw="pubmed-abstract")
    assert d.allowed is False and d.license_class == "UNKNOWN"

"""Re-running selection on the same snapshot gives the same manifest; duplicates merge through
the PMID-PMCID-DOI map; PMC licence decisions are reconciled across lists (AC-10.1.1,
AC-10.1.9, AC-10.1.15; WU16 security Low 6).

Golden file: ``baselines/selection_manifest.json`` (the manifest records as a JSON list;
regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1`` and review the diff).
"""

from __future__ import annotations

import itertools
import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from kras.selection.manifest import (
    IdentityMap,
    Manifest,
    build_manifest,
    reconcile_fulltext,
)
from kras.selection.paths import parse_chembl_extract
from kras.selection.report import build_report
from tests.support import selection_files as sf

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "selection_manifest.json"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


def decision(work: str, pmcid: str, cls: str, allowed: bool = True) -> dict[str, Any]:
    return {
        "work_id": work,
        "part": "fulltext",
        "license_class": cls,
        "allowed": allowed,
        "pmcid": pmcid,
        "reason": "r",
    }


def linked(*groups: tuple[int | None, str | None, str | None]) -> IdentityMap:
    m = IdentityMap()
    for pmid, pmcid, doi in groups:
        m.link(pmid=pmid, pmcid=pmcid, doi=doi)
    return m


# traces: AC-10.1.1, AC-10.1.15
def test_rerun_from_scratch_gives_byte_identical_manifest_and_report(
    world: sf.SelectionWorld, tmp_path: Path
) -> None:
    second = tmp_path / "second-raw"
    second.mkdir()
    again = sf.build_world(second)
    a, b = sf.build(world), sf.build(again)
    assert a.to_bytes() == b.to_bytes() and a.sha256 == b.sha256
    assert build_report(a).to_bytes() == build_report(b).to_bytes()
    assert [e.paths for e in a.entries] == [e.paths for e in b.entries]


# traces: AC-10.1.1
def test_the_order_of_the_pmc_lists_never_changes_the_manifest(
    world: sf.SelectionWorld,
) -> None:
    outcome, params = sf.run_selection(world)

    def build(decisions: list[dict[str, object]]) -> bytes:
        return build_manifest(
            outcome,
            cfg=world.cfg,
            params=params,
            term_list=world.term_list,
            snapshot=world.snapshot,
            chembl=parse_chembl_extract(world.chembl_data),
            pmc_decisions=decisions,
        ).to_bytes()

    forward = build(world.pmc_decisions)
    assert build(list(reversed(world.pmc_decisions))) == forward


# traces: AC-10.1.15
def test_the_identity_map_merges_through_pmid_pmcid_and_doi() -> None:
    m = linked(
        (1, "PMC1", None),
        (None, "pmc1", "https://doi.org/10.1/ABC"),
        (2, None, "10.1/abc"),
    )
    # 1 -- PMC1 -- doi -- 2: one work, named by the smallest PMID
    assert m.work_id("pmid:2") == m.work_id("doi:10.1/abc") == "PMID:1"
    assert m.members("pmid:1") == {"pmid:1", "pmid:2", "pmcid:PMC1", "doi:10.1/abc"}
    assert m.work_id("pmid:9") == "PMID:9"  # unknown ids name themselves
    only_pmc = linked((None, "PMC7", None), (None, "PMC7", "10.2/x"))
    assert only_pmc.work_id("doi:10.2/x") == "PMC:PMC7"
    only_doi = linked((None, None, "10.3/y"))
    assert only_doi.work_id("doi:10.3/y") == "DOI:10.3/y"
    # the result does not depend on the order of the links
    groups = [
        (1, "PMC1", None),
        (None, "PMC1", "10.1/a"),
        (2, None, "10.1/a"),
        (3, None, None),
    ]
    results = {
        tuple(sorted(linked(*p).members("pmid:2")))
        for p in itertools.permutations(groups)
    }
    assert len(results) == 1


# traces: AC-10.1.15
def test_duplicate_records_in_the_world_became_one_entry(
    world: sf.SelectionWorld,
) -> None:
    manifest = sf.build(world)
    merged = [e for e in manifest.entries if len(e.pmids) > 1]
    assert [(e.pmid, e.pmids) for e in merged] == [(sf.K_RAS, (sf.K_RAS, sf.DUPLICATE))]
    assert manifest.header["corpus_size"] == 20


# traces: AC-10.1.4, AC-10.1.15
def test_a_work_listed_under_two_keys_with_different_licences_is_refused(
    world: sf.SelectionWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """PMC:PMC9100003 (no PMID in list one, CC BY-NC) and PMID:300003 (list two, CC BY)."""
    manifest = sf.build(world)
    by_pmid = {e.pmid: e for e in manifest.entries}
    refused = by_pmid[sf.K_RAS].fulltext
    assert refused is not None
    assert refused["allowed"] is False and refused["license_class"] == "UNKNOWN"
    assert "conflicting licenses" in refused["reason"]
    # the works whose lists agree are imported under their licence
    mouse, compound = by_pmid[sf.MOUSE].fulltext, by_pmid[sf.COMPOUND].fulltext
    assert mouse is not None and mouse["allowed"]
    assert compound is not None and compound["license_class"] == "CC-BY"
    assert by_pmid[sf.CHEMBL_DOI].fulltext is None
    assert manifest.stats["fulltext_conflicts_refused"] == 1
    caplog.set_level(logging.INFO)
    sf.build(world)
    assert any("PMID:300003#fulltext" in r.getMessage() for r in caplog.records)


# traces: AC-10.1.15
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_reconcile_refuses_any_disagreement_in_either_order(
    order: tuple[int, int],
) -> None:
    ident = linked((5, "PMC1", None))
    rows = [
        decision("PMC:PMC1", "PMC1", "CC-BY"),
        decision("PMID:5", "PMC1", "CC-BY-NC"),
    ]
    out = reconcile_fulltext([rows[i] for i in order], ident)["PMID:5"]
    assert out["allowed"] is False
    assert out["license_class"] == "UNKNOWN" and out["pmcid"] is None


# traces: AC-10.1.15
def test_reconcile_keeps_agreeing_rows_and_ignores_other_works() -> None:
    ident = linked((5, "PMC1", None), (None, "PMC0", None))
    rows = [
        decision("PMID:5", "PMC2", "CC-BY"),
        decision("PMC:PMC1", "PMC1", "CC-BY"),
        decision("PMID:77", "PMC77", "CC-BY"),  # not a work of the selection
        {**decision("PMID:5", "PMC1", "CC-BY"), "part": "abstract"},  # not full text
    ]
    out = reconcile_fulltext(rows, ident)
    assert list(out) == ["PMID:5"] and out["PMID:5"]["pmcid"] == "PMC1"  # smallest
    # same class but one refused: an outcome disagreement refuses too
    mixed = reconcile_fulltext(
        [
            decision("PMID:5", "PMC1", "CC-BY"),
            decision("PMC:PMC1", "PMC1", "CC-BY", False),
        ],
        ident,
    )
    assert mixed["PMID:5"]["license_class"] == "UNKNOWN"
    # all-NO-CC lists agree and stay refused by the allowlist
    nocc = reconcile_fulltext(
        [
            decision("PMID:5", "PMC1", "NO-CC", False),
            decision("PMC:PMC1", "PMC1", "NO-CC", False),
        ],
        ident,
    )["PMID:5"]
    assert nocc["license_class"] == "NO-CC" and nocc["allowed"] is False


# traces: AC-10.1.1, AC-10.1.9
def test_manifest_matches_the_baseline(world: sf.SelectionWorld) -> None:
    manifest: Manifest = sf.build(world)
    records = manifest.records()
    # the config hashes change with any config edit; the header test checks them live
    for key in (
        "config_version",
        "config_section_versions",
        "selection_parameters_digest",  # a bare hash; its parameters are in the baseline
    ):
        records[0].pop(key)
    text = json.dumps(records, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")

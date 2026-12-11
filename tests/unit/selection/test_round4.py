"""WU18 mutation run 1 survivors: tests that pin the boundaries of the path rules, the control
pool filters, the PubTator and ChEMBL parsing and the manifest reconciliation (round 4)."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

import pytest

from kras.connectors.pubmed import ParsedFile, resolve_citations
from kras.selection.control_sample import CONTROL_SEED, draw
from kras.selection.manifest import (
    ROLE_CORPUS,
    Manifest,
    ManifestEntry,
    ManifestError,
    build_manifest,
    relevant_decisions,
)
from kras.selection.paths import (
    PATH_CHEMBL,
    PATH_MESH,
    PATH_PUBTATOR,
    PATH_TITLE_ABSTRACT,
    Candidate,
    ChemblDocument,
    CitationFile,
    Path2Matcher,
    PathOutcome,
    PoolMember,
    PubtatorEvidence,
    SelectionError,
    citation_readings,
    live_citations,
    mesh_rows,
    parse_chembl_extract,
    run_paths,
    scan_pubtator,
)
from kras.selection.precision_sample import (
    Judgement,
    JudgementError,
    PrecisionSample,
    compute_precision,
    path2_only,
)
from kras.selection.report import build_report
from kras.selection.run import build_selection
from tests.support import selection_files as sf


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def matcher(world: sf.SelectionWorld) -> Path2Matcher:
    return Path2Matcher(world.term_list, sf.make_params(world))


def row(
    title: str,
    abstract: str = "",
    *,
    mesh: tuple[str, ...] = (),
    suppl: tuple[str, ...] = (),
    pmid: int = 1,
    year: int | None = 2021,
    doi: str | None = None,
) -> dict[str, Any]:
    return {
        "pmid": pmid,
        "version": 1,
        "title": {"text": title},
        "abstract": {"parts": [{"text": abstract}] if abstract else []},
        "mesh_descriptors": [{"ui": u} for u in mesh],
        "supplementary_concepts": [{"ui": u} for u in suppl],
        "pub_year": year,
        "article_ids": {"doi": doi} if doi else {},
    }


def paths_run(
    world: sf.SelectionWorld,
    citations: list[dict[str, Any]],
    *,
    pubtator: Mapping[int, PubtatorEvidence] | None = None,
    documents: list[ChemblDocument] | None = None,
) -> PathOutcome:
    params = sf.make_params(world)
    return run_paths(
        citations,
        matcher=Path2Matcher(world.term_list, params),
        params=params,
        pubtator=pubtator or {},
        chembl_documents=documents or [],
    )


NEO = (sf.NEOPLASMS,)


# -- Path 2: signal and cancer are separate conditions (#69, #70, #71, #74) --------------------


# traces: AC-10.1.8
def test_a_kras_term_without_any_cancer_evidence_is_a_signal_but_not_selected(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("KRAS signalling in fibroblasts"))
    assert r.paths == frozenset() and r.kras_signal and not r.oncology


# traces: AC-10.1.8
def test_a_kras_supplementary_concept_without_cancer_evidence_is_not_selected(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("A cohort study", suppl=(sf.KRAS_SUPPL,)))
    assert r.paths == frozenset() and r.kras_signal


# traces: AC-10.1.8
def test_a_neoplasms_heading_alone_is_the_cancer_condition(
    matcher: Path2Matcher,
) -> None:
    """No cancer word in the text: the heading carries it (test-local record, so the seeded
    K_RAS fixture and the baselines stay as they are)."""
    r = matcher.evaluate(row("KRAS signalling", mesh=NEO))
    assert r.paths == {PATH_TITLE_ABSTRACT} and r.oncology


# traces: AC-10.1.8
def test_a_kras_supplementary_concept_with_a_neoplasms_heading_selects_by_mesh(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("A cohort study", mesh=NEO, suppl=(sf.KRAS_SUPPL,)))
    assert r.paths == {PATH_MESH}


# traces: AC-10.1.6
def test_a_form_that_matches_only_when_case_folded_still_gives_its_species(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("kras in cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}
    assert 9606 in r.species


# -- Path 1: one cancer or compound row decides, later rows do not undo it (#72, #73, #94) -----


def scan(
    world: sf.SelectionWorld, *rows: str
) -> tuple[dict[int, PubtatorEvidence], int]:
    params = sf.make_params(world)
    return scan_pubtator(
        [r + "\n" for r in rows],
        kras_genes={"NCBIGene:3845": 9606},
        cancer_descriptors=params.mesh.cancer_descriptors,
        params=params,
        term_list=world.term_list,
    )


# traces: AC-10.1.6
def test_a_later_non_cancer_disease_does_not_undo_a_cancer_annotation(
    world: sf.SelectionWorld,
) -> None:
    found, _ = scan(
        world,
        "10\tGene\t3845\tKRAS\tx",
        f"10\tDisease\tMESH:{sf.NEOPLASMS}\tcancer\tx",
        "10\tDisease\tMESH:D999999\tsomething else\tx",
    )
    assert found[10].selected


# traces: AC-10.1.7
def test_a_later_unflagged_chemical_does_not_undo_a_flagged_one(
    world: sf.SelectionWorld,
) -> None:
    found, _ = scan(
        world,
        "11\tChemical\tMESH:C1\tsotorasib\tx",
        "11\tChemical\tMESH:C2\ttrametinib\tx",
        f"11\tDisease\tMESH:{sf.NEOPLASMS}\tcancer\tx",
    )
    assert found[11].selected and found[11].compound


# traces: AC-10.1.6
def test_a_pmid_written_in_arabic_indic_digits_is_malformed(
    world: sf.SelectionWorld,
) -> None:
    pmid = chr(0x661) + chr(0x662)  # str.isdigit() accepts these; the format does not
    found, bad = scan(world, f"{pmid}\tGene\t3845\tKRAS\tx")
    assert found == {} and bad == 1


# -- the year window and the control pool filters (#75, #83, #84, #85) -------------------------


# traces: AC-10.1.1
def test_the_first_year_of_the_window_is_selected_and_the_year_before_is_excluded(
    world: sf.SelectionWorld,
) -> None:
    start = sf.make_params(world).date_window_start_year
    outcome = paths_run(
        world,
        [
            row("KRAS in cancer", pmid=1, year=start),
            row("KRAS in cancer", pmid=2, year=start - 1),
        ],
    )
    assert sorted(outcome.candidates) == [1]
    assert outcome.stats["excluded_outside_window"] == 1


# traces: AC-10.1.2
def test_a_non_oncology_record_is_not_a_control_candidate(
    world: sf.SelectionWorld,
) -> None:
    outcome = paths_run(world, [row("A cardiology trial", pmid=1)])
    assert outcome.control_pool == [] and outcome.candidates == {}


# traces: AC-10.1.2
def test_pubtator_kras_without_cancer_keeps_an_oncology_record_out_of_the_pool(
    world: sf.SelectionWorld,
) -> None:
    kras_only = PubtatorEvidence(frozenset({9606}), True, False, False)
    outcome = paths_run(
        world,
        [row("Breast cancer trial", pmid=5, mesh=NEO)],
        pubtator={5: kras_only},
    )
    assert outcome.candidates == {} and outcome.control_pool == []


# traces: AC-10.1.2, AC-10.1.7
def test_a_chembl_document_with_an_unflagged_compound_matched_by_doi_is_not_a_control(
    world: sf.SelectionWorld,
) -> None:
    doc = ChemblDocument("CHEMBL_DX", "10.9/x.1", None, 2021, ("CHEMBL9203",))
    outcome = paths_run(
        world,
        [row("Breast cancer trial", pmid=5, mesh=NEO, doi="10.9/X.1")],
        documents=[doc],
    )
    # unflagged, but still KRAS-related: neither selected nor a control
    assert outcome.candidates == {}
    assert outcome.control_pool == []


# traces: AC-10.1.2
def test_an_unrelated_oncology_record_is_a_control_candidate(
    world: sf.SelectionWorld,
) -> None:
    outcome = paths_run(world, [row("Breast cancer trial", pmid=5, mesh=NEO)])
    assert [m.pmid for m in outcome.control_pool] == [5]


# traces: AC-10.1.2, AC-10.1.14
def test_a_family_ras_only_oncology_record_is_not_a_control_candidate(
    world: sf.SelectionWorld,
) -> None:
    """Owner decision 2026-12-11: a family-level RAS heading is RAS evidence, so a record
    whose only RAS evidence it is stays out of the control pool, and is still counted."""
    outcome = paths_run(
        world,
        [
            row("RAS proteins in cancer", pmid=5, mesh=(sf.NEOPLASMS, sf.FAMILY_RAS)),
            row("Breast cancer trial", pmid=6, mesh=NEO),
        ],
    )
    assert outcome.candidates == {}
    assert [m.pmid for m in outcome.control_pool] == [6]
    assert outcome.stats["family_ras_only_not_selected"] == 1
    assert outcome.stats["control_pool"] == 1


# -- counters (#77, #78) -----------------------------------------------------------------------


# traces: AC-10.1.6
def test_only_selected_pubtator_pmids_missing_from_pubmed_are_counted(
    world: sf.SelectionWorld,
) -> None:
    unselected = PubtatorEvidence(frozenset({9606}), True, False, False)
    selected = PubtatorEvidence(frozenset({9606}), True, False, True)
    outcome = paths_run(world, [], pubtator={998: selected, 999: unselected})
    assert outcome.stats["pubtator_selected_not_in_pubmed"] == 1


# traces: AC-10.1.7
def test_a_kept_chembl_document_absent_from_pubmed_is_counted(
    world: sf.SelectionWorld,
) -> None:
    flagged = ("CHEMBL9201",)
    unflagged = ("CHEMBL9203",)
    # no DOI, and the PMID is not in PubMed
    absent = ChemblDocument("D1", None, 777, 2021, flagged)
    by_doi = ChemblDocument("D2", "10.9/in.pubmed", 778, 2021, flagged)  # DOI is in
    by_pmid = ChemblDocument("D3", None, 5, 2021, flagged)  # PMID is in
    dropped = ChemblDocument("D4", None, 779, 2021, unflagged)  # not kept at all
    outcome = paths_run(
        world,
        [row("Breast cancer trial", pmid=5, mesh=NEO, doi="10.9/in.pubmed")],
        documents=[absent, by_doi, by_pmid, dropped],
    )
    assert outcome.stats["chembl_documents_not_in_pubmed"] == 1
    assert outcome.stats["chembl_documents_without_flagged_compound"] == 1


# -- ChEMBL extract and MeSH parse validation (#79, #80, #81) ----------------------------------


def chembl_rows(world: sf.SelectionWorld) -> list[dict[str, Any]]:
    return [json.loads(x) for x in world.chembl_data.splitlines() if x.strip()]


def as_bytes(rows: Iterable[Mapping[str, Any]]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


# traces: AC-10.1.7
def test_an_extract_missing_a_row_but_keeping_its_summary_is_refused(
    world: sf.SelectionWorld,
) -> None:
    rows = chembl_rows(world)
    first = next(i for i, r in enumerate(rows) if r["type"] == "compound")
    without = [r for i, r in enumerate(rows) if i != first]
    with pytest.raises(SelectionError, match="does not match its summary"):
        parse_chembl_extract(as_bytes(without))
    summary = {**rows[-1], "documents": rows[-1]["documents"] + 1}
    with pytest.raises(SelectionError, match="does not match its summary"):
        parse_chembl_extract(as_bytes([*rows[:-1], summary]))
    assert parse_chembl_extract(as_bytes(rows)).release  # the unchanged extract is fine


# traces: AC-10.1.7
def test_an_extract_without_a_release_or_a_summary_row_is_refused(
    world: sf.SelectionWorld,
) -> None:
    rows = chembl_rows(world)
    with pytest.raises(SelectionError, match="release or summary"):
        parse_chembl_extract(as_bytes(rows[1:]))
    with pytest.raises(SelectionError, match="release or summary"):
        parse_chembl_extract(as_bytes(rows[:-1]))


# traces: AC-10.1.8
def test_mesh_rows_need_a_summary_that_matches() -> None:
    body = {"type": "descriptor", "ui": "D1", "tree_numbers": ["C04"]}
    ok = as_bytes([body, {"type": "summary", "descriptors": 1}])
    assert len(list(mesh_rows(ok))) == 1
    with pytest.raises(SelectionError, match="no summary"):
        list(mesh_rows(as_bytes([body])))
    with pytest.raises(SelectionError, match="no summary"):
        list(mesh_rows(b""))
    with pytest.raises(SelectionError, match="does not match"):
        list(mesh_rows(as_bytes([body, {"type": "summary", "descriptors": 2}])))


# -- live citations: only the live version is read (#76) ---------------------------------------


def parsed(name: str, number: int, *rows: dict[str, Any]) -> ParsedFile:
    body = [{"type": "citation", **r} for r in rows]
    summary = {"type": "summary", "citations": len(body), "deletions": 0}
    return ParsedFile(name, number, as_bytes([*body, summary]))


# traces: AC-10.1.15
def test_only_the_live_version_of_a_pmid_is_yielded() -> None:
    old = parsed("pubmed26n0001.xml.gz", 1, {"pmid": 1, "version": 1, "mark": "old"})
    new = parsed("pubmed26n0002.xml.gz", 2, {"pmid": 1, "version": 2, "mark": "new"})
    resolved = resolve_citations([old, new])
    refs = [CitationFile(f.name, f.number, lambda f=f: f.data) for f in (old, new)]  # type: ignore[misc]
    assert [r["mark"] for r in live_citations(refs, resolved)] == ["new"]
    # two versions in one file: the later one is live
    both = parsed(
        "pubmed26n0003.xml.gz",
        3,
        {"pmid": 2, "version": 1, "mark": "v1"},
        {"pmid": 2, "version": 2, "mark": "v2"},
    )
    resolved = resolve_citations([both])
    ref = CitationFile(both.name, both.number, lambda: both.data)
    assert [r["mark"] for r in live_citations([ref], resolved)] == ["v2"]


# -- PMC decisions: a PMCID alone links a decision to a selected work (#91, #92, #93) -----------


def decision(
    work_id: str, pmcid: str | None, license_class: str = "CC BY"
) -> dict[str, Any]:
    return {
        "part": "fulltext",
        "work_id": work_id,
        "pmcid": pmcid,
        "license_class": license_class,
        "allowed": True,
        "reason": "x",
    }


# traces: AC-10.1.4
def test_a_decision_whose_pmcid_is_known_is_kept_though_its_pmid_is_not() -> None:
    kept, saw = relevant_decisions(
        lambda: [decision("PMID:999", "PMC1"), decision("PMID:998", "PMC2")],
        {"pmcid:PMC1"},
    )
    assert [d["work_id"] for d in kept] == ["PMID:999"] and saw


# traces: AC-10.1.4
def test_a_decision_under_another_pmid_with_a_selected_pmcid_conflicts_with_that_work(
    world: sf.SelectionWorld,
) -> None:
    def entry_of(extra: list[dict[str, Any]]) -> ManifestEntry:
        inputs = dataclasses.replace(
            sf.inputs_of(world), pmc_decisions=lambda: [*world.pmc_decisions, *extra]
        )
        return next(e for e in build_selection(inputs).entries if e.pmid == sf.MOUSE)

    assert entry_of([]).fulltext is not None
    assert entry_of([]).fulltext["allowed"] is True  # type: ignore[index]
    clash = entry_of([decision("PMID:999", "PMC9100001", "CC BY-NC")]).fulltext
    assert clash is not None and clash["allowed"] is False
    assert "conflicting licenses" in clash["reason"]


def manifest_with(
    world: sf.SelectionWorld, outcome: PathOutcome, **kw: Any
) -> Manifest:
    run = sf.selection_run(world)
    args: dict[str, Any] = {
        "cfg": world.cfg,
        "params": run.params,
        "term_list": world.term_list,
        "snapshot": world.snapshot,
        "chembl": run.chembl,
        "pmc_decisions": world.pmc_decisions,
    }
    args.update(kw)
    return build_manifest(outcome, **args)


# traces: AC-10.1.4
def test_a_chain_of_decisions_in_reverse_order_reconciles_to_the_selected_work(
    world: sf.SelectionWorld,
) -> None:
    base = sf.selection_run(world).outcome
    outcome = dataclasses.replace(
        base, candidates={5: Candidate(5, None, None, 2021, {PATH_PUBTATOR}, set())}
    )
    chain = [decision("PMC:PMC2", "PMC2"), decision("PMID:5", "PMC2")]
    for order in (chain, list(reversed(chain))):
        m = manifest_with(world, outcome, pmc_decisions=order)
        (e,) = m.corpus()
        assert e.work_id == "PMID:5" and e.pmcids == ("PMC2",)
        assert e.fulltext is not None and e.fulltext["pmcid"] == "PMC2"


# traces: AC-10.1.15
def test_pmc_lists_read_without_a_matching_row_still_need_the_file_list_date(
    world: sf.SelectionWorld,
) -> None:
    snap = dataclasses.replace(world.snapshot, pmc_oa_file_list_date=None)
    outcome = sf.selection_run(world).outcome
    with pytest.raises(ManifestError, match="PMC OA file-list date"):
        manifest_with(
            world, outcome, snapshot=snap, pmc_decisions=[], pmc_source_present=True
        )
    assert manifest_with(world, outcome, snapshot=snap, pmc_decisions=[]).header


# -- precision sample and report (#86 to #89) --------------------------------------------------


# traces: AC-10.1.2
def test_draw_returns_ascending_pmids() -> None:
    pool = set(range(1000, 1200))
    out = draw(pool, 15, seed=CONTROL_SEED, label="control")
    assert out == sorted(out) and len(out) == 15 and set(out) <= pool


def sample_of(*pmids: int) -> PrecisionSample:
    return PrecisionSample(1, len(pmids), len(pmids), tuple(pmids), "x")


def verdicts(pmids: list[int], relevant: list[bool]) -> list[Judgement]:
    pairs = zip(pmids, relevant, strict=True)
    return [Judgement(p, r, "owner", "2026-12-11") for p, r in pairs]


# traces: AC-10.1.14
def test_two_of_three_relevant_is_compared_exactly_against_the_minimum() -> None:
    sample = sample_of(1, 2, 3)
    judged = verdicts([1, 2, 3], [True, True, False])
    above = compute_precision(sample, judged, minimum=Decimal("0.66667"))
    below = compute_precision(sample, judged, minimum=Decimal("0.66666"))
    assert not above.meets_minimum
    assert below.meets_minimum


# traces: AC-10.1.14
def test_an_empty_sample_cannot_be_judged() -> None:
    with pytest.raises(JudgementError, match="nothing to judge"):
        compute_precision(sample_of(), [], minimum=Decimal("0.8"))


def entry(pmid: int, *paths: str) -> ManifestEntry:
    return ManifestEntry(
        f"PMID:{pmid}",
        ROLE_CORPUS,
        pmid,
        (pmid,),
        (),
        (),
        2021,
        tuple(sorted(paths)),
        (),
    )


# traces: AC-10.1.14
def test_a_record_found_by_both_path_2_paths_is_path_2_only() -> None:
    manifest = Manifest(
        {"selection_parameters_digest": "d", "term_list_version": "t"},
        (
            entry(1, PATH_MESH, PATH_TITLE_ABSTRACT),
            entry(2, PATH_MESH, PATH_CHEMBL),
            entry(3, PATH_TITLE_ABSTRACT),
        ),
        {},
    )
    assert [e.pmid for e in path2_only(manifest)] == [1, 3]
    assert build_report(manifest).record["path2_only"] == 2


# -- a duplicate PMID in the control pool is refused, in either order (QA run 3 L-a) ------------


def pool_outcome(world: sf.SelectionWorld, extra: list[PoolMember]) -> PathOutcome:
    base = sf.selection_run(world).outcome
    return dataclasses.replace(base, control_pool=[*base.control_pool, *extra])


# traces: AC-10.1.2
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "dups",
    [
        [
            PoolMember(900001, None, None, 2021),
            PoolMember(900001, "10.9/dup.a", None, 2021),
        ],
        [PoolMember(900002, None, None, 2021), PoolMember(900002, None, None, 2021)],
        [
            PoolMember(900003, "10.9/dup.b", None, 2021),
            PoolMember(900003, "10.9/dup.c", None, 2021),
        ],
    ],
    ids=["plain+linked", "plain+plain", "linked+linked"],
)
def test_a_duplicate_pmid_in_the_control_pool_is_refused(
    world: sf.SelectionWorld, dups: list[PoolMember], reverse: bool
) -> None:
    extra = list(reversed(dups)) if reverse else dups
    with pytest.raises(
        ManifestError, match=f"PMID {dups[0].pmid} is in the control pool"
    ):
        manifest_with(world, pool_outcome(world, extra))
    assert manifest_with(world, pool_outcome(world, dups[:1]))  # one of them is fine


# -- the soft hyphen is read both ways (QA L-b, owner decision 2026-12-10) ----------------------

SOFT = chr(0x00AD)


# traces: AC-10.1.8
def test_a_soft_hyphen_inside_a_compound_word_matches_the_hyphenated_reading(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row(f"Mutant KRAS{SOFT}mutant colorectal cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_a_soft_hyphen_inside_a_name_matches_the_joined_reading(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row(f"KR{SOFT}AS in lung cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_a_text_without_a_soft_hyphen_is_read_once_and_one_with_it_twice() -> None:
    assert len(citation_readings(row("KRAS in lung cancer"))) == 1
    both = citation_readings(row(f"KR{SOFT}AS{SOFT}x"))
    assert both == ("KRASx", "KR-AS-x")


# traces: AC-10.1.8
def test_evidence_from_the_two_readings_is_pooled(matcher: Path2Matcher) -> None:
    """Chosen semantics: each kind of evidence (KRAS, compound, variant, cancer word) counts
    when either reading has it, and the rules then run once on the pooled evidence. Here the
    KRAS term exists only in the joined reading and the cancer word only in the hyphenated
    one; neither reading alone selects the record, the pooled evidence does (same record,
    so combining is accepted)."""
    text = f"KR{SOFT}AS and tumor{SOFT}marker"
    assert matcher.evaluate(row("KRAS and tumormarker")).paths == frozenset()
    assert matcher.evaluate(row("KR-AS and tumor-marker")).paths == frozenset()
    assert matcher.evaluate(row(text)).paths == {PATH_TITLE_ABSTRACT}

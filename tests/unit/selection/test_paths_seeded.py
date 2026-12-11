"""The seeded records through Paths 1 to 3 (AC-10.1.6, AC-10.1.7, AC-10.1.8, AC-10.1.9,
AC-10.1.14 family-level RAS), and the Path-2 precision sample (AC-10.1.14).

The owner's precision judgement is a documented manual check (see
``kras.selection.precision_sample``). The judgements below are synthetic inputs that exercise
the arithmetic and the refusals; they say nothing about the real selection precision.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from kras.selection.manifest import Manifest, ManifestEntry
from kras.selection.paths import (
    PATH_CHEMBL,
    PATH_MESH,
    PATH_PUBTATOR,
    PATH_TITLE_ABSTRACT,
    Path2Matcher,
    live_citations,
)
from kras.selection.precision_sample import (
    Judgement,
    JudgementError,
    compute_precision,
    draw_precision_sample,
    parse_judgements,
    path2_only,
    precision_settings,
    sample_sheet,
)
from tests.support import selection_files as sf


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def manifest(world: sf.SelectionWorld) -> Manifest:
    return sf.build(world)


def entry(manifest: Manifest, pmid: int) -> ManifestEntry | None:
    found = [e for e in manifest.entries if e.pmid == pmid]
    return found[0] if found else None


def selected_pmids(manifest: Manifest) -> set[int]:
    return {p for e in manifest.corpus() for p in e.pmids}


# traces: AC-10.1.6
def test_mouse_kras_cancer_paper_is_selected_with_its_species(
    manifest: Manifest,
) -> None:
    e = entry(manifest, sf.MOUSE)
    assert e is not None and e.role == "corpus"
    assert e.paths == (PATH_PUBTATOR,)
    assert e.species == (10090,)  # NCBIGene:16653 is mouse


# traces: AC-10.1.7
def test_mek_inhibitor_with_cancer_and_no_kras_is_selected_by_no_path(
    manifest: Manifest,
) -> None:
    assert sf.MEK not in selected_pmids(manifest)


# traces: AC-10.1.8
def test_k_ras_with_neoplasms_is_selected_without_a_pubtator_annotation(
    manifest: Manifest,
) -> None:
    e = entry(manifest, sf.K_RAS)
    assert e is not None
    assert PATH_TITLE_ABSTRACT in e.paths
    assert 10090 in e.species  # "K-Ras" is the mouse form in the term list


# traces: AC-10.1.8
def test_the_k_ras_record_itself_is_selected_by_path_2_without_the_merged_duplicate(
    world: sf.SelectionWorld,
) -> None:
    """The merged entry also carries the duplicate (300012, PubTator KRAS), so assert on
    the Path 2 result of the K_RAS citation alone."""
    params = sf.make_params(world)
    matcher = Path2Matcher(world.term_list, params)
    rows = [
        r
        for f in sf.citation_files(world)
        for r in live_citations([f], world.resolved)
        if r["pmid"] == sf.K_RAS
    ]
    assert len(rows) == 1
    r = matcher.evaluate(rows[0])
    assert r.paths == {PATH_TITLE_ABSTRACT}
    assert r.species == {10090}


# traces: AC-10.1.8
def test_kras_mesh_term_plus_a_cancer_term_is_selected_by_the_mesh_path(
    manifest: Manifest,
) -> None:
    e = entry(manifest, sf.KRAS_MESH)
    assert e is not None and e.paths == (PATH_MESH,)


# traces: AC-10.1.8
def test_g12c_alone_is_not_selected(manifest: Manifest) -> None:
    assert sf.G12C not in selected_pmids(manifest)


# traces: AC-10.1.14
def test_family_level_ras_descriptor_only_is_not_selected(manifest: Manifest) -> None:
    assert sf.FAMILY not in selected_pmids(manifest)
    assert manifest.stats["family_ras_only_not_selected"] == 1


# traces: AC-10.1.7
def test_flagged_compound_in_the_abstract_selects_with_cancer(
    manifest: Manifest,
) -> None:
    e = entry(manifest, sf.COMPOUND)
    assert e is not None
    assert set(e.paths) == {PATH_TITLE_ABSTRACT, PATH_CHEMBL}


# traces: AC-10.1.7
def test_chembl_document_with_only_an_unflagged_compound_is_not_selected_by_path_3(
    manifest: Manifest,
) -> None:
    assert sf.UNFLAGGED_DOC not in selected_pmids(manifest)
    assert manifest.stats["chembl_documents_without_flagged_compound"] >= 1
    # but it is KRAS-related, so it is not a control document either
    assert sf.UNFLAGGED_DOC not in {e.pmid for e in manifest.control()}


# traces: AC-10.1.7
def test_chembl_document_matched_by_doi_through_a_flagged_compound(
    manifest: Manifest,
) -> None:
    e = entry(manifest, sf.CHEMBL_DOI)
    assert e is not None and e.paths == (PATH_CHEMBL,)


# traces: AC-10.1.5
def test_window_deletions_and_missing_years(manifest: Manifest) -> None:
    chosen = selected_pmids(manifest)
    assert not {sf.OLD, sf.DELETED, sf.NO_YEAR} & chosen
    assert manifest.stats["excluded_outside_window"] == 1
    assert manifest.stats["excluded_no_year"] == 1


# traces: AC-10.1.15
def test_duplicates_merge_through_pmid_pmcid_doi(manifest: Manifest) -> None:
    e = entry(manifest, sf.K_RAS)
    assert e is not None
    assert e.pmids == (sf.K_RAS, sf.DUPLICATE)
    assert e.dois == ("10.0000/sel.300003",)  # the upper-case DOI merged in lower case
    assert set(e.paths) == {PATH_TITLE_ABSTRACT, PATH_PUBTATOR}
    assert set(e.species) == {9606, 10090}
    assert entry(manifest, sf.DUPLICATE) is None
    assert manifest.stats["duplicates_merged"] == 1


# traces: AC-10.1.9
def test_every_entry_lists_its_paths_and_control_documents_have_none(
    manifest: Manifest,
) -> None:
    assert all(e.paths for e in manifest.corpus())
    assert all(e.paths == () and e.species == () for e in manifest.control())


# --- AC-10.1.14: the Path-2-only precision sample ------------------------------------------


# traces: AC-10.1.14, AC-11.1.1
def test_size_and_threshold_come_from_the_configuration(
    world: sf.SelectionWorld,
) -> None:
    assert precision_settings(world.cfg) == (100, Decimal("0.80"))


# traces: AC-10.1.14
def test_sample_is_seeded_configurable_and_path2_only(manifest: Manifest) -> None:
    pool = {e.pmid for e in path2_only(manifest)}
    # the PubTator-found and ChEMBL-found records are not Path-2-only
    assert len(pool) == 16 and not {sf.MOUSE, sf.COMPOUND} & pool
    assert sf.KRAS_MESH in pool
    a = draw_precision_sample(manifest, size=5)
    b = draw_precision_sample(manifest, size=5)
    other = draw_precision_sample(manifest, size=5, seed=1)
    assert a == b and len(a.pmids) == 5 and set(a.pmids) <= pool and not a.short
    assert other.pmids != a.pmids
    assert a.manifest_sha256 == manifest.sha256
    # the configured size is larger than the pool: everything is sampled and it says so
    big = draw_precision_sample(manifest, size=100)
    assert set(big.pmids) == pool and big.short and big.requested == 100
    with pytest.raises(ValueError, match="at least 1"):
        draw_precision_sample(manifest, size=0)


# traces: AC-10.1.14
def test_sample_sheet_shows_title_and_abstract_and_needs_every_citation(
    world: sf.SelectionWorld, manifest: Manifest
) -> None:
    sample = draw_precision_sample(manifest, size=3)
    cites = list(live_citations(sf.citation_files(world), world.resolved))
    rows = [json.loads(x) for x in sample_sheet(sample, manifest, cites).splitlines()]
    head = rows[0]
    assert head["type"] == "header" and head["drawn"] == 3
    assert head["seed"] == sample.seed and head["short_sample"] is False
    items = rows[1:]
    assert [i["pmid"] for i in items] == list(sample.pmids)
    assert all(i["title"] and i["paths"] for i in items)
    with pytest.raises(JudgementError, match="no citation"):
        sample_sheet(sample, manifest, cites[:1])


def lines(*rows: object) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def judged(pmid: int, relevant: bool) -> dict[str, object]:
    return {
        "pmid": pmid,
        "relevant": relevant,
        "judge": "owner",
        "judged_on": "2026-12-11",
    }


def verdicts(pmids: list[int], relevant: list[bool]) -> list[Judgement]:
    pairs = zip(pmids, relevant, strict=True)
    return [Judgement(p, r, "owner", "2026-12-11") for p, r in pairs]


# traces: AC-10.1.14
def test_judgement_file_is_strict() -> None:
    ok = parse_judgements(lines(judged(1, True), judged(2, False)))
    assert ok == [
        Judgement(1, True, "owner", "2026-12-11"),
        Judgement(2, False, "owner", "2026-12-11"),
    ]
    bad = [
        (b"not json\n", "not JSON"),
        (lines({**judged(1, True), "note": "x"}), "exactly"),
        (lines({"pmid": 1}), "exactly"),
        (lines({**judged(1, True), "relevant": "yes"}), "true or false"),
        (lines({**judged(1, True), "relevant": 1}), "true or false"),
        (lines({**judged(1, True), "pmid": True}), "integer"),
        (lines({**judged(1, True), "pmid": "1"}), "integer"),
        (lines({**judged(1, True), "judge": "  "}), "judge is empty"),
        (lines({**judged(1, True), "judged_on": "11/12/2026"}), "YYYY-MM-DD"),
        (lines({**judged(1, True), "judged_on": "2026-13-40"}), "not a date"),
        (lines([1, 2]), "exactly"),
    ]
    for data, message in bad:
        with pytest.raises(JudgementError, match=message):
            parse_judgements(data)


# traces: AC-10.1.14
def test_precision_is_relevant_over_judged_against_the_configured_minimum(
    manifest: Manifest,
) -> None:
    sample = draw_precision_sample(manifest, size=5)
    p = list(sample.pmids)
    minimum = Decimal("0.80")
    four_of_five = verdicts(p, [False, True, True, True, True])
    met = compute_precision(sample, four_of_five, minimum=minimum)
    # synthetic arithmetic check: 4 of 5 is exactly the minimum
    assert (met.judged, met.relevant, met.precision) == (5, 4, Decimal("0.8000"))
    assert met.meets_minimum and met.to_record()["action"] == "none"
    three_of_five = verdicts(p, [True, True, True, False, False])
    missed = compute_precision(sample, three_of_five, minimum=minimum)
    assert missed.precision == Decimal("0.6000") and not missed.meets_minimum
    assert "tighten the Path 2 terms" in missed.to_record()["action"]
    # a threshold just above 4/5 is not met (compared exactly, not on the rounded value)
    above = compute_precision(sample, four_of_five, minimum=Decimal("0.8001"))
    assert not above.meets_minimum


# traces: AC-10.1.14
def test_incomplete_duplicate_foreign_or_missing_judgements_are_refused(
    manifest: Manifest,
) -> None:
    sample = draw_precision_sample(manifest, size=3)
    a, b, c = sample.pmids
    full = verdicts([a, b, c], [True, True, True])
    foreign = Judgement(1, True, "owner", "2026-12-11")
    minimum = Decimal("0.80")
    with pytest.raises(JudgementError, match="not judged"):
        compute_precision(sample, full[:2], minimum=minimum)
    with pytest.raises(JudgementError, match="more than once"):
        compute_precision(sample, [*full, full[0]], minimum=minimum)
    with pytest.raises(JudgementError, match="not in the sample"):
        compute_precision(sample, [*full, foreign], minimum=minimum)
    with pytest.raises(JudgementError, match="not judged"):
        compute_precision(sample, [], minimum=minimum)

"""WU18 QA run 1, round 2: path attribution, text normalisation, lazy loading, the control pool
against a brute-force reference, and the manifest edge cases."""

from __future__ import annotations

import dataclasses
import gc
import sys
import tracemalloc
from collections.abc import Iterable, Mapping
from typing import Any

import pytest

from kras.selection.control_sample import CONTROL_SEED, ControlSampleError, rank_key
from kras.selection.manifest import (
    IdentityMap,
    Manifest,
    build_manifest,
    known_nodes,
    reconcile_fulltext,
    relevant_decisions,
)
from kras.selection.paths import (
    PATH_MESH,
    PATH_TITLE_ABSTRACT,
    Candidate,
    CitationFile,
    Path2Matcher,
    PathOutcome,
    PoolMember,
    PubtatorEvidence,
    citation_text,
    kras_gene_taxa,
    live_citations,
    parse_chembl_extract,
    run_paths,
    scan_pubtator,
)
from kras.selection.report import build_report
from kras.selection.run import build_selection
from tests.support import selection_files as sf

NBH = chr(0x2011)  # non-breaking hyphen
HYPHEN = chr(0x2010)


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
) -> dict[str, Any]:
    return {
        "pmid": pmid,
        "version": 1,
        "title": {"text": title},
        "abstract": {"parts": [{"text": abstract}] if abstract else []},
        "mesh_descriptors": [{"ui": u} for u in mesh],
        "supplementary_concepts": [{"ui": u} for u in suppl],
        "pub_year": year,
        "article_ids": {},
    }


# -- Path 2 attribution and text matching (L10, L11, M7) --------------------------------------


# traces: AC-10.1.8
def test_family_ras_heading_with_a_kras_term_is_credited_to_both_paths(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(
        row(
            "KRAS signalling in lung cancer",
            mesh=(sf.NEOPLASMS, sf.FAMILY_RAS),
        )
    )
    assert r.paths == {PATH_TITLE_ABSTRACT, PATH_MESH}


# traces: AC-10.1.8
def test_family_ras_heading_without_a_kras_term_selects_nothing(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(
        row("RAS proteins in cancer", mesh=(sf.NEOPLASMS, sf.FAMILY_RAS))
    )
    assert r.paths == frozenset() and r.family_ras_only


# traces: AC-10.1.8
def test_a_text_term_without_the_family_heading_is_title_abstract_only(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("KRAS in lung cancer", mesh=(sf.NEOPLASMS,)))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_g12c_with_a_kras_term_is_selected(matcher: Path2Matcher) -> None:
    r = matcher.evaluate(row("KRAS G12C in lung cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT} and not r.variant_only


# traces: AC-10.1.7, AC-10.1.8
def test_g12c_with_a_flagged_compound_is_selected(matcher: Path2Matcher) -> None:
    r = matcher.evaluate(row("Sotorasib against G12C tumours"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
@pytest.mark.parametrize(
    "dash",
    [NBH, HYPHEN, chr(0x2012), chr(0x2013), chr(0x2212), "-"],
    ids=["U+2011", "U+2010", "U+2012", "U+2013", "U+2212", "ascii"],
)
def test_unicode_dashes_in_a_kras_name_match(matcher: Path2Matcher, dash: str) -> None:
    """The text is normalised (U+2010 to U+2013 and U+2212 become ``-``) rather than the term
    regexes widened, so every term benefits."""
    r = matcher.evaluate(row(f"Mutant K{dash}Ras in colorectal cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_a_soft_hyphen_is_removed_from_the_text(matcher: Path2Matcher) -> None:
    soft = chr(0x00AD)
    assert citation_text(row(f"KR{soft}AS")) == "KRAS"
    r = matcher.evaluate(row(f"Mutant KR{soft}AS in colorectal cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
@pytest.mark.parametrize(
    "plural",
    ["leukemias", "lymphomas", "melanomas", "sarcomas", "gliomas", "myelomas"],
)
def test_plural_cancer_words_count_as_cancer_terms(
    matcher: Path2Matcher, plural: str
) -> None:
    assert matcher.evaluate(row(f"KRAS in {plural}")).paths == {PATH_TITLE_ABSTRACT}


# -- the year is checked before Path 2 (L13) --------------------------------------------------


class CountingMatcher(Path2Matcher):
    seen: list[int]

    def evaluate(self, row: Mapping[str, Any]) -> Any:
        if not hasattr(self, "seen"):
            self.seen = []
        self.seen.append(int(row["pmid"]))
        return super().evaluate(row)


# traces: AC-10.1.1
def test_records_outside_the_window_or_without_a_year_never_reach_path_2(
    world: sf.SelectionWorld,
) -> None:
    params = sf.make_params(world)
    matcher = CountingMatcher(world.term_list, params)
    citations = [
        row("KRAS in cancer", pmid=1, year=2021),
        row("KRAS in cancer", pmid=2, year=params.date_window_start_year - 1),
        row("KRAS in cancer", pmid=3, year=None),
        row("KRAS in cancer", pmid=4, year=2010),
        # not selected by any path, and outside the window: counted under the new meaning
        # (every live record outside the window), not under the old one (selected ones only)
        row("A cardiology trial", pmid=5, year=2000),
        row("A cardiology trial", pmid=6, year=None),
    ]
    outcome = run_paths(
        citations,
        matcher=matcher,
        params=params,
        pubtator={},
        chembl_documents=[],
    )
    assert matcher.seen == [1]
    assert sorted(outcome.candidates) == [1]
    assert outcome.stats["excluded_outside_window"] == 3
    assert outcome.stats["excluded_no_year"] == 2
    assert outcome.stats["citations_scanned"] == 6


# -- lazy citation files (H3) -----------------------------------------------------------------


# traces: AC-10.1.1
def test_citation_files_are_loaded_one_at_a_time_in_number_order(
    world: sf.SelectionWorld,
) -> None:
    log: list[str] = []

    def lazy(pf: Any) -> CitationFile:
        def load() -> bytes:
            log.append(pf.name)
            return bytes(pf.data)

        return CitationFile(pf.name, pf.number, load)

    refs = [lazy(pf) for pf in reversed(world.files)]  # handed over out of order
    assert log == []
    live = live_citations(refs, world.resolved)
    assert log == []  # a generator: nothing is read yet
    first = next(live)
    ordered = sorted(world.files, key=lambda p: p.number)
    assert log == [ordered[0].name]  # only the first file, though the second exists
    assert first["type"] == "citation"
    list(live)
    assert log == [p.name for p in ordered]


# -- the control pool against a brute-force reference (H4) ------------------------------------


def reference_control(
    pool: list[PoolMember], excluded: set[str], corpus_size: int, seed: int
) -> tuple[int, list[int]]:
    """Pool size after merging and the drawn representatives, by the plain definition."""
    members = [
        m for m in pool if not excluded & set(IdentityMap.nodes(m.pmid, m.pmcid, m.doi))
    ]
    groups: list[tuple[set[str], set[int]]] = []
    for m in members:
        ids = set(IdentityMap.nodes(None, m.pmcid, m.doi))
        merged_ids, merged_pmids = set(ids), {m.pmid}
        rest = []
        for g_ids, g_pmids in groups:
            if g_ids & merged_ids:
                merged_ids |= g_ids
                merged_pmids |= g_pmids
            else:
                rest.append((g_ids, g_pmids))
        groups = [*rest, (merged_ids, merged_pmids)]
    reps = sorted(min(p) for _, p in groups)
    k = (corpus_size + 10) // 20
    chosen = sorted(sorted(reps, key=lambda p: rank_key("control", seed, p))[:k])
    return len(reps), chosen


def synthetic_pool() -> list[PoolMember]:
    pool: list[PoolMember] = []
    for i in range(60):
        pool.append(PoolMember(700000 + i, f"10.9/pool.{i}", None, 2021))
    # duplicates: same DOI under another PMID, same PMCID, and a chain of three
    pool.append(PoolMember(700100, "10.9/pool.3", None, 2021))
    pool.append(PoolMember(700101, None, "PMC7001", 2021))
    pool.append(PoolMember(700102, "10.9/pool.9", "PMC7001", 2021))
    pool.append(PoolMember(700103, "10.9/POOL.9", None, 2021))
    return pool


def bigger_outcome(
    world: sf.SelectionWorld, extra_pool: Iterable[PoolMember] = ()
) -> PathOutcome:
    run = sf.selection_run(world)
    candidates = dict(run.outcome.candidates)
    for i in range(200):  # a corpus big enough for a sample of several documents
        pmid = 800000 + i
        candidates[pmid] = Candidate(pmid, None, None, 2021, {"pubtator"}, set())
    return dataclasses.replace(
        run.outcome,
        candidates=candidates,
        control_pool=[*synthetic_pool(), *extra_pool],
    )


def manifest_for(world: sf.SelectionWorld, outcome: PathOutcome, **kw: Any) -> Manifest:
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


# traces: AC-10.1.2
def test_control_sample_equals_a_brute_force_draw_on_a_pool_with_duplicates(
    world: sf.SelectionWorld,
) -> None:
    outcome = bigger_outcome(world)
    manifest = manifest_for(world, outcome)
    run = sf.selection_run(world)
    selected = known_nodes(outcome, run.chembl)
    size, expected = reference_control(
        outcome.control_pool, selected, manifest.header["corpus_size"], CONTROL_SEED
    )
    assert manifest.header["control_sample"]["pool_size"] == size
    assert manifest.header["control_sample"]["size"] == len(expected) > 5
    assert [e.pmid for e in manifest.control()] == expected
    assert size == 60 - 0  # 64 members, 4 duplicates merged into existing works


# traces: AC-10.1.2
def test_pool_members_that_share_a_doi_or_pmcid_merge_into_one_work(
    world: sf.SelectionWorld,
) -> None:
    base_header = manifest_for(world, bigger_outcome(world)).header
    base = base_header["control_sample"]["pool_size"]
    more = [
        PoolMember(710001, "10.9/new.one", None, 2021),
        PoolMember(710002, "10.9/NEW.ONE", None, 2021),  # same DOI, other case
        PoolMember(710003, None, "PMC7100", 2021),
        PoolMember(710004, None, "pmc7100", 2021),  # same PMCID
    ]
    after = manifest_for(world, bigger_outcome(world, more)).header["control_sample"]
    assert after["pool_size"] == base + 2


# traces: AC-10.1.2
def test_pool_members_sharing_an_identifier_with_a_corpus_work_are_excluded(
    world: sf.SelectionWorld,
) -> None:
    base = manifest_for(world, bigger_outcome(world))
    # K_RAS (corpus) has DOI 10.0000/sel.300003 and PMC9100003; MOUSE has PMC9100001
    clash = [
        PoolMember(720001, "10.0000/sel.300003", None, 2021),
        PoolMember(720002, None, "PMC9100001", 2021),
    ]
    after = manifest_for(world, bigger_outcome(world, clash))
    assert (
        after.header["control_sample"]["pool_size"]
        == base.header["control_sample"]["pool_size"]
    )
    assert not {720001, 720002} & {e.pmid for e in after.control()}


# traces: AC-10.1.2
def test_a_pool_too_small_for_the_sample_fails_the_manifest(
    world: sf.SelectionWorld,
) -> None:
    outcome = dataclasses.replace(bigger_outcome(world), control_pool=[])
    with pytest.raises(ControlSampleError, match="pool of 0"):
        manifest_for(world, outcome)


# traces: AC-10.1.2, AC-10.1.9
def test_an_empty_corpus_gives_an_empty_manifest_and_report(
    world: sf.SelectionWorld,
) -> None:
    outcome = dataclasses.replace(sf.selection_run(world).outcome, candidates={})
    manifest = manifest_for(world, outcome)
    assert manifest.header["corpus_size"] == 0
    assert manifest.header["control_sample"]["size"] == 0
    assert manifest.entries == ()
    report = build_report(manifest).record
    assert report["corpus_size"] == 0 and report["control_size"] == 0
    assert report["overlap"] == [] and report["path2_only"] == 0
    assert all(n == 0 for n in report["per_path"].values())
    assert build_report(manifest).render().startswith("Corpus: 0 documents")


# traces: AC-10.1.15
def test_the_citation_order_does_not_change_the_manifest(
    world: sf.SelectionWorld,
) -> None:
    run = sf.selection_run(world)
    pubtator, _ = scan_pubtator(
        world.pubtator_lines,
        kras_genes=kras_gene_taxa(world.reader),
        cancer_descriptors=run.params.mesh.cancer_descriptors,
        params=run.params,
        term_list=world.term_list,
    )
    chembl = parse_chembl_extract(world.chembl_data)
    cites = list(live_citations(sf.citation_files(world), world.resolved))
    shuffled = [*cites[1::2], *reversed(cites[0::2])]
    assert shuffled != cites
    outcome = run_paths(
        shuffled,
        matcher=Path2Matcher(world.term_list, run.params),
        params=run.params,
        pubtator=pubtator,
        chembl_documents=chembl.documents,
    )
    assert manifest_for(world, outcome).to_bytes() == sf.build(world).to_bytes()


# -- PMC decisions are filtered while streaming (H4) ------------------------------------------


def decision(work_id: str, pmcid: str | None) -> dict[str, Any]:
    return {
        "part": "fulltext",
        "work_id": work_id,
        "pmcid": pmcid,
        "license_class": "CC BY",
        "allowed": True,
        "reason": "x",
    }


# traces: AC-10.1.4
def test_only_touching_decisions_are_kept_and_chains_are_followed() -> None:
    rows = [
        decision("PMID:5", "PMC1"),  # touches the selected PMID 5
        decision("PMC:PMC1", "PMC1"),  # reaches the selection through the row above
        decision("PMID:99", "PMC99"),  # unrelated
        decision("PMC:PMC77", "PMC77"),  # unrelated
        decision("odd-key", None),  # not a decision key
    ]
    calls: list[int] = []

    def source() -> Iterable[Mapping[str, Any]]:
        calls.append(1)
        yield from rows

    kept, saw_any = relevant_decisions(source, {"pmid:5"})
    assert [d["work_id"] for d in kept] == ["PMID:5", "PMC:PMC1"]
    assert saw_any and len(calls) >= 2  # the chain needed a second round
    none, saw = relevant_decisions(lambda: iter(()), {"pmid:5"})
    assert none == [] and not saw


# traces: AC-10.1.4
def test_filtering_the_decisions_does_not_change_the_manifest(
    world: sf.SelectionWorld,
) -> None:
    noise = [decision(f"PMID:{900000 + i}", f"PMC{900000 + i}") for i in range(500)]
    outcome = sf.selection_run(world).outcome
    full = manifest_for(world, outcome)  # every real decision, held in full
    extra = dataclasses.replace(
        sf.inputs_of(world), pmc_decisions=lambda: [*world.pmc_decisions, *noise]
    )
    assert build_selection(extra).to_bytes() == full.to_bytes()
    kept, _ = relevant_decisions(
        lambda: [*world.pmc_decisions, *noise],
        known_nodes(outcome, sf.selection_run(world).chembl),
    )
    assert len(kept) < len(world.pmc_decisions) + len(noise)
    assert not any(str(d["work_id"]).startswith("PMID:9") for d in kept)


# -- licence conflicts are counted explicitly (L12) -------------------------------------------


# traces: AC-10.1.4
def test_conflicts_are_counted_and_a_plain_refusal_is_not_a_conflict() -> None:
    ident = IdentityMap()
    ident.link(pmid=5, pmcid="PMC1")
    agree = [decision("PMID:5", "PMC1")]
    assert reconcile_fulltext(agree, ident).conflicts == frozenset()
    refused = [
        {**decision("PMID:5", "PMC1"), "license_class": "UNKNOWN", "allowed": False}
    ]
    out = reconcile_fulltext(refused, ident)
    assert out["PMID:5"]["allowed"] is False and out.conflicts == frozenset()
    clash = [
        decision("PMID:5", "PMC1"),
        {**decision("PMC:PMC1", "PMC1"), "license_class": "CC BY-NC"},
    ]
    assert reconcile_fulltext(clash, ident).conflicts == frozenset({"PMID:5"})


# -- the memory bound of the control pool (H4, owner decision 2026-12-10) ----------------------

# Measured 254 bytes for a typical record (object plus its field values, CPython 64-bit);
# the ceiling is about 25% above. Stated in the ``kras.selection.run`` docstring.
POOL_RECORD_CEILING = 320


# traces: AC-10.1.2
def test_per_record_objects_are_slotted_and_a_pool_member_stays_under_its_ceiling() -> (
    None
):
    member = PoolMember(38_123_456, "10.1016/j.cell.2021.05.012", "PMC8123456", 2021)
    others = (
        Candidate(1, None, None, 2021),
        PubtatorEvidence(frozenset({9606}), True, False, True),
        member,
    )
    for obj in others:
        assert not hasattr(obj, "__dict__"), type(obj).__name__
    fields = (member.pmid, member.doi, member.pmcid, member.year)
    size = sys.getsizeof(member) + sum(sys.getsizeof(v) for v in fields)
    print(f"pool member bytes: {size}")
    assert size <= POOL_RECORD_CEILING


POOL_PEAK_MEMBERS = 20_000
# Extra peak per pool member in ``build_manifest``, beyond the pool itself, by tracemalloc:
# 664.2 bytes before the QA run 2 fix, 294.0 after, 320.2 with the duplicate-PMID check
# (round 4); the ceiling is about 25% above 320.
POOL_PEAK_CEILING = 400


def synthetic_big_pool(n: int) -> list[PoolMember]:
    """``n`` members, 30% with a PMCID or a DOI, and a few duplicates (a member that repeats
    the DOI of the one nine places before it)."""
    pool: list[PoolMember] = []
    for i in range(n):
        kind = i % 10
        doi = f"10.1234/j.pool.{i}" if kind in (0, 2) else None
        pmcid = f"PMC{7_000_000 + i}" if kind in (1, 2) else None
        if i % 1000 == 999:
            doi = f"10.1234/j.pool.{i - 9}"
        pool.append(PoolMember(5_000_000 + i, doi, pmcid, 2021))
    return pool


# traces: AC-10.1.2
def test_the_control_step_peak_memory_per_pool_member_stays_under_its_ceiling(
    world: sf.SelectionWorld,
) -> None:
    run = sf.selection_run(world)
    outcome = dataclasses.replace(
        bigger_outcome(world), control_pool=synthetic_big_pool(POOL_PEAK_MEMBERS)
    )
    gc.collect()
    tracemalloc.start()
    try:
        baseline = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        manifest = build_manifest(
            outcome,
            cfg=world.cfg,
            params=run.params,
            term_list=world.term_list,
            snapshot=world.snapshot,
            chembl=run.chembl,
            pmc_decisions=world.pmc_decisions,
        )
        peak = tracemalloc.get_traced_memory()[1] - baseline
    finally:
        tracemalloc.stop()
    per_member = peak / POOL_PEAK_MEMBERS
    print(f"peak bytes per pool member: {per_member:.1f}")
    assert manifest.header["control_sample"]["pool_size"] == 19_980  # 20 merged away
    assert per_member <= POOL_PEAK_CEILING


# -- malformed PubTator lines are counted in the stats and the report --------------------------


# traces: AC-10.1.6, AC-10.1.9
def test_a_malformed_pubtator_line_is_counted_in_the_stats_and_the_report(
    world: sf.SelectionWorld,
) -> None:
    clean = sf.build(world)
    assert clean.stats["pubtator_malformed_lines"] == 0
    inputs = dataclasses.replace(
        sf.inputs_of(world),
        pubtator_lines=[*world.pubtator_lines, "not a pubtator row\n"],
    )
    manifest = build_selection(inputs)
    assert manifest.stats["pubtator_malformed_lines"] == 1
    record = build_report(manifest).record
    assert record["not_selected"]["pubtator_malformed_lines"] == 1

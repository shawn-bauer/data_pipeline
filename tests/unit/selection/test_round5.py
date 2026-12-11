"""WU18 mutation run 2 survivors and QA run 4 Lows (round 5): soft-hyphen readings per kind of
evidence, masking in shared coordinates, species for gap spellings, and term validation."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from kras.selection.paths import (
    PATH_TITLE_ABSTRACT,
    Path2Matcher,
    PathOutcome,
    SelectionError,
    _word_regex,
    run_paths,
)
from tests.support import selection_files as sf

SOFT = chr(0x00AD)
NEO = (sf.NEOPLASMS,)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def matcher(world: sf.SelectionWorld) -> Path2Matcher:
    return Path2Matcher(world.term_list, sf.make_params(world))


def row(title: str, *, mesh: tuple[str, ...] = (), pmid: int = 1) -> dict[str, Any]:
    return {
        "pmid": pmid,
        "version": 1,
        "title": {"text": title},
        "abstract": {"parts": []},
        "mesh_descriptors": [{"ui": u} for u in mesh],
        "supplementary_concepts": [],
        "pub_year": 2021,
        "article_ids": {},
    }


def paths_run(world: sf.SelectionWorld, citations: list[dict[str, Any]]) -> PathOutcome:
    params = sf.make_params(world)
    return run_paths(
        citations,
        matcher=Path2Matcher(world.term_list, params),
        params=params,
        pubtator={},
        chembl_documents=[],
    )


# -- a soft hyphen splits one kind of evidence at a time (N10, N11, N12) ------------------------


# traces: AC-10.1.7, AC-10.1.8
def test_a_compound_name_split_by_a_soft_hyphen_is_found(matcher: Path2Matcher) -> None:
    r = matcher.evaluate(row(f"sotora{SOFT}sib in lung cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_a_variant_split_by_a_soft_hyphen_is_a_variant_signal_not_a_control(
    world: sf.SelectionWorld, matcher: Path2Matcher
) -> None:
    title = f"The G1{SOFT}2C substitution in lung cancer"
    r = matcher.evaluate(row(title, mesh=NEO))
    assert r.paths == frozenset() and r.variant_only and r.kras_signal
    outcome = paths_run(world, [row(title, mesh=NEO)])
    assert outcome.candidates == {} and outcome.control_pool == []


# traces: AC-10.1.8
def test_a_cancer_word_split_by_a_soft_hyphen_is_found(matcher: Path2Matcher) -> None:
    r = matcher.evaluate(row(f"KRAS in lung carci{SOFT}noma"))
    assert r.paths == {PATH_TITLE_ABSTRACT} and r.oncology


# -- masked gene-name expansions (N15) ------------------------------------------------------------


# traces: AC-10.1.8
@pytest.mark.parametrize(
    "title",
    [
        "The Kirsten rat sarcoma viral oncogene homolog (KRAS) signalling",
        "Kirsten rat sarcoma viral oncogene homolog signalling",
        "Harvey rat sarcoma viral oncogene homolog signalling with KRAS",
        "KRAS, the Kirsten rat sarcoma",  # the masked phrase ends the text
    ],
)
def test_a_gene_name_expansion_is_not_cancer_evidence(
    matcher: Path2Matcher, title: str
) -> None:
    r = matcher.evaluate(row(title))
    assert r.paths == frozenset() and not r.oncology and r.kras_signal


# -- masking in shared coordinates (QA run 4 #1) ----------------------------------------------


# traces: AC-10.1.8
@pytest.mark.parametrize(
    "phrase",
    [
        f"Kir{SOFT}sten rat sarcoma",
        f"tumor ne{SOFT}crosis factor",
        f"tumo{SOFT}r necrosis factor",
        f"Harvey rat sar{SOFT}coma",
    ],
)
def test_a_soft_hyphen_inside_a_masked_phrase_does_not_defeat_the_mask(
    matcher: Path2Matcher, phrase: str
) -> None:
    r = matcher.evaluate(row(f"{phrase} and KRAS"))
    assert r.paths == frozenset() and not r.oncology


# traces: AC-10.1.8
def test_a_real_cancer_word_elsewhere_still_counts_next_to_a_split_phrase(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row(f"tumor ne{SOFT}crosis factor and KRAS in lung cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT}
    both = matcher.evaluate(
        row(f"Kir{SOFT}sten rat sarcoma and tumor growth with KRAS")
    )
    assert both.paths == {PATH_TITLE_ABSTRACT}


# -- species for gap spellings (N30, N31, N32) ----------------------------------------------------


def species_of(matcher: Path2Matcher, text: str) -> frozenset[int]:
    return matcher.evaluate(row(f"Mutant {text} in colorectal cancer")).species


# traces: AC-10.1.6
@pytest.mark.parametrize(
    ("spelled", "canonical"),
    [
        ("K Ras", "K-Ras"),
        ("K\nRas", "K-Ras"),
        ("K  Ras", "K-Ras"),
        ("K ras", "K-ras"),
        ("K-ras", "K-ras"),
        ("K\n-\nras", "K-ras"),
        ("KRAS 2", "KRAS2"),
        ("KRAS-2", "KRAS2"),
        ("KRAS\n2", "KRAS2"),
    ],
)
def test_a_gap_spelling_gives_the_species_of_its_canonical_spelling(
    matcher: Path2Matcher, spelled: str, canonical: str
) -> None:
    expected = species_of(matcher, canonical)
    assert expected  # the canonical spelling names at least one species
    assert species_of(matcher, spelled) == expected


# traces: AC-10.1.6
def test_the_exact_case_form_keeps_its_own_species_and_the_folded_form_unions(
    matcher: Path2Matcher,
) -> None:
    assert species_of(matcher, "K-Ras") == {10090}  # an exact-case alias of the mouse
    assert species_of(matcher, "K-ras") == {9606, 10090}  # folded: K-RAS and K-Ras
    assert species_of(matcher, "KRAS2") == {9606}


# -- no cancer terms (N19) -----------------------------------------------------------------------


# traces: AC-10.1.8
def test_with_no_cancer_terms_only_the_heading_carries_the_cancer_condition(
    world: sf.SelectionWorld,
) -> None:
    params = dataclasses.replace(sf.make_params(world), cancer_terms=())
    bare = Path2Matcher(world.term_list, params)
    assert bare.evaluate(row("KRAS in lung cancer")).paths == frozenset()
    assert bare.evaluate(row("KRAS in lung", mesh=NEO)).paths == {PATH_TITLE_ABSTRACT}


# -- term validation (QA run 4 #2) ---------------------------------------------------------------


# traces: AC-10.1.8
@pytest.mark.parametrize("bad", ["", " ", "-", " - ", "\n"])
def test_a_term_with_nothing_to_match_is_refused(bad: str) -> None:
    with pytest.raises(SelectionError, match="nothing to match"):
        _word_regex(["fine", bad], ignore_case=True)


# traces: AC-10.1.8
def test_a_matcher_refuses_an_empty_cancer_term(world: sf.SelectionWorld) -> None:
    params = dataclasses.replace(sf.make_params(world), cancer_terms=("cancer", " - "))
    with pytest.raises(SelectionError, match="nothing to match"):
        Path2Matcher(world.term_list, params)


# traces: AC-10.1.8
def test_the_real_term_lists_have_no_empty_term(world: sf.SelectionWorld) -> None:
    assert all(_word_regex([r.term], ignore_case=True) for r in world.term_list.rows)

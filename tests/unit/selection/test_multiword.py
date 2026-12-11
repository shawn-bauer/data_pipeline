"""Multi-word concepts (QA owner decision 2026-12-10): the gaps inside a term match alike, and
cancer words inside a masked non-cancer phrase do not count as cancer evidence."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from kras.selection.paths import (
    NON_CANCER_PHRASES,
    PATH_TITLE_ABSTRACT,
    Path2Matcher,
    _word_regex,
)
from tests.support import selection_files as sf

SOFT = chr(0x00AD)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def matcher(world: sf.SelectionWorld) -> Path2Matcher:
    return Path2Matcher(world.term_list, sf.make_params(world))


def row(
    title: str, abstract: str = "", *, mesh: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "pmid": 1,
        "version": 1,
        "title": {"text": title},
        "abstract": {"parts": [{"text": abstract}] if abstract else []},
        "mesh_descriptors": [{"ui": u} for u in mesh],
        "supplementary_concepts": [],
        "pub_year": 2021,
        "article_ids": {},
    }


def found(term: str, text: str, *, ignore_case: bool = True) -> bool:
    pattern = _word_regex([term], ignore_case=ignore_case)
    assert pattern is not None
    return pattern.search(text) is not None


# -- the gap rule ------------------------------------------------------------------------------


# traces: AC-10.1.8
@pytest.mark.parametrize(
    "text",
    ["AMG 510", "AMG-510", "AMG510", "AMG  510", "amg 510", "AMG\n510", "AMG -\n510"],
)
def test_the_gaps_inside_a_term_match_alike(text: str) -> None:
    assert found("AMG 510", f"patients received {text} daily")


# traces: AC-10.1.8
@pytest.mark.parametrize("term", ["AMG 510", "AMG-510", "AMG510"])
def test_every_spelling_of_the_term_finds_every_other(term: str) -> None:
    for text in ("AMG 510", "AMG-510", "AMG510"):
        assert found(term, text)


# traces: AC-10.1.8
def test_a_line_break_inside_a_term_matches() -> None:
    assert found("tumor necrosis factor", "the tumor\nnecrosis\n factor")
    assert found("K-Ras", "mutant K\nRas protein")


# traces: AC-10.1.8
def test_no_gap_is_allowed_only_between_a_letter_and_a_digit() -> None:
    assert not found("Kras", "K ras")  # not "Kras" through the gap rule
    assert not found("K ras", "Kras")
    assert not found("in vitro", "invitro")
    assert found("12C", "12 C") and found("12C", "12-C")
    assert found("G12C", "G12C", ignore_case=False)


# traces: AC-10.1.8
def test_punctuation_inside_a_term_is_matched_literally() -> None:
    assert found("K-Ras(G12C)", "K-Ras(G12C)")
    assert found("K-Ras(G12C)", "K Ras(G12C)")
    assert not found("K-Ras(G12C)", "K-Ras[G12C]")


# traces: AC-10.1.8
def test_the_case_rule_of_each_regex_is_kept() -> None:
    assert not found("G12C", "g12c", ignore_case=False)
    assert found("G12C", "g 12 c", ignore_case=True)
    assert not found("G12C", "G 12 c", ignore_case=False)


# traces: AC-10.1.8
def test_a_term_still_needs_word_boundaries() -> None:
    assert not found("AMG 510", "XAMG 510")
    assert not found("AMG 510", "AMG 5100")
    assert not found("KRAS", "KRAS2")


# traces: AC-10.1.8
def test_a_gap_spelling_of_a_gene_term_selects_and_keeps_its_species(
    matcher: Path2Matcher,
) -> None:
    for text in ("K Ras", "K-ras", "K\nRas"):
        r = matcher.evaluate(row(f"Mutant {text} in colorectal cancer"))
        assert r.paths == {PATH_TITLE_ABSTRACT}, text


# -- masked non-cancer phrases ------------------------------------------------------------------


# traces: AC-10.1.8
def test_tumor_necrosis_factor_is_not_cancer_evidence(matcher: Path2Matcher) -> None:
    r = matcher.evaluate(row("TNF (tumor necrosis factor) signalling with KRAS"))
    assert r.paths == frozenset() and not r.oncology and r.kras_signal
    for phrase in (
        "Tumour Necrosis Factors",
        "tumor\nnecrosis-factor",
        "TUMOR  NECROSIS FACTOR",
    ):
        assert not matcher.evaluate(row(f"{phrase} and KRAS")).oncology, phrase


# traces: AC-10.1.8
def test_a_cancer_word_outside_the_masked_phrase_still_counts(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(row("tumor necrosis factor in KRAS-mutant colorectal cancer"))
    assert r.paths == {PATH_TITLE_ABSTRACT} and r.oncology
    assert matcher.evaluate(row("KRAS and tumor growth")).paths == {PATH_TITLE_ABSTRACT}
    # the same word twice: one inside the phrase, one outside
    twice = matcher.evaluate(row("tumor necrosis factor and tumor growth with KRAS"))
    assert twice.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_a_neoplasms_heading_still_counts_when_the_text_only_has_the_masked_phrase(
    matcher: Path2Matcher,
) -> None:
    r = matcher.evaluate(
        row("TNF (tumor necrosis factor) and KRAS", mesh=(sf.NEOPLASMS,))
    )
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_masking_is_decided_on_the_same_reading_as_the_cancer_match(
    matcher: Path2Matcher,
) -> None:
    """With a soft hyphen the joined reading has no phrase and no cancer word; the hyphenated
    reading has the phrase, and its cancer word is inside it. Neither reading counts it."""
    r = matcher.evaluate(row(f"KRAS and tumor{SOFT}necrosis factor"))
    assert r.paths == frozenset() and not r.oncology
    r = matcher.evaluate(row(f"KRAS and tumor{SOFT}growth"))  # a real cancer word
    assert r.paths == {PATH_TITLE_ABSTRACT}


# traces: AC-10.1.8
def test_the_phrase_list_is_longest_first_friendly_and_short() -> None:
    assert all(1 <= len(p.split()) <= 3 for p in NON_CANCER_PHRASES)
    assert "tumor necrosis factor" in NON_CANCER_PHRASES
    assert "tumour necrosis factors" in NON_CANCER_PHRASES


# traces: AC-10.1.1, AC-10.1.5
def test_the_phrase_list_is_part_of_the_recorded_parameters(
    world: sf.SelectionWorld,
) -> None:
    params = sf.make_params(world)
    assert sorted(params.record()["non_cancer_phrases"]) == sorted(NON_CANCER_PHRASES)
    changed = dataclasses.replace(params, non_cancer_phrases=())
    assert changed.digest != params.digest

"""OncoTree is a cross-reference only: the synonym export and the term list refuse a reader
that pins it (WU23, AC-0.7.8)."""

from __future__ import annotations

import pytest

from kras.runner import InMemoryObjectStore
from kras.terminology.model import VocabularyLoad
from kras.terminology.service import InMemoryTerminology
from kras.terminology.synonyms import OverrideError, SynonymOverride, export_synonyms
from kras.terminology.termlist import build_term_list
from tests.support.terminology_files import ONCOTREE_PINS, build_oncotree_loads


@pytest.fixture(scope="module")
def loads(tmp_path_factory: pytest.TempPathFactory) -> list[VocabularyLoad]:
    built: tuple[list[VocabularyLoad], InMemoryObjectStore] = build_oncotree_loads(
        tmp_path_factory.mktemp("raw")
    )
    return built[0]


def override(concept_id: str) -> SynonymOverride:
    return SynonymOverride(
        "map", "lung adenocarcinoma", concept_id, 0, "test", "owner", "2026-12-10"
    )


def test_the_synonym_export_refuses_a_reader_that_pins_oncotree(
    loads: list[VocabularyLoad],
) -> None:
    # traces: AC-0.7.8
    reader = InMemoryTerminology(loads, ONCOTREE_PINS)
    with pytest.raises(ValueError, match="cross-reference only"):
        export_synonyms(reader)
    with pytest.raises(ValueError, match="cross-reference only"):
        export_synonyms(reader, vocabs=["mondo"])


def test_the_refusal_comes_before_overrides_are_looked_at(
    loads: list[VocabularyLoad],
) -> None:
    # traces: AC-0.7.8
    reader = InMemoryTerminology(loads, ONCOTREE_PINS)
    with pytest.raises(ValueError, match="cross-reference only") as info:
        export_synonyms(reader, overrides=[override("ONCOTREE:LUAD")])
    assert not isinstance(info.value, OverrideError)
    with pytest.raises(ValueError, match="cross-reference only"):
        export_synonyms(reader, overrides=[override("MONDO:no-such-id")])


def test_the_term_list_refuses_a_reader_that_pins_oncotree(
    loads: list[VocabularyLoad],
) -> None:
    # traces: AC-0.7.8
    reader = InMemoryTerminology(loads, ONCOTREE_PINS)
    with pytest.raises(ValueError, match="cross-reference only"):
        build_term_list(reader, pilot_compounds=())


def test_an_oncotree_id_in_an_override_is_not_live_on_a_reader_without_oncotree(
    loads: list[VocabularyLoad],
) -> None:
    # traces: AC-0.7.8
    reader = InMemoryTerminology(loads, {"mondo": "2026-12-05"})
    with pytest.raises(OverrideError, match="not a live concept"):
        export_synonyms(reader, overrides=[override("ONCOTREE:LUAD")])


def test_a_reader_without_oncotree_still_exports_and_has_no_oncotree_names(
    loads: list[VocabularyLoad],
) -> None:
    # traces: AC-0.7.8
    reader = InMemoryTerminology(loads, {"mondo": "2026-12-05"})
    export = export_synonyms(reader)
    assert export.versions == (("mondo", "2026-12-05"),)
    text = " ".join(form for c in export.classes for form in c.forms)
    assert "adenocarcinoma in situ" not in text

"""Manual synonym overrides and the ambiguity table (AC-11.5.2; owner decision 2026-12-10).

Overrides are passed explicitly here; the config key ``terminology.synonym_overrides`` is
checked at the end.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.config.types import SchemaError
from kras.terminology.model import VocabularyLoad
from kras.terminology.service import InMemoryTerminology
from kras.terminology.synonyms import (
    OverrideError,
    SynonymExport,
    SynonymOverride,
    export_synonyms,
    overrides_from_config,
)
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REPO_ROOT, copy_config, edit, load
from tests.support.terminology_files import PINS


def lines_with(export: SynonymExport, form: str) -> list[str]:
    return [c.concept_id for c in export.classes if form in c.forms]


def all_forms(export: SynonymExport) -> set[str]:
    return {f for c in export.classes for f in c.forms}


# traces: AC-11.5.2
def test_without_overrides_a_form_on_two_primary_ids_is_dropped_but_kept_as_candidates(
    loads: list[VocabularyLoad],
) -> None:
    plain = InMemoryTerminology(loads, PINS)
    export = export_synonyms(plain)
    # "RAS1" is an alias of both HRAS and NRAS: it would merge the two genes
    assert [(c.form, c.concept_ids) for c in export.conflicts] == [
        ("ras1", ("HGNC:5173", "HGNC:7989"))
    ]
    assert "ras1" not in all_forms(export)
    # not discarded: the service has every reading, with vocabulary and species
    reader = InMemoryTerminology(loads, PINS, ambiguities=export.ambiguities)
    found = reader.candidates("RAS1")  # case and spacing do not matter
    assert [
        (c.candidate_id, c.source_id, c.vocab, c.vocab_version, c.species_taxid)
        for c in found
    ] == [
        ("HGNC:5173", "HGNC:5173", "hgnc", "2026-10-01", 9606),
        ("HGNC:7989", "HGNC:7989", "hgnc", "2026-10-01", 9606),
    ]
    assert reader.candidates("kras") == ()  # unambiguous forms have no candidates
    assert plain.candidates("ras1") == ()  # no table given: nothing


# traces: AC-11.5.2
def test_a_roll_up_that_keeps_one_primary_id_is_not_ambiguous(
    loads: list[VocabularyLoad],
) -> None:
    export = export_synonyms(InMemoryTerminology(loads, PINS))
    assert "kras" not in {c.form for c in export.conflicts}
    assert not [a for a in export.ambiguities if a.form == "kras"]


# traces: AC-11.5.2
def test_a_map_override_moves_an_ambiguous_form_onto_one_ids_line_and_is_recorded(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride(
        "map", "RAS1", "HGNC:5173", 0, "HRAS is meant", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    assert lines_with(export, "ras1") == ["HGNC:5173"]
    assert export.conflicts == () and export.ambiguities == ()
    (applied,) = export.overrides
    assert applied.applied and applied.override == ov
    assert applied.effect == "moved 1 contribution(s) to HGNC:5173"  # NRAS's reading
    assert applied.row()["form"] == "ras1" and applied.row()["approved_by"] == "owner"


# traces: AC-11.5.2
def test_a_map_override_can_be_limited_to_one_species(
    service: InMemoryTerminology,
) -> None:
    # "ki-ras" is recorded for human, mouse and rat KRAS: move only the mouse form to HRAS
    ov = SynonymOverride(
        "map", "ki-ras", "HGNC:5173", 10090, "test", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    assert export.overrides[0].applied
    # now claimed by two IDs: ambiguous, out of the file
    assert "ki-ras" not in all_forms(export)
    found = {
        (a.candidate_id, a.species_taxid)
        for a in export.ambiguities
        if a.form == "ki-ras"
    }
    assert found == {("HGNC:6407", 9606), ("HGNC:6407", 10116), ("HGNC:5173", 10090)}
    rat = next(
        a for a in export.ambiguities if a.form == "ki-ras" and a.species_taxid == 10116
    )
    assert rat.vocab == "hgnc" and rat.vocab_version == "2026-10-01"  # the primary's
    assert rat.source_id.startswith("NCBIGene:")  # the concept it was recorded on
    # a species that has no such form changes nothing, and says so
    none = SynonymOverride(
        "map", "ki-ras", "HGNC:5173", 7955, "test", "owner", "2026-12-10"
    )
    assert export_synonyms(service, overrides=[none]).overrides[0].applied is False


# traces: AC-11.5.2
def test_a_map_override_can_add_a_form_no_vocabulary_has(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride(
        "map", "Kirsten ras", "HGNC:6407", 0, "curated", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    kras = next(c for c in export.classes if c.concept_id == "HGNC:6407")
    assert "kirsten ras" in kras.forms
    assert dict(kras.form_species)["kirsten ras"] == ()  # no vocabulary, so no species
    assert export.overrides[0].applied


# traces: AC-11.5.2
def test_a_suppress_override_removes_a_form_everywhere_or_for_one_id(
    service: InMemoryTerminology,
) -> None:
    everywhere = SynonymOverride(
        "suppress", "RAS1", "", 0, "noise", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[everywhere])
    # nothing left to collide
    assert export.conflicts == () and export.ambiguities == ()
    assert export.overrides[0].applied

    only_hras = SynonymOverride(
        "suppress", "ras1", "HGNC:5173", 0, "noise", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[only_hras])
    # NRAS keeps it: no longer contested
    assert lines_with(export, "ras1") == ["HGNC:7989"]

    p53 = SynonymOverride(
        "suppress", "p53", "HGNC:11998", 0, "noise", "owner", "2026-12-10"
    )
    assert "p53" in all_forms(export_synonyms(service))
    assert "p53" not in all_forms(export_synonyms(service, overrides=[p53]))
    missing = SynonymOverride(
        "suppress", "nothing here", "", 0, "noise", "owner", "2026-12-10"
    )
    assert export_synonyms(service, overrides=[missing]).overrides[0].applied is False


# traces: AC-11.5.2
def test_a_resolve_override_settles_a_collision_in_favour_of_one_id(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride(
        "resolve", "ras1", "HGNC:7989", 0, "NRAS wins", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    assert lines_with(export, "ras1") == ["HGNC:7989"]
    assert export.overrides[0].applied and export.ambiguities == ()
    # a form that is not contested is left alone and the override says it did nothing
    idle = SynonymOverride(
        "resolve", "kras2", "HGNC:6407", 0, "idle", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[idle])
    assert export.overrides[0].applied is False
    assert lines_with(export, "kras2") == ["HGNC:6407"]


# traces: AC-11.5.2
def test_overrides_run_in_a_fixed_order_and_before_the_collision_rule(
    service: InMemoryTerminology,
) -> None:
    both = [
        SynonymOverride("resolve", "ras1", "HGNC:7989", 0, "r", "owner", "2026-12-10"),
        SynonymOverride("suppress", "ras1", "HGNC:7989", 0, "s", "owner", "2026-12-10"),
    ]
    export = export_synonyms(service, overrides=both)
    assert [a.override.kind for a in export.overrides] == ["suppress", "resolve"]
    # suppress first leaves one reading
    assert lines_with(export, "ras1") == ["HGNC:5173"]
    assert export.overrides[1].applied is False  # nothing left to resolve
    reversed_input = export_synonyms(service, overrides=list(reversed(both)))
    assert reversed_input.text() == export.text()
    assert reversed_input.set_id == export.set_id


# traces: AC-11.5.2
@pytest.mark.parametrize("kind", ["map", "suppress", "resolve"])
def test_an_override_naming_an_unknown_id_fails_loudly(
    service: InMemoryTerminology, kind: str
) -> None:
    ov = SynonymOverride(kind, "ras1", "HGNC:0000", 0, "typo", "owner", "2026-12-10")
    with pytest.raises(OverrideError, match=r"HGNC:0000.*not a live concept"):
        export_synonyms(service, overrides=[ov])
    obsolete = SynonymOverride(
        kind, "ras1", "HGNC:99001", 0, "old", "owner", "2026-12-10"
    )
    with pytest.raises(OverrideError, match="HGNC:99001"):
        export_synonyms(service, overrides=[obsolete])  # an obsolete ID is not a target
    with pytest.raises(OverrideError, match="unusable override form"):
        export_synonyms(service, overrides=[SynonymOverride(kind, "=>", "", 0)])


# traces: AC-11.5.2
def test_the_set_id_names_pins_and_overrides(
    service: InMemoryTerminology, loads: list[VocabularyLoad]
) -> None:
    base = export_synonyms(service)
    assert export_synonyms(service).set_id == base.set_id and len(base.set_id) == 16
    ov = SynonymOverride("resolve", "ras1", "HGNC:7989", 0, "x", "owner", "2026-12-10")
    other = SynonymOverride(
        "resolve", "ras1", "HGNC:7989", 0, "different reason", "owner", "2026-12-11"
    )
    with_ov = export_synonyms(service, overrides=[ov])
    assert with_ov.set_id != base.set_id
    # the reason and the approval do not change what the file says, so not the set
    assert export_synonyms(service, overrides=[other]).set_id == with_ov.set_id
    later = InMemoryTerminology(loads, {**PINS, "hgnc": "2026-11-01"})
    assert export_synonyms(later).set_id != base.set_id


# --- the config key ----------------------------------------------------------------------------


def entry(**changes: object) -> str:
    base: dict[str, object] = {
        "kind": "map",
        "form": "ras1",
        "id": "HGNC:5173",
        "species": 0,
        "reason": "why",
        "approved_by": "owner",
        "approved_on": "2026-12-10",
    }
    base.update(changes)
    rendered = ", ".join(
        f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}" for k, v in base.items()
    )
    return "{ " + rendered + " }"


def config_with(tmp_path: Path, *entries: str) -> object:
    cfg_dir = copy_config(tmp_path / "cfg")
    edit(
        cfg_dir,
        "terminology.toml",
        "synonym_overrides = []",
        f"synonym_overrides = [{', '.join(entries)}]",
    )
    return load(FakeWorld(), cfg_dir)


# traces: AC-11.5.2
def test_shipped_config_has_no_overrides_and_the_pinned_fixture_has_all_kinds() -> None:
    shipped = load(FakeWorld(), REPO_ROOT / "config")
    assert len(shipped.get("terminology.synonym_overrides")) == 0
    pinned = load(FakeWorld(), REPO_ROOT / "tests" / "fixtures" / "config_pinned")
    overrides = overrides_from_config(pinned.get("terminology.synonym_overrides"))
    assert [o.kind for o in overrides] == ["map", "suppress", "resolve"]
    assert overrides[0] == SynonymOverride(
        "map", "K-Ras", "HGNC:6407", 10090, "mouse Kras form", "Réviseur", "2026-12-10"
    )


# traces: AC-11.5.2
def test_overrides_in_the_config_are_validated_and_versioned(tmp_path: Path) -> None:
    empty = load(FakeWorld(), copy_config(tmp_path / "empty"))
    cfg = config_with(tmp_path, entry())
    assert cfg.version != empty.version  # type: ignore[attr-defined]
    assert cfg.section_versions["terminology"] != empty.section_versions["terminology"]  # type: ignore[attr-defined]
    got = overrides_from_config(cfg.get("terminology.synonym_overrides"))  # type: ignore[attr-defined]
    assert got == (
        SynonymOverride("map", "ras1", "HGNC:5173", 0, "why", "owner", "2026-12-10"),
    )


# traces: AC-11.5.2
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"kind": "merge"}, "must be one of"),
        ({"id": ""}, "needs an id"),  # map without an id
        ({"kind": "resolve", "id": ""}, "needs an id"),
        (
            {"kind": "suppress", "id": "HGNC:5173", "species": 9606},
            "species applies to kind 'map' only",
        ),
        ({"form": "a => b"}, "must not contain"),
        ({"form": "#comment"}, "must not contain"),
        ({"form": "two  spaces"}, "single spaces"),
        ({"id": "has space"}, "does not match"),
        ({"approved_on": "2026-13-01"}, "calendar date"),
        ({"approved_by": ""}, "must not be empty"),
        ({"species": -1}, ">= 0"),
    ],
)
def test_bad_overrides_are_refused_by_the_schema(
    tmp_path: Path, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(SchemaError, match=message):
        config_with(tmp_path, entry(**changes))


# traces: AC-11.5.2
def test_a_duplicate_override_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SchemaError, match="duplicate override"):
        config_with(tmp_path, entry(), entry(form="RAS1"))

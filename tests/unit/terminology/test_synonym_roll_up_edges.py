"""Roll-up and override edge cases of the synonym export (AC-11.5.2).

Each test pins one condition of the roll-up or override rules that a broader test would not
notice if it were loosened.
"""

from __future__ import annotations

import pytest

from kras.terminology.model import (
    Synonym,
    VocabularyLoad,
    Xref,
    make_concept,
)
from kras.terminology.service import InMemoryTerminology
from kras.terminology.synonyms import (
    SynonymOverride,
    export_synonyms,
    primary_ids,
)

SHA = "0" * 64


def gene_load(
    vocab: str,
    version: str,
    *genes: tuple[str, str, int, str],
    orthologs: tuple[tuple[str, str], ...] = (),
) -> VocabularyLoad:
    """``genes``: (id, symbol, taxid, one extra exact synonym)."""
    return VocabularyLoad(
        vocab,
        version,
        SHA,
        None,
        tuple(
            make_concept(
                cid, "gene", name, species_taxid=taxid, synonyms=[Synonym(syn)]
            )
            for cid, name, taxid, syn in genes
        ),
        orthologs=orthologs,
    )


def disease_readers(
    mondo_xrefs: list[Xref], *, obsolete: bool = False
) -> InMemoryTerminology:
    mondo = VocabularyLoad(
        "mondo",
        "1",
        SHA,
        None,
        (
            make_concept(
                "MONDO:1",
                "disease",
                "tumour",
                synonyms=[Synonym("growth")],
                obsolete=obsolete,
                xrefs=mondo_xrefs,
            ),
        ),
    )
    mesh = VocabularyLoad(
        "mesh",
        "1",
        SHA,
        None,
        (
            make_concept(
                "MESH:D1", "mesh_descriptor", "Neoplasms", synonyms=[Synonym("Cancer")]
            ),
            make_concept(
                "MESH:D2",
                "mesh_descriptor",
                "Neoplasm Kind",
                synonyms=[Synonym("Kind Cancer")],
            ),
        ),
    )
    return InMemoryTerminology([mondo, mesh], {"mondo": "1", "mesh": "1"})


def owner_of(export_lines: tuple[str, ...], form: str) -> str:
    (line,) = [line for line in export_lines if form in line.split(", ")]
    return line


# traces: AC-11.5.2
def test_a_gene_with_two_live_human_orthologs_stays_on_its_own_line() -> None:
    hgnc = gene_load(
        "hgnc",
        "1",
        ("HGNC:1", "AAA", 9606, "aaa alias"),
        ("HGNC:2", "BBB", 9606, "bbb alias"),
    )
    ncbi = gene_load(
        "ncbi_gene",
        "1",
        ("NCBIGene:100", "Zzz", 10090, "zzz alias"),
        orthologs=(("NCBIGene:100", "HGNC:1"), ("NCBIGene:100", "HGNC:2")),
    )
    reader = InMemoryTerminology([hgnc, ncbi], {"hgnc": "1", "ncbi_gene": "1"})
    gene = reader.get("NCBIGene:100")
    assert gene is not None and gene.orthologs == ("HGNC:1", "HGNC:2")
    assert primary_ids(reader)["NCBIGene:100"] == "NCBIGene:100"
    export = export_synonyms(reader)
    own = [c for c in export.classes if c.concept_id == "NCBIGene:100"]
    assert [c.forms for c in own] == [("zzz", "zzz alias")]
    assert "NCBIGene:100" not in {r.concept_id for r in export.rollups}
    assert export.rollups == ()


# traces: AC-11.5.2
def test_only_the_equivalent_mesh_xref_of_that_descriptor_rolls_it_up() -> None:
    reader = disease_readers(
        [
            Xref("MESH", "D1", "MONDO:equivalentTo"),
            Xref("MESH", "D2", "MONDO:relatedTo"),
        ]
    )
    primary = primary_ids(reader)
    assert primary["MESH:D1"] == "MONDO:1"  # its own xref is the equivalent one
    assert primary["MESH:D2"] == "MESH:D2"  # D1's equivalence does not carry over to D2
    export = export_synonyms(reader)
    assert [(r.concept_id, r.primary_id) for r in export.rollups] == [
        ("MESH:D1", "MONDO:1")
    ]
    lines = export.lines()
    assert owner_of(lines, "cancer") == "tumour, cancer, growth, neoplasms"
    assert owner_of(lines, "kind cancer") == "neoplasm kind, kind cancer"


# traces: AC-11.5.2
def test_an_equivalent_xref_to_another_database_does_not_roll_a_mesh_descriptor_up() -> (
    None
):
    reader = disease_readers(
        [
            Xref("MESH", "D2", "MONDO:relatedTo"),
            Xref("NCIT", "D2", "MONDO:equivalentTo"),  # same ID text, other database
        ]
    )
    assert primary_ids(reader)["MESH:D2"] == "MESH:D2"
    assert export_synonyms(reader).rollups == ()


# traces: AC-11.5.2
@pytest.mark.parametrize("qualifier", ["MONDO:equivalentToX", "xMONDO:equivalentTo"])
def test_a_qualifier_that_only_contains_the_equivalent_marker_is_not_equivalence(
    qualifier: str,
) -> None:
    assert not Xref("MESH", "D1", qualifier).is_equivalent
    assert Xref("MESH", "D1", f"a|{qualifier}|MONDO:equivalentTo").is_equivalent
    reader = disease_readers([Xref("MESH", "D1", qualifier)])
    assert primary_ids(reader)["MESH:D1"] == "MESH:D1"


# traces: AC-11.5.2
def test_an_obsolete_mondo_concept_with_an_equivalent_mesh_xref_does_not_roll_up() -> (
    None
):
    reader = disease_readers([Xref("MESH", "D1", "MONDO:equivalentTo")], obsolete=True)
    assert reader.by_xref("MESH", "D1") == ("MONDO:1",)  # the lookup still finds it
    primary = primary_ids(reader)
    assert "MONDO:1" not in primary  # not live
    assert primary["MESH:D1"] == "MESH:D1"
    export = export_synonyms(reader)
    assert export.rollups == ()
    assert {c.concept_id for c in export.classes} == {"MESH:D1", "MESH:D2"}


# traces: AC-11.5.2
@pytest.mark.parametrize("target", ["HGNC:6407", "NCBIGene:16653"])
def test_suppressing_a_mouse_only_form_by_primary_or_source_id_removes_it(
    service: InMemoryTerminology, target: str
) -> None:
    before = export_synonyms(service)
    kras_before = next(c for c in before.classes if c.concept_id == "HGNC:6407")
    assert "c-ki-ras" in kras_before.forms
    ov = SynonymOverride(
        "suppress", "c-ki-ras", target, 0, "noise", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    kras = next(c for c in export.classes if c.concept_id == "HGNC:6407")
    assert "c-ki-ras" not in kras.forms
    assert export.overrides[0].applied
    assert export.overrides[0].effect == "removed 1 contribution(s)"
    assert set(kras.forms) == set(kras_before.forms) - {"c-ki-ras"}


# traces: AC-11.5.2
def test_suppressing_a_form_for_an_id_that_does_not_carry_it_changes_nothing(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride(
        "suppress", "c-ki-ras", "HGNC:5173", 0, "x", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    assert export.overrides[0].applied is False
    assert export.text() == export_synonyms(service).text()


# traces: AC-11.5.2
def test_a_resolve_naming_a_live_id_that_holds_none_of_the_readings_does_nothing(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride(
        "resolve", "ras1", "HGNC:6407", 0, "wrong", "owner", "2026-12-10"
    )
    export = export_synonyms(service, overrides=[ov])
    (applied,) = export.overrides
    assert applied.applied is False
    assert applied.effect == "not contested between candidates including this id"
    assert [(c.form, c.concept_ids) for c in export.conflicts] == [
        ("ras1", ("HGNC:5173", "HGNC:7989"))
    ]
    assert sorted(
        (a.candidate_id, a.source_id) for a in export.ambiguities if a.form == "ras1"
    ) == [("HGNC:5173", "HGNC:5173"), ("HGNC:7989", "HGNC:7989")]


# traces: AC-11.5.2
def test_mapping_a_form_to_the_id_that_already_holds_it_alone_changes_nothing(
    service: InMemoryTerminology,
) -> None:
    ov = SynonymOverride("map", "rask2", "HGNC:6407", 0, "same", "owner", "2026-12-10")
    export = export_synonyms(service, overrides=[ov])
    (applied,) = export.overrides
    assert applied.applied is False
    assert applied.effect == "already on HGNC:6407"
    assert export.text() == export_synonyms(service).text()


# traces: AC-11.5.2
def test_the_set_id_does_not_depend_on_the_case_of_an_override_form(
    service: InMemoryTerminology,
) -> None:
    upper = SynonymOverride(
        "resolve", "RAS1", "HGNC:7989", 0, "r", "owner", "2026-12-10"
    )
    lower = SynonymOverride(
        "resolve", "ras1", "HGNC:7989", 0, "r", "owner", "2026-12-10"
    )
    assert (
        export_synonyms(service, overrides=[upper]).set_id
        == export_synonyms(service, overrides=[lower]).set_id
    )


def two_disease_reader() -> InMemoryTerminology:
    equiv = [Xref("MESH", "D1", "MONDO:equivalentTo")]
    mondo = VocabularyLoad(
        "mondo",
        "1",
        SHA,
        None,
        (
            make_concept(
                "MONDO:1",
                "disease",
                "tumour",
                synonyms=[Synonym("growth")],
                xrefs=equiv,
            ),
            make_concept(
                "MONDO:2", "disease", "lump", synonyms=[Synonym("mass")], xrefs=equiv
            ),
        ),
    )
    mesh = VocabularyLoad(
        "mesh",
        "1",
        SHA,
        None,
        (
            make_concept(
                "MESH:D1", "mesh_descriptor", "Neoplasms", synonyms=[Synonym("Cancer")]
            ),
        ),
    )
    return InMemoryTerminology([mondo, mesh], {"mondo": "1", "mesh": "1"})


# traces: AC-11.5.2
def test_a_descriptor_equivalent_to_two_live_diseases_stays_on_its_own_line() -> None:
    reader = two_disease_reader()
    assert primary_ids(reader)["MESH:D1"] == "MESH:D1"
    export = export_synonyms(reader)
    assert export.rollups == ()
    lines = export.lines()
    assert owner_of(lines, "cancer") == "neoplasms, cancer"
    assert owner_of(lines, "growth") == "tumour, growth"
    assert owner_of(lines, "mass") == "lump, mass"


# traces: AC-11.5.2
def test_a_suppressed_preferred_name_is_in_no_class() -> None:
    hgnc = gene_load("hgnc", "1", ("HGNC:1", "KRAS", 9606, "kirsten ras"))
    reader = InMemoryTerminology([hgnc], {"hgnc": "1"})
    ov = SynonymOverride("suppress", "kras", "", 0, "noise", "owner", "2026-12-10")
    export = export_synonyms(reader, overrides=[ov])
    assert export.overrides[0].applied
    assert all("kras" not in c.forms for c in export.classes)
    assert export.classes == ()  # only one form is left, so no class remains
    plain = export_synonyms(reader)
    assert plain.classes[0].forms == ("kras", "kirsten ras")


# traces: AC-11.5.2
def test_a_rolled_up_head_name_outside_the_exported_vocabs_is_not_listed() -> None:
    reader = disease_readers([Xref("MESH", "D1", "MONDO:equivalentTo")])
    export = export_synonyms(reader, vocabs=["mesh"])
    cls = next(c for c in export.classes if c.concept_id == "MONDO:1")
    assert cls.forms == ("cancer", "neoplasms")
    assert [(r.concept_id, r.primary_id) for r in export.rollups] == [
        ("MESH:D1", "MONDO:1")
    ]
    assert all("tumour" not in c.forms for c in export.classes)


# traces: AC-11.5.2
def test_a_gene_whose_only_ortholog_is_not_an_hgnc_gene_keeps_its_own_line() -> None:
    ncbi = gene_load(
        "ncbi_gene",
        "1",
        ("NCBIGene:100", "Zzz", 10090, "zzz alias"),
        ("NCBIGene:200", "Yyy", 9606, "yyy alias"),
        orthologs=(("NCBIGene:100", "NCBIGene:200"),),
    )
    reader = InMemoryTerminology([ncbi], {"ncbi_gene": "1"})
    gene = reader.get("NCBIGene:100")
    assert gene is not None and gene.orthologs == ("NCBIGene:200",)
    assert primary_ids(reader)["NCBIGene:100"] == "NCBIGene:100"
    assert export_synonyms(reader).rollups == ()


# traces: AC-11.5.2
def test_an_equivalent_mesh_xref_on_a_non_mondo_concept_does_not_roll_up() -> None:
    other = VocabularyLoad(
        "ncit",
        "1",
        SHA,
        None,
        (
            make_concept(
                "NCIT:1",
                "disease",
                "tumour",
                synonyms=[Synonym("growth")],
                xrefs=[Xref("MESH", "D1", "MONDO:equivalentTo")],
            ),
        ),
    )
    mesh = VocabularyLoad(
        "mesh",
        "1",
        SHA,
        None,
        (
            make_concept(
                "MESH:D1", "mesh_descriptor", "Neoplasms", synonyms=[Synonym("Cancer")]
            ),
        ),
    )
    reader = InMemoryTerminology([other, mesh], {"ncit": "1", "mesh": "1"})
    assert reader.by_xref("MESH", "D1") == ("NCIT:1",)
    assert primary_ids(reader)["MESH:D1"] == "MESH:D1"
    assert export_synonyms(reader).rollups == ()

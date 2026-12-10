"""The synonym export holds only same-ID equivalents, never parent-child pairs (AC-11.5.2).

"The ID" is the normalised primary ID: orthologs roll up to the human gene and cross-referenced
MeSH descriptors to MONDO (owner decision 2026-12-10). Manual overrides and the ambiguity table
are covered in ``test_synonym_overrides.py``.
"""

from __future__ import annotations

import re

from kras.terminology.model import Synonym, VocabularyLoad, Xref, make_concept
from kras.terminology.service import InMemoryTerminology
from kras.terminology.synonyms import (
    SynonymExport,
    escape_form,
    export_synonyms,
    normalise_form,
    primary_ids,
)


def parse_line(line: str) -> list[str]:
    """Split a synonym-file line the way the Solr synonym parser does (``\\,`` is a comma)."""
    return [
        re.sub(r"\\(.)", r"\1", part).strip() for part in re.split(r"(?<!\\),", line)
    ]


def names_of(service: InMemoryTerminology, primary_id: str) -> set[str]:
    """Normalised names of every concept that rolls up to ``primary_id`` (itself included)."""
    primary = primary_ids(service)
    out: set[str] = set()
    for concept in service.iter_concepts():
        if primary.get(concept.concept_id) == primary_id:
            out |= {normalise_form(n) for n in concept.names}
    return out


# traces: AC-11.5.2
def test_every_form_of_a_line_is_a_name_of_that_one_id_or_of_what_rolls_up_to_it(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    assert export.classes
    seen: dict[str, str] = {}
    for cls in export.classes:
        names = names_of(service, cls.concept_id)
        for form in cls.forms:
            assert form in names, (cls.concept_id, form)
            assert seen.setdefault(form, cls.concept_id) == cls.concept_id, form
    # the file is what the lines say, one class per line, parseable back to the same forms
    parsed = [parse_line(line) for line in export.lines()]
    assert parsed == [list(c.forms) for c in export.classes]


# traces: AC-11.5.2
def test_no_parent_or_child_term_ever_shares_a_line_with_its_relative(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    primary = primary_ids(service)
    pairs = 0
    for concept in service.iter_concepts():
        for parent_id in concept.parents:
            pairs += 1
            assert primary[concept.concept_id] != primary[parent_id], (
                concept.concept_id,
                parent_id,
            )
            child_forms = {normalise_form(n) for n in concept.names}
            parent_forms = {normalise_form(n) for n in service.get(parent_id).names}  # type: ignore[union-attr]
            for line in export.classes:
                forms = set(line.forms)
                assert not (forms & child_forms and forms & parent_forms)
    assert pairs >= 3  # the MONDO and MeSH hierarchies are really exercised
    owner = {f: c.concept_id for c in export.classes for f in c.forms}
    # the concrete case: NSCLC (child) and lung cancer (parent) are separate lines
    assert owner["nsclc"] == "MONDO:0005233"
    assert owner["lung neoplasm"] == "MONDO:0008903"
    assert owner["malignant neoplasm"] == "MONDO:0004992"


# traces: AC-11.5.2
def test_a_roll_up_that_would_join_a_parent_and_its_child_is_not_made() -> None:
    def load(vocab: str, version: str, *concepts, **kw) -> VocabularyLoad:  # type: ignore[no-untyped-def]
        return VocabularyLoad(vocab, version, "0" * 64, None, tuple(concepts), **kw)

    mondo = load(
        "mondo",
        "1",
        make_concept(
            "MONDO:1",
            "disease",
            "tumour",
            synonyms=[Synonym("growth")],
            xrefs=[
                Xref("MESH", "D1", "MONDO:equivalentTo"),
                Xref("MESH", "D2", "MONDO:equivalentTo"),
            ],
        ),
    )
    mesh = load(
        "mesh",
        "1",
        make_concept(
            "MESH:D1", "mesh_descriptor", "Neoplasms", synonyms=[Synonym("Cancer")]
        ),
        make_concept(
            "MESH:D2",
            "mesh_descriptor",
            "Neoplasm Subtype",
            synonyms=[Synonym("Subtype Cancer")],
            parents=["MESH:D1"],
        ),
    )
    reader = InMemoryTerminology([mondo, mesh], {"mondo": "1", "mesh": "1"})
    primary = primary_ids(reader)
    assert primary["MESH:D1"] == "MESH:D1" and primary["MESH:D2"] == "MESH:D2"
    lines = export_synonyms(reader).lines()
    assert sorted(lines) == [
        "neoplasm subtype, subtype cancer",
        "neoplasms, cancer",
        "tumour, growth",
    ]


# traces: AC-11.5.2
def test_a_mesh_descriptor_with_a_non_equivalent_mondo_xref_keeps_its_own_line(
    service: InMemoryTerminology,
) -> None:
    # fixture: MONDO:0100001 xref MESH:D016283 {source="MONDO:relatedTo"}
    assert primary_ids(service)["MESH:D016283"] == "MESH:D016283"
    export = export_synonyms(service)
    owner = {f: c.concept_id for c in export.classes for f in c.forms}
    assert owner["p21 ras protein"] == "MESH:D016283"
    assert owner["ras syndrome"] == "MONDO:0100001"
    assert owner["p21 ras protein"] != owner["ras syndrome"]


# traces: AC-11.5.2
def test_an_unannotated_mondo_mesh_xref_does_not_roll_up() -> None:
    mondo = VocabularyLoad(
        "mondo",
        "1",
        "0" * 64,
        None,
        (
            make_concept(
                "MONDO:1",
                "disease",
                "tumour",
                synonyms=[Synonym("growth")],
                xrefs=[Xref("MESH", "D1")],
            ),
        ),
    )
    mesh = VocabularyLoad(
        "mesh",
        "1",
        "0" * 64,
        None,
        (
            make_concept(
                "MESH:D1", "mesh_descriptor", "Neoplasms", synonyms=[Synonym("Cancer")]
            ),
        ),
    )
    reader = InMemoryTerminology([mondo, mesh], {"mondo": "1", "mesh": "1"})
    assert primary_ids(reader)["MESH:D1"] == "MESH:D1"


# traces: AC-11.5.2
def test_related_broad_and_narrow_synonyms_and_obsolete_concepts_are_never_exported(
    service: InMemoryTerminology,
) -> None:
    text = export_synonyms(service).text()
    exported = {f for line in text.splitlines() for f in parse_line(line)}
    for form in (
        "tumor",  # MONDO BROAD
        "benign neoplasm",  # MONDO RELATED
        "lung carcinoma",  # MONDO NARROW
        "lung adenocarcinoma",  # MONDO NARROW
        "benign tumors",  # MeSH, non-preferred concept
        "lung tumour",  # synonym of an obsolete concept
        "obsolete lung tumour",
        "kras3p",  # withdrawn HGNC symbol
    ):
        assert form not in exported


# traces: AC-11.5.2
def test_other_species_roll_up_to_the_human_gene_and_keep_their_species(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    kras = next(c for c in export.classes if c.concept_id == "HGNC:6407")
    assert kras.forms[0] == "kras"  # the human preferred symbol leads the line
    # forms from the human gene (design A4 example) and from mouse Kras / rat Kras
    assert {"k-ras", "ki-ras", "kras2", "rask2", "c-ki-ras"} <= set(kras.forms)
    species = dict(kras.form_species)
    assert species["rask2"] == (9606,)  # human only
    assert species["c-ki-ras"] == (10090,)  # mouse only
    assert species["kras"] == (9606, 10090, 10116)  # shared by all three
    assert kras.species == (9606, 10090, 10116)
    # no line of its own for the mouse or rat gene; the roll-ups are listed
    assert not [c for c in export.classes if c.concept_id.startswith("NCBIGene:1")]
    rolled = {(r.concept_id, r.primary_id, r.species) for r in export.rollups}
    assert ("NCBIGene:16653", "HGNC:6407", 10090) in rolled
    assert ("NCBIGene:24525", "HGNC:6407", 10116) in rolled
    assert ("NCBIGene:15461", "HGNC:5173", 10090) in rolled
    # the stored term still says where it came from
    mouse = service.get("NCBIGene:16653")
    assert mouse is not None and mouse.species_taxid == 10090
    assert mouse.orthologs == ("HGNC:6407",)  # ortholog lookups are unchanged


# traces: AC-11.5.2
def test_a_non_human_gene_without_a_human_ortholog_keeps_its_own_line(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    own = next(c for c in export.classes if c.concept_id == "NCBIGene:99999")
    assert own.forms[0] == "fakegene1" and own.species == (10090,)
    assert primary_ids(service)["NCBIGene:99999"] == "NCBIGene:99999"


# traces: AC-11.5.2
def test_a_mesh_descriptor_with_a_mondo_cross_reference_rolls_up_to_mondo(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    owner = {f: c.concept_id for c in export.classes for f in c.forms}
    assert owner["malignancy"] == "MONDO:0004992"  # MeSH Neoplasms, mapped by xref
    assert owner["neoplasms"] == "MONDO:0004992"
    assert owner["cancer of lung"] == "MONDO:0008903"  # MeSH Lung Neoplasms
    assert owner["nsclc"] == "MONDO:0005233"  # in both: one line, no conflict
    # a descriptor with no MONDO mapping keeps its own line
    own = next(c for c in export.classes if c.concept_id == "MESH:D016283")
    assert "p21 ras protein" in own.forms
    assert ("MESH:D009369", "MONDO:0004992", None) in {
        (r.concept_id, r.primary_id, r.species) for r in export.rollups
    }


# traces: AC-11.5.2
def test_a_comma_inside_a_form_is_escaped_not_split(
    service: InMemoryTerminology,
) -> None:
    export = export_synonyms(service)
    lines = [line for line in export.lines() if "non-small-cell" in line]
    assert any("carcinoma\\, non-small-cell lung" in line for line in lines)
    assert escape_form("a,b\\c") == "a\\,b\\\\c"
    assert parse_line(escape_form("a,b\\c") + ", d") == ["a,b\\c", "d"]


def hgnc_load(*genes: tuple[str, str, list[str]]) -> VocabularyLoad:
    return VocabularyLoad(
        "hgnc",
        "1",
        "0" * 64,
        None,
        tuple(
            make_concept(
                cid,
                "gene",
                name,
                species_taxid=9606,
                synonyms=[Synonym(s) for s in syns],
            )
            for cid, name, syns in genes
        ),
    )


# traces: AC-11.5.2
def test_unsafe_and_single_form_classes_are_left_out() -> None:
    reader = InMemoryTerminology(
        [
            hgnc_load(
                ("HGNC:1", "AAA", ["a => b", "#note"]),  # only the name survives
                ("HGNC:2", "BBB", ["bbb two"]),
            )
        ],
        {"hgnc": "1"},
    )
    export: SynonymExport = export_synonyms(reader)
    assert export.lines() == ("bbb, bbb two",)
    assert export.text() == "bbb, bbb two\n"


# traces: AC-11.5.2
def test_the_export_is_deterministic_and_limited_to_what_is_asked_for(
    service: InMemoryTerminology,
) -> None:
    assert export_synonyms(service).text() == export_synonyms(service).text()
    only_genes = export_synonyms(service, vocabs=["hgnc"])
    assert {c.concept_id.split(":")[0] for c in only_genes.classes} == {"HGNC"}
    forms = {f for c in only_genes.classes for f in c.forms}
    assert "c-ki-ras" not in forms  # mouse not asked

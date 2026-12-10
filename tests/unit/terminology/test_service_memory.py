"""The in-memory terminology reader: pinned versions and the lookup API (AC-11.5.1).

The Postgres reader must give the same answers; ``tests/integration/terminology/
test_service_pinned.py`` compares them.
"""

from __future__ import annotations

import pytest

from kras.terminology.model import Synonym, VocabularyLoad, Xref
from kras.terminology.service import InMemoryTerminology, UnknownVersion
from tests.support.terminology_files import PINS


# traces: AC-11.5.1
def test_a_pinned_version_returns_id_name_synonyms_hierarchy_xrefs_and_orthologs(
    service: InMemoryTerminology,
) -> None:
    kras = service.get("HGNC:6407")
    assert kras is not None
    assert (kras.vocab, kras.vocab_version) == ("hgnc", "2026-10-01")
    assert kras.preferred_name == "KRAS" and kras.entity_type == "gene"
    assert Synonym("RASK2") in kras.synonyms
    assert Xref("UniProt", "P01116") in kras.xrefs
    assert kras.orthologs == ("NCBIGene:16653", "NCBIGene:24525")  # mouse, rat
    nsclc = service.get("MONDO:0005233")
    assert nsclc is not None and nsclc.parents == ("MONDO:0008903",)
    lung = service.get("MONDO:0008903")
    assert lung is not None and lung.children == ("MONDO:0005233",)
    assert service.get("MONDO:9999999") is None


# traces: AC-11.5.1
def test_orthologs_link_across_species_in_both_directions(
    service: InMemoryTerminology,
) -> None:
    mouse = service.get("NCBIGene:16653")
    assert mouse is not None and mouse.orthologs == ("HGNC:6407",)
    hras = service.get("HGNC:5173")
    assert hras is not None and hras.orthologs == ("NCBIGene:15461",)
    # a human gene that HGNC does not know stays visible as its NCBI ID
    fake = service.get("NCBIGene:99999")
    assert fake is not None and fake.orthologs == ("NCBIGene:88888",)
    assert service.get("HGNC:11998").orthologs == ()  # type: ignore[union-attr]


# traces: AC-11.5.1
def test_two_versions_loaded_pinning_decides_the_answer(
    loads: list[VocabularyLoad],
) -> None:
    v1 = InMemoryTerminology(loads, PINS)
    v2 = InMemoryTerminology(loads, {**PINS, "hgnc": "2026-11-01"})
    old, new = v1.get("HGNC:6407"), v2.get("HGNC:6407")
    assert old is not None and new is not None
    assert Synonym("RASK2") in old.synonyms and Synonym("RASK2") not in new.synonyms
    assert Synonym("KRAS4B") in new.synonyms and Synonym("KRAS4B") not in old.synonyms
    assert (old.vocab_version, new.vocab_version) == ("2026-10-01", "2026-11-01")
    assert v2.get("HGNC:99001") is None  # withdrawn entry is gone in the later version
    assert v1.versions["hgnc"] == "2026-10-01" and v2.versions["hgnc"] == "2026-11-01"
    # orthologs follow the pinned HGNC through its cross-references
    assert v2.get("NCBIGene:16653").orthologs == ("HGNC:6407",)  # type: ignore[union-attr]


# traces: AC-11.5.1
def test_an_unpinned_vocabulary_is_invisible_and_an_unloaded_pin_is_an_error(
    loads: list[VocabularyLoad],
) -> None:
    only_mondo = InMemoryTerminology(loads, {"mondo": "2026-12-01"})
    assert only_mondo.get("HGNC:6407") is None
    assert {c.vocab for c in only_mondo.iter_concepts()} == {"mondo"}
    with pytest.raises(UnknownVersion, match="mondo@1999"):
        InMemoryTerminology(loads, {"mondo": "1999"})
    no_hgnc = InMemoryTerminology(loads, {k: v for k, v in PINS.items() if k != "hgnc"})
    mouse = no_hgnc.get("NCBIGene:16653")
    assert mouse is not None and mouse.orthologs == ("NCBIGene:3845",)  # no HGNC pinned


# traces: AC-11.5.1
def test_obsolete_ids_resolve_to_their_replacement(
    service: InMemoryTerminology,
) -> None:
    old = service.get("MONDO:0099999")
    assert old is not None and old.obsolete and old.replaced_by == ("MONDO:0008903",)
    resolved = service.resolve("MONDO:0099999")
    assert resolved is not None and resolved.concept_id == "MONDO:0008903"
    gene = service.resolve("HGNC:99001")
    assert gene is not None and gene.concept_id == "HGNC:6407"
    assert service.resolve("HGNC:6407").concept_id == "HGNC:6407"  # type: ignore[union-attr]
    assert service.resolve("HGNC:0") is None


# traces: AC-11.5.1
def test_find_by_name_and_by_cross_reference(service: InMemoryTerminology) -> None:
    assert service.find("k-ras") == ("HGNC:6407", "NCBIGene:16653")
    assert service.find("AMG 510") == ("CHEMBL9201",)
    assert service.find("benign tumors") == ()  # related scope is not an equivalent
    assert service.find("benign tumors", scopes=("exact", "related")) == (
        "MESH:D009369",
    )
    assert service.by_xref("MESH", "D002289") == ("MONDO:0005233",)
    assert service.by_xref("NCBIGene", "3845") == ("HGNC:6407",)
    assert service.by_xref("MESH", "nothing") == ()


# traces: AC-11.5.1
def test_iteration_order_is_by_vocabulary_then_id(service: InMemoryTerminology) -> None:
    got = [(c.vocab, c.concept_id) for c in service.iter_concepts()]
    assert got == sorted(got)  # PINS are listed in alphabetical order of vocabulary
    assert [c.concept_id for c in service.iter_concepts("chembl")][:2] == [
        "CHEMBL9201",
        "CHEMBL9202",
    ]

"""Vocabulary parsers, Bronze records and load assembly, on the synthetic fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kras.connectors.bronze import read_fetch_records
from kras.runner import InMemoryObjectStore
from kras.terminology.loader import (
    HgncConnector,
    MondoConnector,
    NcbiGeneConnector,
    build_load,
    combine_sha256,
)
from kras.terminology.model import (
    ConceptRecord,
    Synonym,
    VocabularyLoad,
    Xref,
    make_concept,
)
from tests.support.source_files import StepClock, stage_file
from tests.support.terminology_files import HGNC_V1, build_loads


def by_vocab(loads: list[VocabularyLoad], vocab: str, version: str) -> VocabularyLoad:
    return next(ld for ld in loads if (ld.vocab, ld.version) == (vocab, version))


def concept(ld: VocabularyLoad, cid: str) -> ConceptRecord:
    return next(c for c in ld.concepts if c.concept_id == cid)


# traces: AC-11.5.1
def test_hgnc_symbol_names_synonyms_xrefs_and_withdrawn_entry(
    loads: list[VocabularyLoad],
) -> None:
    ld = by_vocab(loads, "hgnc", "2026-10-01")
    kras = concept(ld, "HGNC:6407")
    assert kras.preferred_name == "KRAS" and kras.species_taxid == 9606
    assert {s.text for s in kras.synonyms} >= {
        "K-RAS",
        "KI-RAS",
        "KRAS2",
        "RASK2",
        "KRAS proto-oncogene, GTPase",
        "KRAS1",
    }
    assert all(s.scope == "exact" for s in kras.synonyms)
    assert Xref("NCBIGene", "3845") in kras.xrefs
    assert Xref("UniProt", "P01116") in kras.xrefs
    old = concept(ld, "HGNC:99001")
    assert old.obsolete and old.replaced_by == ("HGNC:6407",)


# traces: AC-11.5.1
def test_ncbi_gene_loads_only_the_configured_non_human_species(
    loads: list[VocabularyLoad],
) -> None:
    ld = by_vocab(loads, "ncbi_gene", "2026-12-01")
    assert [c.concept_id for c in ld.concepts] == [
        "NCBIGene:15461",
        "NCBIGene:16653",
        "NCBIGene:24525",
        "NCBIGene:99999",
    ]  # no human 3845, no chicken 770000
    mouse = concept(ld, "NCBIGene:16653")
    assert mouse.preferred_name == "Kras" and mouse.species_taxid == 10090
    assert "K-Ras" in {s.text for s in mouse.synonyms}
    assert Xref("MGI", "MGI:96680") in mouse.xrefs
    # only pairs of a loaded species with a human gene; the chicken pair and the
    # non-human-to-non-human pair are not links to a human gene
    assert ("NCBIGene:16653", "NCBIGene:3845") in ld.orthologs
    assert all(h.startswith("NCBIGene:") for _, h in ld.orthologs)
    assert ("NCBIGene:770000", "NCBIGene:3845") not in ld.orthologs
    assert ("NCBIGene:16653", "NCBIGene:24525") not in ld.orthologs


# traces: AC-11.5.1
def test_mondo_scopes_parents_obsolete_and_foreign_stanzas(
    loads: list[VocabularyLoad],
) -> None:
    ld = by_vocab(loads, "mondo", "2026-12-01")
    ids = [c.concept_id for c in ld.concepts]
    assert "UBERON:0002048" not in ids and len(ids) == 5
    lung = concept(ld, "MONDO:0008903")
    scopes = {s.text: s.scope for s in lung.synonyms}
    assert scopes["lung neoplasm"] == "exact"
    assert scopes["lung carcinoma"] == "narrow"
    assert scopes['pulmonary "carcinoma" group'] == "narrow"  # escaped quotes undone
    assert lung.parents == ("MONDO:0004992",)
    # the {source=...} trailer is kept as the xref qualifier, not left in the ID (H1)
    assert Xref("NCIT", "C7377", "MONDO:equivalentTo") in lung.xrefs
    assert Xref("MESH", "D008175", "MONDO:equivalentTo") in lung.xrefs
    ras = concept(ld, "MONDO:0100001")
    assert ras.xrefs == (Xref("MESH", "D016283", "MONDO:relatedTo"),)
    old = concept(ld, "MONDO:0099999")
    assert old.obsolete and old.replaced_by == ("MONDO:0008903",)


# traces: AC-11.5.1
def test_mesh_terms_of_the_preferred_concept_are_exact_the_rest_related(
    loads: list[VocabularyLoad],
) -> None:
    ld = by_vocab(loads, "mesh", "2026")
    neo = concept(ld, "MESH:D009369")
    scopes = {s.text: s.scope for s in neo.synonyms}
    assert scopes == {
        "Cancer": "exact",
        "Malignancy": "exact",
        "Benign Tumors": "related",
    }
    nsclc = concept(ld, "MESH:D002289")
    assert nsclc.parents == ("MESH:D008175",)  # parent from the tree number C04.588.100
    # C04.588 is not in the file: no link
    assert concept(ld, "MESH:D008175").parents == ()


# traces: AC-11.5.1
def test_chembl_names_and_codes_are_exact_synonyms_of_one_id(
    loads: list[VocabularyLoad],
) -> None:
    ld = by_vocab(loads, "chembl", "ChEMBL_99")
    assert [c.concept_id for c in ld.concepts] == [
        "CHEMBL9201",
        "CHEMBL9202",
        "CHEMBL9203",
        "CHEMBL9204",
    ]  # CHEMBL9205 has no name at all
    sotorasib = concept(ld, "CHEMBL9201")
    assert sotorasib.preferred_name == "SOTORASIB"
    assert {s.text for s in sotorasib.synonyms} == {
        "AMG 510",
        "AMG-510",
        "Lumakras",
        "Lumykras",
    }
    # no pref_name: the ChEMBL ID, the code is a synonym
    unnamed = concept(ld, "CHEMBL9204")
    assert unnamed.preferred_name == "CHEMBL9204"
    assert [s.text for s in unnamed.synonyms] == ["D3S-001"]


# traces: AC-11.5.1
def test_bronze_keeps_the_bytes_and_a_fetch_record_per_file(raw_dir: Path) -> None:
    loads, store = build_loads(raw_dir)
    records = {r["file_name"]: r for r in read_fetch_records(store, "hgnc")}
    rec = records[HGNC_V1]
    assert rec["identifiers"] == {"version": "2026-10-01"}
    assert rec["storage"] == "object"
    assert store.objects[rec["bronze_key"]] == (raw_dir / "hgnc" / HGNC_V1).read_bytes()
    hgnc = next(ld for ld in loads if ld.vocab == "hgnc")
    assert hgnc.source_sha256 == rec["sha256"] and hgnc.bronze_key == rec["bronze_key"]
    ncbi = next(ld for ld in loads if ld.vocab == "ncbi_gene")
    shas = [r["sha256"] for r in read_fetch_records(store, "ncbi_gene")]
    assert len(shas) == 2 and ncbi.source_sha256 == combine_sha256(shas)
    assert ncbi.bronze_key is None  # two files: no single key


# traces: AC-11.5.1
def test_file_names_without_a_valid_release_date_are_refused(
    raw_dir: Path, tmp_path: Path
) -> None:
    store = InMemoryObjectStore()
    kw = {"raw_dir": raw_dir, "store": store, "clock": StepClock(), "run_id": "run-x"}
    stage_file(raw_dir, "hgnc", "hgnc_complete_set.json", b"{}")
    stage_file(raw_dir, "hgnc", "hgnc_complete_set_2026-13-45.json", b"{}")
    stage_file(raw_dir, "mondo", "mondo_latest.obo", b"")
    stage_file(raw_dir, "ncbi_gene", "gene_info.tsv", b"")
    with pytest.raises(ValueError, match="HGNC complete set"):
        HgncConnector(**kw).describe("hgnc_complete_set.json", "complete_set")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="month must be"):
        HgncConnector(**kw).describe(  # type: ignore[arg-type]
            "hgnc_complete_set_2026-13-45.json", "complete_set"
        )
    with pytest.raises(ValueError, match="MONDO"):
        MondoConnector(**kw).describe("mondo_latest.obo", "ontology")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="NCBI"):
        NcbiGeneConnector(**kw).describe("gene_info.tsv", "gene_info")  # type: ignore[arg-type]


# traces: AC-11.5.1
def test_build_load_refuses_duplicates_unknown_lines_and_unknown_vocabularies() -> None:
    def line(cid: str) -> bytes:
        return json.dumps(
            {
                "type": "concept",
                "id": cid,
                "entity_type": "gene",
                "name": "X",
                "species": None,
                "obsolete": False,
                "replaced_by": [],
                "synonyms": [],
                "parents": [],
                "xrefs": [],
                "tree_numbers": [],
            }
        ).encode()

    kw = {"source_sha256": "0" * 64, "bronze_key": None}
    with pytest.raises(ValueError, match="duplicate concept id"):
        build_load("hgnc", "v", [line("HGNC:1") + b"\n" + line("HGNC:1")], **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown parsed line"):
        build_load("hgnc", "v", [b'{"type": "surprise"}'], **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown vocabulary"):
        build_load("cosmic", "v", [], **kw)  # type: ignore[arg-type]


def test_make_concept_cleans_and_orders() -> None:
    c = make_concept(
        "X:1",
        "gene",
        "  Name" + chr(0xA0) + " One ",
        synonyms=[
            Synonym("beta"),
            Synonym("alpha", "related"),
            Synonym("alpha"),  # exact beats related for the same text
            Synonym("Name One"),  # the preferred name is not repeated
        ],
        parents=["X:1", "X:0"],  # never its own parent
    )
    assert c.preferred_name == "Name One"
    assert c.synonyms == (Synonym("alpha", "exact"), Synonym("beta", "exact"))
    assert c.parents == ("X:0",)
    with pytest.raises(ValueError, match="usable preferred name"):
        make_concept("X:2", "gene", "\x07")
    with pytest.raises(ValueError, match="unknown entity type"):
        make_concept("X:3", "planet", "Mars")

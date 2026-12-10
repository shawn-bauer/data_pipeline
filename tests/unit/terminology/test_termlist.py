"""The KRAS term list: content, flags, determinism and versioning (AC-11.5.3, AC-10.1.8)."""

from __future__ import annotations

import pytest

from kras.terminology.model import VocabularyLoad
from kras.terminology.service import InMemoryTerminology
from kras.terminology.termlist import (
    PilotCompound,
    TermListError,
    Variant,
    build_term_list,
)
from tests.support.terminology_files import PINS

PILOT = [
    PilotCompound("CHEMBL9201", True),  # sotorasib
    PilotCompound("CHEMBL9202", True),  # adagrasib
    PilotCompound("CHEMBL9203", False),  # a MEK inhibitor: not kras_mechanism
]


# traces: AC-11.5.3
def test_generating_twice_from_the_same_versions_is_identical_and_versioned(
    loads: list[VocabularyLoad],
) -> None:
    first = build_term_list(InMemoryTerminology(loads, PINS), pilot_compounds=PILOT)
    second = build_term_list(InMemoryTerminology(loads, PINS), pilot_compounds=PILOT)
    assert first == second and first.rows_as_dicts() == second.rows_as_dicts()
    assert first.version.startswith("kras-terms-") and len(first.version) == 27
    assert dict(first.vocab_versions) == PINS
    # input order of the pilot list does not matter either
    reordered = build_term_list(
        InMemoryTerminology(loads, PINS), pilot_compounds=list(reversed(PILOT))
    )
    assert reordered.version == first.version


# traces: AC-11.5.3
def test_a_different_vocabulary_version_or_pilot_list_gives_a_different_version(
    loads: list[VocabularyLoad],
) -> None:
    base = build_term_list(InMemoryTerminology(loads, PINS), pilot_compounds=PILOT)
    later = build_term_list(
        InMemoryTerminology(loads, {**PINS, "hgnc": "2026-11-01"}),
        pilot_compounds=PILOT,
    )
    fewer = build_term_list(InMemoryTerminology(loads, PINS), pilot_compounds=PILOT[:1])
    assert len({base.version, later.version, fewer.version}) == 3
    assert "KRAS4B" in later.terms() and "KRAS4B" not in base.terms()


# traces: AC-11.5.3
def test_the_list_holds_gene_symbols_and_aliases_variants_and_flagged_compounds(
    service: InMemoryTerminology,
) -> None:
    tl = build_term_list(service, pilot_compounds=PILOT)
    terms = set(tl.terms())
    # gene symbols and aliases, human and mouse (KRAS in any species, design Path 1 and 2)
    assert {"KRAS", "K-RAS", "KI-RAS", "KRAS2", "Kras", "K-Ras", "Ki-ras"} <= terms
    # other species roll up to the human gene; the species stays on the row
    symbols = {
        (r.term, r.entity_id, r.species) for r in tl.rows if r.kind == "gene_symbol"
    }
    assert symbols == {
        ("KRAS", "HGNC:6407", 9606),
        ("Kras", "HGNC:6407", 10090),
        ("Kras", "HGNC:6407", 10116),
    }
    assert {r.species for r in tl.rows if r.term == "K-Ras"} == {10090}
    assert {r.source for r in tl.rows if r.term == "K-Ras"} == {"ncbi_gene@2026-12-01"}
    assert {r.species for r in tl.rows if r.kind in ("variant", "compound")} == {None}
    # variants: protein HGVS and short forms, normalised to p.Gly12Cys
    assert {"p.Gly12Cys", "Gly12Cys", "p.G12C", "G12C", "Q61H", "G13D"} <= terms
    assert {r.entity_id for r in tl.rows if r.term == "G12C"} == {"p.Gly12Cys"}
    # compounds: names and codes of the flagged pilot compounds only
    assert {
        "SOTORASIB",
        "AMG 510",
        "AMG-510",
        "Lumakras",
        "MRTX849",
        "Krazati",
    } <= terms
    # not other RAS genes, not unflagged compounds, not their codes (AC-10.1.7)
    assert not terms & {"HRAS", "NRAS", "TRAMETINIB", "GSK1120212", "Mekinist"}
    # every row says where it came from
    sources = {r.source for r in tl.rows}
    assert sources == {
        "hgnc@2026-10-01",
        "ncbi_gene@2026-12-01",
        "chembl@ChEMBL_99",
        "hgvs",
    }


# traces: AC-11.5.3
def test_rows_are_sorted_unique_and_flat(service: InMemoryTerminology) -> None:
    tl = build_term_list(service, pilot_compounds=PILOT)
    keys = [
        (r.term.casefold(), r.term, r.kind, r.entity_id, r.species or 0)
        for r in tl.rows
    ]
    assert keys == sorted(keys) and len(set(tl.rows)) == len(tl.rows)
    rows = tl.rows_as_dicts()
    flat = {"term", "kind", "entity_id", "source", "species", "list_version"}
    assert all(set(r) == flat for r in rows)
    assert {r["list_version"] for r in rows} == {tl.version}


# traces: AC-11.5.3
def test_unknown_genes_and_compounds_are_errors_not_silent_gaps(
    service: InMemoryTerminology,
) -> None:
    with pytest.raises(TermListError, match="CHEMBL0"):
        build_term_list(service, pilot_compounds=[PilotCompound("CHEMBL0", True)])
    with pytest.raises(TermListError, match="HGNC:1"):
        build_term_list(service, pilot_compounds=[], gene_ids=["HGNC:1"])
    # a compound that is not flagged is not even looked up
    assert build_term_list(service, pilot_compounds=[PilotCompound("CHEMBL0", False)])
    # an obsolete gene ID is followed to its replacement
    tl = build_term_list(service, pilot_compounds=[], gene_ids=["HGNC:99001"])
    assert "KRAS" in tl.terms("gene_symbol")


# traces: AC-11.5.3
def test_variant_forms() -> None:
    v = Variant("G", 12, "C")
    assert v.hgvs == "p.Gly12Cys"
    assert v.forms() == ("p.Gly12Cys", "Gly12Cys", "p.G12C", "G12C")
    with pytest.raises(ValueError, match="not a protein substitution"):
        Variant("B", 12, "C")
    with pytest.raises(ValueError, match="not a protein substitution"):
        Variant("G", 0, "C")

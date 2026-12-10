"""Term list edge cases: pilot entries, obsolete orthologs, what the version covers (AC-11.5.3)."""

from __future__ import annotations

import pytest

from kras.terminology.model import Synonym, VocabularyLoad, make_concept
from kras.terminology.service import InMemoryTerminology
from kras.terminology.termlist import PilotCompound, TermListError, build_term_list

SHA = "0" * 64


def genes(
    vocab: str,
    version: str,
    *rows: tuple[str, str, int, bool],
    orthologs: tuple[tuple[str, str], ...] = (),
) -> VocabularyLoad:
    return VocabularyLoad(
        vocab,
        version,
        SHA,
        None,
        tuple(
            make_concept(
                cid,
                "gene",
                name,
                species_taxid=taxid,
                obsolete=obsolete,
                synonyms=[Synonym(f"{name} alias")],
            )
            for cid, name, taxid, obsolete in rows
        ),
        orthologs=orthologs,
    )


# traces: AC-11.5.3
def test_a_pilot_entry_that_is_a_gene_id_is_an_error_not_a_compound(
    service: InMemoryTerminology,
) -> None:
    with pytest.raises(TermListError, match="HGNC:6407"):
        build_term_list(service, pilot_compounds=[PilotCompound("HGNC:6407", True)])


# traces: AC-11.5.3
def test_an_obsolete_ortholog_contributes_no_rows() -> None:
    hgnc = genes("hgnc", "1", ("HGNC:1", "AAA", 9606, False))
    ncbi = genes(
        "ncbi_gene",
        "1",
        ("NCBIGene:10", "Live", 10090, False),
        ("NCBIGene:11", "Dead", 10116, True),
        orthologs=(("NCBIGene:10", "HGNC:1"), ("NCBIGene:11", "HGNC:1")),
    )
    reader = InMemoryTerminology([hgnc, ncbi], {"hgnc": "1", "ncbi_gene": "1"})
    dead = reader.get("NCBIGene:11")
    assert dead is not None and dead.obsolete  # it is linked, just not usable
    tl = build_term_list(reader, pilot_compounds=[], gene_ids=["HGNC:1"], variants=[])
    assert tl.terms() == ("AAA", "AAA alias", "Live", "Live alias")
    assert {(r.entity_id, r.species) for r in tl.rows} == {
        ("HGNC:1", 9606),
        ("HGNC:1", 10090),
    }


# traces: AC-11.5.3
def test_changing_only_the_pins_changes_the_version_when_the_rows_are_identical() -> (
    None
):
    # gene_ids=() so no row names a vocabulary version; only the variants remain
    one = genes("hgnc", "1", ("HGNC:1", "AAA", 9606, False))
    two = genes("hgnc", "2", ("HGNC:1", "AAA", 9606, False))
    first = build_term_list(
        InMemoryTerminology([one, two], {"hgnc": "1"}), pilot_compounds=[], gene_ids=()
    )
    second = build_term_list(
        InMemoryTerminology([one, two], {"hgnc": "2"}), pilot_compounds=[], gene_ids=()
    )
    assert first.rows and first.rows == second.rows
    assert first.vocab_versions != second.vocab_versions
    assert first.version != second.version

"""The versioned KRAS term list for corpus selection Path 2 (WU17, AC-11.5.3; AC-10.1.8).

Generated from the terminology service under pinned vocabulary versions; same pins and same
inputs give a byte-identical list with the same version string, no clock, no randomness.

Content (design, Corpus selection Path 2):

* ``gene_symbol`` and ``gene_alias``: the KRAS gene and its orthologs in other species (human
  ``HGNC:6407`` and mouse ``NCBIGene:16653`` by default): preferred symbol and exact synonyms
  as the vocabularies give them (``KRAS``, ``K-RAS``, ``K-Ras``, ``Ki-ras``, ``KRAS2``, ``Kras``).
  Forms of other species roll up to the human gene: their ``entity_id`` is ``HGNC:6407`` and
  their ``species`` is the organism they were recorded for (10090 for mouse), so a match can be
  reported or restricted by species (owner decision 2026-12-10);
* ``variant``: protein HGVS and short forms of KRAS variants (``p.Gly12Cys``, ``Gly12Cys``,
  ``p.G12C``, ``G12C``). Variants are not a vocabulary loaded by the terminology service yet, so
  they come from ``variants`` (default ``KRAS_HOTSPOT_VARIANTS``); the row's entity is the
  normalised ``p.Gly12Cys``. Whether a short form counts only next to a KRAS term is the
  matcher's rule (WU18), not encoded here;
* ``compound``: preferred name and exact synonyms (names and development codes) of the pilot
  compounds flagged ``kras_mechanism``. The pilot list is passed in (``selection.pilot_compounds``
  is empty until the owner reviews it); a compound without the flag contributes nothing
  (AC-10.1.7: broadly used compounds do not select papers), and a flagged ID that the pinned
  ChEMBL does not know is an error, never a silent gap.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.terminology.model import Concept
from kras.terminology.service import TerminologyReader

KRAS_GENE_IDS = ("HGNC:6407",)

THREE_LETTER = {
    "A": "Ala", "R": "Arg", "N": "Asn", "D": "Asp", "C": "Cys", "Q": "Gln",
    "E": "Glu", "G": "Gly", "H": "His", "I": "Ile", "L": "Leu", "K": "Lys",
    "M": "Met", "F": "Phe", "P": "Pro", "S": "Ser", "T": "Thr", "W": "Trp",
    "Y": "Tyr", "V": "Val",
}  # fmt: skip


@dataclass(frozen=True, order=True)
class Variant:
    """A protein substitution in one-letter code: ``Variant("G", 12, "C")`` is G12C."""

    ref: str
    pos: int
    alt: str

    def __post_init__(self) -> None:
        if self.ref not in THREE_LETTER or self.alt not in THREE_LETTER or self.pos < 1:
            raise ValueError(f"not a protein substitution: {self}")

    @property
    def hgvs(self) -> str:
        return f"p.{THREE_LETTER[self.ref]}{self.pos}{THREE_LETTER[self.alt]}"

    def forms(self) -> tuple[str, ...]:
        three = f"{THREE_LETTER[self.ref]}{self.pos}{THREE_LETTER[self.alt]}"
        one = f"{self.ref}{self.pos}{self.alt}"
        return (f"p.{three}", three, f"p.{one}", one)


KRAS_HOTSPOT_VARIANTS = (
    Variant("G", 12, "A"),
    Variant("G", 12, "C"),
    Variant("G", 12, "D"),
    Variant("G", 12, "R"),
    Variant("G", 12, "S"),
    Variant("G", 12, "V"),
    Variant("G", 13, "D"),
    Variant("Q", 61, "H"),
    Variant("Q", 61, "L"),
    Variant("Q", 61, "R"),
)


@dataclass(frozen=True)
class PilotCompound:
    """One entry of the pilot compound list: a ChEMBL ID and the ``kras_mechanism`` flag."""

    chembl_id: str
    kras_mechanism: bool


class TermListError(ValueError):
    """The inputs name a gene or compound the pinned vocabularies do not have."""


@dataclass(frozen=True)
class TermRow:
    """One term. ``entity_id`` is the normalised ID (human HGNC for any species of a gene);
    ``species`` is the NCBI taxon of the organism the form was recorded for (``None`` for
    variants and compounds) so a match can be reported or restricted by species."""

    term: str
    kind: str
    entity_id: str
    source: str  # "<vocabulary>@<version>", or "hgvs" for variant forms
    species: int | None = None


@dataclass(frozen=True)
class TermList:
    version: str
    vocab_versions: tuple[tuple[str, str], ...]
    rows: tuple[TermRow, ...]

    def rows_as_dicts(self) -> list[dict[str, Any]]:
        """Flat objects for the golden file and the harness diff tool."""
        return [
            {
                "term": r.term,
                "kind": r.kind,
                "entity_id": r.entity_id,
                "source": r.source,
                "species": r.species,
                "list_version": self.version,
            }
            for r in self.rows
        ]

    def terms(self, kind: str | None = None) -> tuple[str, ...]:
        """Distinct term strings, optionally of one kind, in list order."""
        seen: dict[str, None] = {}
        for r in self.rows:
            if kind is None or r.kind == kind:
                seen.setdefault(r.term)
        return tuple(seen)


def _source(c: Concept) -> str:
    return f"{c.vocab}@{c.vocab_version}"


def _gene_concepts(
    reader: TerminologyReader, gene_ids: Sequence[str]
) -> list[tuple[Concept, str]]:
    """The genes of the list and their orthologs, each with the normalised (human) ID it
    rolls up to. A form of mouse Kras is listed under ``HGNC:6407`` with species 10090."""
    found: dict[str, tuple[Concept, str]] = {}
    for gid in gene_ids:
        gene = reader.resolve(gid)
        if gene is None or gene.obsolete:
            raise TermListError(
                f"gene {gid} is not a live concept in the pinned versions"
            )
        found[gene.concept_id] = (gene, gene.concept_id)
        for other in gene.orthologs:
            ortholog = reader.get(other)
            if ortholog is not None and not ortholog.obsolete:
                found.setdefault(ortholog.concept_id, (ortholog, gene.concept_id))
    return [found[k] for k in sorted(found)]


# traces: AC-11.5.3
def build_term_list(
    reader: TerminologyReader,
    *,
    pilot_compounds: Sequence[PilotCompound],
    gene_ids: Sequence[str] = KRAS_GENE_IDS,
    variants: Sequence[Variant] = KRAS_HOTSPOT_VARIANTS,
) -> TermList:
    """Generate the KRAS term list from ``reader`` (see the module docstring)."""
    # traces: AC-0.7.8
    if "oncotree" in reader.versions:
        raise ValueError(
            "OncoTree is a cross-reference only (AC-0.7.8): refusing to build the term "
            "list from a reader that pins it"
        )
    rows: set[TermRow] = set()
    for gene, normalised in _gene_concepts(reader, gene_ids):
        taxid = gene.species_taxid
        rows.add(
            TermRow(
                gene.preferred_name, "gene_symbol", normalised, _source(gene), taxid
            )
        )
        for text in gene.exact_synonyms:
            rows.add(TermRow(text, "gene_alias", normalised, _source(gene), taxid))
    for variant in variants:
        for form in variant.forms():
            rows.add(TermRow(form, "variant", variant.hgvs, "hgvs"))
    missing = []
    for pilot in pilot_compounds:
        if not pilot.kras_mechanism:
            continue
        compound = reader.resolve(pilot.chembl_id)
        if compound is None or compound.entity_type != "compound":
            missing.append(pilot.chembl_id)
            continue
        for text in compound.names:
            rows.add(TermRow(text, "compound", compound.concept_id, _source(compound)))
    if missing:
        raise TermListError(
            f"pilot compounds not in the pinned ChEMBL: {sorted(missing)}"
        )
    ordered = tuple(
        sorted(
            rows,
            key=lambda r: (
                r.term.casefold(),
                r.term,
                r.kind,
                r.entity_id,
                r.species or 0,
            ),
        )
    )
    pins = tuple(sorted(reader.versions.items()))
    payload: dict[str, Any] = {
        "vocab_versions": [list(p) for p in pins],
        "rows": [[r.term, r.kind, r.entity_id, r.source, r.species] for r in ordered],
    }
    digest = hashlib.sha256(canonical_bytes(payload)).hexdigest()[:16]
    return TermList(version=f"kras-terms-{digest}", vocab_versions=pins, rows=ordered)

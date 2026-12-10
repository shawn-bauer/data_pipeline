"""Plain records of the terminology service (WU17, design Track B, entity model).

Standard library only: the sandboxed vocabulary parsers import this package inside the parser
image, which has no third-party packages (``psycopg`` lives in ``service.py`` alone).

A ``VocabularyLoad`` is one vocabulary at one version, as read from Bronze. A ``Concept`` is what
the service returns for one ID under a pinned set of versions: it adds the children (the
reverse of ``parents``) and the orthologs, which depend on which other vocabularies are pinned.

Synonym scopes: only ``exact`` synonyms are true equivalents (same ID) and may be exported to
the search synonym list (AC-11.5.2). ``related``, ``broad`` and ``narrow`` forms are kept for
lookup and display but never exported: hierarchy must not be encoded as synonyms.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

EXACT = "exact"
SCOPES = (EXACT, "related", "broad", "narrow")
ENTITY_TYPES = ("gene", "disease", "compound", "mesh_descriptor", "cancer_type")
# The xref ``source`` value with which MONDO marks a mapping as an exact match. From knowledge
# of MONDO OBO files (also seen: ``MONDO:equivalentObsolete`` and ``relatedTo`` variants); this
# is NOT verified against a real MONDO release.
EQUIVALENT_QUALIFIER = "MONDO:equivalentTo"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class VersionConflict(Exception):
    """A (vocabulary, version) is already loaded, or recorded in Bronze, from different bytes.

    Lives here, not in ``service.py``, so that the sandbox-safe ``loader`` can raise it without
    importing ``psycopg``. ``service`` re-exports the same class.
    """


def clean_text(text: str) -> str:
    """A name or synonym in one canonical form: NFC, whitespace collapsed, no control
    characters. Returns ``""`` for text that is empty or holds a control character (a
    forged or corrupt label is dropped rather than repaired)."""
    flat = " ".join(unicodedata.normalize("NFC", text).split())
    return "" if _CONTROL.search(flat) else flat


@dataclass(frozen=True, order=True)
class Synonym:
    text: str
    scope: str = EXACT

    def __post_init__(self) -> None:
        if self.scope not in SCOPES:
            raise ValueError(f"unknown synonym scope {self.scope!r}")
        if not self.text or clean_text(self.text) != self.text:
            raise ValueError(f"synonym {self.text!r} is not in clean form")


@dataclass(frozen=True, order=True)
class Xref:
    """A cross-reference to another vocabulary.

    ``qualifier`` is the OBO ``source`` annotation of the xref ("" when there was none), several
    values sorted and joined with ``|``. MONDO marks a mapping it considers an exact match with
    ``MONDO:equivalentTo``; anything else (related, broader, no annotation) is not equivalence.
    """

    db: str
    id: str
    qualifier: str = ""

    @property
    def is_equivalent(self) -> bool:
        return EQUIVALENT_QUALIFIER in self.qualifier.split("|")


@dataclass(frozen=True)
class ConceptRecord:
    """One concept of one vocabulary load. Every collection is sorted and duplicate-free
    (build it with ``make_concept``)."""

    concept_id: str
    entity_type: str
    preferred_name: str
    species_taxid: int | None = None
    obsolete: bool = False
    replaced_by: tuple[str, ...] = ()
    synonyms: tuple[Synonym, ...] = ()
    parents: tuple[str, ...] = ()
    xrefs: tuple[Xref, ...] = ()


def make_concept(
    concept_id: str,
    entity_type: str,
    preferred_name: str,
    *,
    species_taxid: int | None = None,
    obsolete: bool = False,
    replaced_by: tuple[str, ...] | list[str] = (),
    synonyms: tuple[Synonym, ...] | list[Synonym] = (),
    parents: tuple[str, ...] | list[str] = (),
    xrefs: tuple[Xref, ...] | list[Xref] = (),
) -> ConceptRecord:
    """Validate and normalise a concept: clean names, exact beats other scopes for the same
    text, sorted unique collections, the preferred name never repeated as a synonym."""
    if not concept_id or clean_text(concept_id) != concept_id:
        raise ValueError(f"bad concept id {concept_id!r}")
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"unknown entity type {entity_type!r}")
    name = clean_text(preferred_name)
    if not name:
        raise ValueError(f"{concept_id} has no usable preferred name")
    best: dict[str, str] = {}
    for syn in synonyms:
        text = clean_text(syn.text)
        if not text or text == name:
            continue
        if syn.scope == EXACT or text not in best:
            best[text] = syn.scope
    return ConceptRecord(
        concept_id=concept_id,
        entity_type=entity_type,
        preferred_name=name,
        species_taxid=species_taxid,
        obsolete=obsolete,
        replaced_by=tuple(sorted(set(replaced_by))),
        synonyms=tuple(sorted(Synonym(t, s) for t, s in best.items())),
        parents=tuple(sorted(set(parents) - {concept_id})),
        xrefs=tuple(sorted(set(xrefs))),
    )


@dataclass(frozen=True)
class VocabularyLoad:
    """One vocabulary at one version, with the Bronze object it came from.

    ``orthologs`` (NCBI Gene only): pairs ``(gene_id, human_gene_id)`` where the human gene is
    an ``NCBIGene:`` ID; they are linked to HGNC at query time through the pinned HGNC
    cross-references, so loads stay independent of each other.
    """

    vocab: str
    version: str
    source_sha256: str
    bronze_key: str | None
    concepts: tuple[ConceptRecord, ...]
    orthologs: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, order=True)
class Candidate:
    """One reading of an ambiguous surface form (owner decision 2026-12-10).

    ``candidate_id`` is the normalised primary ID the reading rolls up to (human HGNC for a
    mouse gene); ``vocab``/``vocab_version`` are the vocabulary of that ID; ``source_id`` is the
    concept the form was recorded on and ``species_taxid`` its organism (``None`` when the
    concept has none). Entity linking chooses among the candidates by context (AC-12.x).
    """

    form: str
    candidate_id: str
    source_id: str
    vocab: str
    vocab_version: str
    species_taxid: int | None = None


@dataclass(frozen=True)
class Concept:
    """A concept as the service returns it under pinned vocabulary versions."""

    concept_id: str
    vocab: str
    vocab_version: str
    entity_type: str
    preferred_name: str
    species_taxid: int | None
    obsolete: bool
    replaced_by: tuple[str, ...]
    synonyms: tuple[Synonym, ...]
    parents: tuple[str, ...]
    children: tuple[str, ...]
    xrefs: tuple[Xref, ...]
    orthologs: tuple[str, ...]

    @property
    def exact_synonyms(self) -> tuple[str, ...]:
        """Texts of the same-ID synonyms (sorted)."""
        return tuple(s.text for s in self.synonyms if s.scope == EXACT)

    @property
    def names(self) -> tuple[str, ...]:
        """Preferred name plus exact synonyms, the surface forms of this one ID."""
        return (self.preferred_name, *self.exact_synonyms)

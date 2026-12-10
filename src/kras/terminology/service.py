"""Terminology service: versioned lookup of IDs, names, synonyms, hierarchy, cross-references
and orthologs (WU17, AC-11.5.1; design Track B).

Two implementations of one reader interface:

* ``PostgresTerminology``: the pilot store (Postgres tables from migration ``0001_terminology``)
  and ``store_vocabulary`` that writes one load;
* ``InMemoryTerminology``: the same answers from ``VocabularyLoad`` objects, for tests and the
  golden outputs that must run without Docker. An integration test checks that both agree.

Both are PINNED: constructed with ``{vocab: version}``, they see only those loads, so the same
pins always return the same answers whatever else is loaded. A vocabulary that is not pinned is
invisible; a pin that was never loaded is an error.

Orthologs are links to human genes through the pinned HGNC cross-references: an NCBI Gene record
of another species (mouse Kras, ``NCBIGene:16653``) is linked to the human NCBI gene in the
NCBI orthology file, and that gene maps to HGNC through the HGNC ``NCBIGene`` cross-reference
(``NCBIGene:3845`` to ``HGNC:6407``). The relation is returned from both ends. A human gene
with no HGNC entry in the pinned version is returned as its ``NCBIGene:`` ID (the loss is
visible, not dropped).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, Protocol

import psycopg

from kras.terminology.model import (
    EXACT,
    Candidate,
    Concept,
    ConceptRecord,
    Synonym,
    VersionConflict,
    VocabularyLoad,
    Xref,
)

# VersionConflict moved to model.py (WU23); re-exported here as the same class.
__all__ = [
    "InMemoryTerminology",
    "PostgresTerminology",
    "TerminologyReader",
    "UnknownVersion",
    "VersionConflict",
    "store_ambiguities",
    "store_vocabulary",
]

log = logging.getLogger(__name__)

MAX_REPLACEMENT_HOPS = 10


class UnknownVersion(Exception):
    """A pinned (vocabulary, version) has not been loaded."""


class TerminologyReader(Protocol):
    """What term-list and synonym generation need from a terminology service."""

    @property
    def versions(self) -> Mapping[str, str]: ...

    def get(self, concept_id: str) -> Concept | None: ...

    def resolve(self, concept_id: str) -> Concept | None: ...

    def find(
        self, text: str, *, scopes: Sequence[str] = (EXACT,)
    ) -> tuple[str, ...]: ...

    def by_xref(self, db: str, ident: str) -> tuple[str, ...]: ...

    def iter_concepts(self, vocab: str | None = None) -> Iterator[Concept]: ...

    def candidates(self, form: str) -> tuple[Candidate, ...]: ...


def _resolve(reader: TerminologyReader, concept_id: str) -> Concept | None:
    """Follow ``replaced_by`` from an obsolete concept to its single live replacement.

    An obsolete concept with no replacement, several replacements or a cycle is returned as it
    is (the caller sees ``obsolete``); an unknown ID is ``None``.
    """
    seen: set[str] = set()
    concept = reader.get(concept_id)
    while (
        concept is not None
        and concept.obsolete
        and len(concept.replaced_by) == 1
        and concept.concept_id not in seen
        and len(seen) < MAX_REPLACEMENT_HOPS
    ):
        seen.add(concept.concept_id)
        nxt = reader.get(concept.replaced_by[0])
        if nxt is None:
            break
        concept = nxt
    return concept


# -- in memory ---------------------------------------------------------------------------------


class InMemoryTerminology:
    """The terminology service over ``VocabularyLoad`` objects (see the module docstring)."""

    def __init__(
        self,
        loads: Iterable[VocabularyLoad],
        versions: Mapping[str, str],
        *,
        ambiguities: Iterable[Candidate] = (),
    ) -> None:
        """``ambiguities``: the ambiguity table of the synonym export for these pins
        (``SynonymExport.ambiguities``); empty when none was generated."""
        self._ambiguities: dict[str, list[Candidate]] = {}
        for cand in sorted(ambiguities):
            self._ambiguities.setdefault(cand.form, []).append(cand)
        by_key = {(ld.vocab, ld.version): ld for ld in loads}
        missing = [
            f"{v}@{n}" for v, n in sorted(versions.items()) if (v, n) not in by_key
        ]
        if missing:
            raise UnknownVersion(f"not loaded: {', '.join(missing)}")
        self._versions = dict(sorted(versions.items()))
        self._loads = [by_key[(v, n)] for v, n in self._versions.items()]
        self._records: dict[str, tuple[ConceptRecord, VocabularyLoad]] = {}
        for ld in self._loads:
            for rec in ld.concepts:
                self._records.setdefault(rec.concept_id, (rec, ld))
        self._children: dict[str, set[str]] = {}
        for rec, _ in self._records.values():
            for parent in rec.parents:
                self._children.setdefault(parent, set()).add(rec.concept_id)
        self._orthologs = self._link_orthologs()

    @property
    def versions(self) -> Mapping[str, str]:
        return dict(self._versions)

    def _link_orthologs(self) -> dict[str, set[str]]:
        entrez_to_hgnc: dict[str, str] = {}
        for ld in self._loads:
            if ld.vocab != "hgnc":
                continue
            for rec in ld.concepts:
                for x in rec.xrefs:
                    if x.db == "NCBIGene":
                        entrez_to_hgnc[f"NCBIGene:{x.id}"] = rec.concept_id
        links: dict[str, set[str]] = {}
        for ld in self._loads:
            for gene, human in ld.orthologs:
                if gene not in self._records:
                    continue
                target = entrez_to_hgnc.get(human, human)
                links.setdefault(gene, set()).add(target)
                links.setdefault(target, set()).add(gene)
        return links

    def _concept(self, rec: ConceptRecord, ld: VocabularyLoad) -> Concept:
        return Concept(
            concept_id=rec.concept_id,
            vocab=ld.vocab,
            vocab_version=ld.version,
            entity_type=rec.entity_type,
            preferred_name=rec.preferred_name,
            species_taxid=rec.species_taxid,
            obsolete=rec.obsolete,
            replaced_by=rec.replaced_by,
            synonyms=rec.synonyms,
            parents=rec.parents,
            children=tuple(sorted(self._children.get(rec.concept_id, ()))),
            xrefs=rec.xrefs,
            orthologs=tuple(sorted(self._orthologs.get(rec.concept_id, ()))),
        )

    def get(self, concept_id: str) -> Concept | None:
        hit = self._records.get(concept_id)
        return None if hit is None else self._concept(*hit)

    def resolve(self, concept_id: str) -> Concept | None:
        return _resolve(self, concept_id)

    def find(self, text: str, *, scopes: Sequence[str] = (EXACT,)) -> tuple[str, ...]:
        wanted = text.casefold()
        hits = set()
        for cid, (rec, _) in self._records.items():
            if rec.preferred_name.casefold() == wanted or any(
                s.scope in scopes and s.text.casefold() == wanted for s in rec.synonyms
            ):
                hits.add(cid)
        return tuple(sorted(hits))

    def by_xref(self, db: str, ident: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                cid
                for cid, (rec, _) in self._records.items()
                if any(x.db == db and x.id == ident for x in rec.xrefs)
            )
        )

    def candidates(self, form: str) -> tuple[Candidate, ...]:
        """Every reading of an ambiguous surface form (case and spacing are ignored), or
        ``()`` when the form is not ambiguous."""
        return tuple(self._ambiguities.get(" ".join(form.lower().split()), ()))

    def iter_concepts(self, vocab: str | None = None) -> Iterator[Concept]:
        # Same order as the Postgres reader: by vocabulary, then by concept ID.
        for ld in (
            self._loads
            if vocab is None
            else [x for x in self._loads if x.vocab == vocab]
        ):
            for rec in sorted(ld.concepts, key=lambda r: r.concept_id):
                if self._records[rec.concept_id][1] is ld:
                    yield self._concept(rec, ld)


# -- Postgres ----------------------------------------------------------------------------------

_PIN = "pin(vocab, version) AS (SELECT * FROM unnest(%(vocabs)s::text[], %(versions)s::text[]))"


def store_vocabulary(conn: psycopg.Connection[Any], load: VocabularyLoad) -> bool:
    """Write one vocabulary load in a single transaction. Returns ``False`` if the same
    (vocabulary, version) is already stored from the same bytes (nothing is written);
    raises ``VersionConflict`` if it is stored from different bytes."""
    key = (load.vocab, load.version)
    with conn.transaction():
        row = conn.execute(
            "SELECT source_sha256 FROM vocabulary_load WHERE vocab = %s AND version = %s FOR UPDATE",
            key,
        ).fetchone()
        if row is not None:
            if row[0] == load.source_sha256:
                return False
            raise VersionConflict(
                f"{load.vocab}@{load.version} is loaded from other bytes"
            )
        conn.execute(
            "INSERT INTO vocabulary_load (vocab, version, source_sha256, bronze_key, concept_count) "
            "VALUES (%s, %s, %s, %s, %s)",
            (*key, load.source_sha256, load.bronze_key, len(load.concepts)),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO concept (vocab, version, concept_id, entity_type, preferred_name, "
                "species_taxid, obsolete, replaced_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        *key,
                        c.concept_id,
                        c.entity_type,
                        c.preferred_name,
                        c.species_taxid,
                        c.obsolete,
                        list(c.replaced_by),
                    )
                    for c in load.concepts
                ],
            )
            cur.executemany(
                "INSERT INTO concept_synonym (vocab, version, concept_id, synonym, scope) "
                "VALUES (%s, %s, %s, %s, %s)",
                [
                    (*key, c.concept_id, s.text, s.scope)
                    for c in load.concepts
                    for s in c.synonyms
                ],
            )
            cur.executemany(
                "INSERT INTO concept_parent (vocab, version, concept_id, parent_id) "
                "VALUES (%s, %s, %s, %s)",
                [(*key, c.concept_id, p) for c in load.concepts for p in c.parents],
            )
            cur.executemany(
                "INSERT INTO concept_xref "
                "(vocab, version, concept_id, xref_db, xref_id, xref_qualifier) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (*key, c.concept_id, x.db, x.id, x.qualifier)
                    for c in load.concepts
                    for x in c.xrefs
                ],
            )
            cur.executemany(
                "INSERT INTO ortholog_edge (vocab, version, concept_id, human_gene_id) "
                "VALUES (%s, %s, %s, %s)",
                [(*key, gene, human) for gene, human in load.orthologs],
            )
    return True


def store_ambiguities(
    conn: psycopg.Connection[Any], set_id: str, candidates: Iterable[Candidate]
) -> bool:
    """Write the ambiguity table of one synonym export (``SynonymExport.set_id``). Returns
    ``False`` when that set is already stored (it is derived data: same set ID, same rows)."""
    with conn.transaction():
        if conn.execute(
            "SELECT 1 FROM ambiguity_set WHERE set_id = %s FOR UPDATE", (set_id,)
        ).fetchone():
            return False
        conn.execute("INSERT INTO ambiguity_set (set_id) VALUES (%s)", (set_id,))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ambiguous_form (set_id, form, candidate_id, source_id, vocab, "
                "vocab_version, species_taxid) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        set_id,
                        c.form,
                        c.candidate_id,
                        c.source_id,
                        c.vocab,
                        c.vocab_version,
                        c.species_taxid,
                    )
                    for c in candidates
                ],
            )
    return True


class PostgresTerminology:
    """The pilot terminology store, pinned to ``versions`` (see the module docstring).

    ``ambiguity_set``: the ``SynonymExport.set_id`` whose ambiguity table ``candidates`` reads.
    """

    def __init__(
        self,
        conn: psycopg.Connection[Any],
        versions: Mapping[str, str],
        *,
        ambiguity_set: str | None = None,
    ) -> None:
        self._ambiguity_set = ambiguity_set
        self._conn = conn
        self._versions = dict(sorted(versions.items()))
        self._pins = {
            "vocabs": list(self._versions),
            "versions": list(self._versions.values()),
        }
        loaded = {
            (str(v), str(n))
            for v, n in conn.execute("SELECT vocab, version FROM vocabulary_load")
        }
        missing = [
            f"{v}@{n}" for v, n in self._versions.items() if (v, n) not in loaded
        ]
        if missing:
            raise UnknownVersion(f"not loaded: {', '.join(missing)}")

    @property
    def versions(self) -> Mapping[str, str]:
        return dict(self._versions)

    def _rows(self, sql: str, **params: object) -> list[tuple[Any, ...]]:
        query = f"WITH {_PIN} {sql}"  # only static SQL text from this module is formatted in
        return self._conn.execute(query.encode(), {**self._pins, **params}).fetchall()

    def _fetch(self, ids: list[str] | None, vocab: str | None = None) -> list[Concept]:
        rows = self._rows(
            "SELECT c.concept_id, c.vocab, c.version, c.entity_type, c.preferred_name, "
            "c.species_taxid, c.obsolete, c.replaced_by FROM concept c "
            "JOIN pin p ON p.vocab = c.vocab AND p.version = c.version "
            "WHERE (%(ids)s::text[] IS NULL OR c.concept_id = ANY(%(ids)s::text[])) "
            "AND (%(vocab)s::text IS NULL OR c.vocab = %(vocab)s::text) "
            "ORDER BY c.concept_id",
            ids=ids,
            vocab=vocab,
        )
        if not rows:
            return []
        # Ordering is done here, by code point, not by SQL: the database collation differs
        # from Python's order and both readers must list concepts the same way.
        rows.sort(key=lambda r: str(r[0]))
        got = [str(r[0]) for r in rows]
        syn = self._group(
            "SELECT s.concept_id, s.synonym, s.scope FROM concept_synonym s "
            "JOIN pin p ON p.vocab = s.vocab AND p.version = s.version "
            "WHERE s.concept_id = ANY(%(ids)s::text[]) ORDER BY s.concept_id, s.synonym",
            got,
        )
        parents = self._group(
            "SELECT t.concept_id, t.parent_id FROM concept_parent t "
            "JOIN pin p ON p.vocab = t.vocab AND p.version = t.version "
            "WHERE t.concept_id = ANY(%(ids)s::text[]) ORDER BY t.concept_id, t.parent_id",
            got,
        )
        children = self._group(
            "SELECT t.parent_id, t.concept_id FROM concept_parent t "
            "JOIN pin p ON p.vocab = t.vocab AND p.version = t.version "
            "WHERE t.parent_id = ANY(%(ids)s::text[]) ORDER BY t.parent_id, t.concept_id",
            got,
        )
        xrefs = self._group(
            "SELECT x.concept_id, x.xref_db, x.xref_id, x.xref_qualifier FROM concept_xref x "
            "JOIN pin p ON p.vocab = x.vocab AND p.version = x.version "
            "WHERE x.concept_id = ANY(%(ids)s::text[]) "
            "ORDER BY x.concept_id, x.xref_db, x.xref_id, x.xref_qualifier",
            got,
        )
        orth = self._orthologs(got)
        return [
            Concept(
                concept_id=str(r[0]),
                vocab=str(r[1]),
                vocab_version=str(r[2]),
                entity_type=str(r[3]),
                preferred_name=str(r[4]),
                species_taxid=None if r[5] is None else int(r[5]),
                obsolete=bool(r[6]),
                replaced_by=tuple(sorted(r[7])),
                synonyms=tuple(
                    sorted(Synonym(str(a), str(b)) for a, b in syn.get(r[0], []))
                ),
                parents=tuple(sorted(str(a[0]) for a in parents.get(r[0], []))),
                children=tuple(sorted(str(a[0]) for a in children.get(r[0], []))),
                xrefs=tuple(
                    sorted(
                        Xref(str(a), str(b), str(q)) for a, b, q in xrefs.get(r[0], [])
                    )
                ),
                orthologs=tuple(sorted(orth.get(r[0], set()))),
            )
            for r in rows
        ]

    def _group(self, sql: str, ids: list[str]) -> dict[str, list[tuple[Any, ...]]]:
        out: dict[str, list[tuple[Any, ...]]] = {}
        for row in self._rows(sql, ids=ids):
            out.setdefault(str(row[0]), []).append(tuple(row[1:]))
        return out

    def _orthologs(self, ids: list[str]) -> dict[str, set[str]]:
        # Non-human gene -> human gene (as HGNC when the pinned HGNC has the cross-reference).
        forward = self._rows(
            "SELECT e.concept_id, COALESCE(h.concept_id, e.human_gene_id) "
            "FROM ortholog_edge e JOIN pin p ON p.vocab = e.vocab AND p.version = e.version "
            "LEFT JOIN (SELECT x.concept_id, x.xref_id FROM concept_xref x "
            "           JOIN pin hp ON hp.vocab = x.vocab AND hp.version = x.version "
            "           WHERE x.vocab = 'hgnc' AND x.xref_db = 'NCBIGene') h "
            "  ON 'NCBIGene:' || h.xref_id = e.human_gene_id "
            "WHERE e.concept_id = ANY(%(ids)s::text[])",
            ids=ids,
        )
        # Human gene (HGNC) -> the non-human genes that name it.
        reverse = self._rows(
            "SELECT h.concept_id, e.concept_id FROM concept_xref h "
            "JOIN pin hp ON hp.vocab = h.vocab AND hp.version = h.version "
            "JOIN ortholog_edge e ON e.human_gene_id = 'NCBIGene:' || h.xref_id "
            "JOIN pin ep ON ep.vocab = e.vocab AND ep.version = e.version "
            "WHERE h.vocab = 'hgnc' AND h.xref_db = 'NCBIGene' AND h.concept_id = ANY(%(ids)s::text[])",
            ids=ids,
        )
        # Human genes with no HGNC entry appear as an NCBIGene ID: link them back too.
        reverse_unmapped = self._rows(
            "SELECT e.human_gene_id, e.concept_id FROM ortholog_edge e "
            "JOIN pin p ON p.vocab = e.vocab AND p.version = e.version "
            "WHERE e.human_gene_id = ANY(%(ids)s::text[])",
            ids=ids,
        )
        out: dict[str, set[str]] = {}
        for a, b in (*forward, *reverse, *reverse_unmapped):
            out.setdefault(str(a), set()).add(str(b))
        return out

    def get(self, concept_id: str) -> Concept | None:
        found = self._fetch([concept_id])
        return found[0] if found else None

    def resolve(self, concept_id: str) -> Concept | None:
        return _resolve(self, concept_id)

    def find(self, text: str, *, scopes: Sequence[str] = (EXACT,)) -> tuple[str, ...]:
        rows = self._rows(
            "SELECT c.concept_id FROM concept c "
            "JOIN pin p ON p.vocab = c.vocab AND p.version = c.version "
            "WHERE lower(c.preferred_name) = lower(%(text)s) "
            "UNION SELECT s.concept_id FROM concept_synonym s "
            "JOIN pin p ON p.vocab = s.vocab AND p.version = s.version "
            "WHERE lower(s.synonym) = lower(%(text)s) AND s.scope = ANY(%(scopes)s::text[]) "
            "ORDER BY 1",
            text=text,
            scopes=list(scopes),
        )
        return tuple(sorted(str(r[0]) for r in rows))

    def by_xref(self, db: str, ident: str) -> tuple[str, ...]:
        rows = self._rows(
            "SELECT DISTINCT x.concept_id FROM concept_xref x "
            "JOIN pin p ON p.vocab = x.vocab AND p.version = x.version "
            "WHERE x.xref_db = %(db)s AND x.xref_id = %(ident)s ORDER BY 1",
            db=db,
            ident=ident,
        )
        return tuple(sorted(str(r[0]) for r in rows))

    def candidates(self, form: str) -> tuple[Candidate, ...]:
        if self._ambiguity_set is None:
            return ()
        rows = self._conn.execute(
            "SELECT form, candidate_id, source_id, vocab, vocab_version, species_taxid "
            "FROM ambiguous_form WHERE set_id = %s AND form = %s",
            (self._ambiguity_set, " ".join(form.lower().split())),
        ).fetchall()
        return tuple(
            sorted(
                Candidate(
                    str(r[0]),
                    str(r[1]),
                    str(r[2]),
                    str(r[3]),
                    str(r[4]),
                    None if r[5] is None else int(r[5]),
                )
                for r in rows
            )
        )

    def iter_concepts(self, vocab: str | None = None) -> Iterator[Concept]:
        vocabs = [vocab] if vocab is not None else list(self._versions)
        for v in vocabs:
            ids = sorted(
                str(r[0])
                for r in self._rows(
                    "SELECT c.concept_id FROM concept c "
                    "JOIN pin p ON p.vocab = c.vocab AND p.version = c.version "
                    "WHERE c.vocab = %(vocab)s ORDER BY c.concept_id",
                    vocab=v,
                )
            )
            yield from self._fetch(ids, v)

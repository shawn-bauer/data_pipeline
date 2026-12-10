"""The search synonym file generated from the terminology service (WU17, AC-11.5.2; design A4).

Format (``analysis/kras_synonyms.txt``, Solr synonym syntax read by the OpenSearch
``synonym_graph`` filter): one line per standard ID, the lower-cased surface forms of that ID
separated by ``, ``, the preferred name first and the rest sorted; no ``=>`` rules, so no form
implies a direction. A comma inside a form is written ``\\,`` and a backslash ``\\\\``.

"The ID" is the NORMALISED PRIMARY ID (owner decision 2026-12-10):

* genes: a non-human gene with exactly one human ortholog in the pinned HGNC rolls up to that
  HGNC concept (mouse ``Kras``, ``NCBIGene:16653``, to ``HGNC:6407``), so its forms sit on the
  HGNC line; the species stays on the stored term (``Concept.species_taxid``) and is listed
  per class in the export. A non-human gene without a (unique) human ortholog keeps its own
  line;
* diseases: a MeSH descriptor that exactly one live MONDO concept names in its cross-references
  rolls up to that MONDO concept (MONDO is primary); other descriptors keep their own line.
  A roll-up is skipped when it would put a concept on the same line as its own parent or child.

A line holds ONLY same-ID equivalents (AC-11.5.2):

* a concept contributes its preferred name and its ``exact`` synonyms; ``related``, ``broad``
  and ``narrow`` synonyms never leave the terminology service;
* parents and children never share a line: roll-ups only join concepts that are the same thing
  (orthologs, cross-referenced equivalents), never hierarchy;
* obsolete concepts are skipped (their replacement carries the forms);
* a line needs at least two forms, a single form says nothing.

Manual overrides (``terminology.synonym_overrides`` in the config, owner decision 2026-12-10)
are applied after the roll-up and before the collision rule, in the order suppress, map,
resolve; every one is recorded in ``SynonymExport.overrides`` whether or not it changed
anything. ``map`` pins a form to an ID (optionally only the forms recorded for one species),
``suppress`` removes a form (optionally for one ID), ``resolve`` settles a collision in favour
of one ID. An override naming an ID that is not in the pinned vocabularies is an error.

A form that still belongs to two different primary IDs after roll-up and overrides would merge
them in the context-free analyzer, so it stays out of the file. It is NOT discarded: each
reading is kept as a ``Candidate`` in ``SynonymExport.ambiguities`` (stored by the service,
``candidates(form)``) so that entity linking can choose by context.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.terminology.model import Candidate, Concept
from kras.terminology.service import TerminologyReader

_UNSAFE = re.compile(r"=>|^#")
KINDS = ("suppress", "map", "resolve")  # application order


class OverrideError(ValueError):
    """An override names an ID or form the pinned vocabularies cannot support."""


def normalise_form(text: str) -> str:
    """Lower-case a surface form for the file; ``""`` if it cannot be written safely."""
    form = " ".join(text.lower().split())
    return "" if not form or _UNSAFE.search(form) else form


def escape_form(form: str) -> str:
    """The synonym-file spelling of a form: backslash and comma are escaped."""
    return form.replace("\\", "\\\\").replace(",", "\\,")


@dataclass(frozen=True)
class SynonymOverride:
    """One manual override (see the module docstring). ``species`` 0 means not scoped."""

    kind: str
    form: str
    id: str = ""
    species: int = 0
    reason: str = ""
    approved_by: str = ""
    approved_on: str = ""


def overrides_from_config(
    raw: Sequence[Mapping[str, Any]],
) -> tuple[SynonymOverride, ...]:
    """The overrides of ``cfg.get("terminology.synonym_overrides")``."""
    return tuple(
        SynonymOverride(
            kind=o["kind"],
            form=o["form"],
            id=o["id"],
            species=o["species"],
            reason=o["reason"],
            approved_by=o["approved_by"],
            approved_on=o["approved_on"],
        )
        for o in raw
    )


@dataclass(frozen=True)
class AppliedOverride:
    """An override and what it did. ``applied`` is ``False`` when it matched nothing."""

    override: SynonymOverride
    applied: bool
    effect: str

    def row(self) -> dict[str, Any]:
        o = self.override
        return {
            "kind": o.kind,
            "form": normalise_form(o.form),
            "id": o.id,
            "species": o.species,
            "applied": self.applied,
            "effect": self.effect,
            "reason": o.reason,
            "approved_by": o.approved_by,
            "approved_on": o.approved_on,
        }


@dataclass(frozen=True)
class SynonymClass:
    concept_id: str  # the normalised primary ID
    forms: tuple[str, ...]  # preferred name first, then sorted
    species: tuple[int, ...] = ()  # taxids of the genes whose forms are on the line
    form_species: tuple[tuple[str, tuple[int, ...]], ...] = ()  # taxids per form

    def line(self) -> str:
        return ", ".join(escape_form(f) for f in self.forms)


@dataclass(frozen=True)
class FormConflict:
    """A form that two or more primary IDs claimed; it is not in the file."""

    form: str
    concept_ids: tuple[str, ...]


@dataclass(frozen=True)
class RollUp:
    concept_id: str  # the concept as loaded (``NCBIGene:16653``, ``MESH:D002289``)
    primary_id: str  # the ID whose line carries its forms
    species: int | None


@dataclass(frozen=True)
class SynonymExport:
    versions: tuple[tuple[str, str], ...]
    classes: tuple[SynonymClass, ...]
    conflicts: tuple[FormConflict, ...]
    rollups: tuple[RollUp, ...]
    overrides: tuple[AppliedOverride, ...]
    ambiguities: tuple[Candidate, ...]
    set_id: str  # names this exact combination of pinned versions and overrides

    def lines(self) -> tuple[str, ...]:
        return tuple(c.line() for c in self.classes)

    def text(self) -> str:
        """The file content: one line per class, trailing newline, empty if no class."""
        return "".join(line + "\n" for line in self.lines())

    def rows(self) -> list[dict[str, str]]:
        """Row-shaped records for the golden file: one flat object per class."""
        return [
            {
                "concept_id": c.concept_id,
                "line": c.line(),
                "forms": str(len(c.forms)),
                "species": ",".join(str(t) for t in c.species),
            }
            for c in self.classes
        ]


@dataclass(frozen=True)
class _Contribution:
    form: str
    source_id: str
    primary_id: str
    species: int | None


def primary_ids(reader: TerminologyReader) -> dict[str, str]:
    """Map every live concept to the ID whose line carries its forms (itself, mostly)."""
    live = {c.concept_id: c for c in reader.iter_concepts() if not c.obsolete}
    return _primary_ids(reader, live)


def _primary_ids(reader: TerminologyReader, live: dict[str, Concept]) -> dict[str, str]:
    primary = {cid: cid for cid in live}
    for cid, concept in live.items():
        target = _roll_up_target(reader, live, concept)
        if target is not None:
            primary[cid] = target
    # never put a concept on one line with its own parent or child
    initial = dict(primary)
    for cid, target in initial.items():
        if target == cid:
            continue
        concept = live[cid]
        if any(initial.get(n) == target for n in (*concept.parents, *concept.children)):
            primary[cid] = cid
    return primary


def _roll_up_target(
    reader: TerminologyReader, live: dict[str, Concept], concept: Concept
) -> str | None:
    if concept.vocab == "ncbi_gene":
        humans = sorted(
            o for o in concept.orthologs if o in live and live[o].vocab == "hgnc"
        )
        return humans[0] if len(humans) == 1 else None
    if concept.vocab == "mesh":
        ui = concept.concept_id.partition(":")[2]
        # Only a MONDO xref marked ``MONDO:equivalentTo`` is an equivalence; related, broader
        # or unannotated mappings leave the descriptor on its own line (AC-11.5.2).
        diseases = sorted(
            m
            for m in reader.by_xref("MESH", ui)
            if m in live
            and live[m].vocab == "mondo"
            and any(
                x.db == "MESH" and x.id == ui and x.is_equivalent for x in live[m].xrefs
            )
        )
        return diseases[0] if len(diseases) == 1 else None
    return None


def _set_id(
    versions: Iterable[tuple[str, str]], overrides: Sequence[SynonymOverride]
) -> str:
    payload = {
        "versions": [list(v) for v in versions],
        "overrides": sorted(
            [o.kind, normalise_form(o.form), o.id, o.species] for o in overrides
        ),
    }
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()[:16]


def _apply_overrides(
    overrides: Sequence[SynonymOverride],
    by_form: dict[str, dict[tuple[str, int | None], _Contribution]],
    live: dict[str, Concept],
) -> list[AppliedOverride]:
    """Apply ``overrides`` to the per-form contributions, in place."""
    done: list[AppliedOverride] = []
    order = sorted(
        overrides,
        key=lambda o: (KINDS.index(o.kind), normalise_form(o.form), o.id, o.species),
    )
    for ov in order:
        form = normalise_form(ov.form)
        if not form:
            raise OverrideError(f"unusable override form {ov.form!r}")
        if ov.id and ov.id not in live:
            raise OverrideError(
                f"override for {ov.form!r} names {ov.id}, which is not a live concept "
                "in the pinned vocabularies"
            )
        items = by_form.setdefault(form, {})
        step = {"suppress": _suppress, "map": _map, "resolve": _resolve_collision}[
            ov.kind
        ]
        done.append(step(ov, form, items))
    return done


_Items = dict[tuple[str, int | None], _Contribution]


def _suppress(ov: SynonymOverride, form: str, items: _Items) -> AppliedOverride:
    doomed = [k for k, c in items.items() if ov.id in ("", c.source_id, c.primary_id)]
    for k in doomed:
        del items[k]
    return AppliedOverride(ov, bool(doomed), f"removed {len(doomed)} contribution(s)")


def _map(ov: SynonymOverride, form: str, items: _Items) -> AppliedOverride:
    in_scope = {k: c for k, c in items.items() if ov.species in (0, c.species)}
    moved = {k: c for k, c in in_scope.items() if c.primary_id != ov.id}
    if ov.species and not in_scope:
        return AppliedOverride(ov, False, f"no contribution for species {ov.species}")
    if in_scope and not moved:
        return AppliedOverride(ov, False, f"already on {ov.id}")
    taxa = {c.species for c in moved.values()} or {ov.species or None}
    for k in moved:
        del items[k]
    for taxon in taxa:
        items[(ov.id, taxon)] = _Contribution(form, ov.id, ov.id, taxon)
    return AppliedOverride(ov, True, f"moved {len(moved)} contribution(s) to {ov.id}")


def _resolve_collision(
    ov: SynonymOverride, form: str, items: _Items
) -> AppliedOverride:
    holders = {c.primary_id for c in items.values()}
    if len(holders) < 2 or ov.id not in holders:  # noqa: PLR2004
        return AppliedOverride(
            ov, False, "not contested between candidates including this id"
        )
    for k in [k for k, c in items.items() if c.primary_id != ov.id]:
        del items[k]
    return AppliedOverride(ov, True, f"kept {ov.id} among {len(holders)} candidates")


# traces: AC-11.5.2
def export_synonyms(
    reader: TerminologyReader,
    *,
    vocabs: Iterable[str] | None = None,
    overrides: Sequence[SynonymOverride] = (),
) -> SynonymExport:
    """Build the synonym classes of the pinned vocabularies (all of them by default).

    ``vocabs`` limits which concepts contribute forms; roll-ups still use the whole pinned set.
    ``overrides``: manual overrides (``overrides_from_config``); an ID that is not live in the
    pinned vocabularies raises ``OverrideError``.
    """
    # traces: AC-0.7.8
    if "oncotree" in reader.versions:
        raise ValueError(
            "OncoTree is a cross-reference only (AC-0.7.8): refusing to export synonyms "
            "from a reader that pins it"
        )
    wanted = set(vocabs) if vocabs is not None else None
    live = {c.concept_id: c for c in reader.iter_concepts() if not c.obsolete}
    primary = _primary_ids(reader, live)
    # form -> (source or primary ID, species) -> contribution
    by_form: dict[str, dict[tuple[str, int | None], _Contribution]] = {}
    contributors: list[Concept] = []
    for concept in live.values():
        if wanted is not None and concept.vocab not in wanted:
            continue
        contributors.append(concept)
        for text in concept.names:
            form = normalise_form(text)
            if form:
                by_form.setdefault(form, {})[
                    (concept.concept_id, concept.species_taxid)
                ] = _Contribution(
                    form,
                    concept.concept_id,
                    primary[concept.concept_id],
                    concept.species_taxid,
                )

    applied = _apply_overrides(overrides, by_form, live)

    kept: dict[str, dict[str, tuple[int, ...]]] = {}
    conflicts: list[FormConflict] = []
    ambiguities: list[Candidate] = []
    for form in sorted(by_form):
        items = list(by_form[form].values())
        owners = {c.primary_id for c in items}
        if len(owners) > 1:
            conflicts.append(FormConflict(form, tuple(sorted(owners))))
            for c in items:
                head = live[c.primary_id]
                ambiguities.append(
                    Candidate(
                        form,
                        c.primary_id,
                        c.source_id,
                        head.vocab,
                        head.vocab_version,
                        c.species,
                    )
                )
        elif owners:
            (owner,) = owners
            kept.setdefault(owner, {})[form] = tuple(
                sorted({c.species for c in items if c.species is not None})
            )

    classes = []
    for pid, by_species in kept.items():
        if len(by_species) < 2:  # noqa: PLR2004 (a class needs two forms)
            continue
        head = live[pid]
        first = normalise_form(head.preferred_name)
        ordered = ([first] if first in by_species else []) + sorted(
            f for f in by_species if f != first
        )
        classes.append(
            SynonymClass(
                concept_id=pid,
                forms=tuple(ordered),
                species=tuple(sorted({t for ts in by_species.values() for t in ts})),
                form_species=tuple((f, by_species[f]) for f in ordered),
            )
        )
    classes.sort(key=lambda c: (c.forms[0], c.concept_id))
    rollups = tuple(
        RollUp(c.concept_id, primary[c.concept_id], c.species_taxid)
        for c in contributors
        if primary[c.concept_id] != c.concept_id
    )
    versions = tuple(sorted(reader.versions.items()))
    return SynonymExport(
        versions=versions,
        classes=tuple(classes),
        conflicts=tuple(conflicts),
        rollups=rollups,
        overrides=tuple(applied),
        ambiguities=tuple(sorted(ambiguities)),
        set_id=_set_id(versions, overrides),
    )

"""OncoTree to MONDO cross-reference: links, unlinked and retired logs, attribution (WU23).

OncoTree is a cross-reference vocabulary, not a primary one (owner decision 2026-12-10): MONDO
stays the disease vocabulary, and OncoTree names never reach the synonym file or the KRAS term
list (``synonyms.export_synonyms`` and ``termlist.build_term_list`` refuse an oncotree pin).

``build_oncotree_links`` works on a reader that pins ``mondo`` and ``oncotree``. A live OncoTree
node is linked to a live MONDO concept only through exact (``MONDO:equivalentTo``) xrefs, by two
routes, and only when the union of both routes is exactly one concept (AC-0.7.5, AC-0.7.6):

* NCIt route: MONDO concepts with an ``NCIT:<c>`` xref for an NCIt code ``c`` of the node;
* ONCOTREE route: MONDO concepts with an ``ONCOTREE:<code>`` xref for the node's code.

The WU17 roll-up guard applies: a node and its direct parent or child never link to the same
MONDO concept. Unlinked nodes carry exactly one reason: ``no_match``, ``ambiguous``,
``route_conflict`` or ``parent_child``.

Every artifact returned by ``OncotreeLinkSet.artifacts()`` embeds the CC BY 4.0 attribution and
the release provenance (AC-0.7.9). WU23 has no writer: whatever persists the artifacts later
carries them along.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.terminology.loader import select_release_record
from kras.terminology.model import Concept
from kras.terminology.service import TerminologyReader

log = logging.getLogger(__name__)

VOCAB = "oncotree"
_ID_PREFIX = "ONCOTREE:"


@dataclass(frozen=True)
class Attribution:
    """The attribution CC BY 4.0 requires: credit, license link and statement of changes."""

    credit: str
    data_url: str
    license: str
    license_url: str
    license_source: str
    modifications: str


# traces: AC-0.7.1
ONCOTREE_ATTRIBUTION = Attribution(
    credit="OncoTree, Memorial Sloan Kettering Cancer Center (MSK)",
    data_url="https://oncotree.mskcc.org",
    license="CC BY 4.0",
    license_url="https://creativecommons.org/licenses/by/4.0/",
    license_source=(
        "cBioPortal/oncotree GitHub repository (README 'License', LICENSE.md), "
        "checked 2026-12-10; oncotree.mskcc.org and its API state no license"
    ),
    modifications=(
        "Codes prefixed ONCOTREE:; NCIt and UMLS references normalised; retired codes "
        "derived from precursors, history and revocations; MONDO links computed by this "
        "project and not part of OncoTree."
    ),
)


# traces: AC-0.7.9
def vocabulary_attribution(vocab: str) -> Attribution | None:
    """The attribution record a display or export of ``vocab`` must carry (``None``: none
    is pinned here)."""
    return ONCOTREE_ATTRIBUTION if vocab == VOCAB else None


@dataclass(frozen=True)
class OncotreeProvenance:
    """Which OncoTree release and MONDO version a link set was computed from."""

    attribution: Attribution
    release_date: str
    api_identifier: str
    source_sha256: str
    canonical_sha256: str
    oncotree_version: str
    mondo_version: str


# traces: AC-0.7.7, AC-0.7.9
def provenance_from_fetch_records(
    records: Iterable[Mapping[str, Any]], oncotree_version: str, mondo_version: str
) -> OncotreeProvenance:
    """Provenance of OncoTree release ``oncotree_version`` from its Bronze fetch record(s).

    Uses ``select_release_record`` like the Bronze stage and the load. Raises ``ValueError``
    when there is no record and ``VersionConflict`` when the records disagree.
    """
    rec = select_release_record(records, oncotree_version)
    if rec is None:
        raise ValueError(f"no oncotree fetch record for version {oncotree_version}")
    ids = rec["identifiers"]
    return OncotreeProvenance(
        attribution=ONCOTREE_ATTRIBUTION,
        release_date=str(ids["version"]),
        api_identifier=str(ids["api_identifier"]),
        source_sha256=str(rec["sha256"]),
        canonical_sha256=str(ids["canonical_sha256"]),
        oncotree_version=oncotree_version,
        mondo_version=mondo_version,
    )


@dataclass(frozen=True)
class OncotreeLink:
    oncotree_code: str
    oncotree_name: str
    mondo_id: str
    mondo_name: str
    routes: str
    ncit_codes: str


@dataclass(frozen=True)
class UnlinkedNode:
    oncotree_code: str
    reason: str
    ncit_codes: str
    ncit_mondo_ids: str
    oncotree_mondo_ids: str


@dataclass(frozen=True)
class RetiredCode:
    code: str
    status: str  # replaced | split | revoked
    replaced_by: str


@dataclass(frozen=True)
class OncotreeLinkSet:
    provenance: OncotreeProvenance
    links: tuple[OncotreeLink, ...]
    unlinked: tuple[UnlinkedNode, ...]
    retired: tuple[RetiredCode, ...]

    # traces: AC-0.7.9
    def artifacts(self) -> dict[str, bytes]:
        """The three documents ``{"provenance": ..., "rows": [...]}`` as canonical JSON, keyed
        ``oncotree_mondo_links``, ``oncotree_unlinked`` and ``oncotree_retired``. Returned to
        the caller; nothing is written."""
        provenance = asdict(self.provenance)
        tables: dict[str, tuple[Any, ...]] = {
            "oncotree_mondo_links": self.links,
            "oncotree_unlinked": self.unlinked,
            "oncotree_retired": self.retired,
        }
        return {
            name: canonical_bytes(
                {"provenance": provenance, "rows": [asdict(r) for r in rows]}
            )
            for name, rows in tables.items()
        }


def _join(values: Iterable[str]) -> str:
    return ",".join(sorted(set(values)))


def _candidates(
    reader: TerminologyReader, db: str, ident: str, found: set[str]
) -> None:
    """Add the live MONDO concepts that carry an exact ``db:ident`` xref to ``found``."""
    for mondo_id in reader.by_xref(db, ident):
        m = reader.get(mondo_id)
        if (
            m is not None
            and m.vocab == "mondo"
            and not m.obsolete
            and any(x.db == db and x.id == ident and x.is_equivalent for x in m.xrefs)
        ):
            found.add(mondo_id)


def _check_pins(reader: TerminologyReader, provenance: OncotreeProvenance) -> None:
    pins = reader.versions
    if "mondo" not in pins or VOCAB not in pins:
        raise ValueError("the reader must pin both mondo and oncotree")
    if (
        pins[VOCAB] != provenance.oncotree_version
        or pins["mondo"] != provenance.mondo_version
    ):
        raise ValueError(
            f"reader pins {dict(pins)} differ from the provenance "
            f"(oncotree {provenance.oncotree_version}, mondo {provenance.mondo_version})"
        )


def _retired_row(concept: Concept) -> RetiredCode:
    replacers = [r.removeprefix(_ID_PREFIX) for r in concept.replaced_by]
    status = {0: "revoked", 1: "replaced"}.get(len(replacers), "split")
    return RetiredCode(
        concept.concept_id.removeprefix(_ID_PREFIX), status, _join(replacers)
    )


# traces: AC-0.7.5, AC-0.7.6, AC-0.7.7
def build_oncotree_links(
    reader: TerminologyReader, provenance: OncotreeProvenance
) -> OncotreeLinkSet:
    """Link every live OncoTree node to at most one live MONDO concept (see the module
    docstring). Raises ``ValueError`` if the reader does not pin exactly the versions of
    ``provenance``. Deterministic: the same pins give the same result."""
    _check_pins(reader, provenance)
    concepts = sorted(reader.iter_concepts(VOCAB), key=lambda c: c.concept_id)
    live = [c for c in concepts if not c.obsolete]
    ncit: dict[str, set[str]] = {}
    onc: dict[str, set[str]] = {}
    codes: dict[str, list[str]] = {}
    tentative: dict[str, str] = {}
    reasons: dict[str, str] = {}
    for c in live:
        code = c.concept_id.removeprefix(_ID_PREFIX)
        codes[c.concept_id] = sorted({x.id for x in c.xrefs if x.db == "NCIT"})
        ncit[c.concept_id], onc[c.concept_id] = set(), set()
        for ncit_code in codes[c.concept_id]:
            _candidates(reader, "NCIT", ncit_code, ncit[c.concept_id])
        _candidates(reader, "ONCOTREE", code, onc[c.concept_id])
        union = ncit[c.concept_id] | onc[c.concept_id]
        if len(union) == 1:
            (tentative[c.concept_id],) = union
        elif not union:
            reasons[c.concept_id] = "no_match"
        elif len(ncit[c.concept_id]) == 1 == len(onc[c.concept_id]):
            reasons[c.concept_id] = "route_conflict"
        else:
            reasons[c.concept_id] = "ambiguous"
    initial = dict(tentative)
    for c in live:
        target = initial.get(c.concept_id)
        if target is not None and any(
            initial.get(n) == target for n in (*c.parents, *c.children)
        ):
            del tentative[c.concept_id]
            reasons[c.concept_id] = "parent_child"
    links: list[OncotreeLink] = []
    unlinked: list[UnlinkedNode] = []
    for c in live:
        code = c.concept_id.removeprefix(_ID_PREFIX)
        if c.concept_id in tentative:
            mondo_id = tentative[c.concept_id]
            mondo = reader.get(mondo_id)
            assert mondo is not None  # it was just read as a candidate
            routes = [
                r
                for r, found in (("ncit", ncit), ("oncotree", onc))
                if mondo_id in found[c.concept_id]
            ]
            links.append(
                OncotreeLink(
                    code,
                    c.preferred_name,
                    mondo_id,
                    mondo.preferred_name,
                    ",".join(routes),
                    _join(codes[c.concept_id]),
                )
            )
        else:
            unlinked.append(
                UnlinkedNode(
                    code,
                    reasons[c.concept_id],
                    _join(codes[c.concept_id]),
                    _join(ncit[c.concept_id]),
                    _join(onc[c.concept_id]),
                )
            )
    retired = tuple(_retired_row(c) for c in concepts if c.obsolete)
    link_set = OncotreeLinkSet(
        provenance,
        tuple(sorted(links, key=lambda r: r.oncotree_code)),
        tuple(sorted(unlinked, key=lambda r: r.oncotree_code)),
        tuple(sorted(retired, key=lambda r: r.code)),
    )
    _log_summary(link_set, sum(bool(v) for v in codes.values()))
    return link_set


def _log_summary(link_set: OncotreeLinkSet, with_ncit: int) -> None:
    by_reason = {
        r: sum(u.reason == r for u in link_set.unlinked)
        for r in ("no_match", "ambiguous", "route_conflict", "parent_child")
    }
    p = link_set.provenance
    log.info(
        "oncotree %s / mondo %s: linked=%d no_match=%d ambiguous=%d route_conflict=%d "
        "parent_child=%d",
        p.oncotree_version,
        p.mondo_version,
        len(link_set.links),
        by_reason["no_match"],
        by_reason["ambiguous"],
        by_reason["route_conflict"],
        by_reason["parent_child"],
    )
    if with_ncit and not link_set.links:
        log.warning(
            "oncotree %s / mondo %s: 0 links although %d live nodes carry NCIt xrefs; "
            "check the MONDO xref prefix and qualifier (design open questions 1-2)",
            p.oncotree_version,
            p.mondo_version,
            with_ncit,
        )

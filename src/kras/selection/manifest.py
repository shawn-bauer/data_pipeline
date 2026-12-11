"""The corpus manifest: header, entries, duplicate merging and licence reconciliation (WU18;
AC-10.1.1, AC-10.1.5, AC-10.1.6, AC-10.1.9, AC-10.1.15).

A manifest is canonical JSON lines: one ``header`` line, one ``entry`` line per document
(ordered by PMID), and a ``summary`` line (so a truncated file is detected). It holds no clock
reading, path or run ID: the same source snapshot, configuration, term list and parameters give
the same bytes.

Header (AC-10.1.15): the source snapshot (PubMed baseline year and last update file with
deletions applied, PubTator release, ChEMBL release, COSMIC as ``not used`` (owner decision
2026-12-05), MeSH year, PMC OA file-list date), the control-sample seed, and the versions the
selection used (AC-10.1.5): ``config_version`` and the ``selection`` and ``fact_types`` section
versions, the date window, the pilot compound list, the licence allowlist, the priority fact
types, the term-list version and the selection-parameter digest.

Duplicates merge through the PMID-PMCID-DOI map (``IdentityMap``): any two records that share an
identifier become one entry, keyed by the smallest PMID of the group, which lists every PMID,
PMCID and DOI of the work. The PMC OA licence decisions are reconciled per merged work across
all file lists (WU16 security Low 6): the per-list decisions are keyed ``PMID:<n>`` or
``PMC:<pmcid>``, so one work can appear under two keys with different licences; any
disagreement refuses the full text (class ``UNKNOWN``, logged), whatever the order of the lists.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.connectors.license_gate import (
    ABSTRACT_CLASS,
    CLASS_UNKNOWN,
    ImportDecision,
    log_refusal,
)
from kras.connectors.snapshot import COSMIC_NOT_USED, SourceSnapshot
from kras.selection.control_sample import (
    CONTROL_SEED,
    PRECISION_SEED,
    ControlSample,
    draw_control_sample,
)
from kras.selection.paths import (
    ChemblDocument,
    ChemblExtract,
    PathOutcome,
    PoolMember,
    SelectionParams,
    normalise_doi,
)
from kras.terminology.termlist import TermList

MANIFEST_FORMAT = 1
ROLE_CORPUS = "corpus"
ROLE_CONTROL = "control"
_PMID_KEY = re.compile(r"PMID:(\d+)")


class ManifestError(ValueError):
    """The manifest cannot be built from these inputs (fail closed)."""


# --------------------------------------------------------------------------------------------
# PMID-PMCID-DOI map
# --------------------------------------------------------------------------------------------


class IdentityMap:
    """Union-find over ``pmid:``, ``pmcid:`` and ``doi:`` identifiers."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._groups: dict[str, frozenset[str]] | None = None

    @staticmethod
    def nodes(
        pmid: int | None = None, pmcid: str | None = None, doi: str | None = None
    ) -> list[str]:
        out: list[str] = []
        if pmid is not None:
            out.append(f"pmid:{pmid}")
        if pmcid:
            out.append(f"pmcid:{pmcid.strip().upper()}")
        clean = normalise_doi(doi)
        if clean:
            out.append(f"doi:{clean}")
        return out

    def _find(self, node: str) -> str:
        self._parent.setdefault(node, node)
        root = node
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[node] != root:
            self._parent[node], node = root, self._parent[node]
        return root

    def link(
        self,
        *,
        pmid: int | None = None,
        pmcid: str | None = None,
        doi: str | None = None,
    ) -> None:
        """Record that the given identifiers name one work."""
        found = self.nodes(pmid, pmcid, doi)
        self._groups = None
        for node in found:
            self._find(node)
        for other in found[1:]:
            a, b = self._find(found[0]), self._find(other)
            if a != b:
                # the smaller root string wins, so the structure does not depend on call order
                lo, hi = sorted((a, b))
                self._parent[hi] = lo

    def __contains__(self, node: str) -> bool:
        return node in self._parent

    def members(self, node: str) -> frozenset[str]:
        """Every identifier of the work ``node`` belongs to."""
        if node not in self._parent:
            return frozenset({node})
        if self._groups is None:
            grouped: dict[str, set[str]] = {}
            for n in list(self._parent):
                grouped.setdefault(self._find(n), set()).add(n)
            self._groups = {r: frozenset(g) for r, g in grouped.items()}
        return self._groups[self._find(node)]

    def work_id(self, node: str) -> str:
        """Stable ID of a work: its smallest PMID, else smallest PMCID, else smallest DOI."""
        group = self.members(node)
        pmids = sorted(int(n[5:]) for n in group if n.startswith("pmid:"))
        if pmids:
            return f"PMID:{pmids[0]}"
        for prefix, label in (("pmcid:", "PMC"), ("doi:", "DOI")):
            ids = sorted(n[len(prefix) :] for n in group if n.startswith(prefix))
            if ids:
                return f"{label}:{ids[0]}"
        raise ManifestError(f"{node!r} has no identifier")  # pragma: no cover


def _decision_node(work_id: str) -> str | None:
    """Identity node of a decision's ``work_id`` (``PMID:<n>`` or ``PMC:<pmcid>``)."""
    m = _PMID_KEY.fullmatch(work_id)
    if m:
        return f"pmid:{int(m.group(1))}"
    if work_id.startswith("PMC:"):
        return f"pmcid:{work_id[4:].upper()}"
    return None


class FulltextDecisions(dict[str, dict[str, Any]]):
    """The reconciled decision per work, and ``conflicts``: the works whose rows disagreed
    (counted explicitly, never inferred from the shape of the decision)."""

    conflicts: frozenset[str]

    def __init__(self) -> None:
        super().__init__()
        self.conflicts = frozenset()


# traces: AC-10.1.4, AC-10.1.15
def reconcile_fulltext(
    decisions: Iterable[Mapping[str, Any]], identity: IdentityMap
) -> FulltextDecisions:
    """One full-text decision per work (keyed by the work ID of ``identity``), from the PMC OA
    decision rows of every file list. Decisions of works the identity map does not know are
    ignored (they are not in the selection). Rows that agree (same class, same outcome) give
    one decision, from the smallest PMCID; any disagreement refuses (see the module doc)."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for d in decisions:
        if d.get("part") != "fulltext":
            continue
        node = _decision_node(str(d["work_id"]))
        if node is None or node not in identity:
            continue
        groups.setdefault(identity.work_id(node), []).append(d)
    out = FulltextDecisions()
    conflicts: set[str] = set()
    for work in sorted(groups):
        rows = sorted(
            groups[work],
            key=lambda r: (
                str(r.get("pmcid") or ""),
                str(r["work_id"]),
                str(r["license_class"]),
            ),
        )
        classes = {(str(r["license_class"]), bool(r["allowed"])) for r in rows}
        if len(classes) == 1:
            first = rows[0]
            out[work] = {
                "allowed": bool(first["allowed"]),
                "license_class": str(first["license_class"]),
                "pmcid": first.get("pmcid"),
                "reason": str(first["reason"]),
            }
            continue
        listing = ", ".join(
            f"{r['work_id']} ({r.get('pmcid')}): {r['license_class']}" for r in rows
        )
        reason = (
            f"conflicting licenses for the same work across PMC OA lists ({listing}); "
            "full text not imported"
        )
        log_refusal(
            ImportDecision(
                f"{work}#fulltext",
                "pmc_oa",
                "fulltext",
                None,
                CLASS_UNKNOWN,
                False,
                reason,
            )
        )
        conflicts.add(work)
        out[work] = {
            "allowed": False,
            "license_class": CLASS_UNKNOWN,
            "pmcid": None,
            "reason": reason,
        }
    out.conflicts = frozenset(conflicts)
    return out


# --------------------------------------------------------------------------------------------
# Entries and manifest
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ManifestEntry:
    work_id: str
    role: str
    pmid: int
    pmids: tuple[int, ...]
    pmcids: tuple[str, ...]
    dois: tuple[str, ...]
    year: int
    paths: tuple[str, ...]
    species: tuple[int, ...]
    fulltext: Mapping[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "type": "entry",
            "work_id": self.work_id,
            "role": self.role,
            "pmid": self.pmid,
            "pmids": list(self.pmids),
            "pmcids": list(self.pmcids),
            "dois": list(self.dois),
            "year": self.year,
            "paths": list(self.paths),
            "species": list(self.species),
            "abstract_license_class": ABSTRACT_CLASS,
            "fulltext": None if self.fulltext is None else dict(self.fulltext),
        }


@dataclass(frozen=True)
class Manifest:
    header: Mapping[str, Any]
    entries: tuple[ManifestEntry, ...]
    stats: Mapping[str, int]  # selection counters for the report; not part of the bytes

    def records(self) -> list[dict[str, Any]]:
        corpus = sum(e.role == ROLE_CORPUS for e in self.entries)
        return [
            dict(self.header),
            *(e.to_record() for e in self.entries),
            {
                "type": "summary",
                "entries": len(self.entries),
                "corpus": corpus,
                "control": len(self.entries) - corpus,
            },
        ]

    def to_bytes(self) -> bytes:
        return b"".join(canonical_bytes(r) + b"\n" for r in self.records())

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.to_bytes()).hexdigest()

    def corpus(self) -> tuple[ManifestEntry, ...]:
        return tuple(e for e in self.entries if e.role == ROLE_CORPUS)

    def control(self) -> tuple[ManifestEntry, ...]:
        return tuple(e for e in self.entries if e.role == ROLE_CONTROL)


# traces: AC-10.1.15
def check_snapshot(
    snapshot: SourceSnapshot, chembl: ChemblExtract, *, need_pmc: bool
) -> None:
    """Refuse a snapshot that cannot be recorded in full (the connectors leave a missing source
    as ``None``; WU18 does not accept that, apart from the PMC file-list date when no PMC
    decisions are used)."""
    missing = [
        name
        for name, value in (
            ("PubMed", snapshot.pubmed),
            ("PubTator release", snapshot.pubtator_release),
            ("ChEMBL version", snapshot.chembl_version),
            ("MeSH year", snapshot.mesh_year),
        )
        if value is None
    ]
    if need_pmc and snapshot.pmc_oa_file_list_date is None:
        missing.append("PMC OA file-list date")
    if missing:
        raise ManifestError(f"the source snapshot lacks: {', '.join(missing)}")
    assert snapshot.pubmed is not None  # for the type checker; ruled out above
    if not snapshot.pubmed.deletions_applied:
        raise ManifestError("PubMed deletions are not applied in the source snapshot")
    if snapshot.cosmic != COSMIC_NOT_USED:
        raise ManifestError("COSMIC is out of scope for Phase 0 and must be 'not used'")
    if f"ChEMBL_{snapshot.chembl_version}" != chembl.release:
        raise ManifestError(
            f"the ChEMBL extract is {chembl.release} but the snapshot records "
            f"ChEMBL_{snapshot.chembl_version}"
        )


# traces: AC-10.1.5, AC-10.1.15
def build_header(
    *,
    cfg: LoadedConfig,
    params: SelectionParams,
    term_list: TermList,
    snapshot: SourceSnapshot,
    control: ControlSample,
    corpus_size: int,
) -> dict[str, Any]:
    return {
        "type": "header",
        "manifest_format": MANIFEST_FORMAT,
        "selection_parameters": params.record(),
        "selection_parameters_digest": params.digest,
        "term_list_version": term_list.version,
        "terminology_versions": dict(term_list.vocab_versions),
        "config_version": cfg.version,
        "config_section_versions": {
            "selection": cfg.section_versions["selection"],
            "fact_types": cfg.section_versions["fact_types"],
        },
        "date_window_start_year": params.date_window_start_year,
        "license_allowlist": sorted(cfg.get("selection.license_allowlist")),
        "priority_fact_types": list(cfg.get("fact_types.priority")),
        "source_snapshot": snapshot.to_header(),
        "control_sample": control.header(),
        "precision_sample": {"seed": PRECISION_SEED},
        "corpus_size": corpus_size,
    }


# traces: AC-10.1.1, AC-10.1.2, AC-10.1.6, AC-10.1.9, AC-10.1.15
def build_manifest(
    outcome: PathOutcome,
    *,
    cfg: LoadedConfig,
    params: SelectionParams,
    term_list: TermList,
    snapshot: SourceSnapshot,
    chembl: ChemblExtract,
    pmc_decisions: Iterable[Mapping[str, Any]] = (),
    pmc_source_present: bool = False,
    control_seed: int = CONTROL_SEED,
) -> Manifest:
    """The manifest of one selection run (see the module docstring). Refuses an outcome that
    was produced under other parameters or another term list than the ones given."""
    if outcome.params_digest != params.digest:
        raise ManifestError(
            "the selection outcome was produced under other parameters than the ones "
            "the manifest would record"
        )
    if outcome.term_list_version != term_list.version:
        raise ManifestError(
            "the selection outcome was produced with another term list "
            f"({outcome.term_list_version}) than the one given ({term_list.version})"
        )
    pmc = list(pmc_decisions)
    # ``pmc_source_present``: PMC lists were read, though none of their rows touched the
    # selection (the file-list date is recorded whenever the lists were used)
    check_snapshot(snapshot, chembl, need_pmc=bool(pmc) or pmc_source_present)
    identity = IdentityMap()
    for c in outcome.candidates.values():
        identity.link(pmid=c.pmid, pmcid=c.pmcid, doi=c.doi)
    doc: ChemblDocument
    for doc in chembl.documents:
        identity.link(pmid=doc.pmid, doi=doc.doi)
    _link_decisions(identity, pmc)
    works: dict[str, list[int]] = {}
    for pmid in sorted(outcome.candidates):
        works.setdefault(identity.work_id(f"pmid:{pmid}"), []).append(pmid)
    fulltext = reconcile_fulltext(pmc, identity)
    entries: list[ManifestEntry] = []
    selected_nodes: set[str] = set()
    for work, pmids in works.items():
        # ``work`` is the identity map's ID (it may name a PMID that PubMed does not hold);
        # the entry is keyed by its smallest PubMed record, which the sample sheet can read.
        cands = [outcome.candidates[p] for p in pmids]
        members = identity.members(f"pmid:{pmids[0]}")
        selected_nodes |= members
        entries.append(
            ManifestEntry(
                work_id=f"PMID:{pmids[0]}",
                role=ROLE_CORPUS,
                pmid=pmids[0],
                pmids=tuple(
                    sorted(int(n[5:]) for n in members if n.startswith("pmid:"))
                ),
                pmcids=tuple(sorted(n[6:] for n in members if n.startswith("pmcid:"))),
                dois=tuple(sorted(n[4:] for n in members if n.startswith("doi:"))),
                year=cands[0].year,
                paths=tuple(sorted(set().union(*(c.paths for c in cands)))),
                species=tuple(sorted(set().union(*(c.species for c in cands)))),
                fulltext=fulltext.get(work),
            )
        )
    control = _control(outcome.control_pool, selected_nodes, len(entries), control_seed)
    wanted = set(control.pmids)
    drawn = {m.pmid: m for m in outcome.control_pool if m.pmid in wanted}  # one pass
    for pmid in control.pmids:
        m = drawn[pmid]
        entries.append(
            ManifestEntry(
                work_id=f"PMID:{pmid}",
                role=ROLE_CONTROL,
                pmid=pmid,
                pmids=(pmid,),
                pmcids=tuple(n[6:] for n in IdentityMap.nodes(pmcid=m.pmcid)),
                dois=tuple(n[4:] for n in IdentityMap.nodes(doi=m.doi)),
                year=m.year,
                paths=(),
                species=(),
            )
        )
    entries.sort(key=lambda e: (e.pmid, e.role))
    corpus_size = len(works)
    stats = dict(outcome.stats)
    stats["duplicates_merged"] = len(outcome.candidates) - corpus_size
    stats["control_pool_after_dedup"] = control.pool_size
    stats["fulltext_conflicts_refused"] = len(fulltext.conflicts)
    header = build_header(
        cfg=cfg,
        params=params,
        term_list=term_list,
        snapshot=snapshot,
        control=control,
        corpus_size=corpus_size,
    )
    return Manifest(header, tuple(entries), dict(sorted(stats.items())))


def known_nodes(outcome: PathOutcome, chembl: ChemblExtract) -> set[str]:
    """Identity nodes of everything the manifest will hold: the selected records and the
    ChEMBL documents."""
    nodes: set[str] = set()
    for c in outcome.candidates.values():
        nodes.update(IdentityMap.nodes(c.pmid, c.pmcid, c.doi))
    for d in chembl.documents:
        nodes.update(IdentityMap.nodes(d.pmid, None, d.doi))
    return nodes


# traces: AC-10.1.4
def relevant_decisions(
    source: Callable[[], Iterable[Mapping[str, Any]]], known: set[str]
) -> tuple[list[Mapping[str, Any]], bool]:
    """The PMC decision rows that can matter to the manifest, and whether ``source`` had any
    rows at all. ``source`` is called once per round and streamed, so only the rows that touch
    a known identifier are held, not the whole PMC list. A row is kept when its work node or
    its PMCID is known; its identifiers then become known, and the rounds repeat until nothing
    new is found (a row can reach the selection through another row). The kept rows are the
    ones ``_link_decisions`` would have used, so the result is the same as holding them all."""
    known = set(known)
    saw_any = False
    while True:
        kept: list[Mapping[str, Any]] = []
        grown = False
        for d in source():
            saw_any = True
            node = _decision_node(str(d["work_id"]))
            if node is None:
                continue
            pmcid_nodes = IdentityMap.nodes(pmcid=d.get("pmcid"))
            if node in known or any(n in known for n in pmcid_nodes):
                kept.append(d)
                for n in (node, *pmcid_nodes):
                    if n not in known:
                        known.add(n)
                        grown = True
        if not grown:
            return kept, saw_any


def _link_decisions(identity: IdentityMap, decisions: list[Mapping[str, Any]]) -> None:
    """Add the PMID-PMCID links of the PMC decisions that touch a known work. A decision of a
    work that is not in the selection is left out (its licence does not matter here); the loop
    repeats until no further decision becomes known, so the order of the lists never matters."""
    pending = list(decisions)
    progress = True
    while progress and pending:
        progress = False
        rest: list[Mapping[str, Any]] = []
        for d in pending:
            node = _decision_node(str(d["work_id"]))
            pmcid = d.get("pmcid")
            if node is None:
                continue
            if node not in identity and not any(
                n in identity for n in IdentityMap.nodes(pmcid=pmcid)
            ):
                rest.append(d)
                continue
            if node.startswith("pmid:"):
                identity.link(pmid=int(node[5:]), pmcid=pmcid)
            else:
                identity.link(pmcid=node[6:])
            progress = True
        pending = rest


def _control(
    pool: Iterable[PoolMember], selected_nodes: set[str], corpus_size: int, seed: int
) -> ControlSample:
    """The control sample: pool members that share no identifier with a selected work, merged
    among themselves through the same map so one work is not drawn twice.

    Invariant: every PMID appears at most once in ``pool`` (``run_paths`` builds it from the
    live citations, one per PMID). A repeat would become an extra work, so it is refused
    (``ManifestError``), whichever order the two copies come in."""
    # Only members with a PMCID or DOI can merge with another pool member, so only they go
    # into the identity map; a PMID-only member is its own work (its PMID is still checked
    # against the selected works above). Peak memory depends on this (see ``run.py``).
    identity = IdentityMap()
    representatives: set[int] = set()
    linked: list[int] = []
    for m in pool:
        nodes = IdentityMap.nodes(m.pmid, m.pmcid, m.doi)
        if selected_nodes.intersection(nodes):
            continue
        if len(nodes) > 1:
            identity.link(pmid=m.pmid, pmcid=m.pmcid, doi=m.doi)
            linked.append(m.pmid)
        else:
            if m.pmid in representatives:
                raise ManifestError(
                    f"PMID {m.pmid} is in the control pool more than once"
                )
            representatives.add(m.pmid)
    # the two branches are checked against each other after the loop, so the order of the
    # pool does not matter
    linked_set = set(linked)
    repeated = representatives & linked_set
    if not repeated and len(linked_set) != len(linked):
        repeated = {p for p, n in Counter(linked).items() if n > 1}
    if repeated:
        raise ManifestError(
            f"PMID {min(repeated)} is in the control pool more than once"
        )
    representatives.update(int(identity.work_id(f"pmid:{p}")[5:]) for p in linked)
    return draw_control_sample(representatives, corpus_size, seed=seed)

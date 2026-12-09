"""PubMed baseline and update files: Bronze, sandboxed parse, deletions, import decisions.

Files: ``pubmed<YY>n<NNNN>.xml.gz``. Baseline files are numbered ``0001..N`` of year ``YY``;
update files continue the numbering (``N+1, N+2, ...``) under the same ``YY`` until the next
baseline. Each file is an ``<PubmedArticleSet>`` of ``<PubmedArticle>`` records and, in update
files, ``<DeleteCitation>`` blocks listing PMIDs that were removed.

Parsing runs in the sandbox (``parse_pubmed_file`` is the in-container parser). It opts in to
the NLM DOCTYPE allowlist (``kras.sandbox.xml_safe.NLM_DOCTYPES``, owner decision 2026-12-08)
and writes one canonical-JSON line per record::

    {"type":"citation","pmid":..,"version":..,"title":{"text","license_class"},
     "abstract":{"parts":[{"label","category","text"}],"license_class"},
     "languages":[..],"pub_year":..,"publication_types":[{"ui","name"}],
     "article_ids":{"doi":..,"pmc":..},"mesh_descriptors":[{"ui","name","major"}],
     "supplementary_concepts":[{"ui","name"}],"status":..}
    {"type":"deletion","pmid":..,"version":..}
    {"type":"summary","root":"PubmedArticleSet","citations":n,"deletions":m,"books_skipped":k}

The title and the abstract carry licence class ``pubmed-abstract`` (AC-10.1.13). It is a tag on
the text parts themselves, so it stays attached to the abstract when the work also has PMC full
text under a different license (the full text is a separate part, decided from the PMC file list
by ``kras.connectors.pmc_oa``).

Do PubMed files rely on DTD-defined entities? No, as far as can be established without
downloading (WU16 finding, for the owner): NLM documents PubMed XML as UTF-8 with the five
predefined entities plus numeric character references, and the realistic fixtures in
``tests/fixtures/sources/pubmed`` follow that (Greek letters, ``&amp;``/``&lt;``, ``&#955;``,
inline ``<i>``/``<sup>`` markup). Reliance would not pass silently anyway: with the DOCTYPE
allowlist on, any other named entity reference makes ``xml_safe`` raise, so the file is
quarantined as ``PARSER_ERROR`` instead of losing characters. The first real file should be
checked by the owner before the full load.

Deletions: updates are applied in file-number order; within a file its citations are applied
before its deletions, and the last event for a PMID wins (a PMID deleted in file N and
re-published in a later file is live again). ``resolve_citations`` implements this and keeps
the PMID to file/version map in memory (about 37M entries for the full baseline: a WU18
selection run should stream or index it; here it is used for fixtures and reconciliation).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from xml.etree.ElementTree import Element

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.connectors.bronze import SourceConnector, SourceFile
from kras.connectors.license_gate import (
    ABSTRACT_CLASS,
    ImportDecision,
    LicenseGate,
    log_refusal,
)
from kras.runner import Item, ObjectStore, Stage
from kras.runner.objectstore import safe_name
from kras.sandbox import xml_safe
from kras.sandbox.limits import ParserInput

log = logging.getLogger(__name__)

SOURCE = "pubmed"
FILE_NAME = re.compile(r"pubmed(?P<yy>\d{2})n(?P<n>\d{4})\.xml\.gz")
PARSER_REF = "kras.connectors.pubmed:parse_pubmed_file"
PARSE_STAGE = "parse-pubmed"
DECISION_STAGE = "decide-pubmed"
EMPTY_REASON = "record has no title and no abstract text"


class SnapshotError(ValueError):
    """The fetched files do not form a consistent source snapshot."""


# --------------------------------------------------------------------------------------------
# In-container parser (runs inside the sandbox; stdlib only)
# --------------------------------------------------------------------------------------------


def _text(el: Element | None) -> str:
    return "" if el is None else "".join(el.itertext()).strip()


def _int(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() else None


def _pub_year(med: Element) -> int | None:
    article = med.find("Article")
    for path in ("Journal/JournalIssue/PubDate/Year", "ArticleDate/Year"):
        year = _int(_text(article.find(path)) if article is not None else "")
        if year is not None:
            return year
    medline = _text(
        article.find("Journal/JournalIssue/PubDate/MedlineDate")
        if article is not None
        else None
    )
    return _int(medline[:4])


def _citation(art: Element) -> dict[str, Any]:
    med = art.find("MedlineCitation")
    if med is None:
        raise ValueError("PubmedArticle without MedlineCitation")
    pmid_el = med.find("PMID")
    pmid = _int(_text(pmid_el))
    if pmid_el is None or pmid is None:
        raise ValueError("PubmedArticle without a numeric PMID")
    article = med.find("Article")
    title = _text(article.find("ArticleTitle")) if article is not None else ""
    parts = []
    if article is not None:
        for at in article.findall("Abstract/AbstractText"):
            parts.append(
                {
                    "label": at.get("Label"),
                    "category": at.get("NlmCategory"),
                    "text": _text(at),
                }
            )
    ids = {
        (aid.get("IdType") or "unknown"): _text(aid)
        for aid in art.findall("PubmedData/ArticleIdList/ArticleId")
    }
    return {
        "type": "citation",
        "pmid": pmid,
        "version": _int(pmid_el.get("Version", "")) or 1,
        "title": {"text": title, "license_class": ABSTRACT_CLASS},
        "abstract": {"parts": parts, "license_class": ABSTRACT_CLASS},
        "languages": [
            _text(e)
            for e in (article.findall("Language") if article is not None else [])
        ],
        "pub_year": _pub_year(med),
        "publication_types": [
            {"ui": pt.get("UI"), "name": _text(pt)}
            for pt in (
                article.findall("PublicationTypeList/PublicationType")
                if article is not None
                else []
            )
        ],
        "article_ids": ids,
        "mesh_descriptors": [
            {
                "ui": d.get("UI"),
                "name": _text(d),
                "major": d.get("MajorTopicYN") == "Y",
            }
            for d in med.findall("MeshHeadingList/MeshHeading/DescriptorName")
        ],
        "supplementary_concepts": [
            {"ui": s.get("UI"), "name": _text(s)}
            for s in med.findall("SupplMeshList/SupplMeshName")
        ],
        "status": med.get("Status"),
    }


# traces: AC-10.1.13, AC-2.5.1
def parse_pubmed_file(inp: ParserInput) -> bytes:
    """Sandbox parser: one PubMed baseline or update file to canonical JSON lines."""
    lines: list[bytes] = []
    citations = deletions = books = 0
    root_tag: str | None = None
    with inp.open() as fh:
        for event, el in xml_safe.iterparse(
            fh,
            ("start", "end"),
            detach_depth=1,
            doctypes=xml_safe.NLM_DOCTYPES,
        ):
            if event == "start":
                if root_tag is None:
                    root_tag = el.tag
                    if root_tag != "PubmedArticleSet":
                        raise ValueError(f"unexpected root element {root_tag!r}")
                continue
            if el.tag == "PubmedArticle":
                lines.append(canonical_bytes(_citation(el)))
                citations += 1
            elif el.tag == "DeleteCitation":
                for pmid_el in el.findall("PMID"):
                    pmid = _int(_text(pmid_el))
                    if pmid is None:
                        raise ValueError("DeleteCitation with a non-numeric PMID")
                    version = _int(pmid_el.get("Version", "")) or 1
                    lines.append(
                        canonical_bytes(
                            {"type": "deletion", "pmid": pmid, "version": version}
                        )
                    )
                    deletions += 1
            elif el.tag == "PubmedBookArticle":
                books += 1
    lines.append(
        canonical_bytes(
            {
                "type": "summary",
                "root": root_tag,
                "citations": citations,
                "deletions": deletions,
                "books_skipped": books,
            }
        )
    )
    return b"\n".join(lines) + b"\n"


# --------------------------------------------------------------------------------------------
# Rows, deletions and snapshot (host side, on parse outputs)
# --------------------------------------------------------------------------------------------


def iter_rows(data: bytes) -> Iterator[dict[str, Any]]:
    """The JSON lines of a parse output. A missing or inconsistent summary is an error."""
    rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    if not rows or rows[-1].get("type") != "summary":
        raise ValueError("parse output has no summary row (truncated?)")
    summary = rows[-1]
    body = rows[:-1]
    if summary["citations"] != sum(r["type"] == "citation" for r in body) or summary[
        "deletions"
    ] != sum(r["type"] == "deletion" for r in body):
        raise ValueError("parse output does not match its summary")
    yield from body


@dataclass(frozen=True)
class ParsedFile:
    """A parse output with the file it came from."""

    name: str
    number: int
    data: bytes


def parsed_file_from_item(item: Item) -> ParsedFile:
    """A parse-stage output item (``pubmed:<file name>``) as a ``ParsedFile``, with the file
    number read from the validated PubMed file name. Raises ``ValueError`` for any other
    item."""
    source, _, name = item.item_id.partition(":")
    m = FILE_NAME.fullmatch(name)
    if source != SOURCE or m is None:
        raise ValueError(
            f"{item.item_id!r} is not a PubMed file item (pubmed:pubmedYYnNNNN.xml.gz)"
        )
    return ParsedFile(name, int(m["n"]), item.data)


@dataclass(frozen=True)
class ResolvedCitations:
    """The state after applying files in order: live PMIDs (file name, version) and the PMIDs
    deleted (the file whose DeleteCitation removed them) and not re-published since."""

    live: Mapping[int, tuple[str, int]]
    deleted: Mapping[int, str]
    deletions_recorded: int


# traces: AC-10.1.15
def resolve_citations(files: Iterable[ParsedFile]) -> ResolvedCitations:
    """Apply parsed baseline and update files in file-number order (see the module docstring)."""
    live: dict[int, tuple[str, int]] = {}
    deleted: dict[int, str] = {}
    recorded = 0
    for pf in sorted(files, key=lambda p: p.number):
        rows = list(iter_rows(pf.data))
        for row in rows:
            if row["type"] == "citation":
                live[row["pmid"]] = (pf.name, row["version"])
                deleted.pop(row["pmid"], None)
        for row in rows:
            if row["type"] == "deletion":
                live.pop(row["pmid"], None)
                deleted[row["pmid"]] = pf.name
                recorded += 1
    return ResolvedCitations(live, deleted, recorded)


@dataclass(frozen=True)
class PubmedSnapshot:
    """The PubMed part of the manifest header (AC-10.1.15)."""

    baseline_year: int
    baseline_files: int
    update_files: int
    last_update_file: str | None
    deletions_applied: bool

    def to_header(self) -> dict[str, Any]:
        return {
            "pubmed_baseline_year": self.baseline_year,
            "pubmed_baseline_files": self.baseline_files,
            "pubmed_update_files": self.update_files,
            "pubmed_last_update_file": self.last_update_file,
            "pubmed_deletions_applied": self.deletions_applied,
        }


# traces: AC-10.1.15
def build_pubmed_snapshot(
    records: Iterable[Mapping[str, Any]], *, parsed: Collection[str]
) -> PubmedSnapshot:
    """Snapshot metadata from the PubMed fetch records.

    Raises ``SnapshotError`` unless: there is a baseline of one year with files ``1..N`` and no
    gaps; updates continue ``N+1..M`` of the same year with no gaps; and every one of those
    files has been parsed (``parsed`` holds the file names), so that its deletions are applied.
    """
    base: dict[int, str] = {}
    upd: dict[int, str] = {}
    years: set[int] = set()
    by_name: dict[str, str] = {}  # file name -> sha256
    # (is update, file number) -> (name, sha256)
    by_number: dict[tuple[bool, int], tuple[str, str]] = {}
    for rec in sorted(records, key=lambda r: (str(r["file_name"]), str(r["sha256"]))):
        ident = rec["identifiers"]
        years.add(int(ident["pubmed_year"]))
        name, sha = str(rec["file_name"]), str(rec["sha256"])
        number = int(ident["file_number"])
        # Meta keys include the name, so a name can hold several records with different bytes
        # (the remote file was replaced). Never pick one silently.
        if by_name.setdefault(name, sha) != sha:
            raise SnapshotError(
                f"{name} has two fetch records with different bytes: "
                f"sha256 {by_name[name]} and {sha}"
            )
        slot = (rec["kind"] != "baseline", number)
        if slot in by_number and by_number[slot][1] != sha:
            other, other_sha = by_number[slot]
            raise SnapshotError(
                f"file number {number} is recorded as {other} (sha256 {other_sha}) and "
                f"as {name} (sha256 {sha}) with different bytes"
            )
        by_number[slot] = (name, sha)
        target = upd if rec["kind"] != "baseline" else base
        target[number] = name
    if not base:
        raise SnapshotError("no PubMed baseline files")
    if len(years) != 1:
        raise SnapshotError(f"baseline and updates span several years: {sorted(years)}")
    last_base = max(base)
    if sorted(base) != list(range(1, last_base + 1)):
        raise SnapshotError("PubMed baseline files have gaps")
    if upd and sorted(upd) != list(range(last_base + 1, max(upd) + 1)):
        raise SnapshotError(
            f"PubMed update files must continue the baseline numbering {last_base + 1}.."
        )
    missing = sorted(n for n in (*base.values(), *upd.values()) if n not in set(parsed))
    if missing:
        raise SnapshotError(f"files not parsed, deletions not applied: {missing[:3]}")
    last = upd[max(upd)] if upd else None
    return PubmedSnapshot(years.pop(), len(base), len(upd), last, True)


# --------------------------------------------------------------------------------------------
# Connector
# --------------------------------------------------------------------------------------------


class PubmedConnector(SourceConnector):
    """Bronze, parse and import-decision stages for PubMed baseline and update files."""

    source = SOURCE
    license_tag = ABSTRACT_CLASS
    kinds = frozenset({"baseline", "update"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        m = FILE_NAME.fullmatch(f.name)
        if m is None:
            raise ValueError(
                f"{f.name!r} is not a PubMed file name (pubmedYYnNNNN.xml.gz)"
            )
        return {"pubmed_year": 2000 + int(m["yy"]), "file_number": int(m["n"])}

    # traces: AC-10.1.13
    def parse_files_stage(self) -> Stage:
        return self.parse_stage(PARSE_STAGE, PARSER_REF, kinds=sorted(self.kinds))

    # traces: AC-10.1.4, AC-10.1.13
    def decisions_stage(self, gate: LicenseGate, cfg: LoadedConfig) -> Stage:
        """Import decisions of the abstract parts of one parsed file. Declares the allowlist as
        a config key, so changing it invalidates earlier decisions and a re-run decides again.

        ``cfg`` must be the config the ``PipelineRunner`` runs with; the gate must have been
        built from it, or ``ValueError`` is raised here, before any item is decided."""
        gate.check_config(cfg)

        def process(item: Item) -> bytes:
            return decision_rows(gate, item.data, item.item_id.partition(":")[2])

        return Stage(
            name=DECISION_STAGE,
            version="1",
            process=process,
            config_keys=("selection.license_allowlist",),
        )


# traces: AC-10.1.4, AC-10.1.13
def decision_rows(gate: LicenseGate, parsed: bytes, file: str = "") -> bytes:
    """One decision per citation for its title-and-abstract part, as canonical JSON lines.

    Each row also names the PMID, the file and the version it was decided from, so that
    ``apply_deletions`` can keep only the decision of the live version of each citation.

    The class is assigned here, by the host: PubMed title and abstract text is always
    ``pubmed-abstract``. The class on a parse row is only checked, never used, so a forged or
    buggy parser cannot move text into a class the allowlist would admit; a row that claims
    another class raises ``ValueError`` (the file goes to the dead-letter folder)."""
    out: list[bytes] = []
    for row in iter_rows(parsed):
        if row["type"] != "citation":
            continue
        for part in ("title", "abstract"):
            claimed = row[part]["license_class"]
            if claimed != ABSTRACT_CLASS:
                raise ValueError(
                    f"PMID {row['pmid']}: the parse output gives the {part} the license "
                    f"class {claimed!r}; PubMed text is always {ABSTRACT_CLASS!r}"
                )
        doc_id = f"PMID:{row['pmid']}#abstract"
        has_text = bool(row["title"]["text"]) or any(
            p["text"] for p in row["abstract"]["parts"]
        )
        if has_text:
            decision = gate.decide(
                doc_id=doc_id,
                source=SOURCE,
                part="abstract",
                license_raw=None,
                license_class=ABSTRACT_CLASS,
            )
        else:
            decision = gate.refuse(
                doc_id=doc_id,
                source=SOURCE,
                part="abstract",
                license_class=ABSTRACT_CLASS,
                reason=EMPTY_REASON,
            )
        record = decision.to_record()
        record.update({"pmid": row["pmid"], "file": file, "version": row["version"]})
        out.append(canonical_bytes(record))
    return b"".join(line + b"\n" for line in out)


# traces: AC-10.1.15
def apply_deletions(
    decisions: Iterable[Mapping[str, Any]], resolved: ResolvedCitations
) -> list[dict[str, Any]]:
    """The import decisions after deletions: one row per PMID that was decided.

    * a live PMID keeps the decision of its live version only (a superseded version's decision
      is dropped);
    * a PMID deleted by a ``DeleteCitation`` (and not re-published since) gets one row that is
      not allowed, with the deleting file as the reason, so the removal is recorded rather
      than silently forgotten, and logged like any other refusal. When the PMID was decided
      in several files, the row that carries the highest file number (then version) is the
      one that survives, whatever the order of ``decisions``;
    * the rows are ordered by ``doc_id``.
    """
    out: dict[int, dict[str, Any]] = {}
    removed: dict[int, Mapping[str, Any]] = {}
    for row in decisions:
        pmid = int(row["pmid"])
        if pmid in resolved.deleted:
            best = removed.get(pmid)
            if best is None or _survivor_order(row) > _survivor_order(best):
                removed[pmid] = row
        elif resolved.live.get(pmid) == (row["file"], row["version"]):
            out[pmid] = dict(row)
    for pmid in sorted(removed):
        deleting = resolved.deleted[pmid]
        row = removed[pmid]
        out[pmid] = {
            **row,
            "allowed": False,
            "reason": f"deleted from PubMed by DeleteCitation in {deleting}",
            "file": deleting,
        }
        log_refusal(
            ImportDecision(
                str(row["doc_id"]),
                str(row.get("source", SOURCE)),
                str(row.get("part", "abstract")),
                row.get("license_raw"),
                str(row.get("license_class", ABSTRACT_CLASS)),
                False,
                str(out[pmid]["reason"]),
            )
        )
    return sorted(out.values(), key=lambda r: str(r["doc_id"]))


def _survivor_order(row: Mapping[str, Any]) -> tuple[int, int, int, bytes]:
    """Total order on the decision rows of one PMID: later file, then later version, then the
    row's own canonical bytes (so even identical keys choose the same row every time)."""
    m = FILE_NAME.fullmatch(str(row["file"]))
    year, number = (int(m["yy"]), int(m["n"])) if m else (-1, -1)
    return (year, number, int(row["version"]), canonical_bytes(dict(row)))


def deletions_key(run_id: str) -> str:
    """Object key of the recorded deletions of a run: ``bronze/pubmed/deletions/<run>.json``."""
    return f"bronze/pubmed/deletions/{safe_name(run_id, 'run id')}.json"


# traces: AC-10.1.15
def write_deletions(
    store: ObjectStore, run_id: str, resolved: ResolvedCitations
) -> str:
    """Record the deletions that were applied (PMID and the file that deleted it)."""
    record = {
        "deletions_recorded": resolved.deletions_recorded,
        "deleted": [
            {"pmid": pmid, "file": resolved.deleted[pmid]}
            for pmid in sorted(resolved.deleted)
        ],
    }
    key = deletions_key(run_id)
    store.put_if_absent(key, canonical_bytes(record))
    return key

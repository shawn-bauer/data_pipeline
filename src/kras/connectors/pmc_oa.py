"""PMC Open Access: the file list (licenses per article) and article packages.

Source access (design, source table): the PMC Cloud Service on AWS Open Data; FTP and the OA
web service are being retired. WU16 works on files that are already downloaded.

* ``file-list`` files (CSV: ``File,Article Citation,Accession ID,Last Updated (YYYY-MM-DD
  HH:MM:SS),PMID,License,Retracted``) are parsed in the sandbox to JSON lines, one per article:
  PMCID, PMID, the license string exactly as the list gives it, last update, package path.
  The license gate then decides each article's FULL TEXT part from that string
  (``decision_rows``); the ``release`` of the Bronze record is the list date (``YYYY-MM-DD``).
* ``package`` files (``PMC<id>[.<n>].tar.gz``) are stored in Bronze as received and listed in
  the sandbox through the bounded nested-archive wrappers of ``ParserInput`` (member names,
  sizes and hashes; a ``.gz`` member is also decompressed, bounded, and its content hashed).
  Their JATS ``.nxml`` carries a DOCTYPE that is NOT on the owner's allowlist (only PubMed and
  MeSH are), so the full-text XML is not parsed here: that needs an owner decision (hand-back).

Large lists: the complete OA lists are far above the sandbox's default 512 MiB input cap and
256 MiB output cap; a full run uses a sandbox built with larger ``SandboxLimits`` or the list
split per subset. The parser itself streams.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterator
from typing import IO, Any

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.connectors.bronze import SourceConnector, SourceFile
from kras.connectors.license_gate import CLASS_UNKNOWN, LicenseGate, normalise_license
from kras.runner import Item, Stage
from kras.sandbox.limits import ParserInput

SOURCE = "pmc_oa"
LIST_PARSER = "kras.connectors.pmc_oa:parse_pmc_file_list"
PACKAGE_PARSER = "kras.connectors.pmc_oa:list_pmc_package"
LIST_STAGE = "parse-pmc-oa-list"
PACKAGE_STAGE = "list-pmc-oa-packages"
DECISION_STAGE = "decide-pmc-oa"

_LIST_NAME = re.compile(r"[A-Za-z0-9_.-]+\.csv(?:\.gz)?")
_PACKAGE_NAME = re.compile(r"(?P<pmcid>PMC\d+)(?:\.\d+)?\.tar\.gz")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PMCID = re.compile(r"PMC\d+")
_PMID = re.compile(r"(?:PMID:)?(\d{1,9})")
_REQUIRED = ("File", "Accession ID", "License")
_UPDATED = "Last Updated (YYYY-MM-DD HH:MM:SS)"
_HASH_CHUNK = 64 * 1024


def parse_pmc_file_list(inp: ParserInput) -> bytes:
    """Sandbox parser: a PMC OA file list (CSV) to canonical JSON lines plus a summary.

    ``retracted`` is carried through as listed (True, False, or None when absent) and is not
    acted on in WU16: handling retracted articles is a document event (WU19)."""
    lines: list[bytes] = []
    rows = malformed = 0
    with inp.open() as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
        reader = csv.DictReader(text)
        missing = [c for c in _REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"file list lacks required column(s): {missing}")
        for rec in reader:
            rows += 1
            pmcid = (rec.get("Accession ID") or "").strip()
            if not _PMCID.fullmatch(pmcid):
                malformed += 1
                continue
            pmid_m = _PMID.fullmatch((rec.get("PMID") or "").strip())
            retracted = (rec.get("Retracted") or "").strip().lower()
            lines.append(
                canonical_bytes(
                    {
                        "type": "pmc_article",
                        "pmcid": pmcid,
                        "pmid": int(pmid_m.group(1)) if pmid_m else None,
                        "license_raw": (rec.get("License") or "").strip() or None,
                        "last_updated": (rec.get(_UPDATED) or "").strip() or None,
                        "file": (rec.get("File") or "").strip(),
                        "retracted": {"yes": True, "no": False}.get(retracted),
                    }
                )
            )
    lines.append(
        canonical_bytes({"type": "summary", "rows": rows, "malformed": malformed})
    )
    return b"\n".join(lines) + b"\n"


def _sha256_stream(stream: IO[bytes]) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    while chunk := stream.read(_HASH_CHUNK):
        h.update(chunk)
        n += len(chunk)
    return h.hexdigest(), n


# traces: AC-2.5.3
def list_pmc_package(inp: ParserInput) -> bytes:
    """Sandbox parser: list a PMC ``.tar.gz`` package through the bounded archive wrappers.

    Every member is read through ``ParserInput.tar_members`` (member count, declared size and
    names checked; the outer gzip layer is charged to the shared budget). A member that is
    itself gzip is also decompressed through ``ParserInput.gunzip``, so a bomb nested inside
    the package hits the same absolute limit.
    """
    lines: list[bytes] = []
    for name, size, stream in inp.tar_members():
        row: dict[str, Any] = {"type": "member", "name": name, "size": size}
        # Content decides, not the name: a gzip layer is recognised by its magic bytes.
        if isinstance(stream, io.BufferedReader) and stream.peek(2)[:2] == b"\x1f\x8b":
            inner = inp.gunzip(stream)
            row["decompressed_sha256"], row["decompressed_size"] = _sha256_stream(inner)
        else:
            row["sha256"] = _sha256_stream(stream)[0]
        lines.append(canonical_bytes(row))
    lines.append(canonical_bytes({"type": "summary", "members": len(lines)}))
    return b"\n".join(lines) + b"\n"


def iter_pmc_rows(data: bytes) -> Iterator[dict[str, Any]]:
    """Article rows of a parsed file list; a missing or inconsistent summary is an error."""
    rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    if not rows or rows[-1].get("type") != "summary":
        raise ValueError("parse output has no summary row (truncated?)")
    body = rows[:-1]
    if rows[-1]["rows"] != len(body) + rows[-1]["malformed"]:
        raise ValueError("parse output does not match its summary")
    yield from body


# traces: AC-10.1.4
def decision_rows(gate: LicenseGate, parsed: bytes) -> bytes:
    """One full-text decision per work, from the list's license string, ordered by ``doc_id``.

    A work is ``PMID:<n>`` (or ``PMC:<pmcid>`` when the list gives no PMID). When the list names
    the same work in several rows, the outcome does not depend on the row order:

    * the rows agree on the normalised license class: one decision, from the row with the
      smallest PMCID (then the smallest license string); that PMCID is recorded;
    * the rows disagree: one refusal (class ``UNKNOWN``) whose reason lists each PMCID with its
      class, logged like any gate refusal. "Most restrictive wins" is not used: the CC classes
      are not totally ordered (BY-NC against BY-SA), so no pick could be justified, and an
      import that rests on a guess is the failure this gate exists to prevent.

    The ``retracted`` flag of the list is NOT applied here: retraction and withdrawal are
    document events, handled by WU19.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in iter_pmc_rows(parsed):
        work = (
            f"PMID:{row['pmid']}" if row["pmid"] is not None else f"PMC:{row['pmcid']}"
        )
        groups.setdefault(work, []).append(row)
    out: list[bytes] = []
    for work in sorted(groups):
        rows = sorted(
            groups[work], key=lambda r: (str(r["pmcid"]), str(r["license_raw"] or ""))
        )
        first = rows[0]
        doc_id = f"{work}#fulltext"
        classes = {normalise_license(r["license_raw"]) for r in rows}
        if len(classes) == 1:
            decision = gate.decide(
                doc_id=doc_id,
                source=SOURCE,
                part="fulltext",
                license_raw=first["license_raw"],
            )
        else:
            listing = ", ".join(
                f"{r['pmcid']}: {normalise_license(r['license_raw'])}" for r in rows
            )
            decision = gate.refuse(
                doc_id=doc_id,
                source=SOURCE,
                part="fulltext",
                license_class=CLASS_UNKNOWN,
                reason=f"conflicting licenses listed for the same work ({listing}); "
                "not imported",
            )
        record = decision.to_record()
        record["pmcid"] = first["pmcid"]
        out.append(canonical_bytes(record))
    return b"".join(line + b"\n" for line in out)


class PmcOaConnector(SourceConnector):
    """Bronze, parse and import-decision stages for the PMC OA file list and packages."""

    source = SOURCE
    license_tag = "per-article"  # each article's license comes from the file list
    kinds = frozenset({"file-list", "package"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        if f.kind == "file-list":
            if not _LIST_NAME.fullmatch(f.name):
                raise ValueError(f"{f.name!r} is not a PMC OA file list name (.csv)")
            if f.release is None or not _DATE.fullmatch(f.release):
                raise ValueError(
                    "a PMC OA file list needs release=YYYY-MM-DD (the list date)"
                )
            return {"list_date": f.release}
        m = _PACKAGE_NAME.fullmatch(f.name)
        if m is None:
            raise ValueError(f"{f.name!r} is not a PMC package name (PMC<id>.tar.gz)")
        return {"pmcid": m["pmcid"]}

    def parse_list_stage(self) -> Stage:
        return self.parse_stage(LIST_STAGE, LIST_PARSER, kinds=["file-list"])

    def list_packages_stage(self) -> Stage:
        return self.parse_stage(PACKAGE_STAGE, PACKAGE_PARSER, kinds=["package"])

    # traces: AC-10.1.4
    def decisions_stage(self, gate: LicenseGate, cfg: LoadedConfig) -> Stage:
        """Full-text import decisions of one parsed file list. ``cfg`` must be the config the
        ``PipelineRunner`` runs with and the gate must have been built from it, or
        ``ValueError`` is raised here, before any item is decided."""
        gate.check_config(cfg)

        def process(item: Item) -> bytes:
            return decision_rows(gate, item.data)

        return Stage(
            name=DECISION_STAGE,
            version="1",
            process=process,
            config_keys=("selection.license_allowlist",),
        )

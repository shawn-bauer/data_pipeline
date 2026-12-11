"""Bronze objects and fetch records, shared by every source connector (WU16, Step 1 "Bronze").

A connector is given files that are already on the raw-download share. Per file it produces

* a Bronze object: the bytes exactly as received, at ``bronze/<source>/<sha256>.dat``;
* a metadata record (the "fetch record") at ``bronze/<source>/<sha256>.meta.json``: source,
  file name, kind, retrieval date from the injected clock, identifiers, checksum, size,
  license tag, where the bytes are;

and runs as idempotent WU15 runner stages (``kras.runner``). Re-running over the same files
writes nothing (the runner skips an item whose output exists); the retrieval date of the FIRST
retrieval is kept even if a later run, under a changed stage version, sees the file again.

Layers and their object keys (one bucket; WU15 layout for stage outputs):

* ``bronze/<source>/<sha256>.dat``        the file as received (content-addressed, so a renamed
                                           or re-downloaded identical file is one object)
* ``bronze/<source>/<sha256>.<file name>.meta.json``
                                           the fetch record (canonical JSON, schema below), one
                                           per file NAME and checksum: files with identical
                                           bytes share the object but each keeps its record
* ``outputs/<stage>/<ver>/<fingerprint>`` stage outputs (the fetch record again for the Bronze
                                           stage; parsed JSON lines for a parse stage; import
                                           decisions for a decision stage)

Fetch record schema (version 1; integers and strings only, canonical JSON)::

    schema_version  1
    source          "pubmed" | "pubtator" | "pmc_oa" | "chembl" | "mesh"
    file_name       name on the share, e.g. "pubmed26n0001.xml.gz"
    kind            "baseline" | "update" | "bulk" | "file-list" | "package" | "dump" |
                    "database" | "descriptors"
    sha256, size_bytes
    md5             md5 the source published for the file, or null (verified when present)
    retrieved_at    ISO-8601 UTC from the injected clock
    license_tag     source-level license tag (document licenses are decided by the gate)
    release         source release label (PubTator release, ChEMBL version, PMC list date) or null
    identifiers     small source-specific mapping (PubMed year and file number, MeSH year, ...)
    storage         "object" (bytes are in the Bronze object) or "share" (see below)
    bronze_key      key of the Bronze object, or null when storage is "share"
    raw_path        "<source>/<file_name>" relative to ``operations.raw_download_path``

Size rule: the ``ObjectStore`` protocol (WU15) is whole-object, so a file above
``max_object_bytes`` (default 256 MiB) is not copied into the object store. Its fetch record
says ``storage: "share"`` and carries the checksum; the bytes stay exactly as received on the
raw share. PubMed baseline and update files, the MeSH descriptor file and PMC packages fit;
the PubTator bulk files and the ChEMBL dump do not. A streaming or multipart put in the
object store is a WU15 follow-up (owner decision recorded in the WU16 hand-back).

Parse stages run the parser in the sandbox (``kras.sandbox``): downloaded XML, CSV, SQLite and
archives are untrusted and never parsed on the host.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kras.config.canonical import canonical_bytes
from kras.runner import Item, ObjectStore, RunResult, Stage
from kras.runner.objectstore import safe_name
from kras.sandbox.harness import SandboxResult
from kras.sandbox.protocol import sha256_file

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BRONZE_PREFIX = "bronze"
DEFAULT_MAX_OBJECT_BYTES = 256 * 1024 * 1024
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MD5 = re.compile(r"[0-9a-fA-F]{32}")
_CHUNK = 1024 * 1024


class IntegrityError(Exception):
    """A file's bytes do not match the checksum recorded or published for it."""


class ParserQuarantined(Exception):
    """The sandbox quarantined an input; the quarantine record explains why."""


class ParserSandbox(Protocol):
    """The part of ``DockerSandbox`` that connectors use (a fake runs parsers in-process)."""

    def run(
        self,
        parser: str,
        input_path: Path,
        *,
        item_id: str,
        run_id: str,
        stage: str,
    ) -> SandboxResult: ...


def bronze_key(source: str, sha256: str) -> str:
    return f"{BRONZE_PREFIX}/{safe_name(source, 'source')}/{_sha(sha256)}.dat"


def meta_key(source: str, sha256: str, name: str) -> str:
    """Key of the fetch record of file ``name`` with these bytes. Keyed by name AND checksum:
    the object is content-addressed, but two names with identical bytes (a renamed or
    duplicated file) are two files of the source and each keeps its own record."""
    return (
        f"{BRONZE_PREFIX}/{safe_name(source, 'source')}/"
        f"{_sha(sha256)}.{safe_name(name, 'file name')}.meta.json"
    )


def _sha(value: str) -> str:
    if not _HEX64.fullmatch(value):
        raise ValueError("sha256 must be 64 lower-case hex characters")
    return value


@dataclass(frozen=True)
class SourceFile:
    """One downloaded file as a connector sees it: where it is and what it must hash to."""

    source: str
    name: str
    kind: str
    sha256: str
    size: int
    md5: str | None = None
    release: str | None = None

    @property
    def item_id(self) -> str:
        return f"{self.source}:{self.name}"

    @property
    def raw_path(self) -> str:
        return f"{self.source}/{self.name}"

    def to_record(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "name": self.name,
            "kind": self.kind,
            "sha256": self.sha256,
            "size": self.size,
            "md5": self.md5,
            "release": self.release,
        }

    def to_item(self) -> Item:
        """The runner item for this file: a small descriptor (never the file's bytes)."""
        return Item(self.item_id, canonical_bytes(self.to_record()))

    @classmethod
    def from_item(cls, item: Item) -> SourceFile:
        raw = json.loads(item.data)
        return cls(
            source=safe_name(raw["source"], "source"),
            name=safe_name(raw["name"], "file name"),
            kind=safe_name(raw["kind"], "kind"),
            sha256=_sha(raw["sha256"]),
            size=int(raw["size"]),
            md5=raw["md5"],
            release=raw["release"],
        )


def read_md5_sidecar(path: Path) -> str:
    """The md5 in an NCBI-style ``.md5`` file (``MD5(name)= <hex>`` or ``<hex>  name``)."""
    text = path.read_text(encoding="ascii", errors="replace")
    hit = _MD5.search(text)
    if hit is None:
        raise IntegrityError(f"no md5 digest found in {path.name}")
    return hit.group().lower()


def describe_file(
    raw_dir: Path,
    source: str,
    name: str,
    kind: str,
    *,
    release: str | None = None,
    md5: str | None = None,
) -> SourceFile:
    """Hash a file on the raw share (streamed) and build its descriptor.

    ``md5``: the digest the source published. If omitted and ``<name>.md5`` sits next to the
    file, that sidecar is read. A published digest that does not match raises
    ``IntegrityError`` (the file is incomplete or corrupt: download it again).
    """
    path = _raw_path(raw_dir, source, name)
    if md5 is None:
        sidecar = path.with_name(path.name + ".md5")
        if sidecar.is_file():
            md5 = read_md5_sidecar(sidecar)
    sha = hashlib.sha256()
    md = hashlib.md5(usedforsecurity=False)
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            sha.update(chunk)
            md.update(chunk)
            size += len(chunk)
    if md5 is not None:
        if not _MD5.fullmatch(md5):
            raise ValueError("md5 must be 32 hex characters")
        if md.hexdigest() != md5.lower():
            raise IntegrityError(
                f"md5 of {name} is {md.hexdigest()}, the source published {md5.lower()}"
            )
        md5 = md5.lower()
    return SourceFile(
        source=safe_name(source, "source"),
        name=safe_name(name, "file name"),
        kind=safe_name(kind, "kind"),
        sha256=sha.hexdigest(),
        size=size,
        md5=md5,
        release=release,
    )


def _raw_path(raw_dir: Path, source: str, name: str) -> Path:
    path = raw_dir / safe_name(source, "source") / safe_name(name, "file name")
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(
            f"{source}/{name} is not a regular file on the raw share"
        )
    return path


class SourceConnector:
    """Base of the connectors: Bronze stage, parse stage and fetch-record access.

    Subclasses set ``source`` and ``license_tag`` and say which kinds they accept
    (``kinds``), derive identifiers (``identifiers``) and name their sandboxed parsers.
    ``run_id`` must be the run id of the ``PipelineRunner`` that runs the stages (build the
    runner with ``new_run_id=lambda: connector.run_id``): the sandbox files its quarantine
    records under it.
    """

    source: str = ""
    license_tag: str = ""
    kinds: frozenset[str] = frozenset()

    def __init__(
        self,
        *,
        raw_dir: Path,
        store: ObjectStore,
        clock: Callable[[], datetime],
        run_id: str,
        sandbox: ParserSandbox | None = None,
        max_object_bytes: int = DEFAULT_MAX_OBJECT_BYTES,
    ) -> None:
        if max_object_bytes < 1:
            raise ValueError("max_object_bytes must be positive")
        self._raw_dir = raw_dir
        self._store = store
        self._clock = clock
        self.run_id = safe_name(run_id, "run id")
        self._sandbox = sandbox
        self._max_object_bytes = max_object_bytes

    # -- describing files --------------------------------------------------------------------

    def describe(
        self,
        name: str,
        kind: str,
        *,
        release: str | None = None,
        md5: str | None = None,
    ) -> SourceFile:
        """Hash ``name`` on the share and check it is a kind and name this source takes."""
        if kind not in self.kinds:
            raise ValueError(
                f"{self.source}: kind {kind!r} not one of {sorted(self.kinds)}"
            )
        f = describe_file(
            self._raw_dir, self.source, name, kind, release=release, md5=md5
        )
        self.identifiers(f)  # refuses a name or release that does not fit the source
        return f

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        """Source-specific identifiers recorded in the fetch record. Subclasses override and
        raise ``ValueError`` for a file name or release that does not fit."""
        return {}

    # -- the Bronze stage --------------------------------------------------------------------

    def bronze_stage(self) -> Stage:
        return Stage(
            name=f"bronze-{self.source.replace('_', '-')}",
            version="1",
            process=self._bronze,
        )

    # traces: AC-10.1.15
    def _bronze(self, item: Item) -> bytes:
        f = SourceFile.from_item(item)
        path = _raw_path(self._raw_dir, f.source, f.name)
        if f.source != self.source or f.kind not in self.kinds:
            raise ValueError(f"{f.item_id} does not belong to connector {self.source}")
        storage, key = "share", None
        if f.size <= self._max_object_bytes:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != f.sha256 or len(data) != f.size:
                raise IntegrityError(
                    f"{f.name} no longer matches its recorded checksum"
                )
            key = bronze_key(f.source, f.sha256)
            self._store.put_if_absent(key, data)  # bytes exactly as received
            storage = "object"
        elif sha256_file(path) != f.sha256:
            raise IntegrityError(f"{f.name} no longer matches its recorded checksum")
        mkey = meta_key(f.source, f.sha256, f.name)
        existing = self._store.get(mkey)
        if existing is not None:  # first retrieval wins; never rewrite its date
            return existing
        record = {
            "schema_version": SCHEMA_VERSION,
            "source": f.source,
            "file_name": f.name,
            "kind": f.kind,
            "sha256": f.sha256,
            "size_bytes": f.size,
            "md5": f.md5,
            "retrieved_at": self._clock().isoformat(),
            "license_tag": self.license_tag,
            "release": f.release,
            "identifiers": self.identifiers(f),
            "storage": storage,
            "bronze_key": key,
            "raw_path": f.raw_path,
        }
        out = canonical_bytes(record)
        self._store.put_if_absent(mkey, out)
        log.info("bronze %s: %s stored as %s", f.source, f.name, storage)
        return out

    # -- parse stages ------------------------------------------------------------------------

    def parse_stage(
        self, name: str, parser: str, *, kinds: Sequence[str], version: str = "1"
    ) -> Stage:
        """A stage that runs the sandboxed ``parser`` on the files of the given kinds.

        Bump ``version`` when the parser's output changes, so outputs stored by an older
        version are not reused as already done."""

        def process(item: Item) -> bytes:
            return self._parse(item, parser, frozenset(kinds), name)

        return Stage(name=name, version=version, process=process)

    # traces: AC-2.5.2
    def _parse(
        self, item: Item, parser: str, kinds: frozenset[str], stage: str
    ) -> bytes:
        if self._sandbox is None:
            raise RuntimeError(f"{self.source}: no sandbox configured for parsing")
        f = SourceFile.from_item(item)
        if f.source != self.source or f.kind not in kinds:
            raise ValueError(f"{f.item_id} is not an input of stage {stage}")
        path = _raw_path(self._raw_dir, f.source, f.name)
        result = self._sandbox.run(
            parser, path, item_id=f.item_id, run_id=self.run_id, stage=stage
        )
        if not result.ok or result.output is None:
            reason = (
                result.quarantine.reason.value if result.quarantine else "no output"
            )
            raise ParserQuarantined(f"{f.item_id} quarantined: {reason}")
        if result.input_sha256 != f.sha256:
            raise IntegrityError(f"{f.name} changed between Bronze and parsing")
        return result.output


def outputs_as_items(store: ObjectStore, result: RunResult) -> list[Item]:
    """Turn the outputs of a finished run into the items of the next stage (processed and
    skipped items alike; a failed item has no output and is left out)."""
    items: list[Item] = []
    for outcome in result.outcomes:
        if outcome.output_key is None:
            continue
        data = store.get(outcome.output_key)
        if data is None:
            raise FileNotFoundError(
                f"output {outcome.output_key} is missing from the store"
            )
        items.append(Item(outcome.item_id, data))
    return items


def read_fetch_records(store: ObjectStore, source: str) -> list[Mapping[str, Any]]:
    """Every fetch record of ``source``, ordered by (file name, sha256), so the order never
    depends on the store. One name may have several records with different bytes."""
    prefix = f"{BRONZE_PREFIX}/{safe_name(source, 'source')}/"
    records: list[Mapping[str, Any]] = []
    for key in store.list_keys(prefix):
        if key.endswith(".meta.json"):
            data = store.get(key)
            if data is not None:
                records.append(json.loads(data))
    return sorted(records, key=lambda r: (str(r["file_name"]), str(r["sha256"])))

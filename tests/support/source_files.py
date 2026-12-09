"""Helpers that put the hand-made source fixtures (``tests/fixtures/sources``) onto a fake raw
share and run parsers in-process with the real sandbox guest logic (no Docker, no network)."""

from __future__ import annotations

import io
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

from kras.runner import InMemoryObjectStore
from kras.sandbox.guest import run_guest
from kras.sandbox.harness import SandboxConfigError, SandboxResult
from kras.sandbox.limits import SandboxLimits
from kras.sandbox.quarantine import QuarantineReason, QuarantineRecord, write_quarantine
from tests.support.sandbox_fixtures import write_gzip

SOURCES = Path(__file__).resolve().parents[1] / "fixtures" / "sources"
START = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


class StepClock:
    """Deterministic clock: each call is one second after the previous one."""

    def __init__(self) -> None:
        self._n = count()

    def __call__(self) -> datetime:
        return START + timedelta(seconds=next(self._n))


class LocalSandbox:
    """Runs a parser in-process through ``kras.sandbox.guest.run_guest``: the same limits,
    bounded ``ParserInput`` and safe XML as in the container, without Docker. It reports a
    quarantine exactly like ``DockerSandbox`` (record written to the store)."""

    def __init__(
        self, store: InMemoryObjectStore, limits: SandboxLimits | None = None
    ) -> None:
        self._store = store
        self._limits = limits or SandboxLimits()
        self.calls: list[str] = []

    def run(
        self,
        parser: str,
        input_path: Path,
        *,
        item_id: str,
        run_id: str,
        stage: str,
    ) -> SandboxResult:
        self.calls.append(item_id)
        header, payload = run_guest(parser, input_path, self._limits)
        digest = header.get("input_sha256")
        if header["status"] == "config_error":
            raise SandboxConfigError(str(header["message"]))
        if header["status"] == "ok":
            return SandboxResult(item_id, payload, None, None, 0, None, digest)
        record = QuarantineRecord(
            item_id=item_id,
            stage=stage,
            run_id=run_id,
            reason=QuarantineReason(header["reason"]),
            message=str(header["message"]),
            timestamp=START,
        )
        key = write_quarantine(self._store, record)
        return SandboxResult(item_id, None, record, key, 0, None, None)


def stage_pubmed(raw_dir: Path, numbers: tuple[int, ...] = (1, 2, 3)) -> list[str]:
    """Gzip the PubMed fixtures into ``<raw_dir>/pubmed/pubmed26nNNNN.xml.gz``; return names."""
    folder = raw_dir / "pubmed"
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for n in numbers:
        name = f"pubmed26n{n:04d}.xml.gz"
        source = (SOURCES / "pubmed" / f"pubmed26n{n:04d}.xml").read_bytes()
        write_gzip(folder / name, source)
        names.append(name)
    return names


def stage_file(raw_dir: Path, source: str, name: str, data: bytes) -> Path:
    folder = raw_dir / source
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def stage_mesh(raw_dir: Path) -> str:
    stage_file(
        raw_dir,
        "mesh",
        "desc2026.xml",
        (SOURCES / "mesh" / "desc2026.xml").read_bytes(),
    )
    return "desc2026.xml"


def stage_pmc_list(raw_dir: Path) -> str:
    data = (SOURCES / "pmc_oa" / "oa_file_list.csv").read_bytes()
    stage_file(raw_dir, "pmc_oa", "oa_file_list.csv", data)
    return "oa_file_list.csv"


def stage_pubtator(raw_dir: Path) -> str:
    folder = raw_dir / "pubtator"
    folder.mkdir(parents=True, exist_ok=True)
    name = "bioconcepts_sample.tsv.gz"
    write_gzip(
        folder / name, (SOURCES / "pubtator" / "bioconcepts_sample.tsv").read_bytes()
    )
    return name


def stage_chembl_db(raw_dir: Path) -> str:
    """Build the tiny ChEMBL-shaped SQLite database from its SQL fixture."""
    folder = raw_dir / "chembl"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "chembl_99.db"
    con = sqlite3.connect(path)
    try:
        con.executescript(
            (SOURCES / "chembl" / "chembl_mini.sql").read_text(encoding="utf-8")
        )
        con.commit()
    finally:
        con.close()
    return path.name


def make_package(raw_dir: Path, name: str = "PMC9000001.tar.gz") -> str:
    """A small PMC-style ``.tar.gz`` package (synthetic text, no real article)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for member, data in (
            ("PMC9000001/PMC9000001.nxml", b"<article>synthetic</article>"),
            ("PMC9000001/fig1.txt", b"figure placeholder"),
        ):
            info = tarfile.TarInfo(member)
            info.size = len(data)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    folder = raw_dir / "pmc_oa"
    folder.mkdir(parents=True, exist_ok=True)
    write_gzip(folder / name, buf.getvalue())
    return name

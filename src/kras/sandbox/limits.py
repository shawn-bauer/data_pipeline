"""Limits and bounded decompression for sandboxed parsers (AC-2.5.3).

``SandboxLimits`` holds every limit as plain integers with defaults; the harness enforces CPU,
memory and wall-clock from outside (container limits), and ``ParserInput`` enforces the
input-size and decompression limits while streaming, inside the sandbox.

Decompression is checked while data flows, never after: every read is capped at 64 KiB and
charged against

* the absolute limit on decompressed bytes (all streams of one input together),
* the compression-ratio limit (decompressed bytes over compressed bytes consumed), which
  only applies once a stream has produced ``ratio_grace_bytes`` so tiny inputs cannot trip it,
* for zip: the member count, and the sizes and ratios the archive declares (checked up front;
  declared values can lie, so the streaming check stays authoritative for the absolute limit).

For zip the ratio uses each member's declared compressed size, because ``zipfile`` does not
expose how many compressed bytes it consumed. For gzip the ratio uses the compressed bytes
actually read from the file, which runs ahead of the decompressor by one read of the gzip
reader's buffer: 8 KiB on Python 3.11 (the sandbox image), 128 KiB on 3.12 and later. That is
negligible next to ``ratio_grace_bytes``; a unit test (``test_gzip_read_ahead_stays_within_
the_bound_documented_in_limits``) measures the stdlib reader against the larger figure.

Nested archives (WU16, PMC OA ``.tar.gz`` packages and anything inside them): the limits above
bound only the OUTER layer, unless every further layer a parser opens is routed through this
module too. A parser must therefore never call ``gzip.open``, ``tarfile.open(name)`` or
``zipfile.ZipFile`` on a file or member itself. The supported ways, all sharing the one
absolute budget of the ``ParserInput`` (a decompression bomb hidden at any depth is charged
against the same ``max_decompressed_bytes``):

* ``tar_members()``: streams the regular-file members of a ``.tar`` / ``.tar.gz`` input (the
  outer gzip layer is already bounded by ``open()``), enforcing the member count, the declared
  total size and safe member names. Member streams are slices of the already-charged outer
  stream, so they are not charged a second time.
* ``gunzip(stream)``: a gzip layer INSIDE something else (a gzipped tar member, an archive
  member). Output is charged to the shared budget and checked against the ratio limit using
  the compressed bytes actually read.
* ``limited(stream)``: any other binary stream that produces decompressed data (for example a
  decompressor from another format); every read is charged to the shared budget. Do not wrap a
  stream that is already charged (a tar member of a gzip tar), or its bytes count twice.

Nesting depth is bounded by the caller: the wrappers do not recurse by themselves, and a
parser opens at most as many layers as its code asks for; the shared budget bounds the total
whatever the depth.

Memory accounting for WU16: the container's ``memory_bytes`` has to hold the parser's working
set plus its output (``max_output_bytes``, 256 MiB by default) once; the guest writes the
frame header and the output separately, so the output is not copied into a second buffer.
"""

from __future__ import annotations

import gzip
import io
import tarfile
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from types import TracebackType
from typing import IO, Literal, Self

from kras.sandbox.quarantine import QuarantineReason, Scalar

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB
READ_CHUNK = 64 * KIB
GZIP_MAGIC = b"\x1f\x8b"
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06")

InputKind = Literal["plain", "gzip", "zip"]


@dataclass(frozen=True)
class SandboxLimits:
    """Every limit the sandbox enforces. Defaults suit PubMed-sized XML (a baseline file is
    tens of MB compressed, hundreds uncompressed); WU16 may pass tighter or looser values."""

    max_input_bytes: int = 512 * MIB
    max_decompressed_bytes: int = 2 * GIB
    max_decompression_ratio: int = 200
    ratio_grace_bytes: int = 1 * MIB
    max_archive_members: int = 10_000
    max_output_bytes: int = 256 * MIB
    cpu_seconds: int = 600
    wall_seconds: int = 900
    memory_bytes: int = 1 * GIB
    max_processes: int = 64
    tmpfs_bytes: int = 64 * MIB

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{f.name} must be a positive integer, got {value!r}")

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown limit(s): {sorted(unknown)}")
        return cls(**data)  # type: ignore[arg-type]


class LimitExceeded(Exception):
    """A size or decompression limit was exceeded. ``reason`` becomes the quarantine reason."""

    reason: QuarantineReason = QuarantineReason.PARSER_ERROR

    def __init__(
        self,
        message: str,
        *,
        observed: Mapping[str, Scalar] | None = None,
    ) -> None:
        super().__init__(message)
        self.observed: dict[str, Scalar] = dict(observed or {})


class InputTooLarge(LimitExceeded):
    reason = QuarantineReason.SIZE_LIMIT


class DecompressionLimitExceeded(LimitExceeded):
    reason = QuarantineReason.DECOMPRESSION_LIMIT


class _Budget:
    """Decompressed bytes charged by every stream of one ``ParserInput``."""

    def __init__(self, limits: SandboxLimits) -> None:
        self.limits = limits
        self.total_out = 0

    def charge(self, n: int) -> None:
        self.total_out += n
        if self.total_out > self.limits.max_decompressed_bytes:
            raise DecompressionLimitExceeded(
                f"decompressed size over max_decompressed_bytes="
                f"{self.limits.max_decompressed_bytes}",
                observed={"decompressed_bytes": self.total_out},
            )


class _CountingReader:
    """Wraps a binary file and counts the compressed bytes taken from it."""

    def __init__(self, raw: IO[bytes]) -> None:
        self._raw = raw
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        data = self._raw.read(size)
        self.count += len(data)
        return data


class _LimitedRaw(io.RawIOBase):
    """Raw stream over a decompressor that enforces the budget and the ratio on every read."""

    def __init__(
        self,
        source: IO[bytes],
        budget: _Budget,
        compressed_bytes: Callable[[], int] | None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._source = source
        self._budget = budget
        self._compressed_bytes = compressed_bytes
        self._on_close = on_close
        self._out = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray | memoryview) -> int:  # type: ignore[override]
        want = min(len(buffer), READ_CHUNK)
        if want == 0:
            return 0
        data = self._source.read(want)
        if not data:
            return 0
        n = len(data)
        self._out += n
        self._budget.charge(n)
        self._check_ratio()
        buffer[:n] = data
        return n

    def _check_ratio(self) -> None:
        limits = self._budget.limits
        if self._compressed_bytes is None or self._out <= limits.ratio_grace_bytes:
            return
        compressed = max(self._compressed_bytes(), 1)
        if self._out > limits.max_decompression_ratio * compressed:
            raise DecompressionLimitExceeded(
                f"decompression ratio over max_decompression_ratio="
                f"{limits.max_decompression_ratio}",
                observed={
                    "decompressed_bytes": self._out,
                    "compressed_bytes": compressed,
                    "ratio": self._out // compressed,
                },
            )

    def close(self) -> None:
        if not self.closed:
            try:
                self._source.close()
                if self._on_close is not None:
                    self._on_close()
            finally:
                super().close()


def sniff(path: Path) -> InputKind:
    """Classify by magic bytes (never by file name)."""
    with path.open("rb") as fh:
        head = fh.read(4)
    if head.startswith(GZIP_MAGIC):
        return "gzip"
    if head in ZIP_MAGICS:
        return "zip"
    return "plain"


class ParserInput:
    """The input of a sandboxed parser: a file plus bounded, streaming decompression.

    ``open()`` gives the (decompressed) content of a plain or gzip file; for a zip archive use
    ``members()`` and ``open_member()``. Every stream is limited, so a parser that reads
    through this object cannot be driven past the decompression limits. ``path`` is the raw file.
    """

    def __init__(self, path: Path, limits: SandboxLimits) -> None:
        size = path.stat().st_size
        if size > limits.max_input_bytes:
            raise InputTooLarge(
                f"input over max_input_bytes={limits.max_input_bytes}",
                observed={"input_bytes": size},
            )
        self.path = path
        self.limits = limits
        self.size = size
        self.kind: InputKind = sniff(path)
        self._budget = _Budget(limits)
        self._zip: zipfile.ZipFile | None = None
        self._open: list[io.BufferedReader] = []

    # -- context management -----------------------------------------------------------------

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        for stream in self._open:
            stream.close()
        self._open.clear()
        if self._zip is not None:
            self._zip.close()
            self._zip = None

    @property
    def decompressed_bytes(self) -> int:
        """Bytes produced by decompression so far, across all streams."""
        return self._budget.total_out

    # -- plain and gzip ----------------------------------------------------------------------

    # traces: AC-2.5.3
    def open(self) -> io.BufferedReader:
        """Binary stream of the content of a plain or gzip file."""
        if self.kind == "zip":
            raise ValueError("zip archive: use members() and open_member()")
        if self.kind == "plain":
            stream = self.path.open("rb")
            return self._track(stream)
        raw = self.path.open("rb")
        counting = _CountingReader(raw)
        gz = gzip.GzipFile(fileobj=counting, mode="rb")  # type: ignore[call-overload]
        limited = _LimitedRaw(gz, self._budget, lambda: counting.count, raw.close)
        return self._track(io.BufferedReader(limited, buffer_size=READ_CHUNK))

    # -- zip ---------------------------------------------------------------------------------

    def _archive(self) -> zipfile.ZipFile:
        if self.kind != "zip":
            raise ValueError("not a zip archive")
        if self._zip is None:
            zf = zipfile.ZipFile(self.path)
            try:
                self._precheck(zf)
            except LimitExceeded:
                zf.close()
                raise
            self._zip = zf
        return self._zip

    def _precheck(self, zf: zipfile.ZipFile) -> None:
        limits = self.limits
        infos = zf.infolist()
        if len(infos) > limits.max_archive_members:
            raise DecompressionLimitExceeded(
                f"archive member count over max_archive_members={limits.max_archive_members}",
                observed={"archive_members": len(infos)},
            )
        declared = sum(i.file_size for i in infos)
        if declared > limits.max_decompressed_bytes:
            raise DecompressionLimitExceeded(
                f"declared uncompressed size over max_decompressed_bytes="
                f"{limits.max_decompressed_bytes}",
                observed={"decompressed_bytes": declared},
            )
        for info in infos:
            packed = max(info.compress_size, 1)
            if (
                info.file_size > limits.ratio_grace_bytes
                and info.file_size > limits.max_decompression_ratio * packed
            ):
                raise DecompressionLimitExceeded(
                    f"declared ratio of a member over max_decompression_ratio="
                    f"{limits.max_decompression_ratio}",
                    observed={
                        "decompressed_bytes": info.file_size,
                        "compressed_bytes": packed,
                        "ratio": info.file_size // packed,
                    },
                )

    # traces: AC-2.5.3
    def members(self) -> list[str]:
        """Names of the file members of a zip archive (directories left out)."""
        return [i.filename for i in self._archive().infolist() if not i.is_dir()]

    # traces: AC-2.5.3
    def open_member(self, name: str) -> io.BufferedReader:
        """Bounded binary stream of one zip member. Nothing is extracted to disk."""
        zf = self._archive()
        try:
            info = zf.getinfo(name)
        except KeyError:
            raise ValueError(f"no such archive member: {name!r}") from None
        member = zf.open(info)
        packed = max(info.compress_size, 1)
        limited = _LimitedRaw(member, self._budget, lambda: packed)
        return self._track(io.BufferedReader(limited, buffer_size=READ_CHUNK))

    # -- nested layers (see the module docstring) -------------------------------------------

    # traces: AC-2.5.3
    def limited(
        self,
        stream: IO[bytes],
        *,
        compressed_bytes: Callable[[], int] | None = None,
    ) -> io.BufferedReader:
        """Bounded view of a binary stream that yields decompressed data.

        Every read is capped at 64 KiB and charged to this input's shared budget. If
        ``compressed_bytes`` (a callable returning the compressed bytes consumed so far) is
        given, the compression-ratio limit applies as well. Closing the view closes ``stream``.
        """
        raw = _LimitedRaw(stream, self._budget, compressed_bytes)
        return self._track(io.BufferedReader(raw, buffer_size=READ_CHUNK))

    # traces: AC-2.5.3
    def gunzip(self, stream: IO[bytes]) -> io.BufferedReader:
        """Bounded decompression of a gzip layer nested inside another stream or member."""
        counting = _CountingReader(stream)
        gz = gzip.GzipFile(fileobj=counting, mode="rb")  # type: ignore[call-overload]
        return self.limited(gz, compressed_bytes=lambda: counting.count)

    # traces: AC-2.5.3
    def tar_members(self) -> Iterator[tuple[str, int, IO[bytes]]]:
        """Stream the regular files of a plain or gzip ``tar`` input as ``(name, size, stream)``.

        Nothing is extracted to disk. Refused with ``DecompressionLimitExceeded``: more than
        ``max_archive_members`` entries, or declared sizes adding up past
        ``max_decompressed_bytes``. Refused with ``ValueError``: a member name that is absolute,
        has a ``..`` segment or contains a NUL (names are labels here, never paths, but a parser
        that later joins one to a directory must not be handed such a name). Links, devices and
        directories are skipped. Each member stream must be read (or abandoned) before asking
        for the next member; its bytes are already charged by the outer stream.
        """
        if self.kind == "zip":
            raise ValueError("zip archive: use members() and open_member()")
        outer = self.open()
        count = 0
        declared = 0
        try:
            with tarfile.open(fileobj=outer, mode="r|") as tar:
                for info in tar:
                    count += 1
                    if count > self.limits.max_archive_members:
                        raise DecompressionLimitExceeded(
                            f"archive member count over max_archive_members="
                            f"{self.limits.max_archive_members}",
                            observed={"archive_members": count},
                        )
                    if not info.isfile():
                        continue
                    declared += info.size
                    if declared > self.limits.max_decompressed_bytes:
                        raise DecompressionLimitExceeded(
                            f"declared uncompressed size over max_decompressed_bytes="
                            f"{self.limits.max_decompressed_bytes}",
                            observed={"decompressed_bytes": declared},
                        )
                    name = info.name
                    if (
                        not name
                        or "\x00" in name
                        or name.startswith("/")
                        or ".." in name.split("/")
                    ):
                        raise ValueError(f"unsafe archive member name: {name[:80]!r}")
                    member = tar.extractfile(info)
                    if member is not None:
                        yield name, info.size, member
        finally:
            outer.close()

    def _track(self, stream: io.BufferedReader) -> io.BufferedReader:
        self._open.append(stream)
        return stream

"""Deterministic hostile and well-formed files for the sandbox tests (not committed as binaries)."""

from __future__ import annotations

import gzip
import io
import zipfile
from pathlib import Path

FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def write_gzip(path: Path, data: bytes) -> Path:
    """Gzip with a fixed mtime and level, so the bytes are the same on every run."""
    with (
        path.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=9) as gz,
    ):
        gz.write(data)
    return path


def gzip_bomb(path: Path, size: int) -> Path:
    """A few KB of gzip that expands to ``size`` zero bytes (ratio about 1000)."""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz:
        block = bytes(1024 * 1024)
        remaining = size
        while remaining > 0:
            gz.write(block[: min(len(block), remaining)])
            remaining -= len(block)
    path.write_bytes(buf.getvalue())
    return path


def write_zip(path: Path, members: dict[str, bytes], *, deflate: bool = True) -> Path:
    kind = zipfile.ZIP_DEFLATED if deflate else zipfile.ZIP_STORED
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, FIXED_ZIP_TIME)
            info.compress_type = kind
            zf.writestr(info, data, compresslevel=9 if deflate else None)
    return path


def zip_bomb(path: Path, size: int, members: int = 1) -> Path:
    """Zip whose ``members`` deflated members are ``size`` zero bytes each."""
    return write_zip(
        path, {f"m{i}.bin": bytes(size) for i in range(members)}, deflate=True
    )


def oversize_file(path: Path, size: int) -> Path:
    """A plain file of ``size`` bytes (sparse where the file system allows)."""
    with path.open("wb") as fh:
        fh.truncate(size)
    return path

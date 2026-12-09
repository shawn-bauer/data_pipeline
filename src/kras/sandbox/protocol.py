"""Wire format between the sandbox harness (host) and the guest entry point (container).

The guest writes exactly one frame to the container's stdout:

    b"KRASSBX1\\n" + <JSON header, one line> + b"\\n" + <output bytes, to end of stream>

Header ``status`` is ``ok`` (with ``output_bytes`` and ``output_sha256``), ``quarantine`` (with
``reason``, ``message``, ``observed``) or ``config_error`` (the parser could not be loaded:
an operator problem, not an input problem). The parser's own prints go to stderr: the guest
moves the real stdout aside before the parser runs.

``ok`` and ``quarantine`` headers also carry ``input_sha256``: the SHA-256 the guest computed
over ``/sandbox/input`` before running the parser. The host compares it with its own digest
of the file it mounted and refuses the result on a mismatch (the file changed between the
host's hash and the container's read, or the wrong file was mounted).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

MAGIC = b"KRASSBX1\n"
PARSER_REF = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*"
)
HEADER_SLACK = 64 * 1024  # room for the header line on top of the output cap


class FrameError(ValueError):
    """The container's stdout is not a valid frame."""


def frame_prefix(header: dict[str, Any]) -> bytes:
    """Marker plus header line: everything of a frame that comes before the output bytes."""
    line = json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return MAGIC + line.encode("ascii") + b"\n"


def encode_frame(header: dict[str, Any], payload: bytes = b"") -> bytes:
    return frame_prefix(header) + payload


def write_frame(stream: BinaryIO, header: dict[str, Any], payload: bytes) -> None:
    """Write a frame without building ``prefix + payload`` first: the output can be hundreds of
    MiB, and the container's memory limit is counted against every copy of it."""
    stream.write(frame_prefix(header))
    if payload:
        stream.write(payload)


def decode_frame(data: bytes | bytearray) -> tuple[dict[str, Any], memoryview]:
    """Split a frame. The payload is a view into ``data`` (no copy of the output bytes); the
    caller makes the one copy it needs, with ``bytes(payload)``."""
    if not data.startswith(MAGIC):
        raise FrameError("missing frame marker")
    start = len(MAGIC)
    end = data.find(b"\n", start, start + HEADER_SLACK)
    if end < 0:
        raise FrameError("unterminated frame header")
    try:
        header = json.loads(data[start:end])  # the header slice only: small
    except ValueError as exc:
        raise FrameError("frame header is not JSON") from exc
    except (
        RecursionError
    ) as exc:  # a deeply nested header (the slice is up to 64 KiB of "[")
        raise FrameError("frame header is nested too deeply") from exc
    if not isinstance(header, dict) or not isinstance(header.get("status"), str):
        raise FrameError("frame header has no status")
    return header, memoryview(data)[end + 1 :]


def validate_parser_ref(ref: str) -> str:
    """``package.module:function``; anything else is refused before it reaches a command line."""
    if not PARSER_REF.fullmatch(ref):
        raise ValueError(
            f"parser must look like 'package.module:function', got {ref!r}"
        )
    return ref


def load_parser(ref: str) -> Callable[..., bytes]:
    """Import the parser callable named by ``ref``. Raises ImportError or AttributeError."""
    module_name, _, attr = validate_parser_ref(ref).partition(":")
    target = getattr(importlib.import_module(module_name), attr)
    if not callable(target):
        raise AttributeError(f"{ref} is not callable")
    return target  # type: ignore[no-any-return]


def sha256_hex(data: bytes | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 of a file, streamed (the input can be hundreds of MiB)."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()

"""Canonical form and hash of an OncoTree ``tumorTypes`` release (WU23, AC-0.7.2, AC-0.7.3).

The OncoTree API returns the nodes of one release in varying order, so the raw sha256 of two
downloads of the same release differs. The identity of a release is therefore its date plus the
sha256 of the canonical form: nodes sorted by ``code``, keys sorted, compact UTF-8 JSON.

This module is the sandbox entry point for that hash (``canonical_digest``) and the one place
that decides what a well-formed node list is (``parse_nodes``). It runs inside the parser
container, so it imports only the standard library and ``kras.sandbox.limits``. It must not import
``kras.connectors.fetch`` or ``urllib.request`` (the guest has no use for download code); the
subprocess import test in ``tests/unit/connectors/test_oncotree_canonical.py`` pins that.

``TUMOR_TYPES_CAP`` lives here so that the loader can use it without importing the download
module. ``kras.connectors.oncotree`` re-exports it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, NoReturn

from kras.sandbox.limits import ParserInput

# Hard cap of the streamed tumorTypes download (the API sends no Content-Length and no md5).
# The real release is about 239 KB.
TUMOR_TYPES_CAP = 5 * 1024 * 1024


def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``object_pairs_hook`` that refuses a repeated key at any depth."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate object key {key!r}")
        out[key] = value
    return out


def refuse_constant(name: str) -> NoReturn:
    """``parse_constant`` hook that refuses ``NaN`` and ``Infinity``."""
    raise ValueError(f"JSON constant {name} is not allowed")


def parse_nodes(raw: bytes) -> list[dict[str, Any]]:
    """Decode a ``tumorTypes`` body to its node list, strictly.

    Raises ``ValueError`` for bad UTF-8, invalid JSON, a duplicate object key at any depth,
    ``NaN``/``Infinity``, a top level that is not a list, an entry that is not an object, a
    ``code`` that is not a string, or a duplicate ``code``. Deep nesting raises
    ``RecursionError``, which the sandbox quarantines like any parser error.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"not valid UTF-8: {exc}") from exc
    doc = json.loads(
        text,
        object_pairs_hook=no_duplicate_keys,
        parse_constant=refuse_constant,
    )
    if not isinstance(doc, list):
        raise ValueError("tumorTypes body is not a JSON list")
    seen: set[str] = set()
    for node in doc:
        if not isinstance(node, dict):
            raise ValueError("tumorTypes entry is not an object")
        code = node.get("code")
        if not isinstance(code, str):
            raise ValueError("tumorTypes entry has no string code")
        if code in seen:
            raise ValueError(f"duplicate code {code!r}")
        seen.add(code)
    return doc


def canonical_bytes_of(raw: bytes) -> bytes:
    """Nodes sorted by ``code``, keys sorted, compact JSON, UTF-8 without ASCII escaping."""
    nodes = sorted(parse_nodes(raw), key=lambda n: n["code"])
    return json.dumps(
        nodes, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def canonical_sha256(raw: bytes) -> str:
    """Hex sha256 of ``canonical_bytes_of(raw)``: the release identity with its date."""
    return hashlib.sha256(canonical_bytes_of(raw)).hexdigest()


# traces: AC-0.7.2
def canonical_digest(inp: ParserInput) -> bytes:
    """Sandbox parser: the canonical sha256 of the input, as ASCII hex.

    Reads the content only through ``inp.open()``; the file name and path carry no information
    (in the container the input is always ``/sandbox/input``).
    """
    if inp.kind != "plain":
        raise ValueError("expected a plain JSON file, not an archive")
    with inp.open() as fh:
        raw = fh.read()
    return canonical_sha256(raw).encode("ascii")

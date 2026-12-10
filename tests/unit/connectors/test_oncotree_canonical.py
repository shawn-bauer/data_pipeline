"""Canonical form and hash of an OncoTree release (WU23): identity under reordering, strict
refusals, and the import property of the sandbox entry point."""

from __future__ import annotations

import gzip
import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kras.connectors.oncotree_canonical import (
    canonical_bytes_of,
    canonical_digest,
    canonical_sha256,
    parse_nodes,
)
from kras.sandbox.limits import ParserInput, SandboxLimits
from tests.support.terminology_files import (
    ONCOTREE_DIGEST as KNOWN_DIGEST,
)
from tests.support.terminology_files import (
    ONCOTREE_FILE,
    ONCOTREE_FIXTURES,
)

RAW = (ONCOTREE_FIXTURES / ONCOTREE_FILE).read_bytes()


def test_known_answer_digest_of_the_fixture() -> None:
    # traces: AC-0.7.2
    expected = hashlib.sha256(
        json.dumps(
            sorted(json.loads(RAW), key=lambda n: n["code"]),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    assert canonical_sha256(RAW) == expected == KNOWN_DIGEST


def test_digest_is_stable_under_node_and_key_reordering() -> None:
    # traces: AC-0.7.2
    nodes: list[dict[str, Any]] = json.loads(RAW)
    rng = random.Random(7)
    for _ in range(5):
        rng.shuffle(nodes)
        shuffled = [dict(rng.sample(sorted(n.items()), len(n))) for n in nodes]
        raw = json.dumps(shuffled, indent=1).encode()
        assert raw != RAW
        assert canonical_sha256(raw) == KNOWN_DIGEST
        assert canonical_bytes_of(raw) == canonical_bytes_of(RAW)


def test_digest_changes_with_content() -> None:
    # traces: AC-0.7.2
    nodes = json.loads(RAW)
    nodes[0]["name"] += "!"
    assert canonical_sha256(json.dumps(nodes).encode()) != KNOWN_DIGEST
    assert canonical_sha256(json.dumps(nodes[1:]).encode()) != KNOWN_DIGEST


def test_non_ascii_is_kept_unescaped() -> None:
    # traces: AC-0.7.2
    raw = '[{"code": "A", "name": "é"}]'.encode()
    assert canonical_bytes_of(raw) == '[{"code":"A","name":"é"}]'.encode()


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        (b'[{"code": "A"}, {"code": "A"}]', "duplicate code"),
        (b'[{"code": "A", "code": "B"}]', "duplicate object key"),
        (b'[{"code": "A", "x": {"k": 1, "k": 2}}]', "duplicate object key"),
        (b'{"code": "A", "code": "B"}', "duplicate object key"),
        (b'[{"code": "A", "x": NaN}]', "NaN"),
        (b'[{"code": "A", "x": Infinity}]', "Infinity"),
        (b'{"code": "A"}', "not a JSON list"),
        (b"[1]", "not an object"),
        (b"[[]]", "not an object"),
        (b'[{"name": "x"}]', "no string code"),
        (b'[{"code": 7}]', "no string code"),
        (b'[{"code": "A", "name": "\xff"}]', "UTF-8"),
        (b"[{", "Expecting"),
        (b"", "Expecting"),
    ],
)
def test_malformed_input_is_refused(raw: bytes, why: str) -> None:
    # traces: AC-0.7.2, AC-0.7.3
    with pytest.raises(ValueError, match=why):
        parse_nodes(raw)
    with pytest.raises(ValueError, match=why):
        canonical_sha256(raw)


def test_a_nesting_bomb_raises_recursion_error_for_the_sandbox_to_quarantine() -> None:
    # traces: AC-0.7.3
    raw = b'[{"code": "A", "x": ' + b"[" * 100_000 + b"]" * 100_000 + b"}]"
    with pytest.raises(RecursionError):
        parse_nodes(raw)


def _inp(path: Path) -> ParserInput:
    return ParserInput(path, SandboxLimits())


def test_canonical_digest_is_ascii_hex_and_ignores_the_file_name(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    for name in ("input", "anything.json", "oncotree_tumor_types_1999-01-01.json"):
        path = tmp_path / name
        path.write_bytes(RAW)
        with _inp(path) as inp:
            assert canonical_digest(inp) == KNOWN_DIGEST.encode("ascii")


def test_canonical_digest_refuses_an_archive(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    path = tmp_path / "input"
    path.write_bytes(gzip.compress(RAW))
    with _inp(path) as inp, pytest.raises(ValueError, match="plain"):
        canonical_digest(inp)


def _imports(module: str) -> set[str]:
    """Modules loaded by importing ``module`` in a fresh isolated interpreter."""
    code = f"import sys, json, {module}\nprint(json.dumps(sorted(sys.modules)))"
    out = subprocess.run(
        [sys.executable, "-I", "-c", code],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return set(json.loads(out))


@pytest.mark.parametrize(
    "module", ["kras.connectors.oncotree_canonical", "kras.terminology.loader"]
)
def test_the_sandbox_entry_points_do_not_import_download_code(module: str) -> None:
    # traces: AC-0.7.2
    loaded = _imports(module)
    assert "kras.connectors.fetch" not in loaded
    assert "urllib.request" not in loaded
    assert module in loaded

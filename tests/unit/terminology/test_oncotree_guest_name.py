"""In the container the sandbox input is always named ``input`` (``/sandbox/input``), so nothing
may depend on the file name inside the guest (WU23, design finding 1). ``LocalSandbox`` hides that
rename, so these tests call ``run_guest`` on a file that is really named ``input``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kras.sandbox.guest import run_guest
from kras.sandbox.limits import SandboxLimits
from tests.support.terminology_files import (
    ONCOTREE_DIGEST as KNOWN_DIGEST,
)
from tests.support.terminology_files import (
    ONCOTREE_FILE,
    ONCOTREE_FIXTURES,
)

DIGEST = "kras.connectors.oncotree_canonical:canonical_digest"
PARSER = "kras.terminology.loader:parse_oncotree_tumor_types"


@pytest.fixture
def guest_input(tmp_path: Path) -> Path:
    folder = tmp_path / "mount"
    folder.mkdir()
    path = folder / "input"
    path.write_bytes((ONCOTREE_FIXTURES / ONCOTREE_FILE).read_bytes())
    return path


def test_the_canonical_digest_runs_on_a_file_named_input(guest_input: Path) -> None:
    # traces: AC-0.7.2
    header, output = run_guest(DIGEST, guest_input, SandboxLimits())
    assert header["status"] == "ok", header
    assert output == KNOWN_DIGEST.encode("ascii")


def test_the_parser_runs_on_a_file_named_input_and_its_header_has_no_version(
    guest_input: Path,
) -> None:
    # traces: AC-0.7.3
    header, output = run_guest(PARSER, guest_input, SandboxLimits())
    assert header["status"] == "ok", header
    first = json.loads(output.split(b"\n", 1)[0])
    assert set(first) == {"type", "canonical_sha256"}
    assert first == {"type": "header", "canonical_sha256": KNOWN_DIGEST}


def test_a_malformed_input_quarantines_in_the_guest(tmp_path: Path) -> None:
    # traces: AC-0.7.3
    path = tmp_path / "input"
    path.write_bytes(b'[{"code": "A", "code": "B"}]')
    for ref in (DIGEST, PARSER):
        header, _ = run_guest(ref, path, SandboxLimits())
        assert header["status"] == "quarantine"
        assert "duplicate" in header["message"]


def test_a_nesting_bomb_quarantines_instead_of_crashing_the_guest(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.3
    path = tmp_path / "input"
    path.write_bytes(b'[{"code": "A", "x": ' + b"[" * 100_000 + b"]" * 100_000 + b"}]")
    for ref in (DIGEST, PARSER):
        header, _ = run_guest(ref, path, SandboxLimits())
        assert header["status"] == "quarantine"
        assert "RecursionError" in header["message"]

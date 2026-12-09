"""In-sandbox runner logic and the result frame, exercised in-process (AC-2.5.1, AC-2.5.3)."""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO, cast

import pytest

from kras.sandbox.guest import run_guest
from kras.sandbox.limits import SandboxLimits
from kras.sandbox.protocol import (
    HEADER_SLACK,
    MAGIC,
    FrameError,
    decode_frame,
    encode_frame,
    load_parser,
    sha256_hex,
    validate_parser_ref,
    write_frame,
)
from tests.support.sandbox_fixtures import gzip_bomb, oversize_file, write_gzip
from tests.unit.sandbox.conftest import FIXTURES

MIB = 1024 * 1024
SMALL = SandboxLimits(
    max_input_bytes=8 * MIB,
    max_decompressed_bytes=2 * MIB,
    max_decompression_ratio=50,
    ratio_grace_bytes=64 * 1024,
    max_output_bytes=1 * MIB,
)


def _quarantined(header: dict[str, object], reason: str) -> None:
    assert header["status"] == "quarantine"
    assert header["reason"] == reason


# traces: AC-2.5.3
def test_frame_round_trip_and_binary_payload() -> None:
    payload = bytes(range(256)) + b"\n\n"
    header, body = decode_frame(encode_frame({"status": "ok", "n": 1}, payload))
    assert header == {"status": "ok", "n": 1}
    assert body == payload


# traces: AC-2.5.3
def test_decoded_payload_is_a_view_not_a_copy() -> None:
    payload = b"q" * 100_000
    frame = encode_frame({"status": "ok"}, payload)
    _, body = decode_frame(frame)
    assert isinstance(body, memoryview)
    assert body.obj is frame  # shares the frame's buffer: no copy of the (large) output
    assert bytes(body) == payload


# traces: AC-2.5.3
def test_write_frame_writes_the_payload_object_itself_not_a_concatenation() -> None:
    payload = b"z" * 1000
    writes: list[object] = []

    class Recorder(io.RawIOBase):
        def writable(self) -> bool:
            return True

        def write(self, b: bytes) -> int:  # type: ignore[override]
            writes.append(b)
            return len(b)

    write_frame(cast(BinaryIO, Recorder()), {"status": "ok"}, payload)
    assert writes[-1] is payload  # not copied into MAGIC + header + payload
    joined = b"".join(w for w in writes)  # type: ignore[misc]
    assert joined == encode_frame({"status": "ok"}, payload)
    assert joined.startswith(MAGIC)


# traces: AC-2.5.3
@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"junk",
        b"KRASSBX1\n",
        b"KRASSBX1\nnot json\n",
        b"KRASSBX1\n[]\n",
        b"KRASSBX1\n{}\n",
    ],
)
def test_bad_frames_are_rejected(data: bytes) -> None:
    with pytest.raises(FrameError):
        decode_frame(data)


# traces: AC-2.5.3
def test_marker_must_be_at_the_very_start_of_the_frame() -> None:
    # Mutant P1: a marker found later in the data does not make a frame.
    with pytest.raises(FrameError, match="marker"):
        decode_frame(b'XXXXXXXXX{"status":"ok"}\n')
    with pytest.raises(FrameError, match="marker"):
        decode_frame(b"X" + MAGIC + b'{"status":"ok"}\n')


# traces: AC-2.5.3
def test_header_newline_beyond_the_slack_is_unterminated() -> None:
    # Mutant P2: the header line must end within HEADER_SLACK bytes.
    data = MAGIC + b"x" * HEADER_SLACK + b"\n"
    with pytest.raises(FrameError, match="unterminated"):
        decode_frame(data)
    # a newline as the last byte inside the slack is accepted as a terminator
    inside = MAGIC + b'{"status":"ok"}' + b" " * (HEADER_SLACK - 16) + b"\n"
    assert decode_frame(inside)[0] == {"status": "ok"}


# traces: AC-2.5.3
@pytest.mark.parametrize(
    "ref",
    ["a:b; rm -rf /", "a b:c", ":f", "m:", "m.:f", "../x:f", "m:f:g", "m:f\n", ""],
)
def test_parser_reference_must_be_module_colon_function(ref: str) -> None:
    with pytest.raises(ValueError, match=r"package\.module:function"):
        validate_parser_ref(ref)


# traces: AC-2.5.3
def test_valid_parser_reference_is_accepted_and_loadable() -> None:
    assert validate_parser_ref("pkg.mod_1:fn_2") == "pkg.mod_1:fn_2"
    assert load_parser("os.path:join") is not None


# traces: AC-2.5.3
def test_ok_result_carries_output_hash_and_decompressed_count(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = write_gzip(tmp_path / "a.gz", b"hello world")
    header, out = run_guest(f"{sandbox_parsers}:echo", path, SMALL)
    assert out == b"hello world"
    assert header["status"] == "ok"
    assert header["output_sha256"] == sha256_hex(out)
    assert header["output_bytes"] == 11
    assert header["observed"] == {"decompressed_bytes": 11}


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "name",
    [
        "xxe_file.xml",
        "billion_laughs.xml",
        "quadratic_blowup.xml",
        "doctype_public_no_subset.xml",
    ],
)
def test_xml_with_a_dtd_is_quarantined_as_xml_dtd_refused(
    name: str, sandbox_parsers: str
) -> None:
    header, out = run_guest(f"{sandbox_parsers}:xml_titles", FIXTURES / name, SMALL)
    _quarantined(header, "XML_DTD_REFUSED")
    assert out == b""
    assert "DOCTYPE" in str(header["message"])


# traces: AC-2.5.1
def test_well_formed_xml_parses_through_the_safe_parser(sandbox_parsers: str) -> None:
    header, out = run_guest(
        f"{sandbox_parsers}:xml_titles", FIXTURES / "article_ok.xml", SMALL
    )
    assert header["status"] == "ok"
    assert out.decode().splitlines() == ["KRAS G12C & sotorasib in vitro", "Second"]


# traces: AC-2.5.3
def test_malformed_xml_is_parser_error(tmp_path: Path, sandbox_parsers: str) -> None:
    path = tmp_path / "bad.xml"
    path.write_bytes(b"<a><b></a>")
    header, _ = run_guest(f"{sandbox_parsers}:xml_titles", path, SMALL)
    _quarantined(header, "PARSER_ERROR")
    assert "XmlMalformed" in str(header["message"])


# traces: AC-2.5.3
def test_oversize_input_is_quarantined_as_size_limit(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = oversize_file(tmp_path / "big", 8 * MIB + 1)
    header, _ = run_guest(f"{sandbox_parsers}:echo", path, SMALL)
    _quarantined(header, "SIZE_LIMIT")
    assert header["observed"] == {"input_bytes": 8 * MIB + 1}


# traces: AC-2.5.3
def test_gzip_bomb_is_quarantined_as_decompression_limit(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = gzip_bomb(tmp_path / "bomb.gz", 64 * MIB)
    header, out = run_guest(f"{sandbox_parsers}:echo", path, SMALL)
    _quarantined(header, "DECOMPRESSION_LIMIT")
    assert out == b""
    observed = header["observed"]
    assert isinstance(observed, dict)
    assert observed["decompressed_bytes"] > 0


# traces: AC-2.5.3
def test_parser_exception_is_quarantined_with_its_type(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, _ = run_guest(f"{sandbox_parsers}:raises", path, SMALL)
    _quarantined(header, "PARSER_ERROR")
    assert header["message"] == "ValueError: boom"


# traces: AC-2.5.3
def test_non_bytes_result_is_a_parser_error(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, _ = run_guest(f"{sandbox_parsers}:not_bytes", path, SMALL)
    _quarantined(header, "PARSER_ERROR")
    assert "must return bytes" in str(header["message"])


# traces: AC-2.5.3
def test_output_over_the_limit_is_quarantined(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, _ = run_guest(f"{sandbox_parsers}:big_output", path, SMALL)
    _quarantined(header, "OUTPUT_LIMIT")
    assert header["observed"] == {"output_bytes": 2 * MIB}


# traces: AC-2.5.3
def test_output_exactly_at_the_limit_is_accepted(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"y" * MIB)
    header, out = run_guest(f"{sandbox_parsers}:echo", path, SMALL)
    assert header["status"] == "ok"
    assert len(out) == MIB


# traces: AC-2.5.3
def test_memory_error_in_the_parser_maps_to_memory_limit(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, out = run_guest(f"{sandbox_parsers}:memory_error", path, SMALL)
    _quarantined(header, "MEMORY_LIMIT")
    assert out == b""


# traces: AC-2.5.3
def test_unreadable_input_is_a_config_error_not_a_quarantine(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    # /sandbox/input missing or not readable by the sandbox user is an operator problem.
    header, out = run_guest(f"{sandbox_parsers}:echo", tmp_path / "missing", SMALL)
    assert header["status"] == "config_error"
    assert "cannot read input" in str(header["message"])
    assert out == b""
    header, _ = run_guest(f"{sandbox_parsers}:echo", tmp_path, SMALL)  # a directory
    assert header["status"] == "config_error"


# traces: AC-2.5.3
def test_a_parser_that_fails_to_open_the_input_later_is_still_a_quarantine(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    # Only the up-front open of the input is an operator error; what the parser does with
    # the data afterwards (here: an OSError of its own) is the input's or the parser's fault.
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, _ = run_guest(f"{sandbox_parsers}:os_error", path, SMALL)
    _quarantined(header, "PARSER_ERROR")


def _guest_main(*argv: str) -> tuple[dict[str, object], int]:
    """Run the real entry point in a child process (it re-points stdout, so not in-process)."""
    done = subprocess.run(
        [sys.executable, "-m", "kras.sandbox.guest", *argv],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    header, _ = decode_frame(done.stdout)
    return header, done.returncode


# traces: AC-2.5.3
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(
            ["--parser", "p.m:f", "--limits-json", '{"bogus_limit": 1}'],
            id="unknown-limit-stale-image",
        ),
        pytest.param(["--parser", "p.m:f", "--limits-json", "not json"], id="bad-json"),
        pytest.param(
            ["--parser", "p.m:f", "--limits-json", '{"cpu_seconds": 0}'], id="bad-value"
        ),
        pytest.param(["--parser", "p.m:f", "--limits-json", "[1]"], id="not-object"),
        pytest.param(["--parser", "bad ref", "--limits-json", "{}"], id="bad-ref"),
        pytest.param(["--limits-json", "{}"], id="no-parser"),
    ],
)
def test_bad_arguments_or_limits_produce_a_config_error_frame(argv: list[str]) -> None:
    header, code = _guest_main(*argv)
    assert header["status"] == "config_error"
    # the frame is the contract; the host maps it to SandboxConfigError
    assert code == 0


# traces: AC-2.5.3
@pytest.mark.parametrize(
    "ref", ["no_such_module_xyz:f", "sbx_parsers:no_such_function"]
)
def test_unloadable_parser_is_a_config_error_not_a_quarantine(
    ref: str, tmp_path: Path, sandbox_parsers: str
) -> None:
    del sandbox_parsers
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, _ = run_guest(ref, path, SMALL)
    assert header["status"] == "config_error"
    assert ref in str(header["message"])


# traces: AC-2.5.3
def test_parser_reference_to_a_non_callable_is_a_config_error_not_a_quarantine(
    tmp_path: Path,
) -> None:
    # Mutant P8: operator errors never quarantine. os.sep is a str, not a callable.
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, out = run_guest("os:sep", path, SMALL)
    assert header["status"] == "config_error"
    assert "not callable" in str(header["message"])
    assert out == b""


# The broken-module fixtures are stored with a non-.py suffix (so ruff, mypy and pytest never
# see them) and copied to a temporary ``.py`` module at test time.
_BROKEN = {
    "sbx_raises_at_import": ("raises_at_import.py.txt", "RuntimeError"),
    "sbx_syntax_error": ("syntax_error.py.txt", "SyntaxError"),
}


# traces: AC-2.5.3
@pytest.mark.parametrize("module", sorted(_BROKEN))
def test_parser_module_that_breaks_at_import_is_a_config_error_not_a_quarantine(
    module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, error = _BROKEN[module]
    code = tmp_path / "code"
    code.mkdir()
    (code / f"{module}.py").write_bytes((FIXTURES / "parsers" / source).read_bytes())
    monkeypatch.syspath_prepend(str(code))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    path = tmp_path / "x"
    path.write_bytes(b"x")
    header, out = run_guest(f"{module}:parse", path, SMALL)
    assert header["status"] == "config_error"
    assert error in str(header["message"])
    assert out == b""
    sys.modules.pop(module, None)

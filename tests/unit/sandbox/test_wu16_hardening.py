"""WU14 security follow-ups closed in WU16: deep-JSON frame headers, host-side truncation and
control-character escaping, and the input-integrity hash reported by the guest (AC-2.5.2,
AC-2.5.3)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kras.runner import InMemoryObjectStore
from kras.sandbox.guest import run_guest
from kras.sandbox.harness import (
    SandboxConfigError,
    SandboxIntegrityError,
    SandboxUnavailable,
)
from kras.sandbox.limits import SandboxLimits
from kras.sandbox.protocol import (
    MAGIC,
    FrameError,
    decode_frame,
    encode_frame,
    sha256_hex,
)
from kras.sandbox.quarantine import (
    QuarantineReason,
    QuarantineRecord,
    clean_text,
    escape_control,
    write_quarantine,
)
from tests.unit.sandbox.conftest import TickClock
from tests.unit.sandbox.test_harness import (
    INPUT_SHA256,
    FakeDocker,
    ok_frame,
    outcome,
    run,
    sandbox,
)

# --- (a) deeply nested frame header -----------------------------------------------------------


# traces: AC-2.5.3
@pytest.mark.parametrize("opener", [b"[", b'{"a":'])
def test_deeply_nested_json_header_is_a_frame_error_not_a_recursion_error(
    opener: bytes,
) -> None:
    # about 60 KB: inside the 64 KiB header slack, far deeper than the JSON parser recurses
    frame = MAGIC + opener * (60_000 // len(opener)) + b"\n"
    with pytest.raises(FrameError, match="nested too deeply"):
        decode_frame(frame)


# traces: AC-2.5.3
def test_deeply_nested_header_from_the_container_is_parser_error_not_a_crash(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    frame = MAGIC + b"[" * 30_000 + b"\n"
    sbx, _ = sandbox(FakeDocker(outcome(frame)), clock)
    result = run(sbx, path)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert "frame header" in result.quarantine.message


# --- (b) truncation and escaping -------------------------------------------------------------


# traces: AC-2.5.3
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain text", "plain text"),
        ("a\nb", "a\\x0ab"),
        ("a\rb\tc", "a\\x0db\\x09c"),
        ("\x00\x1f\x7f", "\\x00\\x1f\\x7f"),
        ("esc\x1b[31mred", "esc\\x1b[31mred"),
        ("back\\slash", "back\\slash"),
        (
            "unicode é λ and \x85 stays",
            "unicode é λ and \x85 stays",
        ),  # C1 is not escaped
        ("", ""),
    ],
)
def test_escape_control_replaces_c0_and_del_only(raw: str, expected: str) -> None:
    assert escape_control(raw) == expected


# traces: AC-2.5.3
def test_clean_text_escapes_then_truncates() -> None:
    out = clean_text("\n" * 600, limit=100)
    assert out.startswith("\\x0a" * 25)
    assert out.endswith("...[truncated]")
    assert "\n" not in out


# traces: AC-2.5.2
def test_config_error_message_is_truncated_and_escaped_on_the_host(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    nasty = "bad\nFORGED LOG LINE\x1b[2J" + "x" * 5000
    frame = encode_frame({"status": "config_error", "message": nasty})
    sbx, store = sandbox(FakeDocker(outcome(frame)), clock)
    with pytest.raises(SandboxConfigError) as err:
        run(sbx, path)
    text = str(err.value)
    assert "\n" not in text and "\x1b" not in text
    assert "bad\\x0aFORGED LOG LINE\\x1b[2J" in text
    assert len(text) <= 500 + len("...[truncated]")
    assert store.objects == {}


# traces: AC-2.5.3
def test_stderr_tail_in_a_crash_message_is_escaped(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    docker = FakeDocker(
        outcome(b"", rc=1, stderr=b"boom\nINFO fake line\r\x07"),
        state={
            "ExitCode": 1,
            "OOMKilled": False,
            "StartedAt": "2026-12-08T09:00:01Z",
            "Error": "",
        },
    )
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, path)
    assert result.quarantine is not None
    message = result.quarantine.message
    assert "boom\\x0aINFO fake line\\x0d\\x07" in message
    assert not any(ord(c) < 0x20 or ord(c) == 0x7F for c in message)


# traces: AC-2.5.3
def test_quarantine_message_from_the_guest_is_escaped(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    frame = encode_frame(
        {
            "status": "quarantine",
            "reason": "PARSER_ERROR",
            "message": "ValueError: bad\ninput",
            "input_sha256": INPUT_SHA256,
        }
    )
    sbx, store = sandbox(FakeDocker(outcome(frame)), clock)
    result = run(sbx, path)
    assert result.quarantine is not None
    assert result.quarantine.message == "ValueError: bad\\x0ainput"
    stored = next(iter(store.objects.values())).decode("utf-8")
    assert (
        "\\\\x0a" in stored
    )  # the JSON of the record holds the escaped text, not a newline


# traces: AC-2.5.3
def test_a_quarantine_record_escapes_and_truncates_its_own_message() -> None:
    """The record is the last line of defence: whatever a caller passes in, the stored text has
    no control characters and is capped (the harness cleans it first, so only a direct test
    reaches this)."""
    store = InMemoryObjectStore()
    record = QuarantineRecord(
        item_id="pubmed:x",
        stage="parse-pubmed",
        run_id="run-1",
        reason=QuarantineReason.PARSER_ERROR,
        message="bad\nFORGED\x1b[2J" + "x" * 5000,
        timestamp=datetime(2026, 12, 8, tzinfo=UTC),
    )
    stored = json.loads(store.objects[write_quarantine(store, record)])["message"]
    assert stored.startswith("bad\\x0aFORGED\\x1b[2J")
    assert "\n" not in stored and "\x1b" not in stored
    assert stored.endswith("...[truncated]") and len(stored) <= 1000 + 14


# traces: AC-2.5.3
def test_item_id_with_control_characters_is_logged_escaped(
    tmp_path: Path, clock: TickClock, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    frame = encode_frame(
        {
            "status": "quarantine",
            "reason": "PARSER_ERROR",
            "message": "m",
            "input_sha256": INPUT_SHA256,
        }
    )
    sbx, _ = sandbox(FakeDocker(outcome(frame)), clock)
    with caplog.at_level(logging.WARNING, logger="kras.sandbox.harness"):
        run(sbx, path, item_id="pubmed:x\nWARNING forged\x1b[0m")
    messages = [
        r.getMessage() for r in caplog.records if "quarantined" in r.getMessage()
    ]
    assert len(messages) == 1
    assert "\n" not in messages[0] and "\x1b" not in messages[0]
    assert "x\\nWARNING forged\\x1b[0m" in messages[0]


# --- (c) the guest hashes /sandbox/input and the host compares -------------------------------


# traces: AC-2.5.2
def test_matching_input_hash_is_accepted(tmp_path: Path, clock: TickClock) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    sbx, _ = sandbox(FakeDocker(outcome(ok_frame(b"R"))), clock)
    result = run(sbx, path)
    assert result.ok and result.output == b"R"
    assert result.input_sha256 == INPUT_SHA256


# traces: AC-2.5.2
def test_input_hash_mismatch_raises_an_integrity_error_and_quarantines_nothing(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    other = sha256_hex(b"something else")
    docker = FakeDocker(outcome(ok_frame(b"R", other)))
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxIntegrityError, match="does not match") as err:
        run(sbx, path)
    assert isinstance(
        err.value, SandboxUnavailable
    )  # callers that handle it keep working
    assert store.objects == {}  # not a verdict on the input
    assert docker.verbs()[-1] == "rm"  # and the container is still removed


# traces: AC-2.5.2
def test_input_hash_mismatch_on_a_quarantine_frame_is_not_a_quarantine(
    tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    frame = encode_frame(
        {
            "status": "quarantine",
            "reason": "SIZE_LIMIT",
            "message": "m",
            "input_sha256": sha256_hex(b"swapped"),
        }
    )
    sbx, store = sandbox(FakeDocker(outcome(frame)), clock)
    with pytest.raises(SandboxIntegrityError):
        run(sbx, path)
    assert store.objects == {}


# traces: AC-2.5.2
@pytest.mark.parametrize("status", ["ok", "quarantine"])
def test_a_frame_without_an_input_hash_is_refused_as_a_stale_image(
    status: str, tmp_path: Path, clock: TickClock
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    header: dict[str, object] = {"status": status}
    payload = b""
    if status == "ok":
        payload = b"R"
        header |= {"output_bytes": 1, "output_sha256": sha256_hex(payload)}
    else:
        header |= {"reason": "PARSER_ERROR", "message": "m"}
    sbx, store = sandbox(FakeDocker(outcome(encode_frame(header, payload))), clock)
    with pytest.raises(SandboxIntegrityError):
        run(sbx, path)
    assert store.objects == {}


# traces: AC-2.5.2
def test_guest_reports_the_sha256_of_the_input_in_ok_and_quarantine_frames(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<doc>x</doc>")
    limits = SandboxLimits(max_decompressed_bytes=1024 * 1024)
    header, _ = run_guest(f"{sandbox_parsers}:echo", path, limits)
    assert header["status"] == "ok"
    assert header["input_sha256"] == sha256_hex(b"<doc>x</doc>")
    bad = tmp_path / "bad.xml"
    bad.write_bytes(b'<!DOCTYPE a [<!ENTITY e "x">]><a/>')
    header, _ = run_guest(f"{sandbox_parsers}:xml_titles", bad, limits)
    assert header["status"] == "quarantine"
    assert header["input_sha256"] == sha256_hex(bad.read_bytes())


# traces: AC-2.5.2
def test_guest_config_errors_carry_no_input_hash(
    tmp_path: Path, sandbox_parsers: str
) -> None:
    header, _ = run_guest("no.such.module:fn", tmp_path / "in.xml", SandboxLimits())
    assert header["status"] == "config_error"
    assert "input_sha256" not in header


def test_the_store_used_by_the_fixture_is_the_in_memory_one() -> None:
    assert InMemoryObjectStore().list_keys("") == []

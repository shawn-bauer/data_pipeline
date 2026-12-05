"""FileAuditSink (AC-0.2.2, AC-1.1.4 durable file sink): lock-held writes, one write per line."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from kras.config.file_sink import DurableAuditSink, FileAuditSink
from kras.config.state_files import LockNotHeld
from tests.fakes.audit import FakeWorld
from tests.fakes.state import (
    FileWorld,
    event_line,
    file_world,
    make_state_dir,
    sample_event,
)

pytestmark = pytest.mark.unit

EXPECTED_LINE = (
    b'{"action":"role_config_change","claimed_vcs_author":"Alice Example",'
    b'"decision":"allow","details":{"idempotency_key":"key-1","new_value":"{}",'
    b'"new_version":"sha256:b","old_version":null},"resource":"config:roles",'
    b'"timestamp":"2026-11-29T12:00:00+00:00","user":"svc-kras"}\n'
)


@pytest.fixture
def world(state: Path, project: Path) -> FileWorld:
    return file_world(state, project)


def test_emit_appends_canonical_json_plus_newline(world: FileWorld) -> None:
    # traces: AC-0.2.2, AC-1.1.4
    with world.store.lock():
        world.sink.emit(sample_event())
    assert world.layout.audit_path.read_bytes() == EXPECTED_LINE == event_line()


def test_events_accumulate_in_order(world: FileWorld) -> None:
    # traces: AC-1.1.4
    with world.store.lock():
        world.sink.emit(sample_event("config:a"))
        world.sink.emit(sample_event("config:b"))
    lines = world.layout.audit_path.read_bytes().splitlines()
    assert [json.loads(x)["resource"] for x in lines] == ["config:a", "config:b"]


def test_each_event_is_one_write_call_then_fsync(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.2.2
    real_write, real_fsync = os.write, os.fsync
    calls: list[tuple[str, int, bytes | None]] = []

    def spy_write(fd: int, data: bytes) -> int:
        calls.append(("write", fd, data))
        return real_write(fd, data)

    def spy_fsync(fd: int) -> None:
        calls.append(("fsync", fd, None))
        real_fsync(fd)

    with world.store.lock():
        monkeypatch.setattr(os, "write", spy_write)
        monkeypatch.setattr(os, "fsync", spy_fsync)
        world.sink.emit(sample_event())
        monkeypatch.undo()
    writes = [c for c in calls if c[0] == "write"]
    assert [w[2] for w in writes] == [EXPECTED_LINE]
    assert calls[-1] == ("fsync", writes[0][1], None)


def test_emit_refused_without_the_lock_and_file_unchanged(world: FileWorld) -> None:
    # traces: AC-0.2.2
    with pytest.raises(LockNotHeld) as exc:
        world.sink.emit(sample_event())
    assert str(exc.value) == "emit requires the activation lock to be held"
    assert not world.layout.audit_path.exists()

    with world.store.lock():
        world.sink.emit(sample_event())
    before = world.layout.audit_path.read_bytes()
    with pytest.raises(LockNotHeld):
        world.sink.emit(sample_event("config:other"))
    assert world.layout.audit_path.read_bytes() == before


def test_repair_refused_without_the_lock_and_file_unchanged(world: FileWorld) -> None:
    # traces: AC-0.2.2
    torn = EXPECTED_LINE + b'{"user":"sv'
    world.layout.audit_path.write_bytes(torn)
    world.layout.audit_path.chmod(0o600)
    with pytest.raises(LockNotHeld) as exc:
        world.sink.repair_tail()
    assert str(exc.value) == "repair_tail requires the activation lock to be held"
    assert world.layout.audit_path.read_bytes() == torn
    assert list(world.layout.audit_dir.glob("*.torn-*")) == []


def test_the_lock_check_is_per_lock_object_not_a_global_flag(
    world: FileWorld, tmp_path: Path, project: Path
) -> None:
    # traces: AC-0.2.2 (holding some other store's lock does not allow writes)
    other = file_world(make_state_dir(tmp_path, "other"), project)
    with other.store.lock(), pytest.raises(LockNotHeld):
        world.sink.emit(sample_event())
    assert not world.layout.audit_path.exists()


@pytest.mark.parametrize(
    "user",
    ['svc\nFORGED {"resource":"x"}', "cr\rlf", "nul\x00", "ünï ✓", "\u2028x"],
)
def test_control_characters_in_any_field_cannot_forge_a_line(
    user: str, world: FileWorld
) -> None:
    # traces: AC-0.2.2
    with world.store.lock():
        world.sink.emit(sample_event(user=user, claimed_vcs_author=user))
    data = world.layout.audit_path.read_bytes()
    assert data.count(b"\n") == 1 and data.endswith(b"\n")
    record = json.loads(data)
    assert record["user"] == user and record["claimed_vcs_author"] == user


def test_a_malformed_event_is_refused_and_nothing_is_written(world: FileWorld) -> None:
    # traces: AC-1.1.4
    bad = sample_event(details={"new_version": "v", "old_version": None})
    with world.store.lock(), pytest.raises(ValueError, match="idempotency_key"):
        world.sink.emit(bad)
    assert not world.layout.audit_path.exists()


def test_a_write_failure_propagates(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4 (fail closed: an unaudited change is never activated)
    def boom(fd: int, data: bytes) -> int:
        raise OSError(errno.ENOSPC, "no space")

    with world.store.lock():
        monkeypatch.setattr(os, "write", boom)
        with pytest.raises(OSError, match="no space"):
            world.sink.emit(sample_event())
        monkeypatch.undo()


def test_a_short_write_raises_and_the_torn_tail_is_repaired_next_start(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4, AC-0.2.1
    real_write = os.write

    def short(fd: int, data: bytes) -> int:
        return real_write(fd, data[:20])

    with world.store.lock():
        world.sink.emit(sample_event("config:a"))
        monkeypatch.setattr(os, "write", short)
        with pytest.raises(OSError, match="short write"):
            world.sink.emit(sample_event("config:b"))
        monkeypatch.undo()
    with world.store.lock():
        world.sink.repair_tail()
    (copy,) = world.layout.audit_dir.glob("config-events.jsonl.torn-*")
    assert len(copy.read_bytes()) == 20
    assert world.layout.audit_path.read_bytes().count(b"\n") == 1


def test_the_sink_is_a_durable_sink_and_the_fake_is_not(world: FileWorld) -> None:
    # traces: AC-1.1.4
    assert type(world.sink) is FileAuditSink
    assert isinstance(world.sink, DurableAuditSink)
    assert not isinstance(FakeWorld().sink, DurableAuditSink)

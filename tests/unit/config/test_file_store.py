"""FileActivationStore (AC-0.1.3, AC-0.2.2 for the store): lock, append, round trip."""

from __future__ import annotations

import fcntl
import os
from datetime import datetime
from pathlib import Path

import pytest

from kras.config.canonical import canonical_json
from kras.config.file_store import activation_to_record
from kras.config.state_files import LockNotHeld
from tests.fakes.config_dirs import FIXED_NOW
from tests.fakes.state import (
    FileWorld,
    file_world,
    sample_activation,
    store_line,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(state: Path, project: Path) -> FileWorld:
    return file_world(state, project)


def test_absent_store_reads_as_none_and_is_not_created(world: FileWorld) -> None:
    # traces: AC-0.1.3
    with world.store.lock():
        assert world.store.last_activated() is None
    assert not world.layout.store_path.exists()


def test_empty_store_reads_as_none(world: FileWorld) -> None:
    # traces: AC-0.1.3
    world.layout.store_path.write_bytes(b"")
    world.layout.store_path.chmod(0o600)
    with world.store.lock():
        assert world.store.last_activated() is None


def test_record_round_trips_every_field(world: FileWorld) -> None:
    # traces: AC-0.1.3
    activation = sample_activation()
    with world.store.lock():
        world.store.record(activation)
        got = world.store.last_activated()
    assert got is not None
    assert got.config_version == activation.config_version
    assert dict(got.section_versions) == dict(activation.section_versions)
    assert dict(got.audit_versions) == {
        "config:roles": "sha256:" + "c" * 64,
        "config:gone": None,
    }
    assert dict(got.explained_by) == dict(activation.explained_by)
    assert got.identity == "svc-kras"
    assert got.timestamp == FIXED_NOW
    assert got.timestamp.utcoffset() == FIXED_NOW.utcoffset()


def test_last_record_wins(world: FileWorld) -> None:
    # traces: AC-0.1.3
    with world.store.lock():
        world.store.record(sample_activation(config_version="sha256:one"))
        world.store.record(sample_activation(config_version="sha256:two"))
        last = world.store.last_activated()
    assert last is not None and last.config_version == "sha256:two"
    assert len(world.layout.store_path.read_bytes().splitlines()) == 2


def test_the_line_is_canonical_json_plus_newline_exactly(world: FileWorld) -> None:
    # traces: AC-0.1.3
    activation = sample_activation()
    with world.store.lock():
        world.store.record(activation)
    expected = canonical_json(activation_to_record(activation)).encode() + b"\n"
    assert world.layout.store_path.read_bytes() == expected == store_line(activation)
    assert expected == (
        b'{"audit_versions":{"config:gone":null,"config:roles":"sha256:'
        + b"c" * 64
        + b'"},"config_version":"sha256:'
        + b"a" * 64
        + b'","explained_by":{"config:roles":"sha256:'
        + b"d" * 64
        + b'"},"identity":"svc-kras","section_versions":{"access":"sha256:'
        + b"b" * 64
        + b'"},"timestamp":"2026-11-29T12:00:00+00:00"}\n'
    )


def test_one_write_per_line_on_an_append_fd_then_fsync(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3
    real_open, real_write, real_fsync = os.open, os.write, os.fsync
    events: list[tuple[str, int, bytes | int]] = []
    flags_for_store: list[int] = []

    def spy_open(path: str | os.PathLike[str], flags: int, *a: int, **k: int) -> int:
        fd = real_open(path, flags, *a, **k)
        if Path(path) == world.layout.store_path:
            flags_for_store.append(flags)
        return fd

    def spy_write(fd: int, data: bytes) -> int:
        events.append(("write", fd, data))
        return real_write(fd, data)

    def spy_fsync(fd: int) -> None:
        events.append(("fsync", fd, 0))
        real_fsync(fd)

    activation = sample_activation()
    with world.store.lock():
        monkeypatch.setattr(os, "open", spy_open)
        monkeypatch.setattr(os, "write", spy_write)
        monkeypatch.setattr(os, "fsync", spy_fsync)
        world.store.record(activation)
        monkeypatch.undo()
    writes = [e for e in events if e[0] == "write"]
    assert len(writes) == 1
    assert writes[0][2] == store_line(activation)
    assert events[-2][0] == "write" and events[-1] == ("fsync", writes[0][1], 0)
    assert len(flags_for_store) >= 1
    assert all(f & os.O_APPEND for f in flags_for_store)
    assert all(f & os.O_NOFOLLOW for f in flags_for_store)


def test_record_and_last_activated_require_the_lock(world: FileWorld) -> None:
    # traces: AC-0.1.3
    with pytest.raises(LockNotHeld, match="record requires the activation lock"):
        world.store.record(sample_activation())
    with pytest.raises(LockNotHeld, match="last_activated requires"):
        world.store.last_activated()
    assert not world.layout.store_path.exists()


def test_the_lock_is_not_reentrant(world: FileWorld) -> None:
    # traces: AC-0.1.3
    with world.store.lock():
        with pytest.raises(LockNotHeld, match="not re-entrant"):
            with world.store.lock():
                pass
        assert world.store.activation_lock.held()
    assert not world.store.activation_lock.held()


def test_the_lock_is_a_real_exclusive_flock_released_on_exit(
    world: FileWorld,
) -> None:
    # traces: AC-0.1.3
    def try_lock() -> bool:
        fd = os.open(world.layout.lock_path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)

    with world.store.lock():
        assert try_lock() is False
    assert try_lock() is True
    with pytest.raises(RuntimeError, match="boom"):
        with world.store.lock():
            raise RuntimeError("boom")
    assert not world.store.activation_lock.held()
    assert try_lock() is True


def test_an_invalid_record_is_rejected_before_anything_is_written(
    world: FileWorld,
) -> None:
    # traces: AC-0.1.3
    with world.store.lock(), pytest.raises(ValueError, match="UTC offset"):
        world.store.record(sample_activation(timestamp=datetime(2026, 1, 1)))
    assert not world.layout.store_path.exists()


@pytest.mark.parametrize(
    "identity", ["svc\nINJECTED", "a\r\nb", "tab\there", "nul\x00x", "ünï-cødé ✓", ""]
)
def test_awkward_identities_stay_on_one_line_and_round_trip(
    identity: str, world: FileWorld
) -> None:
    # traces: AC-0.1.3 (identity may hold control characters; every field is JSON-encoded)
    with world.store.lock():
        world.store.record(sample_activation(identity=identity))
        got = world.store.last_activated()
    assert got is not None and got.identity == identity
    assert world.layout.store_path.read_bytes().count(b"\n") == 1


def test_a_lone_surrogate_identity_fails_closed_and_writes_nothing(
    world: FileWorld,
) -> None:
    # traces: AC-0.1.3
    with world.store.lock(), pytest.raises(UnicodeEncodeError):
        world.store.record(sample_activation(identity="bad\ud800"))
    assert not world.layout.store_path.exists()

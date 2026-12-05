"""File-backed AuditLogReader (AC-0.1.3, AC-0.4.2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.config.types import AuditedVersion, StoreCorrupt
from tests.fakes.state import FileWorld, event_line, file_world, sample_event

pytestmark = pytest.mark.unit


@pytest.fixture
def world(state: Path, project: Path) -> FileWorld:
    return file_world(state, project)


def details(
    version: str | None, key: str, reason: str | None = None
) -> dict[str, object]:
    d: dict[str, object] = {
        "old_version": None,
        "new_version": version,
        "new_value": None,
        "idempotency_key": key,
    }
    if reason is not None:
        d["reason"] = reason
    return d


def test_an_absent_file_knows_nothing(world: FileWorld) -> None:
    # traces: AC-0.1.3
    assert world.reader.last_audited("config:roles") is None
    assert world.reader.known_resources() == set()


def test_last_audited_is_the_latest_event_of_that_resource(world: FileWorld) -> None:
    # traces: AC-0.1.3
    with world.store.lock():
        world.sink.emit(sample_event("config:a", details=details("v1", "k1")))
        world.sink.emit(sample_event("config:b", details=details("w1", "k2")))
        world.sink.emit(
            sample_event(
                "config:a", details=details("v2", "k3", "activation_store_missing")
            )
        )
    assert world.reader.last_audited("config:a") == AuditedVersion(
        "v2", "k3", "activation_store_missing"
    )
    assert world.reader.last_audited("config:b") == AuditedVersion("w1", "k2", None)
    assert world.reader.last_audited("config:zzz") is None


def test_a_removal_event_reads_as_a_tombstone(world: FileWorld) -> None:
    # traces: AC-0.4.1
    with world.store.lock():
        world.sink.emit(sample_event("config:a", details=details("v1", "k1")))
        world.sink.emit(sample_event("config:a", details=details(None, "k2")))
    assert world.reader.last_audited("config:a") == AuditedVersion(None, "k2", None)


def test_known_resources_lists_every_resource_with_an_event(world: FileWorld) -> None:
    # traces: AC-0.4.2
    with world.store.lock():
        world.sink.emit(sample_event("config:a"))
        world.sink.emit(sample_event("config:b"))
        world.sink.emit(sample_event("config:a"))
    assert world.reader.known_resources() == {"config:a", "config:b"}


def test_a_corrupt_line_fails_closed_and_the_file_is_unchanged(
    world: FileWorld,
) -> None:
    # traces: AC-0.1.3
    data = event_line() + b"garbage\n"
    world.layout.audit_path.write_bytes(data)
    world.layout.audit_path.chmod(0o600)
    with pytest.raises(StoreCorrupt, match=r"config-events\.jsonl line 2 is invalid"):
        world.reader.known_resources()
    with pytest.raises(StoreCorrupt):
        world.reader.last_audited("config:roles")
    assert world.layout.audit_path.read_bytes() == data


def test_the_reader_never_repairs_a_torn_tail(world: FileWorld) -> None:
    # traces: AC-0.1.3 (repair is the sink's job, under the lock)
    data = event_line() + b'{"half'
    world.layout.audit_path.write_bytes(data)
    world.layout.audit_path.chmod(0o600)
    with pytest.raises(StoreCorrupt, match="ends without a newline"):
        world.reader.known_resources()
    assert world.layout.audit_path.read_bytes() == data
    assert list(world.layout.audit_dir.glob("*.torn-*")) == []

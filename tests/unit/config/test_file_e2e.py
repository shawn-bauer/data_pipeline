"""End to end against a real temp state dir, plus D-5 tests 3, 4 and 7 on real files.

AC-0.1.3, AC-0.6.1, AC-1.1.4. Production factory, real flock, real files; only the
write failures are injected (``os.write`` is the filesystem boundary) and the clock is the
real one, so timestamps are checked for shape, not value.
"""

from __future__ import annotations

import errno
import os
import pwd
from datetime import datetime
from pathlib import Path

import pytest

from kras.config import schema
from kras.config.runtime import Runtime, build_production_runtime
from kras.config.types import ActivationError, InitializationRefused
from tests.fakes.config_dirs import edit
from tests.fakes.state import (
    ROLES_NEW,
    ROLES_OLD,
    audit_lines,
    file_world,
    load_files,
    prepare,
    store_records,
)

pytestmark = pytest.mark.unit

N_RESOURCES = len(schema.audit_resources())
IDENTITY = pwd.getpwuid(os.geteuid()).pw_name


def start(state: Path, project: Path, *, initialize: bool = False) -> Runtime:
    return build_production_runtime(
        state, project, initialize=initialize, allow_dirty=True
    )


def fail_writes_containing(
    monkeypatch: pytest.MonkeyPatch, marker: bytes
) -> list[bytes]:
    """Make ``os.write`` fail for the data containing ``marker``; return the failed data."""
    real = os.write
    failed: list[bytes] = []

    def write(fd: int, data: bytes) -> int:
        if marker in data:
            failed.append(data)
            raise OSError(errno.EIO, "injected write failure")
        return real(fd, data)

    monkeypatch.setattr(os, "write", write)
    return failed


def test_first_activation_no_change_restart_and_a_roles_change(
    state: Path, project: Path
) -> None:
    # traces: AC-0.1.3, AC-0.6.1, AC-1.1.4
    layout = prepare(state, project)

    first = start(state, project, initialize=True)
    assert first.identity == IDENTITY
    events = audit_lines(layout)
    assert len(events) == N_RESOURCES
    assert {e["resource"] for e in events} == set(schema.audit_resources())
    assert all(e["user"] == IDENTITY and e["decision"] == "allow" for e in events)
    assert all(e["details"]["old_version"] is None for e in events)
    assert all(
        datetime.fromisoformat(e["timestamp"]).utcoffset() is not None for e in events
    )
    assert len(store_records(layout)) == 1

    # restart with no change and no --initialize: zero events, no new record, bytes equal
    audit_before = layout.audit_path.read_bytes()
    store_before = layout.store_path.read_bytes()
    second = start(state, project)
    assert second.config.version == first.config.version
    assert layout.audit_path.read_bytes() == audit_before
    assert layout.store_path.read_bytes() == store_before

    # roles change: exactly one event, one more record
    edit(project, "access.toml", ROLES_OLD, ROLES_NEW)
    third = start(state, project)
    assert third.config.version != first.config.version
    events = audit_lines(layout)
    assert len(events) == N_RESOURCES + 1
    (change,) = [e for e in events[N_RESOURCES:]]
    assert change["resource"] == "config:roles"
    assert change["action"] == "role_config_change"
    assert (
        change["details"]["old_version"] == first.config.audit_versions["config:roles"]
    )
    assert (
        change["details"]["new_version"] == third.config.audit_versions["config:roles"]
    )
    assert "reason" not in change["details"]
    records = store_records(layout)
    assert len(records) == 2
    assert records[-1]["config_version"] == third.config.version
    assert records[-1]["identity"] == IDENTITY
    assert (
        records[-1]["explained_by"]["config:roles"]
        == change["details"]["idempotency_key"]
    )
    # and the new state is stable
    start(state, project)
    assert len(audit_lines(layout)) == N_RESOURCES + 1
    assert len(store_records(layout)) == 2


def test_a_fresh_state_dir_is_refused_without_initialize_and_stays_empty(
    state: Path, project: Path
) -> None:
    # traces: AC-0.6.1
    layout = prepare(state, project)
    with pytest.raises(InitializationRefused):
        start(state, project)
    assert not layout.audit_path.exists()
    assert not layout.store_path.exists()
    # initialize is honoured afterwards
    start(state, project, initialize=True)
    assert len(audit_lines(layout)) == N_RESOURCES


def test_d5_test3_sink_failure_leaves_the_store_byte_identical(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4 (D-5 test 3)
    layout = prepare(state, project)
    start(state, project, initialize=True)
    store_before = layout.store_path.read_bytes()
    audit_before = layout.audit_path.read_bytes()
    edit(project, "access.toml", ROLES_OLD, ROLES_NEW)

    failed = fail_writes_containing(monkeypatch, b'"decision"')
    with pytest.raises(ActivationError, match="audit sink emit"):
        start(state, project)
    monkeypatch.undo()

    assert len(failed) == 1
    assert layout.store_path.read_bytes() == store_before
    assert layout.audit_path.read_bytes() == audit_before


def test_d5_test4_record_failure_then_restart_reemits_the_same_key(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4 (D-5 test 4)
    layout = prepare(state, project)
    start(state, project, initialize=True)
    store_before = layout.store_path.read_bytes()
    edit(project, "access.toml", ROLES_OLD, ROLES_NEW)

    failed = fail_writes_containing(monkeypatch, b'"explained_by"')
    with pytest.raises(ActivationError, match="activation store record failed"):
        start(state, project)
    monkeypatch.undo()
    assert len(failed) == 1
    assert layout.store_path.read_bytes() == store_before
    assert len(audit_lines(layout)) == N_RESOURCES + 1  # emitted, not recorded

    start(state, project)  # restart
    events = audit_lines(layout)
    assert len(events) == N_RESOURCES + 2
    first_try, retry = events[-2], events[-1]
    assert first_try["resource"] == retry["resource"] == "config:roles"
    assert first_try["details"] == retry["details"]  # same idempotency key and values
    assert len(store_records(layout)) == 2
    start(state, project)  # now stable
    assert len(audit_lines(layout)) == N_RESOURCES + 2


def test_d5_test7_a_deleted_store_takes_the_store_missing_path_on_real_files(
    state: Path, project: Path
) -> None:
    # traces: AC-0.1.3
    layout = prepare(state, project)
    start(state, project, initialize=True)
    genesis_keys = {e["details"]["idempotency_key"] for e in audit_lines(layout)}
    layout.store_path.unlink()

    start(state, project)  # no --initialize needed: the audit log knows every resource

    events = audit_lines(layout)
    assert len(events) == 2 * N_RESOURCES
    new = events[N_RESOURCES:]
    assert all(e["details"]["reason"] == "activation_store_missing" for e in new)
    assert all(e["details"]["old_version"] == e["details"]["new_version"] for e in new)
    assert not genesis_keys & {e["details"]["idempotency_key"] for e in new}
    assert len(store_records(layout)) == 1
    start(state, project)
    assert len(audit_lines(layout)) == 2 * N_RESOURCES


def test_a_removed_audit_log_with_an_intact_store_restarts_silently(
    state: Path, project: Path
) -> None:
    # traces: AC-0.6.1
    # Phase 0 limitation pinned (runbook "Recovering from StoreCorrupt"): the store alone
    # decides "initialized", so moving the audit log aside starts a new, empty history with
    # no event and no --initialize. Tamper resistance arrives with WU8's append-only log.
    layout = prepare(state, project)
    start(state, project, initialize=True)
    store_before = layout.store_path.read_bytes()
    layout.audit_path.rename(layout.audit_path.with_name("config-events.jsonl.moved"))

    start(state, project)  # succeeds without initialize

    assert not layout.audit_path.exists()  # nothing was emitted
    assert layout.store_path.read_bytes() == store_before  # nothing was recorded
    # a later change is audited from the empty history: one event, then stable
    edit(project, "access.toml", ROLES_OLD, ROLES_NEW)
    start(state, project)
    assert [e["resource"] for e in audit_lines(layout)] == ["config:roles"]


def test_file_world_matches_the_factory_for_the_same_inputs(
    state: Path, project: Path
) -> None:
    # traces: AC-0.1.3 (the injected-clock path writes the same shape of data)
    world = file_world(state, project)
    loaded = load_files(world, project)
    (record,) = store_records(world.layout)
    assert record["config_version"] == loaded.version
    assert record["identity"] == "svc-kras"
    assert record["timestamp"] == "2026-11-29T12:00:00+00:00"
    assert {e["timestamp"] for e in audit_lines(world.layout)} == {
        "2026-11-29T12:00:00+00:00"
    }

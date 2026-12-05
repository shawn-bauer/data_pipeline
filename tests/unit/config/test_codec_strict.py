"""Strict codecs of both state files (AC-0.1.3 store, AC-0.2.2 sink, AC-0.3.1 committed lines).

Every malformed committed line is StoreCorrupt with the file byte-identical (fail closed);
the writers never emit a line their own reader would reject.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from kras.config import file_sink, file_store
from kras.config.canonical import canonical_json
from kras.config.file_sink import event_to_record
from kras.config.file_store import activation_to_record
from kras.config.types import StoreCorrupt
from tests.fakes.state import (
    FileWorld,
    file_world,
    sample_activation,
    sample_event,
)

pytestmark = pytest.mark.unit

Record = dict[str, Any]
Mutate = Callable[[Record], None]


def _clear(record: Record) -> None:
    record.clear()


def _drop(key: str) -> Mutate:
    return lambda r: r.pop(key)


def _set(key: str, value: Any) -> Mutate:
    return lambda r: r.__setitem__(key, value)


def _detail(key: str, value: Any) -> Mutate:
    return lambda r: r["details"].__setitem__(key, value)


def _drop_detail(key: str) -> Mutate:
    return lambda r: r["details"].pop(key)


STORE_CASES: list[tuple[str, Mutate]] = [
    ("extra-key", _set("extra", "x")),
    ("empty-object", _clear),
    ("missing-config_version", _drop("config_version")),
    ("config_version-int", _set("config_version", 5)),
    ("config_version-null", _set("config_version", None)),
    ("identity-int", _set("identity", 5)),
    ("identity-null", _set("identity", None)),
    ("section_versions-null-value", _set("section_versions", {"a": None})),
    ("section_versions-list", _set("section_versions", ["a"])),
    ("section_versions-int-value", _set("section_versions", {"a": 1})),
    ("audit_versions-int-value", _set("audit_versions", {"a": 1})),
    ("audit_versions-list", _set("audit_versions", ["a"])),
    ("explained_by-null-value", _set("explained_by", {"a": None})),
    ("explained_by-list", _set("explained_by", ["a"])),
    ("timestamp-int", _set("timestamp", 123)),
    ("timestamp-not-a-date", _set("timestamp", "not-a-date")),
    ("timestamp-naive", _set("timestamp", "2026-11-29T12:00:00")),
    ("timestamp-null", _set("timestamp", None)),
]

AUDIT_CASES: list[tuple[str, Mutate]] = [
    ("extra-key", _set("extra", "x")),
    ("empty-object", _clear),
    ("missing-details", _drop("details")),
    ("user-null", _set("user", None)),
    ("user-int", _set("user", 1)),
    ("resource-null", _set("resource", None)),
    ("action-null", _set("action", None)),
    ("claimed_vcs_author-int", _set("claimed_vcs_author", 1)),
    ("decision-maybe", _set("decision", "maybe")),
    ("decision-null", _set("decision", None)),
    ("timestamp-int", _set("timestamp", 123)),
    ("timestamp-not-a-date", _set("timestamp", "not-a-date")),
    ("timestamp-naive", _set("timestamp", "2026-11-29T12:00:00")),
    ("details-list", _set("details", [])),
    ("details-null", _set("details", None)),
    ("details-missing-idempotency_key", _drop_detail("idempotency_key")),
    ("details-idempotency_key-int", _detail("idempotency_key", 5)),
    ("details-new_version-missing", _drop_detail("new_version")),
    ("details-new_version-5", _detail("new_version", 5)),
    ("details-reason-5", _detail("reason", 5)),
]


_STORE_GUARDS = [
    ("extra-key", "not an activation record"),
    ("empty-object", "not an activation record"),
    ("missing-config_version", "not an activation record"),
    ("config_version", "config_version and identity must be strings"),
    ("identity", "config_version and identity must be strings"),
    ("section_versions", "section_versions must map strings to strings"),
    ("audit_versions", "audit_versions must map strings to strings or null"),
    ("explained_by", "explained_by must map strings to strings"),
    ("timestamp-naive", "timestamp must carry a UTC offset"),
    ("timestamp-not-a-date", "Invalid isoformat string"),
    ("timestamp-", "timestamp must be a string"),
]
_AUDIT_GUARDS = [
    ("extra-key", "not an audit event"),
    ("empty-object", "not an audit event"),
    ("missing-details", "not an audit event"),
    ("user-", "user must be a string"),
    ("resource-", "resource must be a string"),
    ("action-", "action must be a string"),
    ("claimed_vcs_author", "claimed_vcs_author must be a string or null"),
    ("decision-", "decision must be allow or deny"),
    ("timestamp-naive", "timestamp must carry a UTC offset"),
    ("timestamp-not-a-date", "Invalid isoformat string"),
    ("timestamp-", "timestamp must be a string"),
    ("details-list", "details must be an object"),
    ("details-null", "details must be an object"),
    ("details-missing-idempotency_key", r"details\.idempotency_key must be a string"),
    ("details-idempotency_key", r"details\.idempotency_key must be a string"),
    ("details-new_version", r"details\.new_version must be a string or null"),
    ("details-reason", r"details\.reason must be a string"),
]


def _guard(table: list[tuple[str, str]], case: str) -> str:
    """The pinned guard message of a writer-refusal case (first matching prefix wins)."""
    return next(text for prefix, text in table if case.startswith(prefix))


def _mutated(base: Record, mutate: Mutate) -> Record:
    record = json.loads(json.dumps(base))
    mutate(record)
    assert isinstance(record, dict)
    return record


def _line(record: Record) -> bytes:
    return json.dumps(record, sort_keys=True).encode() + b"\n"


@pytest.fixture
def world(state: Path, project: Path) -> FileWorld:
    return file_world(state, project)


def _store_base() -> Record:
    return activation_to_record(sample_activation())


def _audit_base() -> Record:
    event = sample_event(
        details={
            "old_version": None,
            "new_version": "sha256:b",
            "new_value": "{}",
            "idempotency_key": "key-1",
            "reason": "because",
        }
    )
    record = json.loads(canonical_json(event_to_record(event)))
    assert isinstance(record, dict)
    return record


def test_the_unmutated_bases_are_accepted() -> None:
    # traces: AC-0.1.3
    file_store.parse_activation(_line(_store_base()).rstrip(b"\n"))
    file_sink.parse_event_line(_line(_audit_base()).rstrip(b"\n"))


# ------------------------------------------------------------- committed bad lines (store)


@pytest.mark.parametrize(
    ("case", "mutate"), STORE_CASES, ids=[c[0] for c in STORE_CASES]
)
@pytest.mark.parametrize("position", ["only", "last"])
def test_a_malformed_store_line_is_store_corrupt_and_the_file_is_untouched(
    case: str, mutate: Mutate, position: str, world: FileWorld
) -> None:
    # traces: AC-0.1.3, AC-0.3.1
    bad = _line(_mutated(_store_base(), mutate))
    good = _line(_store_base())
    data = bad if position == "only" else good + bad
    path = world.layout.store_path
    path.write_bytes(data)
    path.chmod(0o600)
    with world.store.lock(), pytest.raises(StoreCorrupt, match="is invalid"):
        world.store.last_activated()
    assert path.read_bytes() == data
    assert list(path.parent.glob("*.torn-*")) == []


# ------------------------------------------------------------- committed bad lines (audit)


@pytest.mark.parametrize(
    ("case", "mutate"), AUDIT_CASES, ids=[c[0] for c in AUDIT_CASES]
)
@pytest.mark.parametrize("position", ["only", "last"])
def test_a_malformed_event_line_is_store_corrupt_for_repair_and_reader(
    case: str, mutate: Mutate, position: str, world: FileWorld
) -> None:
    # traces: AC-0.1.3, AC-0.3.1
    bad = _line(_mutated(_audit_base(), mutate))
    good = _line(_audit_base())
    data = bad if position == "only" else good + bad
    path = world.layout.audit_path
    path.write_bytes(data)
    path.chmod(0o600)
    with world.store.lock(), pytest.raises(StoreCorrupt, match="is invalid"):
        world.sink.repair_tail()
    with pytest.raises(StoreCorrupt, match="is invalid"):
        world.reader.known_resources()
    with pytest.raises(StoreCorrupt, match="is invalid"):
        world.reader.last_audited("config:roles")
    assert path.read_bytes() == data
    assert list(path.parent.glob("*.torn-*")) == []


# ------------------------------------------------------------------- writers refuse too


@pytest.mark.parametrize(
    ("case", "mutate"), STORE_CASES, ids=[c[0] for c in STORE_CASES]
)
def test_record_refuses_to_write_a_line_the_store_would_reject(
    case: str, mutate: Mutate, world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3, AC-0.2.2
    bad = _mutated(_store_base(), mutate)
    monkeypatch.setattr(file_store, "activation_to_record", lambda _a: bad)
    with (
        world.store.lock(),
        pytest.raises(ValueError, match=_guard(_STORE_GUARDS, case)),
    ):
        world.store.record(sample_activation())
    assert not world.layout.store_path.exists()


@pytest.mark.parametrize(
    ("case", "mutate"), AUDIT_CASES, ids=[c[0] for c in AUDIT_CASES]
)
def test_emit_refuses_to_write_a_line_the_reader_would_reject(
    case: str, mutate: Mutate, world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3, AC-0.2.2
    bad = _mutated(_audit_base(), mutate)
    monkeypatch.setattr(file_sink, "event_to_record", lambda _e: bad)
    with (
        world.store.lock(),
        pytest.raises(ValueError, match=_guard(_AUDIT_GUARDS, case)),
    ):
        world.sink.emit(sample_event())
    assert not world.layout.audit_path.exists()


def test_record_refuses_a_naive_timestamp_through_the_real_codec(
    world: FileWorld,
) -> None:
    # traces: AC-0.1.3
    naive = sample_activation(timestamp=datetime(2026, 11, 29, 12, 0))
    with world.store.lock(), pytest.raises(ValueError, match="UTC offset"):
        world.store.record(naive)
    assert not world.layout.store_path.exists()


def test_emit_refuses_a_naive_timestamp_through_the_real_codec(
    world: FileWorld,
) -> None:
    # traces: AC-0.2.2
    naive = sample_event(timestamp=datetime(2026, 11, 29, 12, 0))
    with world.store.lock(), pytest.raises(ValueError, match="UTC offset"):
        world.sink.emit(naive)
    assert not world.layout.audit_path.exists()

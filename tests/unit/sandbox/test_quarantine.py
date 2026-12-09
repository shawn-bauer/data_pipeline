"""Quarantine records and their storage (AC-2.5.3)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest

from kras.runner import InMemoryObjectStore, ObjectConflict
from kras.sandbox.quarantine import (
    MAX_MESSAGE_CHARS,
    QuarantineReason,
    QuarantineRecord,
    quarantine_key,
    write_quarantine,
)

TS = datetime(2026, 12, 8, 9, 0, 5, tzinfo=UTC)


def record(**kw: object) -> QuarantineRecord:
    base: dict[str, object] = {
        "item_id": "pubmed/baseline/0001",
        "stage": "pubmed",
        "run_id": "run-001",
        "reason": QuarantineReason.DECOMPRESSION_LIMIT,
        "message": "ratio over limit",
        "timestamp": TS,
        "limits": {"max_decompression_ratio": 200},
        "observed": {"ratio": 1000, "elapsed_ms": 12},
        "input_bytes": 4096,
        "input_sha256": "ab" * 32,
    }
    return QuarantineRecord(**{**base, **kw})  # type: ignore[arg-type]


# traces: AC-2.5.3
def test_every_documented_reason_exists_with_its_name_as_value() -> None:
    names = {
        "SIZE_LIMIT",
        "DECOMPRESSION_LIMIT",
        "CPU_LIMIT",
        "MEMORY_LIMIT",
        "TIME_LIMIT",
        "OUTPUT_LIMIT",
        "XML_DTD_REFUSED",
        "PARSER_ERROR",
    }
    assert {r.value for r in QuarantineReason} == names
    assert all(r.value == r.name for r in QuarantineReason)


# traces: AC-2.5.3
def test_key_layout_matches_the_dead_letter_pattern() -> None:
    digest = hashlib.sha256(b"item/1").hexdigest()
    assert quarantine_key("pubmed", "run-001", "item/1") == (
        f"quarantine/pubmed/run-001/{digest}.json"
    )


# traces: AC-2.5.3
@pytest.mark.parametrize(
    ("stage", "run_id"), [("../x", "r1"), ("a/b", "r1"), ("s", ""), ("s", "r 1")]
)
def test_unsafe_stage_or_run_id_is_refused(stage: str, run_id: str) -> None:
    with pytest.raises(ValueError, match="must match"):
        quarantine_key(stage, run_id, "item")


# traces: AC-2.5.3
def test_stored_record_is_machine_readable() -> None:
    store = InMemoryObjectStore()
    key = write_quarantine(store, record())
    data = store.get(key)
    assert data is not None
    stored = json.loads(data)
    assert stored == {
        "schema_version": 1,
        "item_id": "pubmed/baseline/0001",
        "stage": "pubmed",
        "run_id": "run-001",
        "reason": "DECOMPRESSION_LIMIT",
        "message": "ratio over limit",
        "limits": {"max_decompression_ratio": 200},
        "observed": {"elapsed_ms": 12, "ratio": 1000},
        "input_bytes": 4096,
        "input_sha256": "ab" * 32,
        "timestamp": "2026-12-08T09:00:05+00:00",
    }


# traces: AC-2.5.3
def test_same_record_twice_is_idempotent_but_a_different_one_conflicts() -> None:
    store = InMemoryObjectStore()
    write_quarantine(store, record())
    write_quarantine(store, record())
    assert len(store.objects) == 1
    with pytest.raises(ObjectConflict):
        write_quarantine(store, record(reason=QuarantineReason.PARSER_ERROR))


# traces: AC-2.5.3
def test_crash_retry_of_the_same_incident_is_already_quarantined() -> None:
    # A retry quarantines the same item for the same reason, but its timestamp, elapsed time
    # and message differ: that is "already quarantined", not a conflict. The first record is
    # kept byte for byte.
    store = InMemoryObjectStore()
    key = write_quarantine(store, record())
    first = store.objects[key]
    retry = record(
        timestamp=TS.replace(second=59),
        observed={"ratio": 1000, "elapsed_ms": 777},
        message="ratio over limit (retry)",
    )
    assert write_quarantine(store, retry) == key
    assert store.objects[key] == first
    assert len(store.objects) == 1


# traces: AC-2.5.3
def test_retry_with_a_different_reason_is_never_merged_or_overwritten() -> None:
    store = InMemoryObjectStore()
    key = write_quarantine(store, record())
    first = store.objects[key]
    for other in (QuarantineReason.TIME_LIMIT, QuarantineReason.PARSER_ERROR):
        with pytest.raises(ObjectConflict):
            write_quarantine(store, record(reason=other, message="different"))
    assert store.objects[key] == first


# traces: AC-2.5.3
def test_an_unreadable_existing_record_is_a_conflict_not_a_match() -> None:
    store = InMemoryObjectStore()
    key = quarantine_key("pubmed", "run-001", "pubmed/baseline/0001")
    store.put_if_absent(key, b"not json")
    with pytest.raises(ObjectConflict):
        write_quarantine(store, record())
    assert store.objects[key] == b"not json"


# traces: AC-2.5.3
def test_conflict_with_an_object_that_has_vanished_is_raised() -> None:
    # Mutant Q4: put_if_absent reports a conflict but get() finds nothing: there is no
    # existing record to match, so the conflict must propagate.
    class Vanishing:
        def put_if_absent(self, key: str, data: bytes) -> object:
            raise ObjectConflict(key)

        def get(self, key: str) -> bytes | None:
            return None

    with pytest.raises(ObjectConflict):
        write_quarantine(Vanishing(), record())  # type: ignore[arg-type]


# traces: AC-2.5.3
def test_long_messages_are_truncated() -> None:
    stored = record(message="x" * 5000).to_record()["message"]
    assert len(stored) == MAX_MESSAGE_CHARS + len("...[truncated]")
    assert stored.endswith("...[truncated]")
    exact = record(message="y" * MAX_MESSAGE_CHARS).to_record()["message"]
    assert exact == "y" * MAX_MESSAGE_CHARS

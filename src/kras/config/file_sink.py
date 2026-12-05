"""File-backed durable audit sink (design D-5, AC-1.1.4 until the real log replaces it).

``$KRAS_STATE_DIR/audit/config-events.jsonl`` holds one canonical-JSON event per line. The
config loader is its only writer and writes only while holding the activation lock.
Every field is JSON-encoded, so control characters in an identity cannot forge a line.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from typing import Any

from kras.config.canonical import canonical_json
from kras.config.file_store import parse_timestamp
from kras.config.state_files import (
    ActivationLock,
    Clock,
    StateLayout,
    append_line,
    repair_torn_tail,
    utc_now,
)
from kras.config.types import AuditEvent

_EVENT_FIELDS = frozenset(
    {
        "user",
        "claimed_vcs_author",
        "resource",
        "action",
        "decision",
        "timestamp",
        "details",
    }
)


class DurableAuditSink(ABC):
    """Nominal base of sinks that persist events durably (D-5 "Production wiring").

    Test fakes do not inherit it, so the production factory can refuse them by type.
    """

    @abstractmethod
    def emit(self, event: AuditEvent) -> None:
        """Persist one event or raise."""

    @abstractmethod
    def repair_tail(self) -> None:
        """Repair a torn tail under the activation lock (AC-0.2.1)."""


def event_to_record(event: AuditEvent) -> dict[str, Any]:
    return {
        "user": event.user,
        "claimed_vcs_author": event.claimed_vcs_author,
        "resource": event.resource,
        "action": event.action,
        "decision": event.decision,
        "timestamp": event.timestamp.isoformat(),
        "details": event.details,
    }


def validate_event_record(obj: Any) -> None:
    """Raise ``ValueError`` unless ``obj`` is a well-formed event record."""
    if not isinstance(obj, dict) or set(obj) != _EVENT_FIELDS:
        raise ValueError("not an audit event (wrong fields)")
    for name in ("user", "resource", "action"):
        if not isinstance(obj[name], str):
            raise ValueError(f"{name} must be a string")
    if obj["claimed_vcs_author"] is not None and not isinstance(
        obj["claimed_vcs_author"], str
    ):
        raise ValueError("claimed_vcs_author must be a string or null")
    if obj["decision"] not in ("allow", "deny"):
        raise ValueError("decision must be allow or deny")
    parse_timestamp(obj["timestamp"])
    d = obj["details"]
    if not isinstance(d, dict):
        raise ValueError("details must be an object")
    if not isinstance(d.get("idempotency_key"), str):
        raise ValueError("details.idempotency_key must be a string")
    if "new_version" not in d or not (
        d["new_version"] is None or isinstance(d["new_version"], str)
    ):
        raise ValueError("details.new_version must be a string or null")
    if "reason" in d and not isinstance(d["reason"], str):
        raise ValueError("details.reason must be a string")


def parse_event_line(line: bytes) -> dict[str, Any]:
    """Parse and validate one event line; ``ValueError`` when it is not an event."""
    try:
        obj = json.loads(line.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ValueError(f"not UTF-8: {exc}") from exc
    validate_event_record(obj)
    return dict(obj)


def _validate(line: bytes) -> None:
    parse_event_line(line)


class FileAuditSink(DurableAuditSink):
    """Append-only event file: ``O_APPEND``, one ``write()`` and an fsync per event."""

    def __init__(
        self, layout: StateLayout, lock: ActivationLock, *, clock: Clock = utc_now
    ) -> None:
        self._path = layout.audit_path
        self._lock = lock
        self._clock: Callable[[], datetime] = clock

    # traces: AC-0.2.2, AC-1.1.4
    def emit(self, event: AuditEvent) -> None:
        self._lock.require_held("emit")
        line = canonical_json(event_to_record(event)).encode("utf-8") + b"\n"
        parse_event_line(line[:-1])  # never write a line the reader would reject
        append_line(self._path, line)

    # traces: AC-0.2.1, AC-0.2.2
    def repair_tail(self) -> None:
        self._lock.require_held("repair_tail")
        repair_torn_tail(self._path, _validate, clock=self._clock)

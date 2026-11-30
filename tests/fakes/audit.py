"""In-memory fakes of the audit protocols (tests only; never imported by production code).

``FakeWorld`` bundles a sink, an activation store and a log reader that share one lock
flag and one operation log, so tests can assert ordering and that every write happens
while the activation lock is held. The reader derives its answers from the sink's events,
the way a real audit log would.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from kras.config.types import Activation, AuditedVersion, AuditEvent, StoreCorrupt


class FakeFailure(Exception):
    """Raised by a fake on request, to exercise failure paths."""


@dataclass
class FakeWorld:
    events: list[AuditEvent] = field(default_factory=list)
    records: list[Activation] = field(default_factory=list)
    ops: list[str] = field(default_factory=list)
    lock_held: bool = False
    fail_emit_at: set[int] = field(
        default_factory=set
    )  # indexes of emit calls that fail
    emit_calls: int = 0
    fail_record: bool = False
    fail_reader: bool = False
    corrupt_store: bool = False
    repair_calls: int = 0

    def __post_init__(self) -> None:
        self.sink = FakeAuditSink(self)
        self.store = FakeActivationStore(self)
        self.reader = FakeAuditLogReader(self)

    def require_lock(self, what: str) -> None:
        if not self.lock_held:
            raise AssertionError(f"{what} called without the activation lock")

    def delete_store(self) -> None:
        """Simulate a lost activation store (the audit log stays)."""
        self.records.clear()


class FakeAuditSink:
    def __init__(self, world: FakeWorld) -> None:
        self._w = world

    def emit(self, event: AuditEvent) -> None:
        self._w.require_lock("emit")
        index = self._w.emit_calls
        self._w.emit_calls += 1
        if index in self._w.fail_emit_at:
            raise FakeFailure("sink failure")
        self._w.ops.append("emit")
        self._w.events.append(event)

    def repair_tail(self) -> None:
        self._w.require_lock("repair_tail")
        self._w.repair_calls += 1
        self._w.ops.append("repair_tail")


class FakeActivationStore:
    def __init__(self, world: FakeWorld) -> None:
        self._w = world

    @contextmanager
    def lock(self) -> Iterator[None]:
        if self._w.lock_held:
            raise AssertionError("activation lock is not re-entrant")
        self._w.lock_held = True
        self._w.ops.append("lock")
        try:
            yield
        finally:
            self._w.lock_held = False
            self._w.ops.append("unlock")

    def last_activated(self) -> Activation | None:
        self._w.require_lock("last_activated")
        self._w.ops.append("last_activated")
        if self._w.corrupt_store:
            raise StoreCorrupt("fake corruption")
        return self._w.records[-1] if self._w.records else None

    def record(self, activation: Activation) -> None:
        self._w.require_lock("record")
        if self._w.fail_record:
            raise FakeFailure("record failure")
        self._w.ops.append("record")
        self._w.records.append(activation)


class FakeAuditLogReader:
    def __init__(self, world: FakeWorld) -> None:
        self._w = world

    def last_audited(self, resource: str) -> AuditedVersion | None:
        if self._w.fail_reader:
            raise FakeFailure("reader failure")
        self._w.ops.append("last_audited")
        for event in reversed(self._w.events):
            if event.resource == resource:
                d = event.details
                return AuditedVersion(
                    d["new_version"], d["idempotency_key"], d.get("reason")
                )
        return None

    def known_resources(self) -> set[str]:
        if self._w.fail_reader:
            raise FakeFailure("reader failure")
        self._w.ops.append("known_resources")
        return {e.resource for e in self._w.events}

"""File-backed ``AuditLogReader`` over ``config-events.jsonl`` (design D-5 "Store missing").

Read-only. The loader calls it under the activation lock, after ``repair_tail``; it never
repairs anything itself and raises ``StoreCorrupt`` on any damage (startup then fails closed).

Each query re-reads and re-parses the whole file. That is deliberate at Phase 0 sizes (one
activation per start, a few dozen events); if the log grows, parse once per startup instead.
"""

from __future__ import annotations

from typing import Any

from kras.config.file_sink import parse_event_line
from kras.config.state_files import StateLayout, read_bytes, split_lines
from kras.config.types import AuditedVersion, StoreCorrupt


class FileAuditLogReader:
    def __init__(self, layout: StateLayout) -> None:
        self._path = layout.audit_path

    def _events(self) -> list[dict[str, Any]]:
        data = read_bytes(self._path)
        events = []
        for number, line in enumerate(split_lines(data or b"", self._path), 1):
            try:
                events.append(parse_event_line(line))
            except ValueError as exc:
                raise StoreCorrupt(
                    f"{self._path.name} line {number} is invalid: {exc}"
                ) from exc
        return events

    # traces: AC-0.4.2
    def last_audited(self, resource: str) -> AuditedVersion | None:
        for event in reversed(self._events()):
            if event["resource"] == resource:
                d = event["details"]
                return AuditedVersion(
                    d["new_version"], d["idempotency_key"], d.get("reason")
                )
        return None

    def known_resources(self) -> set[str]:
        return {e["resource"] for e in self._events()}

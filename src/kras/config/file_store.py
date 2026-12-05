"""File-backed activation store (design D-5 "Activation record", "Torn writes", "Location").

``$KRAS_STATE_DIR/config/activations.jsonl`` holds one canonical-JSON activation record per
line, appended ``O_APPEND`` with one ``write()`` and an fsync. ``activations.lock`` carries
the exclusive ``flock`` that serialises every startup (AC-0.1.3).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any

from kras.config.canonical import canonical_json
from kras.config.state_files import (
    ActivationLock,
    Clock,
    StateLayout,
    append_line,
    read_bytes,
    repair_torn_tail,
    split_lines,
    utc_now,
)
from kras.config.types import Activation, StoreCorrupt

_FIELDS = frozenset(
    {
        "config_version",
        "section_versions",
        "audit_versions",
        "explained_by",
        "identity",
        "timestamp",
    }
)


def _is_str_map(value: Any, *, nullable: bool) -> bool:
    return isinstance(value, dict) and all(
        isinstance(k, str) and (isinstance(v, str) or (nullable and v is None))
        for k, v in value.items()
    )


def parse_timestamp(value: Any) -> datetime:
    """An ISO-8601 string with an offset; anything else raises ``ValueError``."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp must carry a UTC offset")
    return parsed


def activation_to_record(activation: Activation) -> dict[str, Any]:
    return {
        "config_version": activation.config_version,
        "section_versions": dict(activation.section_versions),
        "audit_versions": dict(activation.audit_versions),
        "explained_by": dict(activation.explained_by),
        "identity": activation.identity,
        "timestamp": activation.timestamp.isoformat(),
    }


def parse_activation(line: bytes) -> Activation:
    """Parse and validate one record line; ``ValueError`` when it is not a record."""
    try:
        obj = json.loads(line.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ValueError(f"not UTF-8: {exc}") from exc
    if not isinstance(obj, dict) or set(obj) != _FIELDS:
        raise ValueError("not an activation record (wrong fields)")
    if not isinstance(obj["config_version"], str) or not isinstance(
        obj["identity"], str
    ):
        raise ValueError("config_version and identity must be strings")
    if not _is_str_map(obj["section_versions"], nullable=False):
        raise ValueError("section_versions must map strings to strings")
    if not _is_str_map(obj["audit_versions"], nullable=True):
        raise ValueError("audit_versions must map strings to strings or null")
    if not _is_str_map(obj["explained_by"], nullable=False):
        raise ValueError("explained_by must map strings to strings")
    return Activation(
        config_version=obj["config_version"],
        section_versions=obj["section_versions"],
        audit_versions=obj["audit_versions"],
        explained_by=obj["explained_by"],
        identity=obj["identity"],
        timestamp=parse_timestamp(obj["timestamp"]),
    )


def _validate(line: bytes) -> None:
    parse_activation(line)


class FileActivationStore:
    """``ActivationStore`` over ``activations.jsonl`` and an ``flock`` file."""

    def __init__(self, layout: StateLayout, *, clock: Clock = utc_now) -> None:
        self._layout = layout
        self._clock: Callable[[], datetime] = clock
        self.activation_lock = ActivationLock(layout.lock_path)

    def lock(self) -> AbstractContextManager[None]:
        return self.activation_lock.hold()

    # traces: AC-0.2.1, AC-0.3.1, AC-0.3.2
    def last_activated(self) -> Activation | None:
        """The last record; torn tail repaired first (under the lock)."""
        self.activation_lock.require_held("last_activated")
        path = self._layout.store_path
        repair_torn_tail(path, _validate, clock=self._clock)
        data = read_bytes(path)
        lines = split_lines(data, path) if data else []
        if not lines:
            return None
        try:
            return parse_activation(lines[-1])
        except ValueError as exc:  # repair validated every line; defence in depth
            raise StoreCorrupt(f"{path.name}: last record is invalid: {exc}") from exc

    def record(self, activation: Activation) -> None:
        """Append and fsync one record (one ``write()``); raises on any failure."""
        self.activation_lock.require_held("record")
        line = canonical_json(activation_to_record(activation)).encode("utf-8") + b"\n"
        parse_activation(line[:-1])  # never write a line the store would reject
        append_line(self._layout.store_path, line)

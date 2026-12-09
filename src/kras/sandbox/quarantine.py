"""Quarantine records: an input the sandbox refused or could not parse, with a reason (AC-2.5.3).

Storage follows the WU15 dead-letter pattern: records are small canonical-JSON objects in the
pipeline object store (``ObjectStore`` protocol, keys validated, never overwritten with
different bytes), under

    quarantine/<stage>/<run_id>/<sha256(item_id)>.json

Why the object store and not a local directory: the review queue, the runner's dead letters
and the manifests already live there, the S3 layout survives the move to the cloud phase,
and unit tests reuse ``InMemoryObjectStore``. The record references the offending input by
``item_id`` and ``input_sha256``; the bytes themselves are never copied (hostile files can be
huge, and the original stays in Bronze or the raw-download share).

Values are strings and integers only (canonical JSON refuses floats): elapsed time is in
milliseconds, sizes in bytes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.runner.objectstore import ObjectConflict, ObjectStore, safe_name

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
QUARANTINE_PREFIX = "quarantine"
MAX_MESSAGE_CHARS = 1000

Scalar = int | str | None


class QuarantineReason(StrEnum):
    """Machine-readable reasons. The value is what is stored."""

    SIZE_LIMIT = "SIZE_LIMIT"  # input file over the size limit
    DECOMPRESSION_LIMIT = "DECOMPRESSION_LIMIT"  # gzip/zip size, ratio, members
    CPU_LIMIT = "CPU_LIMIT"
    MEMORY_LIMIT = "MEMORY_LIMIT"
    TIME_LIMIT = "TIME_LIMIT"  # wall clock
    OUTPUT_LIMIT = "OUTPUT_LIMIT"  # parser produced more output than allowed
    XML_DTD_REFUSED = "XML_DTD_REFUSED"
    PARSER_ERROR = "PARSER_ERROR"  # the parser raised or crashed


@dataclass(frozen=True)
class QuarantineRecord:
    """Why one input was quarantined. ``timestamp`` comes from the harness's injected clock."""

    item_id: str
    stage: str
    run_id: str
    reason: QuarantineReason
    message: str
    timestamp: datetime
    limits: Mapping[str, Scalar] = field(default_factory=dict)
    observed: Mapping[str, Scalar] = field(default_factory=dict)
    input_bytes: int | None = None
    input_sha256: str | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "item_id": self.item_id,
            "stage": self.stage,
            "run_id": self.run_id,
            "reason": self.reason.value,
            "message": clean_text(self.message),
            "limits": dict(self.limits),
            "observed": dict(self.observed),
            "input_bytes": self.input_bytes,
            "input_sha256": self.input_sha256,
            "timestamp": self.timestamp.isoformat(),
        }


def truncate(message: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Cap text that may echo attacker-controlled content."""
    if len(message) > limit:
        return message[:limit] + "...[truncated]"
    return message


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def escape_control(text: str) -> str:
    """Replace every control character (U+0000-U+001F, U+007F) with a visible ``\\xNN`` escape.

    Text that echoes attacker-controlled content (stderr, parser exception messages, item
    ids derived from remote data) must not be able to forge log lines or hide output with
    newlines, carriage returns or terminal escapes. A literal backslash is left alone.
    """
    return _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", text)


def clean_text(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Escape control characters, then cap the length: the form used for host-side messages."""
    return truncate(escape_control(text), limit)


def quarantine_key(stage: str, run_id: str, item_id: str) -> str:
    digest = hashlib.sha256(item_id.encode("utf-8")).hexdigest()
    return f"{QUARANTINE_PREFIX}/{safe_name(stage, 'stage')}/{safe_name(run_id, 'run id')}/{digest}.json"


# traces: AC-2.5.3
def write_quarantine(store: ObjectStore, record: QuarantineRecord) -> str:
    """Store ``record`` and return its key. A record is never overwritten.

    Crash-retry rule: if the key already holds a record for the same item, stage, run and
    reason, this incident is already quarantined (a retry after a crash fails the same way
    but with a new timestamp and elapsed time), so the first record is kept and the key is
    returned. The same item in the same run quarantined for a *different* reason, or an
    unreadable existing object, raises ``ObjectConflict``: that needs a person, not a merge.
    """
    key = quarantine_key(record.stage, record.run_id, record.item_id)
    try:
        store.put_if_absent(key, canonical_bytes(record.to_record()))
    except ObjectConflict:
        if not _same_incident(store.get(key), record):
            raise
        log.info("already quarantined: %s (%s)", key, record.reason.value)
    return key


def _same_incident(existing: bytes | None, record: QuarantineRecord) -> bool:
    if existing is None:
        return False
    try:
        stored = json.loads(existing)
    except ValueError:
        return False
    if not isinstance(stored, dict):
        return False
    wanted = {
        "item_id": record.item_id,
        "stage": record.stage,
        "run_id": record.run_id,
        "reason": record.reason.value,
    }
    return all(stored.get(k) == v for k, v in wanted.items())

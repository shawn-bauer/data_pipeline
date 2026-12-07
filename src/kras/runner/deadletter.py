"""Dead-letter records: a failed item with a machine-readable reason (AC-11.5.4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.runner.objectstore import ObjectStore, deadletter_key

SCHEMA_VERSION = 1
MAX_MESSAGE_CHARS = 2000


@dataclass(frozen=True)
class DeadLetter:
    """Why one item of one run failed. ``timestamp`` comes from the runner's injected clock."""

    item_id: str
    stage: str
    error_class: str
    message: str
    timestamp: datetime
    run_id: str
    input_sha256: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "item_id": self.item_id,
            "stage": self.stage,
            "error_class": self.error_class,
            "message": self.message,
            "timestamp": self.timestamp.isoformat(),
            "run_id": self.run_id,
            "input_sha256": self.input_sha256,
        }


# traces: AC-11.5.4
def dead_letter_for(
    exc: BaseException,
    *,
    item_id: str,
    stage: str,
    timestamp: datetime,
    run_id: str,
    input_sha256: str,
) -> DeadLetter:
    """Build the record for ``exc``; the message is truncated, never the full traceback."""
    try:
        message = str(exc)
    except (
        Exception
    ):  # a hostile or broken __str__ must not turn an item failure into a crash
        message = type(exc).__name__
    if len(message) > MAX_MESSAGE_CHARS:
        message = message[:MAX_MESSAGE_CHARS] + "...[truncated]"
    return DeadLetter(
        item_id=item_id,
        stage=stage,
        error_class=type(exc).__name__,
        message=message,
        timestamp=timestamp,
        run_id=run_id,
        input_sha256=input_sha256,
    )


# traces: AC-11.5.4
def write_dead_letter(store: ObjectStore, letter: DeadLetter) -> str:
    """Store ``letter`` under the dead-letter prefix and return its key."""
    key = deadletter_key(letter.stage, letter.run_id, letter.item_id)
    store.put_if_absent(key, canonical_bytes(letter.to_record()))
    return key

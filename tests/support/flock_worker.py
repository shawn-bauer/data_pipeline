"""Worker process for the flock concurrency test (D-5 test 6). Run as a script.

    python -I flock_worker.py <state_dir> <config_root> <flag_dir> <slow|fast>

Both roles activate the same config through the real file store, sink and flock; the
activation lock is wrapped (not replaced) to leave ordering evidence in ``<flag_dir>``:

* ``slow`` holds the lock, writes ``slow-in-lock``, then waits (bounded) for the fast
  worker's ``fast-about-to-lock`` flag, lets it settle (a pause that only raises contention
  and is never asserted on), and writes ``slow-released`` (``time.monotonic()``) as its
  last act before the flock is released.
* ``fast`` writes ``fast-about-to-lock`` immediately before asking for the lock and
  ``fast-acquired`` (``time.monotonic()``) immediately after getting it.

``CLOCK_MONOTONIC`` is shared by all processes on a host, so the test asserts
``fast-acquired >= slow-released``: a deterministic ordering proof, no wall-clock wait
measured. Production code is imported, never copied.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from kras.config.file_reader import FileAuditLogReader
from kras.config.file_sink import FileAuditSink
from kras.config.file_store import FileActivationStore
from kras.config.loader import load_config
from kras.config.state_files import ActivationLock, StateLayout, utc_now
from kras.config.types import AuditEvent

SETTLE_SECONDS = 0.3  # contention only; no assertion depends on it
WAIT_LIMIT_SECONDS = 60.0  # safety net so a broken worker fails instead of hanging


class SlowOnceSink(FileAuditSink):
    """Pauses once, inside the lock, before its first event is written."""

    flags: Path
    paused = False

    def emit(self, event: AuditEvent) -> None:
        if not self.paused:
            self.paused = True
            (self.flags / "slow-in-lock").write_text("in lock")
            deadline = time.monotonic() + WAIT_LIMIT_SECONDS
            while not (self.flags / "fast-about-to-lock").exists():
                if time.monotonic() > deadline:
                    raise TimeoutError("the fast worker never reached the lock")
                time.sleep(0.01)
            time.sleep(SETTLE_SECONDS)
        super().emit(event)


class SlowLock(ActivationLock):
    def __init__(self, path: Path, flags: Path) -> None:
        super().__init__(path)
        self._flags = flags

    @contextmanager
    def hold(self) -> Iterator[None]:
        with super().hold():
            try:
                yield
            finally:  # still holding the flock
                (self._flags / "slow-released").write_text(repr(time.monotonic()))


class FastLock(ActivationLock):
    def __init__(self, path: Path, flags: Path) -> None:
        super().__init__(path)
        self._flags = flags

    @contextmanager
    def hold(self) -> Iterator[None]:
        (self._flags / "fast-about-to-lock").write_text("about to lock")
        with super().hold():
            (self._flags / "fast-acquired").write_text(repr(time.monotonic()))
            yield


def main(state: str, config: str, flag_dir: str, role: str) -> None:
    layout = StateLayout.prepare(Path(state), Path(config), toplevel=lambda _: None)
    store = FileActivationStore(layout)
    flags = Path(flag_dir)
    if role == "slow":
        store.activation_lock = SlowLock(layout.lock_path, flags)
        sink: FileAuditSink = SlowOnceSink(layout, store.activation_lock)
        SlowOnceSink.flags = flags
    else:
        store.activation_lock = FastLock(layout.lock_path, flags)
        sink = FileAuditSink(layout, store.activation_lock)
    load_config(
        Path(config),
        audit_sink=sink,
        activation_store=store,
        audit_log_reader=FileAuditLogReader(layout),
        identity="svc-worker",
        clock=utc_now,
        allow_dirty=True,
        initialize=True,
    )


if __name__ == "__main__":
    main(*sys.argv[1:5])

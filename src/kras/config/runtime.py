"""Production composition root of the config loader (design D-5 "Production wiring").

``build_production_runtime`` is the only place that calls ``load_config`` (AC-0.1.4). It
constructs its own durable sink, so a caller cannot hand it an in-memory fake, and it takes
the runtime identity from the operating system, never from arguments or the environment.
"""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kras.config.file_reader import FileAuditLogReader
from kras.config.file_sink import FileAuditSink
from kras.config.file_store import FileActivationStore
from kras.config.loader import load_config
from kras.config.state_files import StateLayout, utc_now
from kras.config.types import ConfigError, LoadedConfig

# The explicit allowlist of sink classes the production factory accepts. WU8 swaps
# FileAuditSink for the real append-only log sink (AC-1.5.2).
DURABLE_SINK_TYPES: Final[frozenset[type]] = frozenset({FileAuditSink})


# traces: AC-0.1.5
@dataclass(frozen=True)
class Runtime:
    """What the service runs with: the activated config and who runs it."""

    config: LoadedConfig
    identity: str


def _runtime_identity() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError as exc:
        raise ConfigError(
            f"no passwd entry for effective uid {os.geteuid()}; cannot determine identity"
        ) from exc


# traces: AC-0.1.3, AC-0.6.1
def build_production_runtime(
    state_dir: Path,
    config_root: Path,
    *,
    initialize: bool = False,
    allow_dirty: bool = False,
) -> Runtime:
    """Check the state location, activate ``config_root`` and return the runtime.

    ``initialize`` is the explicit ``--initialize`` permission for a first activation
    (AC-0.6.1); ``allow_dirty`` is the loader's explicit VCS override.
    """
    identity = _runtime_identity()
    layout = StateLayout.prepare(state_dir, config_root)
    store = FileActivationStore(layout)
    sink = FileAuditSink(layout, store.activation_lock)
    reader = FileAuditLogReader(layout)
    if type(sink) not in DURABLE_SINK_TYPES:
        raise ConfigError(f"audit sink type {type(sink).__name__} is not durable")
    config = load_config(
        config_root,
        audit_sink=sink,
        activation_store=store,
        audit_log_reader=reader,
        identity=identity,
        clock=utc_now,
        allow_dirty=allow_dirty,
        initialize=initialize,
    )
    return Runtime(config=config, identity=identity)

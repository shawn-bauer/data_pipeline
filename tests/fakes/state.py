"""Real temp state directories and file-backed collaborators (tests only)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from kras.config.canonical import canonical_json
from kras.config.file_reader import FileAuditLogReader
from kras.config.file_sink import FileAuditSink, event_to_record
from kras.config.file_store import FileActivationStore, activation_to_record
from kras.config.loader import load_config
from kras.config.state_files import StateLayout
from kras.config.types import Activation, AuditEvent, LoadedConfig
from tests.fakes.config_dirs import FIXED_NOW, fixed_clock

ROLES_OLD = '[access.roles.Reader]\npermissions = ["search", "read_content"]'
ROLES_NEW = '[access.roles.Reader]\npermissions = ["search"]'


def no_toplevel(_: Path) -> Path | None:
    """Git boundary stub: no enclosing repository."""
    return None


def make_state_dir(parent: Path, name: str = "state") -> Path:
    path = parent / name
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def prepare(
    state: Path, config_root: Path, **kw: Any
) -> StateLayout:  # kw: lstat, euid, toplevel
    kw.setdefault("toplevel", no_toplevel)
    return StateLayout.prepare(state, config_root, **kw)


@dataclass
class FileWorld:
    layout: StateLayout
    store: FileActivationStore
    sink: FileAuditSink
    reader: FileAuditLogReader


def file_world(
    state: Path,
    config_root: Path,
    clock: Callable[[], datetime] = fixed_clock,
) -> FileWorld:
    layout = prepare(state, config_root)
    store = FileActivationStore(layout, clock=clock)
    return FileWorld(
        layout,
        store,
        FileAuditSink(layout, store.activation_lock, clock=clock),
        FileAuditLogReader(layout),
    )


def load_files(world: FileWorld, config: Path, **overrides: object) -> LoadedConfig:
    kwargs: dict[str, object] = {
        "audit_sink": world.sink,
        "activation_store": world.store,
        "audit_log_reader": world.reader,
        "identity": "svc-kras",
        "clock": fixed_clock,
        "allow_dirty": True,
        "initialize": True,
    }
    kwargs.update(overrides)
    return load_config(config, **kwargs)  # type: ignore[arg-type]


def sample_activation(**overrides: Any) -> Activation:
    fields: dict[str, Any] = {
        "config_version": "sha256:" + "a" * 64,
        "section_versions": {"access": "sha256:" + "b" * 64},
        "audit_versions": {"config:roles": "sha256:" + "c" * 64, "config:gone": None},
        "explained_by": {"config:roles": "sha256:" + "d" * 64},
        "identity": "svc-kras",
        "timestamp": FIXED_NOW,
    }
    fields.update(overrides)
    return Activation(**fields)


def sample_event(resource: str = "config:roles", **overrides: Any) -> AuditEvent:
    fields: dict[str, Any] = {
        "user": "svc-kras",
        "claimed_vcs_author": "Alice Example",
        "resource": resource,
        "action": "role_config_change",
        "decision": "allow",
        "timestamp": FIXED_NOW,
        "details": {
            "old_version": None,
            "new_version": "sha256:b",
            "new_value": "{}",
            "idempotency_key": "key-1",
        },
    }
    fields.update(overrides)
    return AuditEvent(**fields)


def store_line(activation: Activation | None = None) -> bytes:
    record = activation_to_record(activation or sample_activation())
    return canonical_json(record).encode("utf-8") + b"\n"


def event_line(event: AuditEvent | None = None) -> bytes:
    return canonical_json(event_to_record(event or sample_event())).encode() + b"\n"


def audit_lines(layout: StateLayout) -> list[dict[str, Any]]:
    if not layout.audit_path.exists():
        return []
    return [json.loads(x) for x in layout.audit_path.read_bytes().splitlines()]


def store_records(layout: StateLayout) -> list[dict[str, Any]]:
    if not layout.store_path.exists():
        return []
    return [json.loads(x) for x in layout.store_path.read_bytes().splitlines()]


def mode_of(path: Path) -> int:
    return os.stat(path).st_mode & 0o777

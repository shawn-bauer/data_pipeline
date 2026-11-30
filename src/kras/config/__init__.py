"""Single versioned configuration source: loader, schema, hashing, stamping, audit."""

from kras.config.canonical import canonical_decimal
from kras.config.loader import load_config
from kras.config.stamp import stamp_record
from kras.config.types import (
    Activation,
    ActivationStore,
    AuditedVersion,
    AuditEvent,
    AuditLogReader,
    AuditSink,
    LoadedConfig,
    StoreCorrupt,
    VcsInfo,
)

__all__ = [
    "Activation",
    "ActivationStore",
    "AuditEvent",
    "AuditLogReader",
    "AuditSink",
    "AuditedVersion",
    "LoadedConfig",
    "StoreCorrupt",
    "VcsInfo",
    "canonical_decimal",
    "load_config",
    "stamp_record",
]

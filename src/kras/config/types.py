"""Protocols and data types of the config loader (AC-0.1.1).

This module owns ``AuditEvent``, ``AuditSink``, ``ActivationStore``, ``AuditLogReader``,
``Activation``, ``AuditedVersion`` and ``StoreCorrupt`` (design "Interfaces (WU-01)" plus
the AC-0.* interface additions), together with ``LoadedConfig`` and ``VcsInfo``.

File-backed implementations of the protocols belong to WU3, not to this module.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

from kras.config import canonical

# --------------------------------------------------------------------------- errors


_MAX_SHOWN = 20  # errors listed in the message; the rest are summarised


class ConfigError(Exception):
    """Base class of every configuration failure. Startup fails closed on any of them."""


class SchemaError(ConfigError):
    """The configuration files do not satisfy the strict schema (D-1)."""

    def __init__(self, errors: list[str] | tuple[str, ...]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        shown = "; ".join(self.errors[:_MAX_SHOWN])
        extra = len(self.errors) - _MAX_SHOWN
        more = f" (+{extra} more)" if extra > 0 else ""
        super().__init__(f"invalid configuration: {shown}{more}")


class VcsRefused(ConfigError):
    """A manifest-producing run needs a verified, clean VCS stamp (D-2 refusal rule)."""


class InitializationRefused(ConfigError):
    """Store missing and nothing audited: refuse unless ``initialize=True`` (AC-0.6.1)."""


class ActivationError(ConfigError):
    """The sink, reader or store failed while activating a config (D-5 failure modes)."""


# traces: AC-0.1.1 (StoreCorrupt, AuditEvent, AuditSink, ActivationStore, AuditLogReader,
# Activation and AuditedVersion all live in this module)
class StoreCorrupt(Exception):
    """A store or audit file is damaged and needs operator action (D-5 torn writes)."""


# ----------------------------------------------------------------------------- freeze


def freeze(value: Any) -> Any:
    """Deep-freeze plain data: mappings become read-only proxies, lists become tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(freeze(v) for v in value)
    return value


# ------------------------------------------------------------------------------- VCS


@dataclass(frozen=True)
class VcsInfo:
    """Where the configuration came from (D-2 "VCS revision")."""

    revision: str | None
    dirty: bool | None
    source: Literal["git", "stamp_file", "env"] | None
    verified: bool

    def to_record(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "dirty": self.dirty,
            "source": self.source,
            "verified": self.verified,
        }


# ------------------------------------------------------------------------- audit types


@dataclass(frozen=True)
class AuditEvent:
    """One audit event, following "Core records" > Audit event and D-5 event fields."""

    user: str
    claimed_vcs_author: str | None  # unverified; never used for authorization
    resource: str
    action: str
    decision: Literal["allow", "deny"]
    timestamp: datetime
    # old_version, new_version, new_value, idempotency_key and, only when set, reason
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", freeze(dict(self.details)))


@dataclass(frozen=True)
class AuditedVersion:
    """The last audited version of a resource, as the audit log reader reports it.

    ``version`` is ``None`` when the last audited event was a removal (tombstone).
    ``reason`` is the event's ``details.reason`` (``"activation_store_missing"``) or None.
    """

    version: str | None
    idempotency_key: str
    reason: str | None = None


@dataclass(frozen=True)
class Activation:
    """One activation record: a full snapshot (D-5 "Activation record")."""

    config_version: str
    section_versions: Mapping[str, str]
    audit_versions: Mapping[
        str, str | None
    ]  # None marks a removed resource (tombstone)
    explained_by: Mapping[
        str, str
    ]  # resource -> idempotency key of its last change event
    identity: str
    timestamp: datetime

    def __post_init__(self) -> None:
        for name in ("section_versions", "audit_versions", "explained_by"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))


@runtime_checkable
class AuditSink(Protocol):
    def emit(self, event: AuditEvent) -> None:
        """Deliver one event. Raises on failure (an unaudited change is never activated)."""
        ...

    def repair_tail(self) -> None:
        """Repair a torn tail of the audit file. Called under the activation lock before
        ``ActivationStore.last_activated`` (AC-0.2.1). Raises ``StoreCorrupt`` when the
        file is damaged beyond a torn tail."""
        ...


@runtime_checkable
class AuditLogReader(Protocol):
    def last_audited(self, resource: str) -> AuditedVersion | None:
        """Last audited version of ``resource``; used only when the store is missing.
        Raises on failure, which fails startup closed."""
        ...

    def known_resources(self) -> Collection[str]:
        """Every resource the audit log has an event for (AC-0.4.2)."""
        ...


@runtime_checkable
class ActivationStore(Protocol):
    def lock(self) -> AbstractContextManager[None]:
        """Exclusive lock (``fcntl.flock`` in the file-backed store)."""
        ...

    def last_activated(self) -> Activation | None:
        """The last record; ``None`` if absent or empty after torn-tail repair; raises
        ``StoreCorrupt`` otherwise."""
        ...

    def record(self, activation: Activation) -> None:
        """Append and fsync one record. Raises on failure."""
        ...


# ------------------------------------------------------------------------ LoadedConfig

_ISSUER_KEY = (
    object()
)  # held only by loader.load_config; see test_static_load_config_callers


# traces: AC-0.1.4
class LoadedConfig:
    """Immutable, validated, versioned configuration (AC-0.1.4).

    Constructible only via ``kras.config.loader.load_config``: direct construction raises.
    """

    __slots__ = (
        "_audit_values",
        "_data",
        "_section_files",
        "audit_versions",
        "section_versions",
        "vcs",
        "version",
    )

    version: str
    section_versions: Mapping[str, str]
    audit_versions: Mapping[str, str]
    vcs: VcsInfo
    _data: Mapping[str, Any]
    _audit_values: Mapping[str, str]
    _section_files: Mapping[str, str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError(
            "LoadedConfig is constructed only by kras.config.loader.load_config"
        )

    @classmethod
    def _issue(cls, issuer_key: object, **fields: Any) -> LoadedConfig:
        if issuer_key is not _ISSUER_KEY:
            raise TypeError(
                "LoadedConfig is constructed only by kras.config.loader.load_config"
            )
        obj = object.__new__(cls)
        for name in cls.__slots__:
            value = fields.pop(name.lstrip("_"))
            if name in (
                "section_versions",
                "audit_versions",
                "_audit_values",
                "_section_files",
            ):
                value = MappingProxyType(dict(value))
            elif name == "_data":
                value = freeze(value)
            object.__setattr__(obj, name, value)
        if fields:
            raise TypeError(f"unexpected fields: {sorted(fields)}")
        return obj

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("LoadedConfig is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("LoadedConfig is immutable")

    def __repr__(self) -> str:
        return f"LoadedConfig(version={self.version!r})"

    def get(self, dotted_key: str) -> Any:
        """Value at a dotted key; ``KeyError`` on an unknown key. Values are read-only."""
        node: Any = self._data
        for segment in dotted_key.split("."):
            if not isinstance(node, Mapping) or segment not in node:
                raise KeyError(dotted_key)
            node = node[segment]
        return node

    def key_version(self, dotted_key: str) -> str:
        """``sha256:<hex>`` over ``{dotted_key: value}`` (D-2)."""
        return canonical.key_version(dotted_key, self.get(dotted_key))

    def audit_value(self, resource: str) -> str:
        """Canonical JSON of the object hashed for ``audit_versions[resource]`` (D-5)."""
        return self._audit_values[resource]

    def section_file(self, section: str) -> str:
        """File name (inside ``config/``) that holds ``section``."""
        return self._section_files[section]


__all__ = [
    "Activation",
    "ActivationError",
    "ActivationStore",
    "AuditEvent",
    "AuditLogReader",
    "AuditSink",
    "AuditedVersion",
    "ConfigError",
    "InitializationRefused",
    "LoadedConfig",
    "SchemaError",
    "StoreCorrupt",
    "VcsInfo",
    "VcsRefused",
    "freeze",
]

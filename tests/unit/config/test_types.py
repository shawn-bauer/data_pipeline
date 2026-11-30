"""AC-0.1.1: the protocols and data types live in the types module delivered by WU1."""

from __future__ import annotations

import dataclasses
import inspect
from datetime import UTC, datetime
from typing import Protocol

import pytest

from kras.config import types as types_module
from kras.config.types import (
    Activation,
    ActivationStore,
    AuditedVersion,
    AuditEvent,
    AuditLogReader,
    AuditSink,
    StoreCorrupt,
)
from tests.fakes.audit import FakeWorld

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 29, tzinfo=UTC)
NAMES = (
    "AuditEvent",
    "AuditSink",
    "ActivationStore",
    "AuditLogReader",
    "Activation",
    "AuditedVersion",
    "StoreCorrupt",
)


@pytest.mark.parametrize("name", NAMES)
def test_types_live_in_the_types_module(name: str) -> None:
    # traces: AC-0.1.1
    assert getattr(types_module, name).__module__ == "kras.config.types"


def fields_of(cls: type) -> list[str]:
    return [f.name for f in dataclasses.fields(cls)]


def test_dataclasses_are_frozen_with_the_interface_fields() -> None:
    # traces: AC-0.1.1
    assert fields_of(AuditEvent) == [
        "user",
        "claimed_vcs_author",
        "resource",
        "action",
        "decision",
        "timestamp",
        "details",
    ]
    assert fields_of(AuditedVersion) == ["version", "idempotency_key", "reason"]
    assert fields_of(Activation) == [
        "config_version",
        "section_versions",
        "audit_versions",
        "explained_by",
        "identity",
        "timestamp",
    ]
    for cls in (AuditEvent, AuditedVersion, Activation):
        params = getattr(cls, "__dataclass_params__")  # noqa: B009
        assert params.frozen


def test_instances_reject_assignment() -> None:
    # traces: AC-0.1.1
    event = AuditEvent("u", None, "r", "a", "allow", NOW, {"k": [1]})
    version = AuditedVersion(None, "k")
    activation = Activation("v", {}, {"r": None}, {}, "u", NOW)
    for obj, attr in ((event, "user"), (version, "version"), (activation, "identity")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(obj, attr, "x")
    with pytest.raises(TypeError):
        event.details["new"] = 1  # type: ignore[index]
    assert event.details["k"] == (1,)  # deep-frozen


def test_audited_version_reason_defaults_to_none_and_version_may_be_none() -> None:
    # traces: AC-0.1.1
    assert AuditedVersion("sha256:a", "key").reason is None
    tombstone = AuditedVersion(None, "key", "activation_store_missing")
    assert tombstone.version is None and tombstone.reason == "activation_store_missing"


def test_activation_audit_versions_accept_none_tombstones() -> None:
    # traces: AC-0.1.1
    activation = Activation(
        "v", {"a": "s"}, {"config:a": "sha256:x", "config:gone": None}, {}, "u", NOW
    )
    assert activation.audit_versions["config:gone"] is None
    with pytest.raises(TypeError):
        activation.audit_versions["config:a"] = "y"  # type: ignore[index]


def test_protocols_carry_the_ac_0_interface_additions() -> None:
    # traces: AC-0.1.1
    for proto in (AuditSink, ActivationStore, AuditLogReader):
        assert issubclass(proto, Protocol)  # type: ignore[arg-type]
        assert getattr(proto, "_is_runtime_protocol", False)
    assert set(_methods(AuditSink)) == {"emit", "repair_tail"}
    assert set(_methods(AuditLogReader)) == {"last_audited", "known_resources"}
    assert set(_methods(ActivationStore)) == {"lock", "last_activated", "record"}


def _methods(proto: type) -> list[str]:
    return [
        n
        for n, m in inspect.getmembers(proto, inspect.isfunction)
        if not n.startswith("_")
    ]


def test_fakes_satisfy_the_runtime_checkable_protocols() -> None:
    # traces: AC-0.1.1
    world = FakeWorld()
    assert isinstance(world.sink, AuditSink)
    assert isinstance(world.store, ActivationStore)
    assert isinstance(world.reader, AuditLogReader)


def test_objects_missing_a_method_do_not_satisfy_the_protocols() -> None:
    # traces: AC-0.1.1
    class OldSink:
        def emit(self, event: AuditEvent) -> None: ...

    class OldReader:
        def last_audited(self, resource: str) -> None: ...

    assert not isinstance(OldSink(), AuditSink)  # lacks repair_tail
    assert not isinstance(OldReader(), AuditLogReader)  # lacks known_resources


def test_store_corrupt_is_an_exception_outside_the_config_error_family() -> None:
    # traces: AC-0.1.1
    assert issubclass(StoreCorrupt, Exception)
    with pytest.raises(StoreCorrupt):
        raise StoreCorrupt("torn")

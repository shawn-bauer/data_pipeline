"""Config-change audit orchestration (design D-5), against protocols only.

Startup order inside :func:`activate` (steps 2 to 7 of D-5; step 1, validation, is done
by the loader before this runs):

  2. take the exclusive activation lock
  3. repair the audit file's torn tail, then read ``last`` or take the store-missing lookup
  4. compute the changes
  5. emit every event
  6. record the activation
  7. release the lock

File-backed stores and sinks are WU3's. Nothing here touches the filesystem.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from kras.config import schema
from kras.config.canonical import idempotency_key
from kras.config.types import (
    Activation,
    ActivationError,
    ActivationStore,
    AuditedVersion,
    AuditEvent,
    AuditLogReader,
    AuditSink,
    InitializationRefused,
    StoreCorrupt,
)

log = logging.getLogger("kras.config")

REASON_STORE_MISSING = "activation_store_missing"

T = TypeVar("T")


@dataclass(frozen=True)
class AuditView:
    """What change detection needs from a validated config."""

    config_version: str
    section_versions: Mapping[str, str]
    audit_versions: Mapping[str, str]
    audit_values: Mapping[str, str]  # canonical JSON of the hashed object, per resource


@dataclass(frozen=True)
class Outcome:
    events_emitted: int
    recorded: bool


@dataclass(frozen=True)
class _Plan:
    resource: str
    old: str | None
    new: str | None
    prev_key: str | None
    reason: str | None = None


def _call(stage: str, fn: Callable[..., T], *args: Any) -> T:
    """Run a boundary call; failures stop startup. ``StoreCorrupt`` passes through as is."""
    try:
        return fn(*args)
    except StoreCorrupt:
        raise
    except Exception as exc:
        raise ActivationError(f"{stage} failed: {exc}") from exc


# traces: AC-0.4.1 (iterate the union of last and current keys; tombstones; chained re-add)
def _normal_path(
    last: Activation, view: AuditView
) -> tuple[list[_Plan], dict[str, str | None], dict[str, str]]:
    """Compare against the last record. Iterates the union of both key sets (AC-0.4.1)."""
    plans: list[_Plan] = []
    audit_versions: dict[str, str | None] = {}
    explained_by: dict[str, str] = {}
    for r in sorted(set(last.audit_versions) | set(view.audit_versions)):
        old = last.audit_versions.get(r)
        new = view.audit_versions.get(r)  # None when the resource was removed
        prev = last.explained_by.get(r)
        audit_versions[r] = new
        if old == new:
            if prev is not None:
                explained_by[r] = prev
        else:
            plans.append(_Plan(r, old, new, prev))
    return plans, audit_versions, explained_by


# traces: AC-0.4.2, AC-0.5.1, AC-0.6.1
def _store_missing_path(
    view: AuditView,
    reader: AuditLogReader,
    initialize: bool,
) -> tuple[list[_Plan], dict[str, str | None], dict[str, str]]:
    """Store absent or empty: ask the audit log reader about every resource (D-5)."""
    known = _call(
        "audit log reader known_resources", lambda: set(reader.known_resources())
    )
    # AC-0.4.2: resources in cfg plus those known to the reader that cfg no longer has.
    resources = sorted(set(view.audit_versions) | known)
    audited: dict[str, AuditedVersion | None] = {
        r: _call(f"audit log reader last_audited({r})", reader.last_audited, r)
        for r in resources
    }

    if all(a is None for a in audited.values()):
        log.warning(
            "ACTIVATION STORE IS MISSING and the audit log knows none of the %d config "
            "resources. This looks like a first start or a wiped state directory. "
            "Refusing to activate unless started with the explicit --initialize flag.",
            len(resources),
        )
        if not initialize:
            raise InitializationRefused(
                "activation store missing and nothing audited; "
                "start with initialize=True (--initialize) to record the first activation"
            )

    plans: list[_Plan] = []
    audit_versions: dict[str, str | None] = {}
    explained_by: dict[str, str] = {}
    for r in resources:
        new = view.audit_versions.get(r)
        aud = audited[r]
        if aud is None:
            if new is None:  # unknown to cfg and to the log: nothing to say about it
                continue
            audit_versions[r] = new
            plans.append(
                _Plan(r, None, new, None)
            )  # true first activation of this resource
        elif aud.reason == REASON_STORE_MISSING and aud.version == new:
            # AC-0.5.1: an earlier attempt already emitted this event; do not emit again.
            audit_versions[r] = new
            explained_by[r] = aud.idempotency_key
        elif new is None and aud.version is None:
            # Removed resource whose removal is already audited: carry its key forward.
            audit_versions[r] = None
            explained_by[r] = aud.idempotency_key
        else:
            audit_versions[r] = new
            plans.append(
                _Plan(r, aud.version, new, aud.idempotency_key, REASON_STORE_MISSING)
            )
    return plans, audit_versions, explained_by


# traces: AC-0.1.2, AC-1.1.4 (lock, repair, read last or store-missing lookup, compute, emit, record)
def activate(
    view: AuditView,
    *,
    sink: AuditSink,
    store: ActivationStore,
    reader: AuditLogReader,
    identity: str,
    clock: Callable[[], datetime],
    initialize: bool,
    author_of: Callable[[str], str | None],
) -> Outcome:
    """Detect config changes, emit one event per change, record the activation.

    A record is written only if at least one event was emitted, except on the
    store-missing path, which always writes one record so the store exists again.
    Delivery is at least once: a retry after a failed record computes the same keys.
    """
    with store.lock():
        now = _call("clock", clock)
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ActivationError("clock must return a timezone-aware datetime")
        _call("audit sink repair_tail", sink.repair_tail)
        last = _call("activation store last_activated", store.last_activated)

        if last is None:
            plans, audit_versions, explained_by = _store_missing_path(
                view, reader, initialize
            )
        else:
            plans, audit_versions, explained_by = _normal_path(last, view)

        for plan in plans:
            key = idempotency_key(plan.resource, plan.old, plan.new, plan.prev_key)
            details: dict[str, Any] = {
                "old_version": plan.old,
                "new_version": plan.new,
                "new_value": view.audit_values.get(plan.resource)
                if plan.new is not None
                else None,
                "idempotency_key": key,
            }
            if plan.reason is not None:
                details["reason"] = plan.reason
            event = AuditEvent(
                user=identity,
                claimed_vcs_author=author_of(plan.resource),
                resource=plan.resource,
                action=schema.action_for(plan.resource),
                decision="allow",
                timestamp=now,
                details=details,
            )
            _call(f"audit sink emit({plan.resource})", sink.emit, event)
            explained_by[plan.resource] = key

        if not plans and last is not None:
            return Outcome(0, False)

        record = Activation(
            config_version=view.config_version,
            section_versions=view.section_versions,
            audit_versions=audit_versions,
            explained_by=explained_by,
            identity=identity,
            timestamp=now,
        )
        _call("activation store record", store.record, record)
        return Outcome(len(plans), True)

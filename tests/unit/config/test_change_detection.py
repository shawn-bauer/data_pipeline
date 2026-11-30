"""D-5 orchestration against fakes: tests 1-5, 7, 8 and 12 (AC-0.1.2), tombstones
(AC-0.4.1, AC-0.4.2), the retry skip (AC-0.5.1) and the initialize gate (AC-0.6.1).

Unit tests use the fakes, a temporary config directory and an injected clock.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pytest

from kras.config import schema
from kras.config.canonical import idempotency_key
from kras.config.change_detection import REASON_STORE_MISSING, AuditView, activate
from kras.config.types import (
    ActivationError,
    AuditedVersion,
    ConfigError,
    InitializationRefused,
    StoreCorrupt,
)
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import FIXED_NOW, copy_config, edit, fixed_clock, load
from tests.fakes.gitrepo import git, save

pytestmark = pytest.mark.unit

N_RESOURCES = len(schema.audit_resources())


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    return copy_config(tmp_path)


def keys_for(world: FakeWorld, resource: str) -> list[str]:
    return [
        e.details["idempotency_key"] for e in world.events if e.resource == resource
    ]


def snapshot(world: FakeWorld) -> tuple[int, int]:
    return len(world.events), len(world.records)


# ------------------------------------------------------------------ test 1: first activation


def test_first_activation_emits_one_event_per_resource_and_one_record(
    cfg: Path,
) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    loaded = load(world, cfg)
    assert len(world.events) == N_RESOURCES == len(world.records[0].audit_versions)
    assert {e.resource for e in world.events} == set(schema.audit_resources())
    for event in world.events:
        d = event.details
        assert d["old_version"] is None and "reason" not in d
        assert d["new_version"] == loaded.audit_versions[event.resource]
        assert d["new_value"] == loaded.audit_value(event.resource)
        assert d["idempotency_key"] == idempotency_key(
            event.resource, None, d["new_version"], None
        )
        assert event.decision == "allow"
        assert event.user == "svc-kras"
        assert event.timestamp == FIXED_NOW
    (record,) = world.records
    assert dict(record.audit_versions) == dict(loaded.audit_versions)
    assert dict(record.explained_by) == {
        e.resource: e.details["idempotency_key"] for e in world.events
    }
    assert record.config_version == loaded.version
    assert dict(record.section_versions) == dict(loaded.section_versions)
    assert record.identity == "svc-kras" and record.timestamp == FIXED_NOW


def test_event_actions_follow_the_resource_table(cfg: Path) -> None:
    # traces: AC-1.1.4
    world = FakeWorld()
    load(world, cfg)
    actions = {e.resource: e.action for e in world.events}
    assert actions["config:roles"] == "role_config_change"
    assert actions["config:budgets.backfill_approval"] == "backfill_approval_change"
    assert {
        a
        for r, a in actions.items()
        if r.startswith("config:") and r not in schema.NAMED_AUDIT_KEYS
    } == {"config_section_change"}


def test_order_is_lock_repair_read_emit_record_unlock(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    load(world, cfg)
    collapsed = [
        op for i, op in enumerate(world.ops) if i == 0 or op != world.ops[i - 1]
    ]
    assert collapsed == [
        "lock",
        "repair_tail",
        "last_activated",
        "known_resources",
        "last_audited",
        "emit",
        "record",
        "unlock",
    ]
    assert world.repair_calls == 1
    assert not world.lock_held


def test_initialize_gate_refuses_when_nothing_is_audited(
    cfg: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-0.6.1
    world = FakeWorld()
    with (
        caplog.at_level(logging.WARNING, logger="kras.config"),
        pytest.raises(InitializationRefused),
    ):
        load(world, cfg, initialize=False)
    assert (
        "ACTIVATION STORE IS MISSING" in caplog.text and "--initialize" in caplog.text
    )
    assert snapshot(world) == (0, 0)
    assert not world.lock_held


def test_initialize_true_logs_the_warning_and_activates(
    cfg: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-0.6.1
    world = FakeWorld()
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        load(world, cfg, initialize=True)
    assert "ACTIVATION STORE IS MISSING" in caplog.text
    assert snapshot(world) == (N_RESOURCES, 1)


def test_initialize_is_not_needed_when_the_store_exists(cfg: Path) -> None:
    # traces: AC-0.6.1
    world = FakeWorld()
    load(world, cfg)
    load(world, cfg, initialize=False)
    assert snapshot(world) == (N_RESOURCES, 1)


def test_initialize_is_not_needed_when_the_log_knows_the_resources(cfg: Path) -> None:
    # traces: AC-0.6.1
    world = FakeWorld()
    load(world, cfg)
    world.delete_store()
    load(world, cfg, initialize=False)  # store lost, but the audit log remembers
    assert snapshot(world) == (2 * N_RESOURCES, 1)


# ------------------------------------------------------------- test 2: partial then no change


def test_backfill_approval_change_emits_exactly_one_event(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    first = load(world, cfg)
    genesis = world.records[0]
    edit(cfg, "budgets.toml", "approved = false", "approved = true")
    edit(cfg, "budgets.toml", 'approved_by = ""', 'approved_by = "owner"')
    edit(cfg, "budgets.toml", 'approved_on = ""', 'approved_on = "2026-11-29"')
    second = load(world, cfg, initialize=False)

    new_events = world.events[N_RESOURCES:]
    assert [(e.resource, e.action) for e in new_events] == [
        ("config:budgets.backfill_approval", "backfill_approval_change")
    ]
    (event,) = new_events
    assert (
        event.details["old_version"]
        == first.audit_versions["config:budgets.backfill_approval"]
    )
    assert (
        event.details["new_version"]
        == second.audit_versions["config:budgets.backfill_approval"]
    )
    assert '"approved":true' in event.details["new_value"]
    assert len(world.records) == 2
    record = world.records[1]
    for r in schema.audit_resources():
        if r != "config:budgets.backfill_approval":
            assert record.audit_versions[r] == genesis.audit_versions[r]
            assert record.explained_by[r] == genesis.explained_by[r]
    assert (
        record.explained_by["config:budgets.backfill_approval"]
        == event.details["idempotency_key"]
    )
    assert record.config_version == second.version != genesis.config_version


def test_restart_with_no_change_emits_nothing_and_writes_no_record(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    load(world, cfg)
    edit(cfg, "budgets.toml", "approved = false", "approved = true")
    edit(cfg, "budgets.toml", 'approved_by = ""', 'approved_by = "owner"')
    edit(cfg, "budgets.toml", 'approved_on = ""', 'approved_on = "2026-11-29"')
    load(world, cfg, initialize=False)
    before = snapshot(world)
    load(world, cfg, initialize=False)
    load(world, cfg, initialize=False)
    assert snapshot(world) == before


def test_roles_change_emits_one_role_config_change(cfg: Path) -> None:
    # traces: AC-1.1.4
    world = FakeWorld()
    load(world, cfg)
    edit(cfg, "access.toml", '["search", "read_content"]', '["search"]')
    load(world, cfg, initialize=False)
    new = world.events[N_RESOURCES:]
    assert [(e.resource, e.action) for e in new] == [
        ("config:roles", "role_config_change")
    ]
    assert "config:access" not in {
        e.resource for e in new
    }  # no double event for one edit
    load(world, cfg, initialize=False)
    assert len(world.events) == N_RESOURCES + 1  # no change, no event


def test_section_change_emits_one_config_section_change(cfg: Path) -> None:
    # traces: AC-1.1.4
    world = FakeWorld()
    load(world, cfg)
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 80")
    load(world, cfg, initialize=False)
    (event,) = world.events[N_RESOURCES:]
    assert (event.resource, event.action) == (
        "config:retrieval",
        "config_section_change",
    )
    assert '"rrf_k":80' in event.details["new_value"]


# ----------------------------------------------------------------------- test 3: sink failure


def test_sink_failure_stops_startup_and_leaves_the_store_unchanged(cfg: Path) -> None:
    # traces: AC-1.1.4
    world = FakeWorld()
    load(world, cfg)
    records_before = list(world.records)
    edit(cfg, "access.toml", '["search", "read_content"]', '["search"]')
    world.fail_emit_at = {world.emit_calls}
    with pytest.raises(ActivationError, match="audit sink emit"):
        load(world, cfg, initialize=False)
    assert world.records == records_before
    assert not world.lock_held
    world.fail_emit_at = set()
    load(
        world, cfg, initialize=False
    )  # the unaudited change activates only once audited
    assert len(world.records) == 2


def test_sink_failure_on_first_activation_records_nothing(cfg: Path) -> None:
    world = FakeWorld(fail_emit_at={0})
    with pytest.raises(ActivationError):
        load(world, cfg)
    assert world.records == []


def test_sink_failure_midway_records_nothing(cfg: Path) -> None:
    world = FakeWorld(fail_emit_at={5})
    with pytest.raises(ActivationError):
        load(world, cfg)
    assert world.records == [] and len(world.events) == 5


# --------------------------------------------------------------------- test 4: record failure


def test_record_failure_stops_startup_and_restart_emits_the_same_keys(
    cfg: Path,
) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    load(world, cfg)
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 80")
    world.fail_record = True
    with pytest.raises(ActivationError, match="activation store record"):
        load(world, cfg, initialize=False)
    first_attempt = keys_for(world, "config:retrieval")
    assert len(first_attempt) == 2  # genesis plus the unrecorded change
    world.fail_record = False
    load(world, cfg, initialize=False)
    keys = keys_for(world, "config:retrieval")
    assert keys[1] == keys[2]  # at-least-once delivery: same key, consumers deduplicate
    assert len(world.records) == 2


# ------------------------------------------------------------------------- test 5: revert


def test_revert_gives_distinct_keys(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    load(world, cfg)
    for old, new in [("15", "20"), ("20", "15"), ("15", "20")]:
        edit(
            cfg,
            "access.toml",
            f"token_lifespan_minutes = {old}",
            f"token_lifespan_minutes = {new}",
        )
        load(world, cfg, initialize=False)
    keys = keys_for(world, "config:access")
    assert len(keys) == 4 and len(set(keys)) == 4
    versions = [
        (e.details["old_version"], e.details["new_version"])
        for e in world.events
        if e.resource == "config:access"
    ]
    assert versions[1] == versions[3]  # the same A->B transition twice ...
    assert (
        keys[1] != keys[3]
    )  # ... yet a different key, because it chains on the last key


# ---------------------------------------------------------------------- test 7: store missing


def test_store_missing_emits_reason_events_chained_on_the_last_keys(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    loaded = load(world, cfg)
    genesis_keys = {e.resource: e.details["idempotency_key"] for e in world.events}
    world.delete_store()
    load(world, cfg, initialize=False)
    new_events = world.events[N_RESOURCES:]
    assert len(new_events) == N_RESOURCES
    all_keys_before = set(genesis_keys.values())
    for event in new_events:
        d = event.details
        assert d["reason"] == REASON_STORE_MISSING
        assert (
            d["old_version"]
            == d["new_version"]
            == loaded.audit_versions[event.resource]
        )
        assert d["idempotency_key"] != genesis_keys[event.resource]
        assert d["idempotency_key"] not in all_keys_before
        assert d["idempotency_key"] == idempotency_key(
            event.resource,
            d["old_version"],
            d["new_version"],
            genesis_keys[event.resource],
        )
    assert len(world.records) == 1  # one record written
    before = snapshot(world)
    load(world, cfg, initialize=False)
    assert snapshot(world) == before  # a further restart emits zero events


def test_store_missing_with_a_changed_config_records_old_and_new(cfg: Path) -> None:
    world = FakeWorld()
    first = load(world, cfg)
    world.delete_store()
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 80")
    second = load(world, cfg, initialize=False)
    event = next(
        e for e in world.events[N_RESOURCES:] if e.resource == "config:retrieval"
    )
    assert event.details["old_version"] == first.audit_versions["config:retrieval"]
    assert event.details["new_version"] == second.audit_versions["config:retrieval"]
    assert event.details["reason"] == REASON_STORE_MISSING


def test_known_resources_absent_from_cfg_are_tombstoned_on_store_missing() -> None:
    # traces: AC-0.4.2
    world = FakeWorld()
    view = AuditView("sha256:c", {}, {"config:a": "sha256:a1"}, {"config:a": "{}"})
    run(world, view, initialize=True)
    # A resource the current code no longer knows, audited earlier:
    view_old = AuditView(
        "sha256:c",
        {},
        {"config:a": "sha256:a1", "config:legacy": "sha256:l1"},
        {"config:a": "{}", "config:legacy": "{}"},
    )
    world2 = FakeWorld()
    run(world2, view_old, initialize=True)
    world2.delete_store()
    outcome = run(world2, view, initialize=False)
    assert outcome.events_emitted == 2
    legacy = next(e for e in world2.events[2:] if e.resource == "config:legacy")
    assert legacy.details["old_version"] == "sha256:l1"
    assert legacy.details["new_version"] is None and legacy.details["new_value"] is None
    assert legacy.details["reason"] == REASON_STORE_MISSING
    record = world2.records[-1]
    assert record.audit_versions["config:legacy"] is None
    assert record.explained_by["config:legacy"] == legacy.details["idempotency_key"]


def test_already_tombstoned_resource_is_not_re_emitted_on_store_missing() -> None:
    # traces: AC-0.4.2
    world = FakeWorld()
    both = AuditView(
        "sha256:c",
        {},
        {"config:a": "sha256:a1", "config:legacy": "sha256:l1"},
        {"config:a": "{}", "config:legacy": "{}"},
    )
    only_a = AuditView("sha256:c", {}, {"config:a": "sha256:a1"}, {"config:a": "{}"})
    run(world, both, initialize=True)
    run(world, only_a)  # removal event (normal path)
    world.delete_store()
    outcome = run(world, only_a)
    legacy_events = [e for e in world.events if e.resource == "config:legacy"]
    assert len(legacy_events) == 2  # genesis and removal only
    assert outcome.events_emitted == 1  # only config:a gets its store-missing event
    last_removal_key = legacy_events[-1].details["idempotency_key"]
    assert world.records[-1].explained_by["config:legacy"] == last_removal_key
    assert world.records[-1].audit_versions["config:legacy"] is None


# ----------------------------------------------------- AC-0.5.1: store missing, record fails


def test_store_missing_record_failure_restart_adds_no_fresh_events(cfg: Path) -> None:
    # traces: AC-0.5.1
    world = FakeWorld()
    load(world, cfg)
    world.delete_store()
    world.fail_record = True
    with pytest.raises(ActivationError):
        load(world, cfg, initialize=False)
    assert len(world.events) == 2 * N_RESOURCES
    reason_keys = {
        e.resource: e.details["idempotency_key"] for e in world.events[N_RESOURCES:]
    }

    world.fail_record = False
    load(world, cfg, initialize=False)
    assert len(world.events) == 2 * N_RESOURCES  # no fresh events
    assert len(world.records) == 1  # exactly one record
    assert dict(world.records[0].explained_by) == reason_keys
    before = snapshot(world)
    load(world, cfg, initialize=False)
    assert snapshot(world) == before


def test_retry_skip_requires_the_version_to_still_match(cfg: Path) -> None:
    # traces: AC-0.5.1
    world = FakeWorld()
    load(world, cfg)
    world.delete_store()
    world.fail_record = True
    with pytest.raises(ActivationError):
        load(world, cfg, initialize=False)
    world.fail_record = False
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 80")  # config moved on meanwhile
    load(world, cfg, initialize=False)
    fresh = world.events[2 * N_RESOURCES :]
    assert [e.resource for e in fresh] == ["config:retrieval"]
    assert fresh[0].details["reason"] == REASON_STORE_MISSING


# --------------------------------------------------------------------- test 8: reader failure


def test_reader_failure_on_store_missing_path_stops_startup(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    load(world, cfg)
    world.delete_store()
    before = snapshot(world)
    world.fail_reader = True
    with pytest.raises(ActivationError, match="audit log reader"):
        load(world, cfg, initialize=False)
    assert snapshot(world) == (before[0], 0)  # nothing emitted, nothing recorded
    assert not world.lock_held


def test_reader_is_not_used_when_the_store_exists(cfg: Path) -> None:
    world = FakeWorld()
    load(world, cfg)
    world.fail_reader = True
    load(world, cfg, initialize=False)  # would raise if the reader were consulted


def test_corrupt_store_propagates_unwrapped(cfg: Path) -> None:
    world = FakeWorld(corrupt_store=True)
    with pytest.raises(StoreCorrupt):
        load(world, cfg)
    assert snapshot(world) == (0, 0)


# -------------------------------------------------------------------- tombstones (AC-0.4.1)


def run(world: FakeWorld, view: AuditView, *, initialize: bool = False):  # type: ignore[no-untyped-def]
    return activate(
        view,
        sink=world.sink,
        store=world.store,
        reader=world.reader,
        identity="svc",
        clock=fixed_clock,
        initialize=initialize,
        author_of=lambda r: None,
    )


def view_of(**versions: str | None) -> AuditView:
    present = {f"config:{k}": v for k, v in versions.items() if v is not None}
    return AuditView("sha256:cfg", {}, present, {r: "{}" for r in present})


def test_removal_keeps_a_tombstone_and_readd_chains_on_the_removal_key() -> None:
    # traces: AC-0.4.1
    world = FakeWorld()
    run(world, view_of(a="sha256:a1", legacy="sha256:l1"), initialize=True)
    genesis_key = keys_for(world, "config:legacy")[0]

    run(world, view_of(a="sha256:a1"))  # removal
    removal = world.events[-1]
    assert removal.resource == "config:legacy"
    assert (
        removal.details["old_version"] == "sha256:l1"
        and removal.details["new_version"] is None
    )
    assert removal.details["new_value"] is None
    record = world.records[-1]
    assert record.audit_versions["config:legacy"] is None  # tombstone kept
    assert record.explained_by["config:legacy"] == removal.details["idempotency_key"]

    emitted = len(world.events)
    run(world, view_of(a="sha256:a1"))  # nothing more to say about the removed resource
    assert len(world.events) == emitted

    run(world, view_of(a="sha256:a1", legacy="sha256:l1"))  # re-add the genesis value
    readd = world.events[-1]
    assert (
        readd.details["old_version"] is None
        and readd.details["new_version"] == "sha256:l1"
    )
    assert readd.details["idempotency_key"] != genesis_key
    assert readd.details["idempotency_key"] == idempotency_key(
        "config:legacy", None, "sha256:l1", removal.details["idempotency_key"]
    )


def test_iteration_covers_the_union_of_last_and_current_keys() -> None:
    # traces: AC-0.4.1
    world = FakeWorld()
    run(world, view_of(a="sha256:a1"), initialize=True)
    run(world, view_of(a="sha256:a1", b="sha256:b1"))  # new resource
    assert world.events[-1].details["old_version"] is None
    assert world.events[-1].resource == "config:b"
    run(world, view_of(b="sha256:b1"))  # a removed
    assert (
        world.events[-1].resource == "config:a"
        and world.events[-1].details["new_version"] is None
    )


def test_genesis_for_a_resource_the_log_has_never_seen_has_no_reason() -> None:
    # traces: AC-0.4.2
    world = FakeWorld()
    run(world, view_of(a="sha256:a1"), initialize=True)
    world.delete_store()
    run(world, view_of(a="sha256:a1", fresh="sha256:f1"))  # log knows a, not fresh
    fresh = next(e for e in world.events if e.resource == "config:fresh")
    assert fresh.details["old_version"] is None and "reason" not in fresh.details
    again = next(e for e in world.events[1:] if e.resource == "config:a")
    assert again.details["reason"] == REASON_STORE_MISSING


def test_reader_result_with_unaudited_removal_is_handled() -> None:
    world = FakeWorld()
    run(world, view_of(a="sha256:a1"), initialize=True)

    class OddReader:
        def known_resources(self) -> set[str]:
            return {"config:ghost"}

        def last_audited(self, resource: str) -> AuditedVersion | None:
            return None

    world.delete_store()
    outcome = activate(
        view_of(a="sha256:a1"),
        sink=world.sink,
        store=world.store,
        reader=OddReader(),
        identity="svc",
        clock=fixed_clock,
        initialize=True,
        author_of=lambda r: None,
    )
    assert (
        outcome.events_emitted == 1
    )  # ghost is unknown to cfg and to the log: skipped
    assert "config:ghost" not in world.records[-1].audit_versions


# ------------------------------------------------------------------------ misc orchestration


def test_naive_clock_is_refused_before_anything_is_written(cfg: Path) -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    with pytest.raises(ActivationError, match="timezone-aware"):
        load(world, cfg, clock=lambda: datetime(2026, 1, 1))
    assert snapshot(world) == (0, 0) and not world.lock_held


def test_failing_clock_is_an_activation_error(cfg: Path) -> None:
    # traces: AC-0.1.2
    def broken() -> datetime:
        raise RuntimeError("clock down")

    world = FakeWorld()
    with pytest.raises(ActivationError, match="clock failed") as info:
        load(world, cfg, clock=broken)
    assert isinstance(info.value, ConfigError)
    assert snapshot(world) == (0, 0) and not world.lock_held


def test_clock_returning_a_non_datetime_is_an_activation_error(cfg: Path) -> None:
    world = FakeWorld()
    with pytest.raises(ActivationError, match="timezone-aware"):
        load(world, cfg, clock=lambda: 12345)
    assert snapshot(world) == (0, 0)


def test_claimed_authors_are_resolved_before_the_lock_is_taken(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.5
    from kras.config import vcs

    world = FakeWorld()
    seen: list[tuple[bool, tuple[str, ...]]] = []
    real = vcs.claimed_authors

    def spy(root: Path, names: list[str]) -> dict[str, str | None]:
        seen.append((world.lock_held, tuple(names)))
        return real(root, names)

    monkeypatch.setattr(vcs, "claimed_authors", spy)
    load(world, cfg)
    assert len(seen) == 1  # once per load, not once per event
    lock_held, names = seen[0]
    assert lock_held is False
    assert names == tuple(sorted(set(names))) and "access.toml" in names


def test_genesis_record_failure_retry_emits_reason_events_then_converges(
    cfg: Path,
) -> None:
    # traces: AC-0.5.1
    world = FakeWorld(fail_record=True)
    with pytest.raises(ActivationError):
        load(world, cfg)  # genesis events emitted, record failed
    genesis = {e.resource: e.details["idempotency_key"] for e in world.events}
    assert len(genesis) == N_RESOURCES and world.records == []

    world.fail_record = False
    load(
        world, cfg, initialize=False
    )  # the log knows every resource: store-missing path
    retry = world.events[N_RESOURCES:]
    assert len(retry) == N_RESOURCES
    for event in retry:
        d = event.details
        assert d["reason"] == REASON_STORE_MISSING
        assert d["idempotency_key"] == idempotency_key(
            event.resource, d["old_version"], d["new_version"], genesis[event.resource]
        )
    assert len(world.records) == 1
    before = snapshot(world)
    load(world, cfg, initialize=False)
    assert snapshot(world) == before  # converged: zero events next start


def test_all_writes_happen_while_the_lock_is_held(cfg: Path) -> None:
    # traces: AC-0.2.2
    world = FakeWorld()  # the fakes raise AssertionError on any write without the lock
    load(world, cfg)
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 80")
    load(world, cfg, initialize=False)
    world.delete_store()
    load(world, cfg, initialize=False)
    assert world.ops.count("lock") == world.ops.count("unlock") == 3


def test_lock_is_released_when_activation_fails(cfg: Path) -> None:
    world = FakeWorld(fail_record=True)
    with pytest.raises(ActivationError):
        load(world, cfg)
    assert not world.lock_held
    world.fail_record = False
    # the genesis events were emitted but not recorded; the log now "knows" every resource
    load(world, cfg, initialize=False)
    assert len(world.records) == 1


# ---------------------------------------------------------------------- test 12: event fields


def test_user_is_the_runtime_identity_and_author_is_none_without_git(cfg: Path) -> None:
    # traces: AC-0.6.5
    world = FakeWorld()
    load(world, cfg, identity="svc-account")
    assert {e.user for e in world.events} == {"svc-account"}
    assert {e.claimed_vcs_author for e in world.events} == {None}


def test_claimed_vcs_author_is_present_when_git_metadata_exists(tmp_path: Path) -> None:
    # traces: AC-0.6.5
    git(tmp_path, "init", "-q")
    config = copy_config(tmp_path)
    save(tmp_path, "config", author="Alice Example")
    edit(config, "access.toml", '["search", "read_content"]', '["search"]')
    save(tmp_path, "narrow reader", author="Bob Builder")

    world = FakeWorld()
    load(world, config, identity="svc-account", allow_dirty=False)
    authors = {e.resource: e.claimed_vcs_author for e in world.events}
    assert authors["config:roles"] == "Bob Builder"  # access.toml: last touched by Bob
    assert authors["config:access"] == "Bob Builder"
    assert authors["config:budgets.backfill_approval"] == "Alice Example"
    assert authors["config:review"] == "Alice Example"
    assert {e.user for e in world.events} == {"svc-account"}  # never the claimed author


# --------------------------------------------------------- AC-0.6.6: canonicalization change


def test_canonicalization_change_emits_ordinary_events_and_fails_the_pinned_test(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.6
    import hashlib
    import json as _json

    from kras.config import canonical
    from tests.fakes.config_dirs import REPO_ROOT
    from tests.unit.config.test_canonical_pinned import PINNED_CONFIG_VERSION

    world = FakeWorld()
    load(world, cfg)

    def spaced(
        obj: object,
    ) -> str:  # a different canonicalization: spaces after separators
        text = _json.dumps(canonical._plain(obj), sort_keys=True, ensure_ascii=False)
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    monkeypatch.setattr(canonical, "sha256_version", spaced)
    changed = load(world, cfg, initialize=False)
    new = world.events[N_RESOURCES:]
    assert len(new) == N_RESOURCES  # every resource's version moved
    assert all("reason" not in e.details for e in new)  # no special reason
    assert {e.action for e in new} <= {
        "role_config_change",
        "backfill_approval_change",
        "config_section_change",
    }
    # The pinned-hash test is what catches such a change before it ships.
    pinned = load(FakeWorld(), REPO_ROOT / "tests" / "fixtures" / "config_pinned")
    assert pinned.version != PINNED_CONFIG_VERSION
    assert changed.version != PINNED_CONFIG_VERSION


# ------------------------------------------------------------------ round 4: mutation kills


def test_readd_of_removed_resource_while_store_missing_chains_on_removal() -> None:
    # traces: AC-0.4.2, AC-0.4.1
    world = FakeWorld()
    run(world, view_of(a="sha256:a1", legacy="sha256:l1"), initialize=True)
    run(world, view_of(a="sha256:a1"))  # removal
    removal_key = world.events[-1].details["idempotency_key"]
    assert world.events[-1].details["new_version"] is None
    world.delete_store()

    before = len(world.events)
    run(world, view_of(a="sha256:a1", legacy="sha256:l1"))
    # The store-missing path also re-emits the unchanged resource "a" (reason set); only
    # the re-added one is under test here.
    new = [e for e in world.events[before:] if e.resource == "config:legacy"]
    assert len(new) == 1
    d = new[0].details
    assert d["old_version"] is None and d["new_version"] == "sha256:l1"
    assert d["reason"] == "activation_store_missing"
    assert d["idempotency_key"] == idempotency_key(
        "config:legacy", None, "sha256:l1", removal_key
    )
    assert world.records[-1].audit_versions["config:legacy"] == "sha256:l1"


class _Reader:
    """A reader whose ``last_audited`` fails while ``known_resources`` works."""

    def known_resources(self) -> set[str]:
        return {"config:a"}

    def last_audited(self, resource: str) -> AuditedVersion | None:
        raise RuntimeError("log unreadable")


class _RepairFailingSink:
    def __init__(self, world: FakeWorld, exc: Exception) -> None:
        self._w, self._exc = world, exc

    def emit(self, event: object) -> None:  # pragma: no cover - must not be reached
        raise AssertionError("emit after a failed repair_tail")

    def repair_tail(self) -> None:
        self._w.require_lock("repair_tail")
        raise self._exc


def _activate_with(world: FakeWorld, **overrides: object) -> None:
    kwargs: dict[str, object] = {
        "sink": world.sink,
        "store": world.store,
        "reader": world.reader,
        "identity": "svc",
        "clock": fixed_clock,
        "initialize": True,
        "author_of": lambda r: None,
    }
    kwargs.update(overrides)
    activate(view_of(a="sha256:a1"), **kwargs)  # type: ignore[arg-type]


def test_last_audited_failure_is_an_activation_error_and_writes_nothing() -> None:
    # traces: AC-0.4.2
    world = FakeWorld()
    with pytest.raises(ActivationError, match="last_audited"):
        _activate_with(world, reader=_Reader())
    assert snapshot(world) == (0, 0) and not world.lock_held


def test_repair_tail_failure_is_wrapped_and_writes_nothing() -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    sink = _RepairFailingSink(world, RuntimeError("disk"))
    with pytest.raises(ActivationError, match="repair_tail"):
        _activate_with(world, sink=sink)
    assert snapshot(world) == (0, 0) and not world.lock_held


def test_repair_tail_store_corrupt_propagates_unwrapped() -> None:
    # traces: AC-0.1.2
    world = FakeWorld()
    sink = _RepairFailingSink(world, StoreCorrupt("torn"))
    with pytest.raises(StoreCorrupt):
        _activate_with(world, sink=sink)
    assert snapshot(world) == (0, 0) and not world.lock_held


def test_outcome_recorded_flag_per_path() -> None:
    # traces: AC-0.1.2, AC-0.5.1
    world = FakeWorld()
    view = view_of(a="sha256:a1")
    assert run(world, view, initialize=True).recorded is True
    assert run(world, view).recorded is False  # no-change restart writes no record
    world.delete_store()
    assert run(world, view).recorded is True  # store-missing event, then a record
    world.delete_store()
    skipped = run(world, view)  # retry skip: nothing emitted, record still written
    assert skipped.events_emitted == 0 and skipped.recorded is True

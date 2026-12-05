"""D-5 test 6: two real processes, real flock, a temp state dir (AC-0.1.3, AC-1.1.4).

The raw emitted count (events in config-events.jsonl, before any consumer dedupes) must be
exactly one per change, and exactly one new activation record must be written.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kras.config import schema
from tests.fakes.config_dirs import REPO_ROOT, edit
from tests.fakes.state import (
    ROLES_NEW,
    ROLES_OLD,
    audit_lines,
    file_world,
    load_files,
    store_records,
)

pytestmark = pytest.mark.unit

WORKER = REPO_ROOT / "tests" / "support" / "flock_worker.py"
N_RESOURCES = len(schema.audit_resources())


def worker_env(home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "LC_ALL": "C",
    }


def spawn(
    role: str, state: Path, config: Path, flags: Path, home: Path
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-I", str(WORKER), str(state), str(config), str(flags), role],
        cwd=str(flags),
        env=worker_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def run_pair(
    state: Path, config: Path, tmp_path: Path, home: Path
) -> tuple[Path, list[tuple[int, str]]]:
    flags = tmp_path / "flags"
    flags.mkdir()
    slow = spawn("slow", state, config, flags, home)
    deadline = time.monotonic() + 60
    while not (flags / "slow-in-lock").exists():
        assert slow.poll() is None, slow.communicate()
        assert time.monotonic() < deadline, "slow worker never took the lock"
        time.sleep(0.02)
    fast = spawn("fast", state, config, flags, home)  # starts while slow holds the lock
    results = []
    for proc in (slow, fast):
        _, err = proc.communicate(timeout=120)
        results.append((proc.returncode, err))
    return flags, results


def assert_fast_acquired_after_slow_released(flags: Path) -> None:
    """Ordering proof from shared-clock stamps; no duration is measured (AC-0.1.3)."""
    released = float((flags / "slow-released").read_text())
    acquired = float((flags / "fast-acquired").read_text())
    assert (flags / "fast-about-to-lock").exists()
    assert acquired >= released, f"fast got the lock {released - acquired:.3f}s early"


def test_two_processes_changing_the_same_resource_emit_exactly_one_event(
    state: Path, project: Path, tmp_path: Path, isolated_env: Path
) -> None:
    # traces: AC-0.1.3, AC-1.1.4
    world = file_world(state, project)
    load_files(world, project)  # first activation: N events, 1 record
    assert len(audit_lines(world.layout)) == N_RESOURCES
    edit(project, "access.toml", ROLES_OLD, ROLES_NEW)

    flags, results = run_pair(state, project, tmp_path, isolated_env)

    assert [rc for rc, _ in results] == [0, 0], results
    assert not [e for _, e in results if "Traceback" in e]
    events = audit_lines(world.layout)
    assert len(events) == N_RESOURCES + 1  # exactly one raw event for the one change
    assert events[-1]["resource"] == "config:roles"
    assert events[-1]["user"] == "svc-worker"
    records = store_records(world.layout)
    assert len(records) == 2  # the first activation and exactly one new record
    assert records[-1]["identity"] == "svc-worker"
    assert_fast_acquired_after_slow_released(flags)


def test_two_processes_on_a_fresh_state_dir_activate_exactly_once(
    state: Path, project: Path, tmp_path: Path, isolated_env: Path
) -> None:
    # traces: AC-0.1.3, AC-1.1.4
    world = file_world(state, project)  # creates the directories only

    flags, results = run_pair(state, project, tmp_path, isolated_env)

    assert [rc for rc, _ in results] == [0, 0], results
    assert not [e for _, e in results if "Traceback" in e]
    events = audit_lines(world.layout)
    assert len(events) == N_RESOURCES
    assert len({e["resource"] for e in events}) == N_RESOURCES
    assert all("reason" not in e["details"] for e in events)
    assert len(store_records(world.layout)) == 1
    assert_fast_acquired_after_slow_released(flags)

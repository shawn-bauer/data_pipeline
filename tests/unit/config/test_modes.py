"""AC-0.6.3: directories get 0700 and files 0600 on creation, whatever the umask."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.fakes.state import (
    FileWorld,
    file_world,
    load_files,
    mode_of,
    sample_event,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("umask", [0o000, 0o022, 0o077, 0o777])
def test_created_directories_and_files_have_exact_modes(
    umask: int, state: Path, project: Path, umask_restored: None
) -> None:
    # traces: AC-0.6.3
    os.umask(umask)
    world = file_world(state, project)
    load_files(world, project)
    assert mode_of(world.layout.config_dir) == 0o700
    assert mode_of(world.layout.audit_dir) == 0o700
    assert mode_of(world.layout.store_path) == 0o600
    assert mode_of(world.layout.lock_path) == 0o600
    assert mode_of(world.layout.audit_path) == 0o600


def test_the_state_dir_itself_is_never_chmoded(
    state: Path, project: Path, umask_restored: None
) -> None:
    # traces: AC-0.6.3
    state.chmod(0o750)
    file_world(state, project)
    assert mode_of(state) == 0o750


def test_preexisting_directories_and_files_keep_their_modes(
    state: Path, project: Path
) -> None:
    # traces: AC-0.6.3 (only creation sets the mode)
    (state / "config").mkdir(mode=0o750)
    (state / "config").chmod(0o750)
    (state / "audit").mkdir(mode=0o700)
    (state / "audit" / "config-events.jsonl").write_bytes(b"")
    (state / "audit" / "config-events.jsonl").chmod(0o640)
    world = file_world(state, project)
    with world.store.lock():
        world.sink.emit(sample_event())
    assert mode_of(world.layout.config_dir) == 0o750
    assert mode_of(world.layout.audit_path) == 0o640


def _torn(world: FileWorld) -> None:
    world.layout.audit_path.write_bytes(b'{"user":"x"')
    world.layout.audit_path.chmod(0o600)


@pytest.mark.parametrize("umask", [0o000, 0o777])
def test_torn_tail_copy_is_mode_0600_under_any_umask(
    umask: int, state: Path, project: Path, umask_restored: None
) -> None:
    # traces: AC-0.3.1, AC-0.6.3
    world = file_world(state, project)
    (state / "audit").mkdir(exist_ok=True)
    _torn(world)
    os.umask(umask)
    with world.store.lock():
        world.sink.repair_tail()
    (copy,) = state.glob("audit/config-events.jsonl.torn-*")
    assert mode_of(copy) == 0o600

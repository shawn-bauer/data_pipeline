"""D-5 test 10 and AC-0.6.2: location refusals (repo, symlink, writable, owner)."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from kras.config.file_store import FileActivationStore
from kras.config.state_files import (
    ActivationLock,
    StateLayout,
    StateLocationRefused,
    _open_checked,
    append_line,
    git_toplevel,
    read_bytes,
)
from tests.fakes.gitrepo import git
from tests.fakes.state import (
    event_line,
    file_world,
    make_state_dir,
    no_toplevel,
    prepare,
    sample_activation,
    sample_event,
)

pytestmark = pytest.mark.unit


def real(p: Path) -> str:
    return os.path.realpath(p)


# ----------------------------------------------------------------- inside the repository


def test_state_dir_under_the_config_roots_parent_is_refused(project: Path) -> None:
    # traces: AC-0.6.2
    inside = make_state_dir(project.parent, "state")
    with pytest.raises(StateLocationRefused) as exc:
        prepare(inside, project)
    assert str(exc.value) == (
        f"state directory {inside} is inside the repository ({real(project.parent)})"
    )
    assert list(inside.iterdir()) == []  # nothing was created


def test_state_dir_equal_to_the_project_root_is_refused(project: Path) -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused, match="is inside the repository"):
        prepare(project.parent, project)


def test_state_dir_reached_through_a_symlink_into_the_repo_is_refused(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    inside = make_state_dir(project.parent, "state")
    link = tmp_path / "link"
    link.symlink_to(inside)
    with pytest.raises(StateLocationRefused, match="is inside the repository"):
        prepare(link, project)


def test_state_dir_under_the_git_toplevel_is_refused(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    top = tmp_path / "toplevel"
    top.mkdir()
    state = make_state_dir(top, "state")
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project, toplevel=lambda _: Path(real(top)))
    assert str(exc.value) == (
        f"state directory {state} is inside the repository ({real(top)})"
    )


def test_state_dir_under_a_real_git_toplevel_is_refused(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    repo = tmp_path / "enclosing"
    repo.mkdir()
    git(repo, "init", "-q")
    # config root lives in the repo's sub directory; the state dir sits in the same repo
    # but outside config_root.parent
    nested = repo / "app" / "config"
    nested.parent.mkdir()
    os.rename(project, nested)
    state = make_state_dir(repo, "state")
    with pytest.raises(StateLocationRefused) as exc:
        StateLayout.prepare(state, nested)  # real git rev-parse
    assert str(exc.value) == (
        f"state directory {state} is inside the repository ({real(repo)})"
    )


def test_git_toplevel_is_none_outside_a_repository(tmp_path: Path) -> None:
    # traces: AC-0.6.2
    assert git_toplevel(tmp_path) is None


def test_git_toplevel_reports_the_work_tree(tmp_path: Path) -> None:
    # traces: AC-0.6.2
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    assert git_toplevel(repo) == Path(real(repo))


# ----------------------------------------------------------------------------- symlinks


def test_symlinked_state_dir_is_refused(project: Path, tmp_path: Path) -> None:
    # traces: AC-0.6.2
    target = make_state_dir(tmp_path, "real-state")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(link, project)
    assert str(exc.value) == f"{link} is a symlink"


@pytest.mark.parametrize("name", ["config", "audit"])
def test_symlinked_subdirectory_is_refused(
    name: str, state: Path, project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    elsewhere = make_state_dir(tmp_path, "elsewhere")
    (state / name).symlink_to(elsewhere)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project)
    assert str(exc.value) == f"{state / name} is a symlink"


@pytest.mark.parametrize(
    "rel",
    [
        "config/activations.jsonl",
        "config/activations.lock",
        "audit/config-events.jsonl",
    ],
)
def test_symlinked_state_file_is_refused(
    rel: str, state: Path, project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    (state / "config").mkdir(mode=0o700)
    (state / "audit").mkdir(mode=0o700)
    victim = tmp_path / "victim"
    victim.write_bytes(b"precious")
    (state / rel).symlink_to(victim)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project)
    assert str(exc.value) == f"{state / rel} is a symlink"
    assert victim.read_bytes() == b"precious"


def test_a_state_file_swapped_for_a_symlink_after_startup_is_not_followed(
    state: Path, project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2 (O_NOFOLLOW at use time, not only at startup)
    layout = prepare(state, project)
    store = FileActivationStore(layout)
    victim = tmp_path / "victim"
    victim.write_bytes(b"precious")
    layout.store_path.symlink_to(victim)
    with store.lock(), pytest.raises(StateLocationRefused, match="is a symlink"):
        store.record(sample_activation())
    assert victim.read_bytes() == b"precious"


# ------------------------------------------------------------------ group/world writable


@pytest.mark.parametrize("mode", [0o770, 0o720, 0o702, 0o777, 0o772])
def test_group_or_world_writable_state_dir_is_refused(
    mode: int, state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    state.chmod(mode)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project)
    assert str(exc.value) == (f"{state} is group- or world-writable (mode {mode:04o})")


@pytest.mark.parametrize("name", ["config", "audit"])
def test_group_writable_subdirectory_is_refused(
    name: str, state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    (state / name).mkdir(mode=0o700)
    (state / name).chmod(0o770)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project)
    assert str(exc.value) == f"{state / name} is group- or world-writable (mode 0770)"


@pytest.mark.parametrize(
    "rel",
    [
        "config/activations.jsonl",
        "config/activations.lock",
        "audit/config-events.jsonl",
    ],
)
def test_world_writable_state_file_is_refused(
    rel: str, state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    (state / "config").mkdir(mode=0o700)
    (state / "audit").mkdir(mode=0o700)
    (state / rel).write_bytes(b"")
    (state / rel).chmod(0o666)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project)
    assert str(exc.value) == f"{state / rel} is group- or world-writable (mode 0666)"


def test_a_file_made_writable_after_startup_is_refused_at_use(
    state: Path, project: Path
) -> None:
    # traces: AC-0.6.2 (checked on the open fd, not only at startup)
    world = file_world(state, project)
    with world.store.lock():
        world.sink.emit(sample_event())
    before = world.layout.audit_path.read_bytes()
    world.layout.audit_path.chmod(0o660)
    with world.store.lock(), pytest.raises(StateLocationRefused, match="writable"):
        world.sink.emit(sample_event("config:x"))
    assert world.layout.audit_path.read_bytes() == before
    assert before == event_line()


def test_read_only_for_group_and_world_is_accepted(state: Path, project: Path) -> None:
    # traces: AC-0.6.2 (only write bits are refused)
    state.chmod(0o755)
    layout = prepare(state, project)
    assert layout.root == state


# --------------------------------------------------------------------------- ownership


def fake_lstat_owned_by(target: Path, uid: int) -> Callable[[str], os.stat_result]:
    """Filesystem boundary fake: ``lstat`` reports ``uid`` as the owner of ``target``."""

    def lstat(path: str) -> os.stat_result:
        st = os.lstat(path)
        if path != str(target):
            return st
        fields = list(st)
        fields[stat.ST_UID] = uid
        return os.stat_result(fields)

    return lstat


def make_all(state: Path) -> None:
    (state / "config").mkdir(mode=0o700)
    (state / "audit").mkdir(mode=0o700)
    for rel in (
        "config/activations.jsonl",
        "config/activations.lock",
        "audit/config-events.jsonl",
    ):
        (state / rel).write_bytes(b"")
        (state / rel).chmod(0o600)


@pytest.mark.parametrize(
    "rel",
    [
        "",
        "config",
        "audit",
        "config/activations.jsonl",
        "config/activations.lock",
        "audit/config-events.jsonl",
    ],
)
def test_a_component_not_owned_by_the_euid_is_refused(
    rel: str, state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    make_all(state)
    target = state / rel if rel else state
    other = os.geteuid() + 1
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project, lstat=fake_lstat_owned_by(target, other))
    assert str(exc.value) == (
        f"{target} is owned by uid {other}, not uid {os.geteuid()}"
    )


def test_every_component_is_checked_against_the_injected_euid(
    state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused) as exc:
        prepare(state, project, euid=os.geteuid() + 7)
    assert str(exc.value) == (
        f"{state} is owned by uid {os.geteuid()}, not uid {os.geteuid() + 7}"
    )


def test_ownership_is_rechecked_on_the_open_fd_with_the_current_euid(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    layout = prepare(state, project)
    store = FileActivationStore(layout)
    monkeypatch.setattr(os, "geteuid", lambda: 1_000_000)
    with pytest.raises(StateLocationRefused) as exc:
        with store.lock():
            pass
    assert str(exc.value) == (f"{layout.lock_path} is not owned by uid 1000000")


# --------------------------------------------------------------------- missing / wrong type


def test_a_missing_state_dir_is_refused_not_created(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.4
    missing = tmp_path / "nope"
    with pytest.raises(StateLocationRefused) as exc:
        prepare(missing, project)
    assert str(exc.value) == (
        f"state directory {missing} does not exist; the image must pre-create it"
    )
    assert not missing.exists()


def test_a_state_dir_that_is_a_file_is_refused(project: Path, tmp_path: Path) -> None:
    # traces: AC-0.6.2
    f = tmp_path / "file"
    f.write_bytes(b"")
    f.chmod(0o600)
    with pytest.raises(StateLocationRefused) as exc:
        prepare(f, project)
    assert str(exc.value) == f"{f} is not a dir"


def test_a_good_layout_is_accepted_and_has_the_documented_paths(
    state: Path, project: Path
) -> None:
    # traces: AC-0.1.3
    layout = prepare(state, project)
    assert layout.store_path == state / "config" / "activations.jsonl"
    assert layout.lock_path == state / "config" / "activations.lock"
    assert layout.audit_path == state / "audit" / "config-events.jsonl"
    assert no_toplevel(state) is None


# ------------------------------------------------- git_toplevel hardening (AC-0.6.2)


def plant_enclosing_repo(tmp_path: Path, project: Path) -> tuple[Path, Path]:
    """A repo ABOVE the project whose config would run a marker-writing program.

    Returns (repo, marker). The program is wired as core.fsmonitor and core.hooksPath.
    """
    repo = tmp_path / "enclosing"
    repo.mkdir()
    git(repo, "init", "-q")
    marker = tmp_path / "marker"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\n")
    script.chmod(0o755)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("post-checkout", "post-index-change", "pre-commit"):
        (hooks / name).write_text(f"#!/bin/sh\necho hook >> {marker}\n")
        (hooks / name).chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(script))
    git(repo, "config", "core.hooksPath", str(hooks))
    nested = repo / "app" / "config"
    nested.parent.mkdir()
    os.rename(project, nested)
    return repo, marker


def test_the_state_dir_check_never_runs_a_program_from_the_enclosing_repo(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    # Regression guard: `rev-parse --show-toplevel` itself never runs fsmonitor or hooks, so
    # this passes even without the -c options (verified); the argv test below pins them.
    repo, marker = plant_enclosing_repo(tmp_path, project)
    nested = repo / "app" / "config"
    state = make_state_dir(tmp_path, "state")

    git(repo, "status")  # sanity: the planted config really runs a program
    assert marker.exists(), "the plant does not trigger; the test would prove nothing"
    marker.unlink()

    assert git_toplevel(nested.parent) == Path(real(repo))
    with pytest.raises(StateLocationRefused):  # the enclosing repo is found and refused
        StateLayout.prepare(make_state_dir(repo, "in-repo"), nested)
    StateLayout.prepare(state, nested)  # outside the repo: accepted
    assert not marker.exists()


def test_an_inherited_git_dir_does_not_redirect_the_toplevel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    git(elsewhere, "init", "-q")
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(elsewhere))
    assert git_toplevel(plain) is None  # not "elsewhere"
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    assert git_toplevel(repo) == Path(real(repo))


def test_git_toplevel_finds_a_repository_above_a_ceiling_free_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    repo = tmp_path / "r"
    (repo / "a" / "b").mkdir(parents=True)
    git(repo, "init", "-q")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo))  # inherited: scrubbed
    assert git_toplevel(repo / "a" / "b") == Path(real(repo))


def _fake_run(
    returncode: int, stderr: str = "", stdout: str = ""
) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: detected dubious ownership in repository at '/x'",
        "fatal: something else broke",
        "",
    ],
)
def test_a_git_failure_other_than_no_repository_is_logged_and_fails_safe(
    stderr: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.6.2
    monkeypatch.setattr(subprocess, "run", _fake_run(128, stderr))
    with caplog.at_level("DEBUG", logger="kras.config"):
        assert git_toplevel(tmp_path) is None
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "exit 128" in warnings[0].getMessage()
    assert "only the project directory is checked" in warnings[0].getMessage()


def test_not_a_git_repository_is_not_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.6.2
    monkeypatch.setattr(
        subprocess, "run", _fake_run(128, "fatal: not a git repository (or any parent)")
    )
    with caplog.at_level("DEBUG", logger="kras.config"):
        assert git_toplevel(tmp_path) is None
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize(
    "exc", [subprocess.TimeoutExpired("git", 5), FileNotFoundError("git")]
)
def test_git_not_runnable_or_timing_out_is_logged_and_fails_safe(
    exc: Exception,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.6.2
    def boom(*a: object, **k: object) -> None:
        raise exc

    monkeypatch.setattr(subprocess, "run", boom)
    with caplog.at_level("DEBUG", logger="kras.config"):
        assert git_toplevel(tmp_path) is None
    assert [r for r in caplog.records if r.levelname == "WARNING"]


def test_an_unknown_toplevel_still_applies_the_project_directory_check(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    monkeypatch.setattr(subprocess, "run", _fake_run(128, "fatal: dubious ownership"))
    inside = make_state_dir(project.parent, "state")
    with pytest.raises(StateLocationRefused, match="is inside the repository"):
        StateLayout.prepare(inside, project)  # real git_toplevel, faked git failure


def test_git_is_invoked_with_the_hardening_and_without_a_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    seen: dict[str, object] = {}

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen["argv"], seen["env"] = argv, kw["env"]
        return subprocess.CompletedProcess(argv, 0, str(tmp_path) + "\n", "")

    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    monkeypatch.setattr(subprocess, "run", run)
    git_toplevel(tmp_path)
    argv = seen["argv"]
    assert isinstance(argv, list)
    for option in (
        "core.fsmonitor=false",
        "core.hooksPath=" + os.devnull,
        "protocol.allow=never",
        "core.untrackedCache=false",
    ):
        assert option in argv
    env = seen["env"]
    assert isinstance(env, dict)
    assert "GIT_DIR" not in env and "GIT_CEILING_DIRECTORIES" not in env
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["LC_ALL"] == "C"


# ----------------------------------------------------------- FIFO swapped in (AC-0.6.2)


@pytest.mark.parametrize("op", ["read", "append", "lock"])
def test_a_fifo_in_place_of_a_state_file_is_refused_promptly(
    op: str, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    # Checks at prepare time use lstat; this is the race where the swap comes after them.
    # Without O_NONBLOCK the open (read, with no writer) or the fstat never gets reached.
    fifo = tmp_path / "state-file"
    os.mkfifo(fifo, 0o600)

    def hung(*_: object) -> None:
        raise AssertionError("opening a FIFO state file blocked")

    old = signal.signal(signal.SIGALRM, hung)
    signal.alarm(10)
    try:
        with pytest.raises(StateLocationRefused, match="is not a regular file"):
            if op == "read":
                read_bytes(fifo)
            elif op == "append":
                append_line(fifo, b"{}\n")
            else:
                with ActivationLock(fifo).hold():
                    pass
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_regular_state_files_are_opened_blocking(tmp_path: Path) -> None:
    # traces: AC-0.6.2
    path = tmp_path / "f"
    fd = _open_checked(path, os.O_RDWR, create=True)
    try:
        assert os.get_blocking(fd)
    finally:
        os.close(fd)

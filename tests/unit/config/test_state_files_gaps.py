"""Durability ordering, argument guards, lock ownership and fd hygiene of the state files.

AC-0.2.2 (append, lock, fsync order), AC-0.3.1 (torn copy before truncate),
AC-0.6.2 (location checks).
"""

from __future__ import annotations

import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kras.config.state_files import (
    LockNotHeld,
    StateLayout,
    StateLocationRefused,
    _open_checked,
    append_line,
    check_component,
)
from tests.fakes.state import (
    FileWorld,
    event_line,
    file_world,
    make_state_dir,
    no_toplevel,
    sample_activation,
    sample_event,
    store_line,
)

pytestmark = pytest.mark.unit

Event = tuple[str, str, bool]  # (op, path, is_directory)


class IoSpy:
    """Records open/fsync/ftruncate in call order, resolving fds to the path they were opened on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[Event] = []
        self._fds: dict[int, tuple[str, bool]] = {}
        real_open, real_fsync, real_ftruncate = os.open, os.fsync, os.ftruncate

        def spy_open(path: Any, flags: int, *a: Any, **k: Any) -> int:
            fd = real_open(path, flags, *a, **k)
            self._fds[fd] = (os.fspath(path), bool(flags & os.O_DIRECTORY))
            return fd

        def spy_fsync(fd: int) -> None:
            path, is_dir = self._fds.get(fd, ("?", False))
            self.events.append(("fsync", path, is_dir))
            real_fsync(fd)

        def spy_ftruncate(fd: int, length: int) -> None:
            path, _ = self._fds.get(fd, ("?", False))
            self.events.append(("ftruncate", path, False))
            real_ftruncate(fd, length)

        monkeypatch.setattr(os, "open", spy_open)
        monkeypatch.setattr(os, "fsync", spy_fsync)
        monkeypatch.setattr(os, "ftruncate", spy_ftruncate)

    def ops(self, op: str, path: Path) -> list[int]:
        """Indexes of ``op`` events on ``path``."""
        return [
            i for i, (o, p, _) in enumerate(self.events) if o == op and p == str(path)
        ]


@pytest.fixture
def world(state: Path, project: Path) -> FileWorld:
    return file_world(state, project)


# ------------------------------------------------------------ directory fsync on creation


def test_the_first_emit_fsyncs_the_audit_directory_after_creating_the_file(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.2.2
    spy = IoSpy(monkeypatch)
    audit_dir = world.layout.audit_dir
    with world.store.lock():
        world.sink.emit(sample_event("config:a"))
        world.sink.emit(sample_event("config:b"))
    dir_syncs = [
        i
        for i, (o, p, d) in enumerate(spy.events)
        if o == "fsync" and p == str(audit_dir) and d
    ]
    file_syncs = spy.ops("fsync", world.layout.audit_path)
    assert len(dir_syncs) == 1  # only when the file was created, not on the second emit
    assert len(file_syncs) == 2  # one per event
    assert (
        dir_syncs[0] < file_syncs[0]
    )  # the new name is durable before the first write


def test_creating_the_store_fsyncs_the_config_directory(
    world: FileWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.2.2
    spy = IoSpy(monkeypatch)
    config_dir = world.layout.config_dir
    with (
        world.store.lock()
    ):  # creates activations.lock, which already syncs the directory
        before = len(spy.events)
        world.store.record(sample_activation())
        world.store.record(sample_activation())
    after = spy.events[before:]
    assert world.layout.store_path.exists()
    dir_syncs = [e for e in after if e == ("fsync", str(config_dir), True)]
    assert len(dir_syncs) == 1  # the store file was created once


# ------------------------------------------------------------------ torn-tail ordering


@pytest.fixture(params=["store", "audit"])
def torn(
    request: pytest.FixtureRequest, world: FileWorld
) -> tuple[Path, Callable[[], None], bytes]:
    if request.param == "store":
        path, line = world.layout.store_path, store_line()

        def repair() -> None:
            world.store.last_activated()

    else:
        path, line = world.layout.audit_path, event_line()

        def repair() -> None:
            world.sink.repair_tail()

    path.write_bytes(line + b'{"half')
    path.chmod(0o600)
    return path, repair, line


def test_the_copy_and_its_directory_are_fsynced_before_the_truncate(
    torn: tuple[Path, Callable[[], None], bytes],
    world: FileWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # traces: AC-0.3.1
    path, repair, _ = torn
    spy = IoSpy(monkeypatch)
    with world.store.lock():
        repair()
    (copy,) = path.parent.glob(f"{path.name}.torn-*")
    (cut,) = spy.ops("ftruncate", path)
    copy_sync = spy.ops("fsync", copy)
    dir_sync = [
        i for i, e in enumerate(spy.events) if e == ("fsync", str(path.parent), True)
    ]
    assert len(copy_sync) == 1
    # (the store's lock file creation also synced the directory earlier; look between)
    assert [i for i in dir_sync if copy_sync[0] < i < cut]


def test_the_truncated_file_is_fsynced_once_right_after_the_truncate(
    torn: tuple[Path, Callable[[], None], bytes],
    world: FileWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # traces: AC-0.3.1
    path, repair, line = torn
    spy = IoSpy(monkeypatch)
    with world.store.lock():
        repair()
    (cut,) = spy.ops("ftruncate", path)
    assert spy.events[cut + 1] == ("fsync", str(path), False)
    assert [i for i in spy.ops("fsync", path) if i > cut] == [cut + 1]
    assert path.read_bytes() == line


# --------------------------------------------------------------------- append_line guard


@pytest.mark.parametrize("line", [b"{}", b"a\nb\n", b"\n\n", b"", b"x\n\n"])
def test_append_line_refuses_anything_but_one_newline_terminated_line(
    line: bytes, tmp_path: Path
) -> None:
    # traces: AC-0.2.2
    path = tmp_path / "f.jsonl"
    with pytest.raises(ValueError, match="exactly one line"):
        append_line(path, line)
    assert not path.exists()


# ----------------------------------------------------------------- lock ownership (thread)


def test_another_thread_cannot_write_while_this_thread_holds_the_lock(
    world: FileWorld,
) -> None:
    # traces: AC-0.2.2
    errors: list[BaseException] = []

    def attempt(call: Callable[[], None]) -> None:
        try:
            call()
        except BaseException as exc:
            errors.append(exc)

    with world.store.lock():
        for call in (
            lambda: world.sink.emit(sample_event()),
            lambda: world.store.record(sample_activation()),
            lambda: world.sink.repair_tail(),
            lambda: world.store.last_activated(),
        ):
            t = threading.Thread(target=attempt, args=(call,))
            t.start()
            t.join(10)
            assert not t.is_alive()
    assert [type(e) for e in errors] == [LockNotHeld] * 4
    assert not world.layout.audit_path.exists()
    assert not world.layout.store_path.exists()


# ------------------------------------------------------------------ lstat failures, fds


@pytest.mark.parametrize("rel", ["", "config", "audit"])
def test_an_lstat_permission_error_on_a_component_is_a_refusal(
    rel: str, state: Path, project: Path
) -> None:
    # traces: AC-0.6.2
    (state / "config").mkdir(mode=0o700)
    (state / "audit").mkdir(mode=0o700)
    target = state / rel if rel else state

    def lstat(path: str) -> os.stat_result:
        if path == str(target):
            raise PermissionError(13, "Permission denied")
        return os.lstat(path)

    with pytest.raises(StateLocationRefused) as exc:
        StateLayout.prepare(state, project, lstat=lstat, toplevel=no_toplevel)
    assert str(exc.value) == (f"cannot inspect {target}: [Errno 13] Permission denied")


def test_check_component_reports_a_non_missing_oserror_not_as_absent(
    tmp_path: Path,
) -> None:
    # traces: AC-0.6.2
    def lstat(_: str) -> os.stat_result:
        raise OSError(5, "Input/output error")

    with pytest.raises(StateLocationRefused, match="cannot inspect"):
        check_component(tmp_path, expect="dir", lstat=lstat)


def _fd_count() -> int:
    return len(os.listdir("/dev/fd"))


@pytest.mark.parametrize(
    "kind", ["world-writable", "fifo-read", "fifo-write", "directory"]
)
def test_a_refused_open_leaks_no_file_descriptor(kind: str, tmp_path: Path) -> None:
    # traces: AC-0.6.2
    path = tmp_path / "state-file"
    flags = os.O_RDONLY
    if kind == "world-writable":
        path.write_bytes(b"")
        path.chmod(0o666)
    elif kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path, 0o600)
        flags = os.O_WRONLY if kind == "fifo-write" else os.O_RDONLY
    mode_before = stat.S_IMODE(os.lstat(path).st_mode)  # whatever the umask made it
    for _ in range(3):  # warm any lazy fd users, then measure
        with pytest.raises(StateLocationRefused):
            _open_checked(path, flags, create=False)
    before = _fd_count()
    for _ in range(5):
        with pytest.raises(StateLocationRefused):
            _open_checked(path, flags, create=False)
    assert _fd_count() == before
    assert (
        stat.S_IMODE(os.lstat(path).st_mode) == mode_before
    )  # refusals changed nothing


# -------------------------------------------------------- raw path through a foreign symlink


def test_a_raw_state_path_under_the_project_is_refused_even_if_a_symlink_leads_out(
    project: Path, tmp_path: Path
) -> None:
    # traces: AC-0.6.2
    # Intended behaviour: the inside-the-repository check looks at the path as written as
    # well as at its real path. ``linkdir/state``, a link inside the project directory
    # (i.e. ``config_root.parent``), reads as being in the repository although ``linkdir``
    # points outside it; the operator must name the real location instead. Refusing is the fail-closed choice (a symlinked ancestor can be
    # re-pointed later), and nothing is created at either end.
    outside = tmp_path / "outside"
    outside.mkdir()
    real_state = make_state_dir(outside, "state")
    parent = Path(os.path.realpath(project.parent))
    link = parent / "linkdir"
    link.symlink_to(outside)
    try:
        raw = link / "state"
        assert os.path.realpath(raw) == str(real_state.resolve())
        with pytest.raises(StateLocationRefused) as exc:
            StateLayout.prepare(raw, project, toplevel=no_toplevel)
        assert str(exc.value) == (
            f"state directory {raw} is inside the repository ({parent})"
        )
        assert list(real_state.iterdir()) == []
        # the same directory named by its real path is outside and accepted
        StateLayout.prepare(real_state, project, toplevel=no_toplevel)
    finally:
        link.unlink()

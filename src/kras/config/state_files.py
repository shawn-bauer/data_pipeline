"""Shared file mechanics of the config state (design D-5 "Location and checks",
"Torn writes", "Order and failure modes").

Everything the file-backed store, sink and reader have in common lives here: resolving
and checking ``KRAS_STATE_DIR``, creating directories and files with fixed modes,
the activation lock, single-write appends, and torn-tail repair.

Security stance: state lives outside the repository, is owned by the service uid, is never
reached through a symlink and is never group- or world-writable. Any doubt refuses to
start (fail closed).
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import stat
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from kras.config import vcs
from kras.config.types import ConfigError, StoreCorrupt

log = logging.getLogger("kras.config")

ENV_STATE_DIR = "KRAS_STATE_DIR"
DIR_MODE = 0o700
FILE_MODE = 0o600
_UNSAFE_WRITE_BITS = stat.S_IWGRP | stat.S_IWOTH
_GIT_TIMEOUT_SECONDS = 5

LStat = Callable[[str], os.stat_result]
Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class StateLocationRefused(ConfigError):
    """``KRAS_STATE_DIR`` or something below it failed a location check (AC-0.6.2, D-5)."""


class LockNotHeld(RuntimeError):
    """A state file was written without holding the activation lock (AC-0.2.2)."""


# ------------------------------------------------------------------ location resolution


# traces: AC-0.6.2
def state_dir_from_environ(environ: Mapping[str, str]) -> Path:
    """The state directory named by ``KRAS_STATE_DIR``; unset, empty or relative refuses."""
    raw = environ.get(ENV_STATE_DIR)
    if raw is None:
        raise StateLocationRefused(f"{ENV_STATE_DIR} is not set")
    if raw == "":
        raise StateLocationRefused(f"{ENV_STATE_DIR} is empty")
    return _require_absolute(raw)


def _require_absolute(raw: str | os.PathLike[str]) -> Path:
    text = os.fspath(raw)
    if not text or not os.path.isabs(text):
        raise StateLocationRefused(
            f"{ENV_STATE_DIR} must be an absolute path, got {text!r}"
        )
    if ".." in Path(text).parts:
        raise StateLocationRefused(f"{ENV_STATE_DIR} must not contain '..': {text!r}")
    return Path(text)


def git_toplevel(start: Path) -> Path | None:
    """Real path of the git work tree containing ``start``, or None (no git, no repo).

    Only ``rev-parse --show-toplevel`` runs, with the same hardening as the VCS stamp
    (``vcs._BASE_HARDENING`` and ``vcs._git_env``, reused so the two cannot drift): no
    fsmonitor, hooks, attributes file or transport, inherited ``GIT_*`` variables dropped,
    no optional locks, no lazy fetch, no prompts. The one deliberate difference is the
    ceiling: ``_git_env`` pins ``GIT_CEILING_DIRECTORIES`` to stop discovery above the
    project, but this call exists to find an *enclosing* repository, so it is removed.

    Fails safe: None means "unknown", and ``StateLayout.prepare`` still applies its
    always-on ``realpath(config_root.parent)`` check. A failure other than "not a git
    repository" (timeout, dubious ownership, other non-zero exit) logs a warning.
    """
    env = vcs._git_env(start)
    env.pop("GIT_CEILING_DIRECTORIES", None)
    try:
        result = subprocess.run(
            [
                "git",
                *vcs._BASE_HARDENING,
                "-C",
                str(start),
                "rev-parse",
                "--show-toplevel",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning(
            "git rev-parse --show-toplevel could not run (%s: %s); the enclosing "
            "repository is unknown, only the project directory is checked",
            type(exc).__name__,
            exc,
        )
        return None
    top = result.stdout.strip()
    if result.returncode != 0 or not top:
        lines = result.stderr.strip().splitlines()
        first = lines[0] if lines else ""
        if "not a git repository" in first:
            log.debug("git: %s is not in a repository", start)
        else:
            log.warning(
                "git rev-parse --show-toplevel failed (exit %d: %s); the enclosing "
                "repository is unknown, only the project directory is checked",
                result.returncode,
                first or "no stderr",
            )
        return None
    return Path(os.path.realpath(top))


def _is_under(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def check_component(
    path: Path,
    *,
    expect: str,
    lstat: LStat = os.lstat,
    euid: int | None = None,
) -> bool:
    """Check one path component; False when it does not exist, otherwise refuse or True.

    Refuses a symlink, the wrong file type, any group/world write bit, and an owner other
    than the effective uid (D-5 "Startup refusal").
    """
    try:
        st = lstat(str(path))
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StateLocationRefused(f"cannot inspect {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise StateLocationRefused(f"{path} is a symlink")
    wanted = stat.S_ISDIR if expect == "dir" else stat.S_ISREG
    if not wanted(st.st_mode):
        raise StateLocationRefused(f"{path} is not a {expect}")
    if st.st_mode & _UNSAFE_WRITE_BITS:
        raise StateLocationRefused(
            f"{path} is group- or world-writable (mode {stat.S_IMODE(st.st_mode):04o})"
        )
    me = os.geteuid() if euid is None else euid
    if st.st_uid != me:
        raise StateLocationRefused(f"{path} is owned by uid {st.st_uid}, not uid {me}")
    return True


@dataclass(frozen=True)
class StateLayout:
    """Checked paths of the config state (D-5 "Paths")."""

    root: Path
    config_dir: Path
    store_path: Path
    lock_path: Path
    audit_dir: Path
    audit_path: Path

    # traces: AC-0.6.2, AC-0.6.3
    @classmethod
    def prepare(
        cls,
        state_dir: str | os.PathLike[str],
        config_root: Path,
        *,
        lstat: LStat = os.lstat,
        euid: int | None = None,
        toplevel: Callable[[Path], Path | None] = git_toplevel,
    ) -> StateLayout:
        """Refuse unsafe locations, create ``config/`` and ``audit/`` (0700), return paths.

        ``KRAS_STATE_DIR`` itself must already exist (the image pre-creates the mount
        point, AC-0.6.4); only the directories below it are created here.
        """
        root = _require_absolute(state_dir)
        real_root = Path(os.path.realpath(root))
        project = Path(os.path.realpath(Path(config_root).parent))
        forbidden = [project]
        top = toplevel(project)
        if top is not None:
            forbidden.append(top)
        for base in forbidden:
            if _is_under(real_root, base) or _is_under(root, base):
                raise StateLocationRefused(
                    f"state directory {root} is inside the repository ({base})"
                )

        kw = {"lstat": lstat, "euid": euid}
        if not check_component(root, expect="dir", **kw):  # type: ignore[arg-type]
            raise StateLocationRefused(
                f"state directory {root} does not exist; the image must pre-create it"
            )
        layout = cls(
            root=root,
            config_dir=root / "config",
            store_path=root / "config" / "activations.jsonl",
            lock_path=root / "config" / "activations.lock",
            audit_dir=root / "audit",
            audit_path=root / "audit" / "config-events.jsonl",
        )
        for directory in (layout.config_dir, layout.audit_dir):
            _ensure_dir(directory)
            check_component(directory, expect="dir", **kw)  # type: ignore[arg-type]
        for file in (layout.store_path, layout.lock_path, layout.audit_path):
            check_component(file, expect="file", **kw)  # type: ignore[arg-type]
        return layout


def _ensure_dir(path: Path) -> None:
    """Create ``path`` with mode 0700 regardless of umask; leave an existing one alone."""
    try:
        os.mkdir(path, DIR_MODE)
    except FileExistsError:
        return
    os.chmod(path, DIR_MODE)  # the umask can only have removed bits; make it exact
    _fsync_dir(path.parent)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as exc:
        log.debug("fsync of directory %s failed: %s", path, exc)
    finally:
        os.close(fd)


# -------------------------------------------------------------------------- file opens


def _check_fd(fd: int, path: Path) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise StateLocationRefused(f"{path} is not a regular file")
    if st.st_mode & _UNSAFE_WRITE_BITS:
        raise StateLocationRefused(f"{path} is group- or world-writable")
    if st.st_uid != os.geteuid():
        raise StateLocationRefused(f"{path} is not owned by uid {os.geteuid()}")


def _open_checked(path: Path, flags: int, *, create: bool) -> int:
    """Open without following symlinks; a created file gets mode 0600 whatever the umask.

    Opened ``O_NONBLOCK`` so a FIFO swapped in for a state file cannot hang the open; the
    flag is cleared once ``fstat`` has shown a regular file (it has no effect on those, but
    callers should get an ordinary blocking descriptor).
    """
    base = flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    created = False
    fd = -1
    if create:
        try:
            fd = os.open(path, base | os.O_CREAT | os.O_EXCL, FILE_MODE)
            created = True
        except FileExistsError:
            fd = -1
    try:
        if fd < 0:
            fd = os.open(path, base)
        if created:
            os.fchmod(fd, FILE_MODE)
        _check_fd(fd, path)
        os.set_blocking(fd, True)
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        if exc.errno == errno.ELOOP:
            raise StateLocationRefused(f"{path} is a symlink") from exc
        if exc.errno == errno.ENXIO:  # write-only open of a FIFO with no reader
            raise StateLocationRefused(f"{path} is not a regular file") from exc
        raise
    except StateLocationRefused:
        os.close(fd)
        raise
    if created:
        _fsync_dir(path.parent)
    return fd


def read_bytes(path: Path) -> bytes | None:
    """All bytes of ``path``, or None when it does not exist."""
    try:
        fd = _open_checked(path, os.O_RDONLY, create=False)
    except FileNotFoundError:
        return None
    try:
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


# traces: AC-0.2.2
def append_line(path: Path, line: bytes) -> None:
    """Append one committed line: a single ``write()`` on an ``O_APPEND`` fd, then fsync.

    ``line`` must be exactly one line ending in ``"\\n"``. A short write raises; the file
    then ends in a torn tail that the next startup repairs.
    """
    if not line.endswith(b"\n") or line.count(b"\n") != 1:
        raise ValueError("a state line must be exactly one line ending in a newline")
    fd = _open_checked(path, os.O_WRONLY | os.O_APPEND, create=True)
    try:
        written = os.write(fd, line)
        if written != len(line):
            raise OSError(
                errno.EIO, f"short write to {path}: {written} of {len(line)} bytes"
            )
        os.fsync(fd)
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------- the lock


class ActivationLock:
    """Exclusive ``fcntl.flock`` on ``activations.lock``; not re-entrant (AC-0.1.3)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._held_by: int | None = None

    def held(self) -> bool:
        return self._held_by == threading.get_ident()

    # traces: AC-0.2.2
    def require_held(self, what: str) -> None:
        if not self.held():
            raise LockNotHeld(f"{what} requires the activation lock to be held")

    @contextmanager
    def hold(self) -> Iterator[None]:
        if self.held():
            raise LockNotHeld("the activation lock is not re-entrant")
        fd = _open_checked(self._path, os.O_RDWR, create=True)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._held_by = threading.get_ident()
            try:
                yield
            finally:
                self._held_by = None
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


# ------------------------------------------------------------------- torn-tail repair


def _fails_json(tail: bytes) -> bool:
    try:
        json.loads(tail.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return True
    return False


def split_lines(data: bytes, path: Path) -> list[bytes]:
    """Committed lines of ``data``; the caller has repaired the tail already."""
    if not data:
        return []
    if not data.endswith(b"\n"):
        raise StoreCorrupt(f"{path.name} ends without a newline (run repair first)")
    return data[:-1].split(b"\n")


def _copy_torn(path: Path, tail: bytes, clock: Clock) -> Path:
    stamp = clock().astimezone(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    copy = path.with_name(f"{path.name}.torn-{stamp}")
    fd = -1
    try:
        fd = os.open(
            copy,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            FILE_MODE,
        )
        os.fchmod(fd, FILE_MODE)
        if os.write(fd, tail) != len(tail):
            raise OSError(errno.EIO, "short write of the torn-tail copy")
        os.fsync(fd)
    except OSError:
        if fd >= 0:
            os.close(fd)
            fd = -1
            try:
                os.unlink(copy)
            except OSError as exc:
                log.warning("could not remove partial torn-tail copy %s: %s", copy, exc)
        raise
    finally:
        if fd >= 0:
            os.close(fd)
    _fsync_dir(copy.parent)
    return copy


# traces: AC-0.2.1, AC-0.3.1, AC-0.3.2
def repair_torn_tail(
    path: Path,
    validate_line: Callable[[bytes], None],
    *,
    clock: Clock = utc_now,
) -> int:
    """Validate ``path`` and remove a torn tail; return the bytes removed.

    Every committed line must pass ``validate_line`` (which raises ``ValueError``), else
    ``StoreCorrupt``. Bytes after the last newline that fail to parse as JSON are a write cut
    off by a crash: they are copied to ``<file>.torn-<UTC timestamp>`` (mode 0600), a warning
    is logged, and only then is the file truncated to the last newline. If the copy fails,
    nothing is truncated and ``StoreCorrupt`` is raised. A tail that does parse is kept
    fail-closed: ``StoreCorrupt`` with the file untouched. The caller holds the lock.
    """
    data = read_bytes(path)
    if not data:
        return 0
    cut = data.rfind(b"\n") + 1
    committed, tail = data[:cut], data[cut:]
    for number, line in enumerate(committed[:-1].split(b"\n") if committed else [], 1):
        try:
            validate_line(line)
        except ValueError as exc:
            raise StoreCorrupt(f"{path.name} line {number} is invalid: {exc}") from exc
    if not tail:
        return 0
    if not _fails_json(tail):
        raise StoreCorrupt(
            f"{path.name}: the final line parses but has no trailing newline; "
            "restore the file or move it aside"
        )
    try:
        copy = _copy_torn(path, tail, clock)
    except OSError as exc:
        raise StoreCorrupt(
            f"{path.name}: torn tail of {len(tail)} bytes could not be copied aside "
            f"({exc}); nothing was truncated"
        ) from exc
    log.warning(
        "torn tail of %s: %d bytes copied to %s, then truncated", path, len(tail), copy
    )
    fd = _open_checked(path, os.O_WRONLY, create=False)
    try:
        os.ftruncate(fd, cut)
        os.fsync(fd)
    finally:
        os.close(fd)
    return len(tail)

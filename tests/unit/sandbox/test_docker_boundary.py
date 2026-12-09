"""The real subprocess boundary of the harness, driven with the Python interpreter standing in
for the docker CLI (no Docker, no network), plus pins on the sandbox image (AC-2.5.2)."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kras.sandbox import harness
from kras.sandbox.harness import SandboxUnavailable, SubprocessDocker

ROOT = Path(__file__).resolve().parents[3]


def py() -> SubprocessDocker:
    return SubprocessDocker(executable=sys.executable)


# traces: AC-2.5.2
def test_collects_stdout_stderr_and_exit_code() -> None:
    code = "import sys; sys.stdout.write('out'); sys.stderr.write('err'); sys.exit(3)"
    res = py()(["-c", code], timeout=20, stdout_cap=1000)
    assert (res.returncode, res.stdout, res.stderr_tail) == (3, b"out", b"err")
    assert not res.timed_out
    assert not res.stdout_truncated


# traces: AC-2.5.3
def test_wall_clock_timeout_kills_the_process() -> None:
    res = py()(["-c", "import time; time.sleep(60)"], timeout=0.3, stdout_cap=1000)
    assert res.timed_out
    assert res.returncode is None


# traces: AC-2.5.3
def test_stdout_cap_stops_a_process_that_floods_output() -> None:
    code = "import sys\nwhile True: sys.stdout.buffer.write(b'x' * 65536); sys.stdout.flush()"
    res = py()(["-c", code], timeout=20, stdout_cap=100_000)
    assert res.stdout_truncated
    assert res.returncode is None
    assert len(res.stdout) <= 100_000


# traces: AC-2.5.2
def test_only_the_tail_of_stderr_is_kept() -> None:
    code = "import sys; sys.stderr.write('a' * 100000 + 'END')"
    res = py()(["-c", code], timeout=20, stdout_cap=10)
    assert res.stderr_tail.endswith(b"END")
    assert len(res.stderr_tail) <= harness.STDERR_TAIL


# traces: AC-2.5.2
def test_interrupt_in_the_wait_loop_kills_and_reaps_the_child_and_closes_pipes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    children: list[subprocess.Popen[bytes]] = []

    class Interruptible(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *a: object, **kw: object) -> None:
            super().__init__(*a, **kw)  # type: ignore[call-overload]
            children.append(self)

        def wait(self, timeout: float | None = None) -> int:
            if timeout is not None and not self.interrupted:
                self.interrupted = True
                raise KeyboardInterrupt  # what Ctrl-C does inside the wait loop
            return super().wait(timeout)

        interrupted = False

    monkeypatch.setattr(subprocess, "Popen", Interruptible)
    before = set(threading.enumerate())
    with pytest.raises(KeyboardInterrupt):
        py()(["-c", "import time; time.sleep(60)"], timeout=60, stdout_cap=1000)
    (child,) = children
    assert child.poll() is not None  # killed and reaped, not left running
    assert child.stdout is not None and child.stdout.closed
    assert child.stderr is not None and child.stderr.closed
    assert not [t for t in threading.enumerate() if t not in before and t.is_alive()]


# traces: AC-2.5.2
def test_pipes_are_closed_after_a_normal_call(monkeypatch: pytest.MonkeyPatch) -> None:
    children: list[subprocess.Popen[bytes]] = []

    class Recording(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *a: object, **kw: object) -> None:
            super().__init__(*a, **kw)  # type: ignore[call-overload]
            children.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    py()(["-c", "print('x')"], timeout=20, stdout_cap=1000)
    (child,) = children
    assert child.stdout is not None and child.stdout.closed
    assert child.stderr is not None and child.stderr.closed


# traces: AC-2.5.2
def test_missing_executable_is_sandbox_unavailable() -> None:
    with pytest.raises(SandboxUnavailable, match="cannot run docker"):
        SubprocessDocker(executable="/nonexistent/docker")(
            ["x"], timeout=1, stdout_cap=1
        )


# traces: AC-2.5.2
def test_no_docker_on_path_is_sandbox_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(SandboxUnavailable, match="not found"):
        SubprocessDocker()(["info"], timeout=1, stdout_cap=1)


# --- image pins ------------------------------------------------------------------------------

_FROM = re.compile(r"^FROM (\S+)", re.MULTILINE)


def _base(dockerfile: str) -> str:
    match = _FROM.search((ROOT / dockerfile).read_text())
    assert match is not None
    return match.group(1)


# traces: AC-2.5.2
def test_sandbox_image_uses_the_app_base_pinned_by_digest() -> None:
    sandbox_base = _base("docker/sandbox/Dockerfile")
    assert re.fullmatch(r"python:3\.11-slim@sha256:[0-9a-f]{64}", sandbox_base)
    assert sandbox_base == _base("docker/app/Dockerfile")


# traces: AC-2.5.2
def test_sandbox_image_runs_as_non_root_and_only_the_guest() -> None:
    text = (ROOT / "docker/sandbox/Dockerfile").read_text()
    assert re.search(r"^USER kras$", text, re.MULTILINE)
    assert 'ENTRYPOINT ["python", "-P", "-m", "kras.sandbox.guest"]' in text
    assert '--uid "${KRAS_UID}"' in text
    assert harness.SANDBOX_UID == 10001
    assert "ARG KRAS_UID=10001" in text

"""Parser sandbox harness: run a parser on an input file with no network (AC-2.5.2, AC-2.5.3).

Mechanism: one throw-away Docker container per input. macOS has no network namespace for plain
subprocesses, so the isolation is the container (on Docker Desktop: a Linux VM, so it is the
VM's kernel that enforces it):

* ``--pull never``: the image must already be built locally; an unbuilt tag fails with
  ``SandboxUnavailable`` instead of being pulled from a registry. The ID of the image that
  ran is returned in ``SandboxResult.image_id`` and stored in quarantine records
  (``observed["image_id"]``).
* ``--network none``: only a loopback interface exists, nothing can connect out, DNS fails
* ``--read-only`` root, a small ``noexec`` tmpfs for ``/tmp``, the input bind-mounted read-only
* ``--cap-drop ALL``, ``--security-opt no-new-privileges``, non-root uid 10001, ``--init``
* ``--memory`` (swap equal, so no swap), ``--pids-limit``, ``--cpus 1``, no core dumps
* ``--ulimit cpu=N:N+5``: the kernel sends SIGXCPU at N CPU-seconds (per process)
* wall-clock: the host kills the container after ``wall_seconds`` (includes container start)
* no logs kept (``--log-driver none``), no IPC namespace sharing, no host mounts but the input
  file (and an optional read-only directory of parser code)

The parser is named ``package.module:function`` and called as ``function(ParserInput) -> bytes``
inside the container (see ``kras.sandbox.limits.ParserInput`` for bounded gzip/zip reading and
``kras.sandbox.xml_safe`` for safe XML). Its output comes back on stdout in a frame
(``kras.sandbox.protocol``), capped at ``max_output_bytes``. A failure caused by the input is a
quarantine record written to the object store. A failure of the sandbox itself (Docker
missing, image missing, a container that never started, a daemon that failed) raises
``SandboxUnavailable``, and an operator error inside the container (parser not importable,
input unreadable by uid 10001, limits the image does not understand) raises
``SandboxConfigError``; neither quarantines anything. A retry that quarantines the same item
for the same reason in the same run is "already quarantined" (the first record is kept).

Limits of the isolation, stated plainly: this protects the host from a hostile *input* and from
a parser bug or exploit; it is not a defence against a deliberately malicious parser built to
escape containers (kernel or VM escapes are out of scope). The input file must be readable by
uid 10001 (on Linux hosts, world-readable; Docker Desktop on macOS maps ownership). Paths with
``,`` ``:`` or quotes are refused because they break the mount syntax. CPU time is counted
per process, so a parser that forks gets one budget per process (bounded by the pids limit and
by the wall clock).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kras.runner.objectstore import ObjectStore, safe_name
from kras.sandbox.limits import SandboxLimits
from kras.sandbox.protocol import (
    HEADER_SLACK,
    FrameError,
    decode_frame,
    sha256_file,
    sha256_hex,
    validate_parser_ref,
)
from kras.sandbox.quarantine import (
    QuarantineReason,
    QuarantineRecord,
    Scalar,
    clean_text,
    write_quarantine,
)

log = logging.getLogger(__name__)

DEFAULT_IMAGE = "kras/sandbox:dev"
SANDBOX_UID = 10001
INPUT_MOUNT = "/sandbox/input"
CODE_MOUNT = "/sandbox/code"
CPU_HARD_MARGIN_SECONDS = 5
SIGXCPU_EXIT = 128 + 24  # exit status of a process killed by SIGXCPU (via docker-init)
MANAGEMENT_TIMEOUT = 60.0
MANAGEMENT_STDOUT_CAP = 1024 * 1024
STDERR_TAIL = 2048
_SIGKILL_EXIT = 128 + 9
_SIGKILL_HINT = (
    " (SIGKILL: Docker reported no OOM kill and the host did not kill it; possibly memory"
    " pressure outside the container's own accounting)"
)
_DOCKER_FAILURE_EXITS = (125, 126, 127)  # docker itself failed / command not runnable
_ZERO_TIME = "0001-01-01"  # State.StartedAt of a container that never ran
_INSPECT_FORMAT = '{"State":{{json .State}},"Image":{{json .Image}}}'
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_CONTAINER_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
_BAD_PATH_CHARS = re.compile(r'[,:"\n\r]')


class SandboxUnavailable(RuntimeError):
    """The sandbox itself could not run (no Docker, missing image, create failed)."""


class SandboxIntegrityError(SandboxUnavailable):
    """The container read different bytes than the host hashed (or reported no hash at all):
    the file changed in between, the wrong file was mounted, or the image is stale. The result
    is not trusted and nothing is quarantined (the input is not proven to be at fault)."""


class SandboxConfigError(RuntimeError):
    """The parser could not be loaded inside the sandbox (operator error, not a bad input)."""


@dataclass(frozen=True)
class DockerOutcome:
    """Result of one docker CLI call."""

    returncode: int | None  # None: the call was killed (timeout or output cap)
    # a bytearray is handed over as is: no copy of a large output
    stdout: bytes | bytearray
    stdout_truncated: bool
    timed_out: bool
    stderr_tail: bytes


class DockerCli(Protocol):
    """Boundary: run ``docker <args>`` with a timeout and a stdout cap."""

    def __call__(
        self, args: Sequence[str], *, timeout: float, stdout_cap: int
    ) -> DockerOutcome: ...


class SubprocessDocker:
    """Real docker CLI. ``executable`` is overridable so the boundary itself can be tested."""

    def __init__(self, executable: str | None = None) -> None:
        self._executable = executable

    def __call__(
        self, args: Sequence[str], *, timeout: float, stdout_cap: int
    ) -> DockerOutcome:
        exe = self._executable or shutil.which("docker")
        if exe is None:
            raise SandboxUnavailable("docker CLI not found")
        try:
            proc = subprocess.Popen(  # argv list, never a shell
                [exe, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise SandboxUnavailable(f"cannot run docker: {exc}") from exc
        out = bytearray()
        err = bytearray()
        capped = threading.Event()

        def read_out() -> None:
            assert proc.stdout is not None
            while chunk := proc.stdout.read(64 * 1024):
                if len(out) + len(chunk) > stdout_cap:
                    out.extend(chunk[: max(stdout_cap - len(out), 0)])
                    capped.set()
                    return
                out.extend(chunk)

        def read_err() -> None:
            assert proc.stderr is not None
            while chunk := proc.stderr.read(8 * 1024):
                err.extend(chunk)
                del err[:-STDERR_TAIL]

        threads = [
            threading.Thread(target=read_out, daemon=True),
            threading.Thread(target=read_err, daemon=True),
        ]
        timed_out = False
        try:
            for t in threads:
                t.start()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    proc.wait(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    if capped.is_set():
                        proc.kill()
                        proc.wait()
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        proc.kill()
                        proc.wait()
                        break
        finally:
            # Also on KeyboardInterrupt or any error above: never leave the docker CLI running,
            # unreaped, with open pipes and reader threads.
            _reap(proc, threads)
        killed = timed_out or capped.is_set()
        # a reader that did not stop may still append, so a bytearray is not safe to hand over
        stuck = any(t.is_alive() for t in threads)
        return DockerOutcome(
            returncode=None if killed else proc.returncode,
            stdout=bytes(out) if stuck else out,  # no copy of a large output
            stdout_truncated=capped.is_set(),
            timed_out=timed_out,
            stderr_tail=bytes(err),
        )


def _reap(proc: subprocess.Popen[bytes], threads: Sequence[threading.Thread]) -> None:
    """Kill the child if it still runs, reap it, stop the readers and close the pipes."""
    if proc.poll() is None:
        proc.kill()
        proc.wait()
    for t in threads:
        if t.ident is not None:  # never started if start() itself failed
            t.join(timeout=5)
    # Closing a pipe while a reader is blocked on it could hang: close only when all stopped.
    if not any(t.is_alive() for t in threads):
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()


def create_args(
    *,
    name: str,
    image: str,
    input_path: Path,
    parser: str,
    limits: SandboxLimits,
    code_dir: Path | None = None,
) -> list[str]:
    """Arguments of ``docker create`` for one sandboxed parser run (pure, unit-tested)."""
    for label, path in (("input", input_path), ("code dir", code_dir)):
        if path is not None and _BAD_PATH_CHARS.search(str(path)):
            raise ValueError(f"{label} path contains characters unsupported in a mount")
    args = [
        "create",
        "--name", name,
        # Never pull: an unbuilt tag (kras/sandbox:dev is a Docker Hub namespace) must fail,
        # not fetch someone else's image and run it with the input mounted.
        "--pull", "never",
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", f"{SANDBOX_UID}:{SANDBOX_UID}",
        "--init",
        "--memory", str(limits.memory_bytes),
        "--memory-swap", str(limits.memory_bytes),
        "--pids-limit", str(limits.max_processes),
        "--cpus", "1",
        "--ulimit", f"cpu={limits.cpu_seconds}:{limits.cpu_seconds + CPU_HARD_MARGIN_SECONDS}",
        "--ulimit", "core=0",
        "--ulimit", "nofile=256:256",
        "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={limits.tmpfs_bytes}",
        "--ipc", "none",
        "--log-driver", "none",
        "--mount", f"type=bind,src={input_path},dst={INPUT_MOUNT},readonly",
    ]  # fmt: skip
    if code_dir is not None:
        args += ["--mount", f"type=bind,src={code_dir},dst={CODE_MOUNT},readonly"]
    args += [
        image,
        "--parser", validate_parser_ref(parser),
        "--limits-json", json.dumps(limits.to_dict(), sort_keys=True),
    ]  # fmt: skip
    return args


@dataclass(frozen=True)
class _Verdict:
    """What one container run amounted to: output (reason None) or a quarantine reason."""

    reason: QuarantineReason | None
    message: str = ""
    observed: dict[str, Scalar] = field(default_factory=dict)
    output: bytes | None = None
    image_id: str | None = None


@dataclass(frozen=True)
class SandboxResult:
    """Outcome for one input: parser output, or a quarantine record (already stored)."""

    item_id: str
    output: bytes | None
    quarantine: QuarantineRecord | None
    quarantine_key: str | None
    elapsed_ms: int
    # ``sha256:...`` of the image that ran; None if it could not be read
    image_id: str | None = None
    # hex SHA-256 of the input file as the host hashed it before the run (the container's own
    # hash matched it, or the run would have raised); lets a caller bind the output to a file
    input_sha256: str | None = None

    @property
    def ok(self) -> bool:
        return self.quarantine is None


class DockerSandbox:
    """Runs parsers in no-network containers and quarantines inputs that break a limit.

    ``clock`` and ``new_id`` are injected (timestamps, elapsed time and container names), so
    tests are deterministic. ``store`` receives quarantine records; it is required so that a
    failing input is never dropped silently.
    """

    def __init__(
        self,
        *,
        store: ObjectStore,
        clock: Callable[[], datetime],
        image: str = DEFAULT_IMAGE,
        limits: SandboxLimits | None = None,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex[:16],
        docker: DockerCli | None = None,
        code_dir: Path | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._image = image
        self.limits = limits or SandboxLimits()
        self._new_id = new_id
        self._docker: DockerCli = docker or SubprocessDocker()
        self._code_dir = code_dir

    # traces: AC-2.5.2, AC-2.5.3
    def run(
        self,
        parser: str,
        input_path: Path,
        *,
        item_id: str,
        run_id: str,
        stage: str,
    ) -> SandboxResult:
        """Run ``parser`` (``package.module:function``) on ``input_path`` in the sandbox."""
        validate_parser_ref(parser)
        safe_name(stage, "stage")
        safe_name(run_id, "run id")
        path = input_path.resolve(strict=True)
        if not path.is_file():
            raise ValueError(f"{input_path} is not a regular file")
        started = self._clock()
        size = path.stat().st_size
        if size > self.limits.max_input_bytes:
            return self._quarantined(
                QuarantineReason.SIZE_LIMIT,
                f"input over max_input_bytes={self.limits.max_input_bytes}",
                {"input_bytes": size},
                item_id=item_id, run_id=run_id, stage=stage,
                started=started, size=size, digest=None,
            )  # fmt: skip
        digest = sha256_file(path)
        name = f"kras-sbx-{self._new_id()}"
        if not _CONTAINER_ID.fullmatch(name):
            raise ValueError(f"unsafe container name {name!r}")
        args = create_args(
            name=name, image=self._image, input_path=path, parser=parser,
            limits=self.limits, code_dir=self._code_dir,
        )  # fmt: skip
        try:
            verdict = self._execute(name, args, digest)
        finally:
            self._remove(name)
        if verdict.reason is None:
            return SandboxResult(
                item_id, verdict.output, None, None, self._elapsed(started),
                verdict.image_id, digest,
            )  # fmt: skip
        return self._quarantined(
            verdict.reason, verdict.message, verdict.observed,
            item_id=item_id, run_id=run_id, stage=stage,
            started=started, size=size, digest=digest, image_id=verdict.image_id,
        )  # fmt: skip

    # -- internals ---------------------------------------------------------------------------

    def _execute(self, name: str, create: list[str], input_sha256: str) -> _Verdict:
        made = self._manage(create)
        if made.returncode != 0:
            raise SandboxUnavailable(f"docker create failed: {_text(made.stderr_tail)}")
        run = self._docker(
            ["start", "--attach", name],
            timeout=float(self.limits.wall_seconds),
            stdout_cap=self.limits.max_output_bytes + HEADER_SLACK,
        )
        if run.timed_out or run.stdout_truncated:
            self._kill(name)
        state, image_id = self._inspect(name)
        if run.timed_out:
            # A hung `docker start` on a container that never ran (or whose state cannot be
            # read) proves nothing about the input: raise before blaming it.
            _raise_if_never_started_or_unreadable(run, state)
            return _Verdict(
                QuarantineReason.TIME_LIMIT,
                f"parser over wall_seconds={self.limits.wall_seconds}",
                image_id=image_id,
            )
        if run.stdout_truncated:
            return _Verdict(
                QuarantineReason.OUTPUT_LIMIT,
                f"output over max_output_bytes={self.limits.max_output_bytes}",
                image_id=image_id,
            )
        if state.get("OOMKilled"):
            return _Verdict(
                QuarantineReason.MEMORY_LIMIT,
                f"parser killed for exceeding memory_bytes={self.limits.memory_bytes}",
                image_id=image_id,
            )
        exit_code = state.get("ExitCode", run.returncode)
        if exit_code == SIGXCPU_EXIT:
            return _Verdict(
                QuarantineReason.CPU_LIMIT,
                f"parser killed for exceeding cpu_seconds={self.limits.cpu_seconds}",
                image_id=image_id,
            )
        return self._from_frame(run, exit_code, state, image_id, input_sha256)

    def _from_frame(
        self,
        run: DockerOutcome,
        exit_code: object,
        state: dict[str, Any],
        image_id: str | None,
        input_sha256: str,
    ) -> _Verdict:
        try:
            header, payload = decode_frame(run.stdout)
        except FrameError as exc:
            # No result frame: before blaming the input, rule out that the container
            # never ran or that the daemon failed (those raise, and quarantine nothing).
            _raise_if_infrastructure(run, state)
            hint = _SIGKILL_HINT if exit_code == _SIGKILL_EXIT else ""
            return _Verdict(
                QuarantineReason.PARSER_ERROR,
                f"no valid result from the sandbox ({exc}); exit code {exit_code}{hint}; "
                f"stderr: {_text(run.stderr_tail)}",
                {"exit_code": exit_code if isinstance(exit_code, int) else None},
                image_id=image_id,
            )
        status = header["status"]
        if status == "config_error":
            raise SandboxConfigError(
                clean_text(str(header.get("message", "parser load failed")), 500)
            )
        if (
            status in ("ok", "quarantine")
            and header.get("input_sha256") != input_sha256
        ):
            # Not the file the host hashed (changed under us, wrong mount, stale image that
            # reports no hash): neither an output nor a quarantine verdict can be trusted.
            raise SandboxIntegrityError(
                "the container's hash of /sandbox/input does not match the host's "
                f"(host {input_sha256[:16]}..., container "
                f"{clean_text(str(header.get('input_sha256')), 16)}...)"
            )
        if status == "quarantine":
            return _Verdict(
                _reason(header.get("reason")),
                clean_text(str(header.get("message", ""))),
                _scalars(header.get("observed")),
                image_id=image_id,
            )
        if status == "ok" and _payload_matches(header, payload):
            # The one copy of the output: the frame is split by view, not by slicing.
            return _Verdict(None, output=bytes(payload), image_id=image_id)
        return _Verdict(
            QuarantineReason.PARSER_ERROR,
            f"sandbox result is inconsistent (status {status!r})",
            image_id=image_id,
        )

    def _quarantined(
        self,
        reason: QuarantineReason,
        message: str,
        observed: dict[str, Scalar],
        *,
        item_id: str,
        run_id: str,
        stage: str,
        started: datetime,
        size: int,
        digest: str | None,
        image_id: str | None = None,
    ) -> SandboxResult:
        elapsed = self._elapsed(started)
        extra: dict[str, Scalar] = {"elapsed_ms": elapsed}
        if image_id is not None:
            extra["image_id"] = image_id  # which image judged this input
        record = QuarantineRecord(
            item_id=item_id,
            stage=stage,
            run_id=run_id,
            reason=reason,
            message=message,
            timestamp=self._clock(),
            limits=self.limits.to_dict(),
            observed={**observed, **extra},
            input_bytes=size,
            input_sha256=digest,
        )
        key = write_quarantine(self._store, record)
        # %r: item ids can derive from remote data; repr escapes control characters.
        log.warning("quarantined %r (%s) at %s", item_id, reason.value, key)
        return SandboxResult(item_id, None, record, key, elapsed, image_id)

    def _elapsed(self, started: datetime) -> int:
        return max(int((self._clock() - started).total_seconds() * 1000), 0)

    def _manage(self, args: Sequence[str]) -> DockerOutcome:
        return self._docker(
            args, timeout=MANAGEMENT_TIMEOUT, stdout_cap=MANAGEMENT_STDOUT_CAP
        )

    def _kill(self, name: str) -> None:
        """Kill a container that outlived its budget. A failure is only logged: the container
        may have just exited by itself, and ``rm --force`` afterwards is the backstop."""
        out = self._manage(["kill", name])
        if out.returncode != 0:
            log.warning(
                "could not kill sandbox container %s: %s", name, _text(out.stderr_tail)
            )

    def _inspect(self, name: str) -> tuple[dict[str, Any], str | None]:
        """Container ``State`` (empty if unreadable) and the ID of the image it was made from."""
        out = self._manage(["inspect", "--format", _INSPECT_FORMAT, name])
        if out.returncode != 0:
            return {}, None
        try:
            doc = json.loads(out.stdout)
        except ValueError:
            return {}, None
        if not isinstance(doc, dict):
            return {}, None
        state = doc.get("State")
        image = doc.get("Image")
        return (
            state if isinstance(state, dict) else {},
            image if isinstance(image, str) and _IMAGE_ID.fullmatch(image) else None,
        )

    def _remove(self, name: str) -> None:
        try:
            out = self._manage(["rm", "--force", "--volumes", name])
        except SandboxUnavailable:
            log.warning("could not remove sandbox container %s", name)
            return
        if out.returncode != 0 and b"No such container" not in out.stderr_tail:
            log.warning("could not remove sandbox container %s", name)


def _raise_if_infrastructure(run: DockerOutcome, state: dict[str, Any]) -> None:
    """Called when the container produced no result frame. Raise ``SandboxUnavailable`` if the
    cause was the sandbox or the daemon rather than the input:

    * the container never started (``StartedAt`` is Docker's zero time): OCI or mount error,
      a bind source that vanished, a daemon that dropped between create and start;
    * Docker recorded a runtime ``Error`` for the container;
    * ``docker start`` exited 125-127 and nothing shows the container ran (a parser that
      itself exits 127 *after* starting is the parser's doing and is quarantined);
    * the state cannot be read at all (daemon gone, container removed): nothing proves the
      parser ever saw this input, so it is not blamed.
    """
    _raise_if_never_started_or_unreadable(run, state)
    error = _text(str(state.get("Error") or "").encode())
    if error:
        raise SandboxUnavailable(f"container runtime error: {error}")


def _raise_if_never_started_or_unreadable(
    run: DockerOutcome, state: dict[str, Any]
) -> None:
    """Raise ``SandboxUnavailable`` if the state is unreadable or shows the container never
    started. Shared by the no-frame path and the timeout path."""
    stderr = _text(run.stderr_tail)
    if not state:
        raise SandboxUnavailable(
            f"no result from the sandbox and the container state is unreadable "
            f"(docker start exit code {run.returncode}): {stderr}"
        )
    started = state.get("StartedAt")
    if str(started).startswith(_ZERO_TIME) or (
        started is None and run.returncode in _DOCKER_FAILURE_EXITS
    ):
        error = _text(str(state.get("Error") or "").encode())
        detail = f" ({error})" if error else ""
        raise SandboxUnavailable(f"sandbox container did not start{detail}: {stderr}")


def _text(raw: bytes) -> str:
    """Docker stderr or a runtime error, for a message: escaped (no log forging) and capped."""
    return clean_text(raw.decode("utf-8", errors="replace").strip(), 500)


def _reason(value: object) -> QuarantineReason:
    try:
        return QuarantineReason(str(value))
    except ValueError:
        return QuarantineReason.PARSER_ERROR


def _scalars(value: object) -> dict[str, Scalar]:
    if not isinstance(value, dict):
        return {}
    return {
        str(k): v
        for k, v in value.items()
        if isinstance(v, int | str) and not isinstance(v, bool)
    }


def _payload_matches(header: dict[str, Any], payload: memoryview) -> bool:
    size_ok = header.get("output_bytes") == len(payload)
    return size_ok and header.get("output_sha256") == sha256_hex(payload)

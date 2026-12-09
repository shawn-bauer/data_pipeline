"""Harness logic with the docker CLI faked at its boundary (AC-2.5.2, AC-2.5.3)."""

from __future__ import annotations

import json
import tracemalloc
from collections.abc import Callable, Sequence
from datetime import timedelta
from itertools import count
from pathlib import Path

import pytest

from kras.runner import InMemoryObjectStore, ObjectConflict
from kras.sandbox.harness import (
    CODE_MOUNT,
    INPUT_MOUNT,
    SIGXCPU_EXIT,
    DockerOutcome,
    DockerSandbox,
    SandboxConfigError,
    SandboxUnavailable,
    create_args,
)
from kras.sandbox.limits import SandboxLimits
from kras.sandbox.protocol import encode_frame, sha256_hex
from kras.sandbox.quarantine import QuarantineReason, quarantine_key
from tests.unit.sandbox.conftest import START, TickClock

PARSER = "pkg.mod:parse"
LIMITS = SandboxLimits(
    max_input_bytes=1000,
    wall_seconds=30,
    cpu_seconds=7,
    memory_bytes=64 * 1024 * 1024,
    max_output_bytes=5000,
)


def outcome(
    stdout: bytes = b"",
    *,
    rc: int | None = 0,
    truncated: bool = False,
    timed_out: bool = False,
    stderr: bytes = b"",
) -> DockerOutcome:
    return DockerOutcome(rc, stdout, truncated, timed_out, stderr)


# SHA-256 of the content of the ``input_file`` fixture below: the guest reports it in every
# ok and quarantine frame and the host compares it with its own hash of the mounted file.
INPUT_SHA256 = sha256_hex(b"<a/>")


def ok_frame(payload: bytes, input_sha256: str = INPUT_SHA256) -> bytes:
    return encode_frame(
        {
            "status": "ok",
            "output_bytes": len(payload),
            "output_sha256": sha256_hex(payload),
            "input_sha256": input_sha256,
        },
        payload,
    )


IMAGE_ID = "sha256:" + "ab" * 32
STARTED = "2026-12-08T09:00:01.5Z"
# what Docker reports as StartedAt for a container that never ran
NEVER_STARTED = "0001-01-01T00:00:00Z"


class FakeDocker:
    """Records every call; answers by subcommand.

    ``inspect`` answers like ``docker inspect --format '{"State":...,"Image":...}'``.
    """

    def __init__(
        self,
        run: DockerOutcome,
        *,
        state: dict[str, object] | None = None,
        create_rc: int = 0,
        rm_rc: int = 0,
        inspect_rc: int = 0,
        kill_rc: int = 0,
    ) -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, float]] = []
        self._run = run
        self._state = (
            state
            if state is not None
            else {"ExitCode": 0, "OOMKilled": False, "StartedAt": STARTED, "Error": ""}
        )
        self._create_rc = create_rc
        self._rm_rc = rm_rc
        self._inspect_rc = inspect_rc
        self._kill_rc = kill_rc

    def __call__(
        self, args: Sequence[str], *, timeout: float, stdout_cap: int
    ) -> DockerOutcome:
        self.calls.append(list(args))
        self.kwargs.append({"timeout": timeout, "stdout_cap": stdout_cap})
        doc = json.dumps({"State": self._state, "Image": IMAGE_ID}).encode()
        answers = {
            "create": outcome(
                rc=self._create_rc, stderr=b"no such image" if self._create_rc else b""
            ),
            "start": self._run,
            "inspect": outcome(doc)
            if not self._inspect_rc
            else outcome(rc=self._inspect_rc, stderr=b"Error: No such object"),
            "kill": outcome(
                rc=self._kill_rc, stderr=b"not running" if self._kill_rc else b""
            ),
            "rm": outcome(rc=self._rm_rc, stderr=b"boom" if self._rm_rc else b""),
        }
        return answers.get(args[0], outcome())

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def input_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.xml"
    path.write_bytes(b"<a/>")
    return path


def sandbox(
    docker: FakeDocker,
    clock: Callable[[], object],
    store: InMemoryObjectStore | None = None,
    **kw: object,
) -> tuple[DockerSandbox, InMemoryObjectStore]:
    store = store if store is not None else InMemoryObjectStore()
    ids = count(1)
    sbx = DockerSandbox(
        store=store,
        clock=clock,  # type: ignore[arg-type]
        limits=LIMITS,
        new_id=lambda: f"t{next(ids)}",
        docker=docker,
        **kw,  # type: ignore[arg-type]
    )
    return sbx, store


def run(sbx: DockerSandbox, path: Path, item_id: str = "item-1"):  # type: ignore[no-untyped-def]
    return sbx.run(PARSER, path, item_id=item_id, run_id="run-001", stage="pubmed")


# --- the container is created with every isolation flag (AC-2.5.2) --------------------------


# traces: AC-2.5.2
def test_container_has_no_network_and_is_locked_down(tmp_path: Path) -> None:
    args = create_args(
        name="kras-sbx-x",
        image="img:1",
        input_path=tmp_path / "f",
        parser=PARSER,
        limits=LIMITS,
    )
    pairs = {args[i]: args[i + 1] for i in range(len(args) - 1)}
    assert args[0] == "create"
    assert pairs["--network"] == "none"
    # An unbuilt tag must fail, never be pulled from a registry and run with inputs mounted.
    assert pairs["--pull"] == "never"
    assert pairs["--cap-drop"] == "ALL"
    assert pairs["--security-opt"] == "no-new-privileges"
    assert pairs["--user"] == "10001:10001"
    assert "--read-only" in args
    assert "--init" in args
    assert pairs["--ipc"] == "none"
    assert pairs["--log-driver"] == "none"
    assert pairs["--tmpfs"].startswith("/tmp:rw,noexec,nosuid,nodev,size=")
    # no privileged mode, no host namespaces, no extra capabilities, no published ports
    for forbidden in (
        "--privileged",
        "--cap-add",
        "--publish",
        "-p",
        "--pid",
        "--device",
    ):
        assert forbidden not in args


# traces: AC-2.5.3
def test_resource_limits_are_set_from_the_limits_object(tmp_path: Path) -> None:
    args = create_args(
        name="n", image="img:1", input_path=tmp_path / "f", parser=PARSER, limits=LIMITS
    )
    pairs = [(args[i], args[i + 1]) for i in range(len(args) - 1)]
    assert ("--memory", str(64 * 1024 * 1024)) in pairs
    assert ("--memory-swap", str(64 * 1024 * 1024)) in pairs  # no swap
    assert ("--pids-limit", str(LIMITS.max_processes)) in pairs
    assert ("--ulimit", "cpu=7:12") in pairs
    assert ("--ulimit", "core=0") in pairs
    assert ("--ulimit", "nofile=256:256") in pairs  # H16
    tmpfs = dict(pairs)["--tmpfs"]
    assert tmpfs.endswith(f"size={LIMITS.tmpfs_bytes}")  # H17
    assert ("--cpus", "1") in pairs
    assert args[-4:-2] == ["--parser", PARSER]
    assert SandboxLimits.from_dict(json.loads(args[-1])) == LIMITS


# traces: AC-2.5.2
def test_only_the_input_file_and_optional_code_dir_are_mounted_read_only(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    args = create_args(
        name="n", image="img:1", input_path=tmp_path / "f", parser=PARSER,
        limits=LIMITS, code_dir=code,
    )  # fmt: skip
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "--mount"]
    assert mounts == [
        f"type=bind,src={tmp_path / 'f'},dst={INPUT_MOUNT},readonly",
        f"type=bind,src={code},dst={CODE_MOUNT},readonly",
    ]
    assert "-v" not in args
    assert "--volume" not in args


# traces: AC-2.5.2
@pytest.mark.parametrize("bad", ["a,b", "a:b", 'a"b', "a\nb", "a\rb"])  # H2: CR
def test_paths_that_break_mount_syntax_are_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="mount"):
        create_args(
            name="n", image="i", input_path=tmp_path / bad, parser=PARSER, limits=LIMITS
        )


# traces: AC-2.5.2
def test_code_dir_path_that_breaks_mount_syntax_is_refused(tmp_path: Path) -> None:
    # Mutant H3: the code dir is validated like the input path.
    with pytest.raises(ValueError, match="code dir"):
        create_args(
            name="n", image="i", input_path=tmp_path / "f", parser=PARSER,
            limits=LIMITS, code_dir=tmp_path / "a,b",
        )  # fmt: skip


# traces: AC-2.5.2
def test_parser_reference_cannot_inject_arguments(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="package"):
        create_args(
            name="n",
            image="i",
            input_path=tmp_path / "f",
            parser="a:b --privileged",
            limits=LIMITS,
        )


# --- outcomes (AC-2.5.3) ---------------------------------------------------------------------


# traces: AC-2.5.2
def test_successful_run_returns_output_and_stores_nothing(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(ok_frame(b"RESULT")))
    sbx, store = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.ok
    assert result.output == b"RESULT"
    assert result.quarantine is None
    assert result.quarantine_key is None
    assert result.elapsed_ms == 1000
    assert store.objects == {}
    assert docker.verbs() == ["create", "start", "inspect", "rm"]
    assert docker.calls[0][2] == "kras-sbx-t1"  # injected id
    assert docker.calls[1] == ["start", "--attach", "kras-sbx-t1"]
    assert docker.calls[3][:3] == ["rm", "--force", "--volumes"]


# traces: AC-2.5.3
def test_start_gets_the_wall_clock_timeout_and_output_cap(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(ok_frame(b"x")))
    sbx, _ = sandbox(docker, clock)
    run(sbx, input_file)
    start = docker.kwargs[1]
    assert start["timeout"] == LIMITS.wall_seconds
    assert start["stdout_cap"] == LIMITS.max_output_bytes + 64 * 1024


# traces: AC-2.5.3
def test_oversize_input_is_quarantined_without_starting_a_container(
    tmp_path: Path, clock: TickClock
) -> None:
    big = tmp_path / "big.bin"
    big.write_bytes(b"z" * 1001)
    docker = FakeDocker(outcome())
    sbx, store = sandbox(docker, clock)
    result = run(sbx, big)
    assert docker.calls == []
    assert not result.ok
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.SIZE_LIMIT
    assert rec.observed["input_bytes"] == 1001
    assert rec.limits["max_input_bytes"] == 1000
    assert rec.input_sha256 is None  # not hashed: the file is refused unread
    key = quarantine_key("pubmed", "run-001", "item-1")
    assert result.quarantine_key == key
    assert key in store.objects


# traces: AC-2.5.3
def test_input_at_the_size_limit_runs(tmp_path: Path, clock: TickClock) -> None:
    edge = tmp_path / "edge.bin"
    edge.write_bytes(b"<a/>" + b"z" * 996)
    sbx, _ = sandbox(
        FakeDocker(outcome(ok_frame(b"y", sha256_hex(edge.read_bytes())))), clock
    )
    assert run(sbx, edge).ok


# traces: AC-2.5.3
def test_quarantine_record_has_reason_item_limits_observed_and_injected_timestamp(
    input_file: Path, clock: TickClock
) -> None:
    frame = encode_frame(
        {
            "status": "quarantine",
            "input_sha256": INPUT_SHA256,
            "reason": "DECOMPRESSION_LIMIT",
            "message": "ratio too high",
            "observed": {
                "ratio": 999,
                "decompressed_bytes": 5,
                "junk": [1],
                "flag": True,
            },
        }
    )
    sbx, store = sandbox(FakeDocker(outcome(frame)), clock)
    result = run(sbx, input_file)
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.DECOMPRESSION_LIMIT
    assert rec.item_id == "item-1"
    assert rec.message == "ratio too high"
    assert rec.limits == LIMITS.to_dict()
    # only plain ints and strings survive from the container's report; elapsed is added
    assert rec.observed == {
        "ratio": 999,
        "decompressed_bytes": 5,
        "elapsed_ms": 1000,
        "image_id": IMAGE_ID,
    }
    assert rec.timestamp == START + timedelta(seconds=2)
    assert rec.input_bytes == 4
    assert rec.input_sha256 == sha256_hex(b"<a/>")
    stored = json.loads(store.objects[result.quarantine_key or ""])
    assert stored["reason"] == "DECOMPRESSION_LIMIT"
    assert stored["timestamp"] == "2026-12-08T09:00:02+00:00"


# traces: AC-2.5.3
def test_wall_clock_timeout_kills_the_container_and_quarantines(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(rc=None, timed_out=True))
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.TIME_LIMIT
    assert "wall_seconds=30" in result.quarantine.message
    assert docker.verbs() == ["create", "start", "kill", "inspect", "rm"]
    assert docker.calls[2] == ["kill", "kras-sbx-t1"]


# traces: AC-2.5.3
def test_oom_kill_is_memory_limit(input_file: Path, clock: TickClock) -> None:
    docker = FakeDocker(outcome(rc=137), state={"ExitCode": 137, "OOMKilled": True})
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.MEMORY_LIMIT


# traces: AC-2.5.3
def test_sigxcpu_exit_is_cpu_limit(input_file: Path, clock: TickClock) -> None:
    docker = FakeDocker(
        outcome(rc=SIGXCPU_EXIT), state={"ExitCode": SIGXCPU_EXIT, "OOMKilled": False}
    )
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.CPU_LIMIT
    assert "cpu_seconds=7" in result.quarantine.message


# traces: AC-2.5.3
def test_sigxcpu_exit_constant_is_128_plus_24() -> None:
    assert SIGXCPU_EXIT == 152  # H30


# traces: AC-2.5.3
def test_state_exit_code_wins_over_the_start_return_code(
    input_file: Path, clock: TickClock
) -> None:
    # Mutant H29: State.ExitCode is authoritative; `docker start --attach` may report 0.
    docker = FakeDocker(
        outcome(b"", rc=0), state={**_STARTED_STATE, "ExitCode": SIGXCPU_EXIT}
    )
    sbx, _ = sandbox(docker, clock)
    rec = run(sbx, input_file).quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.CPU_LIMIT


# traces: AC-2.5.3
def test_oversized_stdout_kills_the_container_and_is_output_limit(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(b"x" * 10, rc=None, truncated=True))
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.OUTPUT_LIMIT
    assert "kill" in docker.verbs()


# traces: AC-2.5.3
def test_crash_without_a_result_is_parser_error_with_exit_code_and_stderr(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(
        outcome(b"", rc=139, stderr=b"Segmentation fault"),
        state={"ExitCode": 139, "OOMKilled": False},
    )
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.PARSER_ERROR
    assert rec.observed["exit_code"] == 139
    assert "Segmentation fault" in rec.message


# traces: AC-2.5.3
def test_ok_frame_whose_hash_does_not_match_is_not_trusted(
    input_file: Path, clock: TickClock
) -> None:
    good = ok_frame(b"RESULT")
    tampered = good[:-1] + b"X"
    sbx, _ = sandbox(FakeDocker(outcome(tampered)), clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert "inconsistent" in result.quarantine.message
    assert result.output is None


# traces: AC-2.5.3
def test_ok_frame_with_right_hash_but_wrong_output_size_is_not_trusted(
    input_file: Path, clock: TickClock
) -> None:
    # Mutant H37: the sha matches the payload, only output_bytes lies.
    payload = b"RESULT"
    frame = encode_frame(
        {
            "status": "ok",
            "output_bytes": len(payload) + 1,
            "output_sha256": sha256_hex(payload),
            "input_sha256": INPUT_SHA256,
        },
        payload,
    )
    sbx, _ = sandbox(FakeDocker(outcome(frame)), clock)
    result = run(sbx, input_file)
    assert result.output is None
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert "inconsistent" in result.quarantine.message


# traces: AC-2.5.2
def test_image_reference_that_is_not_a_sha256_id_is_left_out(
    input_file: Path, clock: TickClock
) -> None:
    # Mutant H40: an inspect "Image" of "latest" must not be reported as the image id.
    class LatestImage(FakeDocker):
        def __call__(
            self, args: Sequence[str], *, timeout: float, stdout_cap: int
        ) -> DockerOutcome:
            if args[0] == "inspect":
                self.calls.append(list(args))
                doc = {"State": _STARTED_STATE, "Image": "latest"}
                return outcome(json.dumps(doc).encode())
            return super().__call__(args, timeout=timeout, stdout_cap=stdout_cap)

    sbx, _ = sandbox(LatestImage(outcome(ok_frame(b"R"))), clock)
    result = run(sbx, input_file)
    assert result.ok
    assert result.image_id is None


# traces: AC-2.5.3
def test_unknown_reason_from_the_container_becomes_parser_error(
    input_file: Path, clock: TickClock
) -> None:
    frame = encode_frame(
        {
            "status": "quarantine",
            "reason": "WHATEVER",
            "message": "m",
            "input_sha256": INPUT_SHA256,
        }
    )
    sbx, _ = sandbox(FakeDocker(outcome(frame)), clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR


# --- infrastructure failures are not quarantines ---------------------------------------------


# traces: AC-2.5.2
def test_missing_image_raises_unavailable_quarantines_nothing_and_still_cleans_up(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(), create_rc=1)
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="no such image"):
        run(sbx, input_file)
    assert store.objects == {}
    assert docker.verbs() == ["create", "rm"]


# traces: AC-2.5.2
def test_unloadable_parser_raises_config_error_and_removes_the_container(
    input_file: Path, clock: TickClock
) -> None:
    frame = encode_frame({"status": "config_error", "message": "cannot load parser"})
    docker = FakeDocker(outcome(frame))
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxConfigError, match="cannot load parser"):
        run(sbx, input_file)
    assert store.objects == {}
    assert docker.verbs()[-1] == "rm"


# traces: AC-2.5.2
def test_failed_container_removal_does_not_hide_the_result(
    input_file: Path, clock: TickClock, caplog: pytest.LogCaptureFixture
) -> None:
    docker = FakeDocker(outcome(ok_frame(b"R")), rm_rc=1)
    sbx, _ = sandbox(docker, clock)
    with caplog.at_level("WARNING"):
        assert run(sbx, input_file).output == b"R"
    assert "could not remove sandbox container kras-sbx-t1" in caplog.text


# traces: AC-2.5.2
def test_container_is_removed_even_when_the_start_call_raises(
    input_file: Path, clock: TickClock
) -> None:
    class Exploding(FakeDocker):
        def __call__(
            self, args: Sequence[str], *, timeout: float, stdout_cap: int
        ) -> DockerOutcome:
            if args[0] == "start":
                self.calls.append(list(args))
                raise SandboxUnavailable("docker went away")
            return super().__call__(args, timeout=timeout, stdout_cap=stdout_cap)

    docker = Exploding(outcome())
    sbx, _ = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable):
        run(sbx, input_file)
    assert docker.verbs()[-1] == "rm"


# --- argument validation ---------------------------------------------------------------------


# traces: AC-2.5.2
@pytest.mark.parametrize(
    ("parser", "stage", "run_id"),
    [("bad ref", "pubmed", "r1"), (PARSER, "../x", "r1"), (PARSER, "pubmed", "r 1")],
)
def test_bad_arguments_are_refused_before_docker_is_touched(
    parser: str, stage: str, run_id: str, input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome())
    sbx, _ = sandbox(docker, clock)
    with pytest.raises(ValueError, match=r"must (match|look)"):
        sbx.run(parser, input_file, item_id="i", run_id=run_id, stage=stage)
    assert docker.calls == []


# traces: AC-2.5.2
def test_input_must_be_an_existing_regular_file(
    tmp_path: Path, clock: TickClock
) -> None:
    sbx, _ = sandbox(FakeDocker(outcome()), clock)
    with pytest.raises(FileNotFoundError):
        run(sbx, tmp_path / "missing")
    with pytest.raises(ValueError, match="regular file"):
        run(sbx, tmp_path)


# traces: AC-2.5.2
def test_unsafe_injected_container_id_is_refused(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome())
    sbx = DockerSandbox(
        store=InMemoryObjectStore(), clock=clock, limits=LIMITS,
        new_id=lambda: "Bad Id;", docker=docker,
    )  # fmt: skip
    with pytest.raises(ValueError, match="container name"):
        run(sbx, input_file)
    assert docker.calls == []


# traces: AC-2.5.3
def test_crash_retry_quarantining_the_same_item_twice_keeps_the_first_record(
    tmp_path: Path, clock: TickClock
) -> None:
    # A retried run of the same item, stage and run id fails the same way: the item is
    # already quarantined, so the retry succeeds and the stored record is not replaced.
    big = tmp_path / "big.bin"
    big.write_bytes(b"z" * 1001)
    sbx, store = sandbox(FakeDocker(outcome()), clock)
    first = run(sbx, big)
    key = first.quarantine_key
    assert key is not None
    stored_first = store.objects[key]
    second = run(sbx, big)  # a later timestamp makes the new bytes differ
    assert second.quarantine_key == key
    assert second.quarantine is not None
    assert store.objects[key] == stored_first
    assert len(store.objects) == 1


# traces: AC-2.5.3
def test_same_item_failing_for_a_different_reason_still_conflicts(
    tmp_path: Path, clock: TickClock
) -> None:
    big = tmp_path / "big.bin"
    big.write_bytes(b"z" * 1001)
    docker = FakeDocker(outcome(b"", rc=139), state={**_STARTED_STATE, "ExitCode": 139})
    sbx, _ = sandbox(docker, clock)
    run(sbx, big)  # SIZE_LIMIT
    # the same item id now fails as PARSER_ERROR in the same run: never overwrite
    big.write_bytes(b"z" * 10)
    with pytest.raises(ObjectConflict):
        run(sbx, big)


# --- image pinning: never pulled, always identifiable (AC-2.5.2) -------------------------------


# traces: AC-2.5.2
def test_result_and_quarantine_record_carry_the_image_id(
    input_file: Path, tmp_path: Path, clock: TickClock
) -> None:
    sbx, _ = sandbox(FakeDocker(outcome(ok_frame(b"R"))), clock)
    assert run(sbx, input_file).image_id == IMAGE_ID
    crash = FakeDocker(outcome(b"", rc=139), state={**_STARTED_STATE, "ExitCode": 139})
    sbx2, _ = sandbox(crash, clock)
    rec = run(sbx2, input_file, "item-2").quarantine
    assert rec is not None
    assert rec.observed["image_id"] == IMAGE_ID


# traces: AC-2.5.2
def test_unreadable_image_id_is_left_out_not_invented(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(ok_frame(b"R")), inspect_rc=1)
    sbx, _ = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.ok
    assert result.image_id is None


# --- infrastructure and operator failures raise instead of quarantining (AC-2.5.2) -------------

_STARTED_STATE: dict[str, object] = {
    "ExitCode": 0,
    "OOMKilled": False,
    "StartedAt": STARTED,
    "Error": "",
}


# traces: AC-2.5.2
def test_container_that_never_started_raises_unavailable_and_quarantines_nothing(
    input_file: Path, clock: TickClock
) -> None:
    # OCI runtime or mount error: `docker start` fails, the container never ran.
    docker = FakeDocker(
        outcome(b"", rc=125, stderr=b"OCI runtime create failed"),
        state={
            "ExitCode": 127,
            "OOMKilled": False,
            "StartedAt": NEVER_STARTED,
            "Error": "OCI runtime create failed: bind source gone",
        },
    )
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="did not start"):
        run(sbx, input_file)
    assert store.objects == {}
    assert docker.verbs()[-1] == "rm"


# traces: AC-2.5.2
def test_zero_started_at_alone_means_never_started(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(
        outcome(b"", rc=1),
        state={**_STARTED_STATE, "StartedAt": NEVER_STARTED, "ExitCode": 0},
    )
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="did not start"):
        run(sbx, input_file)
    assert store.objects == {}


# traces: AC-2.5.2
def test_runtime_error_in_state_without_a_frame_raises_unavailable(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(
        outcome(b"", rc=1),
        state={**_STARTED_STATE, "Error": "mount propagation failed"},
    )
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="mount propagation failed"):
        run(sbx, input_file)
    assert store.objects == {}


# traces: AC-2.5.2
@pytest.mark.parametrize("rc", [125, 126, 127])
def test_docker_start_exit_125_to_127_without_state_raises_unavailable(
    rc: int, input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(b"", rc=rc, stderr=b"docker: error"), inspect_rc=1)
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable):
        run(sbx, input_file)
    assert store.objects == {}


# traces: AC-2.5.2
def test_timeout_when_the_container_never_started_raises_unavailable(
    input_file: Path, clock: TickClock
) -> None:
    # `docker start` hung (daemon stall) and the container never ran: not the input's fault.
    docker = FakeDocker(
        outcome(rc=None, timed_out=True),
        state={**_STARTED_STATE, "StartedAt": NEVER_STARTED},
    )
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="did not start"):
        run(sbx, input_file)
    assert store.objects == {}
    assert docker.verbs()[-1] == "rm"


# traces: AC-2.5.2
def test_timeout_with_unreadable_state_raises_unavailable(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(rc=None, timed_out=True), inspect_rc=1)
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="unreadable"):
        run(sbx, input_file)
    assert store.objects == {}
    assert docker.verbs()[-1] == "rm"


# traces: AC-2.5.3
def test_timeout_of_a_container_that_started_is_still_time_limit(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(
        outcome(rc=None, timed_out=True),
        state={**_STARTED_STATE, "ExitCode": 137},
    )
    sbx, store = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.TIME_LIMIT
    assert len(store.objects) == 1


# traces: AC-2.5.2
@pytest.mark.parametrize("rc", [125, 126, 127])  # H44c
def test_readable_state_without_started_at_and_docker_failure_exit_raises_unavailable(
    rc: int, input_file: Path, clock: TickClock
) -> None:
    # State is readable but carries no StartedAt; docker's own failure exit (125-127) is the
    # only evidence, and it says the container did not run.
    docker = FakeDocker(
        outcome(b"", rc=rc, stderr=b"docker: error"),
        state={"ExitCode": 0, "OOMKilled": False, "Error": ""},
    )
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="did not start"):
        run(sbx, input_file)
    assert store.objects == {}


# traces: AC-2.5.3
def test_parser_that_itself_exits_127_after_starting_is_still_quarantined(
    input_file: Path, clock: TickClock
) -> None:
    # The container ran (StartedAt set, no runtime error), so 127 is the parser's own exit
    # status, not a docker failure: the input is quarantined.
    docker = FakeDocker(outcome(b"", rc=127), state={**_STARTED_STATE, "ExitCode": 127})
    sbx, store = sandbox(docker, clock)
    result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert result.quarantine.observed["exit_code"] == 127
    assert len(store.objects) == 1


# traces: AC-2.5.2
def test_no_frame_and_unreadable_state_raises_rather_than_blaming_the_input(
    input_file: Path, clock: TickClock
) -> None:
    # Daemon dropped after create: nothing proves the parser ever saw this input.
    docker = FakeDocker(outcome(b"", rc=1), inspect_rc=1)
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable, match="state"):
        run(sbx, input_file)
    assert store.objects == {}


# traces: AC-2.5.2
def test_config_error_frame_for_limits_or_input_raises_config_error(
    input_file: Path, clock: TickClock
) -> None:
    frame = encode_frame({"status": "config_error", "message": "cannot read input"})
    sbx, store = sandbox(FakeDocker(outcome(frame, rc=0)), clock)
    with pytest.raises(SandboxConfigError, match="cannot read input"):
        run(sbx, input_file)
    assert store.objects == {}


# --- pinned paths of the wait/inspect logic (AC-2.5.3) -----------------------------------------


# traces: AC-2.5.3
def test_exit_137_without_oom_flag_is_parser_error_that_names_sigkill(
    input_file: Path, clock: TickClock
) -> None:
    # Not memory_limit: Docker did not report an OOM kill and the host did not kill it. We
    # cannot say who sent SIGKILL, so the record keeps the exit code and says so.
    docker = FakeDocker(outcome(b"", rc=137), state={**_STARTED_STATE, "ExitCode": 137})
    sbx, _ = sandbox(docker, clock)
    rec = run(sbx, input_file).quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.PARSER_ERROR
    assert rec.observed["exit_code"] == 137
    assert "SIGKILL" in rec.message


# traces: AC-2.5.3
def test_failing_inspect_falls_back_to_the_start_exit_code(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(b"", rc=SIGXCPU_EXIT), inspect_rc=1)
    sbx, _ = sandbox(docker, clock)
    rec = run(sbx, input_file).quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.CPU_LIMIT


# traces: AC-2.5.3
def test_failing_inspect_does_not_discard_a_valid_result_frame(
    input_file: Path, clock: TickClock
) -> None:
    docker = FakeDocker(outcome(ok_frame(b"RESULT")), inspect_rc=1)
    sbx, store = sandbox(docker, clock)
    assert run(sbx, input_file).output == b"RESULT"
    assert store.objects == {}


# traces: AC-2.5.3
def test_failed_kill_after_timeout_still_quarantines_and_removes_the_container(
    input_file: Path, clock: TickClock, caplog: pytest.LogCaptureFixture
) -> None:
    # `kill` fails when the container just exited by itself; `rm --force` is the backstop.
    docker = FakeDocker(outcome(rc=None, timed_out=True), kill_rc=1)
    sbx, _ = sandbox(docker, clock)
    with caplog.at_level("WARNING"):
        result = run(sbx, input_file)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.TIME_LIMIT
    assert docker.verbs()[-1] == "rm"
    assert "could not kill sandbox container kras-sbx-t1" in caplog.text


# traces: AC-2.5.3
def test_kill_call_that_raises_propagates_but_the_container_is_still_removed(
    input_file: Path, clock: TickClock
) -> None:
    class KillRaises(FakeDocker):
        def __call__(
            self, args: Sequence[str], *, timeout: float, stdout_cap: int
        ) -> DockerOutcome:
            if args[0] == "kill":
                self.calls.append(list(args))
                raise SandboxUnavailable("docker went away")
            return super().__call__(args, timeout=timeout, stdout_cap=stdout_cap)

    docker = KillRaises(outcome(rc=None, timed_out=True))
    sbx, store = sandbox(docker, clock)
    with pytest.raises(SandboxUnavailable):
        run(sbx, input_file)
    assert docker.verbs()[-1] == "rm"
    assert store.objects == {}


# traces: AC-2.5.2
def test_keyboard_interrupt_during_start_still_force_removes_the_container(
    input_file: Path, clock: TickClock
) -> None:
    class Interrupted(FakeDocker):
        def __call__(
            self, args: Sequence[str], *, timeout: float, stdout_cap: int
        ) -> DockerOutcome:
            if args[0] == "start":
                self.calls.append(list(args))
                raise KeyboardInterrupt
            return super().__call__(args, timeout=timeout, stdout_cap=stdout_cap)

    docker = Interrupted(outcome())
    sbx, store = sandbox(docker, clock)
    with pytest.raises(KeyboardInterrupt):
        run(sbx, input_file)
    assert docker.calls[-1][:3] == ["rm", "--force", "--volumes"]
    assert store.objects == {}


# --- memory: a large output is not copied several times (AC-2.5.3) ----------------------------


# traces: AC-2.5.3
def test_large_output_is_not_copied_more_than_once_on_the_host(
    input_file: Path, clock: TickClock
) -> None:
    size = 24 * 1024 * 1024
    limits = SandboxLimits(max_input_bytes=1000, max_output_bytes=2 * size)
    payload = b"p" * size
    frame = bytearray(ok_frame(payload))  # what SubprocessDocker hands over
    docker = FakeDocker(DockerOutcome(0, frame, False, False, b""))
    sbx = DockerSandbox(
        store=InMemoryObjectStore(), clock=clock, limits=limits,
        new_id=lambda: "big", docker=docker,
    )  # fmt: skip
    tracemalloc.start()
    try:
        result = run(sbx, input_file)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result.output == payload
    # One copy (the returned bytes) plus noise; the old code made three.
    assert peak < 1.5 * size

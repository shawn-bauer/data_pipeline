"""Infrastructure and operator failures raise instead of quarantining; the image is never
pulled and is identifiable (AC-2.5.2, AC-2.5.3), on the local Docker engine."""

from __future__ import annotations

import subprocess
from itertools import count
from pathlib import Path

import pytest

from kras.runner import InMemoryObjectStore
from kras.sandbox.harness import DockerSandbox, SandboxConfigError, SandboxUnavailable
from kras.sandbox.protocol import decode_frame
from kras.sandbox.quarantine import QuarantineReason
from tests.integration.sandbox.conftest import (
    PARSERS_DIR,
    TEST_LIMITS,
    SandboxFactory,
    StepClock,
    _docker,
)

pytestmark = pytest.mark.integration

PARSER = "sbx_parsers"
RUN = {"run_id": "run-1", "stage": "it"}


@pytest.fixture
def small_input(tmp_path: Path) -> Path:
    path = tmp_path / "in.bin"
    path.write_bytes(b"hello")
    return path


def _left(prefix: str) -> list[str]:
    return _docker("ps", "-a", "-q", "--filter", f"name={prefix}").stdout.split()


# traces: AC-2.5.2
def test_unbuilt_image_tag_is_not_pulled_and_leaves_no_container(
    make_sandbox: SandboxFactory, small_input: Path, run_token: str
) -> None:
    # `.invalid` never resolves: if docker tried to pull, the error would be a DNS/registry
    # one. With --pull never the error is the local "No such image", and nothing is fetched.
    sbx, store = make_sandbox(
        id_prefix="unbuilt-", image=f"registry.invalid/kras-sbx/unbuilt:it-{run_token}"
    )
    with pytest.raises(SandboxUnavailable, match="No such image"):
        sbx.run(f"{PARSER}:echo", small_input, item_id="u-1", **RUN)
    assert store.objects == {}
    assert _left(f"kras-sbx-it-{run_token}-unbuilt-") == []


# traces: AC-2.5.2
def test_result_and_quarantine_record_name_the_image_that_ran(
    make_sandbox: SandboxFactory, sandbox_image: str, small_input: Path
) -> None:
    inspected = _docker("image", "inspect", "--format", "{{.Id}}", sandbox_image)
    image_id = inspected.stdout.strip()
    assert image_id.startswith("sha256:")
    sbx, _ = make_sandbox()
    ok = sbx.run(f"{PARSER}:echo", small_input, item_id="i-1", **RUN)
    assert ok.image_id == image_id
    bad = sbx.run(f"{PARSER}:raises", small_input, item_id="i-2", **RUN)
    assert bad.quarantine is not None
    assert bad.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert bad.quarantine.observed["image_id"] == image_id


# traces: AC-2.5.2
def test_container_that_cannot_start_is_unavailable_not_a_quarantine(
    sandbox_image: str, small_input: Path, tmp_path: Path, run_token: str
) -> None:
    # The code directory is mounted by bind and does not exist. Docker refuses at create or
    # at start: either way the input is not blamed.
    store = InMemoryObjectStore()
    ids = count(1)
    sbx = DockerSandbox(
        store=store,
        clock=StepClock(),
        image=sandbox_image,
        limits=TEST_LIMITS,
        new_id=lambda: f"it-{run_token}-nostart-{next(ids)}",
        code_dir=tmp_path / "gone",
    )
    with pytest.raises(SandboxUnavailable):
        sbx.run(f"{PARSER}:echo", small_input, item_id="n-1", **RUN)
    assert store.objects == {}
    assert _left(f"kras-sbx-it-{run_token}-nostart-") == []


def _guest(image: str, *extra: str, mount_input: Path | None = None) -> bytes:
    args = ["run", "--rm", "--network", "none", "--read-only"]
    if mount_input is not None:
        args += ["--mount", f"type=bind,src={mount_input},dst=/sandbox/input,readonly"]
    args += ["--mount", f"type=bind,src={PARSERS_DIR},dst=/sandbox/code,readonly"]
    done = subprocess.run(
        ["docker", *args, image, *extra],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )
    return done.stdout


# traces: AC-2.5.3
def test_guest_reports_a_missing_input_as_config_error(
    sandbox_image: str,
) -> None:
    out = _guest(
        sandbox_image, "--parser", f"{PARSER}:echo", "--limits-json", "{}"
    )  # nothing mounted at /sandbox/input
    header, _ = decode_frame(out)
    assert header["status"] == "config_error"
    assert "cannot read input" in str(header["message"])


# traces: AC-2.5.3
def test_guest_in_a_stale_image_reports_unknown_limits_as_config_error(
    sandbox_image: str, small_input: Path
) -> None:
    out = _guest(
        sandbox_image,
        "--parser", f"{PARSER}:echo",
        "--limits-json", '{"limit_from_the_future": 1}',
        mount_input=small_input,
    )  # fmt: skip
    header, _ = decode_frame(out)
    assert header["status"] == "config_error"
    assert "limit_from_the_future" in str(header["message"])


# traces: AC-2.5.3
def test_harness_maps_the_guest_config_error_to_sandbox_config_error(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    # A real container whose input cannot be read as uid 10001: only meaningful where bind
    # mounts keep host permissions (Linux); Docker Desktop maps ownership, so skip there.
    path = tmp_path / "private.bin"
    path.write_bytes(b"secret")
    path.chmod(0o600)
    sbx, store = make_sandbox(id_prefix="perm-")
    try:
        result = sbx.run(f"{PARSER}:echo", path, item_id="perm-1", **RUN)
    except SandboxConfigError as exc:
        assert "cannot read input" in str(exc)
        assert store.objects == {}
        return
    # No error raised. A quarantine here is a regression (the input was never judged), so
    # fail; only an unobstructed read (bind mount ignoring host permissions) may skip.
    assert (
        result.quarantine is None
    ), f"unreadable input was quarantined: {result.quarantine}"
    assert store.objects == {}
    assert result.ok
    pytest.skip(
        "bind mount ignores host permissions here (Docker Desktop style ownership)"
    )

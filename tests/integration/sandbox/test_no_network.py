"""The sandbox container has no outbound network (AC-2.5.2), on the local Docker engine."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from kras.sandbox.harness import create_args
from kras.sandbox.quarantine import QuarantineReason
from tests.integration.sandbox.conftest import (
    PARSERS_DIR,
    TEST_LIMITS,
    SandboxFactory,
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


# traces: AC-2.5.2
def test_parser_that_connects_out_fails_and_the_input_is_quarantined(
    make_sandbox: SandboxFactory, small_input: Path
) -> None:
    sbx, store = make_sandbox()
    result = sbx.run(f"{PARSER}:connect_out", small_input, item_id="net-1", **RUN)
    assert not result.ok
    assert result.output is None  # never reached "CONNECTED"
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.PARSER_ERROR
    # 192.0.2.1 is a documentation address: with no network interface the kernel answers
    # "Network is unreachable" (ENETUNREACH, errno 101) immediately.
    assert "OSError" in rec.message
    assert "Errno 101" in rec.message or "unreachable" in rec.message
    assert result.quarantine_key in store.objects


# traces: AC-2.5.2
def test_parser_that_resolves_a_name_fails(
    make_sandbox: SandboxFactory, small_input: Path
) -> None:
    sbx, _ = make_sandbox()
    result = sbx.run(f"{PARSER}:resolve_out", small_input, item_id="net-2", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert "gaierror" in result.quarantine.message


# traces: AC-2.5.2
def test_inside_view_only_loopback_exists_and_external_connect_and_dns_fail(
    make_sandbox: SandboxFactory, small_input: Path
) -> None:
    sbx, _ = make_sandbox()
    result = sbx.run(f"{PARSER}:network_probe", small_input, item_id="net-3", **RUN)
    assert result.ok, result.quarantine
    assert result.output is not None
    report = json.loads(result.output)
    # loopback_connect ok: the connect code path works; only the outside is gone
    expected = {
        "up_interfaces": ["lo"],
        "loopback_connect": "ok",
        "external_connect": "ENETUNREACH",
        "dns": "failed",
    }
    assert report == expected


# traces: AC-2.5.2
def test_control_a_default_network_container_does_show_a_second_up_interface(
    sandbox_image: str,
) -> None:
    # Guards the test above against a vacuous pass: the same check on the default bridge
    # network finds a second UP interface, so the probe can tell the two situations apart.
    code = (
        "import json, pathlib; print(json.dumps(sorted(e.name for e in "
        "pathlib.Path('/sys/class/net').iterdir() "
        "if (e / 'flags').is_file() and int((e / 'flags').read_text(), 16) & 1)))"
    )

    def interfaces(*net: str) -> list[str]:
        out = _docker(
            "run", "--rm", *net, "--entrypoint", "python", sandbox_image, "-c", code
        )
        assert out.returncode == 0, out.stderr
        names = json.loads(out.stdout)
        assert isinstance(names, list)
        return names

    assert interfaces("--network", "none") == ["lo"]
    # Do not pin the name (eth0 today): any UP interface besides loopback tells them apart.
    assert [n for n in interfaces() if n != "lo"] != []


# traces: AC-2.5.2
def test_created_container_carries_the_hardening_settings(
    sandbox_image: str, run_token: str, small_input: Path
) -> None:
    name = f"kras-sbx-it-{run_token}-inspect"
    args = create_args(
        name=name,
        image=sandbox_image,
        input_path=small_input,
        parser=f"{PARSER}:echo",
        limits=TEST_LIMITS,
        code_dir=PARSERS_DIR,
    )
    try:
        made = _docker(*args)
        assert made.returncode == 0, made.stderr
        info = json.loads(_docker("inspect", name).stdout)[0]
    finally:
        _docker("rm", "-f", name)
    host = info["HostConfig"]
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert not host["CapAdd"]
    assert "no-new-privileges" in " ".join(host["SecurityOpt"])
    assert host["Privileged"] is False
    assert host["Memory"] == TEST_LIMITS.memory_bytes
    assert host["MemorySwap"] == TEST_LIMITS.memory_bytes
    assert host["PidsLimit"] == TEST_LIMITS.max_processes
    assert not host["PortBindings"]
    assert info["Config"]["User"] == "10001:10001"
    assert info["Config"]["Image"] == sandbox_image
    mounts = {m["Destination"]: m["RW"] for m in info["Mounts"]}
    assert mounts == {"/sandbox/input": False, "/sandbox/code": False}


# traces: AC-2.5.2
def test_parser_runs_as_non_root_with_a_read_only_root_filesystem(
    make_sandbox: SandboxFactory, small_input: Path
) -> None:
    sbx, _ = make_sandbox()
    who = sbx.run(f"{PARSER}:whoami", small_input, item_id="w", **RUN)
    assert who.output == b"10001:10001"
    write = sbx.run(f"{PARSER}:write_root", small_input, item_id="w2", **RUN)
    assert write.output == b"EROFS"


# traces: AC-2.5.2
def test_parser_prints_do_not_corrupt_the_result(
    make_sandbox: SandboxFactory, small_input: Path
) -> None:
    sbx, _ = make_sandbox()
    result = sbx.run(f"{PARSER}:noisy", small_input, item_id="n", **RUN)
    assert result.ok, result.quarantine
    assert result.output == b"clean"


# traces: AC-2.5.2
def test_no_container_is_left_after_a_run(
    make_sandbox: SandboxFactory, small_input: Path, run_token: str
) -> None:
    # Own prefix: containers of other tests (or of a parallel session) are not this test's.
    sbx, _ = make_sandbox(id_prefix="leftover-")
    sbx.run(f"{PARSER}:connect_out", small_input, item_id="c", **RUN)
    own = f"name=kras-sbx-it-{run_token}-leftover-"
    left = subprocess.run(
        ["docker", "ps", "-a", "-q", "--filter", own],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=True,
    ).stdout.split()
    assert left == []

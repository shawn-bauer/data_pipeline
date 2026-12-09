"""Fixtures for the sandbox integration tests: a throw-away image and containers.

The image is built under a unique tag and removed at the end of the session; containers get a
unique name prefix and the session fails if any is left behind. Nothing here touches the WU4
stack or any other image.
"""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

import pytest

from kras.runner import InMemoryObjectStore
from kras.sandbox.harness import DockerSandbox
from kras.sandbox.limits import SandboxLimits

ROOT = Path(__file__).resolve().parents[3]
PARSERS_DIR = ROOT / "tests" / "fixtures" / "sandbox" / "parsers"
START = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

MIB = 1024 * 1024
# Small limits keep each test to a few seconds.
TEST_LIMITS = SandboxLimits(
    max_input_bytes=8 * MIB,
    max_decompressed_bytes=16 * MIB,
    max_decompression_ratio=50,
    ratio_grace_bytes=64 * 1024,
    max_archive_members=10,
    max_output_bytes=1 * MIB,
    cpu_seconds=2,
    wall_seconds=30,
    memory_bytes=128 * MIB,
    max_processes=32,
    tmpfs_bytes=8 * MIB,
)


class StepClock:
    """Deterministic clock: each call is one second after the previous one."""

    def __init__(self) -> None:
        self._n = count()

    def __call__(self) -> datetime:
        return START + timedelta(seconds=next(self._n))


def _docker(*args: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="session")
def run_token() -> str:
    return secrets.token_hex(4)


@pytest.fixture(scope="session")
def sandbox_image(run_token: str) -> Iterator[str]:
    tag = f"kras/sandbox:it-{run_token}"
    build = _docker(
        "build", "-f", "docker/sandbox/Dockerfile", "-t", tag, str(ROOT), timeout=900
    )
    assert build.returncode == 0, build.stderr[-3000:]
    try:
        yield tag
    finally:
        left = _docker(
            "ps", "-a", "-q", "--filter", f"name=kras-sbx-it-{run_token}"
        ).stdout.split()
        for cid in left:
            _docker("rm", "-f", cid)
        removed = _docker("rmi", "-f", tag)
        assert removed.returncode == 0, removed.stderr
        assert not left, f"sandbox containers left behind: {left}"


SandboxFactory = Callable[..., tuple[DockerSandbox, InMemoryObjectStore]]


@pytest.fixture
def make_sandbox(sandbox_image: str, run_token: str) -> SandboxFactory:
    """Build a ``DockerSandbox`` on the test image; returns it with its quarantine store."""

    def make(
        limits: SandboxLimits = TEST_LIMITS,
        *,
        with_parsers: bool = True,
        id_prefix: str = "",
        image: str | None = None,
    ) -> tuple[DockerSandbox, InMemoryObjectStore]:
        """``id_prefix`` scopes container names (``kras-sbx-it-<token>-<prefix><n>``) so a
        test can look for leftovers of its own containers only."""
        store = InMemoryObjectStore()
        ids = count(1)
        sbx = DockerSandbox(
            store=store,
            clock=StepClock(),
            image=image or sandbox_image,
            limits=limits,
            new_id=lambda: f"it-{run_token}-{id_prefix}{next(ids)}",
            code_dir=PARSERS_DIR if with_parsers else None,
        )
        return sbx, store

    return make

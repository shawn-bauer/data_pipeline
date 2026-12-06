"""Real-stack fixtures for the startup-check integration tests.

The stack runs under a unique compose project name with its own volumes, random free host
ports and a throw-away certificate directory and secrets, so it never touches a developer's
own stack. Everything created here (containers, volumes, networks) is removed on teardown.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import string
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from kras.startup.probes import run_docker

ROOT = Path(__file__).resolve().parents[3]
COMPOSE_FILE = ROOT / "docker" / "compose.yaml"
CERT_SCRIPT = ROOT / "docker" / "certs" / "generate.sh"

# The pinned upstream images, read from the committed files so tests cannot drift from them.
OPENSEARCH_UPSTREAM = (
    "opensearchproject/opensearch:2.19.6"
    "@sha256:be67c71b8d0e5edf1e9825145501c0136c3b8221206e1ce782ce17b04d0280b5"
)
SEAWEED_IMAGE = "chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _token(n: int) -> str:
    return "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(n)
    )


@dataclass(frozen=True)
class Stack:
    project: str
    env_file: Path
    ca_file: Path
    certs_dir: Path
    env: dict[str, str]
    ports: dict[str, int]

    def compose(
        self, *args: str, timeout: float = 900
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                self.project,
                "-f",
                str(COMPOSE_FILE),
                "--env-file",
                str(self.env_file),
                *args,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )

    def network(self, name: str) -> str:
        """Docker name of one of the stack's compose networks (``default`` or ``objects``)."""
        return f"{self.project}_{name}"

    def container_id(self, service: str) -> str:
        out = run_docker(
            [
                "ps",
                "-q",
                "--filter",
                f"label=com.docker.compose.project={self.project}",
                "--filter",
                f"label=com.docker.compose.service={service}",
            ]
        ).split()
        assert len(out) == 1, (service, out)
        return out[0]


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    base = tmp_path_factory.mktemp("kras-stack")
    certs = base / "certs"
    gen = subprocess.run(
        ["bash", str(CERT_SCRIPT), str(certs)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=300,
        check=False,
        env={**os.environ, "KRAS_CA_BITS": "2048"},
    )
    assert gen.returncode == 0, gen.stderr
    ports = {
        n: _free_port() for n in ("opensearch", "postgres", "keycloak", "objectstore")
    }
    env = {
        "OPENSEARCH_ADMIN_PASSWORD": _token(24),
        "POSTGRES_PASSWORD": _token(24),
        "KEYCLOAK_DB_PASSWORD": _token(24),
        "KEYCLOAK_ADMIN_USER": "kc" + _token(8),
        "KEYCLOAK_ADMIN_PASSWORD": _token(24),
        "OBJECTSTORE_ACCESS_KEY": _token(20),
        "OBJECTSTORE_SECRET_KEY": _token(40),
        "KRAS_CERTS_DIR": str(certs),
        "KRAS_OPENSEARCH_PORT": str(ports["opensearch"]),
        "KRAS_POSTGRES_PORT": str(ports["postgres"]),
        "KRAS_KEYCLOAK_PORT": str(ports["keycloak"]),
        "KRAS_OBJECTSTORE_PORT": str(ports["objectstore"]),
    }
    env_file = base / "stack.env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    env_file.chmod(0o600)
    st = Stack(
        project="kras-it-" + _token(6).lower(),
        env_file=env_file,
        ca_file=certs / "ca.pem",
        certs_dir=certs,
        env=env,
        ports=ports,
    )
    volumes_before = set(run_docker(["volume", "ls", "-q"]).split())
    try:
        up = st.compose("up", "-d", "--build", "--wait", "--wait-timeout", "600")
        assert up.returncode == 0, up.stderr[-3000:]
        build_app = st.compose("--profile", "app", "build", "app")
        assert build_app.returncode == 0, build_app.stderr[-3000:]
        yield st
    finally:
        st.compose("--profile", "app", "down", "-v", "--remove-orphans", timeout=300)
        # kras-state is created by `docker run -v` in the tests (the app service is not started),
        # so it carries no compose label: remove it by its project-prefixed name.
        subprocess.run(
            ["docker", "volume", "rm", "-f", f"{st.project}_kras-state"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )
        _remove_stray_volumes(volumes_before)
        _report_leftovers(st.project)


def _remove_stray_volumes(before: set[str]) -> None:
    """Remove unused volumes (anonymous ones from image VOLUME lines) created during this run.

    Only volumes that did not exist when the run started and that no container uses are removed.
    """
    dangling = set(
        run_docker(["volume", "ls", "-q", "--filter", "dangling=true"]).split()
    )
    for name in sorted(dangling - before):
        subprocess.run(
            ["docker", "volume", "rm", name],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )


def _report_leftovers(project: str) -> None:
    """Fail on volumes, containers or networks the run left behind, keeping any earlier error.

    When the fixture is already handling an exception (a failed ``up``), leftovers are only
    reported as a warning, so the original failure stays the one pytest shows.
    """
    left: list[str] = []
    for kind, args in (
        ("volumes", ["volume", "ls", "-q"]),
        ("containers", ["ps", "-a", "-q"]),
        ("networks", ["network", "ls", "-q"]),
    ):
        names = run_docker([*args, "--filter", f"name={project}"]).split()
        if names:
            left.append(f"{kind}: {' '.join(names)}")
    if not left:
        return
    message = f"left behind by {project}: " + "; ".join(left)
    if sys.exc_info()[0] is not None:
        warnings.warn(message, stacklevel=2)
        return
    raise AssertionError(message)


@dataclass(frozen=True)
class Variant:
    container: str
    inspect: dict[str, Any]
    port: int


@contextmanager
def throwaway_container(
    image: str,
    *,
    container_port: int,
    docker_args: list[str] | None = None,
    command: list[str] | None = None,
    host_ip: str = "127.0.0.1",
) -> Iterator[Variant]:
    """Run a uniquely named container on an ephemeral host port; always remove it and its volumes."""
    name = "kras-it-variant-" + _token(8).lower()
    try:
        run_docker(
            [
                "run",
                "-d",
                "--name",
                name,
                "--label",
                "kras.integration-test=1",
                "-p",
                f"{host_ip}::{container_port}",
                *(docker_args or []),
                image,
                *(command or []),
            ]
        )
        inspect: dict[str, Any] = json.loads(run_docker(["inspect", name]))[0]
        bindings = inspect["NetworkSettings"]["Ports"][f"{container_port}/tcp"]
        yield Variant(
            container=name, inspect=inspect, port=int(bindings[0]["HostPort"])
        )
    finally:
        subprocess.run(
            ["docker", "rm", "-f", "-v", name],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )


def wait_until(condition: Callable[[], bool], *, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(2)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")

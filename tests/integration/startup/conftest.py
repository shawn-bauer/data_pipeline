"""Fixtures for the startup-check integration tests.

The shared ``stack`` fixture lives in ``tests/integration/conftest.py``.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from kras.startup.probes import run_docker
from tests.integration.conftest import _token

# The pinned upstream images, read from the committed files so tests cannot drift from them.
OPENSEARCH_UPSTREAM = (
    "opensearchproject/opensearch:2.19.6"
    "@sha256:be67c71b8d0e5edf1e9825145501c0136c3b8221206e1ce782ce17b04d0280b5"
)
SEAWEED_IMAGE = "chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d"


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

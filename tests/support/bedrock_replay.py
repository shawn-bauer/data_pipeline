"""Recorded-Bedrock replay for tests (WU20 builds its wrapper tests on this).

A recording is JSON: ``{"version": 1, "interactions": [{"operation": "converse", "request": {...}, "response": {...}}]}``.
The replay client answers ``converse(**kwargs)`` / ``invoke_model(**kwargs)`` only when the
request matches a recorded one exactly (canonical JSON); anything else raises. It never
imports boto3 and never opens a socket.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

RECORDINGS_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "bedrock"


class NetworkAccessError(RuntimeError):
    """Raised when code under test tries to open a network connection."""


class RecordingMissError(LookupError):
    """Raised when a request has no matching recorded interaction."""


def _key(operation: str, request: dict[str, Any]) -> str:
    """Canonical key; operation and request stay separate so a kwarg named ``operation`` cannot collide."""
    return json.dumps(
        [operation, request], sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


class ReplayBedrockClient:
    """Minimal stand-in for a ``bedrock-runtime`` client, backed by a recording."""

    def __init__(self, recording: Path | str) -> None:
        path = Path(recording)
        if not path.is_absolute():
            path = RECORDINGS_DIR / path
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError(f"unsupported recording version in {path.name}")
        self._interactions: dict[str, dict[str, Any]] = {
            _key(i["operation"], i["request"]): i["response"]
            for i in data["interactions"]
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _replay(self, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((operation, request))
        try:
            response = self._interactions[_key(operation, request)]
        except KeyError:
            raise RecordingMissError(
                f"no recorded {operation} interaction matches this request"
            ) from None
        copy: dict[str, Any] = json.loads(json.dumps(response))  # fresh copy per call
        return copy

    def converse(self, **request: Any) -> dict[str, Any]:
        return self._replay("converse", request)

    def invoke_model(self, **request: Any) -> dict[str, Any]:
        return self._replay("invoke_model", request)


@contextmanager
def network_blocked() -> Iterator[None]:
    """Make any socket connect/resolve raise NetworkAccessError inside the block."""

    def _refuse(*_a: Any, **_k: Any) -> Any:
        raise NetworkAccessError("network access is blocked in tests")

    sock_attrs = ("connect", "connect_ex", "sendto", "sendmsg")
    mod_attrs = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")
    saved_sock = {n: getattr(socket.socket, n) for n in sock_attrs}
    saved_mod = {n: getattr(socket, n) for n in mod_attrs}
    for n in sock_attrs:
        setattr(socket.socket, n, _refuse)
    for n in mod_attrs:
        setattr(socket, n, _refuse)
    try:
        yield
    finally:
        for n, f in saved_sock.items():
            setattr(socket.socket, n, f)
        for n, g in saved_mod.items():
            setattr(socket, n, g)

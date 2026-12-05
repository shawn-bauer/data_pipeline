"""Boundary helpers: container-runtime detection and recorded-Bedrock replay."""

from __future__ import annotations

import json
import socket
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.support.bedrock_replay import (
    NetworkAccessError,
    RecordingMissError,
    ReplayBedrockClient,
    network_blocked,
)
from tests.support.container import container_runtime_available

pytestmark = pytest.mark.unit

_PING: dict[str, Any] = {
    "modelId": "example.model-v1",
    "messages": [{"role": "user", "content": [{"text": "ping"}]}],
}


def test_runtime_unavailable_when_docker_missing_or_dangling() -> None:
    # shutil.which returns None for both an absent and a dangling-symlink binary.
    assert container_runtime_available(which=lambda _n: None) is False


def test_runtime_unavailable_when_daemon_unreachable() -> None:
    def run(*_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(returncode=1)

    assert container_runtime_available(which=lambda _n: "/bin/docker", run=run) is False


@pytest.mark.parametrize(
    "exc", [FileNotFoundError(), subprocess.TimeoutExpired("docker", 1)]
)
def test_runtime_unavailable_on_os_error_or_timeout(exc: Exception) -> None:
    def run(*_a: Any, **_k: Any) -> Any:
        raise exc

    assert container_runtime_available(which=lambda _n: "/bin/docker", run=run) is False


def test_runtime_available_when_daemon_answers() -> None:
    def run(*_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(returncode=0)

    assert container_runtime_available(which=lambda _n: "/bin/docker", run=run) is True


def test_replay_returns_recorded_response(
    bedrock_replay: Callable[[str], ReplayBedrockClient],
) -> None:
    client = bedrock_replay("example_converse.json")
    out = client.converse(**_PING)
    assert out["output"]["message"]["content"] == [{"text": "pong"}]
    assert out["usage"]["totalTokens"] == 4
    out["usage"]["totalTokens"] = 0  # mutation must not leak into the next replay
    assert client.converse(**_PING)["usage"]["totalTokens"] == 4


def test_replay_refuses_unrecorded_request(
    bedrock_replay: Callable[[str], ReplayBedrockClient],
) -> None:
    client = bedrock_replay("example_converse.json")
    with pytest.raises(RecordingMissError):
        client.converse(modelId="other", messages=[])
    with pytest.raises(RecordingMissError):
        client.invoke_model(**_PING)


def test_replay_rejects_unknown_recording_version(tmp_path: Any) -> None:
    rec = tmp_path / "r.json"
    rec.write_text('{"version": 2, "interactions": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="version"):
        ReplayBedrockClient(rec)


def test_network_is_blocked_under_fixture(no_network: None) -> None:
    with pytest.raises(NetworkAccessError):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(NetworkAccessError):
        socket.getaddrinfo("blocked.invalid", 443)


def test_replay_key_separates_operation_from_request_kwargs(tmp_path: Path) -> None:
    # A request kwarg literally named "operation" must not alias the operation itself.
    rec = tmp_path / "r.json"
    rec.write_text(
        json.dumps(
            {
                "version": 1,
                "interactions": [
                    {
                        "operation": "converse",
                        "request": {"modelId": "m", "operation": "invoke_model"},
                        "response": {"ok": "converse-with-kwarg"},
                    },
                    {
                        "operation": "invoke_model",
                        "request": {"modelId": "m"},
                        "response": {"ok": "invoke"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    client = ReplayBedrockClient(rec)
    assert client.converse(modelId="m", operation="invoke_model") == {
        "ok": "converse-with-kwarg"
    }
    assert client.invoke_model(modelId="m") == {"ok": "invoke"}
    # the colliding spelling no longer matches the other operation's recording
    with pytest.raises(RecordingMissError):
        client.converse(modelId="m")
    with pytest.raises(RecordingMissError):
        client.invoke_model(modelId="m", operation="invoke_model")


def test_runtime_probe_passes_timeout_and_closes_stdin() -> None:
    seen: dict[str, Any] = {}

    def run(cmd: list[str], **kwargs: Any) -> Any:
        seen.update(kwargs)
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=0)

    assert container_runtime_available(
        which=lambda _n: "/bin/docker", run=run, timeout=3.5
    )
    assert seen["timeout"] == 3.5
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["cmd"] == ["/bin/docker", "info"]


def test_replay_matches_kwargs_in_any_order(
    bedrock_replay: Callable[[str], ReplayBedrockClient],
) -> None:
    client = bedrock_replay("example_converse.json")
    reordered = dict(reversed(list(_PING.items())))
    assert list(reordered) != list(_PING)
    assert client.converse(**reordered)["usage"]["totalTokens"] == 4


def test_replay_client_records_calls(
    bedrock_replay: Callable[[str], ReplayBedrockClient],
) -> None:
    client = bedrock_replay("example_converse.json")
    client.converse(**_PING)
    with pytest.raises(RecordingMissError):
        client.invoke_model(**_PING)
    assert client.calls == [("converse", _PING), ("invoke_model", _PING)]


def test_socket_connect_and_connect_ex_are_blocked(no_network: None) -> None:
    sock = socket.socket()
    try:
        with pytest.raises(NetworkAccessError):
            sock.connect(("127.0.0.1", 9))
        with pytest.raises(NetworkAccessError):
            sock.connect_ex(("127.0.0.1", 9))
    finally:
        sock.close()


def test_sendto_and_sendmsg_are_blocked(no_network: None) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(NetworkAccessError):
            sock.sendto(b"x", ("127.0.0.1", 9))
        with pytest.raises(NetworkAccessError):
            sock.sendmsg([b"x"], [], 0, ("127.0.0.1", 9))
    finally:
        sock.close()


@pytest.mark.parametrize("name", ["gethostbyname", "gethostbyname_ex", "gethostbyaddr"])
def test_legacy_resolvers_are_blocked(name: str, no_network: None) -> None:
    target = "127.0.0.1" if name == "gethostbyaddr" else "blocked.invalid"
    with pytest.raises(NetworkAccessError):
        getattr(socket, name)(target)


def test_all_patched_socket_entry_points_restored() -> None:
    mod = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")
    sock = ("connect", "connect_ex", "sendto", "sendmsg")
    saved = [getattr(socket, n) for n in mod] + [
        getattr(socket.socket, n) for n in sock
    ]
    with network_blocked():
        pass
    after = [getattr(socket, n) for n in mod] + [
        getattr(socket.socket, n) for n in sock
    ]
    assert after == saved


def test_network_originals_restored_after_block() -> None:
    saved = (socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex)
    with network_blocked():
        assert socket.getaddrinfo is not saved[0]
    assert (
        socket.getaddrinfo,
        socket.socket.connect,
        socket.socket.connect_ex,
    ) == saved


def test_bedrock_replay_fixture_alone_blocks_sockets(
    bedrock_replay: Callable[[str], ReplayBedrockClient],
) -> None:
    # requests only bedrock_replay; the no_network dependency must still be active
    with pytest.raises(NetworkAccessError):
        socket.getaddrinfo("blocked.invalid", 443)
    sock = socket.socket()
    try:
        with pytest.raises(NetworkAccessError):
            sock.connect(("127.0.0.1", 9))
    finally:
        sock.close()


def test_all_patched_entry_points_restored_when_block_raises() -> None:
    mod = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")
    sock = ("connect", "connect_ex", "sendto", "sendmsg")
    saved = [getattr(socket, n) for n in mod] + [
        getattr(socket.socket, n) for n in sock
    ]
    with pytest.raises(RuntimeError, match="boom"):
        with network_blocked():
            raise RuntimeError("boom")
    after = [getattr(socket, n) for n in mod] + [
        getattr(socket.socket, n) for n in sock
    ]
    assert len(after) == 8
    assert after == saved

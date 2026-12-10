"""Parsing and boundary code of kras.startup.probes, with Docker/sockets/HTTP faked."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import ssl
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

import pytest

from kras.s3sig import sigv4_authorization
from kras.startup import checks, probes
from kras.startup.checks import PortBinding, run_checks
from kras.startup.probes import (
    collect_facts,
    der_subject_issuer,
    parse_compose_service_env,
    parse_env,
    parse_listening_ports,
    parse_ls_names,
    parse_ls_paths,
    parse_network_peers,
    parse_port_bindings,
    probe_plaintext,
    probe_tls,
    s3_list_buckets_status,
)

# The secret key printed in AWS's published SigV4 test suite (documentation, not a credential).
AWS_DOC_EXAMPLE_SK = "wJalrXUtnFEMI/K7MDENG+bPx" + "RfiCYEXAMPLEKEY"
LEAK_MARKER = "must-not" + "-be-kept"

INSPECT_OPENSEARCH: dict[str, Any] = {
    "Id": "abc123",
    "Config": {
        "Env": [
            "OPENSEARCH_ADMIN_PASSWORD=do-not-keep-me",
            "DISABLE_INSTALL_DEMO_CONFIG=true",
            "PATH=/usr/bin",
        ],
        "Labels": {"com.docker.compose.service": "opensearch"},
    },
    "NetworkSettings": {
        "Ports": {
            "9200/tcp": [{"HostIp": "127.0.0.1", "HostPort": "19200"}],
            "9300/tcp": None,
        }
    },
}


# traces: AC-11.4.4
def test_parse_port_bindings_keeps_host_ip_and_skips_unpublished_ports() -> None:
    assert parse_port_bindings("opensearch", INSPECT_OPENSEARCH) == [
        PortBinding("opensearch", 9200, "127.0.0.1", 19200)
    ]


# traces: AC-11.4.4
def test_parse_port_bindings_reports_a_wildcard_host_ip() -> None:
    inspect = {
        "NetworkSettings": {
            "Ports": {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}
        }
    }
    assert parse_port_bindings("postgres", inspect) == [
        PortBinding("postgres", 5432, "0.0.0.0", 5432)
    ]


# traces: AC-11.4.4
def test_parse_port_bindings_without_network_settings_is_empty() -> None:
    assert parse_port_bindings("x", {}) == []
    assert parse_port_bindings("x", {"NetworkSettings": {"Ports": None}}) == []


def test_parse_env_keeps_only_requested_names() -> None:
    env = parse_env(INSPECT_OPENSEARCH, frozenset({"DISABLE_INSTALL_DEMO_CONFIG"}))
    assert env == {"DISABLE_INSTALL_DEMO_CONFIG": "true"}


def test_parse_env_without_filter_keeps_all_and_splits_on_first_equals() -> None:
    inspect = {"Config": {"Env": ["A=b=c", "EMPTY="]}}
    assert parse_env(inspect) == {"A": "b=c", "EMPTY": ""}


def test_parse_ls_paths_joins_each_entry_to_its_directory_header() -> None:
    out = "/cfg:\nopensearch.yml\ncerts\n\n/cfg/certs:\nnode.pem\nca.pem\n"
    assert parse_ls_paths(out) == (
        "/cfg/opensearch.yml",
        "/cfg/certs",
        "/cfg/certs/node.pem",
        "/cfg/certs/ca.pem",
    )
    assert parse_ls_paths("") == ()


def test_parse_ls_names_drops_headers_and_blank_lines() -> None:
    out = "/cfg:\njvm.options\nopensearch.yml\n\n/cfg/certs:\nnode.pem\n"
    assert parse_ls_names(out) == ("jvm.options", "opensearch.yml", "node.pem")


def test_parse_compose_service_env() -> None:
    cfg = json.dumps({"services": {"app": {"environment": {"A": "1", "B": None}}}})
    assert parse_compose_service_env(cfg, "app") == {"A": "1", "B": ""}
    assert parse_compose_service_env(cfg, "missing") == {}


# traces: AC-11.4.4
def test_sigv4_matches_the_published_aws_get_vanilla_vector() -> None:
    auth = sigv4_authorization(
        method="GET",
        path="/",
        headers={"Host": "example.amazonaws.com", "X-Amz-Date": "20150830T123600Z"},
        payload_sha256=hashlib.sha256(b"").hexdigest(),
        access_key="AKIDEXAMPLE",
        secret_key=AWS_DOC_EXAMPLE_SK,
        region="us-east-1",
        service="service",
        amz_date="20150830T123600Z",
    )
    assert auth == (
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )


class FakeHttp:
    """Stands in for http.client.HTTPConnection (the network boundary)."""

    requests: ClassVar[list[tuple[str, str, dict[str, str]]]] = []
    status = 403
    fail = False

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host, self.port = host, port

    def request(self, method: str, path: str, headers: Mapping[str, str]) -> None:
        if FakeHttp.fail:
            raise ConnectionRefusedError("refused")
        FakeHttp.requests.append((method, path, dict(headers)))

    def getresponse(self) -> Any:
        return type("R", (), {"status": FakeHttp.status})()

    def close(self) -> None:
        pass


@pytest.fixture
def fake_http(monkeypatch: pytest.MonkeyPatch) -> type[FakeHttp]:
    FakeHttp.requests, FakeHttp.status, FakeHttp.fail = [], 403, False
    monkeypatch.setattr(http.client, "HTTPConnection", FakeHttp)
    return FakeHttp


# traces: AC-11.4.4
def test_unsigned_s3_request_carries_no_authorization(
    fake_http: type[FakeHttp],
) -> None:
    assert s3_list_buckets_status("127.0.0.1", 8333, None) == 403
    assert fake_http.requests == [("GET", "/", {})]


# traces: AC-11.4.4
def test_signed_s3_request_names_the_access_key_and_is_dated_by_the_injected_clock(
    fake_http: type[FakeHttp],
) -> None:
    fake_http.status = 200
    status = s3_list_buckets_status(
        "127.0.0.1",
        8333,
        ("AKEY", "SECRET"),
        now=lambda: datetime(2026, 12, 5, 1, 2, 3, tzinfo=UTC),
    )
    assert status == 200
    ((method, path, headers),) = fake_http.requests
    assert (method, path) == ("GET", "/")
    assert headers["x-amz-date"] == "20261205T010203Z"
    assert headers["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKEY/20261205/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature="
    )


# traces: AC-11.4.4
def test_s3_connection_error_is_none(fake_http: type[FakeHttp]) -> None:
    fake_http.fail = True
    assert s3_list_buckets_status("127.0.0.1", 8333, None) is None


class FakeSocket:
    def __init__(self, reply: bytes = b"", fail: bool = False) -> None:
        self.reply, self.fail, self.sent = reply, fail, b""

    def __enter__(self) -> FakeSocket:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def settimeout(self, t: float) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, n: int) -> bytes:
        if self.fail:
            raise TimeoutError
        return self.reply[:n]


def _connect(sock: FakeSocket) -> Any:
    def connect(addr: tuple[str, int], timeout: float) -> socket.socket:
        return sock  # type: ignore[return-value]

    return connect


# traces: AC-11.4.4
def test_plaintext_probe_true_when_http_answers() -> None:
    sock = FakeSocket(b"HTTP/1.1 400 Bad Request")
    assert probe_plaintext("127.0.0.1", 9200, connect=_connect(sock)) is True
    assert sock.sent.startswith(b"GET / HTTP/1.0")


# traces: AC-11.4.4
@pytest.mark.parametrize("reply", [b"\x15\x03\x01\x00\x02\x02\x16", b""])
def test_plaintext_probe_false_for_tls_alert_or_silence(reply: bytes) -> None:
    assert (
        probe_plaintext("127.0.0.1", 9200, connect=_connect(FakeSocket(reply))) is False
    )


# traces: AC-11.4.4
def test_plaintext_probe_false_when_connection_fails() -> None:
    def connect(addr: tuple[str, int], timeout: float) -> socket.socket:
        raise ConnectionRefusedError

    assert probe_plaintext("127.0.0.1", 9200, connect=connect) is False
    assert (
        probe_plaintext("127.0.0.1", 9200, connect=_connect(FakeSocket(fail=True)))
        is False
    )


# traces: AC-11.4.3
def test_tls_probe_with_an_unreadable_ca_file_is_unverified(tmp_path: Path) -> None:
    probe = probe_tls("127.0.0.1", 9200, tmp_path / "missing-ca.pem", connect=_refuse)
    assert probe.verified is False
    assert probe.error.startswith("FileNotFoundError")
    assert (probe.subject, probe.issuer) == ("", "")


def _refuse(addr: tuple[str, int], timeout: float) -> socket.socket:
    raise ConnectionRefusedError("no listener in the unit test")


# --- collect_facts wiring ----------------------------------------------------------------


def _inspect(
    service: str,
    env: Sequence[str],
    ports: Mapping[str, Any],
    cmd: Sequence[str] = (),
    entrypoint: Sequence[str] = (),
    networks: Sequence[str] = ("p_default",),
) -> dict[str, Any]:
    return {
        "Id": f"id-{service}",
        "Config": {
            "Env": list(env),
            "Cmd": list(cmd),
            "Entrypoint": list(entrypoint),
            "Labels": {"com.docker.compose.service": service},
        },
        "NetworkSettings": {
            "Ports": dict(ports),
            "Networks": {n: {} for n in networks},
        },
    }


# /proc/net/tcp as the kernel prints it: S3 on 0.0.0.0:8333 (0x208D), the master on
# 127.0.0.1:9333 (0x2475), and a non-listening (state 01) socket on 0.0.0.0:8080.
PROC_NET_TCP = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    "   0: 00000000:208D 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1 1 0\n"
    "   1: 0100007F:2475 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2 1 0\n"
    "   2: 00000000:1F90 0100007F:9999 01 00000000:00000000 00:00000000 00000000     0        0 3 1 0\n"
)
PROC_NET_TCP6 = (
    "  sl  local_address                         remote_address                        st tx_queue\n"
    "   0: 00000000000000000000000000000000:479D 00000000000000000000000000000000:0000 0A 0:0 00:0 0 0 0 1 1 0\n"
    "   1: 00000000000000000000000001000000:22B8 00000000000000000000000000000000:0000 0A 0:0 00:0 0 0 0 1 1 0\n"
    "   2: 0000000000000000FFFF00000100007F:1F90 00000000000000000000000000000000:0000 0A 0:0 00:0 0 0 0 1 1 0\n"
)


def _fake_docker(
    *,
    kc_conf: str = "",
    kc_open: Sequence[int] = (),
    opensearch_certs: Mapping[str, str] | None = None,
    kc_cmd: Sequence[str] = ("start", "--optimized"),
    kc_env: Sequence[str] = (),
    objectstore_networks: Sequence[str] = ("p_objects",),
    app_networks: Sequence[str] = ("p_default", "p_objects"),
) -> Any:
    certs = opensearch_certs or {}
    items = [
        _inspect(
            "opensearch",
            ["DISABLE_INSTALL_DEMO_CONFIG=true", "OPENSEARCH_ADMIN_PASSWORD=pw"],
            {"9200/tcp": [{"HostIp": "127.0.0.1", "HostPort": "19200"}]},
        ),
        _inspect(
            "keycloak",
            [
                "KC_DB=postgres",
                "KC_DB_URL=jdbc:postgresql://postgres:5432/keycloak",
                "KC_DB_PASSWORD=" + LEAK_MARKER,
                "KC_HTTPS_CERTIFICATE_FILE=/c.pem",
                "KC_HTTPS_CERTIFICATE_KEY_FILE=/k.pem",
                *kc_env,
            ],
            {"8443/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18443"}]},
            kc_cmd,
            ["/opt/keycloak/bin/kc.sh"],
        ),
        _inspect(
            "objectstore",
            [
                "AWS_ACCESS_KEY_ID=ACCESSKEYACCESSKEY1",
                "AWS_SECRET_ACCESS_KEY=" + "q" * 40,
            ],
            {"8333/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18333"}]},
            networks=objectstore_networks,
        ),
        _inspect(
            "postgres", [], {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "15432"}]}
        ),
        _inspect("app", [], {}, networks=app_networks),
    ]
    compose = {
        "services": {
            "app": {
                "environment": {
                    "KRAS_OPENSEARCH_URL": "https://opensearch:9200",
                    "KRAS_KEYCLOAK_URL": "https://keycloak:8443",
                }
            }
        }
    }
    calls: list[list[str]] = []

    def docker(args: Sequence[str]) -> str:  # noqa: PLR0911 - dispatcher over docker sub-commands
        calls.append(list(args))
        if args[0] == "ps":
            return "id-opensearch\nid-keycloak\nid-objectstore\nid-postgres\nid-app\n"
        if args[0] == "inspect":
            return json.dumps(items)
        if args[:2] == ["exec", "id-opensearch"]:
            if args[2] == "cat" and args[3] in certs:
                return certs[args[3]]
            if args[2] == "ls":
                names = "".join(f"{p.rsplit('/', 1)[1]}\n" for p in certs)
                return f"/cfg:\nopensearch.yml\ncerts\n/cfg/certs:\nnode.pem\n{names}"
            if args[2] == "cat":
                return "cluster.name: kras-local\n"
            if args[2] == "test":
                raise subprocess.CalledProcessError(1, "test")
        if args[:2] == ["exec", "id-keycloak"] and args[2] == "bash":
            script = args[4]
            if "keycloak.conf" in script:
                return kc_conf
            m = re.search(r"/dev/tcp/127.0.0.1/(\d+)", script)
            if m:
                return "open\n" if int(m.group(1)) in kc_open else "closed\n"
        if args[:2] == ["exec", "id-objectstore"] and args[2] == "sh":
            return PROC_NET_TCP + PROC_NET_TCP6
        if args[0] == "compose":
            return json.dumps(compose)
        raise AssertionError(f"unexpected docker call {args}")

    docker.calls = calls  # type: ignore[attr-defined]
    return docker


def _s3(addr_host: str, port: int, creds: tuple[str, str] | None) -> int | None:
    return 403


# traces: AC-11.4.3, AC-11.4.4
def test_collect_facts_assembles_every_component(tmp_path: Path) -> None:
    docker = _fake_docker()
    facts = _facts(tmp_path, docker)
    assert sorted((b.service, b.host_port) for b in facts.port_bindings) == [
        ("keycloak", 18443),
        ("objectstore", 18333),
        ("opensearch", 19200),
        ("postgres", 15432),
    ]
    assert facts.opensearch.config_files == ("opensearch.yml", "certs", "node.pem")
    assert facts.opensearch.opensearch_yml == "cluster.name: kras-local\n"
    assert dict(facts.opensearch.env_names) == {"DISABLE_INSTALL_DEMO_CONFIG": "true"}
    assert facts.opensearch.demo_installer_present is False
    assert facts.opensearch.served_cert.verified is False
    assert facts.keycloak.command == ("start", "--optimized")
    assert "KC_DB_PASSWORD" not in facts.keycloak.env
    assert LEAK_MARKER not in repr(facts)
    assert dict(facts.tls.api_urls) == {
        "opensearch": "https://opensearch:9200",
        "keycloak": "https://keycloak:8443",
    }
    assert dict(facts.tls.plaintext_answered) == {
        "opensearch": False,
        "keycloak": False,
    }
    assert facts.object_store.access_key == "ACCESSKEYACCESSKEY1"
    assert facts.object_store.secret_key == "q" * 40
    assert facts.object_store.anonymous_status == 403
    # connections were refused, so the TLS checks fail: the wiring reaches the checks
    by_name = {r.check: r.ok for r in run_checks(facts)}
    assert by_name["tls-between-services"] is False
    assert by_name["loopback-bindings-only"] is True
    assert by_name["keycloak-production-mode"] is True
    assert by_name["object-store-authentication"] is True


# traces: AC-11.4.4
def test_collect_facts_without_a_project_raises(tmp_path: Path) -> None:
    def docker(args: Sequence[str]) -> str:
        return ""

    with pytest.raises(
        RuntimeError, match="no containers found for compose project 'nope'"
    ):
        collect_facts(
            project="nope",
            compose_file=tmp_path / "c",
            env_file=tmp_path / "e",
            ca_file=tmp_path / "ca",
            docker=docker,
        )


def test_collect_facts_runs_compose_config_with_the_project_files_and_app_profile(
    tmp_path: Path,
) -> None:
    docker = _fake_docker()
    collect_facts(
        project="p",
        compose_file=tmp_path / "compose.yaml",
        env_file=tmp_path / "stack.env",
        ca_file=tmp_path / "ca.pem",
        docker=docker,
        connect=_refuse,
        s3_status=_s3,
    )
    compose_call = next(c for c in docker.calls if c[0] == "compose")
    assert compose_call[:5] == [
        "compose",
        "-p",
        "p",
        "-f",
        str(tmp_path / "compose.yaml"),
    ]
    assert "--profile" in compose_call


# --- listening sockets, networks ---------------------------------------------------------


# traces: AC-11.4.4
def test_parse_listening_ports_lists_only_listeners_beyond_loopback() -> None:
    # 9333 and the IPv6 ::1 / IPv4-mapped loopback sockets are loopback; the state-01 socket
    # is not listening; 8333 (IPv4 any) and 18333 (IPv6 any) are exposed.
    assert parse_listening_ports(PROC_NET_TCP + PROC_NET_TCP6) == (8333, 18333)


# traces: AC-11.4.4
def test_parse_listening_ports_ignores_garbage_and_empty_text() -> None:
    assert parse_listening_ports("") == ()
    assert parse_listening_ports("a b c 0A\nzz:zz x 0A\n   0: 12:34 y 0A") == ()


# traces: AC-11.4.4
def test_parse_listening_ports_reports_a_specific_interface_address() -> None:
    line = "   0: 0200A8C0:2475 00000000:0000 0A 0:0 00:0 0 0 0 1 1 0\n"  # 192.168.0.2:9333
    assert parse_listening_ports(line) == (9333,)


# traces: AC-11.4.4
def test_parse_network_peers_names_services_that_share_a_network() -> None:
    containers = {
        "objectstore": _inspect("objectstore", [], {}, networks=["p_objects"]),
        "app": _inspect("app", [], {}, networks=["p_default", "p_objects"]),
        "keycloak": _inspect("keycloak", [], {}, networks=["p_default"]),
        "bare": {"NetworkSettings": None},
    }
    assert parse_network_peers(containers, "objectstore") == ("app",)
    assert parse_network_peers(containers, "keycloak") == ("app",)


def _facts(tmp_path: Path, docker: Any, *, keycloak_tls_ok: bool = True) -> Any:
    """collect_facts with fakes; the Keycloak 8443 handshake succeeds unless told otherwise."""
    real = probes.probe_tls

    def fake_probe_tls(host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        result = real(host, port, *args, **kwargs)  # keeps spies on probe_tls working
        if port == 18443 and keycloak_tls_ok and host == "127.0.0.1":
            if kwargs.get("server_hostname", "localhost") == "localhost":
                return checks.CertProbe(verified=True)
        return result

    with mock.patch.object(probes, "probe_tls", fake_probe_tls):
        return collect_facts(
            project="p",
            compose_file=tmp_path / "compose.yaml",
            env_file=tmp_path / "stack.env",
            ca_file=tmp_path / "ca.pem",
            docker=docker,
            connect=_refuse,
            fetch_cert=_no_cert,
            s3_status=_s3,
        )


def _no_cert(addr: tuple[str, int], timeout: float) -> str:
    raise ConnectionRefusedError("no listener in the unit test")


# traces: AC-11.4.4
def test_collect_facts_reports_the_object_store_listeners_and_network_peers(
    tmp_path: Path,
) -> None:
    facts = _facts(tmp_path, _fake_docker())
    assert facts.object_store.non_loopback_listeners == (8333, 18333)
    assert facts.object_store.network_peers == ("app",)
    wide = _facts(
        tmp_path, _fake_docker(objectstore_networks=("p_default", "p_objects"))
    )
    assert wide.object_store.network_peers == (
        "app",
        "keycloak",
        "opensearch",
        "postgres",
    )
    result = {r.check: r for r in run_checks(wide)}["object-store-authentication"]
    assert result.problems == (
        "keycloak shares a Docker network with the object store",
        "opensearch shares a Docker network with the object store",
        "postgres shares a Docker network with the object store",
    )


# traces: AC-11.4.4
def test_collect_facts_object_store_without_readable_sockets_is_unknown(
    tmp_path: Path,
) -> None:
    base = _fake_docker()

    def docker(args: Sequence[str]) -> str:
        if args[:2] == ["exec", "id-objectstore"]:
            return "\n"
        return str(base(args))

    assert _facts(tmp_path, docker).object_store.non_loopback_listeners is None


# --- Keycloak facts -----------------------------------------------------------------------


# traces: AC-11.4.4
def test_collect_facts_probes_8080_and_reads_entrypoint_command_and_conf(
    tmp_path: Path,
) -> None:
    docker = _fake_docker(kc_conf="# nothing\n")
    kc = _facts(tmp_path, docker).keycloak
    assert kc.entrypoint == ("/opt/keycloak/bin/kc.sh",)
    assert kc.command == ("start", "--optimized")
    assert kc.conf_text == "# nothing\n"
    assert kc.plain_http_open == ()
    probed = [
        m.group(1)
        for c in docker.calls
        if c[:2] == ["exec", "id-keycloak"]
        and (m := re.search(r"tcp/127.0.0.1/(\d+)", c[4]))
    ]
    assert probed == ["8080"]


# traces: AC-11.4.4
def test_collect_facts_probes_the_configured_plain_http_ports_too(
    tmp_path: Path,
) -> None:
    docker = _fake_docker(
        kc_cmd=("start", "--optimized", "--http-port", "8081"),
        kc_env=("KC_HTTP_PORT=8082", "KC_HTTP_PORT_X=1"),
        kc_open=(8081,),
    )
    kc = _facts(tmp_path, docker).keycloak
    assert kc.plain_http_open == (8081,)
    probed = sorted(
        int(m.group(1))
        for c in docker.calls
        if c[:2] == ["exec", "id-keycloak"]
        and (m := re.search(r"tcp/127.0.0.1/(\d+)", c[4]))
    )
    assert probed == [8080, 8081, 8082]


# traces: AC-11.4.4
@pytest.mark.parametrize("port", ["\xb2", chr(0x663), "", "80a", chr(0x668) * 4])
def test_collect_facts_ignores_a_non_ascii_or_malformed_plain_http_port(
    tmp_path: Path, port: str
) -> None:
    """``str.isdigit()`` accepts "\\xb2" and other scripts, and ``int()`` then raised."""
    docker = _fake_docker(
        kc_cmd=("start", "--optimized", "--http-port", port),
        kc_env=(f"KC_HTTP_PORT={port}",),
    )
    kc = _facts(tmp_path, docker).keycloak
    assert kc.plain_http_open == ()
    probed = sorted(
        int(m.group(1))
        for c in docker.calls
        if c[:2] == ["exec", "id-keycloak"]
        and (m := re.search(r"tcp/127.0.0.1/(\d+)", c[4]))
    )
    assert probed == [8080]  # only the default port is probed


# traces: AC-11.4.4
@pytest.mark.parametrize(
    ("kwargs", "problem"),
    [
        (
            {"kc_open": (8080,)},
            "Keycloak accepts plain HTTP connections on port(s) 8080",
        ),
        (
            {"kc_conf": "http-enabled=true\n"},
            "keycloak.conf enables plain HTTP (http-enabled)",
        ),
        (
            {"kc_cmd": ("start", "--optimized", "--http-enabled", "true")},
            "Keycloak command enables plain HTTP",
        ),
        ({"kc_cmd": ("start-dev",)}, "Keycloak runs in dev mode (start-dev)"),
    ],
)
def test_collected_keycloak_bypasses_fail_the_production_check(
    tmp_path: Path, kwargs: dict[str, Any], problem: str
) -> None:
    facts = _facts(tmp_path, _fake_docker(**kwargs))
    result = {r.check: r for r in run_checks(facts)}["keycloak-production-mode"]
    assert problem in result.problems


# traces: AC-11.4.4
def test_a_failing_keycloak_exec_raises_instead_of_reading_as_closed(
    tmp_path: Path,
) -> None:
    base = _fake_docker()

    def docker(args: Sequence[str]) -> str:
        if args[:3] == ["exec", "id-keycloak", "bash"] and "/dev/tcp" in args[4]:
            raise subprocess.CalledProcessError(126, "bash")
        return str(base(args))

    with pytest.raises(subprocess.CalledProcessError):
        _facts(tmp_path, docker)


# --- certificates on disk, TLS host names ---------------------------------------------------


def _self_signed_pem(tmp_path: Path) -> tuple[str, str]:
    key, crt = tmp_path / "k.key", tmp_path / "c.crt"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(crt),
            "-days",
            "2",
            "-subj",
            "/CN=unit-test",
        ],
        capture_output=True,
        check=True,
    )
    text = crt.read_text()
    der = ssl.PEM_cert_to_DER_cert(text)
    return text, hashlib.sha256(der).hexdigest()


# traces: AC-11.4.3
def test_collect_facts_fingerprints_every_certificate_file_under_the_config_dir(
    tmp_path: Path,
) -> None:
    pem, digest = _self_signed_pem(tmp_path)
    key_only = (
        "-----BEGIN " + "PRIVATE KEY-----\nAAAA\n-----END " + "PRIVATE KEY-----\n"
    )
    docker = _fake_docker(
        opensearch_certs={
            "/cfg/certs/server.pem": pem,
            "/cfg/certs/node-key.pem": key_only,
        }
    )
    facts = _facts(tmp_path, docker)
    assert facts.opensearch.config_certs == (("/cfg/certs/server.pem", digest),)


# traces: AC-11.4.3
def test_renamed_demo_certificate_on_disk_fails_the_check_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem, digest = _self_signed_pem(tmp_path)
    monkeypatch.setattr(checks, "DEMO_CERT_SHA256", {digest: "kirk.pem"})
    facts = _facts(
        tmp_path, _fake_docker(opensearch_certs={"/cfg/certs/server.pem": pem})
    )
    result = {r.check: r for r in run_checks(facts)}["opensearch-no-demo-security"]
    assert (
        "/cfg/certs/server.pem is the stock OpenSearch demo certificate kirk.pem "
        f"(sha256 {digest})" in result.problems
    )


# traces: AC-11.4.4
def test_collect_facts_verifies_each_service_under_the_host_name_in_its_api_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[int, str]] = []
    real = probes.probe_tls

    def spy(host: str, port: int, ca_file: Path, **kwargs: Any) -> Any:
        asked.append((port, kwargs.get("server_hostname", "localhost")))
        return real(host, port, ca_file, **kwargs)

    monkeypatch.setattr(probes, "probe_tls", spy)
    facts = _facts(tmp_path, _fake_docker())
    # the OpenSearch served-certificate probe and the Keycloak one use "localhost"; the
    # API-host probes use the names from the API URLs
    assert sorted(asked) == [
        (18443, "keycloak"),
        (18443, "localhost"),
        (19200, "localhost"),
        (19200, "opensearch"),
    ]
    assert set(facts.tls.api_host_handshakes) == {"opensearch", "keycloak"}
    assert all(not p.verified for p in facts.tls.api_host_handshakes.values())


# traces: AC-11.4.3
def test_der_reader_rejects_garbage_and_truncated_input() -> None:
    for blob in (b"", b"\x00", b"\x30\x03\x01", b"\x30\x00", b"\x31\x00"):
        with pytest.raises(ValueError, match="cannot read the certificate names"):
            der_subject_issuer(blob)


# traces: AC-11.4.3
def test_tls_probe_without_a_readable_certificate_keeps_the_verification_error(
    tmp_path: Path,
) -> None:
    def connect(addr: tuple[str, int], timeout: float) -> socket.socket:
        raise ssl.SSLCertVerificationError("self-signed")

    pem, _ = _self_signed_pem(tmp_path)
    ca = tmp_path / "c.crt"
    got = probe_tls("127.0.0.1", 1, ca, connect=connect, fetch_cert=lambda a, t: pem)
    assert (got.verified, got.subject, got.subject_attrs) == (
        False,
        "CN=unit-test",
        (("CN", "unit-test"),),
    )
    broken = probe_tls("127.0.0.1", 1, ca, connect=connect, fetch_cert=_no_cert)
    assert broken.verified is False and broken.sha256 == "" and broken.subject == ""
    assert broken.error.startswith("SSLCertVerificationError")
    junk = probe_tls(
        "127.0.0.1",
        1,
        ca,
        connect=connect,
        fetch_cert=lambda a,
        t: "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
    )
    assert junk.verified is False and junk.sha256 == ""


# --- ordering of the Keycloak probes; config-file; container selection -----------------------


def _kc_probed(docker: Any) -> list[str]:
    return [
        m.group(1)
        for c in docker.calls
        if c[:2] == ["exec", "id-keycloak"]
        and len(c) > 4
        and (m := re.search(r"tcp/127.0.0.1/(\d+)", c[4]))
    ]


# traces: AC-11.4.4
def test_plain_http_ports_are_not_probed_until_the_tls_handshake_succeeds(
    tmp_path: Path,
) -> None:
    docker = _fake_docker(kc_open=(8080,))
    facts = _facts(tmp_path, docker, keycloak_tls_ok=False)
    assert _kc_probed(docker) == []
    assert facts.keycloak.plain_http_open is None
    result = {r.check: r for r in run_checks(facts)}["keycloak-production-mode"]
    assert result.ok is False
    assert "Keycloak plain HTTP port was not probed" in result.problems


# traces: AC-11.4.4
def test_plain_http_probe_runs_after_the_handshake_when_it_succeeds(
    tmp_path: Path,
) -> None:
    order: list[str] = []
    base = _fake_docker()

    def docker(args: Sequence[str]) -> str:
        if len(args) > 4 and "/dev/tcp/127.0.0.1/8080" in args[4]:
            order.append("plain-probe")
        return str(base(args))

    real = probes.probe_tls

    def fake_probe_tls(host: str, port: int, *a: Any, **k: Any) -> Any:
        if port == 18443:
            order.append("handshake")
            return checks.CertProbe(verified=True)
        return real(host, port, *a, **k)

    with mock.patch.object(probes, "probe_tls", fake_probe_tls):
        collect_facts(
            project="p",
            compose_file=tmp_path / "c",
            env_file=tmp_path / "e",
            ca_file=tmp_path / "ca",
            docker=docker,
            connect=_refuse,
            fetch_cert=_no_cert,
            s3_status=_s3,
        )
    assert order.index("handshake") < order.index("plain-probe")


# traces: AC-11.4.4
@pytest.mark.parametrize(
    ("kwargs"),
    [
        {"kc_cmd": ("start", "--optimized", "--config-file=/x/k.conf")},
        {"kc_cmd": ("start", "--optimized", "--config-file", "/x/k.conf")},
        {"kc_env": ("KC_CONFIG_FILE=/x/k.conf",)},
    ],
)
def test_a_custom_keycloak_config_file_is_flagged_for_review(
    tmp_path: Path, kwargs: dict[str, Any]
) -> None:
    facts = _facts(tmp_path, _fake_docker(**kwargs))
    result = {r.check: r for r in run_checks(facts)}["keycloak-production-mode"]
    assert result.ok is False
    assert any("config-file / KC_CONFIG_FILE" in p for p in result.problems)


# traces: AC-11.4.4
def test_no_config_file_problem_without_a_custom_config_file(tmp_path: Path) -> None:
    facts = _facts(tmp_path, _fake_docker())
    result = {r.check: r for r in run_checks(facts)}["keycloak-production-mode"]
    assert result.problems == ()


def _multi_docker(extra: list[dict[str, Any]]) -> Any:
    """Fake docker whose ``ps``/``inspect`` also return ``extra`` containers (ids x0, x1 ...)."""
    base = _fake_docker()
    base_items = json.loads(base(["inspect"]))
    ids = [i["Id"] for i in base_items] + [e["Id"] for e in extra]

    def docker(args: Sequence[str]) -> str:
        if args[0] == "ps":
            return "\n".join(ids) + "\n"
        if args[0] == "inspect":
            return json.dumps(base_items + extra)
        return str(base(args))

    return docker


def _extra(
    cid: str, service: str, *, running: bool = True, oneoff: bool = False
) -> dict[str, Any]:
    item = _inspect(service, [], {})
    item["Id"] = cid
    item["State"] = {"Running": running}
    item["Config"]["Labels"]["com.docker.compose.oneoff"] = (
        "True" if oneoff else "False"
    )
    return item


# traces: AC-11.4.4
def test_containers_skips_one_off_and_prefers_the_running_container() -> None:
    docker = _multi_docker(
        [
            _extra("run-1", "keycloak", oneoff=True),
            _extra("old-1", "postgres", running=False),
        ]
    )
    # the base fixture items carry no State: they count as running
    got = probes._containers(docker, "p")
    assert got["keycloak"]["Id"] == "id-keycloak"
    assert got["postgres"]["Id"] == "id-postgres"


# traces: AC-11.4.4
def test_containers_uses_a_stopped_container_when_no_running_one_exists() -> None:
    docker = _multi_docker([_extra("old-1", "worker", running=False)])
    assert probes._containers(docker, "p")["worker"]["Id"] == "old-1"


# traces: AC-11.4.4
def test_containers_fails_when_a_service_has_two_running_containers() -> None:
    docker = _multi_docker([_extra("dup-1", "keycloak")])
    with pytest.raises(RuntimeError, match="'keycloak' has 2 running containers"):
        probes._containers(docker, "p")

"""The real local stack passes the startup checks; demo and default-credential variants fail.

Needs Docker (skipped without a runtime) and pulls/builds the pinned images on first use.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import ssl
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kras.startup.checks import (
    DEMO_CERT_SHA256,
    check_keycloak_production,
    check_loopback_only,
    check_no_demo_security,
    check_object_store_auth,
    run_checks,
)
from kras.startup.cli import main as cli_main
from kras.startup.probes import (
    OPENSEARCH_CONFIG_DIR,
    _tcp_open,
    collect_facts,
    gather_keycloak,
    gather_object_store,
    gather_opensearch,
    parse_port_bindings,
    probe_tls,
    run_docker,
    s3_list_buckets_status,
)
from tests.integration.conftest import CERT_SCRIPT, COMPOSE_FILE, Stack
from tests.integration.startup.conftest import (
    OPENSEARCH_UPSTREAM,
    SEAWEED_IMAGE,
    throwaway_container,
    wait_until,
)

pytestmark = pytest.mark.integration


def _facts(stack: Stack):  # type: ignore[no-untyped-def]
    return collect_facts(
        project=stack.project,
        compose_file=COMPOSE_FILE,
        env_file=stack.env_file,
        ca_file=stack.ca_file,
    )


# traces: AC-11.4.3, AC-11.4.4
def test_real_stack_passes_every_startup_check(stack: Stack) -> None:
    results = run_checks(_facts(stack))
    assert {r.check: (r.ok, r.problems) for r in results} == {
        "opensearch-no-demo-security": (True, ()),
        "loopback-bindings-only": (True, ()),
        "keycloak-production-mode": (True, ()),
        "tls-between-services": (True, ()),
        "object-store-authentication": (True, ()),
    }


# traces: AC-11.4.3, AC-11.4.4
def test_cli_exits_zero_on_the_real_stack(
    stack: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli_main(
        [
            "--project",
            stack.project,
            "--env-file",
            str(stack.env_file),
            "--compose-file",
            str(COMPOSE_FILE),
            "--ca-file",
            str(stack.ca_file),
        ]
    )
    assert rc == 0
    assert capsys.readouterr().out.splitlines() == [
        "ok   opensearch-no-demo-security",
        "ok   loopback-bindings-only",
        "ok   keycloak-production-mode",
        "ok   tls-between-services",
        "ok   object-store-authentication",
    ]


# traces: AC-11.4.4
def test_cli_exits_two_when_the_project_does_not_exist(stack: Stack) -> None:
    rc = cli_main(
        [
            "--project",
            "kras-it-nonexistent",
            "--env-file",
            str(stack.env_file),
            "--ca-file",
            str(stack.ca_file),
        ]
    )
    assert rc == 2


# traces: AC-11.4.4
def test_every_published_port_of_the_real_stack_is_on_loopback(stack: Stack) -> None:
    facts = _facts(stack)
    assert sorted(
        (b.service, b.container_port, b.host_ip) for b in facts.port_bindings
    ) == [
        ("keycloak", 8443, "127.0.0.1"),
        ("objectstore", 8333, "127.0.0.1"),
        ("opensearch", 9200, "127.0.0.1"),
        ("postgres", 5432, "127.0.0.1"),
    ]


# traces: AC-11.4.3
def test_opensearch_refuses_anonymous_and_default_admin_and_accepts_the_env_password(
    stack: Stack,
) -> None:
    ctx = ssl.create_default_context(cafile=str(stack.ca_file))

    def get(auth: str | None) -> int:
        headers = {}
        if auth is not None:
            headers["Authorization"] = (
                "Basic " + base64.b64encode(auth.encode()).decode()
            )
        conn = http.client.HTTPSConnection(
            "localhost", stack.ports["opensearch"], context=ctx, timeout=10
        )
        try:
            conn.request("GET", "/_cluster/health", headers=headers)
            return conn.getresponse().status
        finally:
            conn.close()

    assert get(None) == 401
    assert get("admin:admin") == 401
    assert get("admin:" + stack.env["OPENSEARCH_ADMIN_PASSWORD"]) == 200


# traces: AC-11.4.4
def test_keycloak_serves_oidc_discovery_over_tls_only(stack: Stack) -> None:
    ctx = ssl.create_default_context(cafile=str(stack.ca_file))
    answer: dict[str, Any] = {}

    def discovery_ready() -> bool:
        # The container is "healthy" once the port listens; Keycloak then finishes bootstrapping.
        conn = http.client.HTTPSConnection(
            "localhost", stack.ports["keycloak"], context=ctx, timeout=15
        )
        try:
            conn.request("GET", "/realms/master/.well-known/openid-configuration")
            resp = conn.getresponse()
            status, body = resp.status, resp.read()
        except OSError:
            return False
        finally:
            conn.close()
        if status != 200:
            return False
        answer["doc"] = json.loads(body)
        return True

    wait_until(discovery_ready, timeout=180, what="Keycloak to finish bootstrapping")
    assert (
        answer["doc"]["issuer"]
        == f"https://localhost:{stack.ports['keycloak']}/realms/master"
    )


# traces: AC-11.4.4
def test_object_store_accepts_the_configured_keys_and_refuses_everything_else(
    stack: Stack,
) -> None:
    port = stack.ports["objectstore"]
    keys = (stack.env["OBJECTSTORE_ACCESS_KEY"], stack.env["OBJECTSTORE_SECRET_KEY"])
    assert s3_list_buckets_status("127.0.0.1", port, keys) == 200
    assert s3_list_buckets_status("127.0.0.1", port, (keys[0], "x" * 40)) == 403
    assert s3_list_buckets_status("127.0.0.1", port, None) == 403


def test_postgres_has_the_rdkit_cartridge_and_a_separate_keycloak_database(
    stack: Stack,
) -> None:
    pg = stack.container_id("postgres")
    out = run_docker(
        [
            "exec",
            pg,
            "psql",
            "-U",
            "kras",
            "-d",
            "kras",
            "-tA",
            "-c",
            "create extension if not exists rdkit; select mol_amw('CCO')::numeric(6,2);",
        ]
    )
    assert out.splitlines()[-1] == "46.07"
    dbs = run_docker(
        [
            "exec",
            pg,
            "psql",
            "-U",
            "kras",
            "-d",
            "kras",
            "-tA",
            "-c",
            "select datname from pg_database order by 1",
        ]
    )
    assert "keycloak" in dbs.split()


# traces: AC-0.6.4
def test_app_image_state_mount_point_is_owned_by_the_service_uid_on_a_named_volume(
    stack: Stack,
) -> None:
    volume = f"{stack.project}_kras-state"
    out = run_docker(
        [
            "run",
            "--rm",
            "-v",
            f"{volume}:/var/lib/kras",
            "--entrypoint",
            "stat",
            "kras/app:dev",
            "-c",
            "%u:%g %a",
            "/var/lib/kras",
        ]
    )
    assert out.strip() == "10001:10001 700"


# traces: AC-0.6.4
def test_service_uid_can_use_the_state_volume_through_the_config_loader_location_checks(
    stack: Stack,
) -> None:
    volume = f"{stack.project}_kras-state"
    code = (
        "import os; from kras.config.state_files import state_dir_from_environ as f; "
        "print(f(os.environ))"
    )
    out = run_docker(
        [
            "run",
            "--rm",
            "-v",
            f"{volume}:/var/lib/kras",
            "--entrypoint",
            "python",
            "kras/app:dev",
            "-c",
            code,
        ]
    )
    assert out.strip().endswith("/var/lib/kras")


# --- variants that must fail ------------------------------------------------------------------


# traces: AC-11.4.3
def test_stock_opensearch_with_demo_security_fails_the_demo_check(stack: Stack) -> None:
    demo_password = f"Dm0-{stack.env['OPENSEARCH_ADMIN_PASSWORD']}!9"
    with throwaway_container(
        OPENSEARCH_UPSTREAM,
        container_port=9200,
        docker_args=[
            "-m",
            "1g",
            "-e",
            "discovery.type=single-node",
            "-e",
            "OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx512m",
            "-e",
            f"OPENSEARCH_INITIAL_ADMIN_PASSWORD={demo_password}",
        ],
    ) as demo:

        def ready() -> bool:
            try:
                names = run_docker(
                    [
                        "exec",
                        demo.container,
                        "ls",
                        "-1A",
                        "/usr/share/opensearch/config",
                    ]
                ).split()
            except subprocess.CalledProcessError:
                return False
            return "esnode.pem" in names and "kirk.pem" in names

        wait_until(
            ready, timeout=240, what="the demo installer to write its certificates"
        )
        wait_until(
            lambda: _serves_tls(demo.port),
            timeout=240,
            what="the demo OpenSearch to answer TLS",
        )
        facts = gather_opensearch(run_docker, demo.inspect, demo.port, stack.ca_file)
    result = check_no_demo_security(facts)
    assert result.ok is False
    assert (
        "demo certificate files present: esnode-key.pem, esnode.pem, kirk-key.pem, kirk.pem, root-ca.pem"
        in result.problems
    )
    assert (
        "the demo installer (install_demo_configuration.sh) is present"
        in result.problems
    )
    assert "DISABLE_INSTALL_DEMO_CONFIG is not 'true'" in result.problems
    assert (
        "OPENSEARCH_INITIAL_ADMIN_PASSWORD is set (demo installer input)"
        in result.problems
    )
    assert (
        "opensearch.yml contains demo setting or DN 'unsafe_democertificates'"
        in result.problems
    )
    assert facts.served_cert.verified is False
    assert any(
        p.startswith("served certificate is not signed by the local CA")
        for p in result.problems
    )
    # The real stock demo certificate is recognised by fingerprint AND by name, although it is
    # not trusted: the certificate served is the demo esnode.pem.
    fp = facts.served_cert.sha256
    assert DEMO_CERT_SHA256[fp] == "esnode.pem"
    assert (
        f"served certificate is the stock OpenSearch demo certificate esnode.pem (sha256 {fp})"
        in result.problems
    )
    assert (
        "served certificate subject carries demo name 'CN=node-0.example.com'"
        in result.problems
    )
    assert (
        "served certificate subject carries demo name 'OU=node,O=node'"
        in result.problems
    )
    assert (
        "served certificate issuer carries demo name '*Example Com Inc*'"
        in result.problems
    )
    # the demo files on disk are matched by content too, not only by file name
    on_disk = {
        (path.rsplit("/", 1)[1], DEMO_CERT_SHA256.get(digest))
        for path, digest in facts.config_certs
    }
    assert {
        ("esnode.pem", "esnode.pem"),
        ("kirk.pem", "kirk.pem"),
        ("root-ca.pem", "root-ca.pem"),
    } <= on_disk
    assert (
        f"{OPENSEARCH_CONFIG_DIR}/esnode.pem is the stock OpenSearch demo certificate "
        f"esnode.pem (sha256 {fp})" in result.problems
    )  # the full run over the real stack with this OpenSearch swapped in fails only that check
    swapped = replace(_facts(stack), opensearch=facts)
    assert [r.check for r in run_checks(swapped) if not r.ok] == [
        "opensearch-no-demo-security"
    ]


def _serves_tls(port: int) -> bool:
    try:
        ssl.get_server_certificate(("127.0.0.1", port), timeout=5)
    except OSError:
        return False
    return True


def _wait_s3(port: int) -> None:
    wait_until(
        lambda: s3_list_buckets_status("127.0.0.1", port, None) is not None,
        timeout=90,
        what="the object store",
    )


S3_COMMAND = [
    "server",
    "-dir=/data",
    "-ip.bind=0.0.0.0",
    "-s3",
    "-s3.port=8333",
    "-master.volumeSizeLimitMB=64",
]


# traces: AC-11.4.4
def test_object_store_without_keys_allows_anonymous_access_and_fails(
    stack: Stack,
) -> None:
    with throwaway_container(
        SEAWEED_IMAGE, container_port=8333, command=S3_COMMAND
    ) as store:
        _wait_s3(store.port)
        facts = gather_object_store(store.inspect, store.port)
    assert facts.anonymous_status == 200
    result = check_object_store_auth(facts)
    assert result.ok is False
    assert "object store access key is empty or a known default" in result.problems
    assert "object store secret key is empty or a known default" in result.problems
    assert (
        "object store answered an unsigned request with 200 (anonymous access)"
        in result.problems
    )


# traces: AC-11.4.4
def test_object_store_with_default_keys_fails(stack: Stack) -> None:
    with throwaway_container(
        SEAWEED_IMAGE,
        container_port=8333,
        command=S3_COMMAND,
        docker_args=[
            "-e",
            "AWS_ACCESS_KEY_ID=seaweedfs",
            "-e",
            "AWS_SECRET_ACCESS_KEY=seaweedfs",
        ],
    ) as store:
        _wait_s3(store.port)
        facts = gather_object_store(store.inspect, store.port)
    assert facts.anonymous_status in (401, 403)
    assert facts.default_key_status["seaweedfs"] == 200
    result = check_object_store_auth(facts)
    assert result.ok is False
    assert "object store access key is empty or a known default" in result.problems
    assert "object store secret key is empty or a known default" in result.problems
    assert (
        "object store accepted the default credentials 'seaweedfs'" in result.problems
    )
    swapped = replace(_facts(stack), object_store=facts)
    assert [r.check for r in run_checks(swapped) if not r.ok] == [
        "object-store-authentication"
    ]


# traces: AC-11.4.4
def test_service_published_on_all_interfaces_fails_the_loopback_check(
    stack: Stack,
) -> None:
    with throwaway_container(
        SEAWEED_IMAGE, container_port=8333, command=S3_COMMAND, host_ip="0.0.0.0"
    ) as store:
        bindings = parse_port_bindings("objectstore", store.inspect)
    result = check_loopback_only(bindings)
    assert result.ok is False
    assert result.problems == (
        "objectstore:8333 is published on '0.0.0.0', not 127.0.0.1",
    )


# traces: AC-11.4.3
def test_probe_rejects_the_stack_certificate_under_a_different_ca(
    stack: Stack, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    gen = subprocess.run(
        ["bash", str(CERT_SCRIPT), str(other)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "KRAS_CA_BITS": "2048"},
    )
    assert gen.returncode == 0, gen.stderr
    probe = probe_tls("127.0.0.1", stack.ports["opensearch"], other / "ca.pem")
    assert probe.verified is False
    assert probe.error.startswith("SSLCertVerificationError")


# --- Keycloak plain-HTTP bypasses, caught on the real image ------------------------------------

KEYCLOAK_IMAGE = "kras/keycloak:26.8"


def _keycloak_args(
    stack: Stack, tmp_path: Path, conf: str | None, *, env_http_off: bool = True
) -> list[str]:
    """docker run arguments that make a throw-away Keycloak behave like the stack's own."""
    args = [
        "-m",
        "900m",
        "--network",
        stack.network("default"),
        "-e",
        "KC_DB_URL=jdbc:postgresql://postgres:5432/keycloak",
        "-e",
        "KC_DB_USERNAME=keycloak",
        "-e",
        f"KC_DB_PASSWORD={stack.env['KEYCLOAK_DB_PASSWORD']}",
        *(["-e", "KC_HTTP_ENABLED=false"] if env_http_off else []),
        "-e",
        "KC_HTTPS_CERTIFICATE_FILE=/opt/keycloak/conf/tls/keycloak.pem",
        "-e",
        "KC_HTTPS_CERTIFICATE_KEY_FILE=/opt/keycloak/conf/tls/keycloak-key.pem",
        "-e",
        "KC_HOSTNAME=https://localhost:8443",
        "-e",
        "JAVA_OPTS_KC_HEAP=-Xms128m -Xmx400m",
        "-v",
        f"{stack.certs_dir / 'keycloak.pem'}:/opt/keycloak/conf/tls/keycloak.pem:ro",
        "-v",
        f"{stack.certs_dir / 'keycloak-key.pem'}:/opt/keycloak/conf/tls/keycloak-key.pem:ro",
    ]
    if conf is not None:
        path = tmp_path / "keycloak.conf"
        path.write_text(conf)
        args += ["-v", f"{path}:/opt/keycloak/conf/keycloak.conf:ro"]
    return args


def _wait_for_keycloak_port(container: str, port: int) -> None:
    wait_until(
        lambda: _tcp_open(run_docker, container, port),
        timeout=240,
        what=f"Keycloak to listen on {port}",
    )


# traces: AC-11.4.4
def test_stack_keycloak_does_not_listen_on_plain_http(stack: Stack) -> None:
    facts = gather_keycloak(
        run_docker,
        json.loads(run_docker(["inspect", stack.container_id("keycloak")]))[0],
    )
    assert facts.plain_http_open == ()
    assert facts.entrypoint == ("/opt/keycloak/bin/kc.sh",)
    assert check_keycloak_production(facts).problems == ()


# traces: AC-11.4.4
def test_keycloak_started_with_the_space_separated_http_enabled_option_fails(
    stack: Stack, tmp_path: Path
) -> None:
    with throwaway_container(
        KEYCLOAK_IMAGE,
        container_port=8443,
        docker_args=_keycloak_args(stack, tmp_path, None),
        command=["start", "--optimized", "--http-enabled", "true"],
    ) as kc:
        _wait_for_keycloak_port(kc.container, 8080)
        facts = gather_keycloak(run_docker, kc.inspect)
    assert facts.plain_http_open == (8080,)
    problems = check_keycloak_production(facts).problems
    assert problems == (
        "Keycloak command enables plain HTTP",
        "Keycloak accepts plain HTTP connections on port(s) 8080",
    )
    swapped = replace(_facts(stack), keycloak=facts)
    assert [r.check for r in run_checks(swapped) if not r.ok] == [
        "keycloak-production-mode"
    ]


# traces: AC-11.4.4
def test_keycloak_with_http_enabled_only_in_keycloak_conf_fails(
    stack: Stack, tmp_path: Path
) -> None:
    # command line and environment look clean (KC_HTTP_ENABLED is unset, because Keycloak ranks
    # an environment variable above keycloak.conf and would hide the setting); only the conf
    # file and the live port show it
    with throwaway_container(
        KEYCLOAK_IMAGE,
        container_port=8443,
        docker_args=_keycloak_args(
            stack, tmp_path, "http-enabled=true\n", env_http_off=False
        ),
        command=["start", "--optimized"],
    ) as kc:
        _wait_for_keycloak_port(kc.container, 8080)
        facts = gather_keycloak(run_docker, kc.inspect)
    assert facts.command == ("start", "--optimized")
    assert "KC_HTTP_ENABLED" not in facts.env
    assert facts.conf_text == "http-enabled=true\n"
    assert check_keycloak_production(facts).problems == (
        "keycloak.conf enables plain HTTP (http-enabled)",
        "Keycloak accepts plain HTTP connections on port(s) 8080",
    )


# --- object store isolation --------------------------------------------------------------------

INTERNAL_PORTS = (9333, 8080, 8888, 19333, 18080, 18888)
# runs inside a container on a docker network: which of the store's ports accept a connection,
# and what the S3 port answers unsigned and signed with the configured keys
PROBE_FROM_NETWORK = """
import json, os, socket, sys
from kras.startup.probes import s3_list_buckets_status
host = sys.argv[1]
ports = [int(p) for p in sys.argv[2:]]
def reachable(port):
    try:
        socket.create_connection((host, port), 3).close()
        return True
    except OSError:
        return False
keys = (os.environ["AK"], os.environ["SK"])
print(json.dumps({
    "reachable": {str(p): reachable(p) for p in ports},
    "s3_unsigned": s3_list_buckets_status(host, 8333, None),
    "s3_signed": s3_list_buckets_status(host, 8333, keys),
    "s3_wrong_key": s3_list_buckets_status(host, 8333, (keys[0], "x" * 40)),
}))
"""


def _probe_store_from(
    network: str,
    host: str,
    keys: tuple[str, str],
    ports: tuple[int, ...] = INTERNAL_PORTS,
) -> dict[str, Any]:
    out = run_docker(
        [
            "run",
            "--rm",
            "--network",
            network,
            "-e",
            f"AK={keys[0]}",
            "-e",
            f"SK={keys[1]}",
            "--entrypoint",
            "python",
            "kras/app:dev",
            "-c",
            PROBE_FROM_NETWORK,
            host,
            *[str(p) for p in ports],
        ]
    )
    result: dict[str, Any] = json.loads(out.strip().splitlines()[-1])
    return result


# traces: AC-11.4.4
def test_container_on_the_objects_network_reaches_s3_but_not_the_internal_apis(
    stack: Stack,
) -> None:
    keys = (stack.env["OBJECTSTORE_ACCESS_KEY"], stack.env["OBJECTSTORE_SECRET_KEY"])
    seen = _probe_store_from(stack.network("objects"), "objectstore", keys)
    # master 9333, volume 8080, filer 8888 and their gRPC ports refuse connections
    assert seen["reachable"] == {str(p): False for p in INTERNAL_PORTS}
    # while S3 works with the configured keys and only with them
    assert seen["s3_signed"] == 200
    assert seen["s3_unsigned"] == 403
    assert seen["s3_wrong_key"] == 403


# traces: AC-11.4.4
def test_other_stack_services_cannot_resolve_or_reach_the_object_store(
    stack: Stack,
) -> None:
    code = (
        "import socket, sys\n"
        "try:\n"
        "    socket.getaddrinfo('objectstore', 8333)\n"
        "    print('resolved')\n"
        "except socket.gaierror:\n"
        "    print('unresolvable')\n"
    )
    out = run_docker(
        [
            "run",
            "--rm",
            "--network",
            stack.network("default"),
            "--entrypoint",
            "python",
            "kras/app:dev",
            "-c",
            code,
        ]
    )
    assert out.strip() == "unresolvable"
    facts = _facts(stack).object_store
    assert facts.network_peers == ()  # the app container is not running here
    assert facts.non_loopback_listeners == (8333, 18333)


# traces: AC-11.4.4
def test_unhardened_object_store_is_reachable_on_internal_ports_and_flagged(
    stack: Stack,
) -> None:
    # negative control: SeaweedFS started the common way binds every API to all interfaces
    with throwaway_container(
        SEAWEED_IMAGE, container_port=8333, command=S3_COMMAND
    ) as store:
        _wait_s3(store.port)
        ip = store.inspect["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
        keys = ("x" * 16, "y" * 32)
        seen = _probe_store_from("bridge", ip, keys, (9333, 8888))
        facts = gather_object_store(store.inspect, store.port)
    assert seen["reachable"] == {"9333": True, "8888": True}
    assert facts.non_loopback_listeners is not None
    assert {9333, 8080, 8888} <= set(facts.non_loopback_listeners)
    problems = check_object_store_auth(facts).problems
    assert any(
        p.startswith("object store listens beyond loopback on internal port(s)")
        for p in problems
    )

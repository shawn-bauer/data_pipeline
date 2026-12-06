"""Boundary code for the startup checks: gathers facts from Docker and the services.

Everything that touches Docker, sockets, TLS or HTTP is here and takes its boundary as an
argument (``docker`` runner, ``connect``, ``http``), so the parsing is unit-tested with
recorded output and the whole gathering is exercised by the integration tests on the real
stack. Secrets read from container environments (object store keys) stay inside the facts
objects, which hide them from ``repr``; only a small allow-list of variable names is kept
for the other services.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kras.startup.checks import (
    KEYCLOAK_PLAIN_HTTP_PORT,
    CertProbe,
    DnAttrs,
    KeycloakFacts,
    ObjectStoreFacts,
    OpenSearchFacts,
    PortBinding,
    StackFacts,
    TlsFacts,
    dn_attrs,
    dn_string,
    normalise_args,
    option_values,
)

Docker = Callable[[Sequence[str]], str]
Connect = Callable[[tuple[str, int], float], socket.socket]
HttpRequest = Callable[[str, int, str, str, Mapping[str, str]], int | None]

LOCALHOST = "127.0.0.1"
OPENSEARCH_CONFIG_DIR = "/usr/share/opensearch/config"
OPENSEARCH_INSTALLER = "/usr/share/opensearch/plugins/opensearch-security/tools/install_demo_configuration.sh"
OPENSEARCH_ENV_KEYS = frozenset(
    {
        "DISABLE_INSTALL_DEMO_CONFIG",
        "OPENSEARCH_INITIAL_ADMIN_PASSWORD",
        "DISABLE_SECURITY_PLUGIN",
    }
)
KEYCLOAK_CONF = "/opt/keycloak/conf/keycloak.conf"
KEYCLOAK_ENV_KEYS = frozenset(
    {
        "JAVA_OPTS",
        "JAVA_OPTS_APPEND",
        "KC_HTTP_PORT",
        "KC_DB",
        "KC_DB_URL",
        "KC_HTTP_ENABLED",
        "KC_CONFIG_FILE",
        "KC_HTTPS_CERTIFICATE_FILE",
        "KC_HTTPS_CERTIFICATE_KEY_FILE",
    }
)
API_URL_KEYS = {
    "opensearch": "KRAS_OPENSEARCH_URL",
    "keycloak": "KRAS_KEYCLOAK_URL",
}
# Candidate credentials an object store might have been left with. Each is tried signed.
DEFAULT_CREDENTIALS: Mapping[str, tuple[str, str]] = {
    "seaweedfs": ("seaweedfs", "seaweedfs"),
    "admin/admin": ("admin", "admin"),
    "minioadmin": ("minioadmin", "minioadmin"),
    "empty": ("", ""),
    "some_access_key1": ("some_access_key1", "some_secret_key1"),
}


def run_docker(args: Sequence[str]) -> str:
    """Real boundary: run the docker CLI and return stdout (raises on a non-zero exit)."""
    proc = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=True,
    )
    return proc.stdout


# --- parsing (pure) --------------------------------------------------------------------------


def parse_port_bindings(service: str, inspect: Mapping[str, Any]) -> list[PortBinding]:
    """Published ports of one container from ``docker inspect`` JSON."""
    ports = (inspect.get("NetworkSettings") or {}).get("Ports") or {}
    out: list[PortBinding] = []
    for key, bindings in ports.items():
        container_port = int(key.split("/")[0])
        out.extend(
            PortBinding(
                service, container_port, b.get("HostIp", ""), int(b["HostPort"])
            )
            for b in bindings or []
        )
    return out


def parse_ls_names(output: str) -> tuple[str, ...]:
    """Entry names from ``ls -1AR`` output (directory headers and blank lines dropped)."""
    return tuple(
        line for line in output.splitlines() if line and not line.endswith(":")
    )


def parse_env(
    inspect: Mapping[str, Any], keep: frozenset[str] | None = None
) -> dict[str, str]:
    """Environment of one container, restricted to ``keep`` when given."""
    env: dict[str, str] = {}
    for item in (inspect.get("Config") or {}).get("Env") or []:
        name, _, value = item.partition("=")
        if keep is None or name in keep:
            env[name] = value
    return env


def parse_compose_service_env(config_json: str, service: str) -> dict[str, str]:
    """Resolved environment of a service from ``docker compose config --format json``."""
    services = json.loads(config_json).get("services", {})
    env = (services.get(service) or {}).get("environment") or {}
    return {str(k): "" if v is None else str(v) for k, v in env.items()}


# --- network boundaries ----------------------------------------------------------------------


def _name_of(rdn_sequence: Any) -> str:
    """Display form of a ``getpeercert`` name, with short attribute names (CN, OU, O...)."""
    return dn_string(dn_attrs(rdn_sequence))


def pem_cert_fingerprints(text: str) -> list[str]:
    """SHA-256 (lower-case hex) of every certificate in PEM text; keys and junk are skipped."""
    blocks = re.findall(
        r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, re.S
    )
    out: list[str] = []
    for block in blocks:
        try:
            der = ssl.PEM_cert_to_DER_cert(block)
        except ValueError:
            continue
        out.append(hashlib.sha256(der).hexdigest())
    return out


_OID_SHORT = {
    "2.5.4.3": "CN",
    "2.5.4.6": "C",
    "2.5.4.7": "L",
    "2.5.4.8": "ST",
    "2.5.4.10": "O",
    "2.5.4.11": "OU",
    "0.9.2342.19200300.100.1.25": "DC",
}
_DER_SEQUENCE = 0x30
_DER_CONTEXT_0 = 0xA0


def _der_children(buf: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    """(tag, value start, value end) of each TLV in ``buf[start:end]`` (definite lengths)."""
    out: list[tuple[int, int, int]] = []
    pos = start
    while pos < end:
        tag = buf[pos]
        first = buf[pos + 1]
        pos += 2
        if first & 0x80:
            n = first & 0x7F
            length = int.from_bytes(buf[pos : pos + n], "big")
            pos += n
        else:
            length = first
        if pos + length > end:
            raise ValueError("truncated DER")
        out.append((tag, pos, pos + length))
        pos += length
    return out


def _der_oid(raw: bytes) -> str:
    parts = [str(raw[0] // 40), str(raw[0] % 40)]
    acc = 0
    for b in raw[1:]:
        acc = (acc << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(str(acc))
            acc = 0
    return ".".join(parts)


def _der_name(buf: bytes, start: int, end: int) -> DnAttrs:
    out: list[tuple[str, str]] = []
    for _, s_start, s_end in _der_children(buf, start, end):  # SET
        for _, a_start, a_end in _der_children(buf, s_start, s_end):  # SEQUENCE
            (_, o_start, o_end), (v_tag, v_start, v_end) = _der_children(
                buf, a_start, a_end
            )[:2]
            raw = buf[v_start:v_end]
            enc = {0x1E: "utf-16-be", 0x14: "latin-1"}.get(v_tag, "utf-8")
            oid = _der_oid(buf[o_start:o_end])
            out.append((_OID_SHORT.get(oid, oid), raw.decode(enc, errors="replace")))
    return tuple(out)


def der_subject_issuer(der: bytes) -> tuple[DnAttrs, DnAttrs]:
    """Subject and issuer attribute pairs read straight from a DER X.509 certificate.

    Used for a certificate that did not validate, where ``getpeercert()`` returns nothing. The
    order is the certificate's own, as with ``getpeercert()``. Raises ValueError if it is not
    a certificate.
    """
    try:
        (tag, c_start, c_end), *_ = _der_children(der, 0, len(der))
        if tag != _DER_SEQUENCE:
            raise ValueError("not a certificate")
        (tbs_tag, t_start, t_end), *_ = _der_children(der, c_start, c_end)
        fields = _der_children(der, t_start, t_end)
        if tbs_tag != _DER_SEQUENCE:
            raise ValueError("not a certificate")
        if fields[0][0] == _DER_CONTEXT_0:  # explicit version
            fields = fields[1:]
        issuer, subject = fields[2], fields[4]
        return _der_name(der, subject[1], subject[2]), _der_name(
            der, issuer[1], issuer[2]
        )
    except (IndexError, ValueError) as exc:
        raise ValueError(f"cannot read the certificate names: {exc}") from exc


FetchCert = Callable[[tuple[str, int], float], str]


def _fetch_cert_unverified(addr: tuple[str, int], timeout: float) -> str:
    """PEM of the certificate a server presents, without validating it (stdlib helper)."""
    return ssl.get_server_certificate(addr, timeout=timeout)


def probe_tls(
    host: str,
    port: int,
    ca_file: Path,
    *,
    server_hostname: str = "localhost",
    connect: Connect = lambda addr, timeout: socket.create_connection(addr, timeout),
    fetch_cert: FetchCert = _fetch_cert_unverified,
    timeout: float = 5.0,
) -> CertProbe:
    """Handshake with verification against the stack's own CA.

    When validation fails the certificate is fetched once more, only to read it (no request is
    sent), so that a stock demo certificate is recognised by name and fingerprint even though it
    is not trusted. The probe stays ``verified=False`` in that case.
    """
    try:
        ctx = ssl.create_default_context(cafile=str(ca_file))
        with (
            connect((host, port), timeout) as raw,
            ctx.wrap_socket(raw, server_hostname=server_hostname) as tls,
        ):
            cert = tls.getpeercert() or {}
            der = tls.getpeercert(binary_form=True) or b""
    except ssl.SSLError as exc:
        error = f"{type(exc).__name__}: {exc}"
        try:
            der = ssl.PEM_cert_to_DER_cert(fetch_cert((host, port), timeout))
            subject, issuer = der_subject_issuer(der)
        except (OSError, ValueError):
            return CertProbe(verified=False, error=error)
        return CertProbe(
            verified=False,
            error=error,
            subject=dn_string(subject),
            issuer=dn_string(issuer),
            subject_attrs=subject,
            issuer_attrs=issuer,
            sha256=hashlib.sha256(der).hexdigest(),
        )
    except OSError as exc:
        return CertProbe(verified=False, error=f"{type(exc).__name__}: {exc}")
    return CertProbe.from_peercert(cert, der)


_PROC_STATE_COL = 3
_IPV4_HEX_LEN = 8


def parse_listening_ports(proc_net: str) -> tuple[int, ...]:
    """Ports with a listening socket bound beyond loopback, from ``/proc/net/tcp{,6}`` text."""
    ports: set[int] = set()
    for line in proc_net.splitlines():
        cols = line.split()
        if (
            len(cols) <= _PROC_STATE_COL or cols[_PROC_STATE_COL] != "0A"
        ):  # 0A: LISTEN (also skips the header)
            continue
        addr_hex, _, port_hex = cols[1].partition(":")
        try:
            if len(addr_hex) == _IPV4_HEX_LEN:
                ip: ipaddress.IPv4Address | ipaddress.IPv6Address = (
                    ipaddress.IPv4Address(
                        int.from_bytes(bytes.fromhex(addr_hex), "little")
                    )
                )
            else:
                raw = b"".join(
                    bytes.fromhex(addr_hex[i : i + 8])[::-1] for i in range(0, 32, 8)
                )
                ip = ipaddress.IPv6Address(raw)
                ip = ip.ipv4_mapped or ip
            port = int(port_hex, 16)
        except ValueError:
            continue
        if not ip.is_loopback:
            ports.add(port)
    return tuple(sorted(ports))


def probe_plaintext(
    host: str,
    port: int,
    *,
    connect: Connect = lambda addr, timeout: socket.create_connection(addr, timeout),
    timeout: float = 3.0,
) -> bool:
    """True if a plain (non-TLS) HTTP request gets an HTTP response from the port."""
    try:
        with connect((host, port), timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
            return s.recv(16).startswith(b"HTTP/")
    except OSError:
        return False


def sigv4_authorization(
    *,
    method: str,
    path: str,
    headers: Mapping[str, str],
    payload_sha256: str,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    amz_date: str,
) -> str:
    """AWS Signature Version 4 ``Authorization`` header value (no query string)."""
    names = sorted(h.lower() for h in headers)
    lowered = {k.lower(): v.strip() for k, v in headers.items()}
    canonical_headers = "".join(f"{n}:{lowered[n]}\n" for n in names)
    signed = ";".join(names)
    canonical = "\n".join([method, path, "", canonical_headers, signed, payload_sha256])
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )

    def mac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k = mac(("AWS4" + secret_key).encode(), date)
    for part in (region, service, "aws4_request"):
        k = mac(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"


def s3_list_buckets_status(
    host: str,
    port: int,
    credentials: tuple[str, str] | None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    timeout: float = 5.0,
) -> int | None:
    """HTTP status of ``GET /`` (ListBuckets), signed with ``credentials`` or unsigned."""
    empty_hash = hashlib.sha256(b"").hexdigest()
    headers: dict[str, str] = {}
    if credentials is not None:
        amz_date = now().strftime("%Y%m%dT%H%M%SZ")
        headers = {
            "Host": f"{host}:{port}",
            "x-amz-content-sha256": empty_hash,
            "x-amz-date": amz_date,
        }
        headers["Authorization"] = sigv4_authorization(
            method="GET",
            path="/",
            headers=headers,
            payload_sha256=empty_hash,
            access_key=credentials[0],
            secret_key=credentials[1],
            region="us-east-1",
            service="s3",
            amz_date=amz_date,
        )
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", "/", headers=headers)
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


# --- gathering -------------------------------------------------------------------------------


def _containers(docker: Docker, project: str) -> dict[str, dict[str, Any]]:
    """service name -> ``docker inspect`` JSON of the project's running container.

    One-off containers (``docker compose run``) are skipped. A stopped container is used only
    when its service has no running one. More than one running container for a service is an
    error: the checks would otherwise look at an arbitrary one.
    """
    ids = docker(
        ["ps", "-a", "-q", "--filter", f"label=com.docker.compose.project={project}"]
    ).split()
    if not ids:
        raise RuntimeError(f"no containers found for compose project {project!r}")
    inspected: list[dict[str, Any]] = json.loads(docker(["inspect", *ids]))
    running: dict[str, list[dict[str, Any]]] = {}
    stopped: dict[str, list[dict[str, Any]]] = {}
    for item in inspected:
        labels = item["Config"]["Labels"]
        if str(labels.get("com.docker.compose.oneoff", "False")).lower() == "true":
            continue
        service = labels["com.docker.compose.service"]
        is_running = bool((item.get("State") or {}).get("Running", True))
        (running if is_running else stopped).setdefault(service, []).append(item)
    out: dict[str, dict[str, Any]] = {}
    for service in sorted(running.keys() | stopped.keys()):
        candidates = running.get(service) or stopped[service]
        if len(candidates) > 1 and service in running:
            raise RuntimeError(
                f"service {service!r} has {len(candidates)} running containers in "
                f"project {project!r}; stop the extras"
            )
        out[service] = candidates[0]
    return out


MAX_CERT_FILES = 40
CERT_SUFFIXES = (".pem", ".crt", ".cer")


def gather_opensearch(
    docker: Docker,
    inspect: Mapping[str, Any],
    port: int,
    ca_file: Path,
    *,
    connect: Connect = lambda addr, timeout: socket.create_connection(addr, timeout),
    fetch_cert: FetchCert = _fetch_cert_unverified,
) -> OpenSearchFacts:
    """Facts about one OpenSearch container (``docker inspect`` JSON) published on ``port``."""
    name = str(inspect["Id"])
    listing = docker(["exec", name, "ls", "-1AR", OPENSEARCH_CONFIG_DIR])
    return OpenSearchFacts(
        config_files=parse_ls_names(listing),
        opensearch_yml=docker(
            ["exec", name, "cat", f"{OPENSEARCH_CONFIG_DIR}/opensearch.yml"]
        ),
        env_names=parse_env(inspect, OPENSEARCH_ENV_KEYS),
        demo_installer_present=_exists(docker, name, OPENSEARCH_INSTALLER),
        served_cert=probe_tls(
            LOCALHOST, port, ca_file, connect=connect, fetch_cert=fetch_cert
        ),
        config_certs=_config_cert_fingerprints(docker, name, listing),
    )


def parse_ls_paths(output: str) -> tuple[str, ...]:
    """Full paths from ``ls -1AR /dir`` output (a ``/dir/sub:`` header names the directory)."""
    paths: list[str] = []
    directory = ""
    for line in output.splitlines():
        if not line:
            continue
        if line.endswith(":") and line.startswith("/"):
            directory = line[:-1]
        else:
            paths.append(f"{directory}/{line}")
    return tuple(paths)


def _config_cert_fingerprints(
    docker: Docker, container: str, listing: str
) -> tuple[tuple[str, str], ...]:
    """(path, sha256) of each certificate in each PEM-like file in an ``ls -1AR`` listing."""
    candidates = sorted(
        p for p in parse_ls_paths(listing) if p.lower().endswith(CERT_SUFFIXES)
    )
    found: list[tuple[str, str]] = []
    for path in candidates[:MAX_CERT_FILES]:
        text = docker(["exec", container, "cat", path])
        found.extend((path, digest) for digest in pem_cert_fingerprints(text))
    return tuple(found)


def gather_keycloak(
    docker: Docker, inspect: Mapping[str, Any], *, probe_plain_http: bool = True
) -> KeycloakFacts:
    """Facts about one Keycloak container, including a live probe for plain HTTP.

    ``probe_plain_http=False`` skips the probe (``plain_http_open`` stays ``None``, which the
    check reports): a closed port only means something once Keycloak is up and serving TLS.
    """
    name = str(inspect["Id"])
    cfg = inspect.get("Config") or {}
    command = tuple(cfg.get("Cmd") or ())
    entrypoint = tuple(cfg.get("Entrypoint") or ())
    env = parse_env(inspect, KEYCLOAK_ENV_KEYS)
    ports = {KEYCLOAK_PLAIN_HTTP_PORT}
    ports.update(
        int(v)
        for v in [
            env.get("KC_HTTP_PORT", ""),
            *option_values(normalise_args([*entrypoint, *command]), "http-port"),
        ]
        if v.isdigit()
    )
    return KeycloakFacts(
        command=command,
        entrypoint=entrypoint,
        env=env,
        conf_text=docker(
            ["exec", name, "bash", "-c", f"cat {KEYCLOAK_CONF} 2>/dev/null || true"]
        ),
        plain_http_open=(
            tuple(p for p in sorted(ports) if _tcp_open(docker, name, p))
            if probe_plain_http
            else None
        ),
    )


def _tcp_open(docker: Docker, container: str, port: int) -> bool:
    """True if something inside the container accepts a TCP connection on ``port``.

    The shell reports ``open`` or ``closed`` on stdout and always exits 0, so a failure of the
    exec itself (no bash, container gone) raises instead of reading as "closed".
    """
    out = docker(
        [
            "exec",
            container,
            "bash",
            "-c",
            f"if (exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null; then echo open; else echo closed; fi",
        ]
    )
    return out.strip() == "open"


S3Status = Callable[[str, int, tuple[str, str] | None], int | None]


def gather_object_store(
    inspect: Mapping[str, Any],
    port: int,
    *,
    s3_status: S3Status = s3_list_buckets_status,
    docker: Docker = run_docker,
    network_peers: Sequence[str] = (),
) -> ObjectStoreFacts:
    """Facts about one S3 object-store container published on ``port``."""
    env = parse_env(inspect, frozenset({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}))
    sockets = docker(
        [
            "exec",
            str(inspect["Id"]),
            "sh",
            "-c",
            "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null; true",
        ]
    )
    return ObjectStoreFacts(
        access_key=env.get("AWS_ACCESS_KEY_ID", ""),
        secret_key=env.get("AWS_SECRET_ACCESS_KEY", ""),
        anonymous_status=s3_status(LOCALHOST, port, None),
        default_key_status={
            label: s3_status(LOCALHOST, port, creds)
            for label, creds in DEFAULT_CREDENTIALS.items()
        },
        non_loopback_listeners=parse_listening_ports(sockets)
        if sockets.strip()
        else None,
        network_peers=tuple(network_peers),
    )


def parse_network_peers(
    containers: Mapping[str, Mapping[str, Any]], service: str
) -> tuple[str, ...]:
    """Other services whose containers share a Docker network with ``service``."""

    def networks(item: Mapping[str, Any]) -> set[str]:
        return set(((item.get("NetworkSettings") or {}).get("Networks") or {}).keys())

    mine = networks(containers[service])
    return tuple(
        sorted(
            other
            for other, item in containers.items()
            if other != service and networks(item) & mine
        )
    )


def collect_facts(
    *,
    project: str,
    compose_file: Path,
    env_file: Path,
    ca_file: Path,
    docker: Docker = run_docker,
    connect: Connect = lambda addr, timeout: socket.create_connection(addr, timeout),
    fetch_cert: FetchCert = _fetch_cert_unverified,
    s3_status: S3Status = s3_list_buckets_status,
) -> StackFacts:
    """Gather the facts the checks need from a running compose project."""
    containers = _containers(docker, project)
    bindings: list[PortBinding] = []
    for service, item in containers.items():
        bindings.extend(parse_port_bindings(service, item))

    def host_port(service: str, container_port: int) -> int:
        for b in bindings:
            if b.service == service and b.container_port == container_port:
                return b.host_port
        raise RuntimeError(f"{service} publishes no port {container_port}")

    opensearch = gather_opensearch(
        docker,
        containers["opensearch"],
        host_port("opensearch", 9200),
        ca_file,
        connect=connect,
        fetch_cert=fetch_cert,
    )
    compose_config = docker(
        [
            "compose",
            "-p",
            project,
            "-f",
            str(compose_file),
            "--env-file",
            str(env_file),
            "--profile",
            "app",
            "config",
            "--format",
            "json",
        ]
    )
    app_env = parse_compose_service_env(compose_config, "app")
    api_urls = {svc: app_env.get(key, "") for svc, key in API_URL_KEYS.items()}
    tls_ports = {
        "opensearch": host_port("opensearch", 9200),
        "keycloak": host_port("keycloak", 8443),
    }
    keycloak_cert = probe_tls(
        LOCALHOST,
        tls_ports["keycloak"],
        ca_file,
        connect=connect,
        fetch_cert=fetch_cert,
    )
    # Plain-HTTP ports are probed only after a successful 8443 handshake: before that, "closed"
    # may just mean Keycloak is still starting.
    keycloak = gather_keycloak(
        docker, containers["keycloak"], probe_plain_http=keycloak_cert.verified
    )
    handshakes = {"opensearch": opensearch.served_cert, "keycloak": keycloak_cert}
    tls = TlsFacts(
        api_urls=api_urls,
        handshakes=handshakes,
        api_host_handshakes={
            svc: probe_tls(
                LOCALHOST,
                port,
                ca_file,
                server_hostname=urlsplit(api_urls[svc]).hostname or svc,
                connect=connect,
                fetch_cert=fetch_cert,
            )
            for svc, port in tls_ports.items()
        },
        plaintext_answered={
            svc: probe_plaintext(LOCALHOST, port, connect=connect)
            for svc, port in tls_ports.items()
        },
    )
    object_store = gather_object_store(
        containers["objectstore"],
        host_port("objectstore", 8333),
        s3_status=s3_status,
        docker=docker,
        network_peers=parse_network_peers(containers, "objectstore"),
    )
    return StackFacts(
        port_bindings=tuple(bindings),
        opensearch=opensearch,
        keycloak=keycloak,
        tls=tls,
        object_store=object_store,
    )


def _exists(docker: Docker, container: str, path: str) -> bool:
    try:
        docker(["exec", container, "test", "-f", path])
    except subprocess.CalledProcessError:
        return False
    return True

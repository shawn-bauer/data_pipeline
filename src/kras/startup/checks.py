"""Pure startup checks for the local service stack.

Each ``check_*`` function takes plain facts about the running stack and returns a
``CheckResult``; nothing here touches the network, Docker or the filesystem. The code that
gathers the facts (the boundary) lives in ``kras.startup.probes``, so the checks can be tested
with hand-built facts and the real stack is exercised by the integration tests.

    AC-11.4.3  no OpenSearch demo security configuration or demo certificates
    AC-11.4.4  local services listen only on 127.0.0.1; Keycloak in production mode with TLS
               and an external database; API-OpenSearch-Keycloak connections use TLS; the
               object store requires S3 authentication and has no default or anonymous
               credentials (owner decision 2026-12-05: SeaweedFS replaces MinIO)

Secrets never appear in a result: messages say *that* a key is a known default, not what it is.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

LOOPBACK = "127.0.0.1"

# traces: AC-11.4.3 -- file names, DN fragments and settings the demo installer leaves behind
DEMO_CERT_FILES = frozenset(
    {
        "esnode.pem",
        "esnode-key.pem",
        "kirk.pem",
        "kirk-key.pem",
        "root-ca.pem",
        "root-ca-key.pem",
    }
)
# Distinguished-name patterns of the stock demo certificates. Each pattern is a set of
# (attribute, value) pairs that must all appear in the subject or the issuer, in any order and
# in any letter case: ``getpeercert`` yields names in certificate order (country first), so a
# fixed "CN=...,OU=..." string would never match.
DEMO_DN_PATTERNS: tuple[tuple[str, frozenset[tuple[str, str]]], ...] = (
    ("CN=kirk", frozenset({("CN", "kirk")})),
    ("CN=node-0.example.com", frozenset({("CN", "node-0.example.com")})),
    ("CN=node-1.example.com", frozenset({("CN", "node-1.example.com")})),
    ("OU=node,O=node", frozenset({("OU", "node"), ("O", "node")})),
    ("OU=client,O=client", frozenset({("OU", "client"), ("O", "client")})),
    ("OU=SSL,O=Test", frozenset({("OU", "SSL"), ("O", "Test")})),
)
DEMO_DN_VALUE_SUBSTRINGS = ("Example Com Inc",)
# SHA-256 of the stock demo certificates in opensearchproject/opensearch:2.19.6 (digest
# be67c71b...), taken from a container started with the demo installer on 2026-12-06. They
# are static: two fresh containers produced the same files. Older releases shipped different
# demo certificates; those are caught by name (DEMO_DN_PATTERNS) but not by fingerprint.
DEMO_CERT_SHA256: Mapping[str, str] = {
    "8571ce6051973cf893233258001eaf81a03c23c9b7894b0ff3323f293e1eb026": "esnode.pem",  # pragma: allowlist secret
    "c7953a3bdf5d41d9f8f27fd3d7a686ea638449835d805f12882b7da8b7c6b541": "kirk.pem",  # pragma: allowlist secret
    "a8249041967ba9f0e03e406f536d6ac3d516b37c204d6295222a80aeffa0168f": "root-ca.pem",  # pragma: allowlist secret
}
# Matched after normalise_yml(): lower case, no whitespace, no quotes.
DEMO_YML_MARKERS = (
    "unsafe_democertificates",
    "plugins.security.disabled:true",
    "plugins.security.disabled:yes",
    "plugins.security.disabled:on",
    "cn=kirk",
    "node-0.example.com",
    "node-1.example.com",
)

# traces: AC-11.4.4 -- credentials that ship as defaults or appear in documentation
KNOWN_DEFAULT_KEYS = frozenset(
    {
        "",
        "seaweedfs",
        "seaweed",
        "admin",
        "administrator",
        "root",
        "minio",
        "minioadmin",
        "access",
        "accesskey",
        "secret",
        "secretkey",
        "password",
        "changeme",
        "change_me",
        "test",
        "key",
        "anonymous",
        "some_access_key1",
        "some_secret_key1",
        "your_access_key",
        "your_secret_key",
        "akiaiosfodnn7example",
        "wjalrxutnfemi/k7mdeng/bpxrficyexamplekey",
    }
)
MIN_ACCESS_KEY_LEN = 16
MIN_SECRET_KEY_LEN = 32
# Ports the object-store container may listen on beyond its own loopback: the S3 API, and the
# S3 gateway's gRPC port (the gateway binds both to one address; see docker/README.md).
OBJECTSTORE_EXPOSED_PORTS = frozenset({8333, 18333})
# Services that may share a Docker network with the object store.
OBJECTSTORE_PEERS = frozenset({"app"})
KEYCLOAK_PLAIN_HTTP_PORT = 8080

_DN_SHORT = {
    "commonName": "CN",
    "organizationalUnitName": "OU",
    "organizationName": "O",
    "localityName": "L",
    "countryName": "C",
    "domainComponent": "DC",
    "stateOrProvinceName": "ST",
}
DnAttrs = tuple[tuple[str, str], ...]


def dn_attrs(rdn_sequence: Iterable[Iterable[tuple[str, str]]]) -> DnAttrs:
    """Attribute pairs of a ``getpeercert`` name, with the long names shortened (CN, OU, O...)."""
    return tuple((_DN_SHORT.get(k, k), v) for rdn in rdn_sequence for k, v in rdn)


def dn_string(attrs: DnAttrs) -> str:
    """Display form ``CN=kirk,OU=client``; never used for matching."""
    return ",".join(f"{k}={v}" for k, v in attrs)


def demo_names_in(attrs: DnAttrs) -> list[str]:
    """Labels of every demo-certificate name pattern found in a subject or issuer."""
    pairs = {(k.upper(), v.lower()) for k, v in attrs}
    found = [
        label
        for label, required in DEMO_DN_PATTERNS
        if all((k.upper(), v.lower()) in pairs for k, v in required)
    ]
    found.extend(
        f"*{sub}*"
        for sub in DEMO_DN_VALUE_SUBSTRINGS
        if any(sub.lower() in v.lower() for _, v in attrs)
    )
    return found


def normalise_yml(text: str) -> str:
    """Lower-case text without whitespace or quotes, plus the flattened dotted key paths.

    ``plugins:\n  security:\n    disabled: true`` and ``"plugins.security.disabled" : 'true'``
    both contain ``plugins.security.disabled:true`` afterwards.
    """

    def squash(t: str) -> str:
        return re.sub(r"[\s'\"]+", "", t).lower()

    flat: list[str] = []
    stack: list[tuple[int, str]] = []
    for line in text.splitlines():
        m = re.match(r"^(\s*)([A-Za-z0-9_.\-'\"]+)\s*:\s*(.*)$", line)
        if not m or line.lstrip().startswith("#"):
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        key = m.group(2).strip("'\"")
        path = ".".join([k for _, k in stack] + [key])
        flat.append(f"{path}:{m.group(3)}")
        if not m.group(3).strip():
            stack.append((indent, key))
    return squash(text) + "\n" + "\n".join(squash(f) for f in flat)


def normalise_args(tokens: Iterable[str]) -> list[str]:
    """Flatten a command line: split on whitespace and ``--opt=value`` into ``--opt value``."""
    out: list[str] = []
    for tok in tokens:
        for word in tok.split():
            if word.startswith("-") and "=" in word:
                name, _, value = word.partition("=")
                out.extend([name, value])
            else:
                out.append(word)
    return out


def option_values(args: Sequence[str], name: str) -> list[str]:
    """Values given to ``--name`` in normalised args; a bare flag counts as ``true``."""
    values: list[str] = []
    for i, tok in enumerate(args):
        if tok.lower() != f"--{name}":
            continue
        nxt = args[i + 1] if i + 1 < len(args) else ""
        values.append(nxt if nxt and not nxt.startswith("-") else "true")
    return values


def _is_on(value: str) -> bool:
    """True for anything but an explicit ``false``: an unrecognised value must not pass."""
    return bool(value.strip()) and value.strip().strip("'\"").lower() != "false"


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one check: ``problems`` is empty exactly when ``ok``."""

    check: str
    ok: bool
    problems: tuple[str, ...] = ()

    @staticmethod
    def of(check: str, problems: Iterable[str]) -> CheckResult:
        found = tuple(problems)
        return CheckResult(check=check, ok=not found, problems=found)


@dataclass(frozen=True)
class PortBinding:
    """One published container port: where Docker listens on the host."""

    service: str
    container_port: int
    host_ip: str
    host_port: int


@dataclass(frozen=True)
class CertProbe:
    """What a TLS handshake against a service showed.

    ``verified`` means the chain validated against the stack's own CA and the host name
    matched. ``subject`` and ``issuer`` are filled in for a verified certificate and, through the
    DER fallback, also for an unverified one whose certificate could still be fetched.
    """

    verified: bool
    error: str = ""
    subject: str = ""
    issuer: str = ""
    subject_attrs: DnAttrs = ()
    issuer_attrs: DnAttrs = ()
    sha256: str = ""  # lower-case hex of the DER certificate, whenever one was received

    @staticmethod
    def from_peercert(
        cert: Mapping[str, Any],
        der: bytes = b"",
        *,
        verified: bool = True,
        error: str = "",
    ) -> CertProbe:
        """Build from the dict ``SSLSocket.getpeercert()`` returns (long attribute names)."""
        subject = dn_attrs(cert.get("subject", ()))
        issuer = dn_attrs(cert.get("issuer", ()))
        return CertProbe(
            verified=verified,
            error=error,
            subject=dn_string(subject),
            issuer=dn_string(issuer),
            subject_attrs=subject,
            issuer_attrs=issuer,
            sha256=hashlib.sha256(der).hexdigest() if der else "",
        )


@dataclass(frozen=True)
class OpenSearchFacts:
    config_files: tuple[str, ...]  # base names of every file under the config directory
    opensearch_yml: str
    env_names: Mapping[str, str]  # non-secret environment variables only
    demo_installer_present: bool
    served_cert: CertProbe
    config_certs: tuple[
        tuple[str, str], ...
    ] = ()  # (path, sha256) of every certificate on disk


@dataclass(frozen=True)
class KeycloakFacts:
    command: tuple[str, ...]  # the image's Cmd
    env: Mapping[str, str]  # non-secret environment variables only
    entrypoint: tuple[str, ...] = ()
    conf_text: str = ""  # conf/keycloak.conf as found in the container ("" if absent)
    plain_http_open: tuple[int, ...] | None = (
        None  # plain HTTP ports that accepted a connection; None: not probed
    )


@dataclass(frozen=True)
class TlsFacts:
    api_urls: Mapping[str, str]  # service name -> URL the API is configured with
    handshakes: Mapping[
        str, CertProbe
    ]  # verified as ``localhost`` (the host-side name)
    plaintext_answered: Mapping[
        str, bool
    ]  # True: the TLS port answered a plain HTTP request
    api_host_handshakes: Mapping[str, CertProbe] = field(
        default_factory=dict
    )  # verified as the host name in the API URL


@dataclass(frozen=True)
class ObjectStoreFacts:
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    anonymous_status: (
        int | None
    )  # HTTP status of an unsigned S3 request; None: unreachable
    default_key_status: Mapping[
        str, int | None
    ]  # label -> status of a request signed with it
    non_loopback_listeners: tuple[int, ...] | None = None  # None: could not be read
    network_peers: tuple[
        str, ...
    ] = ()  # services sharing a Docker network with the store


@dataclass(frozen=True)
class StackFacts:
    port_bindings: tuple[PortBinding, ...]
    opensearch: OpenSearchFacts
    keycloak: KeycloakFacts
    tls: TlsFacts
    object_store: ObjectStoreFacts


# --- AC-11.4.3 -------------------------------------------------------------------------------


def check_no_demo_security(facts: OpenSearchFacts) -> CheckResult:
    """The OpenSearch demo security configuration and demo certificates are absent."""
    # traces: AC-11.4.3
    problems: list[str] = []
    demo_files = sorted(set(facts.config_files) & DEMO_CERT_FILES)
    if demo_files:
        problems.append(f"demo certificate files present: {', '.join(demo_files)}")
    if facts.demo_installer_present:
        problems.append("the demo installer (install_demo_configuration.sh) is present")
    yml = normalise_yml(facts.opensearch_yml)
    for marker in DEMO_YML_MARKERS:
        if marker in yml:
            problems.append(f"opensearch.yml contains demo setting or DN {marker!r}")
    if facts.env_names.get("DISABLE_INSTALL_DEMO_CONFIG") != "true":
        problems.append("DISABLE_INSTALL_DEMO_CONFIG is not 'true'")
    if "OPENSEARCH_INITIAL_ADMIN_PASSWORD" in facts.env_names:
        problems.append(
            "OPENSEARCH_INITIAL_ADMIN_PASSWORD is set (demo installer input)"
        )
    if facts.env_names.get("DISABLE_SECURITY_PLUGIN") == "true":
        problems.append("DISABLE_SECURITY_PLUGIN is 'true'")
    cert = facts.served_cert
    if not cert.verified:
        problems.append(
            f"served certificate is not signed by the local CA: {cert.error or 'unverified'}"
        )
    for side, attrs in (("subject", cert.subject_attrs), ("issuer", cert.issuer_attrs)):
        problems.extend(
            f"served certificate {side} carries demo name {label!r}"
            for label in demo_names_in(attrs)
        )
    if cert.sha256 in DEMO_CERT_SHA256:
        problems.append(
            "served certificate is the stock OpenSearch demo certificate "
            f"{DEMO_CERT_SHA256[cert.sha256]} (sha256 {cert.sha256})"
        )
    problems.extend(
        f"{path} is the stock OpenSearch demo certificate {DEMO_CERT_SHA256[digest]} "
        f"(sha256 {digest})"
        for path, digest in facts.config_certs
        if digest in DEMO_CERT_SHA256
    )
    return CheckResult.of("opensearch-no-demo-security", problems)


# --- AC-11.4.4 -------------------------------------------------------------------------------


def check_loopback_only(bindings: Sequence[PortBinding]) -> CheckResult:
    """Every published port is bound to exactly 127.0.0.1 on the host."""
    # traces: AC-11.4.4
    problems: list[str] = []
    for b in bindings:
        label = f"{b.service}:{b.container_port}"
        try:
            ip = ipaddress.ip_address(b.host_ip)
        except ValueError:
            problems.append(f"{label} is published on {b.host_ip!r}, not {LOOPBACK}")
            continue
        if ip != ipaddress.ip_address(LOOPBACK):
            problems.append(f"{label} is published on {b.host_ip!r}, not {LOOPBACK}")
    return CheckResult.of("loopback-bindings-only", problems)


def _db_host(db_url: str) -> str | None:
    url = db_url.removeprefix("jdbc:")
    if not url.startswith("postgresql://"):
        return None
    return urlsplit(url).hostname


def _keycloak_http_problems(facts: KeycloakFacts) -> list[str]:
    """Every route that can switch plain HTTP on, plus the live probe of the plain port."""
    problems: list[str] = []
    shown = [*facts.entrypoint, *facts.command]
    args = normalise_args(shown)
    if "start-dev" in args:
        problems.append("Keycloak runs in dev mode (start-dev)")
    elif "start" not in args:
        problems.append(f"Keycloak command does not run 'start': {shown!r}")
    if (
        option_values(args, "config-file")
        or facts.env.get("KC_CONFIG_FILE", "").strip()
    ):
        problems.append(
            "Keycloak reads a custom config file (config-file / KC_CONFIG_FILE) "
            "that this check does not inspect: review it"
        )
    if any(_is_on(v) for v in option_values(args, "http-enabled")):
        problems.append("Keycloak command enables plain HTTP")
    for line in facts.conf_text.splitlines():
        m = re.match(r"^\s*(?:%\w+\.)?http-enabled\s*=\s*(.*?)\s*$", line, re.I)
        if m and _is_on(m.group(1)):
            problems.append("keycloak.conf enables plain HTTP (http-enabled)")
    if _is_on(facts.env.get("KC_HTTP_ENABLED", "")):
        problems.append("KC_HTTP_ENABLED is true (plain HTTP)")
    for name in ("JAVA_OPTS", "JAVA_OPTS_APPEND"):
        if re.search(
            r"http-enabled\s*[=:]\s*(?!false)\S", facts.env.get(name, ""), re.I
        ):
            problems.append(f"{name} enables plain HTTP (http-enabled)")
    if facts.plain_http_open is None:
        problems.append("Keycloak plain HTTP port was not probed")
    elif facts.plain_http_open:
        ports = ", ".join(str(p) for p in facts.plain_http_open)
        problems.append(f"Keycloak accepts plain HTTP connections on port(s) {ports}")
    return problems


def check_keycloak_production(facts: KeycloakFacts) -> CheckResult:
    """Keycloak runs ``start`` (not ``start-dev``) with TLS only and an external Postgres.

    The entrypoint and the command are read together, ``--opt value`` and ``--opt=value`` are
    the same, ``http-enabled`` is also looked for in ``keycloak.conf``, and the plain HTTP
    port is probed, so no one of those routes can switch HTTP on unnoticed.
    """
    # traces: AC-11.4.4
    problems = _keycloak_http_problems(facts)
    env = facts.env
    if not env.get("KC_HTTPS_CERTIFICATE_FILE") or not env.get(
        "KC_HTTPS_CERTIFICATE_KEY_FILE"
    ):
        problems.append("Keycloak TLS certificate and key are not both configured")
    if env.get("KC_DB") != "postgres":
        problems.append("KC_DB is not 'postgres'")
    host = _db_host(env.get("KC_DB_URL", ""))
    if host is None:
        problems.append("KC_DB_URL is not a jdbc:postgresql:// URL")
    elif host in {"", "localhost", "127.0.0.1", "::1"}:
        problems.append(f"Keycloak database host {host!r} is not an external service")
    return CheckResult.of("keycloak-production-mode", problems)


def check_tls_connections(facts: TlsFacts) -> CheckResult:
    """The API reaches OpenSearch and Keycloak over https, and both only speak TLS."""
    # traces: AC-11.4.4
    problems: list[str] = []
    for service in ("opensearch", "keycloak"):
        url = facts.api_urls.get(service)
        if not url:
            problems.append(f"no API URL configured for {service}")
        elif urlsplit(url).scheme != "https":
            problems.append(f"API URL for {service} is not https")
        probe = facts.handshakes.get(service)
        if probe is None:
            problems.append(f"{service}: no TLS handshake result")
        elif not probe.verified:
            problems.append(
                f"{service}: TLS handshake failed: {probe.error or 'unverified'}"
            )
        by_name = facts.api_host_handshakes.get(service)
        if by_name is None:
            problems.append(f"{service}: no TLS handshake result for the API host name")
        elif not by_name.verified:
            problems.append(
                f"{service}: TLS handshake as the API host name failed: "
                f"{by_name.error or 'unverified'}"
            )
        answered = facts.plaintext_answered.get(service)
        if answered is None:
            problems.append(f"{service}: no plaintext probe result")
        elif answered:
            problems.append(f"{service}: answers a plain HTTP request")
    return CheckResult.of("tls-between-services", problems)


def check_object_store_auth(facts: ObjectStoreFacts) -> CheckResult:
    """S3 requires authentication; the keys are not empty, short or a known default."""
    # traces: AC-11.4.4
    problems: list[str] = []
    if facts.access_key.lower() in KNOWN_DEFAULT_KEYS:
        problems.append("object store access key is empty or a known default")
    elif len(facts.access_key) < MIN_ACCESS_KEY_LEN:
        problems.append(f"object store access key is shorter than {MIN_ACCESS_KEY_LEN}")
    if facts.secret_key.lower() in KNOWN_DEFAULT_KEYS:
        problems.append("object store secret key is empty or a known default")
    elif len(facts.secret_key) < MIN_SECRET_KEY_LEN:
        problems.append(f"object store secret key is shorter than {MIN_SECRET_KEY_LEN}")
    if facts.anonymous_status is None:
        problems.append("object store unreachable for the anonymous-access probe")
    elif facts.anonymous_status not in (401, 403):
        problems.append(
            f"object store answered an unsigned request with {facts.anonymous_status} "
            "(anonymous access)"
        )
    if facts.non_loopback_listeners is None:
        problems.append("object store listening sockets could not be read")
    else:
        extra = sorted(set(facts.non_loopback_listeners) - OBJECTSTORE_EXPOSED_PORTS)
        if extra:
            problems.append(
                "object store listens beyond loopback on internal port(s) "
                f"{', '.join(str(p) for p in extra)}"
            )
    problems.extend(
        f"{peer} shares a Docker network with the object store"
        for peer in sorted(set(facts.network_peers) - OBJECTSTORE_PEERS)
    )
    problems.extend(
        f"object store accepted the default credentials {label!r}"
        for label, status in sorted(facts.default_key_status.items())
        if status is not None and 200 <= status < 300  # noqa: PLR2004
    )
    return CheckResult.of("object-store-authentication", problems)


@dataclass(frozen=True)
class PostgresRoleFacts:
    """What the application's own Postgres connection shows about itself (WU6, AC-1.6.2)."""

    role: str
    superuser: bool
    bypass_rls: bool
    owned_objects: tuple[str, ...]  # "table public.x", "schema ...", "database ..."
    ssl_in_use: bool
    # tables with policies or RLS on, but not both enabled and forced, and tables with a
    # required_tags column that lack forced RLS or the kras_read policy
    rls_gaps: tuple[str, ...]
    # superuser or BYPASSRLS roles the connected role is a member of (SET ROLE reaches them,
    # inheritance or not)
    privileged_memberships: tuple[str, ...]


MAX_OWNED_SHOWN = 5


def check_postgres_app_connection(facts: PostgresRoleFacts) -> CheckResult:
    """The app connects as a role that cannot bypass row-level security, over TLS.

    Refused: a superuser (it bypasses RLS, and the Docker image's default user is one), a role
    with BYPASSRLS, a table or database owner (an owner is exempt from RLS unless forced, and
    can change policies), a role that can ``SET ROLE`` to a superuser or BYPASSRLS role, a
    plain-text connection, any table whose RLS is not both enabled and forced, and any table
    with a ``required_tags`` column that lacks forced RLS or the ``kras_read`` policy.
    """
    # traces: AC-1.6.2
    problems: list[str] = []
    if facts.superuser:
        problems.append(f"connected as superuser {facts.role!r}")
    if facts.bypass_rls:
        problems.append(f"role {facts.role!r} has BYPASSRLS")
    if facts.privileged_memberships:
        problems.append(
            f"role {facts.role!r} can switch to a superuser or BYPASSRLS role "
            f"(SET ROLE): {', '.join(facts.privileged_memberships)}"
        )
    if facts.owned_objects:
        shown = ", ".join(facts.owned_objects[:MAX_OWNED_SHOWN])
        more = len(facts.owned_objects) - MAX_OWNED_SHOWN
        suffix = f" and {more} more" if more > 0 else ""
        problems.append(
            f"role {facts.role!r} owns or can become the owner of: {shown}{suffix}"
        )
    if not facts.ssl_in_use:
        problems.append("the Postgres connection does not use TLS")
    if facts.rls_gaps:
        problems.append(
            "row-level security is not enabled and forced, with the kras_read policy, on: "
            + ", ".join(facts.rls_gaps)
        )
    return CheckResult.of("postgres-app-role", problems)


def run_checks(facts: StackFacts) -> tuple[CheckResult, ...]:
    """Run every startup check; the stack is acceptable only if all results are ok."""
    return (
        check_no_demo_security(facts.opensearch),
        check_loopback_only(facts.port_bindings),
        check_keycloak_production(facts.keycloak),
        check_tls_connections(facts.tls),
        check_object_store_auth(facts.object_store),
    )

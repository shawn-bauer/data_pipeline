"""Hand-built facts for the startup-check unit tests: a known-good stack to mutate."""

from __future__ import annotations

from kras.startup.checks import (
    CertProbe,
    KeycloakFacts,
    ObjectStoreFacts,
    OpenSearchFacts,
    PortBinding,
    StackFacts,
    TlsFacts,
)

GOOD_ACCESS_KEY = "AKtestaccess0123456789"  # 22 chars, not a known default
GOOD_SECRET_KEY = "s" * 40  # 40 chars, not a known default

# The shape SSLSocket.getpeercert() returns: long attribute names, one RDN per tuple.
GOOD_PEERCERT = {
    "subject": (
        (("organizationName", "KRAS local stack"),),
        (("commonName", "opensearch.kras.local"),),
    ),
    "issuer": (
        (("organizationName", "KRAS local stack"),),
        (("commonName", "KRAS local CA"),),
    ),
}
GOOD_CERT = CertProbe.from_peercert(GOOD_PEERCERT, b"a certificate that is no demo one")


def good_opensearch() -> OpenSearchFacts:
    return OpenSearchFacts(
        config_files=(
            "opensearch.yml",
            "jvm.options",
            "node.pem",
            "ca.pem",
            "config.yml",
        ),
        opensearch_yml="plugins.security.ssl.http.enabled: true\n",
        env_names={"DISABLE_INSTALL_DEMO_CONFIG": "true"},
        demo_installer_present=False,
        served_cert=GOOD_CERT,
    )


def good_keycloak() -> KeycloakFacts:
    return KeycloakFacts(
        command=("start", "--optimized"),
        entrypoint=("/opt/keycloak/bin/kc.sh",),
        conf_text="# http-enabled=true is only an example in this comment\n",
        plain_http_open=(),
        env={
            "KC_DB": "postgres",
            "KC_DB_URL": "jdbc:postgresql://postgres:5432/keycloak",
            "KC_HTTP_ENABLED": "false",
            "KC_HTTPS_CERTIFICATE_FILE": "/opt/keycloak/conf/tls/keycloak.pem",
            "KC_HTTPS_CERTIFICATE_KEY_FILE": "/opt/keycloak/conf/tls/keycloak-key.pem",
        },
    )


def good_tls() -> TlsFacts:
    return TlsFacts(
        api_urls={
            "opensearch": "https://opensearch:9200",
            "keycloak": "https://keycloak:8443",
        },
        handshakes={"opensearch": GOOD_CERT, "keycloak": GOOD_CERT},
        api_host_handshakes={"opensearch": GOOD_CERT, "keycloak": GOOD_CERT},
        plaintext_answered={"opensearch": False, "keycloak": False},
    )


def good_object_store() -> ObjectStoreFacts:
    return ObjectStoreFacts(
        access_key=GOOD_ACCESS_KEY,
        secret_key=GOOD_SECRET_KEY,
        anonymous_status=403,
        default_key_status={"seaweedfs": 403, "empty": 403},
        non_loopback_listeners=(8333, 18333),
        network_peers=("app",),
    )


def good_bindings() -> tuple[PortBinding, ...]:
    return (
        PortBinding("opensearch", 9200, "127.0.0.1", 9200),
        PortBinding("postgres", 5432, "127.0.0.1", 5432),
        PortBinding("keycloak", 8443, "127.0.0.1", 8443),
        PortBinding("objectstore", 8333, "127.0.0.1", 8333),
    )


def good_stack() -> StackFacts:
    return StackFacts(
        port_bindings=good_bindings(),
        opensearch=good_opensearch(),
        keycloak=good_keycloak(),
        tls=good_tls(),
        object_store=good_object_store(),
    )

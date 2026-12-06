"""Each failing condition of the AC-11.4.3 / AC-11.4.4 startup checks, and the good case."""

from __future__ import annotations

from dataclasses import replace

import pytest

from kras.startup.checks import (
    DEMO_CERT_FILES,
    DEMO_CERT_SHA256,
    CertProbe,
    PortBinding,
    check_keycloak_production,
    check_loopback_only,
    check_no_demo_security,
    check_object_store_auth,
    check_tls_connections,
    dn_attrs,
    normalise_args,
    normalise_yml,
    option_values,
    run_checks,
)
from tests.unit.startup.facts import (
    GOOD_CERT,
    GOOD_PEERCERT,
    good_bindings,
    good_keycloak,
    good_object_store,
    good_opensearch,
    good_stack,
    good_tls,
)

PROBE_VALUE_B = "unique" + "-marker-" * 3 + "padding0002"


# --- AC-11.4.3 ---------------------------------------------------------------------------


def test_good_opensearch_passes() -> None:
    # traces: AC-11.4.3
    result = check_no_demo_security(good_opensearch())
    assert result.ok is True
    assert result.problems == ()
    assert result.check == "opensearch-no-demo-security"


@pytest.mark.parametrize("name", sorted(DEMO_CERT_FILES))
def test_demo_certificate_file_fails(name: str) -> None:
    # traces: AC-11.4.3
    facts = good_opensearch()
    facts = replace(facts, config_files=(*facts.config_files, name))
    result = check_no_demo_security(facts)
    assert result.ok is False
    assert result.problems == (f"demo certificate files present: {name}",)


def test_demo_installer_present_fails() -> None:
    # traces: AC-11.4.3
    result = check_no_demo_security(
        replace(good_opensearch(), demo_installer_present=True)
    )
    assert result.problems == (
        "the demo installer (install_demo_configuration.sh) is present",
    )


@pytest.mark.parametrize(
    ("yml", "marker"),
    [
        (
            "plugins.security.allow_unsafe_democertificates: true",
            "unsafe_democertificates",
        ),
        (
            "plugins.security.allowed_unsafe_democertificates: true",
            "unsafe_democertificates",
        ),
        ("plugins.security.disabled: true", "plugins.security.disabled:true"),
        # whitespace, quote and nesting variants must not slip past the markers
        ("plugins.security.disabled:    true", "plugins.security.disabled:true"),
        ("\"plugins.security.disabled\" : 'true'", "plugins.security.disabled:true"),
        ("plugins.security.disabled: yes", "plugins.security.disabled:yes"),
        ("plugins:\n  security:\n    disabled: true", "plugins.security.disabled:true"),
        (
            'plugins.security.authcz.admin_dn: ["CN=kirk,OU=client,O=client,L=test,C=de"]',
            "cn=kirk",
        ),
        ('plugins.security.authcz.admin_dn:\n  - "CN = kirk, OU=client"', "cn=kirk"),
        (
            'plugins.security.nodes_dn: ["CN=node-0.example.com,OU=SSL,O=Test,L=Test,C=DE"]',
            "node-0.example.com",
        ),
    ],
)
def test_demo_setting_in_opensearch_yml_fails(yml: str, marker: str) -> None:
    # traces: AC-11.4.3
    facts = replace(good_opensearch(), opensearch_yml="cluster.name: x\n" + yml + "\n")
    result = check_no_demo_security(facts)
    assert result.problems == (
        f"opensearch.yml contains demo setting or DN {marker!r}",
    )


@pytest.mark.parametrize(
    "yml",
    [
        "plugins.security.disabled: false",
        "plugins:\n  security:\n    disabled: false\n    ssl:\n      http:\n        enabled: true",
        'plugins.security.nodes_dn: ["CN=opensearch.kras.local,O=KRAS local stack"]',
    ],
)
def test_ordinary_opensearch_yml_passes(yml: str) -> None:
    # traces: AC-11.4.3
    assert check_no_demo_security(replace(good_opensearch(), opensearch_yml=yml)).ok


def test_normalise_yml_flattens_nested_keys_and_drops_quotes_and_space() -> None:
    # traces: AC-11.4.3
    text = normalise_yml("a:\n  b:\n    c: 'X Y'\n  d: 1\n")
    assert "a.b.c:xy" in text.splitlines()
    assert "a.d:1" in text.splitlines()


@pytest.mark.parametrize("env", [{}, {"DISABLE_INSTALL_DEMO_CONFIG": "false"}])
def test_demo_installer_not_disabled_fails(env: dict[str, str]) -> None:
    # traces: AC-11.4.3
    result = check_no_demo_security(replace(good_opensearch(), env_names=env))
    assert result.problems == ("DISABLE_INSTALL_DEMO_CONFIG is not 'true'",)


def test_initial_admin_password_variable_fails() -> None:
    # traces: AC-11.4.3
    env = {
        "DISABLE_INSTALL_DEMO_CONFIG": "true",
        "OPENSEARCH_INITIAL_ADMIN_PASSWORD": "x",
    }
    result = check_no_demo_security(replace(good_opensearch(), env_names=env))
    assert result.problems == (
        "OPENSEARCH_INITIAL_ADMIN_PASSWORD is set (demo installer input)",
    )


def test_security_plugin_disabled_fails() -> None:
    # traces: AC-11.4.3
    env = {"DISABLE_INSTALL_DEMO_CONFIG": "true", "DISABLE_SECURITY_PLUGIN": "true"}
    result = check_no_demo_security(replace(good_opensearch(), env_names=env))
    assert result.problems == ("DISABLE_SECURITY_PLUGIN is 'true'",)


def test_unverified_served_certificate_fails() -> None:
    # traces: AC-11.4.3
    cert = CertProbe(
        verified=False, error="SSLCertVerificationError: unable to get issuer"
    )
    result = check_no_demo_security(replace(good_opensearch(), served_cert=cert))
    assert result.problems == (
        "served certificate is not signed by the local CA: "
        "SSLCertVerificationError: unable to get issuer",
    )


def test_unverified_certificate_without_error_text_still_fails() -> None:
    # traces: AC-11.4.3
    result = check_no_demo_security(
        replace(good_opensearch(), served_cert=CertProbe(verified=False))
    )
    assert result.problems == (
        "served certificate is not signed by the local CA: unverified",
    )


def _peercert(
    subject: tuple[tuple[tuple[str, str], ...], ...],
    issuer: tuple[tuple[tuple[str, str], ...], ...] = GOOD_PEERCERT["issuer"],
) -> dict[str, object]:
    return {"subject": subject, "issuer": issuer}


# The attribute layout of the stock OpenSearch demo certificates in getpeercert() shape
# (country first, long names), as `openssl x509 -subject -issuer` showed for 2.19.6.
DEMO_ESNODE_SUBJECT = (
    (("countryName", "de"),),
    (("localityName", "test"),),
    (("organizationName", "node"),),
    (("organizationalUnitName", "node"),),
    (("commonName", "node-0.example.com"),),
)
DEMO_KIRK_SUBJECT = (
    (("countryName", "de"),),
    (("localityName", "test"),),
    (("organizationName", "client"),),
    (("organizationalUnitName", "client"),),
    (("commonName", "kirk"),),
)
DEMO_ROOT_SUBJECT = (
    (("domainComponent", "com"),),
    (("domainComponent", "example"),),
    (("organizationName", "Example Com Inc."),),
    (("organizationalUnitName", "Example Com Inc. Root CA"),),
    (("commonName", "Example Com Inc. Root CA"),),
)


def test_dn_attrs_shortens_the_long_attribute_names_in_certificate_order() -> None:
    # traces: AC-11.4.3
    assert dn_attrs(DEMO_KIRK_SUBJECT) == (
        ("C", "de"),
        ("L", "test"),
        ("O", "client"),
        ("OU", "client"),
        ("CN", "kirk"),
    )
    assert dn_attrs(DEMO_ROOT_SUBJECT)[0] == ("DC", "com")
    assert dn_attrs(((("stateOrProvinceName", "BW"),), (("2.5.4.99", "x"),))) == (
        ("ST", "BW"),
        ("2.5.4.99", "x"),
    )


@pytest.mark.parametrize(
    ("subject", "issuer", "side", "labels"),
    [
        (
            DEMO_KIRK_SUBJECT,
            GOOD_PEERCERT["issuer"],
            "subject",
            ["CN=kirk", "OU=client,O=client"],
        ),
        (
            DEMO_ESNODE_SUBJECT,
            GOOD_PEERCERT["issuer"],
            "subject",
            ["CN=node-0.example.com", "OU=node,O=node"],
        ),
        (
            GOOD_PEERCERT["subject"],
            DEMO_ROOT_SUBJECT,
            "issuer",
            ["*Example Com Inc*"],
        ),
        (
            ((("organizationalUnitName", "SSL"),), (("organizationName", "test"),)),
            GOOD_PEERCERT["issuer"],
            "subject",
            ["OU=SSL,O=Test"],
        ),
    ],
)
def test_verified_certificate_with_demo_name_fails(
    subject: tuple[tuple[tuple[str, str], ...], ...],
    issuer: tuple[tuple[tuple[str, str], ...], ...],
    side: str,
    labels: list[str],
) -> None:
    # traces: AC-11.4.3
    cert = CertProbe.from_peercert(_peercert(subject, issuer), b"x")
    result = check_no_demo_security(replace(good_opensearch(), served_cert=cert))
    assert result.problems == tuple(
        f"served certificate {side} carries demo name {label!r}" for label in labels
    )


def test_demo_names_in_subject_and_issuer_are_each_reported_even_if_unverified() -> (
    None
):
    # traces: AC-11.4.3
    cert = CertProbe.from_peercert(
        _peercert(DEMO_KIRK_SUBJECT, DEMO_ROOT_SUBJECT), b"x", verified=False, error="e"
    )
    result = check_no_demo_security(replace(good_opensearch(), served_cert=cert))
    assert result.problems == (
        "served certificate is not signed by the local CA: e",
        "served certificate subject carries demo name 'CN=kirk'",
        "served certificate subject carries demo name 'OU=client,O=client'",
        "served certificate issuer carries demo name '*Example Com Inc*'",
    )


def test_name_match_ignores_letter_case_and_attribute_order() -> None:
    # traces: AC-11.4.3
    subject = ((("commonName", "KIRK"),),)
    cert = CertProbe.from_peercert(_peercert(subject), b"x")
    result = check_no_demo_security(replace(good_opensearch(), served_cert=cert))
    assert result.problems == (
        "served certificate subject carries demo name 'CN=kirk'",
    )


def test_a_local_certificate_with_ordinary_names_is_not_flagged() -> None:
    # traces: AC-11.4.3
    assert check_no_demo_security(good_opensearch()).problems == ()


@pytest.mark.parametrize("fingerprint", sorted(DEMO_CERT_SHA256))
def test_served_certificate_with_a_demo_fingerprint_fails_even_with_a_clean_name(
    fingerprint: str,
) -> None:
    # traces: AC-11.4.3
    cert = replace(GOOD_CERT, sha256=fingerprint)
    result = check_no_demo_security(replace(good_opensearch(), served_cert=cert))
    assert result.problems == (
        "served certificate is the stock OpenSearch demo certificate "
        f"{DEMO_CERT_SHA256[fingerprint]} (sha256 {fingerprint})",
    )


def test_demo_fingerprints_are_lowercase_sha256_hex_of_three_distinct_certificates() -> (
    None
):
    # traces: AC-11.4.3
    assert sorted(DEMO_CERT_SHA256.values()) == [
        "esnode.pem",
        "kirk.pem",
        "root-ca.pem",
    ]
    assert all(len(f) == 64 and f == f.lower() for f in DEMO_CERT_SHA256)


def test_a_renamed_demo_certificate_on_disk_is_caught_by_fingerprint() -> None:
    # traces: AC-11.4.3
    fp = next(iter(DEMO_CERT_SHA256))
    facts = replace(
        good_opensearch(),
        config_certs=(
            ("/c/certs/node.pem", "0" * 64),
            ("/c/certs/server.pem", fp),
        ),
    )
    assert check_no_demo_security(facts).problems == (
        "/c/certs/server.pem is the stock OpenSearch demo certificate "
        f"{DEMO_CERT_SHA256[fp]} (sha256 {fp})",
    )


# --- AC-11.4.4: loopback -----------------------------------------------------------------


def test_good_bindings_pass() -> None:
    # traces: AC-11.4.4
    result = check_loopback_only(good_bindings())
    assert (result.ok, result.problems) == (True, ())


@pytest.mark.parametrize(
    "host_ip", ["0.0.0.0", "", "::", "192.168.1.20", "localhost", "::1"]
)
def test_non_loopback_binding_fails(host_ip: str) -> None:
    # traces: AC-11.4.4
    bindings = (*good_bindings(), PortBinding("postgres", 5433, host_ip, 5433))
    result = check_loopback_only(bindings)
    assert result.ok is False
    assert result.problems == (
        f"postgres:5433 is published on {host_ip!r}, not 127.0.0.1",
    )


def test_each_offending_binding_is_reported() -> None:
    # traces: AC-11.4.4
    bindings = (
        PortBinding("a", 1, "0.0.0.0", 1),
        PortBinding("b", 2, "127.0.0.1", 2),
        PortBinding("c", 3, "10.0.0.1", 3),
    )
    result = check_loopback_only(bindings)
    assert result.problems == (
        "a:1 is published on '0.0.0.0', not 127.0.0.1",
        "c:3 is published on '10.0.0.1', not 127.0.0.1",
    )


# --- AC-11.4.4: Keycloak -----------------------------------------------------------------


def test_good_keycloak_passes() -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(good_keycloak())
    assert (result.ok, result.problems) == (True, ())


def test_keycloak_dev_mode_fails() -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(replace(good_keycloak(), command=("start-dev",)))
    assert result.problems == ("Keycloak runs in dev mode (start-dev)",)


@pytest.mark.parametrize(
    ("entrypoint", "command"),
    [
        ((), ("start-dev",)),
        (
            ("/opt/keycloak/bin/kc.sh", "start-dev"),
            ("start", "--optimized"),
        ),  # entrypoint
        (("/opt/keycloak/bin/kc.sh", "start-dev"), ()),
        (("/bin/sh", "-c"), ("/opt/keycloak/bin/kc.sh start-dev --http-port=80",)),
        (("kc.sh",), ("start", "--optimized", "start-dev")),  # anywhere in the line
    ],
)
def test_start_dev_anywhere_in_entrypoint_or_command_fails(
    entrypoint: tuple[str, ...], command: tuple[str, ...]
) -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(
        replace(good_keycloak(), entrypoint=entrypoint, command=command)
    )
    assert result.problems[0] == "Keycloak runs in dev mode (start-dev)"


@pytest.mark.parametrize(
    "command",
    [(), ("build",), ("export", "--dir", "/tmp")],
)
def test_keycloak_command_without_start_fails(command: tuple[str, ...]) -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(
        replace(
            good_keycloak(), entrypoint=("/opt/keycloak/bin/kc.sh",), command=command
        )
    )
    assert result.problems == (
        f"Keycloak command does not run 'start': {['/opt/keycloak/bin/kc.sh', *command]!r}",
    )


def test_keycloak_start_after_global_options_is_still_start() -> None:
    # traces: AC-11.4.4
    cmd = ("--verbose", "start", "--optimized")
    assert check_keycloak_production(replace(good_keycloak(), command=cmd)).ok


@pytest.mark.parametrize(
    "command",
    [
        ("start", "--http-enabled=true"),
        ("start", "--http-enabled=TRUE"),
        ("start", "--http-enabled", "true"),  # space-separated form
        ("start", "--http-enabled"),  # bare flag
        ("start", "--HTTP-enabled=true"),
        ("start", "--http-enabled=1"),  # not an explicit false: must not pass
        ("start --http-enabled=true",),  # one shell-style string
    ],
)
def test_keycloak_command_enabling_http_fails_in_every_spelling(
    command: tuple[str, ...],
) -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(replace(good_keycloak(), command=command))
    assert result.problems == ("Keycloak command enables plain HTTP",)


def test_keycloak_http_enabled_in_the_entrypoint_fails() -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(
        replace(
            good_keycloak(),
            entrypoint=("/opt/keycloak/bin/kc.sh", "--http-enabled=true"),
        )
    )
    assert result.problems == ("Keycloak command enables plain HTTP",)


@pytest.mark.parametrize(
    "command", [("start", "--http-enabled=false"), ("start", "--http-enabled", "false")]
)
def test_keycloak_command_disabling_http_explicitly_passes(
    command: tuple[str, ...],
) -> None:
    # traces: AC-11.4.4
    assert check_keycloak_production(replace(good_keycloak(), command=command)).ok


def test_option_values_and_normalise_args_cover_both_spellings() -> None:
    # traces: AC-11.4.4
    assert normalise_args(["start", "--a=b=c", "--x y", "-Dk=v z"]) == [
        "start",
        "--a",
        "b=c",
        "--x",
        "y",
        "-Dk",
        "v",
        "z",
    ]
    assert option_values(normalise_args(["--p=1", "--p", "2", "--p"]), "p") == [
        "1",
        "2",
        "true",
    ]
    assert option_values(["--p", "--q"], "p") == ["true"]


@pytest.mark.parametrize(
    "conf",
    [
        "http-enabled=true\n",
        "http-enabled = true\n",
        "  HTTP-Enabled=TRUE  \n",
        "# note\nhttp-enabled=true\n",
        "%prod.http-enabled=true\n",
        'http-enabled="true"\n',
        "http-enabled=false\nhttp-enabled=true\n",
    ],
)
def test_keycloak_conf_enabling_http_fails(conf: str) -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(replace(good_keycloak(), conf_text=conf))
    assert result.problems == ("keycloak.conf enables plain HTTP (http-enabled)",)


@pytest.mark.parametrize(
    "conf", ["", "http-enabled=false\n", "#http-enabled=true\n", "xhttp-enabled=true\n"]
)
def test_keycloak_conf_without_http_enabled_passes(conf: str) -> None:
    # traces: AC-11.4.4
    assert check_keycloak_production(replace(good_keycloak(), conf_text=conf)).ok


@pytest.mark.parametrize("name", ["JAVA_OPTS", "JAVA_OPTS_APPEND"])
@pytest.mark.parametrize("opts", ["-Dkc.http-enabled=true", "-Xmx1g -Dhttp-enabled=1"])
def test_keycloak_java_opts_enabling_http_fails(name: str, opts: str) -> None:
    # traces: AC-11.4.4
    env = {**good_keycloak().env, name: opts}
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == (f"{name} enables plain HTTP (http-enabled)",)


def test_keycloak_java_opts_without_the_option_pass() -> None:
    # traces: AC-11.4.4
    env = {**good_keycloak().env, "JAVA_OPTS": "-Xmx1g -Dkc.http-enabled=false"}
    assert check_keycloak_production(replace(good_keycloak(), env=env)).ok


def test_keycloak_plain_http_port_that_accepts_connections_fails() -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(
        replace(good_keycloak(), plain_http_open=(8080, 8081))
    )
    assert result.problems == (
        "Keycloak accepts plain HTTP connections on port(s) 8080, 8081",
    )


def test_keycloak_plain_http_not_probed_fails_closed() -> None:
    # traces: AC-11.4.4
    result = check_keycloak_production(replace(good_keycloak(), plain_http_open=None))
    assert result.problems == ("Keycloak plain HTTP port was not probed",)


def test_keycloak_http_enabled_env_fails() -> None:
    # traces: AC-11.4.4
    env = {**good_keycloak().env, "KC_HTTP_ENABLED": "True"}
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == ("KC_HTTP_ENABLED is true (plain HTTP)",)


@pytest.mark.parametrize(
    "missing", ["KC_HTTPS_CERTIFICATE_FILE", "KC_HTTPS_CERTIFICATE_KEY_FILE"]
)
def test_keycloak_without_tls_material_fails(missing: str) -> None:
    # traces: AC-11.4.4
    env = {k: v for k, v in good_keycloak().env.items() if k != missing}
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == (
        "Keycloak TLS certificate and key are not both configured",
    )


@pytest.mark.parametrize("db", [None, "dev-file", "h2", "mariadb"])
def test_keycloak_database_vendor_not_postgres_fails(db: str | None) -> None:
    # traces: AC-11.4.4
    env = {k: v for k, v in good_keycloak().env.items() if k != "KC_DB"}
    if db is not None:
        env["KC_DB"] = db
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == ("KC_DB is not 'postgres'",)


@pytest.mark.parametrize(
    "url", ["", "jdbc:h2:file:/opt/keycloak/data/h2/keycloakdb", "mysql://db/kc"]
)
def test_keycloak_database_url_not_postgres_fails(url: str) -> None:
    # traces: AC-11.4.4
    env = {**good_keycloak().env, "KC_DB_URL": url}
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == ("KC_DB_URL is not a jdbc:postgresql:// URL",)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_keycloak_database_on_localhost_fails(host: str) -> None:
    # traces: AC-11.4.4
    env = {
        **good_keycloak().env,
        "KC_DB_URL": f"jdbc:postgresql://{host}:5432/keycloak",
    }
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    shown = host.strip("[]")
    assert result.problems == (
        f"Keycloak database host {shown!r} is not an external service",
    )


def test_keycloak_database_url_without_host_fails() -> None:
    # traces: AC-11.4.4
    env = {**good_keycloak().env, "KC_DB_URL": "jdbc:postgresql:///keycloak"}
    result = check_keycloak_production(replace(good_keycloak(), env=env))
    assert result.problems == ("KC_DB_URL is not a jdbc:postgresql:// URL",)


# --- AC-11.4.4: TLS ----------------------------------------------------------------------


def test_good_tls_passes() -> None:
    # traces: AC-11.4.4
    result = check_tls_connections(good_tls())
    assert (result.ok, result.problems) == (True, ())


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_api_url_missing_fails(service: str) -> None:
    # traces: AC-11.4.4
    urls = {k: v for k, v in good_tls().api_urls.items() if k != service}
    result = check_tls_connections(replace(good_tls(), api_urls=urls))
    assert result.problems == (f"no API URL configured for {service}",)


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_api_url_plain_http_fails(service: str) -> None:
    # traces: AC-11.4.4
    urls = {**good_tls().api_urls, service: "http://host:1234"}
    result = check_tls_connections(replace(good_tls(), api_urls=urls))
    assert result.problems == (f"API URL for {service} is not https",)


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_handshake_missing_fails(service: str) -> None:
    # traces: AC-11.4.4
    hs = {k: v for k, v in good_tls().handshakes.items() if k != service}
    result = check_tls_connections(replace(good_tls(), handshakes=hs))
    assert result.problems == (f"{service}: no TLS handshake result",)


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_handshake_unverified_fails(service: str) -> None:
    # traces: AC-11.4.4
    hs = {**good_tls().handshakes, service: CertProbe(verified=False, error="boom")}
    result = check_tls_connections(replace(good_tls(), handshakes=hs))
    assert result.problems == (f"{service}: TLS handshake failed: boom",)


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_api_host_handshake_missing_fails(service: str) -> None:
    # traces: AC-11.4.4
    hs = {k: v for k, v in good_tls().api_host_handshakes.items() if k != service}
    result = check_tls_connections(replace(good_tls(), api_host_handshakes=hs))
    assert result.problems == (
        f"{service}: no TLS handshake result for the API host name",
    )


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_api_host_handshake_unverified_fails(service: str) -> None:
    # traces: AC-11.4.4
    hs = {
        **good_tls().api_host_handshakes,
        service: CertProbe(verified=False, error="hostname mismatch"),
    }
    result = check_tls_connections(replace(good_tls(), api_host_handshakes=hs))
    assert result.problems == (
        f"{service}: TLS handshake as the API host name failed: hostname mismatch",
    )


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_plaintext_answered_fails(service: str) -> None:
    # traces: AC-11.4.4
    pt = {**good_tls().plaintext_answered, service: True}
    result = check_tls_connections(replace(good_tls(), plaintext_answered=pt))
    assert result.problems == (f"{service}: answers a plain HTTP request",)


@pytest.mark.parametrize("service", ["opensearch", "keycloak"])
def test_plaintext_probe_missing_fails(service: str) -> None:
    # traces: AC-11.4.4
    pt = {k: v for k, v in good_tls().plaintext_answered.items() if k != service}
    result = check_tls_connections(replace(good_tls(), plaintext_answered=pt))
    assert result.problems == (f"{service}: no plaintext probe result",)


# --- AC-11.4.4: object store -------------------------------------------------------------


def test_good_object_store_passes() -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(good_object_store())
    assert (result.ok, result.problems) == (True, ())


@pytest.mark.parametrize(
    "key", ["", "seaweedfs", "ADMIN", "minioadmin", "Password", "changeme"]
)
def test_default_access_key_fails(key: str) -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(replace(good_object_store(), access_key=key))
    assert result.problems == ("object store access key is empty or a known default",)


@pytest.mark.parametrize(
    "key", ["", "seaweedfs", "ADMIN", "minioadmin", "Secret", "some_secret_key1"]
)
def test_default_secret_key_fails(key: str) -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(replace(good_object_store(), secret_key=key))
    assert result.problems == ("object store secret key is empty or a known default",)


def test_short_access_key_fails() -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(replace(good_object_store(), access_key="a" * 15))
    assert result.problems == ("object store access key is shorter than 16",)


def test_access_key_of_minimum_length_passes() -> None:
    # traces: AC-11.4.4
    assert check_object_store_auth(replace(good_object_store(), access_key="a" * 16)).ok


def test_short_secret_key_fails() -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(replace(good_object_store(), secret_key="s" * 31))
    assert result.problems == ("object store secret key is shorter than 32",)


def test_secret_key_of_minimum_length_passes() -> None:
    # traces: AC-11.4.4
    assert check_object_store_auth(replace(good_object_store(), secret_key="s" * 32)).ok


def test_object_store_unreachable_fails() -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(
        replace(good_object_store(), anonymous_status=None)
    )
    assert result.problems == (
        "object store unreachable for the anonymous-access probe",
    )


@pytest.mark.parametrize("status", [200, 204, 404, 500])
def test_anonymous_access_fails(status: int) -> None:
    # traces: AC-11.4.4
    result = check_object_store_auth(
        replace(good_object_store(), anonymous_status=status)
    )
    assert result.problems == (
        f"object store answered an unsigned request with {status} (anonymous access)",
    )


def test_unauthorized_401_is_accepted_as_refusal() -> None:
    # traces: AC-11.4.4
    assert check_object_store_auth(
        replace(good_object_store(), anonymous_status=401)
    ).ok


def test_default_credentials_accepted_fails() -> None:
    # traces: AC-11.4.4
    statuses = {"seaweedfs": 200, "empty": 403, "admin/admin": 204}
    result = check_object_store_auth(
        replace(good_object_store(), default_key_status=statuses)
    )
    assert result.problems == (
        "object store accepted the default credentials 'admin/admin'",
        "object store accepted the default credentials 'seaweedfs'",
    )


def test_default_credentials_probe_unreachable_is_not_an_acceptance() -> None:
    # traces: AC-11.4.4
    statuses = {"seaweedfs": None, "empty": 403, "x": 300}
    assert check_object_store_auth(
        replace(good_object_store(), default_key_status=statuses)
    ).ok


def test_object_store_internal_port_listening_beyond_loopback_fails() -> None:
    # traces: AC-11.4.4
    facts = replace(
        good_object_store(), non_loopback_listeners=(8333, 9333, 8080, 8888, 18333)
    )
    assert check_object_store_auth(facts).problems == (
        "object store listens beyond loopback on internal port(s) 8080, 8888, 9333",
    )


def test_object_store_listening_sockets_unreadable_fails_closed() -> None:
    # traces: AC-11.4.4
    facts = replace(good_object_store(), non_loopback_listeners=None)
    assert check_object_store_auth(facts).problems == (
        "object store listening sockets could not be read",
    )


@pytest.mark.parametrize("listeners", [(), (8333,), (18333,), (8333, 18333)])
def test_object_store_exposing_only_its_s3_ports_passes(
    listeners: tuple[int, ...],
) -> None:
    # traces: AC-11.4.4
    facts = replace(good_object_store(), non_loopback_listeners=listeners)
    assert check_object_store_auth(facts).ok


def test_service_sharing_a_network_with_the_object_store_fails() -> None:
    # traces: AC-11.4.4
    facts = replace(
        good_object_store(), network_peers=("app", "opensearch", "keycloak")
    )
    assert check_object_store_auth(facts).problems == (
        "keycloak shares a Docker network with the object store",
        "opensearch shares a Docker network with the object store",
    )


def test_results_and_facts_never_contain_the_keys() -> None:
    # traces: AC-11.4.4
    facts = replace(
        good_object_store(),
        access_key="zz-unique-access-value-0001",
        secret_key=PROBE_VALUE_B,
        anonymous_status=200,
    )
    result = check_object_store_auth(facts)
    shown = repr(result) + repr(facts) + "".join(result.problems)
    assert "zz-unique-access-value-0001" not in shown
    assert PROBE_VALUE_B not in shown


# --- all checks together -----------------------------------------------------------------


def test_run_checks_good_stack_passes_every_check() -> None:
    # traces: AC-11.4.3, AC-11.4.4
    results = run_checks(good_stack())
    assert [r.check for r in results] == [
        "opensearch-no-demo-security",
        "loopback-bindings-only",
        "keycloak-production-mode",
        "tls-between-services",
        "object-store-authentication",
    ]
    assert all(r.ok for r in results)


def test_run_checks_reports_each_failing_check_independently() -> None:
    # traces: AC-11.4.3, AC-11.4.4
    stack = replace(
        good_stack(),
        port_bindings=(PortBinding("opensearch", 9200, "0.0.0.0", 9200),),
        opensearch=replace(good_opensearch(), demo_installer_present=True),
        keycloak=replace(good_keycloak(), command=("start-dev",)),
        tls=replace(good_tls(), api_urls={}),
        object_store=replace(good_object_store(), anonymous_status=200),
    )
    results = run_checks(stack)
    assert [r.ok for r in results] == [False] * 5


@pytest.mark.parametrize(
    "subject",
    [
        ((("organizationName", "node"),),),  # O=node alone is not the demo node name
        ((("organizationalUnitName", "client"),), (("organizationName", "other"),)),
        ((("organizationName", "Test"),),),  # O=Test without OU=SSL
    ],
)
def test_one_attribute_of_a_demo_name_pattern_is_not_enough_to_flag(
    subject: tuple[tuple[tuple[str, str], ...], ...],
) -> None:
    # traces: AC-11.4.3
    cert = CertProbe.from_peercert(_peercert(subject), b"x")
    assert (
        check_no_demo_security(replace(good_opensearch(), served_cert=cert)).problems
        == ()
    )

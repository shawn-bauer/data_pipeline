"""Static properties of the committed Docker stack files (no Docker needed)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kras.startup.checks import MIN_ACCESS_KEY_LEN, MIN_SECRET_KEY_LEN

ROOT = Path(__file__).resolve().parents[3]
DOCKER = ROOT / "docker"
COMPOSE = (DOCKER / "compose.yaml").read_text()
COMPOSE_LINES = COMPOSE.splitlines()
STATE_VOLUMES = [
    "opensearch-data",
    "postgres-data",
    "keycloak-data",
    "objectstore-data",
    "kras-state",
]


def _code_lines(text: str) -> list[str]:
    return [
        ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")
    ]


# traces: AC-11.4.4
def test_every_published_port_is_bound_to_loopback() -> None:
    ports: list[str] = []
    in_ports = False
    for line in _code_lines(COMPOSE):
        stripped = line.strip()
        if stripped == "ports:":
            in_ports = True
            continue
        if in_ports and stripped.startswith("- "):
            ports.append(stripped[2:].strip('"'))
        else:
            in_ports = False
    assert len(ports) == 4
    assert all(p.startswith("127.0.0.1:") for p in ports), ports


# traces: AC-11.4.4
def test_compose_never_names_a_wildcard_address() -> None:
    # Only the S3 gateway may bind the container's own network address (inside the container);
    # everything else in the object store binds loopback.
    text = "\n".join(_code_lines(COMPOSE)).replace("-s3.ip.bind=0.0.0.0", "")
    assert "0.0.0.0" not in text
    assert COMPOSE.count("-s3.ip.bind=0.0.0.0") == 1


# traces: AC-11.4.4
def test_keycloak_starts_in_production_mode_over_tls_only() -> None:
    text = "\n".join(_code_lines(COMPOSE))
    assert 'command: ["start", "--optimized"]' in text
    assert "start-dev" not in text
    assert 'KC_HTTP_ENABLED: "false"' in text
    assert "KC_HTTPS_CERTIFICATE_FILE:" in text
    assert "KC_HTTPS_CERTIFICATE_KEY_FILE:" in text
    assert 'KC_DB_URL: "jdbc:postgresql://postgres:5432/keycloak?' in text
    assert "start-dev" not in (DOCKER / "keycloak" / "Dockerfile").read_text()


# traces: AC-0.6.4
def test_state_lives_on_named_volumes_and_binds_are_read_only_certificates() -> None:
    declared = COMPOSE.split("\nvolumes:\n")[-1].split()
    assert [d.rstrip(":") for d in declared] == STATE_VOLUMES
    binds = [ln for ln in COMPOSE_LINES if "type: bind" in ln]
    # 6 + 3 (WU6): the Postgres certificate and key, and Keycloak's copy of the CA
    assert len(binds) == 9
    for ln in binds:
        assert "read_only: true" in ln
        assert re.search(
            r'source: "\$\{KRAS_CERTS_DIR:-\./certs/out\}/[\w-]+\.pem"', ln
        ), ln
    assert "kras-state:/var/lib/kras" in COMPOSE


# traces: AC-0.6.4
def test_app_image_precreates_the_state_mount_point_for_the_service_uid() -> None:
    text = (DOCKER / "app" / "Dockerfile").read_text()
    assert "ARG KRAS_UID=10001" in text
    assert 'install -d -o "${KRAS_UID}" -g "${KRAS_GID}" -m 0700 /var/lib/kras' in text
    assert "KRAS_STATE_DIR=/var/lib/kras" in text
    assert re.search(r"^USER kras$", text, re.M)
    assert text.index("install -d") < text.index("USER kras")


def test_every_image_is_pinned_by_digest() -> None:
    digest = re.compile(r"@sha256:[0-9a-f]{64}$")
    refs = [
        ln.split()[1]
        for p in DOCKER.rglob("Dockerfile")
        for ln in p.read_text().splitlines()
        if ln.startswith("FROM ")
    ]
    refs += [
        ln.split("image:")[1].strip()
        for ln in _code_lines(COMPOSE)
        if "image:" in ln and "kras/" not in ln
    ]
    assert len(refs) == 6  # +1: docker/sandbox/Dockerfile (WU14), same base as the app
    assert all(digest.search(r) for r in refs), refs


# traces: AC-11.4.3
def test_opensearch_image_has_no_demo_installer_or_demo_security_files() -> None:
    text = (DOCKER / "opensearch" / "Dockerfile").read_text()
    assert "install_demo_configuration.sh" in text
    assert "/usr/share/opensearch/config/opensearch-security" in text
    assert "ENV DISABLE_INSTALL_DEMO_CONFIG=true" in text
    assert 'DISABLE_INSTALL_DEMO_CONFIG: "true"' in COMPOSE


# traces: AC-11.4.3
def test_opensearch_config_uses_our_certificates_and_no_demo_values() -> None:
    yml = (DOCKER / "opensearch" / "opensearch.yml").read_text()
    code = "\n".join(_code_lines(yml))
    assert "plugins.security.ssl.http.enabled: true" in code
    assert "certs/node.pem" in code
    assert "kirk" not in code
    assert "democertificates" not in code
    assert "plugins.security.disabled" not in code
    assert "esnode" not in code


# traces: AC-11.4.3
def test_no_password_hash_or_default_user_is_committed_under_docker() -> None:
    for path in DOCKER.rglob("*"):
        if not path.is_file() or "certs/out" in path.as_posix():
            continue
        text = path.read_text()
        assert not re.search(r"\$2[aby]\$\d\d\$", text), path
        assert "admin:admin" not in text, path
    users = (DOCKER / "opensearch" / "security" / "internal_users.yml.tmpl").read_text()
    assert users.count("hash:") == 1
    assert "__ADMIN_HASH__" in users
    assert not (DOCKER / "opensearch" / "security" / "internal_users.yml").exists()


# traces: AC-11.4.4
def test_opensearch_heap_and_memory_limits_fit_a_six_gb_vm() -> None:
    assert '"-Xms1g -Xmx1g"' in COMPOSE
    total_mb = 0
    for m in re.finditer(r"mem_limit: (\d+)([mg])", COMPOSE):
        total_mb += int(m.group(1)) * (1024 if m.group(2) == "g" else 1)
    assert total_mb <= 5 * 1024


def _service_block(name: str) -> str:
    """The text of one service under ``services:`` in compose.yaml."""
    start = COMPOSE.index(f"\n  {name}:\n") + 1
    rest = COMPOSE[start:].split("\n", 1)[1]
    end = re.search(r"^  [A-Za-z#]", rest, re.M)
    return rest[: end.start()] if end else rest


SERVICES = ["opensearch", "postgres", "keycloak", "objectstore", "app"]


def _env_template() -> Path:
    for name in (ROOT / ".env.example", DOCKER / "env.example.template"):
        if name.exists():
            return name
    raise AssertionError("no .env.example or docker/env.example.template")


# traces: AC-11.4.1, AC-11.4.4
def test_env_template_holds_only_empty_placeholders_for_every_required_secret() -> None:
    lines = _env_template().read_text().splitlines()
    assignments = [ln for ln in lines if re.match(r"^[A-Z_]+=", ln)]
    assert all(ln.endswith("=") for ln in assignments), assignments
    names = {ln.rstrip("=") for ln in assignments}
    required = set(re.findall(r"\$\{([A-Z_]+):\?", COMPOSE))
    assert required <= names
    assert required == {
        "OPENSEARCH_ADMIN_PASSWORD",
        "POSTGRES_PASSWORD",
        "KEYCLOAK_DB_PASSWORD",
        "KEYCLOAK_ADMIN_USER",
        "KEYCLOAK_ADMIN_PASSWORD",
        "OBJECTSTORE_ACCESS_KEY",
        "OBJECTSTORE_SECRET_KEY",
    }


# traces: AC-11.4.1, AC-11.4.4
def test_gitignore_keeps_env_files_and_generated_keys_out_of_git() -> None:
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in lines
    assert ".env.*" in lines
    assert "!.env.example" in lines
    assert "docker/certs/out/" in lines


# traces: AC-11.4.4
def test_object_store_requires_s3_credentials_from_the_environment() -> None:
    text = "\n".join(_code_lines(COMPOSE))
    assert 'AWS_ACCESS_KEY_ID: "${OBJECTSTORE_ACCESS_KEY:?' in text
    assert 'AWS_SECRET_ACCESS_KEY: "${OBJECTSTORE_SECRET_KEY:?' in text
    assert "-s3.config" not in text


@pytest.mark.parametrize(
    "path",
    [
        "certs/generate.sh",
        "certs/README.md",
        "opensearch/Dockerfile",
        "opensearch/opensearch.yml",
        "opensearch/entrypoint.sh",
        "keycloak/Dockerfile",
        "postgres/Dockerfile",
        "app/Dockerfile",
        "README.md",
    ],
)
def test_expected_stack_files_exist(path: str) -> None:
    assert (DOCKER / path).is_file()


def _recipe_min_length(text: str) -> int:
    """Shortest output of the ``openssl rand -hex N`` recipe quoted in ``text``."""
    found = re.findall(r"openssl rand -hex (\d+)", text)
    assert len(found) == 1, f"expected one 'openssl rand -hex N' recipe, found {found}"
    return 2 * int(found[0])


# traces: AC-11.4.4
def test_documented_secret_recipe_always_meets_the_object_store_key_minimums() -> None:
    for text in (_env_template().read_text(), (DOCKER / "README.md").read_text()):
        n = _recipe_min_length(text)
        assert n >= MIN_SECRET_KEY_LEN
        assert n >= MIN_ACCESS_KEY_LEN
    # one recipe, the same in both places
    assert _recipe_min_length(_env_template().read_text()) == _recipe_min_length(
        (DOCKER / "README.md").read_text()
    )
    assert "base64" not in _env_template().read_text()
    assert "base64" not in (DOCKER / "README.md").read_text()


# traces: AC-11.4.4
def test_recipe_minimum_check_rejects_a_recipe_that_is_too_short() -> None:
    assert _recipe_min_length("openssl rand -hex 12") == 24 < MIN_SECRET_KEY_LEN
    with pytest.raises(AssertionError):
        _recipe_min_length("openssl rand -base64 24 | tr -d '/+='")


# traces: AC-11.4.4
def test_every_service_drops_all_capabilities_and_blocks_privilege_escalation() -> None:
    anchor = COMPOSE.split("x-hardening: &hardening\n")[1].split("\n\n")[0]
    assert 'security_opt: ["no-new-privileges:true"]' in anchor
    assert "cap_drop: [ALL]" in anchor
    for name in SERVICES:
        assert "<<: *hardening" in _service_block(name), name
    assert COMPOSE.count("<<: *hardening") == len(SERVICES)


# traces: AC-11.4.4
def test_only_postgres_adds_capabilities_back_and_names_them() -> None:
    adds = {n: re.findall(r"cap_add: \[(.*?)\]", _service_block(n)) for n in SERVICES}
    assert {n: a for n, a in adds.items() if a} == {
        "postgres": ["CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID"]
    }
    assert "privileged" not in COMPOSE


# traces: AC-11.4.4
def test_object_store_internals_listen_on_loopback_and_only_s3_on_the_network() -> None:
    block = _service_block("objectstore")
    for flag in ("-ip=127.0.0.1", "-ip.bind=127.0.0.1", "-s3.ip.bind=0.0.0.0"):
        assert f"- {flag}\n" in block, flag
    assert "- -s3.port.iceberg=0\n" in block
    assert "- -s3.port.lance=0\n" in block
    assert "-ip.bind=0.0.0.0" not in block
    assert "user: seaweed\n" in block
    assert "read_only: true\n" in block
    assert "networks: [objects]" in block


# traces: AC-11.4.4
def test_only_the_object_store_and_the_app_join_the_objects_network() -> None:
    joined = [n for n in SERVICES if "objects" in _service_block(n)]
    assert joined == ["objectstore", "app"]
    assert "networks: [default, objects]" in _service_block("app")
    assert "networks:\n  default: {}\n  objects: {}\n" in COMPOSE
    assert (
        "internal:" not in COMPOSE
    )  # an internal network would block the published S3 port


# traces: AC-11.4.3
def test_admin_password_is_not_on_the_healthcheck_command_line() -> None:
    health = _service_block("opensearch").split("healthcheck:")[1].split("restart:")[0]
    assert "--netrc-file /tmp/healthcheck.netrc" in health
    assert "OPENSEARCH_ADMIN_PASSWORD" not in health
    assert " -u " not in health
    entry = (DOCKER / "opensearch" / "entrypoint.sh").read_text()
    assert "umask 077" in entry
    assert "> /tmp/healthcheck.netrc" in entry

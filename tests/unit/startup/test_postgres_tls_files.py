"""Postgres TLS (WU6, owner decision 2026-12-11): the files that switch it on, and the
certificate script's leaf-only mode that issues the Postgres certificate under an existing CA."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOCKER = ROOT / "docker"
SCRIPT = DOCKER / "certs" / "generate.sh"


def _generate(out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), str(out)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
        env={**os.environ, "KRAS_CA_BITS": "2048"},
    )


# traces: AC-11.4.4
def test_postgres_serves_tls_and_the_network_refuses_plain_text() -> None:
    compose = (DOCKER / "compose.yaml").read_text()
    block = compose.split("\n  postgres:\n")[1].split("\n  keycloak:\n")[0]
    for setting in (
        "ssl=on",
        "ssl_cert_file=/var/lib/postgresql/tls/server.crt",
        "ssl_key_file=/var/lib/postgresql/tls/server.key",
        "ssl_min_protocol_version=TLSv1.2",
        "hba_file=/etc/kras/pg_hba.conf",
    ):
        assert f"      - {setting}\n" in block, setting
    assert "postgres-key.pem" in block and "read_only: true" in block
    rules = [
        line.split()
        for line in (DOCKER / "postgres" / "pg_hba.conf").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    by_type: dict[str, list[str]] = {}
    for rule in rules:
        by_type.setdefault(rule[0], []).append(rule[-1])
    assert by_type == {
        "local": ["trust"],
        "hostssl": ["scram-sha-256", "scram-sha-256"],
        "host": ["reject", "reject"],
    }
    assert [r[0] for r in rules].index("hostssl") < [r[0] for r in rules].index("host")


# traces: AC-11.4.4
def test_keycloak_reaches_postgres_over_verified_tls() -> None:
    compose = (DOCKER / "compose.yaml").read_text()
    block = compose.split("\n  keycloak:\n")[1].split("\n  # S3-compatible")[0]
    assert "sslmode=verify-full" in block
    assert "sslrootcert=/opt/keycloak/conf/tls/ca.pem" in block
    assert '/ca.pem", target: /opt/keycloak/conf/tls/ca.pem' in block


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
class TestLeafOnlyMode:
    """A leaf added by a later release is issued under the CA the other services trust."""

    # traces: AC-11.4.4
    def test_a_missing_leaf_is_issued_and_nothing_else_changes(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        assert _generate(out).returncode == 0
        before = {p.name: p.read_bytes() for p in out.glob("*.pem")}
        for name in ("postgres.pem", "postgres-key.pem"):
            (out / name).unlink()
        again = _generate(out)
        assert again.returncode == 0, again.stderr
        assert "issued 1 missing certificate" in again.stdout
        after = {p.name: p.read_bytes() for p in out.glob("*.pem")}
        assert after.keys() == before.keys()
        changed = {n for n in after if after[n] != before[n]}
        assert changed == {"postgres.pem", "postgres-key.pem"}
        verify = subprocess.run(
            [
                "openssl",
                "verify",
                "-CAfile",
                str(out / "ca.pem"),
                str(out / "postgres.pem"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert verify.stdout.strip().endswith(": OK")

    # traces: AC-11.4.4
    def test_the_postgres_certificate_names_the_service_and_the_loopback(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        assert _generate(out).returncode == 0
        text = subprocess.run(
            [
                "openssl",
                "x509",
                "-in",
                str(out / "postgres.pem"),
                "-noout",
                "-ext",
                "subjectAltName,extendedKeyUsage",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for name in (
            "DNS:postgres",
            "DNS:localhost",
            "IP Address:127.0.0.1",
            "TLS Web Server Authentication",
        ):
            assert name in text, text

    # traces: AC-11.4.4
    def test_leaf_certificates_get_distinct_serial_numbers(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        assert _generate(out).returncode == 0
        serials = {
            subprocess.run(
                ["openssl", "x509", "-in", str(p), "-noout", "-serial"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for p in out.glob("*.pem")
            if not p.name.endswith("-key.pem")
        }
        assert len(serials) == 6  # CA + five leaves

    # traces: AC-11.4.4
    def test_a_ca_without_its_key_is_refused_not_silently_kept(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        assert _generate(out).returncode == 0
        (out / "ca-key.pem").unlink()
        proc = _generate(out)
        assert proc.returncode == 1
        assert "no ca-key.pem" in proc.stderr

"""Postgres serves TLS with the stack's CA, clients verify it, and Keycloak's JDBC uses it too
(owner decision 2026-12-11; closes the WU4 security Low on plain-text Postgres traffic)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.integration.conftest import CERT_SCRIPT
from tests.integration.db.conftest import Db, owner_kwargs

pytestmark = pytest.mark.integration


# traces: AC-11.4.4
def test_the_connection_verified_against_the_local_ca_is_encrypted(db: Db) -> None:
    """The owner connection in the fixture uses sslmode=verify-full with the stack's CA."""
    row = db.owner.execute(
        "SELECT ssl, version FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
    ).fetchone()
    assert row is not None and row[0] is True
    assert row[1] in {"TLSv1.2", "TLSv1.3"}
    assert db.owner.execute("SHOW ssl_min_protocol_version").fetchone() == ("TLSv1.2",)


# traces: AC-11.4.4
def test_a_plain_text_connection_is_refused_even_with_the_right_password(
    db: Db,
) -> None:
    kw: dict[str, Any] = {**owner_kwargs(db.stack), "sslmode": "disable"}
    del kw["sslrootcert"]
    with pytest.raises(
        psycopg.OperationalError, match=r"pg_hba\.conf rejects connection"
    ):
        psycopg.connect(**kw)


# traces: AC-11.4.4
def test_a_connection_that_does_not_verify_the_host_name_is_refused(db: Db) -> None:
    kw = {**owner_kwargs(db.stack), "host": "not-the-postgres-host.example"}
    with pytest.raises(psycopg.OperationalError, match=r"does not match|verif"):
        psycopg.connect(**kw)


# traces: AC-11.4.4
def test_a_connection_trusting_a_different_ca_is_refused(
    db: Db, tmp_path: Path
) -> None:
    done = subprocess.run(
        ["bash", str(CERT_SCRIPT), str(tmp_path / "certs")],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=300,
        check=False,
        env={**os.environ, "KRAS_CA_BITS": "2048"},
    )
    assert done.returncode == 0, done.stderr
    kw = {**owner_kwargs(db.stack), "sslrootcert": str(tmp_path / "certs" / "ca.pem")}
    with pytest.raises(psycopg.OperationalError, match=r"certificate verify failed"):
        psycopg.connect(**kw)


# traces: AC-11.4.4
def test_keycloaks_database_connections_use_tls(db: Db) -> None:
    """The stack only reports healthy once Keycloak is up, so it has connected to its database.
    Every connection from the keycloak login role must be on an encrypted channel."""
    rows = db.owner.execute(
        "SELECT a.pid, s.ssl FROM pg_stat_activity a LEFT JOIN pg_stat_ssl s USING (pid) "
        "WHERE a.usename = 'keycloak' AND a.datname = 'keycloak'"
    ).fetchall()
    assert rows, "Keycloak has no database connection"
    assert all(ssl_used is True for _, ssl_used in rows), rows

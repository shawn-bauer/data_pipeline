"""The connection helpers of kras.db.session with the database replaced by recorders (WU6).

The boundary is the Postgres connection: ``psycopg.connect`` and the connection's ``execute``.
What the real server answers is covered in tests/integration/db.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import psycopg
import pytest

from kras.db import session
from kras.db.session import (
    UnsafeConnectionError,
    connect_app,
    connection_kwargs,
    require_safe_connection,
)


class Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class FactsConn:
    """Answers the four startup queries; records whether it was closed."""

    def __init__(self, *, ssl: bool, role: str = "kras_app") -> None:
        self.facts_row = (role, False, False, ssl)
        self.closed = False
        self.close_calls = 0

    def execute(self, query: str) -> Result:
        if query == session._ROLE_FACTS:
            return Result([self.facts_row])
        if query in (
            session._OWNED,
            session._RLS_GAPS,
            session._PRIVILEGED_MEMBERSHIPS,
        ):
            return Result([])
        raise AssertionError(f"unexpected query: {query!r}")

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


def as_conn(fake: FactsConn) -> psycopg.Connection[Any]:
    return cast("psycopg.Connection[Any]", fake)


@pytest.fixture
def ca(tmp_path: Path) -> Path:
    path = tmp_path / "ca.pem"
    path.write_text("x")
    return path


# traces: AC-1.6.2
def test_hostaddr_is_passed_through_and_absent_when_none(ca: Path) -> None:
    base: dict[str, Any] = {
        "host": "localhost",
        "port": 5432,
        "dbname": "kras",
        "password": "pw",  # pragma: allowlist secret
        "ca_file": ca,
    }
    assert connection_kwargs(**base, hostaddr="127.0.0.1")["hostaddr"] == "127.0.0.1"
    assert "hostaddr" not in connection_kwargs(**base)
    assert "hostaddr" not in connection_kwargs(**base, hostaddr=None)


# traces: AC-1.6.2
def test_a_connection_without_tls_is_refused_with_the_tls_message() -> None:
    with pytest.raises(UnsafeConnectionError, match="does not use TLS"):
        require_safe_connection(as_conn(FactsConn(ssl=False)))


# traces: AC-1.6.2
def test_a_connection_over_tls_passes_the_check() -> None:
    require_safe_connection(as_conn(FactsConn(ssl=True)))


# traces: AC-1.6.2
def test_connect_app_closes_the_connection_it_refuses(
    monkeypatch: pytest.MonkeyPatch, ca: Path
) -> None:
    fake = FactsConn(ssl=False)
    seen: list[dict[str, Any]] = []

    def fake_connect(**kwargs: Any) -> FactsConn:
        seen.append(kwargs)
        return fake

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    with pytest.raises(UnsafeConnectionError, match="TLS"):
        connect_app(
            host="h",
            port=1,
            dbname="d",
            password="p",
            ca_file=ca,  # pragma: allowlist secret
        )
    assert fake.closed and fake.close_calls == 1
    assert seen[0]["autocommit"] is True
    assert seen[0]["sslmode"] == "verify-full"


# traces: AC-1.6.2
def test_connect_app_keeps_a_connection_that_passes_open(
    monkeypatch: pytest.MonkeyPatch, ca: Path
) -> None:
    fake = FactsConn(ssl=True)
    monkeypatch.setattr(psycopg, "connect", lambda **_: fake)
    got = connect_app(
        host="h",
        port=1,
        dbname="d",
        password="p",
        ca_file=ca,  # pragma: allowlist secret
    )
    assert cast("Any", got) is fake and not fake.closed

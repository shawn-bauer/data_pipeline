"""Real-stack fixtures for the Postgres foundation tests (WU6).

Everything connects over TLS with ``sslmode=verify-full`` against the stack's CA. The owner
connection is the stack's own ``POSTGRES_USER`` (it runs the migrations); the app connection is
the ``kras_app`` role with a random password generated here. The stack, its volumes and the
objects the tests create in it are removed when the session ends.
"""

from __future__ import annotations

import secrets
import string
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from psycopg import sql

from kras.db.migrations import migrate
from kras.db.migrations.roles import APP_ROLE, set_app_login
from kras.db.session import connect_app
from tests.integration.conftest import Stack

RESTRICTED = "restricted_item"

# (id, required_tags): who may read which row is spelled out in test_rls.py
ROWS: list[tuple[str, list[str] | None]] = [
    ("g-a", ["grp-a"]),
    ("g-a-nc", ["grp-a", "noncommercial-use"]),
    ("g-b", ["grp-b"]),
    ("no-tags", []),
    ("null-tags", None),
]


def owner_kwargs(stack: Stack, dbname: str = "kras") -> dict[str, Any]:
    return {
        "host": "localhost",
        "hostaddr": "127.0.0.1",
        "port": stack.ports["postgres"],
        "dbname": dbname,
        "user": "kras",
        "password": stack.env["POSTGRES_PASSWORD"],
        "sslmode": "verify-full",
        "sslrootcert": str(stack.ca_file),
        "connect_timeout": 30,
    }


@dataclass(frozen=True)
class Db:
    stack: Stack
    owner: psycopg.Connection[Any]
    app_password: str

    def app(
        self, user: str = APP_ROLE, password: str | None = None
    ) -> psycopg.Connection[Any]:
        """``connect_app`` (verify-full TLS plus the startup check) as ``user``; by default the
        app role with the fixture's password."""
        return connect_app(
            host="localhost",
            hostaddr="127.0.0.1",
            port=self.stack.ports["postgres"],
            dbname="kras",
            user=user,
            password=self.app_password if password is None else password,
            ca_file=self.stack.ca_file,
        )


def create_login_role(db: Db, name: str, attrs: str) -> None:
    """A throw-away login role that shares the app password. DDL cannot take bind parameters, so
    the password goes through a transaction-local setting and the server quotes it."""
    with db.owner.transaction():
        db.owner.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER {}").format(
                sql.Identifier(name), sql.SQL(attrs)
            )
        )
        db.owner.execute("SELECT set_config('it.pw', %s, true)", (db.app_password,))
        db.owner.execute(
            sql.SQL(
                "DO $$ BEGIN EXECUTE format('ALTER ROLE %I PASSWORD %L', {}, "
                "current_setting('it.pw')); END $$"
            ).format(sql.Literal(name))
        )


@pytest.fixture(scope="session")
def db(stack: Stack) -> Iterator[Db]:
    password = "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(32)
    )
    with psycopg.connect(autocommit=True, **owner_kwargs(stack)) as owner:
        migrate(owner)
        set_app_login(owner, password)
        table = sql.Identifier(RESTRICTED)
        owner.execute(
            sql.SQL(
                "CREATE TABLE {} (id text PRIMARY KEY, required_tags text[])"
            ).format(table)
        )
        owner.execute(
            sql.SQL("GRANT SELECT ON {} TO {}").format(table, sql.Identifier(APP_ROLE))
        )
        owner.execute("SELECT kras_protect(%s::regclass)", (RESTRICTED,))
        for ident, tags in ROWS:
            owner.execute(
                sql.SQL("INSERT INTO {} VALUES (%s, %s)").format(table), (ident, tags)
            )
        yield Db(stack, owner, password)


@pytest.fixture
def app(db: Db) -> Iterator[psycopg.Connection[Any]]:
    conn = db.app()
    try:
        yield conn
    finally:
        conn.close()

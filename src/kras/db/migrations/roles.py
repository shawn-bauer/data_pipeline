"""The application's Postgres role (WU6): created by a migration, given a login out of band.

Two roles, kept apart on purpose:

* the **owner** (here ``POSTGRES_USER``) runs the migrations and owns every table;
* ``kras_app`` is what the API connects as. It owns nothing, is not a superuser and has no
  ``BYPASSRLS``, so row-level security applies to it (AC-1.6.2).

Migration ``0002`` creates ``kras_app`` as ``NOLOGIN`` so that no committed file holds a secret.
``set_app_login`` then gives it ``LOGIN`` and a password the operator supplies from the
environment. The password travels as a bind parameter into a transaction-local setting and is
quoted by the server (``format('%L')``); it never appears in SQL text.
"""

from __future__ import annotations

import logging
from typing import Any

import psycopg

log = logging.getLogger(__name__)

APP_ROLE = "kras_app"  # also named in migration 0002; a unit test keeps the two equal
MIN_PASSWORD_LENGTH = 24

_LOGIN = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = current_setting('kras.provision_role')) THEN
        RAISE EXCEPTION 'role % does not exist: apply the migrations first',
            current_setting('kras.provision_role');
    END IF;
    EXECUTE format(
        'ALTER ROLE %I LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION '
        'NOINHERIT PASSWORD %L',
        current_setting('kras.provision_role'),
        current_setting('kras.provision_secret')
    );
END
$$
"""


class RoleError(Exception):
    """The application role cannot be provisioned as asked."""


def validate_password(password: str) -> None:
    """Refuse a password that is short, blank, or holds a control character."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise RoleError(
            f"the app password must have at least {MIN_PASSWORD_LENGTH} characters"
        )
    if not password.strip() or not password.isprintable():
        raise RoleError("the app password is blank or contains a control character")


def set_app_login(conn: psycopg.Connection[Any], password: str) -> None:
    """Enable login for ``kras_app`` with ``password`` (run as the owner, after the migrations).

    Idempotent: calling it again rotates the password. Any attribute drift (superuser,
    BYPASSRLS, ...) is reset in the same statement.
    """
    if not conn.autocommit:
        raise RoleError(
            "set_app_login needs a connection in autocommit mode (it opens its own transaction)"
        )
    validate_password(password)
    with conn.transaction():
        conn.execute("SELECT set_config('kras.provision_role', %s, true)", (APP_ROLE,))
        conn.execute(
            "SELECT set_config('kras.provision_secret', %s, true)", (password,)
        )
        conn.execute(_LOGIN)
    log.info("login enabled for role %s", APP_ROLE)

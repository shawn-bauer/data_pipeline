"""How the application talks to Postgres: a safe connection and per-request access settings.

Row-level security reads two transaction-local settings, ``kras.groups`` and
``kras.entitlements``. ``request_transaction`` opens a transaction and sets both with
``set_config(name, $1, true)`` before the caller's first query (AC-1.6.2). The values are bind
parameters, and tags are validated here as well, because Postgres splits the setting on commas.
Postgres trusts these values: the API sets them from a validated token (design, "Trust boundary").

``connect_app`` connects as the application role over TLS with ``sslmode=verify-full`` against
the stack's CA and then runs the startup check on the live connection: a superuser, an owner, a
BYPASSRLS role, a member of such a role (``SET ROLE``), a plain-text connection, a table
without forced RLS and exactly the ``kras_read`` policy (no extra or changed policy), or a view
over a protected table that does not run with the caller's rights stops the app.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from kras.db.migrations.roles import APP_ROLE
from kras.startup.checks import PostgresRoleFacts, check_postgres_app_connection

SESSION_GROUPS = "kras.groups"
SESSION_ENTITLEMENTS = "kras.entitlements"

_TAG = re.compile(r"[A-Za-z0-9._:/@+=-]{1,200}")


class SessionError(Exception):
    """Access settings or connection arguments the database layer will not use."""


class UnsafeConnectionError(Exception):
    """The connection fails the startup check; the app must not run on it."""


def _tags(values: Sequence[str], what: str) -> tuple[str, ...]:
    if isinstance(values, str) or not isinstance(values, Sequence | set | frozenset):
        raise SessionError(f"{what} must be a sequence of tags, not one string")
    for value in values:
        if not isinstance(value, str):
            raise SessionError(f"a tag in {what} must be a string")
        if _TAG.fullmatch(value) is None:
            raise SessionError(
                f"a tag in {what} has characters or a length not allowed"
            )
    return tuple(sorted(set(values)))


@dataclass(frozen=True)
class AccessContext:
    """The groups and entitlements of the user a request runs for (already validated upstream)."""

    groups: tuple[str, ...] = ()
    entitlements: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "groups", _tags(self.groups, "groups"))
        object.__setattr__(
            self, "entitlements", _tags(self.entitlements, "entitlements")
        )


def apply_access_context(conn: psycopg.Connection[Any], ctx: AccessContext) -> None:
    """Set both settings for the current transaction; refuse to run outside one.

    An empty list sets an empty string, which the policies treat as no tags (deny).
    """
    for name, values in (
        (SESSION_GROUPS, ctx.groups),
        (SESSION_ENTITLEMENTS, ctx.entitlements),
    ):
        conn.execute("SELECT set_config(%s, %s, true)", (name, ",".join(values)))
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise SessionError(
            "access settings must be set inside a transaction; use request_transaction"
        )


@contextmanager
def request_transaction(
    conn: psycopg.Connection[Any], ctx: AccessContext
) -> Iterator[psycopg.Connection[Any]]:
    """One transaction for one request, with the user's access settings already applied."""
    with conn.transaction():
        apply_access_context(conn, ctx)
        yield conn


def connection_kwargs(
    *,
    host: str,
    port: int,
    dbname: str,
    password: str,
    ca_file: Path,
    user: str = APP_ROLE,
    hostaddr: str | None = None,
    connect_timeout: int = 30,
) -> dict[str, Any]:
    """Connection arguments that always verify the server certificate and its host name."""
    if not ca_file.is_file():
        raise SessionError(f"the CA file {ca_file} does not exist")
    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "password": password,
        "sslmode": "verify-full",
        "sslrootcert": str(ca_file),
        "connect_timeout": connect_timeout,
    }
    if hostaddr is not None:
        kwargs["hostaddr"] = hostaddr
    return kwargs


_ROLE_FACTS = """
SELECT r.rolname,
       r.rolsuper OR current_setting('is_superuser') = 'on',
       r.rolbypassrls,
       coalesce((SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()), false)
FROM pg_roles r WHERE r.rolname = current_user
"""
# Anything the role owns, or could take ownership of by SET ROLE (membership counts even
# without inheritance). pg_database_owner makes the database owner the owner of schema public.
_OWNED = """
SELECT 'table ' || n.nspname || '.' || c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%'
  AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
  AND pg_has_role(current_user, c.relowner, 'MEMBER')
UNION ALL
SELECT 'schema ' || n.nspname FROM pg_namespace n
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%'
  AND pg_has_role(current_user, n.nspowner, 'MEMBER')
UNION ALL
SELECT 'database ' || d.datname FROM pg_database d
WHERE d.datname = current_database() AND pg_has_role(current_user, d.datdba, 'MEMBER')
ORDER BY 1
"""
# Roles with rolsuper or rolbypassrls that the connected role can SET ROLE to: membership counts
# even without inheritance (the role itself is covered by the flags in _ROLE_FACTS).
_PRIVILEGED_MEMBERSHIPS = """
SELECT r.rolname FROM pg_roles r
WHERE (r.rolsuper OR r.rolbypassrls)
  AND r.rolname <> current_user
  AND pg_has_role(current_user, r.oid, 'MEMBER')
ORDER BY 1
"""
# The kras_read policy that kras_protect installs, as pg_get_expr prints it with white space and
# the ``public.`` prefix removed (the prefix depends on the search_path of the asking session).
# A test (test_the_policy_that_kras_protect_installs_is_the_expected_one) fails if kras_protect
# and this text drift apart.
_KRAS_READ_QUAL = (
    "((cardinality(required_tags)>0)AND"
    "(required_tags<@(SELECTkras_session_tags()ASkras_session_tags)))"
)

# Gaps, one name per row:
#  * a table with RLS or policies that is not both enabled and forced;
#  * a table with a required_tags text[] column (the marker of restricted content) unless RLS is
#    enabled and forced and its one and only policy is exactly the kras_read that kras_protect
#    installs (permissive, SELECT, to kras_app alone, same expression, no WITH CHECK);
#  * a view over such a table (directly or through other views), or with a required_tags column
#    itself, unless it runs with the caller's rights (security_invoker). A view runs as its owner,
#    who is not bound by the policies. A materialized view stores the owner's rows: always a gap.
_RLS_GAPS = (
    """
WITH RECURSIVE
  uses(rel, dep) AS (
    SELECT r.ev_class, d.refobjid
    FROM pg_rewrite r
    JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid
                    AND d.refclassid = 'pg_class'::regclass AND d.refobjid <> r.ev_class
  ),
  reach(rel, dep) AS (
    SELECT rel, dep FROM uses
    UNION
    SELECT reach.rel, uses.dep FROM reach JOIN uses ON uses.rel = reach.dep
  ),
  tagged AS (
    SELECT c.oid FROM pg_class c
    WHERE c.relkind IN ('r', 'p')
      AND (c.relrowsecurity
           OR EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid)
           OR EXISTS (
             SELECT FROM pg_attribute a
             WHERE a.attrelid = c.oid AND a.attname = 'required_tags'
               AND a.atttypid = 'text[]'::regtype AND a.attnum > 0 AND NOT a.attisdropped))
  )
SELECT n.nspname || '.' || c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%'
  AND (
    (c.relkind IN ('r', 'p') AND (
      ((c.relrowsecurity OR EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid))
         AND NOT (c.relrowsecurity AND c.relforcerowsecurity))
      OR (
        EXISTS (
          SELECT FROM pg_attribute a
          WHERE a.attrelid = c.oid AND a.attname = 'required_tags'
            AND a.atttypid = 'text[]'::regtype AND a.attnum > 0 AND NOT a.attisdropped
        )
        AND NOT (
          c.relrowsecurity AND c.relforcerowsecurity
          AND (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) = 1
          AND EXISTS (
            SELECT FROM pg_policy p
            WHERE p.polrelid = c.oid AND p.polname = 'kras_read'
              AND p.polpermissive AND p.polcmd = 'r' AND p.polwithcheck IS NULL
              AND p.polroles = ARRAY[(SELECT oid FROM pg_roles WHERE rolname = 'kras_app')]
              AND regexp_replace(pg_get_expr(p.polqual, p.polrelid), '\\s+|public\\.', '', 'g')
                  = '"""
    + _KRAS_READ_QUAL
    + """'
          )
        )
      )
    ))
    OR (c.relkind IN ('v', 'm') AND (
      EXISTS (SELECT FROM reach WHERE reach.rel = c.oid AND reach.dep IN (SELECT oid FROM tagged))
      OR EXISTS (
        SELECT FROM pg_attribute a
        WHERE a.attrelid = c.oid AND a.attname = 'required_tags' AND a.attnum > 0
          AND NOT a.attisdropped)
    ) AND (
      c.relkind = 'm'
      OR NOT EXISTS (
        SELECT FROM unnest(c.reloptions) o
        WHERE o ~* '^security_invoker=(true|on|yes|1|t|tr|tru|y|ye)$')
    ))
  )
ORDER BY 1
"""
)


def fetch_role_facts(conn: psycopg.Connection[Any]) -> PostgresRoleFacts:
    """Read what the connection shows about its own role (static queries, no input)."""
    row = conn.execute(_ROLE_FACTS).fetchone()
    if row is None:
        raise SessionError("the connected role is not visible in pg_roles")
    owned = tuple(str(r[0]) for r in conn.execute(_OWNED).fetchall())
    gaps = tuple(str(r[0]) for r in conn.execute(_RLS_GAPS).fetchall())
    privileged = tuple(
        str(r[0]) for r in conn.execute(_PRIVILEGED_MEMBERSHIPS).fetchall()
    )
    return PostgresRoleFacts(
        role=str(row[0]),
        superuser=bool(row[1]),
        bypass_rls=bool(row[2]),
        owned_objects=owned,
        ssl_in_use=bool(row[3]),
        rls_gaps=gaps,
        privileged_memberships=privileged,
    )


def require_safe_connection(conn: psycopg.Connection[Any]) -> None:
    """Raise ``UnsafeConnectionError`` unless the startup check passes on this connection."""
    result = check_postgres_app_connection(fetch_role_facts(conn))
    if not result.ok:
        raise UnsafeConnectionError("; ".join(result.problems))


def connect_app(**kwargs: Any) -> psycopg.Connection[Any]:
    """Connect as the application role (see ``connection_kwargs``) and run the startup check.

    The connection is in autocommit mode: every request opens its own ``request_transaction``.
    A connection that fails the check is closed before the error is raised.
    """
    conn: psycopg.Connection[Any] = psycopg.connect(
        autocommit=True, **connection_kwargs(**kwargs)
    )
    try:
        require_safe_connection(conn)
    except BaseException:
        conn.close()
        raise
    return conn

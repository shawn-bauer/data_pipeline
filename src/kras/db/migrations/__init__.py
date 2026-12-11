"""A minimal forward-only migration runner (WU17; extended by WU6).

A migration is a module ``NNNN_<name>.py`` in this package with a string constant ``SQL``.
Numbers are unique and applied in order. Each migration runs in its own transaction together
with its ``schema_migrations`` row, so a failure rolls back that migration only and leaves the
earlier ones applied. Each row carries the SHA-256 of the migration's SQL: an applied migration
that is edited later is refused rather than silently diverging, and so is a pending migration
numbered below one already applied. There are no down-migrations: roll forward with a new file.
A session-level advisory lock, held for the whole run, serialises concurrent runners; a runner
that cannot get it within ``lock_wait`` seconds gives up.

Migrations run as the owner role. The application's own role (``roles.APP_ROLE``) is refused:
it owns nothing and must not be able to change the schema.

Every statement is static SQL from this repository; nothing here takes user input.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from kras.db.migrations.roles import APP_ROLE

log = logging.getLogger(__name__)

_FILE = re.compile(r"(?P<number>\d{4})_(?P<name>[a-z][a-z0-9_]*)\.py")
LOCK_KEY = 7_220_017  # advisory lock id: arbitrary, fixed, shared by every runner
DEFAULT_LOCK_WAIT = 60.0
_LOCK_POLL = 0.2

_BOOKKEEPING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version integer PRIMARY KEY,
    name text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$')
)
"""


class MigrationError(Exception):
    """The migration set is inconsistent with the database or with itself."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def discover(package_dir: Path | None = None) -> list[Migration]:
    """The migrations in this package, ordered by number. Duplicate numbers are refused."""
    directory = package_dir or Path(__file__).parent
    found: dict[int, Migration] = {}
    for path in sorted(directory.glob("*.py")):
        m = _FILE.fullmatch(path.name)
        if m is None:
            continue
        number = int(m["number"])
        if number in found:
            raise MigrationError(f"two migrations numbered {number:04d}")
        module = importlib.import_module(f"{__package__}.{path.stem}")
        sql = getattr(module, "SQL", None)
        if not isinstance(sql, str) or not sql.strip():
            raise MigrationError(f"{path.name} defines no SQL string")
        found[number] = Migration(number, m["name"], sql)
    return [found[n] for n in sorted(found)]


def pending(
    migrations: Sequence[Migration], applied: dict[int, tuple[str, str]]
) -> list[Migration]:
    """The migrations still to run; raises if an applied one changed or went missing.

    ``applied`` maps version to ``(name, sha256)`` as recorded in ``schema_migrations``.
    """
    known = {m.version: m for m in migrations}
    for version, (name, sha) in sorted(applied.items()):
        mig = known.get(version)
        if mig is None:
            raise MigrationError(
                f"applied migration {version:04d} {name} is not in the code"
            )
        if mig.sha256 != sha or mig.name != name:
            raise MigrationError(
                f"migration {version:04d} {name} was edited after it was applied"
            )
    todo = [m for m in migrations if m.version not in applied]
    newest = max(applied, default=0)
    behind = [m for m in todo if m.version < newest]
    if behind:
        raise MigrationError(
            f"migration {behind[0].version:04d} {behind[0].name} is numbered below "
            f"the newest applied migration {newest:04d}"
        )
    return todo


def _acquire_lock(conn: psycopg.Connection[Any], wait: float) -> None:
    deadline = time.monotonic() + wait
    while True:
        row = conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        if row is not None and row[0]:
            return
        if time.monotonic() >= deadline:
            raise MigrationError(
                "another migration run holds the lock; try again when it has finished"
            )
        time.sleep(_LOCK_POLL)


def migrate(
    conn: psycopg.Connection[Any],
    migrations: Sequence[Migration] | None = None,
    *,
    lock_wait: float = DEFAULT_LOCK_WAIT,
) -> list[str]:
    """Apply the pending migrations; return their ``NNNN_name`` labels (empty when current).

    ``conn`` must be in autocommit mode and idle (no open transaction) so each migration gets its
    own real transaction; without autocommit ``conn.transaction()`` is only a savepoint inside one
    outer transaction. On a failure the migrations before the failing one stay applied and the
    failing one is rolled back.
    """
    if not conn.autocommit:
        raise MigrationError(
            "migrate needs a connection in autocommit mode (each migration opens its own "
            "transaction)"
        )
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise MigrationError("migrate needs a connection with no open transaction")
    user = conn.execute("SELECT current_user").fetchone()
    if user is not None and user[0] == APP_ROLE:
        raise MigrationError(f"migrations run as the owner role, not as {APP_ROLE}")
    todo_all = list(discover() if migrations is None else migrations)
    done: list[str] = []
    _acquire_lock(conn, lock_wait)
    try:
        with conn.transaction():
            conn.execute(_BOOKKEEPING)
        rows = conn.execute(
            "SELECT version, name, sha256 FROM schema_migrations"
        ).fetchall()
        todo = pending(todo_all, {int(v): (str(n), str(s)) for v, n, s in rows})
        for mig in todo:
            with conn.transaction():
                conn.execute(mig.sql.encode("utf-8"))
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, sha256) "
                    "VALUES (%s, %s, %s)",
                    (mig.version, mig.name, mig.sha256),
                )
            done.append(f"{mig.version:04d}_{mig.name}")
            log.info("applied migration %04d_%s", mig.version, mig.name)
    finally:
        _release_lock(conn)
    return done


def _release_lock(conn: psycopg.Connection[Any]) -> None:
    if conn.closed or conn.info.transaction_status == TransactionStatus.INERROR:
        return  # the session lock goes with the connection
    try:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
    except psycopg.Error:
        log.warning("could not release the migration lock; it ends with the connection")

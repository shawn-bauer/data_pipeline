"""A minimal forward-only migration runner (WU17; WU6 extends the Postgres foundation).

A migration is a module ``NNNN_<name>.py`` in this package with a string constant ``SQL``.
Numbers are unique and applied in order; all pending ones run in one transaction (a failure
leaves the database as it was) and each is recorded in ``schema_migrations`` with the SHA-256 of its SQL, so an applied migration that is edited later
is refused rather than silently diverging. There are no down-migrations: roll forward with a
new file. An advisory lock serialises concurrent runners.

Every statement is static SQL from this repository; nothing here takes user input.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

log = logging.getLogger(__name__)

_FILE = re.compile(r"(?P<number>\d{4})_(?P<name>[a-z][a-z0-9_]*)\.py")
LOCK_KEY = 7_220_017  # advisory lock id: arbitrary, fixed, shared by every runner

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
    return [m for m in migrations if m.version not in applied]


def migrate(
    conn: psycopg.Connection[Any], migrations: Sequence[Migration] | None = None
) -> list[str]:
    """Apply the pending migrations; return their ``NNNN_name`` labels (empty when current)."""
    todo_all = list(discover() if migrations is None else migrations)
    done: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute(_BOOKKEEPING)
        rows = conn.execute(
            "SELECT version, name, sha256 FROM schema_migrations"
        ).fetchall()
        todo = pending(todo_all, {int(v): (str(n), str(s)) for v, n, s in rows})
        for mig in todo:
            conn.execute(mig.sql.encode("utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (version, name, sha256) VALUES (%s, %s, %s)",
                (mig.version, mig.name, mig.sha256),
            )
            done.append(f"{mig.version:04d}_{mig.name}")
            log.info("applied migration %04d_%s", mig.version, mig.name)
    return done

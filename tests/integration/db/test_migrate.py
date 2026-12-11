"""The migration runner against the real Postgres: per-migration transactions, the advisory lock,
checksums, ordering, and databases that applied 0001 before WU6 (owner decision 2026-12-11).

Each test works in its own scratch database on the stack's server, so a deliberately failing
migration never touches the ``kras`` database. The databases are not dropped here: they live in
the throw-away stack and go with its volumes.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql

from kras.db.migrations import (
    LOCK_KEY,
    Migration,
    MigrationError,
    discover,
    migrate,
)
from kras.db.migrations.roles import APP_ROLE
from tests.integration.db.conftest import Db, owner_kwargs

pytestmark = pytest.mark.integration

A = Migration(1, "first", "CREATE TABLE mig_a (x int)")
B = Migration(2, "second", "CREATE TABLE mig_b (x int)")
BROKEN = Migration(2, "broken", "CREATE TABLE mig_b (x int); SELECT 1 / 0")
C = Migration(3, "third", "CREATE TABLE mig_c (x int)")


@pytest.fixture
def scratch(db: Db) -> Iterator[psycopg.Connection[Any]]:
    name = "mig_" + secrets.token_hex(4)
    db.owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(autocommit=True, **owner_kwargs(db.stack, name)) as conn:
        yield conn


def tables(conn: psycopg.Connection[Any]) -> list[str]:
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
    ).fetchall()
    return [str(r[0]) for r in rows]


def versions(conn: psycopg.Connection[Any]) -> list[int]:
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY 1").fetchall()
    return [int(r[0]) for r in rows]


# traces: AC-11.5.1
def test_each_migration_commits_on_its_own_so_a_failure_keeps_the_earlier_ones(
    scratch: psycopg.Connection[Any],
) -> None:
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(scratch, [A, BROKEN, C])
    assert versions(scratch) == [1]  # A stayed applied, BROKEN rolled back, C never ran
    assert tables(scratch) == ["mig_a", "schema_migrations"]
    # the failure released the lock, and fixing the migration rolls forward from there
    assert migrate(scratch, [A, B, C]) == ["0002_second", "0003_third"]
    assert versions(scratch) == [1, 2, 3]


TRIGGER_BOMB = Migration(
    1,
    "bomb",
    "CREATE TABLE mig_bomb (x int); "
    "CREATE FUNCTION mig_boom() RETURNS trigger LANGUAGE plpgsql "
    "AS $$ BEGIN RAISE EXCEPTION 'boom'; END $$; "
    "CREATE TRIGGER mig_boom_t BEFORE INSERT ON schema_migrations "
    "FOR EACH ROW EXECUTE FUNCTION mig_boom()",
)


# traces: AC-11.5.1
def test_a_migration_whose_bookkeeping_row_fails_is_rolled_back_whole(
    scratch: psycopg.Connection[Any],
) -> None:
    """The SQL succeeds and the INSERT into schema_migrations then fails: without a transaction
    around both, the table would stay behind with no record of it."""
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="boom"):
            migrate(scratch, [TRIGGER_BOMB])
        assert "mig_bomb" not in tables(scratch)
        assert versions(scratch) == []
        trigger = scratch.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgname = 'mig_boom_t'"
        ).fetchone()
        assert trigger == (0,)  # the trigger the migration made went with the rollback
    finally:
        scratch.execute("DROP TRIGGER IF EXISTS mig_boom_t ON schema_migrations")
        scratch.execute("DROP FUNCTION IF EXISTS mig_boom()")
        scratch.execute("DROP TABLE IF EXISTS mig_bomb")


# traces: AC-11.5.1
def test_after_a_failing_migration_another_connection_can_take_the_lock(
    db: Db, scratch: psycopg.Connection[Any]
) -> None:
    """Advisory locks are re-entrant within one session, so only a second session shows that the
    failed run really released it."""
    name = scratch.execute("SELECT current_database()").fetchone()
    assert name is not None
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(scratch, [A, BROKEN])
    with psycopg.connect(
        autocommit=True, **owner_kwargs(db.stack, str(name[0]))
    ) as other:
        got = other.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        assert got == (True,)


# traces: AC-11.5.1
def test_a_second_runner_waits_then_gives_up_while_the_lock_is_held(
    db: Db, scratch: psycopg.Connection[Any]
) -> None:
    name = scratch.execute("SELECT current_database()").fetchone()
    assert name is not None
    with psycopg.connect(
        autocommit=True, **owner_kwargs(db.stack, str(name[0]))
    ) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        with pytest.raises(MigrationError, match="holds the lock"):
            migrate(scratch, [A], lock_wait=0.5)
        assert "mig_a" not in tables(scratch)
        holder.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
    assert migrate(scratch, [A], lock_wait=5) == ["0001_first"]


# traces: AC-11.5.1
def test_the_lock_is_released_after_a_normal_run(
    db: Db, scratch: psycopg.Connection[Any]
) -> None:
    migrate(scratch, [A])
    name = scratch.execute("SELECT current_database()").fetchone()
    assert name is not None
    with psycopg.connect(
        autocommit=True, **owner_kwargs(db.stack, str(name[0]))
    ) as other:
        got = other.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        assert got == (True,)


# traces: AC-11.5.1
def test_an_edited_applied_migration_is_refused_and_nothing_new_runs(
    scratch: psycopg.Connection[Any],
) -> None:
    migrate(scratch, [A])
    edited = Migration(1, "first", "CREATE TABLE mig_a (x int, y int)")
    with pytest.raises(MigrationError, match="edited after it was applied"):
        migrate(scratch, [edited, B])
    assert versions(scratch) == [1] and "mig_b" not in tables(scratch)


# traces: AC-11.5.1
def test_a_new_migration_numbered_below_an_applied_one_is_refused(
    scratch: psycopg.Connection[Any],
) -> None:
    migrate(scratch, [A, C])
    with pytest.raises(MigrationError, match="numbered below"):
        migrate(scratch, [A, B, C])
    assert versions(scratch) == [1, 3]


# traces: AC-11.5.1
def test_migrate_refuses_a_connection_with_an_open_transaction(
    scratch: psycopg.Connection[Any],
) -> None:
    with (
        scratch.transaction(),
        pytest.raises(MigrationError, match="no open transaction"),
    ):
        migrate(scratch, [A])


# traces: AC-11.5.1
def test_migrate_refuses_a_connection_that_is_not_in_autocommit_mode(
    db: Db, scratch: psycopg.Connection[Any]
) -> None:
    """Without autocommit each migration's ``conn.transaction()`` would be a savepoint inside
    one outer transaction, so a later failure would roll back the earlier migrations."""
    name = scratch.execute("SELECT current_database()").fetchone()
    assert name is not None
    with psycopg.connect(
        autocommit=False, **owner_kwargs(db.stack, str(name[0]))
    ) as manual:
        with pytest.raises(MigrationError, match="autocommit"):
            migrate(manual, [A])
        manual.rollback()
    assert "schema_migrations" not in tables(scratch)  # nothing ran, no lock was taken
    assert migrate(scratch, [A]) == ["0001_first"]


# traces: AC-1.6.2
def test_the_app_role_cannot_run_migrations(db: Db) -> None:
    app = db.app()
    try:
        with pytest.raises(MigrationError, match="owner role"):
            migrate(app)
    finally:
        app.close()


# traces: AC-11.5.1
def test_a_database_that_applied_0001_before_wu6_upgrades_in_place(
    scratch: psycopg.Connection[Any],
) -> None:
    """The first runner applied 0001 and recorded it exactly as today; the new runner then
    applies only what is new, keeps the tables and refuses nothing."""
    first = discover()[0]
    assert (first.version, first.name) == (1, "terminology")
    assert migrate(scratch, [first]) == ["0001_terminology"]
    scratch.execute(
        "INSERT INTO vocabulary_load VALUES ('hgnc', 'v1', %s, NULL, 0)", ("0" * 64,)
    )
    assert migrate(scratch) == [
        f"{m.version:04d}_{m.name}" for m in discover() if m.version > 1
    ]
    assert migrate(scratch) == []
    assert scratch.execute("SELECT count(*) FROM vocabulary_load").fetchone() == (1,)
    recorded = scratch.execute(
        "SELECT version, name, sha256 FROM schema_migrations ORDER BY 1"
    ).fetchall()
    assert recorded == [(m.version, m.name, m.sha256) for m in discover()]


# traces: AC-1.6.2
def test_the_role_migration_is_idempotent_and_resets_a_drifted_role(
    db: Db, scratch: psycopg.Connection[Any]
) -> None:
    """Running it in another database of the cluster reasserts the role's attributes."""
    db.owner.execute(
        sql.SQL("ALTER ROLE {} CREATEDB INHERIT").format(sql.Identifier(APP_ROLE))
    )
    migrate(scratch)
    row = db.owner.execute(
        "SELECT rolcreatedb, rolsuper, rolbypassrls, rolinherit FROM pg_roles "
        "WHERE rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert row == (False, False, False, False)

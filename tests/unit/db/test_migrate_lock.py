"""The advisory-lock wait and the checksum rules of the migration runner, with a fake connection
and a fake clock (WU6). The real lock against a real server is in tests/integration/db."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from kras.db import migrations
from kras.db.migrations import Migration, MigrationError, migrate, pending


class Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class Info:
    transaction_status = TransactionStatus.IDLE


class LockConn:
    """``pg_try_advisory_lock`` answers from ``lock_answers``; the last answer repeats."""

    autocommit = True
    closed = False

    def __init__(self, lock_answers: list[bool]) -> None:
        self.info = Info()
        self.lock_answers = list(lock_answers)
        self.tries = 0
        self.unlocked = 0

    def execute(self, query: str | bytes, params: tuple[object, ...] = ()) -> Result:
        text = query.decode() if isinstance(query, bytes) else query
        if "current_user" in text:
            return Result([("owner",)])
        if "pg_try_advisory_lock" in text:
            self.tries += 1
            answer = self.lock_answers[min(self.tries, len(self.lock_answers)) - 1]
            return Result([(answer,)])
        if "pg_advisory_unlock" in text:
            self.unlocked += 1
            return Result([(True,)])
        if "FROM schema_migrations" in text:
            return Result([])
        return Result([])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield


class Clock:
    """Time only moves when ``sleep`` is called."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if len(self.sleeps) > 50:  # a runaway loop fails the test instead of hanging it
            raise AssertionError("migrate kept polling")
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr("kras.db.migrations.time.monotonic", fake.monotonic)
    monkeypatch.setattr("kras.db.migrations.time.sleep", fake.sleep)
    return fake


def as_conn(fake: LockConn) -> psycopg.Connection[Any]:
    return cast("psycopg.Connection[Any]", fake)


# traces: AC-11.5.1
def test_a_lock_that_becomes_free_on_the_third_try_lets_migrate_succeed(
    clock: Clock,
) -> None:
    conn = LockConn([False, False, True])
    assert migrate(as_conn(conn), [], lock_wait=10) == []
    assert conn.tries == 3
    assert clock.sleeps == [migrations._LOCK_POLL, migrations._LOCK_POLL]
    assert migrations._LOCK_POLL == 0.2
    assert conn.unlocked == 1


# traces: AC-11.5.1
def test_a_lock_that_never_frees_gives_up_when_the_wait_is_over(clock: Clock) -> None:
    conn = LockConn([False])
    with pytest.raises(MigrationError, match="holds the lock"):
        migrate(as_conn(conn), [], lock_wait=0.4)
    # the deadline is reached after two polls; the run gives up on that check, not one later
    assert clock.sleeps == [0.2, 0.2]
    assert conn.tries == 3
    assert conn.unlocked == 0  # it never held the lock


# traces: AC-11.5.1
def test_a_free_lock_is_taken_at_once_without_sleeping(clock: Clock) -> None:
    conn = LockConn([True])
    migrate(as_conn(conn), [], lock_wait=0)
    assert clock.sleeps == [] and conn.tries == 1


# traces: AC-11.5.1
def test_a_renamed_applied_migration_with_the_same_sql_is_refused() -> None:
    original = Migration(1, "first", "CREATE TABLE a (x int)")
    renamed = Migration(1, "renamed", original.sql)
    assert renamed.sha256 == original.sha256
    with pytest.raises(MigrationError, match="edited after it was applied"):
        pending([renamed], {1: (original.name, original.sha256)})
    assert pending([original], {1: (original.name, original.sha256)}) == []

"""The session helper that hands a request's groups and entitlements to Postgres (WU6).

The database connection is the boundary, replaced by a recorder; the real Postgres behaviour
(a query without the variables returns nothing) is in tests/integration/db/test_rls.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from kras.db.session import (
    SESSION_ENTITLEMENTS,
    SESSION_GROUPS,
    AccessContext,
    SessionError,
    apply_access_context,
    request_transaction,
)


class FakeInfo:
    def __init__(self) -> None:
        self.transaction_status = TransactionStatus.IDLE


class FakeConn:
    """Records ``execute`` calls; a statement opens a transaction unless ``autocommit``."""

    def __init__(self, *, autocommit: bool = False) -> None:
        self.info = FakeInfo()
        self.autocommit = autocommit
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.blocks = 0

    def execute(self, query: str, params: tuple[object, ...] = ()) -> None:
        self.calls.append((query, params))
        if not self.autocommit:
            self.info.transaction_status = TransactionStatus.INTRANS

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.blocks += 1
        self.info.transaction_status = TransactionStatus.INTRANS
        try:
            yield
        finally:
            self.info.transaction_status = TransactionStatus.IDLE


def as_conn(fake: FakeConn) -> psycopg.Connection[Any]:
    return cast("psycopg.Connection[Any]", fake)


# traces: AC-1.6.2
def test_variables_are_set_with_a_parameterised_transaction_local_set_config() -> None:
    fake = FakeConn()
    ctx = AccessContext(groups=("kras-curators", "kras-readers"), entitlements=("nc",))
    apply_access_context(as_conn(fake), ctx)
    assert fake.calls == [
        ("SELECT set_config(%s, %s, true)", (SESSION_GROUPS, "kras-curators,kras-readers")),
        ("SELECT set_config(%s, %s, true)", (SESSION_ENTITLEMENTS, "nc")),
    ]  # fmt: skip


# traces: AC-1.6.2
def test_tags_are_sorted_and_deduplicated_so_equal_users_set_equal_values() -> None:
    a = AccessContext(groups=("b", "a", "a"), entitlements=())
    assert a.groups == ("a", "b")
    assert a == AccessContext(groups=("a", "b"))


# traces: AC-1.6.2
def test_an_empty_context_still_sets_both_variables_to_empty_which_denies() -> None:
    fake = FakeConn()
    apply_access_context(as_conn(fake), AccessContext())
    assert [params for _, params in fake.calls] == [
        (SESSION_GROUPS, ""),
        (SESSION_ENTITLEMENTS, ""),
    ]


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "tag",
    [
        "",
        " ",
        "a,b",  # would split into two tags in Postgres
        "a b",
        " a",
        "a\n",
        "a\x00",
        "a';DROP TABLE x;--",
        "ä",
        "x" * 201,
    ],
)
def test_a_tag_that_could_change_the_list_is_refused(tag: str) -> None:
    with pytest.raises(SessionError):
        AccessContext(groups=(tag,))
    with pytest.raises(SessionError):
        AccessContext(entitlements=(tag,))


# traces: AC-1.6.2
def test_a_bare_string_is_not_accepted_as_a_tag_list() -> None:
    with pytest.raises(SessionError, match="sequence of tags"):
        AccessContext(groups="kras-readers")  # type: ignore[arg-type]
    with pytest.raises(SessionError, match="must be a string"):
        AccessContext(groups=(None,))  # type: ignore[arg-type]


# traces: AC-1.6.2
def test_setting_the_variables_outside_a_transaction_is_refused() -> None:
    """In autocommit, outside ``transaction()``, a transaction-local value is gone at once."""
    fake = FakeConn(autocommit=True)
    with pytest.raises(SessionError, match="inside a transaction"):
        apply_access_context(as_conn(fake), AccessContext(groups=("a",)))


# traces: AC-1.6.2
def test_request_transaction_sets_the_variables_inside_its_own_transaction() -> None:
    fake = FakeConn(autocommit=True)
    with request_transaction(as_conn(fake), AccessContext(groups=("a",))) as conn:
        assert conn is not None
        assert fake.info.transaction_status is TransactionStatus.INTRANS
        assert len(fake.calls) == 2
    assert fake.blocks == 1
    # mypy narrows the attribute to INTRANS from the assert above; read it again as an int
    assert int(fake.info.transaction_status) == int(TransactionStatus.IDLE)

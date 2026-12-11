"""Pure checks on how the app connects and on the shipped role/RLS migration (WU6).

Behaviour against a real Postgres is in tests/integration/db.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from kras.db.migrations import discover
from kras.db.migrations.roles import APP_ROLE, RoleError, validate_password
from kras.db.session import SessionError, connection_kwargs


def _rls_migration_sql() -> str:
    (found,) = [m for m in discover() if m.name == "app_role_rls"]
    return found.sql


# traces: AC-1.6.2
def test_the_app_connects_with_verify_full_against_the_local_ca(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    kw = connection_kwargs(
        host="localhost",
        port=5432,
        dbname="kras",
        password="pw",  # pragma: allowlist secret
        ca_file=ca,
    )
    assert kw["sslmode"] == "verify-full"
    assert kw["sslrootcert"] == str(ca)
    assert kw["user"] == APP_ROLE
    assert kw["host"] == "localhost"


# traces: AC-1.6.2
def test_a_missing_ca_file_is_refused_instead_of_falling_back_to_the_system_store(
    tmp_path: Path,
) -> None:
    with pytest.raises(SessionError, match="CA file"):
        connection_kwargs(
            host="h", port=1, dbname="d", password="p", ca_file=tmp_path / "none.pem"
        )  # pragma: allowlist secret


# traces: AC-1.6.2
def test_the_migration_creates_the_app_role_without_login_or_privileges() -> None:
    sql = _rls_migration_sql()
    assert f"'{APP_ROLE}'" in sql
    for word in ("NOSUPERUSER", "NOBYPASSRLS", "NOCREATEDB", "NOCREATEROLE", "NOLOGIN"):
        assert word in sql
    assert "PASSWORD" not in sql.upper()  # no secret in a committed migration


# traces: AC-1.6.2
def test_the_migration_forces_row_level_security_and_denies_empty_tags() -> None:
    sql = _rls_migration_sql()
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "cardinality(required_tags) > 0" in sql


# traces: AC-1.6.2
def test_the_functions_are_created_in_schema_public_and_qualified_where_used() -> None:
    sql = _rls_migration_sql()
    created = re.findall(r"CREATE FUNCTION\s+(\S+?)\(", sql)
    assert created == [
        "public.kras_session_tags",
        "public.kras_protect",
    ]
    assert "REVOKE ALL ON FUNCTION public.kras_protect(regclass)" in sql


# traces: AC-1.6.2
def test_the_migration_says_every_partition_must_be_passed_to_kras_protect() -> None:
    module = importlib.import_module("kras.db.migrations.0002_app_role_rls")
    assert "every partition" in (module.__doc__ or "")
    # the comment on kras_protect
    assert "every partition" in _rls_migration_sql().lower()


# traces: AC-1.6.2
def test_the_policy_computes_the_session_tags_once_per_query() -> None:
    """The scalar sub-select makes the tag list an InitPlan instead of a per-row call."""
    sql = _rls_migration_sql()
    assert "required_tags <@ (SELECT public.kras_session_tags())" in sql
    assert "cardinality(required_tags) > 0" in sql


# traces: AC-1.6.2
def test_both_paths_reset_the_app_role_to_noinherit() -> None:
    sql = _rls_migration_sql()
    assert len(re.findall(r"NOINHERIT", sql)) == 2  # CREATE ROLE and the ELSE branch
    assert re.search(r"ALTER ROLE kras_app[^;]*NOINHERIT;", sql)  # the ELSE branch


# traces: AC-1.6.2
def test_kras_protect_refuses_a_table_with_any_other_policy() -> None:
    assert "polname <> 'kras_read'" in _rls_migration_sql()


# traces: AC-1.6.2
@pytest.mark.parametrize(
    "password", ["", "short", " " * 20, " " * 30, "a\x00" + "b" * 30]
)
def test_a_weak_or_malformed_app_password_is_refused(password: str) -> None:
    with pytest.raises(RoleError):
        validate_password(password)


# traces: AC-1.6.2
def test_the_password_length_limit_is_exactly_24_characters() -> None:
    with pytest.raises(RoleError, match="at least 24"):
        validate_password("x" * 23)
    validate_password("x" * 24)


# traces: AC-1.6.2
def test_a_long_password_is_accepted() -> None:
    validate_password("x" * 32)

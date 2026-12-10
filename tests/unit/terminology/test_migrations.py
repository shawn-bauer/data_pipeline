"""The migration runner's pure logic: discovery order, checksums, edited or missing files.
Applying migrations to a real Postgres is covered in tests/integration/terminology."""

from __future__ import annotations

import pytest

from kras.db.migrations import Migration, MigrationError, discover, pending

M1 = Migration(1, "first", "CREATE TABLE a (x int);")
M2 = Migration(2, "second", "CREATE TABLE b (x int);")


# traces: AC-11.5.1
def test_packaged_migrations_are_numbered_in_order_with_terminology_tables() -> None:
    found = discover()
    assert [m.version for m in found] == sorted({m.version for m in found})
    first = found[0]
    assert (first.version, first.name) == (1, "terminology")
    for table in ("vocabulary_load", "concept", "concept_synonym", "concept_parent",
                  "concept_xref", "ortholog_edge"):  # fmt: skip
        assert f"CREATE TABLE {table} " in first.sql


# traces: AC-11.5.1
def test_pending_returns_only_the_unapplied_migrations() -> None:
    assert pending([M1, M2], {}) == [M1, M2]
    assert pending([M1, M2], {1: ("first", M1.sha256)}) == [M2]
    assert pending([M1, M2], {1: ("first", M1.sha256), 2: ("second", M2.sha256)}) == []


# traces: AC-11.5.1
def test_an_edited_or_missing_applied_migration_is_refused() -> None:
    with pytest.raises(MigrationError, match="edited after it was applied"):
        pending([M1], {1: ("first", "0" * 64)})
    with pytest.raises(MigrationError, match="edited after it was applied"):
        pending([M1], {1: ("renamed", M1.sha256)})
    with pytest.raises(MigrationError, match="not in the code"):
        pending([M1], {1: ("first", M1.sha256), 2: ("second", M2.sha256)})

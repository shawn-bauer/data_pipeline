"""Migration discovery edge cases, on a temporary directory of empty files (AC-11.5.1).

``discover`` imports a migration through ``importlib`` by its package path, so the import is the
boundary replaced here; the directory only supplies the file names.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from kras.db import migrations
from kras.db.migrations import MigrationError, discover


def fake_imports(
    monkeypatch: pytest.MonkeyPatch, sql_by_module: dict[str, object]
) -> list[str]:
    """Make ``importlib.import_module`` in the runner return modules with the given ``SQL``."""
    imported: list[str] = []

    def import_module(name: str) -> ModuleType:
        imported.append(name)
        module = ModuleType(name)
        if name.rpartition(".")[2] in sql_by_module:
            module.SQL = sql_by_module[name.rpartition(".")[2]]  # type: ignore[attr-defined]
        return module

    monkeypatch.setattr(
        migrations, "importlib", SimpleNamespace(import_module=import_module)
    )
    return imported


def touch(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_text("")


# traces: AC-11.5.1
def test_two_migrations_with_the_same_number_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touch(tmp_path, "0001_first.py", "0001_other.py")
    fake_imports(monkeypatch, {"0001_first": "SELECT 1", "0001_other": "SELECT 2"})
    with pytest.raises(MigrationError) as err:
        discover(tmp_path)
    assert str(err.value) == "two migrations numbered 0001"


# traces: AC-11.5.1
def test_discover_orders_by_number_and_skips_files_that_are_not_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touch(tmp_path, "0002_b.py", "0001_a.py", "__init__.py", "helper.py", "01_short.py")
    imported = fake_imports(monkeypatch, {"0001_a": "SELECT 1", "0002_b": "SELECT 2"})
    found = discover(tmp_path)
    assert [(m.version, m.name, m.sql) for m in found] == [
        (1, "a", "SELECT 1"),
        (2, "b", "SELECT 2"),
    ]
    assert sorted(imported) == [
        f"{migrations.__package__}.0001_a",
        f"{migrations.__package__}.0002_b",
    ]


# traces: AC-11.5.1
@pytest.mark.parametrize("sql", ["", "   \n\t  ", None, 42])
def test_a_migration_without_real_sql_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: object
) -> None:
    touch(tmp_path, "0001_empty.py")
    fake_imports(monkeypatch, {"0001_empty": sql} if sql is not None else {})
    with pytest.raises(MigrationError, match=r"0001_empty\.py defines no SQL string"):
        discover(tmp_path)

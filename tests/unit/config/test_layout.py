"""D-1 layout and manifest rules; AC-11.1.1 (every configurable value from one source)."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from kras.config import schema
from kras.config.types import ConfigError, SchemaError
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, edit, load

pytestmark = pytest.mark.unit


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    return copy_config(tmp_path)


def test_real_config_loads_and_reads_values() -> None:
    # traces: AC-11.1.1
    cfg = load(FakeWorld(), REAL_CONFIG)
    assert cfg.get("access.token_lifespan_minutes") == 15
    assert cfg.get("budgets.monthly_total_cap_usd") == Decimal("100")
    assert cfg.version.startswith("sha256:")


def test_value_change_needs_no_code_change(cfg: Path) -> None:
    # traces: AC-11.1.1
    before = load(FakeWorld(), cfg)
    edit(cfg, "retrieval.toml", "rrf_k = 60", "rrf_k = 75")
    after = load(FakeWorld(), cfg)
    assert before.get("retrieval.rrf_k") == 60
    assert after.get("retrieval.rrf_k") == 75
    assert before.version != after.version
    assert before.section_versions["retrieval"] != after.section_versions["retrieval"]
    assert before.section_versions["access"] == after.section_versions["access"]


def test_missing_required_key_refuses_start(cfg: Path) -> None:
    # traces: AC-11.1.1
    edit(cfg, "operations.toml", "full_reindex_chunk_fraction", "# gone")
    world = FakeWorld()
    with pytest.raises(
        SchemaError, match="operations.full_reindex_chunk_fraction: missing"
    ):
        load(world, cfg)
    assert world.events == [] and world.records == []


def test_missing_section_refuses_start(cfg: Path) -> None:
    # traces: AC-11.1.1
    (cfg / "operations.toml").write_text("", encoding="utf-8")
    with pytest.raises(SchemaError, match="operations: missing required key"):
        load(FakeWorld(), cfg)


def test_unlisted_toml_is_refused(cfg: Path) -> None:
    (cfg / "extra.toml").write_text("[x]\na = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unlisted"):
        load(FakeWorld(), cfg)


def test_unlisted_toml_in_subdirectory_is_refused(cfg: Path) -> None:
    (cfg / "sub").mkdir()
    (cfg / "sub" / "Extra.TOML").write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="unlisted"):
        load(FakeWorld(), cfg)


def test_listed_file_missing_is_refused(cfg: Path) -> None:
    (cfg / "review.toml").unlink()
    with pytest.raises(ConfigError, match="review.toml: listed file is missing"):
        load(FakeWorld(), cfg)


def test_same_top_level_key_in_two_files_is_refused(cfg: Path) -> None:
    with (cfg / "review.toml").open("a", encoding="utf-8") as fh:
        fh.write('\n[operations]\nfull_reindex_chunk_fraction = "0.2"\n')
    with pytest.raises(SchemaError, match="operations: top-level key appears in both"):
        load(FakeWorld(), cfg)


def test_duplicate_key_inside_one_file_is_refused(cfg: Path) -> None:
    with (cfg / "retrieval.toml").open("a", encoding="utf-8") as fh:
        fh.write("\n[retrieval]\nrrf_k = 1\n")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load(FakeWorld(), cfg)


def test_unknown_section_is_refused(cfg: Path) -> None:
    with (cfg / "review.toml").open("a", encoding="utf-8") as fh:
        fh.write("\n[mystery]\na = 1\n")
    with pytest.raises(SchemaError, match="mystery: unknown key"):
        load(FakeWorld(), cfg)


def test_manifest_comments_and_order_do_not_change_config_version(cfg: Path) -> None:
    before = load(FakeWorld(), cfg)
    manifest = (cfg / "manifest.toml").read_text(encoding="utf-8")
    lines = manifest.splitlines()
    entries = [ln for ln in lines if ln.strip().startswith('"')]
    reordered = [
        "# a different comment, and a different file order",
        "files = [",
        *reversed(entries),
        "]",
        "",
    ]
    (cfg / "manifest.toml").write_text("\n".join(reordered), encoding="utf-8")
    after = load(FakeWorld(), cfg)
    assert after.version == before.version
    assert dict(after.section_versions) == dict(before.section_versions)
    assert dict(after.audit_versions) == dict(before.audit_versions)


def _spy_on_open(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the file name of every ``Path.open`` call (boundary spy; still opens)."""
    opened: list[str] = []
    real_open = Path.open

    def spy(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(self.name)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    return opened


@pytest.mark.parametrize(
    "bad_entry",
    ["../outside.toml", "sub/dir.toml", "a/../../outside.toml", "notatoml.txt", ""],
)
def test_manifest_entries_are_validated(
    cfg: Path, bad_entry: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.1
    # The bad entry is ADDED beside the real ones and a real file sits one level above
    # config/, so only the filename pattern can refuse it (not "unlisted" or "missing").
    (cfg.parent / "outside.toml").write_text("[access]\n", encoding="utf-8")
    edit(cfg, "manifest.toml", '"access.toml",', f'"access.toml", "{bad_entry}",')
    opened = _spy_on_open(monkeypatch)
    with pytest.raises(SchemaError) as info:
        load(FakeWorld(), cfg)
    message = " ".join(info.value.errors)
    assert "does not match" in message or "must not be empty" in message
    assert "unlisted" not in message
    assert "outside.toml" not in opened


def test_manifest_listing_itself_is_refused_by_load(cfg: Path) -> None:
    # traces: AC-11.1.1
    edit(cfg, "manifest.toml", '"access.toml",', '"access.toml", "manifest.toml",')
    with pytest.raises(SchemaError, match="must not list itself"):
        load(FakeWorld(), cfg)


def test_loader_refuses_escaping_entry_even_if_schema_allows_it(
    cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.1
    # Defence in depth: simulate the filename pattern being absent.
    (cfg.parent / "outside.toml").write_text("[access]\n", encoding="utf-8")
    monkeypatch.setattr(
        schema,
        "validate_manifest",
        lambda raw: ["access.toml", "../outside.toml"],
    )
    opened = _spy_on_open(monkeypatch)
    with pytest.raises(ConfigError, match="resolves outside config/"):
        load(FakeWorld(), cfg)
    assert "outside.toml" not in opened


def test_manifest_duplicate_entry_and_unknown_key_are_refused(cfg: Path) -> None:
    edit(cfg, "manifest.toml", '"budgets.toml"', '"access.toml"')
    with pytest.raises(SchemaError, match="duplicate"):
        load(FakeWorld(), cfg)


def test_manifest_with_extra_key_is_refused(cfg: Path) -> None:
    with (cfg / "manifest.toml").open("a", encoding="utf-8") as fh:
        fh.write("\nversion = 1\n")
    with pytest.raises(SchemaError, match="version: unknown key"):
        load(FakeWorld(), cfg)


def test_symlinked_section_file_is_refused(cfg: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.toml"
    target.write_text(
        (cfg / "operations.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (cfg / "operations.toml").unlink()
    os.symlink(target, cfg / "operations.toml")
    with pytest.raises(ConfigError, match="symlinks are not allowed"):
        load(FakeWorld(), cfg)


def test_config_root_must_be_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a directory"):
        load(FakeWorld(), tmp_path / "nope")


def test_empty_identity_is_refused(cfg: Path) -> None:
    with pytest.raises(ConfigError, match="identity"):
        load(FakeWorld(), cfg, identity="")


def _pad_to(path: Path, size: int) -> None:
    """Pad a TOML file with a trailing comment so it is exactly ``size`` bytes."""
    current = path.stat().st_size
    assert current + 2 <= size
    with path.open("ab") as fh:
        fh.write(b"\n#" + b"x" * (size - current - 2))
    assert path.stat().st_size == size


def test_listed_file_at_the_size_cap_is_accepted(cfg: Path) -> None:
    # traces: AC-11.1.1
    _pad_to(cfg / "operations.toml", 1024 * 1024)
    assert load(FakeWorld(), cfg).get("retrieval.rrf_k") == 60


def test_listed_file_over_the_size_cap_is_refused(cfg: Path) -> None:
    # traces: AC-11.1.1
    _pad_to(cfg / "operations.toml", 1024 * 1024 + 1)
    with pytest.raises(ConfigError, match="larger than"):
        load(FakeWorld(), cfg)

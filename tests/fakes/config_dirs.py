"""Helpers that build throwaway ``config/`` directories from the real one (tests only)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from kras.config.loader import load_config
from kras.config.types import LoadedConfig
from tests.fakes.audit import FakeWorld

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_CONFIG = REPO_ROOT / "config"
REAL_DESIGN = REPO_ROOT / "docs" / "specs" / "kras-knowledge" / "design.md"
REAL_INVENTORY = (
    REPO_ROOT / "docs" / "specs" / "kras-knowledge" / "config-inventory.toml"
)
FIXED_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def fixed_clock() -> datetime:
    return FIXED_NOW


def copy_config(parent: Path, source: Path = REAL_CONFIG) -> Path:
    """Copy a config directory to ``parent/config`` and return it."""
    dest = parent / "config"
    shutil.copytree(source, dest)
    return dest


def edit(config: Path, filename: str, old: str, new: str) -> None:
    """Replace ``old`` with ``new`` in one config file; fail loudly if absent."""
    path = config / filename
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not found in {filename}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def load(world: FakeWorld, config: Path, **overrides: object) -> LoadedConfig:
    """``load_config`` against the fakes. Defaults: unverified VCS allowed, initialize on."""
    kwargs: dict[str, object] = {
        "audit_sink": world.sink,
        "activation_store": world.store,
        "audit_log_reader": world.reader,
        "identity": "svc-kras",
        "clock": fixed_clock,
        "allow_dirty": True,
        "initialize": True,
    }
    kwargs.update(overrides)
    return load_config(config, **kwargs)  # type: ignore[arg-type]

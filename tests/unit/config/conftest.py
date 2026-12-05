"""Fixtures for the file-backed state tests: isolated environment, project and state dirs."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fakes.config_dirs import copy_config
from tests.fakes.state import make_state_dir


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """HOME, XDG and git config pointed at an empty directory; no KRAS_STATE_DIR."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.delenv("KRAS_STATE_DIR", raising=False)
    return home


@pytest.fixture
def project(tmp_path: Path, isolated_env: Path) -> Path:
    """``<tmp>/project/config`` (a copy of the real config); returns the config root."""
    root = tmp_path / "project"
    root.mkdir()
    return copy_config(root)


@pytest.fixture
def state(tmp_path: Path, isolated_env: Path) -> Path:
    """An empty state directory outside the project, mode 0700."""
    return make_state_dir(tmp_path)


@pytest.fixture
def umask_restored() -> Iterator[None]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        yield
    finally:
        os.umask(old)

"""Fixtures for the connector tests: fake clock, in-memory store, a real LoadedConfig, a fake raw
share, and the in-process sandbox. No network, no Docker."""

from __future__ import annotations

from collections.abc import Callable
from itertools import count
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.license_gate import LicenseGate
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, RunResult, Stage
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, edit, load
from tests.support.source_files import LocalSandbox, StepClock


@pytest.fixture(scope="session")
def cfg() -> LoadedConfig:
    return load(FakeWorld(), REAL_CONFIG)


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def raw_dir(tmp_path: Path) -> Path:
    path = tmp_path / "raw"
    path.mkdir()
    return path


@pytest.fixture
def sandbox(store: InMemoryObjectStore) -> LocalSandbox:
    return LocalSandbox(store)


@pytest.fixture
def gate(cfg: LoadedConfig) -> LicenseGate:
    return LicenseGate(cfg.get("selection.license_allowlist"))


RunStage = Callable[[Stage, list[Item]], RunResult]


def make_runner(
    store: InMemoryObjectStore, config: LoadedConfig, run_id: str
) -> PipelineRunner:
    return PipelineRunner(store, config, clock=StepClock(), new_run_id=lambda: run_id)


def run_ids(prefix: str = "run") -> Callable[[], str]:
    n = count(1)
    return lambda: f"{prefix}-{next(n):03d}"


def config_with_allowlist(tmp_path: Path, allowlist: list[str]) -> LoadedConfig:
    """A config identical to the real one but for ``selection.license_allowlist``."""
    directory = copy_config(tmp_path / "alt")
    rendered = ", ".join(f'"{c}"' for c in allowlist)
    edit(
        directory,
        "selection.toml",
        'license_allowlist = ["CC0", "CC-BY", "CC-BY-SA", "CC-BY-NC", "CC-BY-NC-SA", "pubmed-abstract"]',
        f"license_allowlist = [{rendered}]",
    )
    return load(FakeWorld(), directory)

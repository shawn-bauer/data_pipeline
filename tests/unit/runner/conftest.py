"""Fixtures for the runner tests: fake clock, run ids and object store; real LoadedConfig."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, load

START = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


class TickClock:
    """Deterministic clock: each call is one second after the previous one."""

    def __init__(self) -> None:
        self._n = count()

    def __call__(self) -> datetime:
        return START + timedelta(seconds=next(self._n))


def run_ids() -> Callable[[], str]:
    n = count(1)
    return lambda: f"run-{next(n):03d}"


@pytest.fixture(scope="session")
def cfg() -> LoadedConfig:
    return load(FakeWorld(), REAL_CONFIG)


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def runner(store: InMemoryObjectStore, cfg: LoadedConfig) -> PipelineRunner:
    return PipelineRunner(store, cfg, clock=TickClock(), new_run_id=run_ids())


def upper(item: Item) -> bytes:
    return item.data.upper()


@pytest.fixture
def stage() -> Stage:
    return Stage(name="parse", version="1", process=upper)


@pytest.fixture
def items() -> list[Item]:
    return [Item("a", b"alpha"), Item("b", b"beta"), Item("c", "gamma é".encode())]


def non_manifest_keys(store: InMemoryObjectStore) -> list[str]:
    return [k for k in store.list_keys("") if not k.startswith("manifests/")]


@pytest.fixture
def other_config(tmp_path: Path) -> Path:
    return copy_config(tmp_path)

"""Shared fixtures for the sandbox unit tests: fake clock, importable test parsers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

import pytest

START = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sandbox"


class TickClock:
    """Deterministic clock: each call is one second after the previous one."""

    def __init__(self) -> None:
        self._n = count()

    def __call__(self) -> datetime:
        return START + timedelta(seconds=next(self._n))


@pytest.fixture
def clock() -> TickClock:
    return TickClock()


@pytest.fixture
def sandbox_parsers(monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the in-container test parsers importable in-process; returns the module name."""
    monkeypatch.syspath_prepend(str(FIXTURES / "parsers"))
    return "sbx_parsers"

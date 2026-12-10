"""Fixtures for the terminology tests: the synthetic vocabularies loaded in memory."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.terminology.model import VocabularyLoad
from kras.terminology.service import InMemoryTerminology
from tests.support.terminology_files import HGNC_V1, HGNC_V2, PINS, build_loads


@pytest.fixture(scope="module")
def loads(tmp_path_factory: pytest.TempPathFactory) -> list[VocabularyLoad]:
    raw = tmp_path_factory.mktemp("raw")
    return build_loads(raw, hgnc_files=(HGNC_V1, HGNC_V2))[0]


@pytest.fixture
def service(loads: list[VocabularyLoad]) -> InMemoryTerminology:
    return InMemoryTerminology(loads, PINS)


@pytest.fixture
def raw_dir(tmp_path: Path) -> Path:
    path = tmp_path / "raw"
    path.mkdir()
    return path

"""AC-0.1.5: ``Runtime`` is frozen with exactly ``config: LoadedConfig`` and ``identity: str``."""

from __future__ import annotations

import dataclasses
import typing
from pathlib import Path

import pytest

from kras.config.runtime import Runtime
from kras.config.types import LoadedConfig
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import load

pytestmark = pytest.mark.unit


def test_exactly_two_fields_with_the_specified_types() -> None:
    # traces: AC-0.1.5
    assert [f.name for f in dataclasses.fields(Runtime)] == ["config", "identity"]
    assert typing.get_type_hints(Runtime) == {"config": LoadedConfig, "identity": str}


def test_instances_are_frozen(project: Path) -> None:
    # traces: AC-0.1.5
    cfg = load(FakeWorld(), project)
    rt = Runtime(config=cfg, identity="svc")
    assert rt.config is cfg and rt.identity == "svc"
    with pytest.raises(dataclasses.FrozenInstanceError):
        rt.identity = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        rt.config = cfg  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        del rt.identity
    with pytest.raises((AttributeError, TypeError)):
        rt.extra = 1  # type: ignore[attr-defined]


def test_the_dataclass_is_declared_frozen() -> None:
    # traces: AC-0.1.5
    params = Runtime.__dataclass_params__  # type: ignore[attr-defined]
    assert params.frozen is True

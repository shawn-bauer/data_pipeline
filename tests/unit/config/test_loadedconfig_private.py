"""AC-0.1.4: LoadedConfig is constructible only via load_config; it is immutable."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from kras.config.types import _ISSUER_KEY, LoadedConfig
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load

pytestmark = pytest.mark.unit


def test_direct_construction_raises() -> None:
    # traces: AC-0.1.4
    with pytest.raises(TypeError, match="load_config"):
        LoadedConfig()
    with pytest.raises(TypeError, match="load_config"):
        LoadedConfig("sha256:x", {}, {}, None)
    with pytest.raises(TypeError, match="load_config"):
        LoadedConfig(version="sha256:x")


def test_private_factory_refuses_without_the_loaders_key() -> None:
    # traces: AC-0.1.4
    with pytest.raises(TypeError, match="load_config"):
        LoadedConfig._issue(object(), version="x")


def test_load_config_is_the_way_in() -> None:
    # traces: AC-0.1.4
    cfg = load(FakeWorld(), REAL_CONFIG)
    assert isinstance(cfg, LoadedConfig)
    assert _ISSUER_KEY is not None


def test_loaded_config_is_immutable() -> None:
    cfg = load(FakeWorld(), REAL_CONFIG)
    with pytest.raises(AttributeError):
        cfg.version = "other"
    with pytest.raises(AttributeError):
        del cfg.version
    with pytest.raises(AttributeError):
        cfg.new_attribute = 1
    with pytest.raises(TypeError):
        cfg.section_versions["access"] = "x"  # type: ignore[index]
    with pytest.raises(TypeError):
        cfg.audit_versions["config:roles"] = "x"  # type: ignore[index]


def test_values_are_read_only_all_the_way_down() -> None:
    cfg = load(FakeWorld(), REAL_CONFIG)
    roles = cfg.get("access.roles")
    assert isinstance(roles, Mapping)
    with pytest.raises(TypeError):
        roles["Intruder"] = {}  # type: ignore[index]
    permissions = cfg.get("access.roles.Reader.permissions")
    assert isinstance(permissions, tuple)
    with pytest.raises(TypeError):
        cfg.get("review")["x"] = 1


def test_get_raises_keyerror_on_unknown_keys() -> None:
    cfg = load(FakeWorld(), REAL_CONFIG)
    for key in ("nope", "access.nope", "access.token_lifespan_minutes.deeper", ""):
        with pytest.raises(KeyError):
            cfg.get(key)

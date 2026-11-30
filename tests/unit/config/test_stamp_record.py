"""AC-11.1.2 / OC-1: one stamping API, tested on a pipeline-run record."""

from __future__ import annotations

import json

import pytest

from kras.config import stamp_record
from kras.config.types import LoadedConfig
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def cfg() -> LoadedConfig:
    return load(FakeWorld(), REAL_CONFIG)


RUN = {"run_id": "run-001", "stage": "parse", "inputs": ["a", "b"], "status": "ok"}


def test_pipeline_run_record_carries_version_sections_and_vcs(
    cfg: LoadedConfig,
) -> None:
    # traces: AC-11.1.2
    stamped = stamp_record(RUN, cfg)
    assert stamped["config_version"] == cfg.version
    assert stamped["config_sections"] == dict(cfg.section_versions)
    assert stamped["config_vcs"] == cfg.vcs.to_record()
    assert {k: stamped[k] for k in RUN} == RUN
    json.dumps(stamped)  # a manifest must be JSON-serialisable


def test_stamp_never_includes_audit_versions(cfg: LoadedConfig) -> None:
    # traces: AC-11.1.2
    text = json.dumps(stamp_record(RUN, cfg))
    assert "audit_versions" not in text
    section_values = set(cfg.section_versions.values()) | {cfg.version}
    internal = {r: v for r, v in cfg.audit_versions.items() if v not in section_values}
    assert "config:access" in internal and "config:budgets" in internal
    for resource, version in internal.items():
        assert version not in text, resource
    assert cfg.key_version("access.roles") not in text


def test_stamp_does_not_mutate_the_input(cfg: LoadedConfig) -> None:
    record = dict(RUN)
    stamp_record(record, cfg)
    assert record == RUN


def test_stamp_refuses_to_overwrite_an_existing_stamp(cfg: LoadedConfig) -> None:
    with pytest.raises(ValueError, match="config_version"):
        stamp_record({**RUN, "config_version": "sha256:old"}, cfg)


def test_stamp_of_empty_record(cfg: LoadedConfig) -> None:
    assert set(stamp_record({}, cfg)) == {
        "config_version",
        "config_sections",
        "config_vcs",
    }

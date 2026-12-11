"""A non-empty ``selection.pilot_compounds`` from a test configuration runs end to end
(WU18 QA M6, owner decision 2026-12-10). The real ``config/selection.toml`` stays empty; the
test edits a copy."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from kras.selection.paths import params_from_config
from kras.selection.run import build_selection
from kras.terminology.termlist import build_term_list
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, edit, load
from tests.support import selection_files as sf

PILOT_TOML = """pilot_compounds = [
  { name = "sotorasib", chembl_id = "CHEMBL9201", kras_mechanism = true },
  { name = "adagrasib", chembl_id = "CHEMBL9202", kras_mechanism = true },
  { name = "trametinib", chembl_id = "CHEMBL9203", kras_mechanism = false },
]"""


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


# traces: AC-10.1.5
def test_the_shipped_pilot_list_is_still_empty() -> None:
    text = (REAL_CONFIG / "selection.toml").read_text(encoding="utf-8")
    assert "\npilot_compounds = []" in text


# traces: AC-10.1.5, AC-10.1.7
def test_a_configured_pilot_list_selects_the_same_as_the_explicit_list(
    world: sf.SelectionWorld, tmp_path: Path
) -> None:
    directory = copy_config(tmp_path / "alt")
    edit(directory, "selection.toml", "pilot_compounds = []", PILOT_TOML)
    cfg = load(FakeWorld(), directory)
    params = params_from_config(cfg, sf.mesh_sets(world))  # read from the configuration
    assert params.flagged_compounds() == ("CHEMBL9201", "CHEMBL9202")
    term_list = build_term_list(world.reader, pilot_compounds=params.pilot_compounds)
    inputs = dataclasses.replace(
        sf.inputs_of(world), cfg=cfg, term_list=term_list, pilot_compounds=None
    )
    configured = build_selection(inputs)
    explicit = sf.build(world)
    assert [e.to_record() for e in configured.entries] == [
        e.to_record() for e in explicit.entries
    ]
    header = configured.header["selection_parameters"]
    assert header == explicit.header["selection_parameters"]
    assert header["pilot_compounds"][0] == {
        "chembl_id": "CHEMBL9201",
        "kras_mechanism": True,
    }
    # the configuration changed, so the recorded configuration version did too
    assert configured.header["config_version"] != explicit.header["config_version"]

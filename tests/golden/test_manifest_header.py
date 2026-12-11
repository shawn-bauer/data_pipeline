"""The manifest header: source snapshot, versions and refusals (AC-10.1.5, AC-10.1.15).

Golden file: ``baselines/manifest_header.json`` (regenerate deliberately with
``KRAS_UPDATE_GOLDEN=1`` and review the diff).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from kras.config.canonical import canonical_bytes
from kras.connectors.pubmed import PubmedSnapshot
from kras.selection.manifest import Manifest, ManifestError, build_manifest
from kras.selection.paths import parse_chembl_extract
from tests.support import selection_files as sf

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "manifest_header.json"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


def build_with(world: sf.SelectionWorld, **changes: Any) -> Manifest:
    outcome, params = sf.run_selection(world)
    kwargs: dict[str, Any] = {
        "cfg": world.cfg,
        "params": params,
        "term_list": world.term_list,
        "snapshot": world.snapshot,
        "chembl": parse_chembl_extract(world.chembl_data),
        "pmc_decisions": world.pmc_decisions,
    }
    kwargs.update(changes)
    return build_manifest(kwargs.pop("outcome", outcome), **kwargs)


# traces: AC-10.1.15
def test_header_records_the_source_snapshot(world: sf.SelectionWorld) -> None:
    h = sf.build(world).header
    src = h["source_snapshot"]
    assert src == {
        "pubmed_baseline_year": 2026,
        "pubmed_baseline_files": 1,
        "pubmed_update_files": 1,
        "pubmed_last_update_file": "pubmed26n0002.xml.gz",
        "pubmed_deletions_applied": True,
        "pubtator_release": "2026-11",
        "chembl_version": "ChEMBL_99",
        "cosmic_version": "not used",  # owner decision 2026-12-05 (OC-3)
        "mesh_year": 2026,
        "pmc_oa_file_list_date": "2026-11-20",
    }
    assert h["control_sample"]["seed"] == 20261210
    # the Path-2 precision sample is seeded too (owner decision 2026-12-11)
    assert h["precision_sample"] == {"seed": 20261211}
    assert h["corpus_size"] == h["control_sample"]["corpus_size"] == 20


# traces: AC-10.1.5
def test_header_records_the_versions_the_selection_used(
    world: sf.SelectionWorld,
) -> None:
    h = sf.build(world).header
    assert h["config_version"] == world.cfg.version
    assert h["config_section_versions"] == {
        "selection": world.cfg.section_versions["selection"],
        "fact_types": world.cfg.section_versions["fact_types"],
    }
    assert h["date_window_start_year"] == 2013
    allowlist = world.cfg.get("selection.license_allowlist")
    assert h["license_allowlist"] == sorted(allowlist)
    assert h["priority_fact_types"] == list(world.cfg.get("fact_types.priority"))
    assert h["term_list_version"] == world.term_list.version
    assert h["terminology_versions"] == dict(world.term_list.vocab_versions)
    pilot = h["selection_parameters"]["pilot_compounds"]
    assert pilot == [
        {"chembl_id": "CHEMBL9201", "kras_mechanism": True},
        {"chembl_id": "CHEMBL9202", "kras_mechanism": True},
        {"chembl_id": "CHEMBL9203", "kras_mechanism": False},
    ]


# traces: AC-10.1.1, AC-10.1.5
def test_a_changed_parameter_changes_the_digest_and_is_refused_for_an_old_outcome(
    world: sf.SelectionWorld,
) -> None:
    """The digest follows the parameters; a manifest cannot record parameters other than the
    ones the paths ran under (QA M5)."""
    run = sf.selection_run(world)
    later = dataclasses.replace(run.params, date_window_start_year=2020)
    assert later.digest != run.params.digest
    with pytest.raises(ManifestError, match="other parameters"):
        build_with(world, params=later)
    # the same parameters, re-run under the changed window, record the new digest
    rerun = dataclasses.replace(
        run.outcome, params_digest=later.digest
    )  # what run_paths would stamp under ``later``
    other = build_manifest(
        rerun,
        cfg=world.cfg,
        params=later,
        term_list=world.term_list,
        snapshot=world.snapshot,
        chembl=run.chembl,
        pmc_decisions=world.pmc_decisions,
    ).header
    assert other["selection_parameters_digest"] == later.digest
    assert other["date_window_start_year"] == 2020


# traces: AC-10.1.5
def test_an_outcome_from_another_term_list_is_refused(world: sf.SelectionWorld) -> None:
    run = sf.selection_run(world)
    stale = dataclasses.replace(run.outcome, term_list_version="not-this-one")
    with pytest.raises(ManifestError, match="another term list"):
        build_with(world, outcome=stale)


# traces: AC-10.1.15
@pytest.mark.parametrize(
    "field",
    ["pubtator_release", "chembl_version", "mesh_year", "pubmed"],
)
def test_a_missing_source_refuses_the_manifest(
    world: sf.SelectionWorld, field: str
) -> None:
    changes: dict[str, Any] = {field: None}
    snap = dataclasses.replace(world.snapshot, **changes)
    with pytest.raises(ManifestError, match="lacks"):
        build_with(world, snapshot=snap)


# traces: AC-10.1.15
def test_the_pmc_date_is_needed_only_with_pmc_decisions(
    world: sf.SelectionWorld,
) -> None:
    snap = dataclasses.replace(world.snapshot, pmc_oa_file_list_date=None)
    with pytest.raises(ManifestError, match="PMC OA file-list date"):
        build_with(world, snapshot=snap)
    assert build_with(world, snapshot=snap, pmc_decisions=[]).header


# traces: AC-10.1.15
def test_deletions_cosmic_and_chembl_release_must_agree(
    world: sf.SelectionWorld,
) -> None:
    snap = world.snapshot
    open_pubmed = PubmedSnapshot(2026, 1, 1, "pubmed26n0002.xml.gz", False)
    with pytest.raises(ManifestError, match="deletions"):
        build_with(world, snapshot=dataclasses.replace(snap, pubmed=open_pubmed))
    with pytest.raises(ManifestError, match="COSMIC"):
        build_with(world, snapshot=dataclasses.replace(snap, cosmic="v99"))
    with pytest.raises(ManifestError, match="ChEMBL_98"):
        build_with(world, snapshot=dataclasses.replace(snap, chembl_version=98))


# traces: AC-10.1.5, AC-10.1.15
def test_header_matches_the_baseline(world: sf.SelectionWorld) -> None:
    header = dict(sf.build(world).header)
    # the config hashes change with any config edit; they are checked against the live config
    # above, so the baseline pins everything else
    for key in ("config_version", "config_section_versions"):
        header.pop(key)
    # the parameter digest is the hash of the recorded parameters (kept out of the baseline,
    # whose parameters it already pins, so the secret scan does not flag a bare hex string)
    digest = header.pop("selection_parameters_digest")
    params_bytes = canonical_bytes(header["selection_parameters"])
    assert digest == hashlib.sha256(params_bytes).hexdigest()
    # a one-item list: the harness diff tool reads a JSON list of objects
    text = json.dumps([header], indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")

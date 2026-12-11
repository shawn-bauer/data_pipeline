"""Only ``kras_mechanism`` compounds select papers, in every path (AC-10.1.7); the pilot list
is configuration read through the owner's reconciliation (AC-10.1.5)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from kras.selection.paths import (
    PATH_CHEMBL,
    PATH_PUBTATOR,
    PATH_TITLE_ABSTRACT,
    Path2Matcher,
    SelectionError,
    SelectionParams,
    check_term_list,
    params_from_config,
    parse_chembl_extract,
    reconcile_pilot_compounds,
    scan_pubtator,
)
from kras.selection.run import run_selection
from kras.terminology.termlist import PilotCompound, build_term_list
from tests.fakes.config_dirs import REAL_CONFIG
from tests.support import selection_files as sf

MEK_FLAGGED = (
    PilotCompound("CHEMBL9201", True),
    PilotCompound("CHEMBL9202", True),
    PilotCompound("CHEMBL9203", True),  # trametinib, flagged: now it selects
)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def flagged_world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"), pilot=MEK_FLAGGED)


# traces: AC-10.1.7
def test_term_list_must_hold_exactly_the_flagged_compounds(
    world: sf.SelectionWorld, flagged_world: sf.SelectionWorld
) -> None:
    params = sf.make_params(world)
    check_term_list(params, world.term_list)  # consistent: no error
    with pytest.raises(SelectionError, match="unexpected"):
        check_term_list(params, flagged_world.term_list)  # trametinib slipped in
    with pytest.raises(SelectionError, match="missing"):
        check_term_list(sf.make_params(flagged_world), world.term_list)
    with pytest.raises(SelectionError):
        Path2Matcher(flagged_world.term_list, params)


# traces: AC-10.1.7
def test_path_2_the_flag_alone_decides_whether_a_compound_selects(
    world: sf.SelectionWorld, flagged_world: sf.SelectionWorld
) -> None:
    unflagged, _ = sf.run_selection(world)
    flagged, _ = sf.run_selection(flagged_world)
    assert sf.MEK not in unflagged.candidates
    assert PATH_TITLE_ABSTRACT in flagged.candidates[sf.MEK].paths


# traces: AC-10.1.7
def test_path_3_the_flag_alone_decides_whether_a_chembl_document_selects(
    world: sf.SelectionWorld, flagged_world: sf.SelectionWorld
) -> None:
    unflagged, _ = sf.run_selection(world)
    flagged, _ = sf.run_selection(flagged_world)
    assert sf.UNFLAGGED_DOC not in unflagged.candidates
    assert flagged.candidates[sf.UNFLAGGED_DOC].paths == {PATH_CHEMBL}
    # a document through a flagged compound is selected either way
    assert PATH_CHEMBL in unflagged.candidates[sf.COMPOUND].paths


# traces: AC-10.1.7
def test_path_1_the_flag_alone_decides_whether_a_chemical_annotation_selects(
    world: sf.SelectionWorld,
) -> None:
    params = sf.make_params(world)
    cancer = params.mesh.cancer_descriptors

    def scan(*rows: str) -> dict[int, bool]:
        found, _ = scan_pubtator(
            [r + "\n" for r in rows],
            kras_genes={},
            cancer_descriptors=cancer,
            params=params,
            term_list=world.term_list,
        )
        return {p: e.selected for p, e in found.items()}

    disease = f"MESH:{sf.NEOPLASMS}"
    # unflagged compound: not even kept
    unflagged = scan(
        "1\tChemical\tMESH:C1\ttrametinib\tPubTator3",
        f"1\tDisease\t{disease}\tcancer\tPubTator3",
    )
    assert unflagged == {}
    assert scan(
        "2\tChemical\tMESH:C2\tSotorasib;AMG 510\tPubTator3",
        f"2\tDisease\t{disease}\tcancer\tPubTator3",
        "3\tChemical\tMESH:C2\tsotorasib\tPubTator3",
    ) == {2: True, 3: False}  # flagged: needs a cancer concept too
    # any flagged name, in any case, as the mention
    assert scan(
        "4\tChemical\tMESH:C2\tamg 510\tPubTator3",
        f"4\tDisease\t{disease}\tcancer\tPubTator3",
    ) == {4: True}


# traces: AC-10.1.7
def test_path_1_refuses_a_term_list_with_an_unflagged_compound(
    world: sf.SelectionWorld, flagged_world: sf.SelectionWorld
) -> None:
    """The name of an unflagged compound (trametinib) cannot reach Path 1: the term list it
    would be read from must hold exactly the flagged compounds of the parameters."""
    params = sf.make_params(world)  # trametinib is not flagged here
    rows = [
        "1\tChemical\tMESH:C1\ttrametinib\tPubTator3\n",
        f"1\tDisease\tMESH:{sf.NEOPLASMS}\tcancer\tPubTator3\n",
    ]
    with pytest.raises(SelectionError, match="unexpected"):
        scan_pubtator(
            rows,
            kras_genes={},
            cancer_descriptors=params.mesh.cancer_descriptors,
            params=params,
            term_list=flagged_world.term_list,
        )


# traces: AC-10.1.7
def test_path_1_through_the_production_run_never_selects_an_unflagged_compound(
    world: sf.SelectionWorld, flagged_world: sf.SelectionWorld
) -> None:
    run = sf.selection_run(world)
    assert sf.MEK not in run.outcome.candidates  # trametinib annotation, no flag
    inputs = sf.inputs_of(world)
    wrong = replace(inputs, term_list=flagged_world.term_list)
    with pytest.raises(SelectionError):
        run_selection(wrong)


# traces: AC-10.1.7
def test_malformed_and_unordered_pubtator_lines(world: sf.SelectionWorld) -> None:
    params = sf.make_params(world)
    found, bad = scan_pubtator(
        ["not a row\n", "\n", "x\tGene\t1\n"],
        kras_genes={},
        cancer_descriptors=frozenset(),
        params=params,
        term_list=world.term_list,
    )
    assert found == {} and bad == 2
    with pytest.raises(SelectionError, match="ascending"):
        scan_pubtator(
            ["9\tGene\t3845\tKRAS\tx\n", "8\tGene\t3845\tKRAS\tx\n"],
            kras_genes={"NCBIGene:3845": 9606},
            cancer_descriptors=frozenset(),
            params=params,
            term_list=world.term_list,
        )


# traces: AC-10.1.5, AC-10.1.7
def test_reconciliation_proposes_changes_against_chembl_and_writes_nothing(
    world: sf.SelectionWorld,
) -> None:
    config_file = REAL_CONFIG / "selection.toml"
    before = config_file.read_bytes()
    current = [*sf.PILOT, PilotCompound("CHEMBL9206", True)]
    result = reconcile_pilot_compounds(
        parse_chembl_extract(world.chembl_data),
        current=current,
        seed_names=["sotorasib", "adagrasib", "NEWCIB", "Not In ChEMBL"],
    )
    # NEWCIB: KRAS mechanism and phase 1 -> proposed; PRECLINIB is phase 0.5 -> not
    added = [(p.chembl_id, p.max_phase) for p in result.additions]
    assert added == [("CHEMBL9204", "1")]
    # a flagged entry ChEMBL does not know is proposed for removal, with the reason
    assert [(p.chembl_id, p.reason) for p in result.removals] == [
        ("CHEMBL9206", "not in the ChEMBL KRAS extract")
    ]
    assert result.kept == ("CHEMBL9201", "CHEMBL9202")
    assert result.unresolved_seed_names == ("Not In ChEMBL",)
    record = result.to_record()
    assert record["release"] == "ChEMBL_99" and len(record["additions"]) == 1
    assert config_file.read_bytes() == before  # the config is never written


# traces: AC-10.1.5
def test_reconciliation_phase_threshold_and_missing_mechanism(
    world: sf.SelectionWorld,
) -> None:
    extract = parse_chembl_extract(world.chembl_data)
    strict = reconcile_pilot_compounds(extract, min_phase=Decimal(4))
    assert {p.chembl_id for p in strict.additions} == {"CHEMBL9201", "CHEMBL9202"}
    # trametinib has no KRAS-target mechanism row: flagged by mistake -> removal
    result = reconcile_pilot_compounds(
        extract, current=[PilotCompound("CHEMBL9203", True)]
    )
    assert result.removals[0].reason == "no mechanism of action on a KRAS target"
    preclinical = [PilotCompound("CHEMBL9205", True)]
    low = reconcile_pilot_compounds(extract, current=preclinical)
    assert "below 1" in low.removals[0].reason


# traces: AC-10.1.5
def test_real_configuration_keeps_the_pilot_list_empty_and_feeds_the_parameters(
    world: sf.SelectionWorld,
) -> None:
    assert tuple(world.cfg.get("selection.pilot_compounds")) == ()
    params = params_from_config(world.cfg, sf.mesh_sets(world))
    assert params.pilot_compounds == () and params.date_window_start_year == 2013
    assert params.flagged_compounds() == ()
    empty = build_term_list(world.reader, pilot_compounds=[])
    check_term_list(params, empty)  # nothing flagged, nothing in the list
    assert PATH_PUBTATOR  # the path names are public constants
    explicit = SelectionParams(
        2015, tuple(sf.PILOT), params.mesh
    )  # the digest follows every parameter
    assert explicit.digest != params.digest
    assert explicit.flagged_compounds() == ("CHEMBL9201", "CHEMBL9202")
    text = Path(REAL_CONFIG / "selection.toml").read_text(encoding="utf-8")
    assert text.count("pilot_compounds = []") == 1

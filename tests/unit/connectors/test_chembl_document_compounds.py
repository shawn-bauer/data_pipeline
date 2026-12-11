"""The ChEMBL extract links each KRAS-target document to its compounds (WU18, owner decision
2026-12-10), as separate ``document_compound`` rows so the existing row shapes are unchanged."""

from __future__ import annotations

import json
from pathlib import Path

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.chembl import EXTRACT_STAGE_VERSION, ChemblConnector
from kras.runner import InMemoryObjectStore, PipelineRunner
from tests.support.source_files import LocalSandbox, StepClock, stage_chembl_db


# traces: AC-10.1.7
def test_the_extract_stage_carries_the_bumped_version(
    raw_dir: Path, store: InMemoryObjectStore, sandbox: LocalSandbox
) -> None:
    conn = ChemblConnector(
        raw_dir=raw_dir,
        store=store,
        sandbox=sandbox,
        clock=StepClock(),
        run_id="run-001",
    )
    assert conn.extract_stage().version == EXTRACT_STAGE_VERSION != "1"


# traces: AC-10.1.7
def test_extract_lists_the_compounds_of_each_kras_document(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_chembl_db(raw_dir)
    conn = ChemblConnector(
        raw_dir=raw_dir,
        store=store,
        sandbox=sandbox,
        clock=StepClock(),
        run_id="run-001",
    )
    item = conn.describe(name, "database").to_item()
    result = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(conn.extract_stage(), [item])
    data = outputs_as_items(store, result)[0].data
    rows = [json.loads(x) for x in data.splitlines()]
    links = [
        (r["document"], r["compound"]) for r in rows if r["type"] == "document_compound"
    ]
    # document 1: two compounds; document 2: one; document 3 is a MEK-target document (no row)
    assert links == [
        ("CHEMBL_D1", "CHEMBL9001"),
        ("CHEMBL_D1", "CHEMBL9002"),
        ("CHEMBL_D2", "CHEMBL9004"),
    ]
    assert rows[-1]["type"] == "summary" and rows[-1]["documents"] == 2

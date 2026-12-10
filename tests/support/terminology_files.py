"""Build ``VocabularyLoad`` objects from the synthetic terminology fixtures through the real
connectors and the in-process sandbox (no Docker, no network): fixtures are put on a fake raw
share, stored in Bronze (``put_if_absent`` into an in-memory store), parsed, and assembled."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from functools import lru_cache
from itertools import count
from pathlib import Path

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.chembl import ChemblConnector
from kras.connectors.mesh import MeshConnector
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from kras.terminology.loader import (
    HgncConnector,
    MondoConnector,
    NcbiGeneConnector,
    OncotreeConnector,
    chembl_concepts_stage,
    load_from_items,
    mesh_concepts_stage,
)
from kras.terminology.model import VocabularyLoad
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load
from tests.support.source_files import LocalSandbox, StepClock, stage_file

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "terminology"
HGNC_V1 = "hgnc_complete_set_2026-10-01.json"
HGNC_V2 = "hgnc_complete_set_2026-11-01.json"
NCBI_INFO = "gene_info_2026-12-01.tsv"
NCBI_ORTHO = "gene_orthologs_2026-12-01.tsv"
MONDO = "mondo_2026-12-01.obo"
# The versions the fixtures load as (HGNC has two: V1 is 2026-10-01, V2 is 2026-11-01).
PINS = {
    "hgnc": "2026-10-01",
    "ncbi_gene": "2026-12-01",
    "mondo": "2026-12-01",
    "mesh": "2026",
    "chembl": "ChEMBL_99",
}


ONCOTREE_FIXTURES = FIXTURES / "oncotree"
ONCOTREE_FILE = "oncotree_tumor_types_2026-11-20.json"
ONCOTREE_MONDO = "mondo_2026-12-05.obo"
# Known answer: the canonical sha256 of the synthetic fixture release. A change to the canonical
# form (or to the fixture) must be deliberate.
ONCOTREE_DIGEST = "468b430e7273df5af243f922caaabe8a404897b61b0d24f32ebd0a9d76bafded"  # pragma: allowlist secret
# The pins of the OncoTree cross-reference fixtures (WU23); ``PINS`` is unchanged.
ONCOTREE_PINS = {"mondo": "2026-12-05", "oncotree": "2026-11-20"}


@lru_cache(maxsize=1)
def real_config() -> LoadedConfig:
    return load(FakeWorld(), REAL_CONFIG)


def _stage_fixture(raw_dir: Path, source: str, folder: str, name: str) -> None:
    stage_file(raw_dir, source, name, (FIXTURES / folder / name).read_bytes())


def stage_chembl_terms(raw_dir: Path) -> str:
    """Build the ChEMBL-shaped SQLite database of the terminology fixture on the share."""
    target = raw_dir / "chembl"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "chembl_99.db"
    con = sqlite3.connect(path)
    try:
        con.executescript(
            (FIXTURES / "chembl" / "chembl_terms.sql").read_text(encoding="utf-8")
        )
        con.commit()
    finally:
        con.close()
    return path.name


def build_loads(
    raw_dir: Path,
    *,
    hgnc_files: Sequence[str] = (HGNC_V1,),
) -> tuple[list[VocabularyLoad], InMemoryObjectStore]:
    """Every vocabulary of the fixture set, one ``VocabularyLoad`` per vocabulary and version
    (one HGNC load per name in ``hgnc_files``). Also returns the Bronze store."""
    store = InMemoryObjectStore()
    sandbox = LocalSandbox(store)
    runs = count(1)
    cfg = real_config()

    def run(stage: Stage, items: list[Item]) -> list[Item]:
        runner = PipelineRunner(
            store,
            cfg,
            clock=StepClock(),
            new_run_id=lambda: f"run-term-{next(runs):03d}",
        )
        result = runner.run_stage(stage, items)
        assert result.count("failed") == 0, result.manifest
        return outputs_as_items(store, result)

    kw = {
        "raw_dir": raw_dir,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-term",
        "sandbox": sandbox,
    }
    loads: list[VocabularyLoad] = []

    hgnc = HgncConnector(**kw)  # type: ignore[arg-type]
    for name in hgnc_files:
        _stage_fixture(raw_dir, "hgnc", "hgnc", name)
        item = hgnc.describe(name, "complete_set").to_item()
        run(hgnc.bronze_stage(), [item])
        loads.append(load_from_items(store, "hgnc", run(hgnc.concepts_stage(), [item])))

    ncbi = NcbiGeneConnector(**kw)  # type: ignore[arg-type]
    for name in (NCBI_INFO, NCBI_ORTHO):
        _stage_fixture(raw_dir, "ncbi_gene", "ncbi_gene", name)
    info = ncbi.describe(NCBI_INFO, "gene_info").to_item()
    ortho = ncbi.describe(NCBI_ORTHO, "gene_orthologs").to_item()
    run(ncbi.bronze_stage(), [info, ortho])
    parsed = run(ncbi.gene_info_stage(), [info]) + run(ncbi.orthologs_stage(), [ortho])
    loads.append(load_from_items(store, "ncbi_gene", parsed))

    mondo = MondoConnector(**kw)  # type: ignore[arg-type]
    _stage_fixture(raw_dir, "mondo", "mondo", MONDO)
    item = mondo.describe(MONDO, "ontology").to_item()
    run(mondo.bronze_stage(), [item])
    loads.append(load_from_items(store, "mondo", run(mondo.concepts_stage(), [item])))

    mesh = MeshConnector(**kw)  # type: ignore[arg-type]
    _stage_fixture(raw_dir, "mesh", "mesh", "desc2026.xml")
    item = mesh.describe("desc2026.xml", "descriptors").to_item()
    run(mesh.bronze_stage(), [item])
    loads.append(load_from_items(store, "mesh", run(mesh_concepts_stage(mesh), [item])))

    chembl = ChemblConnector(**kw)  # type: ignore[arg-type]
    item = chembl.describe(stage_chembl_terms(raw_dir), "database").to_item()
    run(chembl.bronze_stage(), [item])
    loads.append(
        load_from_items(store, "chembl", run(chembl_concepts_stage(chembl), [item]))
    )
    return loads, store


def build_oncotree_loads(
    raw_dir: Path,
) -> tuple[list[VocabularyLoad], InMemoryObjectStore]:
    """The OncoTree release and the MONDO release of the WU23 fixtures (pins:
    ``ONCOTREE_PINS``), loaded through the real connectors, Bronze and the in-process
    sandbox. Returns ``[oncotree, mondo]`` loads and the Bronze store."""
    store = InMemoryObjectStore()
    runs = count(1)
    cfg = real_config()

    def run(stage: Stage, items: list[Item]) -> list[Item]:
        runner = PipelineRunner(
            store,
            cfg,
            clock=StepClock(),
            new_run_id=lambda: f"run-onc-{next(runs):03d}",
        )
        result = runner.run_stage(stage, items)
        assert result.count("failed") == 0, result.manifest
        return outputs_as_items(store, result)

    kw = {
        "raw_dir": raw_dir,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-onc",
        "sandbox": LocalSandbox(store),
    }
    stage_file(
        raw_dir,
        "oncotree",
        ONCOTREE_FILE,
        (ONCOTREE_FIXTURES / ONCOTREE_FILE).read_bytes(),
    )
    onc = OncotreeConnector(**kw)  # type: ignore[arg-type]
    item = onc.describe(ONCOTREE_FILE, "tumor_types").to_item()
    run(onc.bronze_stage(), [item])
    loads = [load_from_items(store, "oncotree", run(onc.concepts_stage(), [item]))]
    stage_file(
        raw_dir,
        "mondo",
        ONCOTREE_MONDO,
        (ONCOTREE_FIXTURES / ONCOTREE_MONDO).read_bytes(),
    )
    mondo = MondoConnector(**kw)  # type: ignore[arg-type]
    item = mondo.describe(ONCOTREE_MONDO, "ontology").to_item()
    run(mondo.bronze_stage(), [item])
    loads.append(load_from_items(store, "mondo", run(mondo.concepts_stage(), [item])))
    return loads, store

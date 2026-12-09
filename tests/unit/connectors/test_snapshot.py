"""Source snapshot metadata for the manifest header (AC-10.1.15) from the fetch records."""

from __future__ import annotations

from itertools import count
from pathlib import Path
from typing import Any

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.chembl import ChemblConnector
from kras.connectors.mesh import MeshConnector
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pubmed import PubmedConnector, SnapshotError
from kras.connectors.pubtator import PubtatorConnector
from kras.connectors.snapshot import collect_snapshot
from kras.runner import InMemoryObjectStore, PipelineRunner
from tests.support.source_files import (
    StepClock,
    stage_chembl_db,
    stage_file,
    stage_mesh,
    stage_pmc_list,
    stage_pubmed,
    stage_pubtator,
)

KW: dict[str, Any] = {"clock": StepClock(), "run_id": "run-001"}
RUN_NUMBERS = count(1)


def bronze(store: InMemoryObjectStore, cfg: LoadedConfig, conn, items: list) -> None:  # type: ignore[no-untyped-def,type-arg]
    PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: f"run-{next(RUN_NUMBERS)}"
    ).run_stage(conn.bronze_stage(), [i.to_item() for i in items])


def load_everything(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> list[str]:
    pubmed_names = stage_pubmed(raw_dir)
    pm = PubmedConnector(raw_dir=raw_dir, store=store, **KW)
    bronze(
        store,
        cfg,
        pm,
        [
            pm.describe(n, "baseline" if n < "pubmed26n0003" else "update")
            for n in pubmed_names
        ],
    )
    pt = PubtatorConnector(raw_dir=raw_dir, store=store, **KW)
    bronze(
        store,
        cfg,
        pt,
        [pt.describe(stage_pubtator(raw_dir), "bulk", release="2026-11")],
    )
    ms = MeshConnector(raw_dir=raw_dir, store=store, **KW)
    bronze(store, cfg, ms, [ms.describe(stage_mesh(raw_dir), "descriptors")])
    pmc = PmcOaConnector(raw_dir=raw_dir, store=store, **KW)
    bronze(
        store,
        cfg,
        pmc,
        [pmc.describe(stage_pmc_list(raw_dir), "file-list", release="2026-12-01")],
    )
    ch = ChemblConnector(raw_dir=raw_dir, store=store, **KW)
    bronze(store, cfg, ch, [ch.describe(stage_chembl_db(raw_dir), "database")])
    return pubmed_names


# traces: AC-10.1.15
def test_the_header_carries_every_source_version_and_records_cosmic_as_not_used(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    names = load_everything(raw_dir, store, cfg)
    snap = collect_snapshot(store, parsed_pubmed=names)
    assert snap.to_header() == {
        "pubmed_baseline_year": 2026,
        "pubmed_baseline_files": 2,
        "pubmed_update_files": 1,
        "pubmed_last_update_file": "pubmed26n0003.xml.gz",
        "pubmed_deletions_applied": True,
        "pubtator_release": "2026-11",
        "chembl_version": "ChEMBL_99",
        "cosmic_version": "not used",
        "mesh_year": 2026,
        "pmc_oa_file_list_date": "2026-12-01",
    }


# traces: AC-10.1.15
def test_same_files_give_the_same_header(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    names = load_everything(raw_dir, store, cfg)
    assert (
        collect_snapshot(store, parsed_pubmed=names).to_header()
        == collect_snapshot(store, parsed_pubmed=list(reversed(names))).to_header()
    )


# traces: AC-10.1.15
def test_sources_that_were_not_fetched_are_none_not_guessed(
    store: InMemoryObjectStore,
) -> None:
    header = collect_snapshot(store, parsed_pubmed=[]).to_header()
    assert (
        header["pubmed_baseline_year"] is None
        and header["pubmed_deletions_applied"] is False
    )
    assert header["pubtator_release"] is None and header["chembl_version"] is None
    assert header["mesh_year"] is None and header["pmc_oa_file_list_date"] is None
    assert header["cosmic_version"] == "not used"


# traces: AC-10.1.15
def test_pubmed_files_that_were_not_parsed_block_the_snapshot(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    names = load_everything(raw_dir, store, cfg)
    with pytest.raises(SnapshotError, match="deletions not applied"):
        collect_snapshot(store, parsed_pubmed=names[:-1])


# traces: AC-10.1.15
@pytest.mark.parametrize(
    ("source", "name", "kind", "release", "message"),
    [
        ("mesh", "desc2025.xml", "descriptors", None, "MeSH years differ"),
        ("pubtator", "other.tsv.gz", "bulk", "2026-12", "PubTator releases differ"),
        ("pmc_oa", "oa_other.csv", "file-list", "2026-11-01", "file-list dates differ"),
        ("chembl", "chembl_98.db", "database", None, "ChEMBL versions differ"),
    ],
)
def test_files_of_one_source_that_disagree_are_an_error(
    source: str,
    name: str,
    kind: str,
    release: str | None,
    message: str,
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
) -> None:
    names = load_everything(raw_dir, store, cfg)
    stage_file(raw_dir, source, name, b"x")
    conn = {
        "mesh": MeshConnector,
        "pubtator": PubtatorConnector,
        "pmc_oa": PmcOaConnector,
        "chembl": ChemblConnector,
    }[source](raw_dir=raw_dir, store=store, **KW)
    bronze(store, cfg, conn, [conn.describe(name, kind, release=release)])
    with pytest.raises(SnapshotError, match=message):
        collect_snapshot(store, parsed_pubmed=names)

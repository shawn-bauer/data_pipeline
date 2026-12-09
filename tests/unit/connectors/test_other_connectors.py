"""PubTator, PMC OA, ChEMBL and MeSH connectors, on small synthetic fixtures."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import ParserQuarantined, outputs_as_items
from kras.connectors.chembl import ChemblConnector
from kras.connectors.license_gate import LicenseGate
from kras.connectors.mesh import MeshConnector
from kras.connectors.pmc_oa import PmcOaConnector, decision_rows
from kras.connectors.pubtator import PubtatorConnector
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, RunResult, Stage
from tests.support.source_files import (
    LocalSandbox,
    StepClock,
    make_package,
    stage_chembl_db,
    stage_file,
    stage_mesh,
    stage_pmc_list,
    stage_pubtator,
)

KW: dict[str, Any] = {"clock": StepClock(), "run_id": "run-001"}


def run(
    store: InMemoryObjectStore, cfg: LoadedConfig, stage: Stage, items: list[Item]
) -> RunResult:
    return PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(stage, items)


def lines(data: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in data.splitlines()]


# --- PubTator ----------------------------------------------------------------------------------


# traces: AC-10.1.15
def test_pubtator_needs_a_release_and_records_it(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig
) -> None:
    name = stage_pubtator(raw_dir)
    conn = PubtatorConnector(raw_dir=raw_dir, store=store, **KW)
    with pytest.raises(ValueError, match="release"):
        conn.describe(name, "bulk")
    with pytest.raises(ValueError, match="release"):
        conn.describe(name, "bulk", release="has space")
    f = conn.describe(name, "bulk", release="2026-11")
    result = run(store, cfg, conn.bronze_stage(), [f.to_item()])
    record = json.loads(store.objects[result.outcomes[0].output_key or ""])
    assert record["identifiers"] == {"pubtator_release": "2026-11"}
    assert record["release"] == "2026-11" and record["license_tag"] == "public"
    assert record["storage"] == "object"  # the fixture is small


# --- MeSH --------------------------------------------------------------------------------------


# traces: AC-10.1.15
def test_mesh_year_comes_from_the_name_and_descriptors_parse(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_mesh(raw_dir)
    conn = MeshConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    f = conn.describe(name, "descriptors")
    bronze = run(store, cfg, conn.bronze_stage(), [f.to_item()])
    assert json.loads(store.objects[bronze.outcomes[0].output_key or ""])[
        "identifiers"
    ] == {"mesh_year": 2026}
    parsed = run(store, cfg, conn.parse_descriptors_stage(), [f.to_item()])
    rows = lines(outputs_as_items(store, parsed)[0].data)
    assert rows[:3] == [
        {
            "type": "descriptor",
            "ui": "D000001",
            "name": "Calcimycin",
            "tree_numbers": ["D03.633.100.221.173"],
        },
        {
            "type": "descriptor",
            "ui": "D002289",
            "name": "Carcinoma, Non-Small-Cell Lung",
            "tree_numbers": ["C04.557.470.200.025.390", "C08.381.540.140"],
        },
        {
            "type": "descriptor",
            "ui": "D009369",
            "name": "Neoplasms",
            "tree_numbers": ["C04"],
        },
    ]
    assert rows[3] == {
        "type": "summary",
        "root": "DescriptorRecordSet",
        "descriptors": 3,
    }


# traces: AC-10.1.15
@pytest.mark.parametrize("bad", ["mesh2026.xml", "desc26.xml", "desc2026.csv"])
def test_mesh_refuses_names_that_are_not_descriptor_files(
    bad: str, raw_dir: Path, store: InMemoryObjectStore
) -> None:
    stage_file(raw_dir, "mesh", bad, b"<x/>")
    with pytest.raises(ValueError, match="MeSH descriptor file name"):
        MeshConnector(raw_dir=raw_dir, store=store, **KW).describe(bad, "descriptors")


# traces: AC-2.5.1
def test_a_mesh_file_with_the_wrong_root_is_quarantined(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    stage_file(raw_dir, "mesh", "desc2026.xml", b"<?xml version='1.0'?><Other/>")
    conn = MeshConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    item = conn.describe("desc2026.xml", "descriptors").to_item()
    result = run(store, cfg, conn.parse_descriptors_stage(), [item])
    assert result.outcomes[0].status == "failed"
    assert any(k.startswith("quarantine/") for k in store.objects)


# --- PMC OA ------------------------------------------------------------------------------------


def test_pmc_file_list_parses_and_counts_malformed_rows(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_pmc_list(raw_dir)
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    f = conn.describe(name, "file-list", release="2026-12-01")
    parsed = outputs_as_items(
        store, run(store, cfg, conn.parse_list_stage(), [f.to_item()])
    )
    rows = lines(parsed[0].data)
    articles = [r for r in rows if r["type"] == "pmc_article"]
    assert len(articles) == 8
    assert rows[-1] == {"type": "summary", "rows": 9, "malformed": 1}
    first = articles[0]
    assert first == {
        "type": "pmc_article",
        "pmcid": "PMC9000001",
        "pmid": 100001,
        "license_raw": "CC BY-NC",
        "last_updated": "2026-11-20 10:00:00",
        "file": "oa_package/00/01/PMC9000001.tar.gz",
        "retracted": False,
    }
    no_pmid = next(r for r in articles if r["pmcid"] == "PMC9000004")
    assert no_pmid["pmid"] is None
    assert (
        next(r for r in articles if r["pmcid"] == "PMC9000006")["license_raw"] is None
    )
    assert next(r for r in articles if r["pmcid"] == "PMC9000005")["retracted"] is True


# traces: AC-10.1.4
def test_pmc_full_text_decisions_follow_the_license_string_and_the_default_allowlist(
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
    gate: LicenseGate,
) -> None:
    name = stage_pmc_list(raw_dir)
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    f = conn.describe(name, "file-list", release="2026-12-01")
    parsed = outputs_as_items(
        store, run(store, cfg, conn.parse_list_stage(), [f.to_item()])
    )[0]
    decisions = {r["pmcid"]: r for r in lines(decision_rows(gate, parsed.data))}
    allowed = {k: bool(v["allowed"]) for k, v in decisions.items()}
    assert allowed == {
        "PMC9000001": True,  # CC BY-NC
        "PMC9000002": False,  # CC BY-NC-ND
        "PMC9000003": False,  # NO-CC CODE
        "PMC9000004": True,  # CC0
        "PMC9000005": True,  # cc-by
        "PMC9000006": False,  # missing
        "PMC9000007": True,  # CC BY-SA 4.0
        "PMC9000008": False,  # unrecognised
    }
    assert decisions["PMC9000006"]["reason"].startswith("license is missing")
    assert decisions["PMC9000008"]["license_class"] == "UNKNOWN"
    assert (
        decisions["PMC9000004"]["doc_id"] == "PMC:PMC9000004#fulltext"
    )  # no PMID: PMC id
    assert decisions["PMC9000001"]["doc_id"] == "PMID:100001#fulltext"


# traces: AC-10.1.15
def test_pmc_file_list_needs_a_date_and_a_csv_name(
    raw_dir: Path, store: InMemoryObjectStore
) -> None:
    name = stage_pmc_list(raw_dir)
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, **KW)
    with pytest.raises(ValueError, match="list date"):
        conn.describe(name, "file-list")
    with pytest.raises(ValueError, match="list date"):
        conn.describe(name, "file-list", release="December")
    stage_file(raw_dir, "pmc_oa", "list.txt", b"x")
    with pytest.raises(ValueError, match="file list name"):
        conn.describe("list.txt", "file-list", release="2026-12-01")


def test_a_list_missing_required_columns_is_quarantined_as_a_parser_error(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    stage_file(raw_dir, "pmc_oa", "oa_bad.csv", b"File,Foo\nx,y\n")
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    item = conn.describe("oa_bad.csv", "file-list", release="2026-12-01").to_item()
    result = run(store, cfg, conn.parse_list_stage(), [item])
    assert result.outcomes[0].status == "failed"
    rec = next(
        json.loads(v) for k, v in store.objects.items() if k.startswith("quarantine/")
    )
    assert rec["reason"] == "PARSER_ERROR" and "lacks required column" in rec["message"]


# traces: AC-2.5.3
def test_a_package_is_stored_as_received_and_listed_through_the_bounded_wrappers(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = make_package(raw_dir)
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    f = conn.describe(name, "package")
    assert f.kind == "package"
    bronze = run(store, cfg, conn.bronze_stage(), [f.to_item()])
    record = json.loads(store.objects[bronze.outcomes[0].output_key or ""])
    assert record["identifiers"] == {"pmcid": "PMC9000001"}
    assert (
        store.objects[record["bronze_key"]] == (raw_dir / "pmc_oa" / name).read_bytes()
    )
    listing = outputs_as_items(
        store, run(store, cfg, conn.list_packages_stage(), [f.to_item()])
    )
    rows = lines(listing[0].data)
    assert [r["name"] for r in rows if r["type"] == "member"] == [
        "PMC9000001/PMC9000001.nxml",
        "PMC9000001/fig1.txt",
    ]
    assert all(len(str(r["sha256"])) == 64 for r in rows if r["type"] == "member")
    assert rows[-1] == {"type": "summary", "members": 2}


def test_stage_for_lists_does_not_take_packages(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = make_package(raw_dir)
    conn = PmcOaConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    item = conn.describe(name, "package").to_item()
    assert (
        run(store, cfg, conn.parse_list_stage(), [item]).outcomes[0].status == "failed"
    )
    with pytest.raises(ValueError, match="PMC package name"):
        stage_file(raw_dir, "pmc_oa", "weird.tar.gz", b"x")
        conn.describe("weird.tar.gz", "package")


# --- ChEMBL ------------------------------------------------------------------------------------


# traces: AC-10.1.15
def test_chembl_extract_reads_kras_compounds_mechanisms_and_documents(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_chembl_db(raw_dir)
    conn = ChemblConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    f = conn.describe(name, "database")
    out = outputs_as_items(store, run(store, cfg, conn.extract_stage(), [f.to_item()]))[
        0
    ]
    rows = lines(out.data)
    assert rows[0] == {"type": "release", "version": "ChEMBL_99"}
    compounds = {r["chembl_id"]: r for r in rows if r["type"] == "compound"}
    # KRAS targets are the human and the mouse one; the MEK compound (target 2) is not selected
    assert sorted(compounds) == ["CHEMBL9001", "CHEMBL9002", "CHEMBL9004"]
    syn = compounds["CHEMBL9001"]
    assert syn == {
        "type": "compound",
        "chembl_id": "CHEMBL9001",
        "name": "SYNTHOCIB",
        "max_phase": "4",
        "mechanisms": [
            {"action_type": "INHIBITOR", "mechanism": "GTPase KRas inhibitor"}
        ],
        "kras_activities": 2,
    }
    assert (
        compounds["CHEMBL9002"]["name"] is None
        and compounds["CHEMBL9002"]["mechanisms"] == []
    )
    assert compounds["CHEMBL9004"]["max_phase"] == "0.5"
    docs = [r for r in rows if r["type"] == "document"]
    assert docs == [
        {
            "type": "document",
            "chembl_id": "CHEMBL_D1",
            "doi": "10.0000/fixture.100001",
            "pmid": 100001,
            "year": 2021,
        },
        {
            "type": "document",
            "chembl_id": "CHEMBL_D2",
            "doi": None,
            "pmid": 100005,
            "year": 2015,
        },
    ]
    assert rows[-1] == {
        "type": "summary",
        "kras_targets": 2,
        "compounds": 3,
        "documents": 2,
    }


# traces: AC-10.1.15
def test_chembl_database_is_opened_read_only_and_never_modified(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    name = stage_chembl_db(raw_dir)
    path = raw_dir / "chembl" / name
    before = path.read_bytes()
    conn = ChemblConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    run(store, cfg, conn.extract_stage(), [conn.describe(name, "database").to_item()])
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == [
        name
    ]  # no journal or wal left


# traces: AC-10.1.15
def test_chembl_names_give_the_version_and_other_names_are_refused(
    raw_dir: Path, store: InMemoryObjectStore
) -> None:
    stage_file(raw_dir, "chembl", "chembl_35_sqlite.tar.gz", b"not really a tarball")
    stage_file(raw_dir, "chembl", "dump.tar.gz", b"x")
    conn = ChemblConnector(raw_dir=raw_dir, store=store, **KW)
    f = conn.describe("chembl_35_sqlite.tar.gz", "dump")
    assert conn.identifiers(f) == {"chembl_version": 35}
    with pytest.raises(ValueError, match="not a ChEMBL dump name"):
        conn.describe("dump.tar.gz", "dump")
    assert conn.license_tag == "CC-BY-SA"


# traces: AC-2.5.1
def test_chembl_extract_refuses_an_archive_or_a_database_without_a_version(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    path = stage_file(raw_dir, "chembl", "chembl_40.db", b"")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE version (name TEXT)")
    con.commit()
    con.close()
    conn = ChemblConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    result = run(
        store,
        cfg,
        conn.extract_stage(),
        [conn.describe("chembl_40.db", "database").to_item()],
    )
    assert result.outcomes[0].status == "failed"
    rec = next(
        json.loads(v) for k, v in store.objects.items() if k.startswith("quarantine/")
    )
    assert "no version row" in rec["message"]


# --- shared parse behaviour -----------------------------------------------------------------------


# traces: AC-2.5.2
def test_quarantine_is_reported_as_an_item_failure_with_the_reason(
    raw_dir: Path, store: InMemoryObjectStore, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    stage_file(raw_dir, "mesh", "desc2026.xml", b'<!DOCTYPE a [<!ENTITY e "x">]><a/>')
    conn = MeshConnector(raw_dir=raw_dir, store=store, sandbox=sandbox, **KW)
    result = run(
        store,
        cfg,
        conn.parse_descriptors_stage(),
        [conn.describe("desc2026.xml", "descriptors").to_item()],
    )
    letter = json.loads(store.objects[result.outcomes[0].deadletter_key or ""])
    assert letter["error_class"] == ParserQuarantined.__name__
    assert "XML_DTD_REFUSED" in letter["message"]

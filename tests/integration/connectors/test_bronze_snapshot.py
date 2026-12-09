"""Bronze snapshot over the fixture files with the REAL parser sandbox (Docker container, no
network, read-only root), end to end through the runner stages (AC-10.1.4, AC-10.1.13,
AC-10.1.15, AC-2.5.1, AC-2.5.3). No network: the files are the synthetic ones in
``tests/fixtures/sources``."""

from __future__ import annotations

import gzip
import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.chembl import ChemblConnector
from kras.connectors.license_gate import LicenseGate
from kras.connectors.mesh import MeshConnector
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pubmed import (
    PubmedConnector,
    apply_deletions,
    parsed_file_from_item,
    resolve_citations,
    write_deletions,
)
from kras.connectors.pubtator import PubtatorConnector
from kras.connectors.snapshot import collect_snapshot
from kras.runner import InMemoryObjectStore, PipelineRunner, Stage
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load
from tests.integration.sandbox.conftest import SandboxFactory
from tests.support.source_files import (
    LocalSandbox,
    StepClock,
    make_package,
    stage_chembl_db,
    stage_file,
    stage_mesh,
    stage_pmc_list,
    stage_pubmed,
    stage_pubtator,
)

pytestmark = pytest.mark.integration


class Pipeline:
    def __init__(self, store: InMemoryObjectStore, cfg: LoadedConfig) -> None:
        self.store = store
        self.cfg = cfg
        self._n = 0

    def run(self, stage: Stage, items: list[Any]) -> Any:
        self._n += 1
        run_id = f"run-it-{self._n:02d}"
        runner = PipelineRunner(
            self.store, self.cfg, clock=StepClock(), new_run_id=lambda: run_id
        )
        return runner.run_stage(
            stage, [i.to_item() if hasattr(i, "to_item") else i for i in items]
        )


def kw(raw: Path, store: InMemoryObjectStore, sandbox: Any) -> dict[str, Any]:
    # run_id is the run id the quarantine records are filed under; the runs below use
    # run-it-NN, so the connectors get the same prefix per stage via a fixed id here.
    return {
        "raw_dir": raw,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-it-01",
        "sandbox": sandbox,
    }


# traces: AC-10.1.15
def test_snapshot_over_fixture_files_through_the_real_sandbox(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sandbox, qstore = make_sandbox(id_prefix="snap-")
    store = qstore  # one store for quarantine records, Bronze and outputs
    cfg = load(FakeWorld(), REAL_CONFIG)
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    raw = tmp_path / "raw"
    raw.mkdir()
    pipe = Pipeline(store, cfg)
    local = LocalSandbox(InMemoryObjectStore())

    # --- PubMed: Bronze, parse in the container, deletions, decisions ---------------------
    names = stage_pubmed(raw)
    pm = PubmedConnector(**kw(raw, store, sandbox))
    files = [
        pm.describe(n, "baseline" if n < "pubmed26n0003" else "update") for n in names
    ]
    pipe.run(pm.bronze_stage(), files)
    parsed_run = pipe.run(pm.parse_files_stage(), files)
    assert parsed_run.count("processed") == 3, parsed_run.outcomes
    parsed = outputs_as_items(store, parsed_run)

    # the container produced exactly what the in-process guest produces
    for item, f in zip(parsed, files, strict=True):
        direct = local.run(
            "kras.connectors.pubmed:parse_pubmed_file",
            raw / "pubmed" / f.name,
            item_id=f.item_id,
            run_id="r",
            stage="parse-pubmed",
        )
        assert item.data == direct.output

    resolved = resolve_citations(parsed_file_from_item(i) for i in parsed)
    assert sorted(resolved.deleted) == [100006, 999999]
    deletions_key = write_deletions(store, "run-it-del", resolved)
    assert json.loads(store.objects[deletions_key])["deletions_recorded"] == 2
    decided = outputs_as_items(store, pipe.run(pm.decisions_stage(gate, cfg), parsed))
    rows = apply_deletions(
        [json.loads(line) for d in decided for line in d.data.splitlines()], resolved
    )
    by_id = {r["doc_id"]: r for r in rows}
    assert by_id["PMID:100006#abstract"]["allowed"] is False
    assert by_id["PMID:100002#abstract"]["file"] == "pubmed26n0003.xml.gz"

    # --- the other sources ----------------------------------------------------------------
    pt = PubtatorConnector(**kw(raw, store, sandbox))
    pipe.run(
        pt.bronze_stage(), [pt.describe(stage_pubtator(raw), "bulk", release="2026-11")]
    )
    ms = MeshConnector(**kw(raw, store, sandbox))
    mesh_file = ms.describe(stage_mesh(raw), "descriptors")
    pipe.run(ms.bronze_stage(), [mesh_file])
    mesh_run = pipe.run(ms.parse_descriptors_stage(), [mesh_file])
    assert mesh_run.count("processed") == 1, mesh_run.outcomes
    pmc = PmcOaConnector(**kw(raw, store, sandbox))
    pmc_list = pmc.describe(stage_pmc_list(raw), "file-list", release="2026-12-01")
    pipe.run(pmc.bronze_stage(), [pmc_list])
    pmc_run = pipe.run(pmc.parse_list_stage(), [pmc_list])
    assert pmc_run.count("processed") == 1, pmc_run.outcomes
    pkg = pmc.describe(make_package(raw), "package")
    pipe.run(pmc.bronze_stage(), [pkg])
    pkg_run = pipe.run(pmc.list_packages_stage(), [pkg])
    assert pkg_run.count("processed") == 1, pkg_run.outcomes
    ch = ChemblConnector(**kw(raw, store, sandbox))
    db = ch.describe(stage_chembl_db(raw), "database")
    pipe.run(ch.bronze_stage(), [db])
    chembl_run = pipe.run(ch.extract_stage(), [db])
    assert chembl_run.count("processed") == 1, chembl_run.outcomes
    extract = outputs_as_items(store, chembl_run)[0].data.decode()
    assert '"version":"ChEMBL_99"' in extract and "CHEMBL9001" in extract

    # --- the manifest header ----------------------------------------------------------------
    header = collect_snapshot(store, parsed_pubmed=names).to_header()
    assert header == {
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
    # nothing was quarantined by the well-formed fixtures
    assert [k for k in store.objects if k.startswith("quarantine/")] == []


# traces: AC-2.5.1
def test_an_unlisted_doctype_is_quarantined_by_the_real_sandbox(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sandbox, store = make_sandbox(id_prefix="dtd-")
    cfg = load(FakeWorld(), REAL_CONFIG)
    raw = tmp_path / "raw"
    raw.mkdir()
    text = Path("tests/fixtures/sources/pubmed/pubmed26n0001.xml").read_text(
        encoding="utf-8"
    )
    stage_file(
        raw, "pubmed", "pubmed26n0001.xml.gz",
        gzip.compress(text.replace("pubmed_260101.dtd", "pubmed_999999.dtd").encode(), mtime=0),
    )  # fmt: skip
    pm = PubmedConnector(**kw(raw, store, sandbox))
    item = pm.describe("pubmed26n0001.xml.gz", "baseline")
    result = Pipeline(store, cfg).run(pm.parse_files_stage(), [item])
    assert result.count("failed") == 1
    quarantine = [k for k in store.objects if k.startswith("quarantine/")]
    assert len(quarantine) == 1
    assert json.loads(store.objects[quarantine[0]])["reason"] == "XML_DTD_REFUSED"


# traces: AC-2.5.3
def test_a_gzip_bomb_nested_in_a_package_is_quarantined_by_the_real_sandbox(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sandbox, store = make_sandbox(id_prefix="bomb-")
    cfg = load(FakeWorld(), REAL_CONFIG)
    raw = tmp_path / "raw"
    raw.mkdir()
    inner = gzip.compress(
        bytes(40 * 1024 * 1024), compresslevel=9, mtime=0
    )  # 40 MiB of zeros
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("PMC9000001/data.csv.gz")
        info.size = len(inner)
        tar.addfile(info, io.BytesIO(inner))
    stage_file(
        raw, "pmc_oa", "PMC9000001.tar.gz", gzip.compress(buf.getvalue(), mtime=0)
    )
    pmc = PmcOaConnector(**kw(raw, store, sandbox))
    item = pmc.describe("PMC9000001.tar.gz", "package")
    result = Pipeline(store, cfg).run(pmc.list_packages_stage(), [item])
    assert result.count("failed") == 1
    (key,) = [k for k in store.objects if k.startswith("quarantine/")]
    assert json.loads(store.objects[key])["reason"] == "DECOMPRESSION_LIMIT"

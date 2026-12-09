"""Golden import decisions (AC-10.1.4, AC-10.1.13, AC-10.1.15).

A fixed run over the synthetic fixtures in ``tests/fixtures/sources`` produces one decision per
document (or part of a work): PubMed baseline and update files with a DeleteCitation, and a PMC
OA file list. The baseline is ``baselines/import_decisions.json``: a JSON list of flat objects,
one per decision, sorted by ``doc_id``, so the harness diff tool can read it row by row.

Row fields: ``doc_id`` (``PMID:<n>#abstract``, ``PMID:<n>#fulltext`` or
``PMC:<pmcid>#fulltext``), ``work_id``, ``source``, ``part`` (``abstract`` or ``fulltext``),
``license_raw`` (the string as the source gave it; ``null`` for the abstract class, which the
connector assigns), ``license_class`` (normalised), ``allowed`` (against the REAL
``config/selection.toml`` allowlist), ``reason``, and ``record_ref`` (PubMed: the file and
version the decision was made from, or the file that deleted the record; PMC: the PMCID).

Regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1 uv run pytest tests/golden/test_import_decisions.py``
and review the diff.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.license_gate import LicenseGate
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pubmed import (
    PubmedConnector,
    apply_deletions,
    parsed_file_from_item,
    resolve_citations,
)
from kras.runner import InMemoryObjectStore, PipelineRunner
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load
from tests.support.source_files import (
    LocalSandbox,
    StepClock,
    stage_pmc_list,
    stage_pubmed,
)

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "import_decisions.json"


def decision_table(tmp_path: Path) -> list[dict[str, Any]]:
    cfg: LoadedConfig = load(FakeWorld(), REAL_CONFIG)
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    raw = tmp_path / "raw"
    raw.mkdir()
    store = InMemoryObjectStore()
    sandbox = LocalSandbox(store)
    counter = iter(range(1, 100))

    def runner() -> PipelineRunner:
        return PipelineRunner(
            store,
            cfg,
            clock=StepClock(),
            new_run_id=lambda: f"run-golden-{next(counter):02d}",
        )

    kw: dict[str, Any] = {
        "raw_dir": raw,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-golden",
        "sandbox": sandbox,
    }
    # PubMed: parse every file, resolve deletions, decide each file, keep the live decisions.
    pubmed = PubmedConnector(**kw)
    names = stage_pubmed(raw, (1, 2, 3, 4))
    files = [
        pubmed.describe(n, "baseline" if n < "pubmed26n0003" else "update")
        for n in names
    ]
    parsed = outputs_as_items(
        store,
        runner().run_stage(pubmed.parse_files_stage(), [f.to_item() for f in files]),
    )
    resolved = resolve_citations(parsed_file_from_item(i) for i in parsed)
    decided = outputs_as_items(
        store, runner().run_stage(pubmed.decisions_stage(gate, cfg), parsed)
    )
    pubmed_rows = [
        json.loads(line) for item in decided for line in item.data.splitlines()
    ]
    rows: list[dict[str, Any]] = [
        {
            **{
                k: r[k]
                for k in (
                    "doc_id",
                    "work_id",
                    "source",
                    "part",
                    "license_raw",
                    "license_class",
                    "allowed",
                    "reason",
                )
            },
            "record_ref": f"{r['file']}#v{r['version']}"
            if r["allowed"] or "deleted" not in r["reason"]
            else r["file"],
        }
        for r in apply_deletions(pubmed_rows, resolved)
    ]
    # PMC OA: the file list decides each article's full text.
    pmc = PmcOaConnector(**kw)
    f = pmc.describe(stage_pmc_list(raw), "file-list", release="2026-12-01")
    listed = outputs_as_items(
        store, runner().run_stage(pmc.parse_list_stage(), [f.to_item()])
    )
    decided_pmc = outputs_as_items(
        store, runner().run_stage(pmc.decisions_stage(gate, cfg), listed)
    )
    for item in decided_pmc:
        for line in item.data.splitlines():
            r = json.loads(line)
            rows.append(
                {
                    **{
                        k: r[k]
                        for k in (
                            "doc_id",
                            "work_id",
                            "source",
                            "part",
                            "license_raw",
                            "license_class",
                            "allowed",
                            "reason",
                        )
                    },
                    "record_ref": r["pmcid"],
                }
            )
    return sorted(rows, key=lambda r: (r["doc_id"], r["part"]))


def test_import_decisions_match_golden(tmp_path: Path) -> None:
    # traces: AC-10.1.4, AC-10.1.13, AC-10.1.15
    table = decision_table(tmp_path)
    text = json.dumps(table, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")


def test_the_golden_table_has_the_properties_the_acceptance_criteria_name(
    tmp_path: Path,
) -> None:
    # traces: AC-10.1.4, AC-10.1.13, AC-10.1.15
    table = decision_table(tmp_path)
    by_id = {r["doc_id"]: r for r in table}
    # AC-10.1.13: the abstract of a work whose full text is non-commercial (or not importable)
    # is still tagged pubmed-abstract and imported.
    for pmid in (100001, 100002):
        assert by_id[f"PMID:{pmid}#abstract"]["license_class"] == "pubmed-abstract"
        assert by_id[f"PMID:{pmid}#abstract"]["allowed"] is True
    assert by_id["PMID:100001#fulltext"]["license_class"] == "CC-BY-NC"
    assert by_id["PMID:100002#fulltext"]["allowed"] is False
    # AC-10.1.4: refusals carry the ID, the license and a reason.
    refused = [r for r in table if not r["allowed"]]
    assert refused and all(r["doc_id"] and r["reason"] for r in refused)
    # AC-10.1.15: the record removed by DeleteCitation is not imported and says why.
    assert by_id["PMID:100005#abstract"]["allowed"] is False
    assert (
        "DeleteCitation in pubmed26n0004.xml.gz"
        in by_id["PMID:100005#abstract"]["reason"]
    )
    # ... and one that was deleted by update 3 and published again by update 4 is live again,
    # decided from its re-published version.
    assert by_id["PMID:100006#abstract"]["allowed"] is True
    assert by_id["PMID:100006#abstract"]["record_ref"] == "pubmed26n0004.xml.gz#v2"
    # one row per decision, no duplicates
    assert len({(r["doc_id"], r["part"]) for r in table}) == len(table)
    # the updated citation is decided from its live version only
    assert by_id["PMID:100002#abstract"]["record_ref"] == "pubmed26n0003.xml.gz#v2"

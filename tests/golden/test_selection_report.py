"""The selection report: per-path counts and overlap, deterministic (AC-10.1.9).

Golden file: ``baselines/selection_report.json`` (regenerate deliberately with
``KRAS_UPDATE_GOLDEN=1`` and review the diff).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kras.selection.manifest import Manifest
from kras.selection.report import build_report
from tests.support import selection_files as sf

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "selection_report.json"


@pytest.fixture(scope="module")
def manifest(tmp_path_factory: pytest.TempPathFactory) -> Manifest:
    return sf.build(sf.build_world(tmp_path_factory.mktemp("raw")))


# traces: AC-10.1.9
def test_per_path_counts_and_overlap(manifest: Manifest) -> None:
    r = build_report(manifest).record
    assert r["corpus_size"] == 20 and r["control_size"] == 1
    assert r["per_path"] == {
        "pubtator": 2,
        "title_abstract": 17,
        "mesh": 1,
        "chembl": 2,
    }
    assert r["overlap"] == [
        {"paths": ["chembl"], "count": 1},
        {"paths": ["mesh"], "count": 1},
        {"paths": ["pubtator"], "count": 1},
        {"paths": ["title_abstract"], "count": 15},
        {"paths": ["chembl", "title_abstract"], "count": 1},
        {"paths": ["pubtator", "title_abstract"], "count": 1},
    ]
    assert sum(o["count"] for o in r["overlap"]) == r["corpus_size"]
    assert r["pairwise_overlap"]["pubtator+title_abstract"] == 1
    assert r["pairwise_overlap"]["title_abstract+chembl"] == 1
    assert r["pairwise_overlap"]["pubtator+chembl"] == 0
    assert r["path2_only"] == 16  # fifteen text-only records and the MeSH-only one
    # human: 15 bulk "KRAS" records and the merged one; mouse: the Kras and K-Ras records
    assert r["species"] == {"9606": 16, "10090": 2}
    # compound-only, MeSH-only and ChEMBL-only records
    assert r["no_species_detected"] == 3
    assert r["fulltext"] == {"allowed": 2, "refused": 1, "none": 17}
    # documents D3 (NEWCIB, not in the pilot list) and D5 (trametinib, unflagged)
    assert r["not_selected"]["chembl_documents_without_flagged_compound"] == 2


# traces: AC-10.1.9
def test_report_counts_agree_with_the_entries(manifest: Manifest) -> None:
    r = build_report(manifest).record
    for path, n in r["per_path"].items():
        assert n == sum(path in e.paths for e in manifest.corpus())
    assert r["manifest_sha256"] == manifest.sha256
    assert r["term_list_version"] == manifest.header["term_list_version"]


# traces: AC-10.1.9
def test_same_manifest_same_report_bytes_and_text(manifest: Manifest) -> None:
    a, b = build_report(manifest), build_report(manifest)
    assert a.to_bytes() == b.to_bytes() and a.sha256 == b.sha256
    assert a.render() == b.render() and "pubtator: 2" in a.render()


# traces: AC-10.1.9
def test_report_matches_the_baseline(manifest: Manifest) -> None:
    record = dict(build_report(manifest).record)
    record.pop("manifest_sha256")  # changes with the config hashes in the header
    # a bare hash, pinned by the header baseline
    record.pop("selection_parameters_digest")
    # a one-item list: the harness diff tool reads a JSON list of objects
    text = json.dumps([record], indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")

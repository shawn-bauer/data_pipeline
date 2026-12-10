"""Golden OncoTree to MONDO outputs (WU23, AC-0.7.7 to AC-0.7.9).

A fixed run over the synthetic OncoTree release (2026-11-20) and MONDO fixture (2026-12-05)
produces four baselines, JSON lists of flat objects sorted by key:

* ``baselines/oncotree_mondo_links.json``: one row per linked live node;
* ``baselines/oncotree_unlinked.json``: one row per unlinked live node, with its reason;
* ``baselines/oncotree_retired.json``: one row per retired code (replaced, split, revoked);
* ``baselines/oncotree_provenance.json``: one row keyed by ``api_identifier``: the attribution
  and release provenance that every returned artifact embeds.

Regenerate deliberately with
``KRAS_UPDATE_GOLDEN=1 uv run pytest tests/golden/test_oncotree_links.py`` and review the diff.
The owner attests the baselines through ``/baseline``.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from kras.connectors.bronze import read_fetch_records
from kras.terminology.oncotree import (
    OncotreeLinkSet,
    build_oncotree_links,
    provenance_from_fetch_records,
)
from kras.terminology.service import InMemoryTerminology
from tests.support.terminology_files import ONCOTREE_PINS, build_oncotree_loads

pytestmark = pytest.mark.golden

BASELINES = Path(__file__).parent / "baselines"


def make_link_set(tmp_path: Path) -> OncotreeLinkSet:
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    loads, store = build_oncotree_loads(raw)
    provenance = provenance_from_fetch_records(
        read_fetch_records(store, "oncotree"), "2026-11-20", "2026-12-05"
    )
    return build_oncotree_links(InMemoryTerminology(loads, ONCOTREE_PINS), provenance)


def provenance_row(link_set: OncotreeLinkSet) -> dict[str, Any]:
    p = asdict(link_set.provenance)
    attribution = p.pop("attribution")
    return {**p, **{f"attribution_{k}": v for k, v in attribution.items()}}


def tables(link_set: OncotreeLinkSet) -> dict[str, list[dict[str, Any]]]:
    return {
        "oncotree_mondo_links": [asdict(r) for r in link_set.links],
        "oncotree_unlinked": [asdict(r) for r in link_set.unlinked],
        "oncotree_retired": [asdict(r) for r in link_set.retired],
        "oncotree_provenance": [provenance_row(link_set)],
    }


def dump(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def check(name: str, rows: list[dict[str, Any]]) -> None:
    path = BASELINES / f"{name}.json"
    text = dump(rows)
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8"), name


def test_the_link_outputs_match_the_baselines(tmp_path: Path) -> None:
    # traces: AC-0.7.7
    for name, rows in tables(make_link_set(tmp_path)).items():
        check(name, rows)


def test_every_artifact_embeds_the_provenance_row_of_the_baseline(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.9
    link_set = make_link_set(tmp_path)
    (row,) = json.loads((BASELINES / "oncotree_provenance.json").read_text("utf-8"))
    assert row["api_identifier"] == "oncotree_2026_11_20"
    for name, data in link_set.artifacts().items():
        doc = json.loads(data)
        flat = {k: v for k, v in doc["provenance"].items() if k != "attribution"}
        flat.update(
            {f"attribution_{k}": v for k, v in doc["provenance"]["attribution"].items()}
        )
        assert flat == row, name
        baseline = json.loads((BASELINES / f"{name}.json").read_text("utf-8"))
        assert doc["rows"] == baseline, name

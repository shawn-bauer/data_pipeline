"""Golden KRAS term list (AC-11.5.3, AC-10.1.8).

A fixed run over the synthetic vocabularies (pinned versions ``PINS``) and a two-compound pilot
list (sotorasib and adagrasib flagged ``kras_mechanism``, a MEK inhibitor not flagged) produces
``baselines/kras_term_list.json``: a JSON list of flat objects, one per term row, in list order
(``term``, ``kind``, ``entity_id``, ``source``, ``list_version``).

Regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1 uv run pytest tests/golden/test_kras_term_list.py``
and review the diff.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kras.terminology.service import InMemoryTerminology
from kras.terminology.termlist import PilotCompound, TermList, build_term_list
from tests.support.terminology_files import HGNC_V1, PINS, build_loads

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "kras_term_list.json"
PILOT = [
    PilotCompound("CHEMBL9201", True),
    PilotCompound("CHEMBL9202", True),
    PilotCompound("CHEMBL9203", False),
]


def make_list(tmp_path: Path) -> TermList:
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    loads, _ = build_loads(raw, hgnc_files=(HGNC_V1,))
    return build_term_list(InMemoryTerminology(loads, PINS), pilot_compounds=PILOT)


def test_term_list_matches_the_baseline(tmp_path: Path) -> None:
    # traces: AC-11.5.3
    rows = make_list(tmp_path).rows_as_dicts()
    text = json.dumps(rows, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")


def test_two_generations_from_the_same_versions_are_identical(tmp_path: Path) -> None:
    # traces: AC-11.5.3
    first = make_list(tmp_path / "one")
    second = make_list(tmp_path / "two")
    assert first == second
    baseline = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert {r["list_version"] for r in baseline} == {first.version}
    assert [r["term"] for r in baseline] == [r.term for r in first.rows]

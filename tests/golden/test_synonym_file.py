"""Golden synonym file (AC-11.5.2; design A4).

A fixed run over the synthetic vocabularies in ``tests/fixtures/terminology`` (HGNC, NCBI Gene,
MONDO, MeSH, ChEMBL, at the pinned versions of ``PINS``) produces the synonym file. Baselines,
JSON lists of flat objects:

* ``baselines/synonym_file.json``: one row per line of ``analysis/kras_synonyms.txt``
  (``concept_id`` the normalised primary ID, ``line`` as written to the file, ``forms`` the
  number of forms, ``species`` the taxids of the genes whose forms are on the line);
* ``baselines/synonym_rollups.json``: one row per concept that rolled up to another ID (mouse
  and rat genes to HGNC, MeSH descriptors to MONDO), with its species;
* ``baselines/synonym_conflicts.json``: one row per form claimed by two or more primary IDs;
  it is not in the file;
* ``baselines/synonym_ambiguities.json``: the ambiguity table the service keeps for those
  forms, one row per candidate reading (candidate ID, source concept, vocabulary, species);
* ``baselines/synonym_overrides.json``: a second run with three sample manual overrides, one
  row per override with what it did (``applied`` and ``effect``).

Regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1 uv run pytest tests/golden/test_synonym_file.py``
and review the diff.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from kras.terminology.service import InMemoryTerminology
from kras.terminology.synonyms import SynonymExport, SynonymOverride, export_synonyms
from tests.support.terminology_files import HGNC_V1, PINS, build_loads

pytestmark = pytest.mark.golden

BASELINES = Path(__file__).parent / "baselines"
SAMPLE_OVERRIDES = [
    SynonymOverride(
        "map",
        "RAS1",
        "HGNC:5173",
        0,
        "HRAS is the usual reading",
        "owner",
        "2026-12-10",
    ),
    SynonymOverride(
        "suppress", "p21 ras protein", "", 0, "obsolete name", "owner", "2026-12-10"
    ),
    SynonymOverride(
        "resolve", "kras2", "HGNC:6407", 0, "not contested", "owner", "2026-12-10"
    ),
]


def make_export(
    tmp_path: Path, overrides: list[SynonymOverride] | None = None
) -> SynonymExport:
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    loads, _ = build_loads(raw, hgnc_files=(HGNC_V1,))
    return export_synonyms(InMemoryTerminology(loads, PINS), overrides=overrides or [])


def tables(export: SynonymExport) -> dict[str, list[dict[str, Any]]]:
    return {
        "synonym_file": list(export.rows()),
        "synonym_rollups": [
            {
                "concept_id": r.concept_id,
                "primary_id": r.primary_id,
                "species": r.species,
            }
            for r in export.rollups
        ],
        "synonym_conflicts": [
            {"form": c.form, "primary_ids": ", ".join(c.concept_ids)}
            for c in export.conflicts
        ],
        "synonym_ambiguities": [
            {
                "form": a.form,
                "candidate_id": a.candidate_id,
                "source_id": a.source_id,
                "vocab": a.vocab,
                "vocab_version": a.vocab_version,
                "species": a.species_taxid,
            }
            for a in export.ambiguities
        ],
    }


def dump(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def check(name: str, rows: list[dict[str, Any]]) -> None:
    path = BASELINES / f"{name}.json"
    text = dump(rows)
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8"), name


def test_synonym_file_and_its_companions_match_the_baselines(tmp_path: Path) -> None:
    # traces: AC-11.5.2
    for name, rows in tables(make_export(tmp_path)).items():
        check(name, rows)


def test_manual_overrides_match_the_baseline(tmp_path: Path) -> None:
    # traces: AC-11.5.2
    export = make_export(tmp_path, SAMPLE_OVERRIDES)
    check("synonym_overrides", [a.row() for a in export.overrides])
    # and they changed the file as recorded: RAS1 now on HRAS, no ambiguity left
    assert any(
        "ras1" in c.forms and c.concept_id == "HGNC:5173" for c in export.classes
    )
    assert export.ambiguities == ()


def test_synonym_file_text_is_the_lines_of_the_baseline(tmp_path: Path) -> None:
    # traces: AC-11.5.2
    export = make_export(tmp_path)
    baseline = json.loads((BASELINES / "synonym_file.json").read_text(encoding="utf-8"))
    assert export.text() == "".join(row["line"] + "\n" for row in baseline)
    # two runs from the same pinned versions give the same bytes
    again = make_export(tmp_path / "again")
    assert again.text() == export.text() and again.conflicts == export.conflicts
    assert again.ambiguities == export.ambiguities and again.set_id == export.set_id

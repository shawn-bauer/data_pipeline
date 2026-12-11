"""An extract made before the per-document compound rows existed must never be reused
(WU18 QA H1): the parser refuses it, and the extract stage version is bumped so the runner
does not skip it as already done."""

from __future__ import annotations

import json

import pytest

from kras.selection.paths import SelectionError, parse_chembl_extract
from tests.support import selection_files as sf


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> sf.SelectionWorld:
    return sf.build_world(tmp_path_factory.mktemp("raw"))


def rows_of(data: bytes) -> list[dict[str, object]]:
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def to_bytes(rows: list[dict[str, object]]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


# traces: AC-10.1.7
def test_a_pre_change_extract_without_document_compound_rows_is_refused(
    world: sf.SelectionWorld,
) -> None:
    old = [r for r in rows_of(world.chembl_data) if r["type"] != "document_compound"]
    assert any(r["type"] == "document" for r in old)
    with pytest.raises(SelectionError, match="document_compound"):
        parse_chembl_extract(to_bytes(old))


# traces: AC-10.1.7
def test_a_document_without_any_compound_link_is_refused(
    world: sf.SelectionWorld,
) -> None:
    rows = rows_of(world.chembl_data)
    victim = next(r["document"] for r in rows if r["type"] == "document_compound")
    kept = [
        r
        for r in rows
        if not (r["type"] == "document_compound" and r["document"] == victim)
    ]
    with pytest.raises(SelectionError, match=str(victim)):
        parse_chembl_extract(to_bytes(kept))


# traces: AC-10.1.7
def test_a_link_to_an_unknown_document_is_refused(world: sf.SelectionWorld) -> None:
    rows = rows_of(world.chembl_data)
    rows.insert(
        -1, {"type": "document_compound", "document": "CHEMBL_NOPE", "compound": "C1"}
    )
    with pytest.raises(SelectionError, match="CHEMBL_NOPE"):
        parse_chembl_extract(to_bytes(rows))

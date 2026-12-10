"""The MONDO OBO parser's xref qualifier: only a real ``{source=...}`` trailer counts (AC-11.5.1)."""

from __future__ import annotations

import json
from pathlib import Path

from kras.sandbox.limits import ParserInput, SandboxLimits
from kras.terminology.loader import parse_mondo_obo

OBO = """format-version: 1.2
data-version: releases/2026-12-01

[Term]
id: MONDO:1
name: tumour
xref: MESH:D1 ! mapped {source="MONDO:equivalentTo"}
xref: MESH:D2 {source="MONDO:equivalentTo"} ! a comment
xref: MESH:D3 {source="MONDO:relatedTo"}
xref: MESH:D4
"""


# traces: AC-11.5.1
def test_a_source_annotation_inside_a_comment_is_not_a_qualifier(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mondo_2026-12-01.obo"
    path.write_text(OBO, encoding="utf-8")
    with ParserInput(path, SandboxLimits()) as inp:
        out = parse_mondo_obo(inp)
    concepts = [
        row
        for row in map(json.loads, out.decode().splitlines())
        if row["type"] == "concept"
    ]
    assert [c["id"] for c in concepts] == ["MONDO:1"]
    assert sorted(concepts[0]["xrefs"]) == [
        ["MESH", "D1", ""],  # the text after "!" is a comment, not an annotation
        ["MESH", "D2", "MONDO:equivalentTo"],
        ["MESH", "D3", "MONDO:relatedTo"],
        ["MESH", "D4", ""],
    ]

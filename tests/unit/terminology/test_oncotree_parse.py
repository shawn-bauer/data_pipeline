"""The sandboxed OncoTree parser: node mapping, retirement and every quarantine case (WU23)."""

# One test deliberately pads a retired code with non-ASCII whitespace (no-break and em space).
# ruff: noqa: RUF001

from __future__ import annotations

import gzip
import json
import random
from pathlib import Path
from typing import Any

import pytest

from kras.sandbox.guest import run_guest
from kras.sandbox.limits import ParserInput, SandboxLimits
from kras.terminology.loader import build_load, parse_oncotree_tumor_types
from kras.terminology.service import InMemoryTerminology
from tests.support.terminology_files import (
    ONCOTREE_DIGEST,
    ONCOTREE_FILE,
    ONCOTREE_FIXTURES,
)

PARSER = "kras.terminology.loader:parse_oncotree_tumor_types"
RAW = (ONCOTREE_FIXTURES / ONCOTREE_FILE).read_bytes()
FULLWIDTH_12 = chr(0xFF11) + chr(0xFF12)


def parse_bytes(tmp_path: Path, raw: bytes) -> bytes:
    path = tmp_path / "in.json"
    path.write_bytes(raw)
    with ParserInput(path, SandboxLimits()) as inp:
        return parse_oncotree_tumor_types(inp)


def lines(output: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines()]


def parse_nodes_list(
    tmp_path: Path, nodes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    return lines(parse_bytes(tmp_path, json.dumps(nodes).encode()))


def node(code: str = "A", **kw: Any) -> dict[str, Any]:
    return {"code": code, "name": f"Name of {code}", **kw}


@pytest.fixture
def fixture_lines(tmp_path: Path) -> list[dict[str, Any]]:
    return lines(parse_bytes(tmp_path, RAW))


def concepts(parsed: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in parsed if r["type"] == "concept"}


def test_the_header_carries_only_the_canonical_sha256(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    assert fixture_lines[0] == {"type": "header", "canonical_sha256": ONCOTREE_DIGEST}


def test_a_node_maps_to_a_cancer_type_concept(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    luad = concepts(fixture_lines)["ONCOTREE:LUAD"]
    assert luad["entity_type"] == "cancer_type"
    assert luad["name"] == "Lung Adenocarcinoma"
    assert luad["obsolete"] is False
    assert luad["parents"] == ["ONCOTREE:NSCLC"]
    assert luad["xrefs"] == [["NCIT", "C3512", ""], ["UMLS", "C0152013", ""]]
    assert luad["synonyms"] == []


def test_codes_with_slash_and_hyphen_are_kept(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    ids = concepts(fixture_lines)
    assert "ONCOTREE:MDS/MPN" in ids
    assert "ONCOTREE:HCL-V" in ids


def test_tissue_and_retired_code_parents_are_dropped_and_counted(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    ids = concepts(fixture_lines)
    for code in ("LUNG", "MDS/MPN", "HCL-V", "TLL", "BLL", "BLLX", "MPN", "ALLV"):
        assert ids[f"ONCOTREE:{code}"]["parents"] == [], code
    assert "ONCOTREE:TISSUE" not in ids  # TISSUE is only ever a parent value
    assert ids["ONCOTREE:NSCLC"]["parents"] == ["ONCOTREE:LUNG"]
    assert fixture_lines[-1]["parents_dropped"] == 8  # seven TISSUE, one retired ALL


def test_nci_values_are_normalised_and_bad_ones_dropped(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    ids = concepts(fixture_lines)
    assert ["NCIT", "C3493", ""] in ids["ONCOTREE:LUSC"]["xrefs"]  # from "NCIT:C3493"
    # "X12" and a fullwidth-digit value are dropped; the clean one stays
    assert [x for x in ids["ONCOTREE:SCLC"]["xrefs"] if x[0] == "NCIT"] == [
        ["NCIT", "C7569", ""]
    ]
    assert fixture_lines[-1]["nci_dropped"] == 2


def test_umls_values_are_trimmed_and_cl_cn_forms_kept(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.3
    ids = concepts(fixture_lines)
    assert ["UMLS", "C0238198", ""] in ids["ONCOTREE:SCLC"]["xrefs"]  # trailing space
    assert ["UMLS", "C0149782", ""] in ids["ONCOTREE:LUSC"]["xrefs"]
    assert ["UMLS", "CN123456", ""] in ids["ONCOTREE:MDS/MPN"]["xrefs"]
    assert ["UMLS", "CL001234", ""] in ids["ONCOTREE:HCL-V"]["xrefs"]
    # a non-ASCII digit value is dropped (str.isdigit/\d would have let it in)
    assert [x for x in ids["ONCOTREE:LUSC"]["xrefs"] if x[0] == "UMLS"] == [
        ["UMLS", "C0149782", ""]
    ]
    assert fixture_lines[-1]["umls_dropped"] == 1


@pytest.mark.parametrize(
    ("refs", "dropped"),
    [
        ({"NCI": ["C12", "c12", " C12", "C12 ", "C", "C1a", ""]}, ("nci_dropped", 6)),
        ({"NCI": "C12"}, ("nci_dropped", 1)),
        ({"NCI": [12, None, ["C12"]]}, ("nci_dropped", 3)),
        ({"NCI": ["NCIT:NCIT:C12", "NCIT:", "ncit:C12"]}, ("nci_dropped", 3)),
        (
            {"UMLS": ["C12", "CL12", "CN12", "CX12", "L12", "C", " C12 "]},
            ("umls_dropped", 3),
        ),
        ({"UMLS": "C12"}, ("umls_dropped", 1)),
        ({"UMLS": [5, None]}, ("umls_dropped", 2)),
        ({"UMLS": ["C" + FULLWIDTH_12]}, ("umls_dropped", 1)),
        ({"NCI": ["C" + FULLWIDTH_12]}, ("nci_dropped", 1)),
        ({"OTHER": ["x"], "NCI": None, "UMLS": None}, ("nci_dropped", 0)),
    ],
)
def test_malformed_reference_values_are_counted_in_the_summary(
    tmp_path: Path, refs: dict[str, Any], dropped: tuple[str, int]
) -> None:
    # traces: AC-0.7.3
    parsed = parse_nodes_list(tmp_path, [node(externalReferences=refs)])
    assert parsed[-1][dropped[0]] == dropped[1]


def test_references_that_are_absent_or_null_are_empty(tmp_path: Path) -> None:
    # traces: AC-0.7.3
    extras: list[dict[str, Any]] = [
        {},
        {"externalReferences": None},
        {"externalReferences": {}},
    ]
    for extra in extras:
        parsed = parse_nodes_list(tmp_path, [node(**extra)])
        assert concepts(parsed)["ONCOTREE:A"]["xrefs"] == []


@pytest.mark.parametrize(
    "code",
    [
        " LUAD",
        "LUAD ",
        "luad",
        "",
        "-LUAD",
        "/X",
        "A" * 33,
        "A B",
        "A\n",
        "LÜAD",
        "A.B",
    ],
)
def test_a_malformed_code_quarantines(tmp_path: Path, code: str) -> None:
    # traces: AC-0.7.3
    with pytest.raises(ValueError, match="malformed OncoTree code"):
        parse_nodes_list(tmp_path, [node(code)])


def test_codes_of_the_longest_allowed_length_and_alphabet_are_accepted(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.3
    for code in ("A" * 32, "0", "A_B/C-D", "9X"):
        assert f"ONCOTREE:{code}" in concepts(parse_nodes_list(tmp_path, [node(code)]))


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ({"name": None}, "name"),
        ({"name": ""}, "name"),
        ({"name": "   "}, "name"),
        ({"name": 5}, "name"),
        ({"name": "bad\x07name"}, "name"),
        ({"parent": 5}, "parent is not a string"),
        ({"parent": ["X"]}, "parent is not a string"),
        ({"externalReferences": []}, "externalReferences"),
        ({"externalReferences": "C1"}, "externalReferences"),
        ({"history": "ALL"}, "history"),
        ({"history": {"a": "b"}}, "history"),
        ({"history": [5]}, "history"),
        ({"history": [None]}, "history"),
        ({"history": [["ALL"]]}, "history"),
        ({"precursors": "ALL"}, "precursors"),
        ({"precursors": [1]}, "precursors"),
        ({"revocations": "ALL"}, "revocations"),
        ({"revocations": [True]}, "revocations"),
    ],
)
def test_a_malformed_node_quarantines(
    tmp_path: Path, mutation: dict[str, Any], message: str
) -> None:
    # traces: AC-0.7.3
    with pytest.raises(ValueError, match=message):
        parse_nodes_list(tmp_path, [{**node(), **mutation}])


def test_a_missing_name_quarantines(tmp_path: Path) -> None:
    # traces: AC-0.7.3
    with pytest.raises(ValueError, match="name"):
        parse_nodes_list(tmp_path, [{"code": "A"}])


@pytest.mark.parametrize(
    "raw",
    [
        b'[{"code": "A", "name": "x"}, {"code": "A", "name": "y"}]',
        b'[{"code": "A", "name": "x", "name": "y"}]',
        b'[{"name": "x"}]',
        b'[{"code": 1, "name": "x"}]',
        b'{"code": "A", "name": "x"}',
        b'[{"code": "A", "name": NaN}]',
        b"[1]",
        b"not json",
    ],
)
def test_structural_problems_quarantine_in_the_sandbox(
    tmp_path: Path, raw: bytes
) -> None:
    # traces: AC-0.7.3
    path = tmp_path / "input"
    path.write_bytes(raw)
    header, _ = run_guest(PARSER, path, SandboxLimits())
    assert header["status"] == "quarantine", header


def test_a_gzip_input_is_refused(tmp_path: Path) -> None:
    # traces: AC-0.7.3
    path = tmp_path / "in.json.gz"
    path.write_bytes(gzip.compress(RAW))
    with (
        ParserInput(path, SandboxLimits()) as inp,
        pytest.raises(ValueError, match="plain"),
    ):
        parse_oncotree_tumor_types(inp)


def test_parsing_in_any_order_gives_byte_identical_output(tmp_path: Path) -> None:
    # traces: AC-0.7.3, AC-0.7.4
    reference = parse_bytes(tmp_path, RAW)
    nodes: list[dict[str, Any]] = json.loads(RAW)
    rng = random.Random(11)
    for _ in range(6):
        rng.shuffle(nodes)
        shuffled = [dict(rng.sample(sorted(n.items()), len(n))) for n in nodes]
        assert parse_bytes(tmp_path, json.dumps(shuffled).encode()) == reference
    assert (
        parse_bytes(tmp_path, json.dumps(nodes[::-1], indent=3).encode()) == reference
    )


# -- retirement ----------------------------------------------------------------------------------


def test_replaced_split_and_revoked_codes_become_obsolete_concepts(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.4
    ids = concepts(fixture_lines)
    expected = {
        "ONCOTREE:TALL": ["ONCOTREE:TLL"],  # replaced
        "ONCOTREE:XMPN": ["ONCOTREE:MPN"],  # replaced (history)
        "ONCOTREE:ALL": ["ONCOTREE:BLL", "ONCOTREE:TLL"],  # split, sorted
        "ONCOTREE:RMPN": [],  # revoked, no replacement
    }
    for cid, replaced_by in expected.items():
        assert ids[cid]["obsolete"] is True, cid
        assert ids[cid]["replaced_by"] == replaced_by, cid
        assert ids[cid]["name"] == cid.partition(":")[2]
        assert ids[cid]["entity_type"] == "cancer_type"
        assert ids[cid]["parents"] == [] and ids[cid]["xrefs"] == []
    assert fixture_lines[-1]["retired"] == 4


def test_a_listed_code_that_is_live_stays_live_and_is_counted(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.4
    luad = concepts(fixture_lines)["ONCOTREE:LUAD"]  # SCLC lists it in history
    assert luad["obsolete"] is False and luad["replaced_by"] == []
    assert fixture_lines[-1]["retired_listed_live"] == 1


def test_retired_strings_are_trimmed_kept_or_dropped_and_counted(
    fixture_lines: list[dict[str, Any]],
) -> None:
    # traces: AC-0.7.4
    ids = concepts(fixture_lines)
    # " ALL " (padded) is counted as ALL
    assert "ONCOTREE: ALL " not in ids and "ONCOTREE:ALL" in ids
    summary = fixture_lines[-1]
    assert summary["retired_values_trimmed"] == 1
    # "", "   " and "bad code!" on MPN
    assert summary["retired_values_dropped"] == 3
    retired = {cid for cid, r in ids.items() if r["obsolete"]}
    assert retired == {
        "ONCOTREE:ALL",
        "ONCOTREE:TALL",
        "ONCOTREE:XMPN",
        "ONCOTREE:RMPN",
    }


def test_unicode_whitespace_around_a_retired_code_is_trimmed(tmp_path: Path) -> None:
    # traces: AC-0.7.4
    parsed = parse_nodes_list(tmp_path, [node(precursors=[" OLD ", "\tX1\n"])])
    assert {"ONCOTREE:OLD", "ONCOTREE:X1"} <= set(concepts(parsed))
    assert parsed[-1]["retired_values_trimmed"] == 2


def test_a_code_listed_by_precursors_and_revocations_is_replaced(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.4
    parsed = parse_nodes_list(
        tmp_path, [node("A", precursors=["OLD"]), node("B", revocations=["OLD"])]
    )
    assert concepts(parsed)["ONCOTREE:OLD"]["replaced_by"] == ["ONCOTREE:A"]


def test_a_retired_code_listed_twice_by_one_node_counts_one_replacement(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.4
    parsed = parse_nodes_list(
        tmp_path, [node("A", precursors=["OLD"], history=["OLD"])]
    )
    assert concepts(parsed)["ONCOTREE:OLD"]["replaced_by"] == ["ONCOTREE:A"]


def test_the_summary_has_every_counter(fixture_lines: list[dict[str, Any]]) -> None:
    # traces: AC-0.7.3, AC-0.7.4
    assert fixture_lines[-1] == {
        "type": "summary",
        "concepts": 17,
        "retired": 4,
        "nci_dropped": 2,
        "umls_dropped": 1,
        "parents_dropped": 8,
        "retired_values_dropped": 3,
        "retired_values_trimmed": 1,
        "retired_listed_live": 1,
    }


# -- as a loaded vocabulary ----------------------------------------------------------------------


def test_the_service_returns_the_concepts_with_parents_children_and_xrefs(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.3, AC-0.7.4, AC-11.5.1
    load = build_load(
        "oncotree",
        "2026-11-20",
        [parse_bytes(tmp_path, RAW)],
        source_sha256=ONCOTREE_DIGEST,
        bronze_key=None,
    )
    service = InMemoryTerminology([load], {"oncotree": "2026-11-20"})
    lung = service.get("ONCOTREE:LUNG")
    assert lung is not None
    assert lung.vocab == "oncotree" and lung.vocab_version == "2026-11-20"
    assert lung.children == ("ONCOTREE:NSCLC", "ONCOTREE:SCLC")
    assert [(x.db, x.id) for x in lung.xrefs] == [
        ("NCIT", "C7377"),
        ("UMLS", "C0242379"),
    ]
    assert service.by_xref("NCIT", "C3512") == ("ONCOTREE:AIS", "ONCOTREE:LUAD")
    # replaced: resolve() follows to the single live replacement
    replaced = service.resolve("ONCOTREE:TALL")
    assert replaced is not None and replaced.concept_id == "ONCOTREE:TLL"
    # split: resolve() returns the obsolete concept itself
    split = service.resolve("ONCOTREE:ALL")
    assert split is not None and split.obsolete and split.concept_id == "ONCOTREE:ALL"
    # revoked: obsolete, no replacement
    revoked = service.resolve("ONCOTREE:RMPN")
    assert revoked is not None and revoked.obsolete and revoked.replaced_by == ()
    assert len(load.concepts) == 17

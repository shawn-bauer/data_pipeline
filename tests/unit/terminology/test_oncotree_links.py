"""OncoTree to MONDO links on the synthetic fixtures (WU23, AC-0.7.5 to AC-0.7.7)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from kras.connectors.bronze import read_fetch_records
from kras.runner import InMemoryObjectStore
from kras.sandbox.limits import ParserInput, SandboxLimits
from kras.terminology.loader import build_load, parse_mondo_obo
from kras.terminology.model import VocabularyLoad
from kras.terminology.oncotree import (
    OncotreeLinkSet,
    OncotreeProvenance,
    build_oncotree_links,
    provenance_from_fetch_records,
)
from kras.terminology.service import InMemoryTerminology
from tests.support.terminology_files import (
    ONCOTREE_FIXTURES,
    ONCOTREE_MONDO,
    ONCOTREE_PINS,
    build_oncotree_loads,
)

EQUIVALENT = '{source="MONDO:equivalentTo"}'


@pytest.fixture(scope="module")
def built(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[list[VocabularyLoad], InMemoryObjectStore]:
    return build_oncotree_loads(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def provenance(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
) -> OncotreeProvenance:
    return provenance_from_fetch_records(
        read_fetch_records(built[1], "oncotree"), "2026-11-20", "2026-12-05"
    )


@pytest.fixture(scope="module")
def result(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
) -> OncotreeLinkSet:
    reader = InMemoryTerminology(built[0], ONCOTREE_PINS)
    return build_oncotree_links(reader, provenance)


def link_of(result: OncotreeLinkSet, code: str) -> tuple[str, str]:
    (row,) = [r for r in result.links if r.oncotree_code == code]
    return row.mondo_id, row.routes


def unlinked_of(result: OncotreeLinkSet, code: str) -> tuple[str, str, str, str]:
    (row,) = [r for r in result.unlinked if r.oncotree_code == code]
    return row.reason, row.ncit_codes, row.ncit_mondo_ids, row.oncotree_mondo_ids


def test_the_ncit_route_alone_links_through_an_equivalent_xref(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.5
    assert link_of(result, "NSCLC") == ("MONDO:0005233", "ncit")


def test_the_oncotree_route_alone_links_through_an_equivalent_xref(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.6
    # LUSC's NCIt code points at the same MONDO concept, but only as relatedTo
    assert link_of(result, "LUSC") == ("MONDO:0005097", "oncotree")


def test_both_routes_agreeing_link_with_both_routes_recorded(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.6
    assert link_of(result, "LUNG") == ("MONDO:0008903", "ncit,oncotree")
    row = next(r for r in result.links if r.oncotree_code == "LUNG")
    assert (row.oncotree_name, row.mondo_name, row.ncit_codes) == (
        "Lung Cancer",
        "lung cancer",
        "C7377",
    )


def test_only_equivalent_xrefs_and_live_mondo_concepts_count(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.5
    # HCL-V: relatedTo only. TLL: an unqualified xref and an obsolete equivalent concept.
    assert unlinked_of(result, "HCL-V") == ("no_match", "C27010", "", "")
    assert unlinked_of(result, "TLL") == ("no_match", "C9145", "", "")
    assert "MONDO:0099998" not in {r.mondo_id for r in result.links}


def test_routes_that_disagree_give_no_link_and_are_recorded(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.6
    assert unlinked_of(result, "SCLC") == (
        "route_conflict",
        "C7569",
        "MONDO:0008433",
        "MONDO:0020600",
    )


def test_two_candidates_on_one_route_are_ambiguous(result: OncotreeLinkSet) -> None:
    # traces: AC-0.7.6
    assert unlinked_of(result, "MDS/MPN") == (
        "ambiguous",
        "C3247",
        "MONDO:0011111,MONDO:0022222",
        "",
    )


def test_a_node_and_its_direct_child_never_link_to_the_same_concept(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.6
    for code in ("LUAD", "AIS"):  # AIS is the child of LUAD; both map to MONDO:0005061
        assert unlinked_of(result, code)[0] == "parent_child"
    assert unlinked_of(result, "AIS")[2] == "MONDO:0005061"


def test_unrelated_nodes_may_link_to_the_same_concept(result: OncotreeLinkSet) -> None:
    # traces: AC-0.7.6
    assert link_of(result, "BLL")[0] == link_of(result, "BLLX")[0] == "MONDO:0004967"


def test_a_node_without_any_candidate_has_no_match(result: OncotreeLinkSet) -> None:
    # traces: AC-0.7.6
    assert unlinked_of(result, "MPN") == ("no_match", "C7539", "", "")
    assert unlinked_of(result, "ALLV") == ("no_match", "", "", "")


def test_only_live_nodes_are_linked_or_logged_as_unlinked(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.6
    every = {r.oncotree_code for r in result.links} | {
        r.oncotree_code for r in result.unlinked
    }
    for retired in ("ALL", "TALL", "XMPN", "RMPN"):  # MONDO even carries ONCOTREE:ALL
        assert retired not in every


def test_links_and_unlinked_partition_the_live_nodes(result: OncotreeLinkSet) -> None:
    # traces: AC-0.7.7
    linked = [r.oncotree_code for r in result.links]
    unlinked = [r.oncotree_code for r in result.unlinked]
    assert not set(linked) & set(unlinked)
    assert len(linked) == len(set(linked)) and len(unlinked) == len(set(unlinked))
    live = ("LUNG", "NSCLC", "LUAD", "AIS", "LUSC", "SCLC", "MDS/MPN", "HCL-V")
    assert sorted(linked + unlinked) == sorted(
        [*live, "TLL", "BLL", "BLLX", "MPN", "ALLV"]
    )
    assert (len(linked), len(unlinked)) == (5, 8)
    assert linked == sorted(linked) and unlinked == sorted(unlinked)


def test_retired_codes_are_logged_with_their_status(result: OncotreeLinkSet) -> None:
    # traces: AC-0.7.4
    assert [(r.code, r.status, r.replaced_by) for r in result.retired] == [
        ("ALL", "split", "BLL,TLL"),
        ("RMPN", "revoked", ""),
        ("TALL", "replaced", "TLL"),
        ("XMPN", "replaced", "MPN"),
    ]


def test_building_twice_gives_identical_artifacts(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.7
    reader = InMemoryTerminology(list(reversed(built[0])), ONCOTREE_PINS)
    again = build_oncotree_links(reader, provenance)
    assert again == result
    assert again.artifacts() == result.artifacts()


def test_the_result_records_both_versions_and_the_canonical_sha(
    result: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.7
    p = result.provenance
    assert (p.oncotree_version, p.mondo_version) == ("2026-11-20", "2026-12-05")
    assert p.canonical_sha256 and p.source_sha256


def test_the_reader_must_pin_both_vocabularies_as_provenance_says(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
) -> None:
    # traces: AC-0.7.7
    only_mondo = InMemoryTerminology(built[0], {"mondo": "2026-12-05"})
    with pytest.raises(ValueError, match="both mondo and oncotree"):
        build_oncotree_links(only_mondo, provenance)
    only_onc = InMemoryTerminology(built[0], {"oncotree": "2026-11-20"})
    with pytest.raises(ValueError, match="both mondo and oncotree"):
        build_oncotree_links(only_onc, provenance)
    with pytest.raises(ValueError, match="differ from the provenance"):
        build_oncotree_links(
            InMemoryTerminology(built[0], ONCOTREE_PINS),
            replace(provenance, mondo_version="1999-01-01"),
        )


def test_a_reader_pinning_another_oncotree_version_is_refused(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
) -> None:
    # traces: AC-0.7.7
    with pytest.raises(ValueError, match="differ from the provenance"):
        build_oncotree_links(
            InMemoryTerminology(built[0], ONCOTREE_PINS),
            replace(provenance, oncotree_version="1999-01-01"),
        )


def test_the_per_reason_counts_are_logged_including_route_conflicts(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.7.6, AC-0.7.7
    reader = InMemoryTerminology(built[0], ONCOTREE_PINS)
    with caplog.at_level(logging.INFO, logger="kras.terminology.oncotree"):
        build_oncotree_links(reader, provenance)
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "linked=5 no_match=4 ambiguous=1 route_conflict=1 parent_child=2" in m
        for m in messages
    ), messages
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def _mondo_load(tmp_path: Path, edit: Callable[[str], str]) -> VocabularyLoad:
    text = edit((ONCOTREE_FIXTURES / ONCOTREE_MONDO).read_text(encoding="utf-8"))
    path = tmp_path / "mondo.obo"
    path.write_text(text, encoding="utf-8")
    with ParserInput(path, SandboxLimits()) as inp:
        parsed = parse_mondo_obo(inp)
    return build_load(
        "mondo", "2026-12-05", [parsed], source_sha256="0" * 64, bronze_key=None
    )


def test_zero_links_with_ncit_xrefs_present_logs_a_warning(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.7.5, AC-0.7.7
    # a MONDO release whose xrefs carry no equivalentTo qualifier (open questions 1-2)
    mondo = _mondo_load(tmp_path, lambda t: t.replace(EQUIVALENT, ""))
    reader = InMemoryTerminology([built[0][0], mondo], ONCOTREE_PINS)
    with caplog.at_level(logging.INFO, logger="kras.terminology.oncotree"):
        out = build_oncotree_links(reader, provenance)
    assert out.links == ()
    assert {u.reason for u in out.unlinked} == {"no_match"}
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "0 links although 12 live nodes carry NCIt xrefs" in warnings[0]


def test_no_warning_when_there_are_no_ncit_xrefs_to_blame(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-0.7.7
    mondo = _mondo_load(tmp_path, lambda t: t.replace(EQUIVALENT, ""))
    onc = built[0][0]
    bare = VocabularyLoad(
        onc.vocab,
        onc.version,
        onc.source_sha256,
        onc.bronze_key,
        tuple(
            replace(c, xrefs=tuple(x for x in c.xrefs if x.db != "NCIT"))
            for c in onc.concepts
        ),
    )
    reader = InMemoryTerminology([bare, mondo], ONCOTREE_PINS)
    with caplog.at_level(logging.INFO, logger="kras.terminology.oncotree"):
        build_oncotree_links(reader, provenance)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_relatedto_xref_does_not_borrow_the_equivalence_of_another_xref(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.5
    # one MONDO term: NCIT:C27010 relatedTo (HCL-V's code) and NCIT:C99999 equivalentTo
    related = 'xref: NCIT:C27010 {source="MONDO:relatedTo"}'
    mondo = _mondo_load(
        tmp_path,
        lambda t: t.replace(
            related, related + '\nxref: NCIT:C99999 {source="MONDO:equivalentTo"}'
        ),
    )
    reader = InMemoryTerminology([built[0][0], mondo], ONCOTREE_PINS)
    out = build_oncotree_links(reader, provenance)
    assert unlinked_of(out, "HCL-V") == ("no_match", "C27010", "", "")


def test_two_ncit_candidates_and_one_oncotree_candidate_are_ambiguous(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
    provenance: OncotreeProvenance,
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.6
    # MDS/MPN already has two NCIt candidates; add one ONCOTREE-route candidate
    extra = (
        "\n[Term]\nid: MONDO:0066666\nname: oncotree-curated mds/mpn\n"
        'xref: ONCOTREE:MDS/MPN {source="MONDO:equivalentTo"}\n'
    )
    mondo = _mondo_load(tmp_path, lambda t: t + extra)
    reader = InMemoryTerminology([built[0][0], mondo], ONCOTREE_PINS)
    out = build_oncotree_links(reader, provenance)
    assert unlinked_of(out, "MDS/MPN") == (
        "ambiguous",
        "C3247",
        "MONDO:0011111,MONDO:0022222",
        "MONDO:0066666",
    )

"""PMC OA file-list rows that name the same work more than once (WU16 QA round 1, finding 9).

Rule (fail closed, independent of row order): rows for one work (``PMID:<n>`` or, without a
PMID, ``PMC:<pmcid>``) that agree on the normalised license class give ONE decision (the
smallest PMCID is recorded); rows that disagree give ONE refusal with the conflicting classes in
the reason, logged like any gate refusal. "Most restrictive wins" is not used because the CC
classes are not totally ordered (BY-NC versus BY-SA), so no choice could be justified."""

from __future__ import annotations

import itertools
import json
import logging
from typing import Any

import pytest

from kras.config.canonical import canonical_bytes
from kras.connectors.license_gate import LicenseGate
from kras.connectors.pmc_oa import decision_rows


def listed(*rows: dict[str, Any]) -> bytes:
    summary = {"type": "summary", "rows": len(rows), "malformed": 0}
    return b"\n".join(canonical_bytes(r) for r in (*rows, summary)) + b"\n"


def row(pmcid: str, pmid: int | None, license_raw: str | None) -> dict[str, Any]:
    return {
        "type": "pmc_article",
        "pmcid": pmcid,
        "pmid": pmid,
        "license_raw": license_raw,
        "last_updated": None,
        "file": f"oa_package/{pmcid}.tar.gz",
        "retracted": None,
    }


def decided(gate: LicenseGate, *rows: dict[str, Any]) -> list[dict[str, Any]]:
    lines = decision_rows(gate, listed(*rows)).splitlines()
    return [json.loads(line) for line in lines]


# traces: AC-10.1.4
def test_agreeing_duplicates_give_one_decision(gate: LicenseGate) -> None:
    out = decided(
        gate,
        row("PMC2", 5, "cc-by"),
        row("PMC1", 5, "CC BY"),
    )
    assert len(out) == 1
    assert out[0]["doc_id"] == "PMID:5#fulltext"
    assert out[0]["allowed"] is True and out[0]["license_class"] == "CC-BY"
    assert out[0]["pmcid"] == "PMC1"  # the smallest, whatever the order


# traces: AC-10.1.4
def test_conflicting_duplicates_give_one_refusal_in_any_order(
    gate: LicenseGate, caplog: pytest.LogCaptureFixture
) -> None:
    rows = [
        row("PMC1", 5, "CC BY"),
        row("PMC2", 5, "CC BY-NC-ND"),
        row("PMC3", 6, "CC0"),
    ]
    results = []
    for order in itertools.permutations(rows):
        with caplog.at_level(logging.INFO):
            results.append(decided(gate, *order))
    assert all(r == results[0] for r in results)
    by_id = {r["doc_id"]: r for r in results[0]}
    assert len(results[0]) == 2
    conflict = by_id["PMID:5#fulltext"]
    assert conflict["allowed"] is False
    assert "conflicting" in conflict["reason"]
    assert "CC-BY" in conflict["reason"] and "CC-BY-NC-ND" in conflict["reason"]
    assert by_id["PMID:6#fulltext"]["allowed"] is True  # other works are unaffected
    messages = [r.getMessage() for r in caplog.records]
    logged = [m for m in messages if "not imported" in m]
    assert logged and all("PMID:5#fulltext" in line for line in logged)


# traces: AC-10.1.4
def test_a_conflict_with_an_unrecognised_license_is_still_a_refusal(
    gate: LicenseGate,
) -> None:
    out = decided(gate, row("PMC1", 5, "CC BY"), row("PMC2", 5, "weird terms"))
    assert len(out) == 1 and out[0]["allowed"] is False
    assert "conflicting" in out[0]["reason"]


# traces: AC-10.1.4
def test_duplicates_without_a_pmid_are_grouped_by_pmcid(gate: LicenseGate) -> None:
    out = decided(gate, row("PMC9", None, "CC0"), row("PMC9", None, "CC0"))
    assert [(r["doc_id"], r["allowed"]) for r in out] == [("PMC:PMC9#fulltext", True)]


# traces: AC-10.1.4
def test_output_order_does_not_depend_on_input_order(gate: LicenseGate) -> None:
    rows = [row("PMC3", 3, "CC0"), row("PMC1", 1, "CC BY"), row("PMC2", 2, "CC BY-ND")]
    first = decision_rows(gate, listed(*rows))
    assert decision_rows(gate, listed(*reversed(rows))) == first

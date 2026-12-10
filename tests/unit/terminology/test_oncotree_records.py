"""Choosing the fetch record of an OncoTree release (WU23): one release is (date, canonical
sha256), so equal-canonical records are one release and different ones are a conflict."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from kras.terminology.loader import select_release_record
from kras.terminology.model import VersionConflict
from kras.terminology.oncotree import provenance_from_fetch_records

CANON_A = "a" * 64
CANON_B = "b" * 64


def rec(
    sha: str,
    *,
    version: str = "2026-11-20",
    canonical: str = CANON_A,
    at: Any = "2026-12-10T09:00:00+00:00",
) -> dict[str, Any]:
    name = f"oncotree_tumor_types_{version}.json"
    out: dict[str, Any] = {
        "file_name": name,
        "sha256": sha * 64 if len(sha) == 1 else sha,
        "identifiers": {
            "version": version,
            "api_identifier": "oncotree_" + version.replace("-", "_"),
            "canonical_sha256": canonical,
        },
    }
    if at is not ...:
        out["retrieved_at"] = at
    return out


def test_no_record_for_the_version_is_none() -> None:
    # traces: AC-0.7.2
    assert select_release_record([], "2026-11-20") is None
    assert select_release_record([rec("1", version="2026-06-01")], "2026-11-20") is None


def test_one_record_is_returned() -> None:
    # traces: AC-0.7.2
    one = rec("1")
    assert select_release_record([one], "2026-11-20") is one


def test_equal_canonical_records_pick_the_earliest_retrieval_in_any_order() -> None:
    # traces: AC-0.7.2
    early = rec("2", at="2026-12-09T08:00:00+00:00")
    late = rec("1", at="2026-12-10T08:00:00+00:00")
    other_zone = rec("3", at="2026-12-09T09:30:00+02:00")  # 07:30 UTC: the earliest
    for order in itertools.permutations([early, late, other_zone]):
        assert select_release_record(order, "2026-11-20") is other_zone


def test_the_raw_sha_breaks_a_tie_in_retrieval_time() -> None:
    # traces: AC-0.7.2
    a, b = rec("a"), rec("b")
    assert select_release_record([b, a], "2026-11-20") is a
    assert select_release_record([a, b], "2026-11-20") is a


def test_unequal_canonical_values_are_a_version_conflict() -> None:
    # traces: AC-0.7.2
    with pytest.raises(VersionConflict, match=CANON_B):
        select_release_record([rec("1"), rec("2", canonical=CANON_B)], "2026-11-20")


def test_other_versions_are_ignored_even_when_they_differ() -> None:
    # traces: AC-0.7.2
    other = rec("9", version="2026-06-01", canonical=CANON_B, at=...)
    mine = rec("1")
    assert select_release_record([other, mine], "2026-11-20") is mine


@pytest.mark.parametrize(
    "at",
    [..., None, 5, "not a date", "2026-12-10T09:00:00"],
    ids=["missing", "none", "int", "unparsable", "naive"],
)
def test_a_bad_retrieved_at_is_refused_naming_the_record(at: Any) -> None:
    # traces: AC-0.7.2
    with pytest.raises(ValueError, match="oncotree/" + "1" * 64):
        select_release_record([rec("1", at=at)], "2026-11-20")


def test_a_naive_and_an_aware_timestamp_together_are_refused() -> None:
    # traces: AC-0.7.2
    aware = rec("1")
    naive = rec("2", at="2026-12-10T09:00:00")
    with pytest.raises(ValueError, match="time zone"):
        select_release_record([aware, naive], "2026-11-20")
    with pytest.raises(ValueError, match="time zone"):
        select_release_record([naive, aware], "2026-11-20")


def test_provenance_uses_the_same_pick() -> None:
    # traces: AC-0.7.2, AC-0.7.7
    early = rec("2", at="2026-12-09T08:00:00+00:00")
    late = rec("1", at="2026-12-10T08:00:00+00:00")
    prov = provenance_from_fetch_records([late, early], "2026-11-20", "2026-12-05")
    assert prov.source_sha256 == "2" * 64
    assert prov.canonical_sha256 == CANON_A
    assert (prov.release_date, prov.api_identifier) == (
        "2026-11-20",
        "oncotree_2026_11_20",
    )
    assert (prov.oncotree_version, prov.mondo_version) == ("2026-11-20", "2026-12-05")


def test_provenance_needs_a_record_and_refuses_a_conflict() -> None:
    # traces: AC-0.7.7
    with pytest.raises(ValueError, match="no oncotree fetch record"):
        provenance_from_fetch_records([], "2026-11-20", "2026-12-05")
    with pytest.raises(VersionConflict):
        provenance_from_fetch_records(
            [rec("1"), rec("2", canonical=CANON_B)], "2026-11-20", "2026-12-05"
        )

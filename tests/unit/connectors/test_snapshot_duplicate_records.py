"""One file name with several fetch records is a conflict, never a silent pick (QA run 2, finding 2)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kras.connectors.bronze import meta_key, read_fetch_records
from kras.connectors.pubmed import SnapshotError, build_pubmed_snapshot
from kras.runner import InMemoryObjectStore

SHA_A = "a" * 64
SHA_B = "b" * 64


def record(
    number: int, sha: str, *, kind: str = "baseline", name: str | None = None
) -> dict[str, Any]:
    return {
        "source": "pubmed",
        "file_name": name or f"pubmed26n{number:04d}.xml.gz",
        "kind": kind,
        "sha256": sha,
        "identifiers": {"pubmed_year": 2026, "file_number": number},
    }


def names(*numbers: int) -> list[str]:
    return [f"pubmed26n{n:04d}.xml.gz" for n in numbers]


# traces: AC-10.1.15
def test_the_same_name_with_different_bytes_is_a_snapshot_error() -> None:
    records = [record(1, SHA_A), record(2, SHA_A), record(2, SHA_B)]
    with pytest.raises(SnapshotError) as err:
        build_pubmed_snapshot(records, parsed=names(1, 2))
    text = str(err.value)
    assert "pubmed26n0002.xml.gz" in text and SHA_A in text and SHA_B in text


# traces: AC-10.1.15
def test_the_error_does_not_depend_on_the_order_of_the_records() -> None:
    a, b = record(1, SHA_A), record(1, SHA_B)
    for records in ([a, b], [b, a]):
        with pytest.raises(SnapshotError, match=r"pubmed26n0001\.xml\.gz"):
            build_pubmed_snapshot(records, parsed=names(1))


# traces: AC-10.1.15
def test_one_file_number_under_two_names_and_checksums_is_an_error() -> None:
    records = [record(1, SHA_A), record(1, SHA_B, name="renamed.xml.gz")]
    parsed = ["pubmed26n0001.xml.gz", "renamed.xml.gz"]
    with pytest.raises(SnapshotError) as err:
        build_pubmed_snapshot(records, parsed=parsed)
    assert SHA_A in str(err.value) and SHA_B in str(err.value)
    assert "1" in str(err.value)


# traces: AC-10.1.15
def test_the_same_bytes_under_the_same_name_is_an_idempotent_rerun() -> None:
    records = [record(1, SHA_A), record(2, SHA_A), record(2, SHA_A, kind="baseline")]
    snap = build_pubmed_snapshot(records, parsed=names(1, 2))
    assert snap.baseline_files == 2 and snap.update_files == 0


# traces: AC-10.1.15
def test_the_same_bytes_under_two_numbers_is_not_a_conflict_of_this_rule() -> None:
    # equal content in two different files (distinct names and numbers) stays legal
    records = [record(1, SHA_A), record(2, SHA_A)]
    assert build_pubmed_snapshot(records, parsed=names(1, 2)).baseline_files == 2


def put(store: InMemoryObjectStore, rec: dict[str, Any]) -> None:
    store.put_if_absent(
        meta_key("pubmed", rec["sha256"], rec["file_name"]),
        json.dumps(rec).encode(),
    )


# traces: AC-10.1.15
def test_fetch_records_are_ordered_by_name_then_sha256_not_insert_order() -> None:
    recs = [
        record(2, SHA_B),
        record(2, SHA_A),
        record(1, SHA_B),
        record(1, SHA_A),
    ]
    forward, backward = InMemoryObjectStore(), InMemoryObjectStore()
    for r in recs:
        put(forward, r)
    for r in reversed(recs):
        put(backward, r)
    expected = [
        ("pubmed26n0001.xml.gz", SHA_A),
        ("pubmed26n0001.xml.gz", SHA_B),
        ("pubmed26n0002.xml.gz", SHA_A),
        ("pubmed26n0002.xml.gz", SHA_B),
    ]
    for store in (forward, backward):
        got = read_fetch_records(store, "pubmed")
        assert [(r["file_name"], r["sha256"]) for r in got] == expected

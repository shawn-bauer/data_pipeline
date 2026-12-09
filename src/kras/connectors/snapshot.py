"""Source snapshot metadata for the manifest header (AC-10.1.15; consumed by WU18).

Built from the fetch records the Bronze stages wrote (``kras.connectors.bronze``): PubMed
baseline year and last update file with deletions applied, PubTator release, ChEMBL version,
MeSH year, PMC OA file-list date. COSMIC is out of scope for Phase 0 (owner decision
2026-12-05), so the header records it as ``not used``. A source with no files has ``None``
fields (WU18 decides whether that is acceptable); a source whose files disagree (two MeSH years,
two PubTator releases) is an error, never a guess.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from kras.connectors.bronze import read_fetch_records
from kras.connectors.pubmed import PubmedSnapshot, SnapshotError, build_pubmed_snapshot
from kras.runner import ObjectStore

COSMIC_NOT_USED = "not used"


@dataclass(frozen=True)
class SourceSnapshot:
    pubmed: PubmedSnapshot | None
    pubtator_release: str | None
    chembl_version: int | None
    mesh_year: int | None
    pmc_oa_file_list_date: str | None
    cosmic: str = COSMIC_NOT_USED

    def to_header(self) -> dict[str, Any]:
        """The source part of a manifest header: flat keys, JSON-ready."""
        header: dict[str, Any] = {
            "pubmed_baseline_year": None,
            "pubmed_baseline_files": None,
            "pubmed_update_files": None,
            "pubmed_last_update_file": None,
            "pubmed_deletions_applied": False,
        }
        if self.pubmed is not None:
            header.update(self.pubmed.to_header())
        header.update(
            {
                "pubtator_release": self.pubtator_release,
                "chembl_version": (
                    None
                    if self.chembl_version is None
                    else f"ChEMBL_{self.chembl_version}"
                ),
                "cosmic_version": self.cosmic,
                "mesh_year": self.mesh_year,
                "pmc_oa_file_list_date": self.pmc_oa_file_list_date,
            }
        )
        return header


def _single(values: Iterable[Any], what: str) -> Any:
    found = set(values)
    if len(found) > 1:
        raise SnapshotError(f"{what} differ between files: {sorted(map(str, found))}")
    return found.pop() if found else None


# traces: AC-10.1.15
def collect_snapshot(
    store: ObjectStore, *, parsed_pubmed: Collection[str]
) -> SourceSnapshot:
    """Read the fetch records and build the snapshot. ``parsed_pubmed``: names of the PubMed
    files whose parse output exists (their deletions are applied)."""
    pubmed_records = read_fetch_records(store, "pubmed")
    pubtator = read_fetch_records(store, "pubtator")
    chembl = read_fetch_records(store, "chembl")
    mesh = read_fetch_records(store, "mesh")
    pmc = [r for r in read_fetch_records(store, "pmc_oa") if r["kind"] == "file-list"]
    return SourceSnapshot(
        pubmed=(
            build_pubmed_snapshot(pubmed_records, parsed=parsed_pubmed)
            if pubmed_records
            else None
        ),
        pubtator_release=_single((r["release"] for r in pubtator), "PubTator releases"),
        chembl_version=_single(
            (_ident(r, "chembl_version") for r in chembl), "ChEMBL versions"
        ),
        mesh_year=_single((_ident(r, "mesh_year") for r in mesh), "MeSH years"),
        pmc_oa_file_list_date=_single(
            (_ident(r, "list_date") for r in pmc), "PMC OA file-list dates"
        ),
    )


def _ident(record: Mapping[str, Any], key: str) -> Any:
    return record["identifiers"][key]

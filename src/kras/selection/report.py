"""The selection report: per-path counts and overlap (WU18; AC-10.1.9).

Computed from a manifest and its counters only, so the same manifest gives the same report
bytes (no clock, no run ID). Counts cover the corpus entries; control documents are counted
separately and belong to no path.

``not_selected`` is the manifest's counters. ``excluded_outside_window`` and
``excluded_no_year`` count every live PubMed record outside the date window or without a
year, whether or not a path would have selected it (the year is checked before any path runs).
They are not "selected but dropped" counts.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.selection.manifest import Manifest
from kras.selection.paths import ALL_PATHS, PATH2_PATHS

REPORT_FORMAT = 1


@dataclass(frozen=True)
class SelectionReport:
    record: dict[str, Any]

    def to_bytes(self) -> bytes:
        return canonical_bytes(self.record) + b"\n"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.to_bytes()).hexdigest()

    def render(self) -> str:
        """A short plain-text view for people (derived from the record, same determinism)."""
        r = self.record
        lines = [
            f"Corpus: {r['corpus_size']} documents, control sample: {r['control_size']}",
            "Per path:",
            *(f"  {p}: {n}" for p, n in r["per_path"].items()),
            "Overlap (exact combinations):",
            *(f"  {' + '.join(o['paths'])}: {o['count']}" for o in r["overlap"]),
            f"Found only by title/abstract/MeSH (Path 2): {r['path2_only']}",
        ]
        return "\n".join(lines) + "\n"


# traces: AC-10.1.9
def build_report(manifest: Manifest) -> SelectionReport:
    """Per-path counts and the overlap between paths for ``manifest``."""
    corpus = manifest.corpus()
    per_path = {p: sum(p in e.paths for e in corpus) for p in ALL_PATHS}
    exact = Counter(e.paths for e in corpus)
    pairs = {
        f"{a}+{b}": sum(a in e.paths and b in e.paths for e in corpus)
        for a, b in combinations(ALL_PATHS, 2)
    }
    species = Counter(t for e in corpus for t in e.species)
    fulltext = Counter(
        "none"
        if e.fulltext is None
        else ("allowed" if e.fulltext["allowed"] else "refused")
        for e in corpus
    )
    header = manifest.header
    record: dict[str, Any] = {
        "type": "selection_report",
        "report_format": REPORT_FORMAT,
        "manifest_sha256": manifest.sha256,
        "selection_parameters_digest": header["selection_parameters_digest"],
        "term_list_version": header["term_list_version"],
        "corpus_size": len(corpus),
        "control_size": len(manifest.control()),
        "per_path": per_path,
        "overlap": [
            {"paths": list(paths), "count": count}
            for paths, count in sorted(
                exact.items(), key=lambda kv: (len(kv[0]), kv[0])
            )
        ],
        "pairwise_overlap": pairs,
        "path2_only": sum(
            bool(e.paths) and set(e.paths) <= PATH2_PATHS for e in corpus
        ),
        "species": {str(t): n for t, n in sorted(species.items())},
        "no_species_detected": sum(not e.species for e in corpus),
        "fulltext": {k: fulltext.get(k, 0) for k in ("allowed", "refused", "none")},
        "not_selected": dict(manifest.stats),
    }
    return SelectionReport(record)

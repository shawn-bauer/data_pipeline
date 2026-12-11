"""The Path-2-only precision sample and its precision computation (WU18; AC-10.1.14).

AC-10.1.14: the owner judges a random sample of 100 (``selection.path2_precision_sample_size``)
records found only by the title, abstract and MeSH path, and selection precision is reported
against ``selection.path2_precision_min`` (0.80). Below that, the path's terms are tightened
before the Phase 1 run.

**The owner's judgement is a manual check, and this code never makes it.** There is no function
here that produces a judgement; ``compute_precision`` refuses incomplete, duplicate or foreign
judgements, so a number can only come from real, complete input.

The manual procedure (draw, sheet, judgement file, computation, what to do below the
threshold, known false-positive risks) is in ``docs/runbooks/checks.md``, section "Path 2
precision check".

The draw is a seeded ranking (``kras.selection.control_sample.draw``), so the same manifest and
seed give the same sample. If fewer Path-2-only records exist than the configured size, all of
them are sampled and the sheet says so.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.selection.control_sample import PRECISION_SEED, draw
from kras.selection.manifest import Manifest, ManifestEntry
from kras.selection.paths import PATH2_PATHS

PRECISION_LABEL = "path2-precision"
_JUDGEMENT_KEYS = frozenset({"pmid", "relevant", "judge", "judged_on"})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PLACES = Decimal("0.0001")


class JudgementError(ValueError):
    """The judgements are missing, duplicated, malformed or not about the sample."""


@dataclass(frozen=True)
class PrecisionSample:
    seed: int
    requested: int
    pool_size: int
    pmids: tuple[int, ...]
    manifest_sha256: str

    @property
    def short(self) -> bool:
        """Fewer records existed than the configured sample size."""
        return len(self.pmids) < self.requested


# traces: AC-10.1.14, AC-11.1.1
def precision_settings(cfg: LoadedConfig) -> tuple[int, Decimal]:
    """Sample size and minimum precision, read from ``selection.path2_precision_sample_size``
    and ``selection.path2_precision_min`` (configurable; the seed is a code constant)."""
    return (
        int(cfg.get("selection.path2_precision_sample_size")),
        Decimal(cfg.get("selection.path2_precision_min")),
    )


def path2_only(manifest: Manifest) -> tuple[ManifestEntry, ...]:
    """Corpus entries found by Path 2 and by no other path."""
    return tuple(
        e for e in manifest.corpus() if e.paths and set(e.paths) <= PATH2_PATHS
    )


# traces: AC-10.1.14
def draw_precision_sample(
    manifest: Manifest, *, size: int, seed: int = PRECISION_SEED
) -> PrecisionSample:
    """A seeded random sample of ``size`` Path-2-only records (all of them if fewer exist)."""
    if size < 1:
        raise ValueError("the precision sample size must be at least 1")
    pool = [e.pmid for e in path2_only(manifest)]
    k = min(size, len(pool))
    return PrecisionSample(
        seed,
        size,
        len(pool),
        tuple(draw(pool, k, seed=seed, label=PRECISION_LABEL)),
        manifest.sha256,
    )


# traces: AC-10.1.14
def sample_sheet(
    sample: PrecisionSample,
    manifest: Manifest,
    citations: Iterable[Mapping[str, Any]],
) -> bytes:
    """The sheet the owner reads: a header and one item per sampled record, from the live
    citations. A sampled record with no citation is an error."""
    wanted = set(sample.pmids)
    rows = {int(c["pmid"]): c for c in citations if int(c["pmid"]) in wanted}
    missing = sorted(wanted - set(rows))
    if missing:
        raise JudgementError(f"no citation for sampled PMIDs {missing[:5]}")
    entries = {e.pmid: e for e in manifest.corpus()}
    lines = [
        {
            "type": "header",
            "seed": sample.seed,
            "requested": sample.requested,
            "drawn": len(sample.pmids),
            "pool_size": sample.pool_size,
            "short_sample": sample.short,
            "manifest_sha256": sample.manifest_sha256,
        }
    ]
    for pmid in sample.pmids:
        row = rows[pmid]
        lines.append(
            {
                "type": "item",
                "pmid": pmid,
                "title": row["title"]["text"],
                "abstract": "\n".join(
                    p["text"] for p in row["abstract"]["parts"] if p["text"]
                ),
                "paths": list(entries[pmid].paths),
                "species": list(entries[pmid].species),
            }
        )
    return b"".join(canonical_bytes(x) + b"\n" for x in lines)


@dataclass(frozen=True)
class Judgement:
    pmid: int
    relevant: bool
    judge: str
    judged_on: str


# traces: AC-10.1.14
def parse_judgements(data: bytes) -> list[Judgement]:
    """The owner's judgement file (see the module docstring). Strict: unknown keys, a
    non-boolean ``relevant``, an empty judge or a bad date are errors."""
    out: list[Judgement] = []
    for n, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise JudgementError(f"line {n}: not JSON") from exc
        if not isinstance(row, dict) or set(row) != _JUDGEMENT_KEYS:
            raise JudgementError(
                f"line {n}: expected exactly {sorted(_JUDGEMENT_KEYS)}"
            )
        pmid, relevant = row["pmid"], row["relevant"]
        judge, on = row["judge"], row["judged_on"]
        if isinstance(pmid, bool) or not isinstance(pmid, int):
            raise JudgementError(f"line {n}: pmid must be an integer")
        if not isinstance(relevant, bool):
            raise JudgementError(f"line {n}: relevant must be true or false")
        if not isinstance(judge, str) or not judge.strip():
            raise JudgementError(f"line {n}: judge is empty")
        if not isinstance(on, str) or not _DATE.fullmatch(on):
            raise JudgementError(f"line {n}: judged_on must be YYYY-MM-DD")
        try:
            date.fromisoformat(on)
        except ValueError as exc:
            raise JudgementError(f"line {n}: judged_on is not a date") from exc
        out.append(Judgement(pmid, relevant, judge.strip(), on))
    return out


@dataclass(frozen=True)
class PrecisionResult:
    judged: int
    relevant: int
    precision: Decimal
    minimum: Decimal
    meets_minimum: bool

    def to_record(self) -> dict[str, Any]:
        return {
            "judged": self.judged,
            "relevant": self.relevant,
            "precision": self.precision,
            "minimum": self.minimum,
            "meets_minimum": self.meets_minimum,
            "action": (
                "none"
                if self.meets_minimum
                else "tighten the Path 2 terms before the Phase 1 run (AC-10.1.14)"
            ),
        }


# traces: AC-10.1.14
def compute_precision(
    sample: PrecisionSample, judgements: Iterable[Judgement], *, minimum: Decimal
) -> PrecisionResult:
    """Precision of the sample: relevant / judged, against ``minimum`` (compared exactly; the
    reported value is rounded to four places). Every sampled record must be judged exactly
    once and nothing else may be judged."""
    given = list(judgements)
    seen: set[int] = set()
    for j in given:
        if j.pmid in seen:
            raise JudgementError(f"PMID {j.pmid} is judged more than once")
        seen.add(j.pmid)
    sampled = set(sample.pmids)
    if seen - sampled:
        raise JudgementError(
            f"judged PMIDs not in the sample: {sorted(seen - sampled)[:5]}"
        )
    if sampled - seen:
        raise JudgementError(f"sampled PMIDs not judged: {sorted(sampled - seen)[:5]}")
    if not given:
        raise JudgementError("there is nothing to judge: the sample is empty")
    relevant = sum(j.relevant for j in given)
    exact = Fraction(relevant, len(given))
    shown = (Decimal(relevant) / Decimal(len(given))).quantize(_PLACES, ROUND_HALF_EVEN)
    return PrecisionResult(
        len(given), relevant, shown, minimum, exact >= Fraction(minimum)
    )

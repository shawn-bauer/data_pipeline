"""The control sample of non-KRAS oncology documents (WU18; AC-10.1.2, AC-10.1.15).

Owner decision 2026-12-05: the sample has exactly ``round(0.05 x N)`` documents, where ``N`` is
the number of documents in the selected corpus (control documents not counted), drawn with the
recorded seed. Rounding is half up (``N = 10`` gives 1, not banker's 0), done in integers.

The draw is a ranking, not a PRNG stream: each candidate gets ``sha256("<label>:<seed>:<pmid>")``
and the ``k`` smallest hashes are taken. The result depends only on the seed, the label and the
set of candidates (never their order, the Python version or earlier draws), and a bigger ``k``
keeps the smaller sample as a prefix. The same function draws the Path-2 precision sample under
its own label.

If the pool has fewer documents than the sample needs, the draw fails: a smaller sample would
silently break "about 5%".
"""

from __future__ import annotations

import hashlib
import heapq
from collections.abc import Iterable
from dataclasses import dataclass

CONTROL_FRACTION_DENOMINATOR = 20  # 5% = 1/20
CONTROL_SEED = 20261210  # recorded in every manifest header (AC-10.1.15)
PRECISION_SEED = 20261211  # Path-2 precision sample; also in the header (2026-12-11)
CONTROL_LABEL = "control"
_HALF_UP = CONTROL_FRACTION_DENOMINATOR // 2


class ControlSampleError(ValueError):
    """The control sample cannot be drawn as specified."""


# traces: AC-10.1.2
def control_size(corpus_size: int) -> int:
    """``round(0.05 x corpus_size)``, half up, in integer arithmetic."""
    if corpus_size < 0:
        raise ValueError("corpus size cannot be negative")
    return (corpus_size + _HALF_UP) // CONTROL_FRACTION_DENOMINATOR


def rank_key(label: str, seed: int, pmid: int) -> bytes:
    return hashlib.sha256(f"{label}:{seed}:{pmid}".encode()).digest()


def draw(pmids: Iterable[int], k: int, *, seed: int, label: str) -> list[int]:
    """The ``k`` PMIDs with the smallest ranking hash, ascending. Duplicates are one candidate."""
    pool = pmids if isinstance(pmids, set | frozenset) else set(pmids)
    if k < 0:
        raise ValueError("sample size cannot be negative")
    if k > len(pool):
        raise ControlSampleError(
            f"cannot draw {k} documents from a pool of {len(pool)}"
        )
    # nsmallest keeps only k hashes at a time (sorting with a key would hold one per member);
    # the hashes are distinct, so the k smallest are the same as before
    return sorted(heapq.nsmallest(k, pool, key=lambda p: rank_key(label, seed, p)))


@dataclass(frozen=True)
class ControlSample:
    seed: int
    corpus_size: int
    pool_size: int
    pmids: tuple[int, ...]

    @property
    def size(self) -> int:
        return len(self.pmids)

    def header(self) -> dict[str, object]:
        """The control-sample part of the manifest header (AC-10.1.15)."""
        return {
            "seed": self.seed,
            "fraction": f"1/{CONTROL_FRACTION_DENOMINATOR}",
            "rounding": "half-up",
            "corpus_size": self.corpus_size,
            "pool_size": self.pool_size,
            "size": self.size,
        }


# traces: AC-10.1.2, AC-10.1.15
def draw_control_sample(
    pool: Iterable[int], corpus_size: int, *, seed: int = CONTROL_SEED
) -> ControlSample:
    """Draw exactly ``control_size(corpus_size)`` documents from ``pool``."""
    members = pool if isinstance(pool, set | frozenset) else set(pool)
    k = control_size(corpus_size)
    return ControlSample(
        seed,
        corpus_size,
        len(members),
        tuple(draw(members, k, seed=seed, label=CONTROL_LABEL)),
    )

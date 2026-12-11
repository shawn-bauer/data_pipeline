"""The control sample: exact size, recorded seed, determinism (AC-10.1.2, AC-10.1.15).

Owner decision 2026-12-05 (half-up rounding approved 2026-12-10): exactly ``round(0.05 x N)``
documents, drawn with the recorded seed. The golden file is ``baselines/control_sample.json``;
regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import json
import os
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from kras.selection.control_sample import (
    CONTROL_SEED,
    ControlSampleError,
    control_size,
    draw,
    draw_control_sample,
)
from kras.selection.manifest import Manifest
from tests.support import selection_files as sf

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).parent / "baselines" / "control_sample.json"


@pytest.fixture(scope="module")
def manifest(tmp_path_factory: pytest.TempPathFactory) -> Manifest:
    return sf.build(sf.build_world(tmp_path_factory.mktemp("raw")))


def expected_size(n: int) -> int:
    """round(0.05 x n), half up, by an independent route (Decimal)."""
    return int((Decimal(n) * Decimal("0.05")).quantize(Decimal(1), ROUND_HALF_UP))


# traces: AC-10.1.2
@pytest.mark.parametrize(
    "n", [0, 1, 9, 10, 11, 19, 20, 21, 29, 30, 100, 101, 1999, 2000]
)
def test_size_is_exactly_round_of_five_percent_half_up(n: int) -> None:
    assert control_size(n) == expected_size(n)


# traces: AC-10.1.2
def test_the_edge_cases_the_owner_named() -> None:
    assert [control_size(n) for n in (0, 10, 20, 30)] == [0, 1, 1, 2]
    with pytest.raises(ValueError, match="negative"):
        control_size(-1)


# traces: AC-10.1.2
@pytest.mark.parametrize("n", [0, 10, 20, 30, 95, 250])
def test_the_sample_has_exactly_that_many_documents(n: int) -> None:
    pool = range(10_000, 10_400)
    sample = draw_control_sample(pool, n)
    assert sample.size == expected_size(n) == len(set(sample.pmids))
    assert set(sample.pmids) <= set(pool)
    assert sample.header()["size"] == sample.size and sample.seed == CONTROL_SEED


# traces: AC-10.1.2, AC-10.1.15
def test_same_seed_same_sample_whatever_the_order_other_seed_other_sample() -> None:
    pool = list(range(500, 900))
    a = draw_control_sample(pool, 200)
    b = draw_control_sample(reversed(pool), 200)
    c = draw_control_sample(pool, 200, seed=CONTROL_SEED + 1)
    assert a == b and a.pmids == b.pmids
    assert a.pmids != c.pmids and c.seed == CONTROL_SEED + 1
    # ranking, not a stream: a smaller draw is a prefix-subset of a larger one
    small = set(draw(pool, 5, seed=CONTROL_SEED, label="control"))
    large = set(draw(pool, 10, seed=CONTROL_SEED, label="control"))
    assert small <= large
    # the label separates independent draws
    first = draw(pool, 10, seed=1, label="control")
    assert first != draw(pool, 10, seed=1, label="other")
    # duplicates in the pool are one candidate
    assert draw_control_sample(pool + pool, 200).pmids == a.pmids


# traces: AC-10.1.2
def test_a_pool_that_is_too_small_fails_instead_of_drawing_fewer() -> None:
    with pytest.raises(ControlSampleError, match="pool of 3"):
        draw_control_sample([1, 2, 3], 100)
    assert draw_control_sample([], 0).pmids == ()


# traces: AC-10.1.2
def test_the_manifest_has_round_five_percent_labelled_control_documents(
    manifest: Manifest,
) -> None:
    corpus, control = manifest.corpus(), manifest.control()
    assert len(corpus) == 20 and len(control) == expected_size(20) == 1
    assert all(e.role == "control" and e.paths == () for e in control)
    chosen = {p for e in corpus for p in e.pmids}
    assert not chosen & {e.pmid for e in control}
    # not a KRAS, G12C, ChEMBL-document or deleted record; oncology and in the window
    banned = {sf.G12C, sf.UNFLAGGED_DOC, sf.DELETED, sf.OLD, sf.NO_YEAR}
    assert not banned & {e.pmid for e in control}
    # the pool: the MEK record and six generic oncology records (the family-RAS record is
    # RAS evidence and not eligible: owner decision 2026-12-11)
    assert manifest.stats["control_pool"] == 7
    assert sf.FAMILY not in {e.pmid for e in manifest.control()}
    sample_header: dict[str, object] = dict(manifest.header["control_sample"])
    assert sample_header["seed"] == CONTROL_SEED


# traces: AC-10.1.2, AC-10.1.15
def test_control_sample_matches_the_baseline(manifest: Manifest) -> None:
    record = {
        "header": manifest.header["control_sample"],
        "pmids": [e.pmid for e in manifest.control()],
    }
    # a one-item list: the harness diff tool reads a JSON list of objects
    text = json.dumps([record], indent=2, sort_keys=True) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")

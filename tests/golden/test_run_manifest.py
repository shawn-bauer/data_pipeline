"""Golden run manifest (AC-11.5.4, AC-11.1.2): a fixed run over the pinned config produces
byte-identical manifest, output and dead-letter objects.

Regenerate deliberately with ``KRAS_UPDATE_GOLDEN=1 uv run pytest tests/golden/test_run_manifest.py``
and review the diff; the pinned config version inside the file is the D-2 pinned literal.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REPO_ROOT, load
from tests.unit.runner.conftest import TickClock

pytestmark = pytest.mark.golden

PINNED = REPO_ROOT / "tests" / "fixtures" / "config_pinned"
GOLDEN = Path(__file__).parent / "baselines" / "run_manifest.json"


def parse(item: Item) -> bytes:
    if item.data == b"bad":
        raise ValueError("cannot parse bad")
    return item.data.upper()


def test_run_manifest_matches_golden(tmp_path: Path) -> None:
    # traces: AC-11.5.4, AC-11.1.2
    # Copied outside the repository so the VCS stamp does not depend on the checkout.
    config = tmp_path / "config"
    shutil.copytree(PINNED, config)
    cfg = load(FakeWorld(), config)
    store = InMemoryObjectStore()
    runner = PipelineRunner(
        store, cfg, clock=TickClock(), new_run_id=lambda: "run-golden-001"
    )
    stage = Stage(
        "parse", "1", parse, config_keys=("operations.full_reindex_chunk_fraction",)
    )
    items = [Item("PMID:2", b"beta"), Item("PMID:1", b"alpha"), Item("PMID:3", b"bad")]
    runner.run_stage(stage, items)
    actual = {k: store.objects[k].decode("utf-8") for k in sorted(store.objects)}
    text = json.dumps(actual, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("KRAS_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")

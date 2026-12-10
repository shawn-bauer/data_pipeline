"""Only the OncoTree connector may switch the Downloader into cap mode (WU23): every other
connector keeps the WU16 rule that a download with neither md5 nor Content-Length is refused."""

from __future__ import annotations

import inspect
from pathlib import Path

from kras.connectors.fetch import Downloader

SRC = Path(__file__).resolve().parents[3] / "src" / "kras"
NAME = "unverified_length_cap"


def test_only_fetch_and_the_oncotree_connector_mention_the_cap_option() -> None:
    # traces: AC-0.7.2
    users = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if NAME in p.read_text(encoding="utf-8")
    }
    assert users == {"connectors/fetch.py", "connectors/oncotree.py"}


def test_the_oncotree_connector_passes_the_cap_in_exactly_one_call() -> None:
    # traces: AC-0.7.2
    text = (SRC / "connectors" / "oncotree.py").read_text(encoding="utf-8")
    assert text.count(f"{NAME}=") == 1
    assert f"{NAME}=TUMOR_TYPES_CAP" in text


def test_the_cap_option_defaults_to_off() -> None:
    # traces: AC-0.7.2
    param = inspect.signature(Downloader.download).parameters[NAME]
    assert param.default is None
    assert param.kind is inspect.Parameter.KEYWORD_ONLY

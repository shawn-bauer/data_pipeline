"""D-6 inventory: schema/inventory agreement, P2 exclusion, marker sync against the real
design.md, and proof that the loader never reads the inventory (audit hook)."""

from __future__ import annotations

import copy
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from kras.config import schema
from kras.config.loader import read_raw
from kras.config.types import SchemaError
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import (
    REAL_CONFIG,
    REAL_DESIGN,
    REAL_INVENTORY,
    copy_config,
    load,
)

pytestmark = pytest.mark.unit

PHASES = {"P0", "P1", "P2"}
SOURCES = {"marker", "prose"}
COLUMNS = {"key", "anchor", "default", "phase", "source"}


def inventory() -> dict[str, Any]:
    with REAL_INVENTORY.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    return data


def rows() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = inventory()["key"]
    return result


# ------------------------------------------------------------------ row shape and phases


def test_every_row_has_the_columns_and_a_valid_phase_and_source() -> None:
    # traces: AC-11.1.1
    assert rows()
    for row in rows():
        assert COLUMNS <= set(row) <= COLUMNS | {"note"}, row
        assert row["phase"] in PHASES, row
        assert row["source"] in SOURCES, row
        assert all(isinstance(row[c], str) and row[c] for c in COLUMNS), row


def test_no_duplicate_rows() -> None:
    pairs = [(r["key"], r["anchor"]) for r in rows()]
    assert len(pairs) == len(set(pairs))


# ------------------------------------------------------------- schema <-> inventory (D-6)


def keys_in_phase(*phases: str) -> set[str]:
    return {r["key"] for r in rows() if r["phase"] in phases}


def test_every_p0_and_p1_inventory_key_is_in_the_schema_and_every_schema_key_has_a_row() -> (
    None
):
    # traces: AC-11.1.1
    assert keys_in_phase("P0", "P1") == set(schema.field_paths())


def test_no_p2_key_is_in_the_schema() -> None:
    # traces: AC-11.1.1
    p2 = keys_in_phase("P2")
    assert p2, "the inventory documents at least one P2 row"
    schema_paths = set(schema.field_paths())
    for key in p2:
        assert key not in schema_paths
        assert not any(
            p == key or p.startswith(key + ".") or key.startswith(p + ".")
            for p in schema_paths
        )


def test_p2_key_in_config_is_an_unknown_key() -> None:
    # traces: AC-11.1.1
    raw = copy.deepcopy(read_raw(REAL_CONFIG)[0])
    raw["access"]["agent_service_role"] = {"permissions": []}
    with pytest.raises(SchemaError, match="access.agent_service_role: unknown key"):
        schema.validate_config(raw)


def test_config_carries_a_value_for_every_p0_and_p1_key() -> None:
    # traces: AC-11.1.1
    raw = read_raw(REAL_CONFIG)[0]
    for path in keys_in_phase("P0", "P1"):
        node: Any = raw
        for segment in path.split("."):
            assert segment in node, f"config/ lacks {path}"
            node = node[segment]


@pytest.mark.parametrize("path", sorted(schema.field_paths()))
def test_loader_refuses_start_when_any_required_key_is_missing(path: str) -> None:
    # traces: AC-11.1.1
    raw = copy.deepcopy(read_raw(REAL_CONFIG)[0])
    node = raw
    *parents, leaf = path.split(".")
    for segment in parents:
        node = node[segment]
    del node[leaf]
    with pytest.raises(SchemaError, match=re.escape(f"{path}: missing required key")):
        schema.validate_config(raw)


def test_design_defaults_are_what_config_carries() -> None:
    """Spot checks that config/ holds the design's documented defaults (OC-2, AC-10.2.2)."""
    cfg = load(FakeWorld(), REAL_CONFIG)
    assert cfg.get("selection.date_window_start_year") == 2013
    assert (
        str(cfg.get("budgets.batch_usd")) == "80"
        and str(cfg.get("budgets.interactive_usd")) == "20"
    )
    assert str(cfg.get("budgets.backfill_cap_usd")) == "800"
    assert cfg.get("budgets.backfill_approval")["approved"] is False
    assert cfg.get("retrieval.rrf_k") == 60
    assert cfg.get("guardrails.verbatim_copy_max_run_tokens") == 12
    assert cfg.get("selection.cost_model_sample_size") == 200
    assert set(cfg.get("access.roles")) == {
        "Reader",
        "Analyst",
        "Curator",
        "Curation lead",
        "Administrator",
    }
    assert "view_excerpts" in cfg.get("access.roles.Curator.permissions")
    assert "view_excerpts" in cfg.get("access.roles.Curation lead.permissions")
    assert "view_excerpts" not in cfg.get("access.roles.Analyst.permissions")


# ------------------------------------------------------------ marker sync against design.md


@dataclass(frozen=True)
class Marker:
    line: int
    col: int
    heading: str
    ac: str | None
    preceding: str


@dataclass
class Design:
    markers: list[Marker]
    sections: dict[
        str, list[str]
    ]  # heading text -> text of each section with that heading
    ac_lines: dict[str, str]


_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*$")
_AC_LINE = re.compile(r"^- \[(AC-[0-9.]+)\]")
_MARKER = re.compile(
    r"\(configurable"
)  # italic *(configurable)* and plain (configurable)


def parse_design(text: str) -> Design:
    markers: list[Marker] = []
    sections: dict[str, list[str]] = {}
    ac_lines: dict[str, str] = {}
    heading = ""
    buffer: list[str] = []
    in_fence = False

    def flush() -> None:
        if heading:
            sections.setdefault(heading, []).append("\n".join(buffer))

    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            flush()
            heading, buffer = m.group(1), []
        else:
            buffer.append(line)
        ac = _AC_LINE.match(line)
        if ac:
            ac_lines[ac.group(1)] = line
        for hit in _MARKER.finditer(line):
            markers.append(
                Marker(
                    number,
                    hit.start(),
                    heading,
                    ac.group(1) if ac else None,
                    line[: hit.start()].rstrip(" *"),
                )
            )
    flush()
    return Design(markers, sections, ac_lines)


def split_anchor(anchor: str) -> tuple[str, str]:
    locator, sep, rest = anchor.partition(' :: "')
    assert sep and rest.endswith('"'), f"bad anchor {anchor!r}"
    return locator, rest[:-1]


def claims(marker: Marker, anchor: str) -> bool:
    locator, phrase = split_anchor(anchor)
    where = marker.ac if marker.ac else marker.heading
    return where == locator and marker.preceding.endswith(phrase)


@pytest.fixture(scope="module")
def design() -> Design:
    return parse_design(REAL_DESIGN.read_text(encoding="utf-8"))


def test_the_parser_finds_markers_in_both_italic_and_plain_forms(
    design: Design,
) -> None:
    text = REAL_DESIGN.read_text(encoding="utf-8")
    assert len(design.markers) == len(_MARKER.findall(text)) > 20
    assert any(
        text.splitlines()[m.line - 1][m.col - 1] == "*" for m in design.markers
    )  # italic
    assert any(
        text.splitlines()[m.line - 1][m.col - 1] == " " for m in design.markers
    )  # plain


def test_every_configurable_marker_is_claimed_and_the_counts_match(
    design: Design,
) -> None:
    # traces: AC-11.1.1
    inv = inventory()
    marker_rows = [r for r in inv["key"] if r["source"] == "marker"]
    metas = inv["meta_marker"]

    claimed_by_rows: dict[int, list[str]] = {}
    for row in marker_rows:
        hits = [i for i, m in enumerate(design.markers) if claims(m, row["anchor"])]
        assert (
            len(hits) == 1
        ), f"marker row {row['key']} / {row['anchor']} claims {len(hits)} markers"
        claimed_by_rows.setdefault(hits[0], []).append(row["key"])

    claimed_by_meta: set[int] = set()
    for meta in metas:
        hits = [i for i, m in enumerate(design.markers) if claims(m, meta["anchor"])]
        assert (
            len(hits) == 1
        ), f"meta marker {meta['anchor']} claims {len(hits)} markers"
        assert (
            hits[0] not in claimed_by_rows
        ), "a marker is either a value or a meta marker"
        claimed_by_meta.add(hits[0])

    unclaimed = [
        (m.line, m.preceding[-40:])
        for i, m in enumerate(design.markers)
        if i not in claimed_by_rows and i not in claimed_by_meta
    ]
    assert (
        not unclaimed
    ), f"(configurable markers without an inventory anchor: {unclaimed}"
    assert len(design.markers) == len(claimed_by_rows) + len(claimed_by_meta)


def test_a_marker_without_an_anchor_would_fail_the_sync(design: Design) -> None:
    # traces: AC-11.1.1
    """Mutation check: drop one marker row and the claim count no longer reaches the total."""
    marker_rows = [r for r in rows() if r["source"] == "marker"]
    victim = marker_rows[0]
    remaining = [
        r for r in marker_rows if r is not victim and r["anchor"] != victim["anchor"]
    ]
    claimed = {
        i
        for r in remaining
        for i, m in enumerate(design.markers)
        if claims(m, r["anchor"])
    }
    meta_claimed = {
        i
        for meta in inventory()["meta_marker"]
        for i, m in enumerate(design.markers)
        if claims(m, meta["anchor"])
    }
    assert len(claimed) + len(meta_claimed) < len(design.markers)


def test_prose_anchors_resolve_in_the_design(design: Design) -> None:
    # traces: AC-11.1.1
    for row in (r for r in rows() if r["source"] == "prose"):
        locator, phrase = split_anchor(row["anchor"])
        if locator.startswith("AC-"):
            assert locator in design.ac_lines, row["anchor"]
            assert phrase in design.ac_lines[locator], row["anchor"]
        else:
            assert locator in design.sections, f"no heading {locator!r}"
            assert any(phrase in body for body in design.sections[locator]), row[
                "anchor"
            ]


def test_prose_list_from_d6_is_covered() -> None:
    # traces: AC-11.1.1
    keys = {r["key"] for r in rows()}
    for expected in (
        "selection.license_allowlist",
        "selection.date_window_start_year",
        "access.roles",
        "budgets.monthly_total_cap_usd",
        "budgets.backfill_cap_usd",
        "budgets.backfill_approval",
        "review.tier1_priority_min",
        "scoring.priority_weights",
        "verification.back_extraction_agreement_min",
        "display.policy",
        "fact_types.priority",
        "fact_types.high_impact",
        "quality.plausibility",
        "review.qc_double_review_rate",
        "retrieval.rrf_k",
        "retrieval.support_check_enabled",
        "guardrails.limitations_notice",
        "pricing.models",
        "pricing.currency",
    ):
        assert expected in keys, expected


# --------------------------------------------------------- the loader never reads the inventory

_RECORDING = False
_OPENED: list[str] = []


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if _RECORDING and event == "open" and args and isinstance(args[0], str | bytes):
        path = args[0]
        _OPENED.append(
            path.decode(errors="replace") if isinstance(path, bytes) else path
        )


sys.addaudithook(_hook)  # cannot be removed, so it only records while the flag is set


def record_opens(fn: Any) -> list[str]:
    global _RECORDING  # noqa: PLW0603
    _OPENED.clear()
    _RECORDING = True
    try:
        fn()
    finally:
        _RECORDING = False
    return list(_OPENED)


@pytest.fixture
def repo_layout(tmp_path: Path) -> tuple[Path, Path]:
    """tmp/config plus tmp/docs/specs/kras-knowledge/config-inventory.toml, as in the repo."""
    config = copy_config(tmp_path)
    inv = tmp_path / "docs" / "specs" / "kras-knowledge" / "config-inventory.toml"
    inv.parent.mkdir(parents=True)
    shutil.copy(REAL_INVENTORY, inv)
    return config, inv


def test_loader_never_opens_the_inventory(repo_layout: tuple[Path, Path]) -> None:
    # traces: AC-11.1.1
    config, inv = repo_layout
    opened = record_opens(lambda: load(FakeWorld(), config))
    assert any(
        p.endswith("access.toml") for p in opened
    ), "the hook must see the loader's opens"
    assert not [p for p in opened if p.endswith("config-inventory.toml")]
    # The hook is not vacuous: opening the inventory inside the flagged region is recorded.
    assert any(
        p.endswith("config-inventory.toml")
        for p in record_opens(lambda: inv.read_bytes())
    )


def test_editing_the_inventory_default_column_leaves_config_version_unchanged(
    repo_layout: tuple[Path, Path],
) -> None:
    # traces: AC-11.1.1
    config, inv = repo_layout
    before = load(FakeWorld(), config)
    text = inv.read_text(encoding="utf-8")
    edited = re.sub(r'default = "[^"]*"', 'default = "EDITED"', text)
    assert edited != text
    inv.write_text(edited, encoding="utf-8")
    after = load(FakeWorld(), config)
    assert after.version == before.version
    assert dict(after.audit_versions) == dict(before.audit_versions)

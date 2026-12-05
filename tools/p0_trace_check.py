#!/usr/bin/env python3
"""Report [P0] acceptance-criteria clauses that no test or source file traces.

Stdlib only. Clauses are the ``- [AC-x.y.z] text`` lines of the spec; a trace is a
``traces: AC-x.y.z[, AC-...]`` tag in a file under src/ or tests/.

Usage:
    p0_trace_check.py [--spec PATH] [--root DIR] [--only AC-1.1.1,AC-2.5.1]
                      [--unit WU1] [--strict]

Report mode (default) always exits 0. ``--strict`` exits 1 when any selected clause is
untraced. ``--only`` and ``--unit`` narrow the selection (both given: intersection).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable
from pathlib import Path

AC_ID = re.compile(r"\[(AC-\d+(?:\.\d+)*)\]")
AC_REF = re.compile(r"AC-\d+(?:\.\d+)*")
CLAUSE_LINE = re.compile(r"^\s*-\s*\[(AC-\d+(?:\.\d+)*)\]\s*(.*)$")
TRACE_LINE = re.compile(r"\btraces:\s*(.*)$")
AC_COLUMN = 3  # ID, Description, Files, AC clauses
DEFAULT_SPEC = "docs/specs/kras-knowledge/spec.md"
SCAN_DIRS = ("src", "tests")
SCAN_SUFFIXES = {".py", ".sh", ".toml", ".md", ".yml", ".yaml", ".json"}


def parse_clauses(spec_text: str) -> dict[str, str]:
    """Return {AC id: clause text} in spec order."""
    clauses: dict[str, str] = {}
    for line in spec_text.splitlines():
        m = CLAUSE_LINE.match(line)
        if m:
            clauses.setdefault(m.group(1), m.group(2).strip())
    return clauses


def parse_unit_clauses(spec_text: str) -> dict[str, set[str]]:
    """Return {WUn: AC ids} from the ``## Work units`` table (4th column)."""
    units: dict[str, set[str]] = {}
    in_table = False
    for line in spec_text.splitlines():
        if line.startswith("## "):
            in_table = line.strip().lower() == "## work units"
            continue
        if not in_table or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) <= AC_COLUMN or not re.fullmatch(r"WU\d+", cells[0]):
            continue
        units[cells[0]] = set(AC_REF.findall(cells[AC_COLUMN]))
    return units


def collect_traces(root: Path, scan_dirs: Iterable[str] = SCAN_DIRS) -> set[str]:
    """Return every AC id named in a ``traces:`` tag under the scan directories."""
    found: set[str] = set()
    for name in scan_dirs:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
                continue
            if "__pycache__" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for line in text.splitlines():
                m = TRACE_LINE.search(line)
                if m:
                    found.update(AC_REF.findall(m.group(1)))
    return found


def select(
    clauses: dict[str, str],
    units: dict[str, set[str]],
    only: list[str] | None,
    unit: str | None,
) -> list[str]:
    """Return the selected AC ids in spec order; raise ValueError on unknown names."""
    selected = list(clauses)
    if only is not None:
        unknown = [a for a in only if a not in clauses]
        if unknown:
            raise ValueError(f"unknown clause(s) in --only: {', '.join(unknown)}")
        selected = [a for a in selected if a in only]
    if unit is not None:
        if unit not in units:
            raise ValueError(f"unknown work unit: {unit}")
        selected = [a for a in selected if a in units[unit]]
    return selected


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--spec", default=DEFAULT_SPEC)
    ap.add_argument(
        "--root", default=".", help="repository root holding src/ and tests/"
    )
    ap.add_argument("--only", help="comma-separated AC ids")
    ap.add_argument("--unit", help="work unit id such as WU1")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 if any selected clause is untraced",
    )
    args = ap.parse_args(argv)

    root = Path(args.root)
    spec_path = Path(args.spec)
    if not spec_path.is_absolute():
        spec_path = root / spec_path
    try:
        spec_text = spec_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"p0_trace_check: cannot read spec: {exc}", file=sys.stderr)
        return 2

    clauses = parse_clauses(spec_text)
    units = parse_unit_clauses(spec_text)
    only = [a.strip() for a in args.only.split(",") if a.strip()] if args.only else None
    try:
        selected = select(clauses, units, only, args.unit)
    except ValueError as exc:
        print(f"p0_trace_check: {exc}", file=sys.stderr)
        return 2

    traced = collect_traces(root)
    missing = [a for a in selected if a not in traced]
    print(
        f"P0 trace check: {len(selected) - len(missing)}/{len(selected)} selected clauses traced"
    )
    for ac in missing:
        print(f"  untraced {ac}: {clauses[ac][:90]}")
    if args.strict and missing:
        print(
            f"p0_trace_check: {len(missing)} untraced clause(s) (strict)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

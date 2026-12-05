"""p0_trace_check: clause parsing, trace scan, selection and exit codes."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools import p0_trace_check as ptc

pytestmark = pytest.mark.unit

# Built at runtime so repo-wide trace scanners never see fake tags in this file.
HASH = "# " + "traces" + ": "
SLASH = "// " + "traces" + ": "

SPEC = """\
# Spec

- [AC-90.1.1] First clause.
- [AC-90.1.2] Second clause with `code`.
- [AC-91.2] Third clause.
Prose mentioning [AC-99.9.9] is not a clause.

## Work units
| ID | Description | Files | AC clauses | Depends on | Tests |
|---|---|---|---|---|---|
| WU90 | Alpha | a.py | AC-90.1.1, AC-90.1.2 (part) | - | t |
| WU91 | Beta | b.py | AC-91.2 | WU90 | t |

## Other
| WU92 | Gamma | c.py | AC-99.9.9 | - | t |
"""


def _repo(tmp_path: Path, trace_text: str = "") -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "spec.md").write_text(SPEC, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "src").mkdir()
    if trace_text:
        (tmp_path / "tests" / "test_x.py").write_text(trace_text, encoding="utf-8")
    return tmp_path


def _run(root: Path, *args: str) -> int:
    return ptc.main(["--root", str(root), "--spec", "docs/spec.md", *args])


def test_parse_clauses_only_list_items() -> None:
    clauses = ptc.parse_clauses(SPEC)
    assert list(clauses) == ["AC-90.1.1", "AC-90.1.2", "AC-91.2"]
    assert clauses["AC-90.1.1"] == "First clause."


def test_parse_unit_table_only_in_work_units_section() -> None:
    units = ptc.parse_unit_clauses(SPEC)
    assert units == {"WU90": {"AC-90.1.1", "AC-90.1.2"}, "WU91": {"AC-91.2"}}


def test_report_mode_lists_untraced_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path, HASH + "AC-90.1.1\n")
    assert _run(root) == 0
    out = capsys.readouterr().out
    assert "1/3" in out
    assert "untraced AC-90.1.2" in out
    assert "untraced AC-91.2" in out
    assert "untraced AC-90.1.1" not in out


def test_strict_fails_when_untraced_and_passes_when_all_traced(tmp_path: Path) -> None:
    root = _repo(tmp_path, HASH + "AC-90.1.1, AC-90.1.2\n" + SLASH + "AC-91.2\n")
    assert _run(root, "--strict") == 0
    (root / "tests" / "test_x.py").write_text(HASH + "AC-90.1.1\n", encoding="utf-8")
    assert _run(root, "--strict") == 1


def test_unit_and_only_filters(tmp_path: Path) -> None:
    root = _repo(tmp_path, HASH + "AC-90.1.1, AC-90.1.2\n")
    assert _run(root, "--strict", "--unit", "WU90") == 0
    assert _run(root, "--strict", "--unit", "WU91") == 1
    assert _run(root, "--strict", "--only", "AC-90.1.1") == 0
    assert _run(root, "--strict", "--only", "AC-90.1.1,AC-91.2") == 1
    assert (
        _run(root, "--strict", "--only", "AC-91.2", "--unit", "WU90") == 0
    )  # empty intersection


def test_unknown_selectors_are_usage_errors(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert _run(root, "--unit", "WU404") == 2
    assert _run(root, "--only", "AC-404.1") == 2


def test_missing_spec_is_error(tmp_path: Path) -> None:
    assert ptc.main(["--root", str(tmp_path), "--spec", "nope.md"]) == 2


def test_trace_in_unreadable_or_pycache_files_is_ignored(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "tests" / "__pycache__").mkdir()
    (root / "tests" / "__pycache__" / "x.py").write_text(
        HASH + "AC-91.2\n", encoding="utf-8"
    )
    (root / "tests" / "bin.py").write_bytes(
        b"\xff\xfe" + (HASH + "AC-90.1.1\n").encode()
    )
    assert ptc.collect_traces(root) == set()


def test_real_spec_parses_many_clauses() -> None:
    spec = Path(__file__).resolve().parents[3] / ptc.DEFAULT_SPEC
    text = spec.read_text(encoding="utf-8")
    assert len(ptc.parse_clauses(text)) >= 60
    assert "AC-9.2.2" in ptc.parse_unit_clauses(text)["WU0"]


def test_duplicate_clause_keeps_first_text() -> None:
    text = "- [AC-1.1] first\n- [AC-1.1] second\n"
    assert ptc.parse_clauses(text) == {"AC-1.1": "first"}


def test_short_unit_row_is_ignored_without_raising() -> None:
    text = "## Work units\n| WU5 | x |\n| WU6 | d | f | AC-1.1 | - | t |\n"
    assert ptc.parse_unit_clauses(text) == {"WU6": {"AC-1.1"}}


def test_tag_without_word_boundary_is_not_a_trace(tmp_path: Path) -> None:
    root = _repo(tmp_path, "# sub" + "traces" + ": AC-90.1.1\n")
    assert ptc.collect_traces(root) == set()


def test_trace_in_non_scanned_suffix_is_not_counted(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "tests" / "notes.txt").write_text(HASH + "AC-90.1.1\n", encoding="utf-8")
    assert ptc.collect_traces(root) == set()


def test_strict_unit_and_only_intersection_ignores_other_clauses(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, HASH + "AC-90.1.1\n")  # WU90's AC-90.1.2 stays untraced
    assert _run(root, "--strict", "--only", "AC-90.1.1", "--unit", "WU90") == 0
    assert _run(root, "--strict", "--unit", "WU90") == 1


def test_work_unit_row_with_too_few_cells_is_ignored() -> None:
    spec = "## Work units\n| WU7 | d | f |\n| WU8 | d | f | AC-1.1.1 | - | t |\n"
    assert ptc.parse_unit_clauses(spec) == {"WU8": {"AC-1.1.1"}}

"""Marker selection and the integration auto-skip hook, proven with pytester.

No test here is marked ``integration`` or ``bedrock_eval`` itself: the marked tests live in
throw-away projects created by the ``pytester`` fixture, so the repo's own CI selections
(``-m integration``, ``-m bedrock_eval``) can never fail because of these tests.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import tests.conftest as repo_conftest

pytest_plugins = ["pytester"]
pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
_PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
_INI = _PYPROJECT["tool"]["pytest"]["ini_options"]

_SAMPLE = """
import pytest

def test_plain():
    pass

@pytest.mark.integration
def test_integration():
    pass

@pytest.mark.bedrock_eval
def test_eval():
    pass
"""


def _project(pytester: pytest.Pytester) -> None:
    """A temp project using the repo's own addopts and marker registrations."""
    markers = "\n    ".join(_INI["markers"])
    pytester.makeini(
        f"[pytest]\naddopts = {_INI['addopts']}\nmarkers =\n    {markers}\n"
    )
    pytester.makepyfile(test_sample=_SAMPLE)


# traces: AC-9.2.2
def test_integration_and_bedrock_eval_are_deselected_by_default(
    pytester: pytest.Pytester,
) -> None:
    _project(pytester)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, deselected=2)


# traces: AC-9.2.2
def test_bedrock_eval_marker_selects_only_eval_tests(pytester: pytest.Pytester) -> None:
    _project(pytester)
    result = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-m", "bedrock_eval"
    )
    result.assert_outcomes(passed=1, deselected=2)
    assert "test_eval" in "\n".join(
        pytester.runpytest_inprocess(
            "-p", "no:cacheprovider", "-m", "bedrock_eval", "--collect-only", "-q"
        ).outlines
    )


def test_integration_marker_selects_only_integration_tests(
    pytester: pytest.Pytester,
) -> None:
    _project(pytester)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-m", "integration")
    result.assert_outcomes(passed=1, deselected=2)


# traces: AC-9.2.2
def test_bedrock_eval_selection_on_real_repo_cannot_fail_from_wu0_tests() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-m",
            "bedrock_eval",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 0 = evals exist and pass, 5 = none collected yet; anything else is a CI break.
    assert proc.returncode in (0, 5), proc.stdout + proc.stderr


def _hook_project(pytester: pytest.Pytester) -> None:
    _project(pytester)
    pytester.makeconftest(
        "from tests.conftest import pytest_collection_modifyitems  # noqa: F401\n"
    )


def test_integration_skipped_when_runtime_unavailable(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_conftest, "container_runtime_available", lambda: False)
    _hook_project(pytester)
    result = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-m", "integration", "-rs"
    )
    result.assert_outcomes(skipped=1, deselected=2)
    result.stdout.fnmatch_lines(["*no usable container runtime*"])


def test_integration_runs_when_runtime_available(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_conftest, "container_runtime_available", lambda: True)
    _hook_project(pytester)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-m", "integration")
    result.assert_outcomes(passed=1, deselected=2)


def test_hook_leaves_unmarked_tests_alone_when_runtime_unavailable(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_conftest, "container_runtime_available", lambda: False)
    _hook_project(pytester)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, deselected=2)


_BOTH = """
import pytest

def test_plain():
    pass

@pytest.mark.integration
def test_integration_only():
    pass

@pytest.mark.integration
@pytest.mark.bedrock_eval
def test_both():
    pass
"""


# traces: AC-9.2.2
def test_doubly_marked_test_is_excluded_from_check_script_integration_selection(
    pytester: pytest.Pytester,
) -> None:
    _project(pytester)
    pytester.makepyfile(test_both=_BOTH)
    # the exact expression scripts/check.sh passes to -m
    assert "-m 'integration and not bedrock_eval'" in (
        ROOT / "scripts" / "check.sh"
    ).read_text(encoding="utf-8")
    sel = pytester.runpytest_inprocess(
        "-p",
        "no:cacheprovider",
        "-m",
        "integration and not bedrock_eval",
        "--collect-only",
        "-q",
    )
    text = "\n".join(sel.outlines)
    assert "::test_integration_only" in text
    assert "::test_both" not in text
    ev = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-m", "bedrock_eval", "--collect-only", "-q"
    )
    assert "::test_both" in "\n".join(ev.outlines)

"""CI workflow structure: Bedrock evaluations only on nightly/merge triggers (AC-9.2.2).

Stdlib only: the workflow is a small, regular YAML subset, so it is parsed by indentation.
The parser fails loudly (assertion) on shapes it does not understand rather than guessing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"


def _lines() -> list[str]:
    return [
        ln.rstrip()
        for ln in WORKFLOW.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]


def _block(lines: list[str], header: str, indent: int) -> list[str]:
    """Lines nested under ``header:`` found at the given indent."""
    prefix = " " * indent + header + ":"
    for i, ln in enumerate(lines):
        if ln.startswith(prefix) and not ln.startswith(" " * (indent + 1) + header):
            out: list[str] = []
            for nxt in lines[i + 1 :]:
                if len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                out.append(nxt)
            return out
    raise AssertionError(f"{header!r} not found at indent {indent}")


def _triggers() -> set[str]:
    return {
        m.group(1)
        for ln in _block(_lines(), "on", 0)
        if (m := re.match(r"^  ([a-z_]+):", ln))
    }


def _jobs() -> dict[str, list[str]]:
    body = _block(_lines(), "jobs", 0)
    jobs: dict[str, list[str]] = {}
    current: list[str] | None = None
    for ln in body:
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", ln)
        if m:
            current = jobs.setdefault(m.group(1), [])
        else:
            assert current is not None, f"unexpected line outside a job: {ln!r}"
            current.append(ln)
    return jobs


def _job_if(body: list[str]) -> str:
    for ln in body:
        m = re.match(r"^    if:\s*(.+)$", ln)
        if m:
            return m.group(1)
    return ""


def _pytest_invocations(body: list[str]) -> list[str]:
    return [ln.strip() for ln in body if "pytest" in ln and "uv run" in ln]


def _jobs_calling_bedrock() -> dict[str, list[str]]:
    return {n: b for n, b in _jobs().items() if any("bedrock_eval" in ln for ln in b)}


# traces: AC-9.2.2
def test_workflow_has_nightly_schedule_and_commit_triggers() -> None:
    assert {"push", "pull_request", "schedule"} <= _triggers()


# traces: AC-9.2.2
def test_bedrock_evals_run_only_in_a_job_gated_to_schedule_or_main_push() -> None:
    bedrock = _jobs_calling_bedrock()
    assert list(bedrock) == ["bedrock-eval"]
    cond = _job_if(bedrock["bedrock-eval"])
    assert "github.event_name == 'schedule'" in cond
    assert "github.event_name == 'push'" in cond
    assert "refs/heads/main" in cond
    # the gate must not admit pull requests or unconditional pushes
    assert "pull_request" not in cond
    assert re.search(
        r"\|\|\s*\(github\.event_name == 'push' && github\.ref == 'refs/heads/main'\)",
        cond,
    )


# traces: AC-9.2.2
def test_per_commit_job_runs_shared_script_and_never_selects_bedrock_eval() -> None:
    jobs = _jobs()
    check = jobs["check"]
    assert "scripts/check.sh" in "\n".join(check)
    assert "bedrock_eval" not in "\n".join(check)
    assert "github.event_name != 'schedule'" in _job_if(check)


# traces: AC-9.2.2
def test_default_pytest_selection_deselects_bedrock_eval() -> None:
    root = WORKFLOW.parents[2]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    addopts = re.search(r'^addopts\s*=\s*"(.*)"\s*$', pyproject, re.MULTILINE)
    assert addopts is not None
    assert "not bedrock_eval" in addopts.group(1)
    script = (root / "scripts" / "check.sh").read_text(encoding="utf-8")
    code = "\n".join(
        ln for ln in script.splitlines() if not ln.lstrip().startswith("#")
    )
    # the script may mention the marker only to exclude it from the integration selection
    assert code.count("bedrock_eval") == code.count("not bedrock_eval")
    assert "-m bedrock_eval" not in code


def test_evaluation_invocation_uses_marker_selection() -> None:
    invocations = _pytest_invocations(_jobs()["bedrock-eval"])
    assert invocations
    assert all("-m bedrock_eval" in inv for inv in invocations)


def test_workflow_is_least_privilege_and_holds_no_secrets() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*\n  contents: read\s*$", text, re.MULTILINE)
    assert "write-all" not in text
    assert (
        "secrets." not in text
    )  # AWS auth is deferred; no secret names referenced yet
    assert not re.search(r"AKIA[0-9A-Z]{16}|aws_secret_access_key", text, re.IGNORECASE)


# traces: AC-9.2.2
def test_bedrock_eval_has_own_group_and_is_never_cancelled() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(
        r"^concurrency:", text, re.MULTILINE
    )  # no shared workflow group
    groups = {
        name: re.search(r"^      group:\s*(.+)$", "\n".join(body), re.MULTILINE)
        for name, body in _jobs().items()
    }
    assert all(groups.values())
    assert len({m.group(1) for m in groups.values() if m}) == len(groups)
    assert re.search(
        r"^      cancel-in-progress:\s*false\s*$",
        "\n".join(_jobs()["bedrock-eval"]),
        re.MULTILINE,
    )


def test_no_write_permission_anywhere_except_allowlisted_oidc() -> None:
    allowed = {"id-token"}  # future GitHub OIDC to AWS (AC-11.4.1)
    for ln in _lines():
        m = re.match(r"^\s*([a-z-]+):\s*write\b", ln)
        if m:
            assert m.group(1) in allowed, ln
    assert "write-all" not in WORKFLOW.read_text(encoding="utf-8")


def test_eval_step_tolerates_only_exit_code_5() -> None:
    body = "\n".join(_jobs()["bedrock-eval"])
    assert re.search(r'if \[ "\$rc" -eq 5 \]; then [^;]*; exit 0; fi', body)
    assert body.count("exit 0") == 1
    assert 'exit "$rc"' in body

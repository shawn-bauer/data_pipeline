"""kras.startup.cli: exit codes and printed results, with the stack inspection faked."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kras.startup import cli
from kras.startup.checks import StackFacts
from tests.unit.startup.facts import good_keycloak, good_stack


def _args(tmp_path: Path) -> list[str]:
    return ["--env-file", str(tmp_path / "stack.env")]


def _raising(exc: BaseException) -> Any:
    def collect(**_: Any) -> StackFacts:
        raise exc

    return collect


# traces: AC-11.4.4
@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("no containers found"),
        FileNotFoundError("docker"),
        KeyError("keycloak"),
        json.JSONDecodeError("Expecting value", "", 0),
        subprocess.CalledProcessError(1, "docker"),
        subprocess.TimeoutExpired("docker", 120),
    ],
    ids=lambda e: type(e).__name__,
)
def test_cli_exits_two_when_the_stack_cannot_be_inspected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc: BaseException,
) -> None:
    monkeypatch.setattr(cli, "collect_facts", _raising(exc))
    assert cli.main(_args(tmp_path)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("startup checks could not inspect the stack: ")


# traces: AC-11.4.3, AC-11.4.4
def test_cli_exits_zero_and_prints_every_check_for_a_good_stack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "collect_facts", lambda **_: good_stack())
    assert cli.main(_args(tmp_path)) == 0
    assert capsys.readouterr().out.splitlines() == [
        "ok   opensearch-no-demo-security",
        "ok   loopback-bindings-only",
        "ok   keycloak-production-mode",
        "ok   tls-between-services",
        "ok   object-store-authentication",
    ]


# traces: AC-11.4.4
def test_cli_exits_one_and_prints_each_problem_when_a_check_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dataclasses import replace

    bad = replace(
        good_stack(), keycloak=replace(good_keycloak(), plain_http_open=(8080,))
    )
    monkeypatch.setattr(cli, "collect_facts", lambda **_: bad)
    assert cli.main(_args(tmp_path)) == 1
    out = capsys.readouterr().out.splitlines()
    assert "FAIL keycloak-production-mode" in out
    assert "       - Keycloak accepts plain HTTP connections on port(s) 8080" in out

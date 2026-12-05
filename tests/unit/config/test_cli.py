"""The minimal CLI: ``--initialize`` pass-through and clear refusals (AC-0.6.1, AC-0.6.2)."""

from __future__ import annotations

import os
import pwd
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kras.config import cli
from kras.config.runtime import Runtime
from kras.config.types import InitializationRefused
from tests.fakes.state import audit_lines, prepare

pytestmark = pytest.mark.unit

IDENTITY = pwd.getpwuid(os.geteuid()).pw_name
INIT_MESSAGE = (
    "activation store missing and nothing audited; "
    "start with initialize=True (--initialize) to record the first activation"
)


def run(args: list[str], state: Path | None, project: Path) -> int:
    env = {} if state is None else {"KRAS_STATE_DIR": str(state)}
    return cli.main(["--config-root", str(project), "--allow-dirty", *args], env)


def test_without_initialize_a_fresh_state_is_refused_with_exit_1(
    state: Path, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # traces: AC-0.6.1
    layout = prepare(state, project)
    assert run([], state, project) == 1
    captured = capsys.readouterr()
    assert captured.err == f"refused: {INIT_MESSAGE}\n"
    assert captured.out == ""
    assert not layout.audit_path.exists() and not layout.store_path.exists()


def test_with_initialize_the_first_activation_succeeds_with_exit_0(
    state: Path, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # traces: AC-0.6.1
    layout = prepare(state, project)
    assert run(["--initialize"], state, project) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(
        rf"config sha256:[0-9a-f]{{64}} activated as {re.escape(IDENTITY)}\n", out
    )
    assert audit_lines(layout)  # events were written
    # a restart needs no flag
    assert run([], state, project) == 0


def test_the_flag_reaches_the_factory_as_initialize_true_and_false(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.1
    seen: list[dict[str, Any]] = []

    def fake_build(state_dir: Path, config_root: Path, **kw: Any) -> Runtime:
        seen.append({"state_dir": state_dir, "config_root": config_root, **kw})
        raise InitializationRefused("stop here")

    monkeypatch.setattr(cli, "build_production_runtime", fake_build)
    run(["--initialize"], state, project)
    run([], state, project)
    assert seen == [
        {
            "state_dir": state,
            "config_root": project.resolve(),
            "initialize": True,
            "allow_dirty": True,
        },
        {
            "state_dir": state,
            "config_root": project.resolve(),
            "initialize": False,
            "allow_dirty": True,
        },
    ]


@pytest.mark.parametrize(
    ("env_value", "message"),
    [
        (None, "KRAS_STATE_DIR is not set"),
        ("", "KRAS_STATE_DIR is empty"),
        ("relative/dir", "KRAS_STATE_DIR must be an absolute path, got 'relative/dir'"),
    ],
)
def test_a_bad_state_dir_variable_is_refused_with_exit_1(
    env_value: str | None,
    message: str,
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # traces: AC-0.6.2
    env = {} if env_value is None else {"KRAS_STATE_DIR": env_value}
    code = cli.main(["--config-root", str(project), "--initialize"], env)
    assert code == 1
    assert capsys.readouterr().err == f"refused: {message}\n"


def test_a_corrupt_store_is_refused_with_operator_wording_and_left_alone(
    state: Path, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # traces: AC-0.3.2
    layout = prepare(state, project)
    data = b"garbage\nmore garbage\n"
    layout.store_path.write_bytes(data)
    layout.store_path.chmod(0o600)
    assert run(["--initialize"], state, project) == 1
    err = capsys.readouterr().err
    assert err.startswith(
        "refused: state file is corrupt, operator action needed: "
        "activations.jsonl line 1 is invalid"
    )
    assert layout.store_path.read_bytes() == data


def test_an_unknown_argument_exits_2(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # traces: AC-0.6.1
    with pytest.raises(SystemExit) as exc:
        cli.main(["--no-such-flag"], {})
    assert exc.value.code == 2
    assert "unrecognized arguments: --no-such-flag" in capsys.readouterr().err


def test_the_module_runs_as_a_program_and_the_exit_code_is_the_process_status(
    state: Path, project: Path, tmp_path: Path, isolated_env: Path
) -> None:
    # traces: AC-0.6.1, AC-0.6.2
    base = {
        "PATH": os.environ["PATH"],
        "HOME": str(isolated_env),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    cmd = [
        sys.executable,
        "-I",
        "-m",
        "kras.config.cli",
        "--config-root",
        str(project),
        "--allow-dirty",
    ]

    def go(extra: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*cmd, *extra],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    unset = go([], base)
    assert unset.returncode == 1
    assert unset.stderr.endswith("refused: KRAS_STATE_DIR is not set\n")
    env = {**base, "KRAS_STATE_DIR": str(state)}
    refused = go([], env)
    assert refused.returncode == 1
    assert refused.stderr.endswith(f"refused: {INIT_MESSAGE}\n")
    ok = go(["--initialize"], env)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.endswith(f" activated as {IDENTITY}\n")


def _spy_build(
    monkeypatch: pytest.MonkeyPatch, raises: Exception
) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake_build(state_dir: Path, config_root: Path, **kw: Any) -> Runtime:
        seen.append({"state_dir": state_dir, "config_root": config_root, **kw})
        raise raises

    monkeypatch.setattr(cli, "build_production_runtime", fake_build)
    return seen


def test_allow_dirty_is_false_unless_the_flag_is_given(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2, AC-0.6.1
    seen = _spy_build(monkeypatch, InitializationRefused("stop here"))
    env = {"KRAS_STATE_DIR": str(state)}
    cli.main(["--config-root", str(project), "--initialize"], env)
    cli.main(["--config-root", str(project), "--initialize", "--allow-dirty"], env)
    assert [s["allow_dirty"] for s in seen] == [False, True]
    assert all(s["initialize"] is True for s in seen)


def test_without_allow_dirty_a_project_outside_version_control_is_refused(
    state: Path, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # traces: AC-11.1.2, AC-0.6.1
    code = cli.main(
        ["--config-root", str(project), "--initialize"], {"KRAS_STATE_DIR": str(state)}
    )
    assert code == 1
    captured = capsys.readouterr()
    assert captured.err.startswith(
        "refused: refusing to start: configuration VCS stamp is not verified and clean"
    )
    assert captured.out == ""
    layout = prepare(state, project)
    assert not layout.store_path.exists() and not layout.audit_path.exists()


def test_a_relative_config_root_reaches_the_factory_as_an_absolute_path(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    seen = _spy_build(monkeypatch, InitializationRefused("stop here"))
    monkeypatch.chdir(project.parent)
    cli.main(["--config-root", "config"], {"KRAS_STATE_DIR": str(state)})
    (call,) = seen
    assert call["config_root"].is_absolute()
    assert call["config_root"] == project.resolve()


def test_an_os_level_permission_error_is_a_refusal_with_exit_1(
    state: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # traces: AC-0.6.1
    _spy_build(monkeypatch, PermissionError(13, "Permission denied"))
    code = cli.main(["--config-root", str(project)], {"KRAS_STATE_DIR": str(state)})
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("refused:")
    assert "Permission denied" in err

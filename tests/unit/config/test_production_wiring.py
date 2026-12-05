"""D-5 test 11: production wiring (AC-0.1.3, AC-0.1.4, AC-1.1.4)."""

from __future__ import annotations

import ast
import inspect
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kras.config import runtime as runtime_module
from kras.config.file_reader import FileAuditLogReader
from kras.config.file_sink import FileAuditSink
from kras.config.file_store import FileActivationStore
from kras.config.loader import load_config
from kras.config.state_files import StateLocationRefused
from kras.config.types import ConfigError, LoadedConfig, VcsRefused
from tests.fakes.audit import FakeAuditSink, FakeWorld
from tests.fakes.config_dirs import REPO_ROOT
from tests.fakes.state import audit_lines, prepare

pytestmark = pytest.mark.unit

SRC = REPO_ROOT / "src" / "kras"


def fake_pwd(monkeypatch: pytest.MonkeyPatch, name: str) -> list[int]:
    """Patch ``pwd.getpwuid`` (the OS boundary); return the uids it was asked about."""
    asked: list[int] = []

    def getpwuid(uid: int) -> pwd.struct_passwd:
        asked.append(uid)
        return pwd.struct_passwd((name, "x", uid, 0, "", "/", "/bin/sh"))

    monkeypatch.setattr(pwd, "getpwuid", getpwuid)
    return asked


def spy_load_config(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    real = load_config
    calls: list[dict[str, Any]] = []

    def spy(root: Path, **kwargs: Any) -> LoadedConfig:
        calls.append(kwargs)
        return real(root, **kwargs)

    monkeypatch.setattr(runtime_module, "load_config", spy)
    return calls


def test_the_factory_builds_exactly_the_file_collaborators_and_the_os_identity(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3, AC-0.1.5
    asked = fake_pwd(monkeypatch, "kras-svc")
    calls = spy_load_config(monkeypatch)

    rt = runtime_module.build_production_runtime(
        state, project, initialize=True, allow_dirty=True
    )

    (kwargs,) = calls
    assert type(kwargs["audit_sink"]) is FileAuditSink
    assert type(kwargs["activation_store"]) is FileActivationStore
    assert type(kwargs["audit_log_reader"]) is FileAuditLogReader
    assert kwargs["identity"] == "kras-svc"
    assert asked == [os.geteuid()]
    assert rt.identity == "kras-svc"
    assert isinstance(rt.config, LoadedConfig)
    layout = prepare(state, project)
    assert {e["user"] for e in audit_lines(layout)} == {"kras-svc"}


def test_the_allowlist_is_exactly_the_file_sink() -> None:
    # traces: AC-1.1.4
    assert runtime_module.DURABLE_SINK_TYPES == frozenset({FileAuditSink})


def test_a_sink_type_outside_the_allowlist_stops_the_factory_before_loading(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4
    calls = spy_load_config(monkeypatch)
    monkeypatch.setattr(
        runtime_module, "DURABLE_SINK_TYPES", frozenset({FakeAuditSink})
    )
    with pytest.raises(ConfigError) as exc:
        runtime_module.build_production_runtime(
            state, project, initialize=True, allow_dirty=True
        )
    assert str(exc.value) == "audit sink type FileAuditSink is not durable"
    assert calls == []
    assert not (state / "audit" / "config-events.jsonl").exists()
    assert not (state / "config" / "activations.jsonl").exists()


def test_the_factory_takes_no_sink_parameter(state: Path, project: Path) -> None:
    # traces: AC-1.1.4
    params = list(inspect.signature(runtime_module.build_production_runtime).parameters)
    assert params == ["state_dir", "config_root", "initialize", "allow_dirty"]
    with pytest.raises(TypeError):
        runtime_module.build_production_runtime(  # type: ignore[call-arg]
            state, project, audit_sink=FakeWorld().sink
        )


def test_ownership_checks_use_the_same_euid_as_the_identity(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3
    fake_pwd(monkeypatch, "someone-else")
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(state).st_uid + 1)
    with pytest.raises(StateLocationRefused, match="is owned by uid"):
        runtime_module.build_production_runtime(state, project, allow_dirty=True)


def test_an_unknown_euid_fails_closed(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.1.3
    def missing(uid: int) -> pwd.struct_passwd:
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", missing)
    with pytest.raises(ConfigError, match="no passwd entry for effective uid"):
        runtime_module.build_production_runtime(state, project, allow_dirty=True)
    assert list(state.iterdir()) == []


def test_the_factory_succeeds_even_if_the_fakes_cannot_be_constructed(
    state: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-1.1.4
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("the fake must not be constructed in production")

    monkeypatch.setattr(FakeWorld, "__init__", boom)
    monkeypatch.setattr(FakeAuditSink, "__init__", boom)
    rt = runtime_module.build_production_runtime(
        state, project, initialize=True, allow_dirty=True
    )
    assert rt.config.version.startswith("sha256:")


CHILD = """
import json, sys
from pathlib import Path
from kras.config.runtime import build_production_runtime
rt = build_production_runtime(Path(sys.argv[1]), Path(sys.argv[2]), initialize=True, allow_dirty=True)
offenders = sorted(m for m in sys.modules if m == "tests" or m.startswith("tests."))
print(json.dumps({"offenders": offenders, "version": rt.config.version}))
"""


def test_no_tests_module_is_loaded_after_the_factory_call_in_a_fresh_process(
    state: Path, project: Path, tmp_path: Path, isolated_env: Path
) -> None:
    # traces: AC-1.1.4
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(isolated_env),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    out = subprocess.run(
        [sys.executable, "-I", "-c", CHILD, str(state), str(project)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["offenders"] == []
    assert result["version"].startswith("sha256:")


# ------------------------------------------------------------ static: no import of tests


def imports_tests(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        elif isinstance(node, ast.Call):
            func = node.func
            fn = getattr(func, "attr", getattr(func, "id", ""))
            if fn in ("import_module", "__import__") and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    names = [arg.value]
        if any(n == "tests" or n.startswith("tests.") for n in names):
            return True
    return False


def test_no_production_module_imports_tests() -> None:
    # traces: AC-1.1.4
    offenders = [
        p for p in SRC.rglob("*.py") if imports_tests(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    "source",
    [
        "import tests",
        "import tests.fakes.audit",
        "from tests.fakes import audit",
        "from tests import fakes",
        "import importlib\nimportlib.import_module('tests.fakes.audit')",
        "__import__('tests')",
    ],
)
def test_the_static_import_check_detects_every_form(source: str) -> None:
    # traces: AC-1.1.4
    assert imports_tests(source)


def test_the_static_import_check_ignores_lookalikes() -> None:
    # traces: AC-1.1.4
    assert not imports_tests("import testsuite\nfrom kras import tests_helper")


def test_the_default_allow_dirty_is_false_and_the_vcs_refusal_writes_nothing(
    state: Path, project: Path
) -> None:
    # traces: AC-11.1.2, AC-0.6.1
    # ``project`` is not under version control, so only the explicit override may start it.
    with pytest.raises(VcsRefused, match="refusing to start: configuration VCS stamp"):
        runtime_module.build_production_runtime(state, project, initialize=True)
    assert not (state / "config" / "activations.jsonl").exists()
    assert not (state / "audit" / "config-events.jsonl").exists()


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [({}, False), ({"allow_dirty": False}, False), ({"allow_dirty": True}, True)],
)
def test_allow_dirty_reaches_the_loader_unchanged(
    kwargs: dict[str, bool],
    expected: bool,
    state: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # traces: AC-11.1.2
    seen: list[dict[str, Any]] = []

    def fake_load(root: Path, **kw: Any) -> LoadedConfig:
        seen.append(kw)
        raise ConfigError("stop here")

    monkeypatch.setattr(runtime_module, "load_config", fake_load)
    with pytest.raises(ConfigError, match="stop here"):
        runtime_module.build_production_runtime(
            state, project, initialize=True, **kwargs
        )
    (kw,) = seen
    assert kw["allow_dirty"] is expected
    assert kw["initialize"] is True

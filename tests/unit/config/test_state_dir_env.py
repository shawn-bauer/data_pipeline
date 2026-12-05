"""AC-0.6.2: KRAS_STATE_DIR unset, empty or relative causes startup refusal."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.config.runtime import build_production_runtime
from kras.config.state_files import StateLocationRefused, state_dir_from_environ

pytestmark = pytest.mark.unit


def test_unset_is_refused() -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused) as exc:
        state_dir_from_environ({})
    assert str(exc.value) == "KRAS_STATE_DIR is not set"


def test_empty_is_refused() -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused) as exc:
        state_dir_from_environ({"KRAS_STATE_DIR": ""})
    assert str(exc.value) == "KRAS_STATE_DIR is empty"


@pytest.mark.parametrize("raw", ["state", "./state", "a/b", "."])
def test_relative_is_refused(raw: str) -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused) as exc:
        state_dir_from_environ({"KRAS_STATE_DIR": raw})
    assert str(exc.value) == f"KRAS_STATE_DIR must be an absolute path, got {raw!r}"


def test_dotdot_is_refused() -> None:
    # traces: AC-0.6.2
    with pytest.raises(StateLocationRefused) as exc:
        state_dir_from_environ({"KRAS_STATE_DIR": "/var/lib/../kras"})
    assert str(exc.value) == "KRAS_STATE_DIR must not contain '..': '/var/lib/../kras'"


def test_absolute_is_returned_unchanged() -> None:
    # traces: AC-0.6.2
    assert state_dir_from_environ({"KRAS_STATE_DIR": "/var/lib/kras"}) == Path(
        "/var/lib/kras"
    )


@pytest.mark.parametrize("state_dir", [Path(""), Path("rel/state")])
def test_factory_refuses_a_relative_state_dir_and_touches_nothing(
    state_dir: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.2
    monkeypatch.chdir(tmp_path)
    with pytest.raises(StateLocationRefused, match="must be an absolute path"):
        build_production_runtime(state_dir, project, allow_dirty=True, initialize=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "project"]

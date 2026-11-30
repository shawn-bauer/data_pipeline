"""D-2 VCS stamp sources, refusal rule and AC-0.6.5 claimed author (tmp git repos)."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

from kras.config import vcs
from kras.config.types import VcsInfo, VcsRefused
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import copy_config, edit, load
from tests.fakes.gitrepo import git, save

pytestmark = pytest.mark.unit


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    copy_config(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(vcs.ENV_REVISION, raising=False)
    monkeypatch.delenv(vcs.ENV_DIRTY, raising=False)


def test_clean_git_work_tree_is_verified_and_accepted(repo: Path) -> None:
    # traces: AC-11.1.2
    head = save(repo, "config")
    cfg = load(FakeWorld(), repo / "config", allow_dirty=False)
    assert cfg.vcs == VcsInfo(revision=head, dirty=False, source="git", verified=True)


def test_dirty_config_is_refused_without_override(repo: Path) -> None:
    save(repo, "config")
    edit(repo / "config", "retrieval.toml", "rrf_k = 60", "rrf_k = 61")
    world = FakeWorld()
    with pytest.raises(VcsRefused):
        load(world, repo / "config", allow_dirty=False)
    assert (
        world.events == [] and world.records == []
    )  # refused before anything is audited


def test_dirty_config_with_override_records_values_as_they_are(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    head = save(repo, "config")
    edit(repo / "config", "retrieval.toml", "rrf_k = 60", "rrf_k = 61")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(head, True, "git", True)
    assert "allow_dirty set" in caplog.text


def test_untracked_file_in_config_counts_as_dirty(repo: Path) -> None:
    save(repo, "config")
    (repo / "config" / ".DS_Store").write_bytes(b"x")
    assert load(FakeWorld(), repo / "config", allow_dirty=True).vcs.dirty is True


def test_dirt_outside_config_does_not_count(repo: Path) -> None:
    save(repo, "config")
    (repo / "scratch.txt").write_text("x", encoding="utf-8")
    cfg = load(FakeWorld(), repo / "config", allow_dirty=False)
    assert cfg.vcs.dirty is False


def test_work_tree_without_any_revision_is_unknown_and_refused(repo: Path) -> None:
    with pytest.raises(VcsRefused):
        load(FakeWorld(), repo / "config", allow_dirty=False)
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(None, None, None, False)


def stamp_file(repo: Path, **fields: object) -> None:
    (repo / vcs.BUILD_STAMP_NAME).write_text(json.dumps(fields), encoding="utf-8")


def plain_copy(tmp_path: Path) -> Path:
    """A config directory outside any git work tree, as in a built image."""
    return copy_config(tmp_path)


def test_matching_build_stamp_is_accepted(tmp_path: Path) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)
    version = load(FakeWorld(), cfg_dir).version
    stamp_file(tmp_path, revision="abc123", config_dirty=False, config_version=version)
    cfg = load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert cfg.vcs == VcsInfo("abc123", False, "stamp_file", True)


def test_stale_build_stamp_gives_dirty_unverified_and_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)
    stamp_file(
        tmp_path,
        revision="abc123",
        config_dirty=False,
        config_version="sha256:" + "0" * 64,
    )
    with (
        caplog.at_level(logging.WARNING, logger="kras.config"),
        pytest.raises(VcsRefused),
    ):
        load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert "is stale" in caplog.text
    cfg = load(FakeWorld(), cfg_dir, allow_dirty=True)
    assert cfg.vcs == VcsInfo("abc123", True, "stamp_file", False)


def test_matching_stamp_that_says_dirty_is_refused(tmp_path: Path) -> None:
    cfg_dir = plain_copy(tmp_path)
    version = load(FakeWorld(), cfg_dir).version
    stamp_file(tmp_path, revision="abc123", config_dirty=True, config_version=version)
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        json.dumps({"revision": "a"}),
        json.dumps({"revision": 1, "config_dirty": False, "config_version": "x"}),
    ],
)
def test_unreadable_or_malformed_build_stamp_is_ignored(
    tmp_path: Path, content: str
) -> None:
    cfg_dir = plain_copy(tmp_path)
    (tmp_path / vcs.BUILD_STAMP_NAME).write_text(content, encoding="utf-8")
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert load(FakeWorld(), cfg_dir, allow_dirty=True).vcs.source is None


def test_env_sourced_values_are_never_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)
    monkeypatch.setenv(vcs.ENV_REVISION, "deadbeef")
    monkeypatch.setenv(vcs.ENV_DIRTY, "false")
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)
    cfg = load(FakeWorld(), cfg_dir, allow_dirty=True)
    assert cfg.vcs == VcsInfo("deadbeef", False, "env", False)


def test_env_dirty_value_must_be_true_or_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg_dir = plain_copy(tmp_path)
    monkeypatch.setenv(vcs.ENV_DIRTY, "maybe")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        cfg = load(FakeWorld(), cfg_dir, allow_dirty=True)
    assert cfg.vcs == VcsInfo(None, None, "env", False)
    assert "expected true or false" in caplog.text


def test_no_source_at_all_is_unknown_and_refused(tmp_path: Path) -> None:
    cfg_dir = plain_copy(tmp_path)
    with pytest.raises(VcsRefused, match="not verified and clean"):
        load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert load(FakeWorld(), cfg_dir, allow_dirty=True).vcs == VcsInfo(
        None, None, None, False
    )


def test_git_takes_precedence_over_stamp_file_and_env(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = save(repo, "config")
    stamp_file(
        repo, revision="from-stamp", config_dirty=False, config_version="sha256:x"
    )
    monkeypatch.setenv(vcs.ENV_REVISION, "from-env")
    assert load(FakeWorld(), repo / "config", allow_dirty=False).vcs.revision == head


def test_git_unavailable_falls_through(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(repo, "config")

    def no_git(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(None, None, None, False)


def test_inherited_git_environment_does_not_redirect_git(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = save(repo, "config")
    other = tmp_path_factory.mktemp("other")
    git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert load(FakeWorld(), repo / "config", allow_dirty=False).vcs.revision == head


def test_refusal_message_names_the_override() -> None:
    with pytest.raises(VcsRefused, match="allow_dirty"):
        vcs.enforce_refusal(VcsInfo("r", True, "git", True), allow_dirty=False)
    vcs.enforce_refusal(VcsInfo("r", False, "git", True), allow_dirty=False)


# ---------------------------------------------------------------- claimed author


def test_claimed_author_is_last_author_of_the_sections_config_file(repo: Path) -> None:
    # traces: AC-0.6.5
    save(repo, "config", author="Alice Example")
    edit(
        repo / "config",
        "access.toml",
        "token_lifespan_minutes = 15",
        "token_lifespan_minutes = 10",
    )
    save(repo, "shorter lifespan", author="Bob Builder")
    assert vcs.claimed_author(repo / "config", "access.toml") == "Bob Builder"
    assert vcs.claimed_author(repo / "config", "budgets.toml") == "Alice Example"


def test_claimed_author_is_none_without_git_metadata(tmp_path: Path) -> None:
    # traces: AC-0.6.5
    cfg_dir = plain_copy(tmp_path)
    assert vcs.claimed_author(cfg_dir, "access.toml") is None


def test_claimed_author_is_none_for_untracked_file_and_empty_history(
    repo: Path,
) -> None:
    # traces: AC-0.6.5
    assert vcs.claimed_author(repo / "config", "access.toml") is None  # no commits yet
    save(repo, "config")
    (repo / "config" / "new.toml").write_text("", encoding="utf-8")
    assert vcs.claimed_author(repo / "config", "new.toml") is None  # untracked


def test_ignored_listed_file_counts_as_dirty(repo: Path) -> None:
    # traces: AC-11.1.2
    (repo / ".gitignore").write_text("config/review.toml\n", encoding="utf-8")
    save(repo, "config without review.toml")  # the ignored file is not in the revision
    with pytest.raises(VcsRefused):
        load(FakeWorld(), repo / "config", allow_dirty=False)
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs.source == "git" and cfg.vcs.dirty is True


def test_all_listed_files_tracked_is_clean(repo: Path) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    assert load(FakeWorld(), repo / "config", allow_dirty=False).vcs.dirty is False


def test_stamp_with_string_dirty_flag_is_malformed(tmp_path: Path) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)
    version = load(FakeWorld(), cfg_dir).version
    stamp_file(tmp_path, revision="abc", config_dirty="false", config_version=version)
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert load(FakeWorld(), cfg_dir, allow_dirty=True).vcs.source is None


def test_matching_stamp_wins_over_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)
    version = load(FakeWorld(), cfg_dir).version
    stamp_file(tmp_path, revision="abc", config_dirty=False, config_version=version)
    monkeypatch.setenv(vcs.ENV_REVISION, "from-env")
    cfg = load(FakeWorld(), cfg_dir, allow_dirty=False)
    assert cfg.vcs == VcsInfo("abc", False, "stamp_file", True)


def test_git_status_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)

    def fake_git(root: Path, *args: str) -> str | None:
        if args[:2] == ("rev-parse", "--is-inside-work-tree"):
            return "true"
        if args[:2] == ("rev-parse", "HEAD"):
            return "abc123"
        if args[0] == "status":
            return None  # git failed
        return "tracked"  # ls-files and anything else would look clean

    monkeypatch.setattr(vcs, "_run_git", fake_git)
    info = vcs.resolve_vcs(cfg_dir, "sha256:v", {}, ["manifest.toml"])
    assert info == VcsInfo(None, None, None, False)
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)

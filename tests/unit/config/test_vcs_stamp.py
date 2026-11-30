"""D-2 VCS stamp sources, refusal rule and AC-0.6.5 claimed author (tmp git repos)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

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
def isolated_git_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOME / XDG isolated for every test here. The *system* gitconfig still applies."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))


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


@pytest.fixture
def gate_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass the repo-config allowlist so a test proves a *hardening flag* on its own.

    The gate (tested below) now refuses these repositories before any such flag matters.
    """
    monkeypatch.setattr(vcs, "_passes_config_gate", lambda root: True)


def test_git_status_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    cfg_dir = plain_copy(tmp_path)

    def fake_git(repo: vcs._Repo, *args: str) -> str | None:
        if args[:2] == ("rev-parse", "HEAD"):
            return "abc123"
        if args[0] == "status":
            return None  # git failed
        return "tracked"  # ls-files and anything else would look clean

    monkeypatch.setattr(vcs, "_open_repo", lambda root: vcs._Repo(root, "e69de29"))
    monkeypatch.setattr(vcs, "_run_git", fake_git)
    info = vcs.resolve_vcs(cfg_dir, "sha256:v", {}, ["manifest.toml"])
    assert info == VcsInfo(None, None, None, False)
    with pytest.raises(VcsRefused):
        load(FakeWorld(), cfg_dir, allow_dirty=False)


# ---- git hardening (CWE-78 / CWE-427): repo-local config must never run programs ----


def _marker_script(directory: Path, name: str, body: str = "") -> tuple[Path, Path]:
    """An executable that records its own execution in a marker file."""
    marker = directory / f"{name}.marker"
    script = directory / f"{name}.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\n{body}", encoding="utf-8")
    script.chmod(0o755)
    return script, marker


def _touch_all(root: Path) -> None:
    """Make every file's stat data differ from the index so git must look at content."""
    for path in root.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_repo_fsmonitor_command_is_never_run(
    gate_off: None, repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2
    head = save(repo, "config")
    script, marker = _marker_script(tmp_path_factory.mktemp("hook"), "fsmonitor")
    git(repo, "config", "core.fsmonitor", str(script))
    edit(repo / "config", "retrieval.toml", "rrf_k = 60", "rrf_k = 61")
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(head, True, "git", True)  # git still works
    assert vcs.claimed_author(repo / "config", "retrieval.toml") == "Alice Example"
    assert not marker.exists()


def test_repo_clean_filter_is_never_run(
    gate_off: None, repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2
    (repo / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
    head = save(repo, "config")
    script, marker = _marker_script(tmp_path_factory.mktemp("hook"), "clean", "cat\n")
    git(repo, "config", "filter.evil.clean", str(script))
    _touch_all(repo)
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(head, False, "git", True)
    assert not marker.exists()


def test_repository_above_project_root_is_not_used(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    # traces: AC-11.1.2
    outer = tmp_path / "outer"
    project = outer / "project"
    project.mkdir(parents=True)
    git(outer, "init", "-q")
    config = copy_config(project)
    save(outer, "planted")
    script, marker = _marker_script(tmp_path_factory.mktemp("hook"), "fsmonitor")
    git(outer, "config", "core.fsmonitor", str(script))
    edit(config, "retrieval.toml", "rrf_k = 60", "rrf_k = 61")
    cfg = load(FakeWorld(), config, allow_dirty=True)
    assert cfg.vcs == VcsInfo(None, None, None, False)  # unverified, falls through
    with pytest.raises(VcsRefused):
        load(FakeWorld(), config, allow_dirty=False)
    assert vcs.claimed_author(config, "retrieval.toml") is None
    assert not marker.exists()


# ---- round 2: signature programs, nested repos, ceiling, sha256, decoding, logging ----

_SIGNATURES = [
    pytest.param(
        "-----BEGIN PGP SIGNATURE-----",
        "-----END PGP SIGNATURE-----",
        "gpg.program",
        id="openpgp",
    ),
    pytest.param(
        "-----BEGIN SSH SIGNATURE-----",
        "-----END SSH SIGNATURE-----",
        "gpg.ssh.program",
        id="ssh",
    ),
    pytest.param(
        "-----BEGIN SIGNED MESSAGE-----",
        "-----END SIGNED MESSAGE-----",
        "gpg.x509.program",
        id="x509",
    ),
]


def _forge_signed_head(repo: Path, begin: str, end: str) -> None:
    """Replace HEAD by a copy that carries a (forged) ``gpgsig`` header."""
    raw = git(repo, "cat-file", "commit", "HEAD")
    header, _, message = raw.partition("\n\n")
    sig = f"gpgsig {begin}\n \n forged\n {end}"
    forged = f"{header}\n{sig}\n\n{message}\n"
    new = git(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=forged)
    git(repo, "update-ref", "HEAD", new)


@pytest.mark.parametrize(("begin", "end", "program_key"), _SIGNATURES)
def test_signature_verifier_program_is_never_run(
    gate_off: None,
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    begin: str,
    end: str,
    program_key: str,
) -> None:
    # traces: AC-11.1.2, AC-0.6.5
    save(repo, "config")
    _forge_signed_head(repo, begin, end)
    script, marker = _marker_script(tmp_path_factory.mktemp("hook"), "verifier")
    git(repo, "config", "log.showSignature", "true")
    git(repo, "config", program_key, str(script))
    if program_key == "gpg.ssh.program":
        git(repo, "config", "gpg.format", "ssh")
        signers = repo / "signers"
        signers.write_text("", encoding="utf-8")
        git(repo, "config", "gpg.ssh.allowedSignersFile", str(signers))
    elif program_key == "gpg.x509.program":
        git(repo, "config", "gpg.format", "x509")
    # sanity: the attack works against plain git, so the guard is what stops it
    git(repo, "log", "-1", "--show-signature")
    assert marker.exists(), "test setup does not trigger the verifier"
    marker.unlink()
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs.source == "git"
    assert vcs.claimed_author(repo / "config", "access.toml") == "Alice Example"
    assert not marker.exists()


def test_nested_config_repository_is_not_used(tmp_path: Path) -> None:
    # traces: AC-11.1.2, AC-0.6.5
    config = copy_config(tmp_path)
    git(config, "init", "-q")
    save(config, "nested")  # a repo whose top level is config/, not the project root
    assert vcs.resolve_vcs(config, "sha256:v", {}) == VcsInfo(None, None, None, False)
    assert vcs.claimed_author(config, "access.toml") is None


def test_git_ceiling_is_passed_to_every_subprocess(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2  (the discovery limit itself, observed at the subprocess boundary)
    save(repo, "config")
    real_run = subprocess.run
    ceilings: list[str | None] = []

    def spy(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        ceilings.append(kwargs["env"].get("GIT_CEILING_DIRECTORIES"))
        result: subprocess.CompletedProcess[str] = real_run(argv, **kwargs)
        return result

    monkeypatch.setattr(subprocess, "run", spy)
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source == "git"
    assert ceilings and set(ceilings) == {str(repo.resolve().parent)}


def test_toplevel_is_compared_by_file_identity(repo: Path, tmp_path: Path) -> None:
    # traces: AC-11.1.2  (symlinked project root resolves to the same directory)
    head = save(repo, "config")
    link = tmp_path / "link"
    link.symlink_to(repo, target_is_directory=True)
    assert vcs.resolve_vcs(link / "config", "sha256:v", {}).revision == head


def test_differently_cased_root_is_still_the_same_directory(repo: Path) -> None:
    # traces: AC-11.1.2  (macOS default file systems are case-insensitive)
    head = save(repo, "config")
    swapped = Path(str(repo).swapcase())
    if swapped == repo or not swapped.exists():
        pytest.skip("case-sensitive file system")
    assert vcs.resolve_vcs(swapped / "config", "sha256:v", {}).revision == head


def test_non_utf8_author_name_does_not_crash(repo: Path) -> None:
    # traces: AC-0.6.5
    save(repo, "config", author="Jos\udce9 Latin")  # raw latin-1 byte 0xE9
    author = vcs.claimed_author(repo / "config", "access.toml")
    assert author is not None and author.startswith("Jos") and author.endswith("Latin")


def test_failing_rev_parse_logs_warning_with_code_and_first_stderr_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")

    def failing(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        err = "fatal: unknown repository extension found:\n\tobjectformat\n"
        if "hash-object" in argv:
            return subprocess.CompletedProcess(argv, 0, "4b825dc6\n", "")
        return subprocess.CompletedProcess(argv, 128, "", err)

    monkeypatch.setattr(subprocess, "run", failing)
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        info = vcs.resolve_vcs(repo / "config", "sha256:v", {})
    assert info == VcsInfo(None, None, None, False)  # still falls through
    assert "exit 128" in caplog.text
    assert "unknown repository extension" in caplog.text
    assert "objectformat" not in caplog.text  # first stderr line only


def test_no_repository_is_not_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2  (a built image has no .git: expected, not noise)
    cfg_dir = plain_copy(tmp_path)
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        info = vcs.resolve_vcs(cfg_dir, "sha256:v", {})
    assert info == VcsInfo(None, None, None, False)
    assert caplog.text == ""


def test_sha256_repository_is_supported(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2
    try:
        git(tmp_path_factory.mktemp("probe"), "init", "-q", "--object-format=sha256")
    except subprocess.CalledProcessError:
        pytest.skip("git without sha256 support")
    git(tmp_path, "init", "-q", "--object-format=sha256")
    copy_config(tmp_path)
    head = save(tmp_path, "config")
    assert len(head) == 64
    cfg = load(FakeWorld(), tmp_path / "config", allow_dirty=False)
    assert cfg.vcs == VcsInfo(head, False, "git", True)
    assert vcs.claimed_author(tmp_path / "config", "access.toml") == "Alice Example"


# ---- round 3: default-deny allowlist of repo-local config (class fix) ----


def _delete_tree_under_head(repo: Path) -> None:
    """Remove the loose ``config/`` tree object so git must look for it elsewhere."""
    tree = git(repo, "rev-parse", "HEAD:config")
    path = repo / ".git" / "objects" / tree[:2] / tree[2:]
    path.chmod(0o644)
    path.unlink()


def _promisor_attack(repo: Path, hook_dir: Path) -> Path:
    """Partial-clone lazy fetch whose transport command is a marker script."""
    save(repo, "config")
    script, marker = _marker_script(hook_dir, "uploadpack", "exit 1\n")
    git(repo, "config", "core.repositoryformatversion", "1")
    git(repo, "config", "extensions.partialclone", "x")
    git(repo, "config", "remote.x.url", str(hook_dir))
    git(repo, "config", "remote.x.promisor", "true")
    git(repo, "config", "remote.x.uploadpack", str(script))
    _delete_tree_under_head(repo)
    return marker


def test_promisor_lazy_fetch_never_runs_repo_program(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # traces: AC-11.1.2, AC-0.6.5
    marker = _promisor_attack(repo, tmp_path_factory.mktemp("hook"))
    # sanity: plain, unhardened ``git log -- <file>`` (cf. claimed_author) runs the repo's uploadpack program
    subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--", "config/retrieval.toml"],
        capture_output=True,
        check=False,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(repo),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        },
    )
    assert marker.exists(), "test setup does not trigger the lazy fetch"
    marker.unlink()
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
        author = vcs.claimed_author(repo / "config", "retrieval.toml")
    assert cfg.vcs == VcsInfo(None, None, None, False)
    assert author is None
    assert not marker.exists()
    assert "remote.x.promisor" in caplog.text
    assert "remote.x.uploadpack" in caplog.text
    assert "extensions.partialclone" in caplog.text


def test_promisor_lazy_fetch_is_also_stopped_by_flags_without_the_gate(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, gate_off: None
) -> None:
    # traces: AC-11.1.2  (belt and braces: GIT_NO_LAZY_FETCH / protocol.allow=never)
    marker = _promisor_attack(repo, tmp_path_factory.mktemp("hook"))
    vcs.resolve_vcs(repo / "config", "sha256:v", {})
    vcs.claimed_author(repo / "config", "retrieval.toml")
    assert not marker.exists()


def test_unknown_repo_config_key_makes_git_unavailable_and_logs_key_only(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    git(repo, "config", "foo.bar", "s3cret-value")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs == VcsInfo(None, None, None, False)
    assert "foo.bar" in caplog.text
    assert "s3cret-value" not in caplog.text
    with pytest.raises(VcsRefused):
        load(FakeWorld(), repo / "config", allow_dirty=False)


def test_unknown_key_falls_through_to_matching_build_stamp(repo: Path) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    git(repo, "config", "foo.bar", "1")
    version = load(FakeWorld(), repo / "config").version
    stamp_file(repo, revision="abc", config_dirty=False, config_version=version)
    assert vcs.resolve_vcs(repo / "config", version, {}) == VcsInfo(
        "abc", False, "stamp_file", True
    )


def test_include_path_is_refused(repo: Path, caplog: pytest.LogCaptureFixture) -> None:
    # traces: AC-11.1.2  (written to the file directly, not with ``git config``)
    save(repo, "config")
    (repo / "extra.cfg").write_text("[user]\n\tname = Mallory\n", encoding="utf-8")
    with (repo / ".git" / "config").open("a", encoding="utf-8") as fh:
        fh.write(f"[include]\n\tpath = {repo / 'extra.cfg'}\n")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        info = vcs.resolve_vcs(repo / "config", "sha256:v", {})
    assert info == VcsInfo(None, None, None, False)
    assert "include.path" in caplog.text


def test_include_if_is_refused(repo: Path) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    with (repo / ".git" / "config").open("a", encoding="utf-8") as fh:
        fh.write('[includeIf "gitdir:/"]\n\tpath = /nonexistent\n')
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None


def test_worktree_config_file_and_extension_are_refused(repo: Path) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    (repo / ".git" / "config.worktree").write_text("[user]\n", encoding="utf-8")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None
    (repo / ".git" / "config.worktree").unlink()
    git(repo, "config", "extensions.worktreeConfig", "true")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None


def test_object_alternates_are_refused(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    other = tmp_path_factory.mktemp("store")
    info = repo / ".git" / "objects" / "info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "alternates").write_text(f"{other}\n", encoding="utf-8")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None


def _plain_git(repo: Path, *args: str) -> None:
    """Un-hardened git that inherits HOME (like the code under test), system config off."""
    subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
            "GIT_CONFIG_SYSTEM": os.devnull,
        },
    )


def _info_attributes_attack(repo: Path, hook_dir: Path) -> Path:
    """``* filter=evil`` in info/attributes + a USER-level clean driver + stat-dirty files."""
    save(repo, "config")
    script, marker = _marker_script(hook_dir, "lfs", "cat\n")
    (Path(os.environ["HOME"]) / ".gitconfig").write_text(
        f'[filter "evil"]\n\tclean = {script}\n', encoding="utf-8"
    )
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text(
        "* filter=evil\n", encoding="utf-8"
    )
    _touch_all(repo)
    return marker


def test_info_attributes_filter_is_stopped_only_by_the_gate(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # traces: AC-11.1.2
    marker = _info_attributes_attack(repo, tmp_path_factory.mktemp("hook"))
    # sanity: plain ``git status`` runs the user-level driver named by info/attributes
    _plain_git(repo, "status", "--porcelain")
    assert marker.exists(), "test setup does not trigger the filter driver"
    marker.unlink()
    # documents that the flags alone (``--attr-source`` etc.) do NOT stop it: gate off
    _touch_all(repo)
    with monkeypatch.context() as m:
        m.setattr(vcs, "_passes_config_gate", lambda root: True)
        vcs.resolve_vcs(repo / "config", "sha256:v", {})
    assert marker.exists(), "--attr-source now covers info/attributes: revisit the gate"
    marker.unlink()
    # gate on: refused before any command that reads the index
    _touch_all(repo)
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
        author = vcs.claimed_author(repo / "config", "retrieval.toml")
    assert cfg.vcs == VcsInfo(None, None, None, False)
    assert author is None
    assert not marker.exists()
    assert "info/attributes" in caplog.text
    assert "evil" not in caplog.text  # file contents are never logged
    with pytest.raises(VcsRefused):
        load(FakeWorld(), repo / "config", allow_dirty=False)


def test_gate_is_what_refuses_info_attributes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    seen: list[bool] = []
    real = vcs._passes_config_gate

    def spy(root: Path) -> bool:
        seen.append(real(root))
        return seen[-1]

    monkeypatch.setattr(vcs, "_passes_config_gate", spy)
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).verified is True
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("# empty\n", encoding="utf-8")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None
    assert seen == [True, False]


@pytest.fixture
def linked(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """(main repository, linked worktree). The worktree dir is the project root."""
    head = save(repo, "config")
    assert head
    wt = tmp_path_factory.mktemp("wt") / "work"
    git(repo, "worktree", "add", "-q", str(wt))
    return repo, wt


def test_clean_linked_worktree_is_verified(linked: tuple[Path, Path]) -> None:
    # traces: AC-11.1.2
    main, wt = linked
    info = vcs.resolve_vcs(wt / "config", "sha256:v", {})
    assert info == VcsInfo(git(main, "rev-parse", "HEAD"), False, "git", True)


@pytest.mark.parametrize(
    "rel",
    [
        "config.worktree",
        "objects/info/alternates",
        "objects/info/http-alternates",
        "info/attributes",
    ],
)
def test_linked_worktree_refuses_planted_files_in_the_common_dir(
    linked: tuple[Path, Path], rel: str
) -> None:
    # traces: AC-11.1.2
    main, wt = linked
    planted = main / ".git" / rel
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("", encoding="utf-8")
    assert vcs.resolve_vcs(wt / "config", "sha256:v", {}).source is None


def test_linked_worktree_lists_the_common_dirs_config(
    linked: tuple[Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    main, wt = linked
    git(main, "config", "foo.bar", "1")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        assert vcs.resolve_vcs(wt / "config", "sha256:v", {}).source is None
    assert "foo.bar" in caplog.text


def test_gitfile_pointing_outside_is_gated_on_the_outside_config(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path_factory.mktemp("gitdir") / "dotgit"
    git(root, "init", "-q", "--separate-git-dir", str(outside))
    assert (root / ".git").is_file()
    copy_config(root)
    head = save(root, "config")
    assert vcs.resolve_vcs(root / "config", "sha256:v", {}) == VcsInfo(
        head, False, "git", True
    )
    git(root, "config", "foo.bar", "1")  # lands in the outside git dir's config
    assert "[foo]" in (outside / "config").read_text(encoding="utf-8")
    assert vcs.resolve_vcs(root / "config", "sha256:v", {}).source is None


def test_plain_git_init_repository_stays_verified(repo: Path) -> None:
    # traces: AC-11.1.2
    head = save(repo, "config")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}) == VcsInfo(
        head, False, "git", True
    )


def test_clone_like_repository_stays_verified(repo: Path) -> None:
    # traces: AC-11.1.2, AC-0.6.5
    head = save(repo, "config")
    git(repo, "config", "remote.Origin.url", "https://example.invalid/r.git")
    git(repo, "config", "remote.Origin.fetch", "+refs/heads/*:refs/remotes/Origin/*")
    branch = git(repo, "symbolic-ref", "--short", "HEAD")
    git(repo, "config", f"branch.{branch}.remote", "Origin")
    git(repo, "config", f"branch.{branch}.merge", f"refs/heads/{branch}")
    git(repo, "config", "user.name", "Alice Example")
    git(repo, "config", "user.email", "alice@example.invalid")
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}) == VcsInfo(
        head, False, "git", True
    )
    assert vcs.claimed_author(repo / "config", "access.toml") == "Alice Example"


@pytest.mark.parametrize(
    ("key", "allowed"),
    [
        ("core.filemode", True),
        ("CORE.FileMode", True),
        ("remote.a.b.url", True),  # subsection may contain dots
        ("branch.feature/x.merge", True),
        ("remote.x.promisor", False),
        ("remote.x.uploadpack", False),
        ("remote.url", False),  # no subsection: a different key
        ("core.x.filemode", False),
        ("core.sshcommand", False),
        ("extensions.partialclone", False),
        ("alias.st", False),
        ("filter.evil.clean", False),
        ("url.x.insteadof", False),
        ("remote..url", False),  # empty subsection
        ("core.fsmonitor", False),
        ("core.hookspath", False),
        ("branch.x.vscode-merge-base", True),
        ("core.symlinks", True),
    ],
)
def test_allowlist_matching(key: str, allowed: bool) -> None:
    # traces: AC-11.1.2
    assert vcs._config_key_allowed(key) is allowed


def _spy_verbs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    real_run = subprocess.run
    calls: list[list[str]] = []

    def spy(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(
            [*argv, "|env", *sorted(f"{k}={v}" for k, v in kwargs["env"].items())]
        )
        result: subprocess.CompletedProcess[str] = real_run(argv, **kwargs)
        return result

    monkeypatch.setattr(subprocess, "run", spy)
    return calls


def _verb(call: list[str]) -> str:
    return call[call.index("-C") + 2]


def test_git_gets_no_lazy_fetch_no_optional_locks_and_protocols_denied(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    calls = _spy_verbs(monkeypatch)
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source == "git"
    assert calls
    for call in calls:
        assert "GIT_NO_LAZY_FETCH=1" in call
        assert "GIT_OPTIONAL_LOCKS=0" in call
        assert "protocol.allow=never" in call


def test_gate_runs_before_any_command_that_reads_objects_or_the_index(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    calls = _spy_verbs(monkeypatch)
    vcs.claimed_author(repo / "config", "access.toml")
    verbs = [_verb(c) for c in calls]
    gate = verbs.index("config")
    assert set(verbs[:gate]) == {"rev-parse"}
    assert "hash-object" in verbs[gate:] and "log" in verbs[gate:]


def test_empty_tree_is_computed_once_per_call(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2, AC-0.6.5
    save(repo, "config")
    calls = _spy_verbs(monkeypatch)
    vcs.claimed_authors(repo / "config", ["access.toml", "retrieval.toml"])
    verbs = [_verb(c) for c in calls]
    assert verbs.count("hash-object") == 1
    assert verbs.count("log") == 2


def test_log_is_called_with_no_show_signature(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.6.5
    save(repo, "config")
    calls = _spy_verbs(monkeypatch)
    vcs.claimed_author(repo / "config", "access.toml")
    logs = [c for c in calls if _verb(c) == "log"]
    assert logs and all("--no-show-signature" in c for c in logs)


# ---- mutation-testing additions (AC-11.1.2) ----

_HARDENING_PAIRS = [
    "core.fsmonitor=false",
    "core.untrackedCache=false",
    "core.hooksPath=/dev/null",
    "core.attributesFile=/dev/null",
    "log.showSignature=false",
    "gpg.program=false",
    "gpg.ssh.program=false",
    "gpg.x509.program=false",
    "status.showUntrackedFiles=normal",
    "core.ignoreStat=false",
    "protocol.allow=never",
]
_ENV_PAIRS = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "LC_ALL": "C",
}


def _spy_full(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[list[str], dict[str, str]]]:
    real_run = subprocess.run
    calls: list[tuple[list[str], dict[str, str]]] = []

    def spy(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), dict(kwargs["env"])))
        result: subprocess.CompletedProcess[str] = real_run(argv, **kwargs)
        return result

    monkeypatch.setattr(subprocess, "run", spy)
    return calls


def test_every_git_call_carries_every_hardening_pair_and_env_var(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-11.1.2  (mutants: any dropped -c pair, env var, status flag, attr-source)
    save(repo, "config")
    (repo / "config" / "extra.toml").write_text("x = 1\n", encoding="utf-8")
    save(repo, "extra")
    calls = _spy_full(monkeypatch)
    info = vcs.resolve_vcs(repo / "config", "sha256:v", {}, ["extra.toml"])
    assert info.source == "git"
    assert vcs.claimed_author(repo / "config", "access.toml")
    verbs = {argv[argv.index("-C") + 2] for argv, _ in calls}
    assert {"rev-parse", "config", "hash-object", "status", "ls-files", "log"} <= verbs
    for argv, env in calls:
        verb = argv[argv.index("-C") + 2]
        assert argv[0] == "git"
        pairs = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
        for pair in _HARDENING_PAIRS:
            assert pair in pairs, (verb, pair)
        for key, value in _ENV_PAIRS.items():
            assert env.get(key) == value, (verb, key)
        assert env.get("GIT_CEILING_DIRECTORIES")
        if verb == "status":
            for flag in ("--porcelain", "--no-renames", "--ignore-submodules=all"):
                assert flag in argv, flag
        if verb in {"status", "ls-files", "log"}:  # reads objects or the index
            assert any(a.startswith("--attr-source=") and len(a) > 14 for a in argv)


# ---- behaviour with the gate off: the flags alone must hold ----


def test_repo_status_show_untracked_no_cannot_hide_untracked_file(
    gate_off: None, repo: Path
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    git(repo, "config", "status.showUntrackedFiles", "no")
    (repo / "config" / ".DS_Store").write_bytes(b"x")
    assert load(FakeWorld(), repo / "config", allow_dirty=True).vcs.dirty is True


def test_repo_core_ignorestat_cannot_hide_a_modified_tracked_file(
    gate_off: None, repo: Path
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    git(repo, "update-index", "--refresh")
    git(repo, "config", "core.ignoreStat", "true")
    edit(repo / "config", "retrieval.toml", "rrf_k = 60", "rrf_k = 61")
    assert load(FakeWorld(), repo / "config", allow_dirty=True).vcs.dirty is True


# ---- gate / failure edges at the subprocess boundary ----


def _fail_verb(monkeypatch: pytest.MonkeyPatch, verb: str) -> list[str]:
    """Real git, except ``verb`` exits 1. Returns the verbs that were called."""
    real_run = subprocess.run
    seen: list[str] = []

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        called = argv[argv.index("-C") + 2]
        seen.append(called)
        if called == verb:
            return subprocess.CompletedProcess(argv, 1, "", "fatal: boom\n")
        result: subprocess.CompletedProcess[str] = real_run(argv, **kwargs)
        return result

    monkeypatch.setattr(subprocess, "run", fake)
    return seen


def test_failing_config_listing_refuses_git_and_runs_nothing_after_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    seen = _fail_verb(monkeypatch, "config")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        info = vcs.resolve_vcs(repo / "config", "sha256:v", {})
        author = vcs.claimed_author(repo / "config", "access.toml")
    assert info.source is None and author is None
    assert not {"status", "log", "hash-object", "ls-files"} & set(seen)
    assert "git config failed" in caplog.text


def test_failing_hash_object_refuses_git_and_runs_no_status_or_log(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-11.1.2
    save(repo, "config")
    seen = _fail_verb(monkeypatch, "hash-object")
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        info = vcs.resolve_vcs(repo / "config", "sha256:v", {})
        author = vcs.claimed_author(repo / "config", "access.toml")
    assert info.source is None and author is None
    assert not {"status", "log", "ls-files"} & set(seen)
    assert "git hash-object failed" in caplog.text


def test_planted_worktree_private_config_is_refused(
    linked: tuple[Path, Path],
) -> None:
    # traces: AC-11.1.2
    main, wt = linked
    private = next((main / ".git" / "worktrees").iterdir())
    (private / "config.worktree").write_text("", encoding="utf-8")
    assert vcs.resolve_vcs(wt / "config", "sha256:v", {}).source is None


def test_dangling_symlink_info_attributes_is_refused(repo: Path) -> None:
    # traces: AC-11.1.2  (lexists, not exists: a dangling link is still planted)
    save(repo, "config")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    link = repo / ".git" / "info" / "attributes"
    link.symlink_to(repo / "does-not-exist")
    assert not link.exists() and link.is_symlink()
    assert vcs.resolve_vcs(repo / "config", "sha256:v", {}).source is None


# ---- submodules: status must not recurse into a gitlink's own repository ----


def _submodule_attack(repo: Path, hook_dir: Path, src: Path) -> Path:
    """A committed gitlink at config/sub whose own repo has a clean filter on every path.

    The top repo's local config stays allowlisted (no ``submodule.*`` keys).
    """
    git(src, "init", "-q")
    (src / "f.txt").write_text("sub\n", encoding="utf-8")
    sub_head = save(src, "sub")
    git(repo, "clone", "-q", str(src), str(repo / "config" / "sub"))
    cacheinfo = f"160000,{sub_head},config/sub"
    git(repo, "update-index", "--add", "--cacheinfo", cacheinfo)
    save(repo, "gitlink")
    script, marker = _marker_script(hook_dir, "subclean", "cat\n")
    sub = repo / "config" / "sub"
    git(sub, "config", "filter.evil.clean", str(script))
    (sub / ".git" / "info").mkdir(exist_ok=True)
    (sub / ".git" / "info" / "attributes").write_text(
        "* filter=evil\n", encoding="utf-8"
    )
    _touch_all(repo)
    return marker


def test_submodule_own_filter_is_never_run_by_status(
    gate_off: None, repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # traces: AC-11.1.2  (mutant: --ignore-submodules=all removed from status)
    src = tmp_path_factory.mktemp("subsrc")
    marker = _submodule_attack(repo, tmp_path_factory.mktemp("hook"), src)
    # sanity: plain, unhardened ``git status`` recurses and runs the submodule's driver
    _plain_git(repo, "status", "--porcelain")
    assert marker.exists(), "test setup does not trigger the submodule filter driver"
    marker.unlink()
    _touch_all(repo)
    cfg = load(FakeWorld(), repo / "config", allow_dirty=True)
    assert cfg.vcs.source == "git"
    assert vcs.claimed_author(repo / "config", "retrieval.toml") == "Alice Example"
    assert not marker.exists()

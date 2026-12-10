"""secret_scan: a planted fake secret is found; clean trees and fixtures pass."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fakes.gitrepo import git, save

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools" / "secret_scan.py"
# Built at runtime so no secret-shaped literal exists in the repository.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7" + "EXAMPLE"


def _isolated_env(home: Path) -> dict[str, str]:
    """Environment with no user/system git config, as tests.fakes.gitrepo uses."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }


def _scan(cwd: Path, *paths: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *paths],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=_isolated_env(cwd),
    )


def _plant(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'aws_access_key_id = "{FAKE_AWS_KEY}"\n', encoding="utf-8")


def test_planted_secret_detected_without_echoing_value(tmp_path: Path) -> None:
    _plant(tmp_path / "config" / "leaky.toml")
    proc = _scan(tmp_path, "config")
    assert proc.returncode == 1
    assert "leaky.toml:1:" in proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


def test_clean_tree_passes(tmp_path: Path) -> None:
    (tmp_path / "ok.toml").write_text('name = "kras"\n', encoding="utf-8")
    proc = _scan(tmp_path, ".")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_marked_fixture_directory_is_excluded(tmp_path: Path) -> None:
    _plant(tmp_path / "tests" / "fixtures" / "fake_secrets" / "fake.txt")
    assert _scan(tmp_path, ".").returncode == 0
    _plant(tmp_path / "tests" / "fixtures" / "other" / "fake.txt")
    assert _scan(tmp_path, ".").returncode == 1


def test_missing_path_is_error(tmp_path: Path) -> None:
    assert _scan(tmp_path, "nope").returncode == 2


def test_real_repo_config_is_clean() -> None:
    proc = _scan(ROOT, "config")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_exclusion_is_normalised_against_repo_root(tmp_path: Path) -> None:
    from tools import secret_scan

    root = tmp_path.resolve()
    fixture = root / "tests" / "fixtures" / "fake_secrets"
    fixture.mkdir(parents=True)
    (root / "other").mkdir()
    # absolute path, and a ``..`` spelling that previously dodged the prefix check
    assert secret_scan.is_excluded(fixture / "a.txt", root)
    assert secret_scan.is_excluded(
        root / "other" / ".." / fixture.relative_to(root) / "a.txt", root
    )
    assert not secret_scan.is_excluded(root / "other" / "a.txt", root)


def test_dotdot_spelling_of_excluded_file_is_not_scanned(tmp_path: Path) -> None:
    _plant(tmp_path / "tests" / "fixtures" / "fake_secrets" / "fake.txt")
    (tmp_path / "sub").mkdir()
    (tmp_path / "tests" / "fixtures" / "fake_secrets" / ".keep").write_text(
        "", encoding="utf-8"
    )
    git(tmp_path, "init", "-q")
    proc = _scan(tmp_path / "sub", "../tests/fixtures/fake_secrets/fake.txt")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_scan_batches_file_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import secret_scan

    calls: list[int] = []

    def fake_run(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        calls.append(len(cmd) - 1 - cmd.index("--"))
        return subprocess.CompletedProcess(cmd, 0, '{"results": {}}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert secret_scan.scan([f"f{i}" for i in range(5)], batch_size=2) == {}
    assert calls == [2, 2, 1]


def _scan_isolated(cwd: Path, home: Path) -> subprocess.CompletedProcess[str]:
    env = _isolated_env(home)
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "ok.txt").write_text("fine\n", encoding="utf-8")
    save(repo, "init")
    return repo


def _tracked_mode(repo: Path) -> subprocess.CompletedProcess[str]:
    proc = _scan_isolated(repo, repo.parent)
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr
    return proc


def test_tracked_mode_finds_committed_secret(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _plant(repo / "src" / "leak.py")
    save(repo, "leak")
    proc = _tracked_mode(repo)
    assert proc.returncode == 1
    assert "src/leak.py:1:" in proc.stdout


def test_tracked_mode_finds_untracked_unignored_secret(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _plant(repo / "new.py")
    proc = _tracked_mode(repo)
    assert proc.returncode == 1
    assert "new.py:1:" in proc.stdout


def test_tracked_mode_skips_gitignored_secret(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text("local.env\n", encoding="utf-8")
    save(repo, "ignore")
    _plant(repo / "local.env")
    proc = _tracked_mode(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_baseline_manifest_files_are_excluded(tmp_path: Path) -> None:
    _plant(tmp_path / ".harness" / "baselines" / "x.manifest.json")
    proc = _scan(tmp_path, ".")
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "rel",
    [
        ".harness/baselines/other.json",
        ".harness/notes.txt",
        ".harness/baselines/sub/x.manifest.json",
        ".harness/x.manifest.json",
        "baselines/x.manifest.json",
        "app/.harness/baselines/x.manifest.json",
        "a/b/x.manifest.json",
        ".harness/other/x.manifest.json",
        "app/baselines/x.manifest.json",
        "other/baselines/x.manifest.json",
        "normal.txt",
    ],
)
def test_only_baseline_manifests_are_excluded_from_the_harness_dir(
    tmp_path: Path, rel: str
) -> None:
    _plant(tmp_path / rel)
    proc = _scan(tmp_path, ".")
    assert proc.returncode == 1
    assert f"{rel}:1:" in proc.stdout


PROVENANCE_BASELINE = "tests/golden/baselines/oncotree_provenance.json"
# Built at runtime: a 64-char hex digest, which the entropy detector reports.
HEX_DIGEST = "".join(f"{(i * 7 + 3) % 16:x}{(i * 5 + 11) % 16:x}" for i in range(32))


def _plant_hex(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'{{\n  "sha256": "{HEX_DIGEST}"\n}}\n', encoding="utf-8")


# traces: AC-0.7.9
def test_oncotree_provenance_baseline_is_excluded(tmp_path: Path) -> None:
    _plant_hex(tmp_path / PROVENANCE_BASELINE)
    proc = _scan(tmp_path, ".")
    assert proc.returncode == 0, proc.stdout + proc.stderr


# traces: AC-0.7.9
@pytest.mark.parametrize(
    "rel",
    [
        "tests/golden/baselines/other.json",
        PROVENANCE_BASELINE + ".bak",
        "tests/golden/baselines/sub/oncotree_provenance.json",
        "golden/baselines/oncotree_provenance.json",
        "app/" + PROVENANCE_BASELINE,
    ],
)
def test_only_the_provenance_baseline_is_excluded_from_golden_baselines(
    tmp_path: Path, rel: str
) -> None:
    _plant_hex(tmp_path / rel)
    proc = _scan(tmp_path, ".")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert f"{rel}:1:" in proc.stdout or f"{rel}:2:" in proc.stdout
    assert HEX_DIGEST not in proc.stdout + proc.stderr


def test_tracked_mode_skips_fake_secret_fixtures(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _plant(repo / "tests" / "fixtures" / "fake_secrets" / "k.txt")
    save(repo, "fixture")
    proc = _tracked_mode(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_tracked_mode_ignores_deleted_tracked_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "ok.txt").unlink()  # still in the index, gone from disk
    proc = _tracked_mode(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "clean (0 files)" in proc.stdout


def test_similar_prefixes_are_not_excluded(tmp_path: Path) -> None:
    from tools import secret_scan

    root = tmp_path.resolve()
    assert not secret_scan.is_excluded(root / "fake_secrets_x" / "a.txt", root)
    sibling = root / "tests" / "fixtures" / "fake_secrets_x" / "a.txt"
    assert not secret_scan.is_excluded(sibling, root)
    nested = root / "a" / "tests" / "fixtures" / "fake_secrets" / "x"
    assert not secret_scan.is_excluded(nested, root)
    assert secret_scan.is_excluded(
        root / "tests" / "fixtures" / "fake_secrets" / "x", root
    )


def test_file_outside_repo_root_is_scanned_without_traceback(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = tmp_path / "outside"
    _plant(outside / "x.txt")
    proc = _scan(repo, str(outside / "x.txt"))
    assert proc.returncode == 1
    assert "x.txt:1:" in proc.stdout
    assert "Traceback" not in proc.stderr
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


def test_scan_merges_findings_across_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools import secret_scan

    batches = iter(
        [
            {"a.txt": [{"line_number": 1, "type": "T"}]},
            {"b.txt": [{"line_number": 2, "type": "T"}]},
        ]
    )

    def fake_run(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"results": next(batches)}), ""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = secret_scan.scan(["a.txt", "b.txt"], batch_size=1)
    assert set(out) == {"a.txt", "b.txt"}


@pytest.mark.parametrize("failure", ["called", "not_json", "no_results"])
def test_detect_secrets_failure_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from tools import secret_scan

    target = tmp_path / "f.txt"
    target.write_text("x\n", encoding="utf-8")
    real_run = subprocess.run

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "git":
            return real_run(cmd, **kw)  # type: ignore[call-overload,no-any-return]
        if failure == "called":
            raise subprocess.CalledProcessError(3, cmd)
        stdout = "not json" if failure == "not_json" else "{}"
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert secret_scan.main([str(target)]) == 2


# traces: AC-11.4.1
def test_every_detect_secrets_batch_passes_no_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools import secret_scan

    cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"results": {}}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    secret_scan.scan([f"f{i}" for i in range(5)], batch_size=2)
    assert len(cmds) == 3
    assert all("--no-verify" in c for c in cmds)


# traces: AC-11.4.1
def test_aws_key_pair_is_found_with_network_blocked(tmp_path: Path) -> None:
    """Real scanner in a child process whose sockets all raise (sitecustomize, inherited by
    detect-secrets' own child). Without verification disabled, the AWS plugin tries an STS
    call and the scan errors out instead of reporting the finding."""
    import base64
    import hashlib

    # Both values are built at runtime; neither is printed or stored in the repository.
    key_id = "AKIA" + "QYLP" * 4
    secret = base64.b64encode(hashlib.sha256(b"kras-test").digest()).decode()[:40]
    target = tmp_path / "creds.txt"
    target.write_text(
        f'aws_access_key_id = "{key_id}"\naws_secret_access_key = "{secret}"\n',
        encoding="utf-8",
    )
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(
        "import socket\n"
        "def _refuse(*a, **k):\n"
        "    raise RuntimeError('network blocked')\n"
        "for _n in ('connect', 'connect_ex', 'sendto', 'sendmsg'):\n"
        "    setattr(socket.socket, _n, _refuse)\n"
        "for _n in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):\n"
        "    setattr(socket, _n, _refuse)\n",
        encoding="utf-8",
    )
    env = _isolated_env(tmp_path)
    env["PYTHONPATH"] = str(hook)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(target)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert "creds.txt:1:" in proc.stdout
    assert key_id not in out
    assert secret not in out


# traces: AC-11.4.1
def test_findings_from_every_scan_group_are_merged(tmp_path: Path) -> None:
    """One run, three groups (inside cwd, and two distinct outside parents): none may be lost."""
    repo = _repo(tmp_path)
    _plant(repo / "inside.txt")
    out1 = tmp_path / "outside"
    out2 = tmp_path / "o2"
    _plant(out1 / "x.txt")
    _plant(out2 / "y.txt")
    proc = _scan(repo, "inside.txt", str(out1 / "x.txt"), str(out2 / "y.txt"))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    for expected in (
        "inside.txt:1:",
        f"{out1.resolve().as_posix()}/x.txt:1:",
        f"{out2.resolve().as_posix()}/y.txt:1:",
    ):
        assert any(ln.startswith(expected) for ln in lines), proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


# traces: AC-11.4.1
def test_same_basename_in_two_outside_dirs_reported_with_absolute_prefix(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    a = tmp_path / "a"
    b = tmp_path / "b"
    _plant(a / "x.txt")
    _plant(b / "x.txt")
    proc = _scan(repo, str(a / "x.txt"), str(b / "x.txt"))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    for d in (a, b):
        expected = f"{d.resolve().as_posix()}/x.txt:1:"
        assert sum(ln.startswith(expected) for ln in lines) == 1, proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


# traces: AC-11.4.1
@pytest.mark.parametrize("option_name", ["--exclude-lines=.*", "--exclude-files=.*"])
def test_tracked_file_named_like_an_option_cannot_silence_scan(
    tmp_path: Path, option_name: str
) -> None:
    repo = _repo(tmp_path)
    _plant(repo / "leak.txt")
    (repo / option_name).write_text("x\n", encoding="utf-8")
    git(repo, "add", "--", option_name)
    proc = _tracked_mode(repo)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert any(
        ln.startswith("leak.txt:1:") for ln in proc.stdout.splitlines()
    ), proc.stdout
    assert "./" not in proc.stdout


# traces: AC-11.4.1
def test_outside_file_with_leading_dash_basename_is_scanned(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = tmp_path / "outside"
    _plant(outside / "-x.txt")
    proc = _scan(repo, str(outside / "-x.txt"))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    expected = f"{outside.resolve().as_posix()}/-x.txt:1:"
    assert any(ln.startswith(expected) for ln in proc.stdout.splitlines()), proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


# traces: AC-11.4.1
def test_relative_outside_path_from_subdirectory_is_scanned(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    sub = repo / "sub"
    sub.mkdir()
    outside = tmp_path / "o"
    _plant(outside / "x.txt")
    proc = _scan(sub, "../../o/x.txt")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    expected = f"{outside.resolve().as_posix()}/x.txt:1:"
    assert any(ln.startswith(expected) for ln in proc.stdout.splitlines()), proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


# traces: AC-11.4.1
@pytest.mark.parametrize("mode", ["explicit", "tracked"])
def test_dotfile_and_dot_directory_names_are_reported_verbatim(
    tmp_path: Path, mode: str
) -> None:
    repo = _repo(tmp_path)
    _plant(repo / ".env.x")
    _plant(repo / ".github" / "ci.yml")
    if mode == "explicit":
        proc = _scan(repo, ".env.x", ".github/ci.yml")
    else:
        save(repo, "dotfiles")
        proc = _tracked_mode(repo)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    for expected in (".env.x:1:", ".github/ci.yml:1:"):
        assert sum(ln.startswith(expected) for ln in lines) == 1, proc.stdout
    assert FAKE_AWS_KEY not in proc.stdout + proc.stderr


# traces: AC-11.4.1
def test_every_path_argument_after_double_dash_is_dot_slash_or_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import secret_scan

    inside_dir = tmp_path / "in"
    inside_dir.mkdir()
    outside_dir = tmp_path / "out"
    outside_dir.mkdir()
    monkeypatch.chdir(inside_dir)
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"results": {}}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    names = ["-x.txt", "--exclude-lines=.*", "plain.txt", ".env.x"]
    secret_scan.scan([*names, str(outside_dir / "-y.txt")], batch_size=2)

    assert len(commands) == 3  # two inside batches, one outside group
    args_after = [a for c in commands for a in c[c.index("--") + 1 :]]
    assert len(args_after) == 5
    for arg in args_after:
        assert arg.startswith("./") or arg.startswith("/"), arg

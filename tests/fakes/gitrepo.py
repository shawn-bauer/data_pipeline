"""Real tmp git repositories for VCS tests (the subprocess boundary is real git)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git(
    repo: Path, *args: str, author: str = "Alice Example", stdin: str | None = None
) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": "author@example.invalid",
        "GIT_AUTHOR_DATE": "2026-11-29T10:00:00Z",
        "GIT_COMMITTER_DATE": "2026-11-29T10:00:00Z",
    }
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        input=stdin,
    )
    return out.stdout.strip()


def save(repo: Path, message: str, author: str = "Alice Example") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, author=author)
    return git(repo, "rev-parse", "HEAD")

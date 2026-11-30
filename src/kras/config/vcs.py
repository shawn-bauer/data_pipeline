"""VCS stamp, refusal rule and claimed author (design D-2 "VCS revision", AC-0.6.5).

Sources are tried in this order:
  1. ``git``, when a work tree with at least one revision is available. ``dirty`` comes
     from ``git status --porcelain -- .`` run inside ``config/``. ``verified: true``.
  2. A build-time file ``build-stamp.json`` next to ``config/`` (outside it). It is
     ``verified: true`` only if its ``config_version`` equals the one just computed;
     otherwise it is stale: ``dirty: true, verified: false`` and a warning is logged.
  3. ``KRAS_VCS_REVISION`` / ``KRAS_VCS_CONFIG_DIRTY``: recorded, always ``verified: false``.
  4. Otherwise ``revision: null, dirty: null, verified: false``.

Git is reached only through :func:`_run_git`, a ``subprocess`` boundary.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from kras.config.types import VcsInfo, VcsRefused

log = logging.getLogger("kras.config")

BUILD_STAMP_NAME = "build-stamp.json"
ENV_REVISION = "KRAS_VCS_REVISION"
ENV_DIRTY = "KRAS_VCS_CONFIG_DIRTY"
_GIT_TIMEOUT_SECONDS = 5


def _run_git(config_root: Path, *args: str) -> str | None:
    """Run git inside ``config_root``; return stripped stdout, or None if git failed."""
    # Inherited GIT_* variables (GIT_DIR, GIT_INDEX_FILE under a hook) must not redirect us.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    try:
        # Fixed argv, no shell, no untrusted input.
        result = subprocess.run(
            ["git", "-C", str(config_root), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _from_git(config_root: Path, listed_files: Sequence[str]) -> VcsInfo | None:
    if _run_git(config_root, "rev-parse", "--is-inside-work-tree") != "true":
        return None
    revision = _run_git(config_root, "rev-parse", "HEAD")
    if not revision:  # a work tree without any revision has nothing to stamp
        return None
    status = _run_git(config_root, "status", "--porcelain", "--", ".")
    if status is None:
        return None
    dirty = bool(status)
    if not dirty and listed_files:
        # A listed file that is untracked or ignored is not in the revision: dirty.
        tracked = _run_git(
            config_root, "ls-files", "--error-unmatch", "--", *listed_files
        )
        dirty = tracked is None
    return VcsInfo(revision=revision, dirty=dirty, source="git", verified=True)


def _from_stamp_file(config_root: Path, config_version: str) -> VcsInfo | None:
    path = config_root.parent / BUILD_STAMP_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable %s: %s", path, exc)
        return None
    if not (
        isinstance(raw, dict)
        and isinstance(raw.get("revision"), str)
        and isinstance(raw.get("config_dirty"), bool)
        and isinstance(raw.get("config_version"), str)
    ):
        log.warning("ignoring malformed %s", path)
        return None
    if raw["config_version"] == config_version:
        return VcsInfo(raw["revision"], raw["config_dirty"], "stamp_file", True)
    log.warning(
        "%s is stale: it was built from config %s but config/ hashes to %s "
        "(bind-mounted or edited after the build?)",
        path,
        raw["config_version"],
        config_version,
    )
    return VcsInfo(raw["revision"], True, "stamp_file", False)


def _from_env(env: Mapping[str, str]) -> VcsInfo | None:
    revision = env.get(ENV_REVISION) or None
    dirty_text = env.get(ENV_DIRTY)
    if revision is None and dirty_text is None:
        return None
    dirty: bool | None = None
    if dirty_text is not None:
        lowered = dirty_text.strip().lower()
        if lowered in ("true", "false"):
            dirty = lowered == "true"
        else:
            log.warning("ignoring %s=%r: expected true or false", ENV_DIRTY, dirty_text)
    return VcsInfo(revision, dirty, "env", False)


def resolve_vcs(
    config_root: Path,
    config_version: str,
    env: Mapping[str, str],
    listed_files: Sequence[str] = (),
) -> VcsInfo:
    """Resolve the VCS stamp for ``config_root`` (see module docstring for the order).

    ``listed_files`` are the manifest and section files; with git, any that is not
    tracked makes the stamp dirty.
    """
    return (
        _from_git(config_root, listed_files)
        or _from_stamp_file(config_root, config_version)
        or _from_env(env)
        or VcsInfo(revision=None, dirty=None, source=None, verified=False)
    )


# traces: AC-11.1.2
def enforce_refusal(vcs: VcsInfo, allow_dirty: bool) -> None:
    """D-2 refusal rule: a manifest-producing run needs ``verified`` and not ``dirty``.

    Anything else (dirty, stale stamp, env-sourced, unknown) is refused unless the run was
    started with the explicit override, in which case a warning is logged and the stamp
    records the values as they are.
    """
    if vcs.verified and vcs.dirty is False:
        return
    detail = (
        f"revision={vcs.revision!r} dirty={vcs.dirty!r} source={vcs.source!r} "
        f"verified={vcs.verified!r}"
    )
    if allow_dirty:
        log.warning(
            "configuration VCS stamp is not verified and clean (%s); allow_dirty set",
            detail,
        )
        return
    raise VcsRefused(
        f"refusing to start: configuration VCS stamp is not verified and clean ({detail}); "
        "save config/ to version control or pass the explicit allow_dirty override"
    )


# traces: AC-0.6.5
def claimed_author(config_root: Path, filename: str) -> str | None:
    """Author name of the last revision touching ``config/<filename>``, or None (AC-0.6.5).

    Unverified: it is a claim from VCS metadata, never used for authorization.
    """
    return claimed_authors(config_root, [filename])[filename]


def claimed_authors(
    config_root: Path, filenames: Sequence[str]
) -> dict[str, str | None]:
    """One claimed author per file (None where git metadata is unavailable)."""
    if _run_git(config_root, "rev-parse", "--is-inside-work-tree") != "true":
        return dict.fromkeys(filenames)
    authors: dict[str, str | None] = {}
    for name in filenames:
        authors[name] = (
            _run_git(config_root, "log", "-1", "--format=%an", "--", name) or None
        )
    return authors

"""VCS stamp, refusal rule and claimed author (design D-2 "VCS revision", AC-0.6.5).

Sources are tried in this order:
  1. ``git``, when the project root (``config_root.parent``) is itself the top level of a
     work tree with at least one revision. A repository above the root, or a nested one
     at ``config/``, is not ours: git is treated as unavailable. ``dirty`` comes from
     ``git status --porcelain -- .`` run inside ``config/``; listed files that are not
     tracked also make it dirty. ``source="git", verified=True``. "verified" is a claim
     made by the repository itself, not an attestation.
  2. A build-time file ``build-stamp.json`` next to ``config/`` (outside it).
     ``source="stamp_file"``; ``verified=True`` only if its ``config_version`` equals the
     one just computed; otherwise it is stale: ``dirty=True, verified=False`` and a
     warning is logged.
  3. ``KRAS_VCS_REVISION`` / ``KRAS_VCS_CONFIG_DIRTY``: ``source="env"``, always
     ``verified=False``.
  4. Otherwise ``VcsInfo(None, None, None, False)``.

Paths: git is pointed at ``config_root`` and finds the top level itself (a real path),
compared with ``config_root.parent`` by file identity (``os.path.samefile``), so symlinks
and case-insensitive file systems are handled. The stamp file is read from the
*unresolved* ``config_root.parent``: it is a plain file lookup, not a trust decision, and
a symlinked root should find the stamp next to the path the operator configured.

Git is reached only through :func:`_run`, a ``subprocess`` boundary. Requires git
>= 2.44 (``--attr-source``, ``GIT_NO_LAZY_FETCH``); older git fails and is treated as
unavailable.

Repo-config gate (default deny, CWE-78/CWE-427): git has many repo-local config keys that
make it run programs or fetch (``core.fsmonitor``, ``filter.*``, ``remote.*.uploadpack``
with a promisor remote, ``core.sshCommand``, ``include.*``, ...). Closing them key by key
is a losing game, so before any command that reads objects or the index, the repo-local
config is listed (names only, by a command that executes nothing) and every key must be in
``_ALLOWED_PLAIN`` / ``_ALLOWED_SUBSECTION``. Otherwise git is treated as unavailable and
a warning names the offending keys (never values). The gate also refuses ``config.worktree``,
object alternates and ``info/attributes`` (``--attr-source`` does not neutralise the
latter), in the git dir and the common dir. Check-then-use race: accepted residual. System and user-level (``~/.gitconfig``, XDG) git config are NOT
covered by the gate and still apply in production: they belong to the operator, not to the
(attacker-writable) work tree.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from kras.config.types import VcsInfo, VcsRefused

log = logging.getLogger("kras.config")

BUILD_STAMP_NAME = "build-stamp.json"
ENV_REVISION = "KRAS_VCS_REVISION"
ENV_DIRTY = "KRAS_VCS_CONFIG_DIRTY"
_GIT_TIMEOUT_SECONDS = 5


# Git runs on a working tree that may be attacker-writable (a bind-mounted or checked-out
# config/). Repo-local config and attributes can name programs git would execute, so every
# call is neutralised. traces: AC-11.1.2 (CWE-78, CWE-427)
#   core.fsmonitor=false      no fsmonitor hook/command is run by status/ls-files.
#   core.untrackedCache=false no untracked-cache side effects.
#   core.hooksPath=/dev/null  no hooks from .git/hooks or a repo-set hooksPath.
#   core.attributesFile=...   no user-level attributes file.
#   log.showSignature=false   (+ ``--no-show-signature`` on log) a signed commit must not
#   gpg.*program=false        make git run a verifier named by repo config; the programs
#                             are also replaced so no signature path can execute one.
#   status.showUntrackedFiles=normal, core.ignoreStat=false
#                             a repo cannot hide untracked files or make git trust stale
#                             stat data.
#   --attr-source=<empty>     attributes come from the empty tree, so the work tree's
#                             .gitattributes cannot attach a ``filter.<driver>.clean`` (or
#                             textconv/diff) driver to a path. It does NOT cover
#                             ``$GIT_DIR/info/attributes`` (confirmed on git 2.54): that
#                             file is refused by the repo-config gate instead. The empty
#                             tree id is asked of git itself (``hash-object``), so sha1 and
#                             sha256 repositories both work.
#   protocol.allow=never      no transport (ext::, file, ssh) may be started by a fetch.
# These are belt and braces behind the repo-config gate below, which refuses any repo whose
# local config has a key outside the allowlist.
# Residual risk: git itself, the user's PATH, the system and user-level gitconfig, and index
# bits (assume-unchanged / skip-worktree) that can still misreport cleanliness. Accepted:
# the gate is check-then-use, so someone with write access to .git who swaps its config or
# info/attributes between the gate and the later git commands during one run is not stopped.
_BASE_HARDENING = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    f"core.attributesFile={os.devnull}",
    "-c",
    "log.showSignature=false",
    "-c",
    "gpg.program=false",
    "-c",
    "gpg.ssh.program=false",
    "-c",
    "gpg.x509.program=false",
    "-c",
    "status.showUntrackedFiles=normal",
    "-c",
    "core.ignoreStat=false",
    "-c",
    "protocol.allow=never",
)

# Repo-local config keys git writes itself on macOS/Linux and that cannot run a program.
# Matched case-insensitively on section and variable (git lower-cases both).
_ALLOWED_PLAIN = frozenset(
    {
        "core.repositoryformatversion",
        "core.filemode",
        "core.bare",
        "core.logallrefupdates",
        "core.ignorecase",  # written by git init on case-insensitive file systems
        "core.precomposeunicode",  # written by git init on macOS
        "core.symlinks",  # written by git init where symlinks are unsupported
        "extensions.objectformat",  # sha256 repositories
        "user.name",
        "user.email",
    }
)
# (section, variable) pairs with an arbitrary subsection: remote.<name>.url etc.
_ALLOWED_SUBSECTION = frozenset(
    {
        ("remote", "url"),
        ("remote", "fetch"),
        ("branch", "remote"),
        ("branch", "merge"),
        # VS Code writes it on clone/checkout; inert metadata for its own UI.
        ("branch", "vscode-merge-base"),
    }
)


def _git_env(config_root: Path) -> dict[str, str]:
    # Inherited GIT_* variables (GIT_DIR, GIT_INDEX_FILE under a hook) must not redirect us.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ATTR_NOSYSTEM"] = "1"
    env["GIT_NO_LAZY_FETCH"] = "1"  # a missing object is an error, never a child fetch
    env["GIT_OPTIONAL_LOCKS"] = "0"  # status must not write the index
    # Never discover a repository above the expected project root (config_root.parent):
    # git does not search the ceiling directory itself, so the ceiling is the root's parent.
    env["GIT_CEILING_DIRECTORIES"] = str(config_root.resolve().parent.parent)
    env["LC_ALL"] = "C"
    return env


def _exec(
    config_root: Path, hardening: Sequence[str], args: Sequence[str]
) -> subprocess.CompletedProcess[str] | None:
    """One git subprocess; None if it could not be run at all."""
    try:
        # Fixed argv, no shell; callers put untrusted paths after ``--``.
        return subprocess.run(
            ["git", *hardening, "-C", str(config_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",  # a non-UTF-8 author name must not crash the loader
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=_git_env(config_root),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _note_failure(what: str, result: subprocess.CompletedProcess[str]) -> None:
    """Make "git is installed but refused" visible; "no repository" is the normal case."""
    lines = result.stderr.strip().splitlines()
    first = lines[0] if lines else ""
    if "not a git repository" in first:
        log.debug("git: no repository (%s)", what)
        return
    log.warning(
        "git %s failed (exit %d: %s); VCS stamp falls back to other sources "
        "(git >= 2.44 is required)",
        what,
        result.returncode,
        first or "no stderr",
    )


def _run(config_root: Path, args: Sequence[str], tree: str | None = None) -> str | None:
    """Run hardened git inside ``config_root``; stdout stripped, or None if git failed.

    ``tree`` (the empty tree id) switches attribute lookup to the empty tree.
    """
    hardening = (*_BASE_HARDENING, f"--attr-source={tree}") if tree else _BASE_HARDENING
    result = _exec(config_root, hardening, args)
    if result is None:
        return None
    if result.returncode != 0:
        if tuple(args[:1]) in (("rev-parse",), ("hash-object",), ("config",)):
            _note_failure(args[0], result)
        return None
    return result.stdout.strip()


@dataclass(frozen=True)
class _Repo:
    """A repository that passed the gate; ``tree`` is the empty tree id, computed once."""

    root: Path
    tree: str


def _run_git(repo: _Repo, *args: str) -> str | None:
    return _run(repo.root, args, repo.tree)


def _config_key_allowed(key: str) -> bool:
    key = key.strip()
    if key.lower() in _ALLOWED_PLAIN:
        return True
    section, _, rest = key.partition(".")
    subsection, dot, variable = rest.rpartition(".")
    # A two-part key (no dot in ``rest``) can only be allowed through _ALLOWED_PLAIN.
    return bool(dot and subsection) and (
        (section.lower(), variable.lower()) in _ALLOWED_SUBSECTION
    )


def _passes_config_gate(config_root: Path) -> bool:
    """Default-deny gate on the repo-local config; runs before objects/index are read.

    The config is read with ``git config --local --list --null --name-only
    --no-includes``: a pure file read that runs nothing and never prints values, so it
    cannot trigger a program, a fetch or a hook. A hand-written parser was rejected: git's
    own reader already resolves gitfile indirection (``.git`` files, linked worktrees) and
    quoting/continuation rules, and a second parser could disagree with git about what is
    a key. ``include.path`` is not followed but is itself a key, hence refused.
    """
    listing = _run(
        config_root,
        ["config", "--local", "--list", "--null", "--name-only", "--no-includes"],
    )
    if listing is None:
        return False
    offenders = sorted(
        {key for key in listing.split("\0") if key and not _config_key_allowed(key)}
    )
    if offenders:
        log.warning(
            "git repository config has keys outside the allowlist %s; git treated as "
            "unavailable (remove them or use a build stamp)",
            offenders,
        )
        return False
    git_dir = _run(config_root, ["rev-parse", "--absolute-git-dir"])
    common = _run(
        config_root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]
    )
    if not git_dir or not common:
        return False
    refused: set[str] = set()
    for base in {git_dir, common}:
        # config.worktree is a second, per-worktree config; alternates make git read
        # another (possibly promisor / outside-the-tree) object store.
        for rel in (
            "config.worktree",
            "objects/info/alternates",
            "objects/info/http-alternates",
            # --attr-source does not neutralise this file: ``* filter=x`` + a user-level
            # filter.x.clean (e.g. git-lfs) would run a program on a stat-dirty file.
            "info/attributes",
        ):
            if os.path.lexists(os.path.join(base, rel)):
                refused.add(rel)
    if refused:
        log.warning(
            "git repository has %s (contents not read); git treated as unavailable",
            sorted(refused),
        )
        return False
    return True


def _open_repo(config_root: Path) -> _Repo | None:
    """The repository at the project root, if git may be used on it at all.

    Order matters: ``rev-parse`` only locates the repository, then the config gate, and
    only then anything that reads objects or the index. The project root is
    ``config_root.parent``; a repository above it, or a nested one, is not ours. The
    empty tree id (sha1 or sha256, asked of git) is computed once per call.
    """
    if _run(config_root, ["rev-parse", "--is-inside-work-tree"]) != "true":
        return None
    top = _run(config_root, ["rev-parse", "--show-toplevel"])
    if not top:
        return None
    try:
        if not os.path.samefile(top, config_root.parent):
            return None
    except OSError:
        return None
    if not _passes_config_gate(config_root):
        return None
    tree = _run(config_root, ["hash-object", "-t", "tree", os.devnull])
    return _Repo(config_root, tree) if tree else None


def _from_git(config_root: Path, listed_files: Sequence[str]) -> VcsInfo | None:
    repo = _open_repo(config_root)
    if repo is None:
        return None
    revision = _run_git(repo, "rev-parse", "HEAD")
    if not revision:  # a work tree without any revision has nothing to stamp
        return None
    status = _run_git(
        repo,
        "status",
        "--porcelain",
        "--no-renames",
        "--ignore-submodules=all",
        "--",
        ".",
    )
    if status is None:
        return None
    dirty = bool(status)
    if not dirty and listed_files:
        # A listed file that is untracked or ignored is not in the revision: dirty.
        tracked = _run_git(repo, "ls-files", "--error-unmatch", "--", *listed_files)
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
    repo = _open_repo(config_root)
    if repo is None:
        return dict.fromkeys(filenames)
    authors: dict[str, str | None] = {}
    for name in filenames:
        authors[name] = (
            _run_git(
                repo,
                "log",
                "-1",
                "--no-show-signature",
                "--format=%an",
                "--",
                name,
            )
            or None
        )
    return authors

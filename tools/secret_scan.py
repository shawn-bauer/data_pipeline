#!/usr/bin/env python3
"""Secret scan over git-tracked files (or explicit paths) using detect-secrets.

detect-secrets (Yelp, Apache-2.0) is a pinned dev dependency. Findings print as
``path:line: type`` and never include the secret value. Exit 1 on any finding.

Three locations are excluded (see EXCLUDED_PREFIXES and EXCLUDED_GLOBS):
``tests/fixtures/fake_secrets/``, which holds fixtures that intentionally contain fake
secrets; ``.harness/baselines/*.manifest.json``; and the single file
``tests/golden/baselines/oncotree_provenance.json``. The manifests are written by the
harness, tracked in git as the audit record, and hold content hashes, which the entropy
detectors report as secrets. The provenance baseline holds the raw and canonical sha256
values that the OncoTree attribution baseline must record, and JSON cannot carry the
allow pragma. Nothing else under ``.harness/`` or ``tests/golden/baselines/`` is
excluded. A single line can also carry
the detect-secrets marker ``pragma: allowlist secret``. Paths are normalised relative to the
repository root before the exclusion check, and files are scanned in batches.

Usage:
    secret_scan.py                 # every git-tracked file under the current directory
    secret_scan.py PATH [PATH...]  # files, or directories scanned recursively
"""

from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

EXCLUDED_PREFIXES = ("tests/fixtures/fake_secrets/", ".git/", ".venv/")
# Path parts; only the last part may contain a wildcard (see _excluded).
EXCLUDED_GLOBS = (
    (".harness", "baselines", "*.manifest.json"),
    # Exactly one file, no wildcard: its sha256 values trip the hex-entropy detector (traces: AC-0.7.9).
    ("tests", "golden", "baselines", "oncotree_provenance.json"),
)
BATCH_SIZE = 200  # files per detect-secrets call, to stay far below ARG_MAX


def repo_root(cwd: Path | None = None) -> Path:
    """Git toplevel of ``cwd``, or ``cwd`` itself when it is not inside a repository."""
    here = (cwd or Path.cwd()).resolve()
    proc = subprocess.run(
        ["git", "-C", str(here), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    top = proc.stdout.strip()
    return Path(top).resolve() if proc.returncode == 0 and top else here


def _rel(path: Path, root: Path) -> str:
    """Repo-root-relative POSIX path with ``..`` and symlinks resolved; absolute if outside."""
    resolved = path.resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return resolved.as_posix()


def _excluded(rel: str) -> bool:
    if rel.startswith(EXCLUDED_PREFIXES):
        return True
    # Same depth and same leading directories as the pattern; only the file name is globbed.
    parts = PurePosixPath(rel).parts
    return any(
        len(parts) == len(pattern)
        and parts[:-1] == pattern[:-1]
        and fnmatch.fnmatchcase(parts[-1], pattern[-1])
        for pattern in EXCLUDED_GLOBS
    )


def is_excluded(path: Path | str, root: Path) -> bool:
    """True when ``path`` lies under an excluded prefix relative to the repo root."""
    p = Path(path)
    return _excluded(_rel(p if p.is_absolute() else Path.cwd() / p, root))


def list_files(paths: list[str], root: Path | None = None) -> list[str]:
    root = root or repo_root()
    if not paths:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return [
            p
            for p in out.split("\0")
            if p and Path(p).is_file() and not is_excluded(p, root)
        ]
    files: list[str] = []
    for p in paths:
        path = Path(p)
        if path.is_dir():
            files.extend(
                str(f)
                for f in sorted(path.rglob("*"))
                if f.is_file() and not is_excluded(f, root)
            )
        elif path.is_file():
            if not is_excluded(path, root):
                files.append(str(path))
        else:
            raise FileNotFoundError(p)
    return files


def _safe_arg(name: str) -> str:
    """Make ``name`` unmistakably a path: a leading ``-`` must never reach argparse as an option."""
    return name if name.startswith("/") else "./" + name


def _run_batches(
    files: list[str], batch_size: int, cwd: str | None, prefix: str
) -> dict[str, list[dict[str, object]]]:
    results: dict[str, list[dict[str, object]]] = {}
    for start in range(0, len(files), batch_size):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "detect_secrets",
                "scan",
                "--no-verify",  # no third-party API calls; no findings dropped by a failed check
                "--",  # end of options; with _safe_arg, no file name can act as a flag
                *(_safe_arg(f) for f in files[start : start + batch_size]),
            ],
            check=True,
            capture_output=True,
            text=True,
            cwd=cwd,
        )
        for name, hits in json.loads(proc.stdout)["results"].items():
            # traces: AC-11.4.1  (report the name as given, without the ./ added by _safe_arg)
            shown = name[2:] if name.startswith("./") else name
            results[prefix + shown] = hits
    return results


def scan(
    files: list[str], batch_size: int = BATCH_SIZE
) -> dict[str, list[dict[str, object]]]:
    """Scan ``files``. detect-secrets silently skips files outside its working directory,
    so those are scanned from their own directory instead of being dropped."""
    here = Path.cwd().resolve()
    inside: list[str] = []
    outside: dict[Path, list[str]] = {}
    for f in files:
        resolved = Path(f).resolve()
        if resolved.is_relative_to(here):
            inside.append(f)
        else:
            outside.setdefault(resolved.parent, []).append(resolved.name)
    results = _run_batches(inside, batch_size, None, "")
    for parent, names in sorted(outside.items()):
        results.update(
            _run_batches(names, batch_size, str(parent), parent.as_posix() + "/")
        )
    return results


def main(argv: list[str]) -> int:
    try:
        files = list_files(argv)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"secret_scan: cannot list files: {exc}", file=sys.stderr)
        return 2
    try:
        results = scan(files)
    except (subprocess.CalledProcessError, ValueError, KeyError) as exc:
        print(f"secret_scan: detect-secrets failed: {exc}", file=sys.stderr)
        return 2
    count = 0
    for path, hits in sorted(results.items()):
        for hit in hits:
            print(f"{path}:{hit['line_number']}: {hit['type']}")
            count += 1
    if count:
        print(f"secret_scan: {count} potential secret(s) found", file=sys.stderr)
        return 1
    print(f"secret_scan: clean ({len(files)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# Checks (local script and CI)

Run `scripts/check.sh` before every commit. CI runs the same script, so a local pass predicts a CI pass.

## Usage

```bash
scripts/check.sh                 # default: no containers, no network, no Bedrock
scripts/check.sh --integration   # also integration tests, only if docker works (else skipped with a message)
```

Steps, in order (all run even if one fails; any failure gives a non-zero exit):

| Step | Command |
|---|---|
| Lint | `uv run --locked ruff check .` |
| Format | `uv run --locked ruff format --check .` |
| Types | `uv run --locked mypy --strict src tests tools` |
| Tests | `uv run --locked pytest -q` (markers `unit`, `golden`; `integration` and `bedrock_eval` deselected by `addopts`) |
| Secret scan | `tools/secret_scan.py config` and `tools/secret_scan.py` (all git-tracked files) |
| Trace report | `tools/p0_trace_check.py` (report only; never fails) |

## Install as a pre-commit hook (optional, done by you)

```bash
ln -s ../../scripts/check.sh .git/hooks/pre-commit
```

The script resolves the repository root itself, so the symlink works from any directory. Remove it with `rm .git/hooks/pre-commit`. `scripts/check.sh --hook` is the explicit form if you prefer a hook file that calls it.

## Test markers

| Marker | Meaning | Default run |
|---|---|---|
| `unit` | fast, boundaries faked | yes |
| `golden` | golden-output comparison | yes |
| `integration` | needs the Docker stack; skipped automatically when `docker` is missing, dangling, or its daemon is unreachable | no (`-m integration`) |
| `bedrock_eval` | calls Bedrock; nightly and on merge only (AC-9.2.2) | no (`-m bedrock_eval`, CI only) |

Recorded Bedrock responses live in `tests/fixtures/bedrock/`. Use the `bedrock_replay` fixture (`tests/conftest.py`, helper in `tests/support/bedrock_replay.py`): it answers only exactly matching recorded requests and blocks all network access.

## Secret scanner

[detect-secrets](https://github.com/Yelp/detect-secrets) 1.5.0 (Yelp, Apache-2.0), a pinned dev dependency in `uv.lock`. Findings print as `path:line: type`, never the value. The scan runs with `--no-verify`: it makes no network calls and never sends candidate secrets to third-party APIs. As a pre-commit hook it reads working-tree files, not staged blobs, so a partially staged file (fixed on disk, leaking version still in the index) can slip through; stage whole files or scan a clean tree. If it flags a false positive, append `# pragma: allowlist secret` to that line. Files that intentionally contain fake secrets go in `tests/fixtures/fake_secrets/`, the only excluded directory (`EXCLUDED_PREFIXES` in `tools/secret_scan.py`). Prefer building fake secrets at runtime inside a test instead.

## P0 trace check

```bash
uv run --locked python tools/p0_trace_check.py                       # report untraced [AC-...] clauses
uv run --locked python tools/p0_trace_check.py --strict --unit WU1   # fail if a unit's clauses are untraced
uv run --locked python tools/p0_trace_check.py --strict --only AC-11.1.1,AC-11.1.2
```

A clause counts as traced when a file under `src/` or `tests/` has `traces: AC-x.y.z` on a line.

## CI

`.github/workflows/ci.yml` is inactive until a git remote exists. The `check` job runs `scripts/check.sh --integration` on every push and pull request. The `bedrock-eval` job runs only on the nightly schedule and on push to `main`. AWS authentication for it is not configured yet; use GitHub OIDC with a least-privilege role, never long-lived keys (AC-11.4.1). Actions are pinned by version tag; replace them with full commit SHAs before the first run (TODO in the file).

## Docker Compose fixture

Moved from WU0 to WU4 (owner, 2026-11-30); it lands with `docker/compose.yaml`, which defines the stack. The `KRAS_STATE_DIR` named volume will be added there so the volume and the app image's mount point are designed together.

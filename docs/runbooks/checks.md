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

## Path 2 precision check (manual, AC-10.1.14)

**Trigger:** every time the Path 2 rules change (term list, `DEFAULT_CANCER_TERMS`, MeSH sets, `RULES_VERSION`) and before each Phase 1 run. This is the owner's judgement; no code produces it (`compute_precision` refuses incomplete, duplicate or foreign judgements).

**Prerequisites:** a built manifest (`kras.selection.run.build_selection`) and its live citations (`kras.selection.paths.live_citations`); `selection.path2_precision_sample_size` (100) and `selection.path2_precision_min` (0.80) in `config/selection.toml`. The seed (`PRECISION_SEED`, 20261211) is a code constant.

**Steps**

1. Draw the sample and write the sheet:

   ```python
   from kras.selection.precision_sample import (
       draw_precision_sample, precision_settings, sample_sheet,
   )
   size, minimum = precision_settings(cfg)
   sample = draw_precision_sample(manifest, size=size)   # Path-2-only records, seeded
   sheet = sample_sheet(sample, manifest, live_citations(files, resolved))
   ```

   The sheet is canonical JSON lines: a `header` (seed, sizes, manifest hash) and one `item` per record (PMID, title, abstract, paths, species). If fewer Path-2-only records exist than the size, all are sampled and the header says `short_sample`.
2. The owner reads each item and writes one line per record to a separate file:

   ```json
   {"judge": "<name>", "judged_on": "2026-12-11", "pmid": 300003, "relevant": true}
   ```

   `relevant` is true when the paper is really about KRAS in cancer as the corpus means it, false for a false positive. Nothing else is accepted (no "maybe").
3. Compute the result: `compute_precision(sample, parse_judgements(data), minimum=minimum)` gives relevant / judged, the threshold and whether it is met.

**Verification:** precision at or above `path2_precision_min`. Record the result, the manifest hash and the sample seed with the run.

**If it is not met:** tighten the Path 2 terms, change the parameters (this changes the selection-parameter digest), re-run selection and judge a fresh sample. Do not re-judge the same sample after tightening.

**Reading the selection report:** `not_selected.excluded_outside_window` and `excluded_no_year` count every live PubMed record outside the date window or without a year, whether or not a path would have selected it (the year is checked before any path runs). They are not "selected but dropped" counts.

**Known false-positive risks to look for while judging**

- "tumor necrosis factor": `NON_CANCER_PHRASES` masks it (since `selection-rules-5`), so the cancer word `tumor` inside it no longer counts as cancer evidence. The phrase list is owner-reviewed; if sampled false positives still show a similar phrase, add it to the list (a rules change, so a new `RULES_VERSION`).
- Plural and variant forms (`melanomas`, `leukaemia`) are in the cancer terms; other spellings are not.
- A short variant form (`G12C`) never selects alone; check that no judged record is selected through it without a KRAS or compound term.

## CI

`.github/workflows/ci.yml` is inactive until a git remote exists. The `check` job runs `scripts/check.sh --integration` on every push and pull request. The `bedrock-eval` job runs only on the nightly schedule and on push to `main`. AWS authentication for it is not configured yet; use GitHub OIDC with a least-privilege role, never long-lived keys (AC-11.4.1). Actions are pinned by version tag; replace them with full commit SHAs before the first run (TODO in the file).

## Docker Compose fixture

Moved from WU0 to WU4 (owner, 2026-11-30); it lands with `docker/compose.yaml`, which defines the stack. The `KRAS_STATE_DIR` named volume will be added there so the volume and the app image's mount point are designed together.

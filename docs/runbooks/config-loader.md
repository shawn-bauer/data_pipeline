# Config loader runbook (loader behaviour)

Operational state (`KRAS_STATE_DIR`, the activation store and the audit file) is documented
in `config-state.md` once WU3 lands. This page covers what the loader itself does.

## Start refused: what each message means

| Message starts with | Meaning | What to do |
| --- | --- | --- |
| `invalid configuration:` | `config/` fails the strict schema (unknown or missing key, wrong type, non-NFC text, secret-like key name) | Fix the named key; every error is listed |
| `unlisted *.toml file(s)` / `listed file is missing` | `config/manifest.toml` and the directory disagree | List the file in the manifest or remove it |
| `refusing to start: configuration VCS stamp is not verified and clean` | `config/` is dirty, the build stamp is stale, the VCS data came from the environment, or nothing is known | Save `config/` to version control and restart, or start with the explicit `allow_dirty` override (a warning is logged and the stamp records the values as they are) |
| `activation store missing and nothing audited` | First start, or a wiped state directory | Start once with the explicit `--initialize` flag (`initialize=True`) |
| `audit sink ... failed` / `activation store record failed` | The change could not be audited or recorded. The config is not activated | Fix the cause and restart. After a failed change record the retry computes the same idempotency keys; consumers deduplicate on them. After a failed *first* record the store is still missing, so the retry emits `activation_store_missing` events chained on the genesis keys, writes one record, and the next start emits nothing |

## Git requirements for the VCS stamp

- **git >= 2.44** on `PATH` (the loader passes `--attr-source` and `GIT_NO_LAZY_FETCH`). Older git fails every call;
  the loader then falls back to the build stamp or environment values and logs a warning
  (`git rev-parse failed (exit N: ...)`). A missing repository (for example a built image
  without `.git`) is expected and is not warned about.
- **sha1 and sha256 repositories** are both supported: the empty-tree id is asked of git
  inside the repository (`git hash-object -t tree /dev/null`), so it matches the repo's
  object format. A sha256 repository needs a git that supports it; otherwise the warning
  above appears and the stamp falls back.
- The project root (`config/`'s parent) must be the top level of the work tree. A repository
  above it, or a nested one at `config/`, is ignored.
- **System and user-level git config still apply in production** (`/etc/gitconfig`,
  `~/.gitconfig`, `$XDG_CONFIG_HOME/git/config`). They belong to the operator and are not
  checked; tests isolate HOME/XDG but not the system file.
- **Repo-config allowlist (default deny).** Before git reads any object or the index, the
  loader lists the repository's own `.git/config` (names only, includes not followed) and
  accepts only: `core.repositoryformatversion`, `core.filemode`, `core.bare`,
  `core.logallrefupdates`, `core.ignorecase`, `core.precomposeunicode`, `core.symlinks`,
  `extensions.objectformat`, `user.name`, `user.email`, `remote.<name>.url`,
  `remote.<name>.fetch`, `branch.<name>.remote`, `branch.<name>.merge`,
  `branch.<name>.vscode-merge-base`. Anything else (for example `core.fsmonitor`,
  `remote.*.promisor`, `extensions.partialclone`, `filter.*`, `alias.*`, `include.*`), a
  `.git/config.worktree`, `objects/info/alternates` or `info/attributes` (git dir and common dir; `--attr-source` does not neutralise `info/attributes`, so the gate refuses it) makes git unavailable: the loader
  falls back to the build stamp or environment (unverified) and logs a warning naming the
  keys (never the values). A legitimate repository that is refused (for example one made
  with `git clone --shared`, or with a partial clone) must have the key removed
  (`git config --local --unset <key>`) or be deployed with a build stamp instead. Common
  setups that are refused: partial clone, `clone --shared` / alternates, reftable
  (`extensions.refstorage`), `maintenance.*`, `core.sshCommand`, git-lfs (`lfs.*`,
  `filter.lfs.*`, info/attributes). For a linked worktree the listed config is the common
  dir's (the main repository's). The check runs once per call: someone with write access
  to the git dir who changes it mid-run is not stopped (accepted residual).

## Accepted noise: canonicalization changes

If the canonical JSON form (`src/kras/config/canonical.py`) ever changes, every version
changes. The next start then emits ordinary change events (`role_config_change`,
`backfill_approval_change`, `config_section_change`) for every resource, with no special
reason. This is accepted: such a change is always deliberate, because the pinned-hash test
(`tests/unit/config/test_canonical_pinned.py`) fails on any canonicalization change and must
be re-pinned in the same change.

## Inventory

`docs/specs/kras-knowledge/config-inventory.toml` documents every configurable key. The loader
never reads it and its `default` column does not affect any version. When a key is added to
the schema, add its inventory row in the same change; `tests/unit/config/test_inventory.py`
fails otherwise.

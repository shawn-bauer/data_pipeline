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

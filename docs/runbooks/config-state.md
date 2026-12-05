# Config state runbook (activation store and audit file)

What you need to know: the config loader keeps two small files in `KRAS_STATE_DIR`. They must
live on a **named Docker volume**, owned by the service uid, outside the repository. If either
file is damaged, startup stops and tells you what to do. The loader's own behaviour is in
`config-loader.md`.

## State directory layout

```
$KRAS_STATE_DIR/                      mount point, pre-created by the image, owner = service uid
  config/                             created by the loader, mode 0700
    activations.jsonl                 one activation record per line, mode 0600
    activations.lock                  flock file, mode 0600
    activations.jsonl.torn-<UTC>      only after a torn-tail repair (see below), mode 0600
  audit/                              created by the loader, mode 0700
    config-events.jsonl               one config-change event per line, mode 0600
    config-events.jsonl.torn-<UTC>    only after a torn-tail repair (see below), mode 0600
```

- `activations.jsonl` is the last-activated snapshot. A record is written only when at least one
  event was emitted (and once on the store-missing path).
- `config-events.jsonl` is the Phase 0 audit file. The config loader is its only writer, and it
  writes only while holding the `flock` on `activations.lock`.
- Every line is canonical JSON followed by `\n`, written with a single `write()` on an
  `O_APPEND` descriptor, then fsynced. A line is committed only if it ends with `\n`.

## Requirements

| Requirement | Why |
| --- | --- |
| `KRAS_STATE_DIR` is set, non-empty and an absolute path with no `..` | Otherwise startup is refused |
| `KRAS_STATE_DIR` is a **named Docker volume**, not a macOS bind mount | `flock` is unreliable over bind mounts |
| **The service image pre-creates the mount point, owned by the service uid** (for example `RUN install -d -o <uid> -g <gid> -m 0700 /var/lib/kras`) so the named volume inherits that ownership on first use | The loader checks ownership and never creates `KRAS_STATE_DIR` itself (AC-0.6.4) |
| The path is outside `realpath(config root's parent)` and outside the git work tree | State must not be editable through the repository |
| No component from `KRAS_STATE_DIR` down is a symlink, group- or world-writable, or owned by another uid | Refused at startup; the files are also re-checked each time they are opened |
| The identity that edits `config/` has **no write access** to the volume | The files detect accidents and out-of-band edits, not a host-level attacker (Phase 0 limitation; tamper resistance comes with the append-only log, AC-1.5.2) |

Directories the loader creates get mode 0700 and files 0600, whatever the umask. Existing
directories and files keep the modes they have (they only have to pass the checks above).

## Start-up refusals about the location

| Message | Fix |
| --- | --- |
| `KRAS_STATE_DIR is not set` / `is empty` | Set it to the absolute mount path |
| `KRAS_STATE_DIR must be an absolute path, got '...'` / `must not contain '..'` | Use a normalised absolute path |
| `state directory ... does not exist; the image must pre-create it` | Fix the image so the mount point exists, owned by the service uid |
| `state directory ... is inside the repository (...)` | Move the state out of the repo and the git work tree |
| `... is a symlink` | Replace the symlink with the real directory or file; find out who made it |
| `... is group- or world-writable (mode ...)` | `chmod g-w,o-w`, then check who had write access |
| `... is owned by uid X, not uid Y` | `chown` to the service uid (Y), after checking nobody else wrote there |

## First start and `--initialize`

On a state directory with no activation store, and an audit log that knows none of the config
resources, the loader logs a prominent warning and refuses to start. This protects against a
wiped volume silently being treated as a first run. Start once with the explicit flag:

```bash
KRAS_STATE_DIR=/var/lib/kras python -m kras.config.cli --initialize
```

The CLI exits 0 when the config is activated, 1 when it refuses (the reason is on stderr, prefixed
`refused:`), and 2 for bad arguments. `--allow-dirty` is the loader's explicit override for a
config directory that is not a verified, clean VCS state (a warning is logged); do not use it in
production. Without `--initialize`, a normal restart after the first start needs no flag.

If the activation store is missing but the audit log still knows the resources (for example
someone deleted `activations.jsonl`), no flag is needed: the loader re-emits one event per
resource with `reason = "activation_store_missing"`, chained on the last audited keys, writes
one record, and the next start emits nothing.

## Torn tails (a crash during a write)

A write cut off by a crash leaves bytes after the last `\n` that are not valid JSON. At the next
start, under the lock and before anything is read, the loader:

1. copies those bytes to `<file>.torn-<UTC timestamp>` next to the file (mode 0600; for example
   `config-events.jsonl.torn-20261129T120000.000000Z`),
2. logs a warning with the byte count and the copy path
   (`torn tail of <file>: N bytes copied to <copy>, then truncated`),
3. only then truncates the file back to the last `\n`.

If the copy cannot be made (disk full, an existing copy with the same name, permissions), **nothing is
truncated** and startup fails with `StoreCorrupt` (`... could not be copied aside ...; nothing was truncated`).
Free space or fix permissions, then restart.

The copies are evidence; keep them until someone has looked. The loader never reads or deletes them.

## Recovering from `StoreCorrupt`

Startup stops with `refused: state file is corrupt, operator action needed: ...` in two cases,
and **leaves the file byte-identical** in both:

| Message contains | Meaning |
| --- | --- |
| `<file> line N is invalid` | A committed line is not valid JSON or not the expected shape. Not a torn write |
| `the final line parses but has no trailing newline` | A complete record lost only its `\n`. The loader will not guess |

What to do:

1. Do not edit the file in place. Take a copy of the state directory for the investigation.
2. Decide which file is damaged (the message names it: `activations.jsonl` or `config-events.jsonl`).
3. Either **restore** the file from a backup, or **move it aside** (`mv activations.jsonl activations.jsonl.bad`).
   - Moving `activations.jsonl` aside takes the store-missing path: the audit log still knows the
     resources, so the next start re-emits `activation_store_missing` events and writes a fresh record.
   - Moving `config-events.jsonl` aside, with `activations.jsonl` intact, does **not** need
     `--initialize`: the next start takes the normal path, emits nothing, and the audit history
     silently restarts empty (changes made while it is empty are audited only from then on).
     This is a Phase 0 limitation; tamper resistance arrives with WU8's append-only log. Only do
     this with the owner's approval, and keep the moved file.
   - `--initialize` is needed only when **both** the store and the audit log are missing or empty.
4. Restart. Record what happened and who had write access.

## Other things you will see

- Duplicate events with the same `idempotency_key` in `config-events.jsonl`: expected after a failed
  record (delivery is at least once). Consumers deduplicate on the key.
- A canonicalization change (the pinned-hash test fails on any such change, so it is always deliberate)
  emits ordinary change events for every affected resource with no special reason. This noise is accepted.
- The warning `git rev-parse --show-toplevel failed ... only the project directory is checked`: expected
  when the service uid differs from the owner of the repository checkout (git reports "dubious
  ownership"). The enclosing repository is then unknown, but the check that `KRAS_STATE_DIR` is not
  inside the project directory (the parent of `config/`) still applies. To get the full check, run the
  service as the checkout's owner or keep the state directory outside any repository.
- The warning `git rev-parse --show-toplevel could not run (...)`: git is not installed in the image (or
  not on `PATH`). Same consequence: the enclosing repository is unknown and only the project-directory
  check applies. Install git in the image to get the full check.
- Phase 0 limitation: both files can be rewritten by anyone with host-level access to the volume.

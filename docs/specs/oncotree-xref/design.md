# Design: OncoTree cancer-type cross-reference (WU23)

**Pipeline:** pl-20261210-095821-11d664 · **Mode:** full · **python_logic:** yes · **output_producing:** yes · **Revision:** 2 (after design review run 1)

Binding criteria: AC-0.7.1–AC-0.7.9 and AC-11.5.1 in `docs/specs/kras-knowledge/spec.md` (WU23 row and decision row "WU23 (after WU17) | OncoTree"). That spec is the traceability target. `docs/specs/kras-knowledge/design.md` is not edited.

## Problem and goals

The terminology service (WU17) uses MONDO as its primary disease vocabulary. Users and downstream tools (cBioPortal, OncoKB users) also use OncoTree codes (`LUAD`, `MDS/MPN`). On 2026-12-10 the owner decided to load OncoTree as a cross-reference to MONDO, not as a primary vocabulary.

Goals:
1. Fetch the release that `oncotree_latest_stable` points to, using its immutable dated identifier. Store the bytes in Bronze. Identify the release by (release date, canonical sha256).
2. Load the nodes as `ONCOTREE:<code>` concepts with NCIt and UMLS cross-references. Retire old codes deterministically.
3. Link each live node to at most one MONDO concept, through MONDO `equivalentTo` xrefs:
   - by NCIt code;
   - by MONDO's own ONCOTREE xrefs.

   The WU17 uniqueness rule and parent/child guard apply. When the two routes disagree, there is no link and the node is logged.
4. Carry the CC BY 4.0 attribution on every OncoTree-derived output.

Owner decisions (binding, 2026-12-10):

| Decision | Content |
|---|---|
| License | CC BY 4.0, accepted. Source: the cBioPortal/oncotree GitHub repo (README "License", LICENSE.md), checked 2026-12-10. The official site and API state no license. Attribution means credit to OncoTree/MSK, the license link, and a statement of modifications. |
| No OncoKB | No OncoKB content is fetched, loaded or stored. |
| Link rule | NCIt route plus ONCOTREE route. Exact `MONDO:equivalentTo` only. Exactly one live MONDO concept. WU17 parent/child guard. Route disagreement means no link, logged. |
| Cross-reference only | MONDO stays primary. OncoTree names stay out of the synonym file and the KRAS term list. |
| Pin | The dated twin of `oncotree_latest_stable`; on 2026-12-10 that is `oncotree_2026_11_20` (898 nodes, about 239 KB). Identity is date plus canonical sha256. |
| Size cap | The API sends no `Content-Length`. This source alone may stream within a hard 5 MiB cap. |
| No migration | Use the existing terminology tables. |
| Tests | Synthetic fixtures in the real JSON shape. No network. |

Decided after review (owner, 2026-12-10):

| Former open question | Decision |
|---|---|
| Q6: what "writes nothing" covers (AC-0.7.2) | It means no new Bronze object and no new fetch record. The WU15 runner's own per-run bookkeeping is allowed: the stage output under the item fingerprint, manifests and dead letters. |
| Q7: files beyond the WU23 row | `src/kras/connectors/fetch.py` (opt-in cap, off by default) and `src/kras/terminology/service.py` (`VersionConflict` moved to `model.py` and re-exported) are in the WU23 row. |

Non-goals:
- OncoTree names in the OpenSearch synonym file or the term list.
- OncoTree in entity linking. `primary_ids` (`synonyms.py:190`), `TerminologyReader.find` and `TerminologyReader.candidates` (`service.py:64,72`) are not refused on an oncotree-pinned reader. On such a reader, `find("LUAD")` returns `ONCOTREE:LUAD`. The entity-linking units (AC-12.x) must decide whether to pin `oncotree` and how to treat these results. WU23 does not decide this.
- Persisting links in Postgres. Links are computed from a pinned reader.
- Storing `tissue` or `level`.
- A new object-store layout, config keys or a runbook.
- Any change to other connectors' download rules.
- A file writer for the link artifacts (see Approach 7).

## Context

| Area | Existing code | Relevance |
|---|---|---|
| Vocabulary loads | `src/kras/terminology/loader.py`:<br>- `VOCABS` (line 69) and `MondoConnector` (561–579).<br>- `_version_label` (603) returns `identifiers["version"]` from the fetch record.<br>- `build_load` (628–709) ignores `header`/`summary` lines, drops parents outside the load and refuses duplicate IDs.<br>- `load_from_items` (713–746) keys records by `file_name` with `{r["file_name"]: r for r in read_fetch_records(...)}`, so with two records for one name the last in (name, sha256) order wins silently.<br>- `source_sha256 = combine_sha256(...)`. | The OncoTree connector follows the MONDO pattern. The oncotree branch replaces the silent pick (finding 4). The module is stdlib plus sandbox-safe `kras` modules, with no psycopg (module docstring, lines 27–28). |
| Model | `src/kras/terminology/model.py`: `ENTITY_TYPES` (23), `EQUIVALENT_QUALIFIER` (27), `Xref.is_equivalent` (66), `make_concept` (101 checks entity type) | Add `"cancer_type"`. Reuse the equivalence check. |
| Service | `src/kras/terminology/service.py`: `VersionConflict` (50), `TerminologyReader` (`find` 64, `by_xref` 68, `candidates` 72), `store_vocabulary` (222) raises `VersionConflict` for the same version stored from a different `source_sha256` | `VersionConflict` moves to `model.py`; `service.py` re-exports it, so the class identity is unchanged. |
| Tables | `src/kras/db/migrations/0001_terminology.py`: no CHECK on `entity_type`; `source_sha256` CHECK `^[0-9a-f]{64}$` | No migration. |
| Roll-up guard | `src/kras/terminology/synonyms.py`: `primary_ids` (190), `_primary_ids` (196), `_roll_up_target` (213), `_apply_overrides` (250), `export_synonyms` (317). `termlist.py`: `build_term_list` (162) | The link rule mirrors the guard. The refusals go into `export_synonyms` and `build_term_list`. |
| Bronze | `src/kras/connectors/bronze.py`:<br>- `SourceConnector._bronze` (307–347): `max_object_bytes` split (313); object `put_if_absent` first (320), then the record at `meta_key` (324); "first retrieval wins", returning `self._store.get(mkey)` (325–327).<br>- `_parse` (360–379) checks `result.input_sha256`.<br>- `read_fetch_records` (398–408) is sorted by (name, sha256). | The override decides before any write. Its return bytes mirror line 327. |
| Download | `src/kras/connectors/fetch.py`:<br>- `check_url` (201–213).<br>- `UrllibTransport` (231–263): redirects re-checked against the transport's own allowlist (240–245), not the Downloader's.<br>- `Downloader.download` (291–340): `final.exists()` skip (324).<br>- `_fetch_into` (355–398).<br>- `_write` (400–450): reads the whole body, keeps `.part` on a length mismatch (437–442), refuses a response with no length and no md5 only after writing it (443–449). No lock. | Cap mode changes `_write` and `download` behaviour only when the option is set. The redirect allowlist lives in the transport, hence the factory. |
| Runner | `src/kras/runner/runner.py` `_run_item` (255–289): any stage exception goes to `_fail` → `dead_letter_for` (`deadletter.py:42–68`, `error_class=type(exc).__name__`). The output is stored under the item fingerprint. | `VersionConflict` and `ParserQuarantined` in the Bronze stage become dead letters. The fingerprint output is the allowed bookkeeping (decision Q6). |
| Sandbox | `harness.py`: `INPUT_MOUNT = "/sandbox/input"` (78), bind mount at 261. `guest.py`: `INPUT_PATH` (35); `run_guest` hashes the input and then calls `parser(ParserInput(input_path, ...))` (51–92); any parser exception quarantines (90–91). `limits.ParserInput.open()` (285) | Inside Docker, the input file is named `input`. The file name never carries information into the guest (finding 1). |
| Package imports | `src/kras/connectors/__init__.py` imports bronze, chembl, license_gate, mesh, pmc_oa, pubmed, pubtator and snapshot; none of them imports `fetch` or `urllib` | A new `kras.connectors.oncotree_canonical` that does not import `fetch` is network-free in the guest (finding 13). |
| Test support | `tests/support/source_files.py`: `LocalSandbox.run` calls `run_guest(parser, input_path, ...)` with the real share path (46–56), plus `stage_file` (87). Also `tests/support/terminology_files.py` and `tests/golden/test_synonym_file.py` | `LocalSandbox` hides the `/sandbox/input` rename, so the guest-name test calls `run_guest` on a file named `input`. |

## Approach

### 1. Resolve the release (`connectors/oncotree.py`, host)

- Call `check_url(f"{API_BASE}/versions", ALLOWED_HOSTS)`, then `transport.get(url, {})`. The response is closed in `finally`.
- Require status 200. Read in a loop until EOF or `VERSIONS_CAP + 1` bytes. Each read asks for `min(DEFAULT_CHUNK, VERSIONS_CAP + 1 - read_so_far)` bytes. More than `VERSIONS_CAP` means `FetchError`.
- Decode strict UTF-8 (`UnicodeDecodeError` → `FetchError`). Parse with `json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_refuse_constant)`.
- Every refusal below raises `FetchError` with the reason; nothing is retried:
  - invalid JSON, duplicate object keys, or `NaN`/`Infinity` constants;
  - `RecursionError` from a nesting bomb (caught explicitly; it is not a `ValueError`);
  - top level not a `list`;
  - any entry not a `dict`;
  - any entry whose `api_identifier` or `release_date` is not a `str`;
  - for the stable entry: `visible` not exactly `True` (`is True`; `1`, `"true"` and missing are refused);
  - not exactly one entry with `api_identifier == "oncotree_latest_stable"`, or its `release_date` not matching `\d{4}-\d{2}-\d{2}` and `date.fromisoformat`;
  - twin candidates are the entries whose `api_identifier` matches `oncotree_\d{4}_\d{2}_\d{2}` and whose `release_date == D`, of any visibility; anything other than exactly one candidate is refused;
  - the single twin's `api_identifier` not equal to `"oncotree_" + D.replace("-", "_")` (finding 2). For example, `oncotree_2026_11_21` with release date `2026-11-20` is refused, not trusted.
- Return `OncotreeRelease(D, api_identifier)`. Its `__post_init__` checks the same date and name rule and raises `ValueError` otherwise, so no caller can build a release with a mismatched or injected identifier.
- This small, capped reply is the only JSON parsed on the host (like the md5 sidecar). AC-0.7.2 names this read.

### 2. Download (`fetch_release`, plus the opt-in cap in `fetch.py`)

`fetch_release(downloader, release)`:
1. Builds `url = f"{API_BASE}/tumorTypes?version={release.api_identifier}"`.
2. Calls `check_url(url, ALLOWED_HOSTS)` **before** `downloader.download`, so a Downloader built with a wider allowlist still cannot fetch another host through this function (finding 3).
3. Calls `downloader.download(url, "oncotree", f"oncotree_tumor_types_{D}.json", unverified_length_cap=TUMOR_TYPES_CAP)`.

`build_fetch_clients(raw_dir, *, mount_check=require_mounted_volume, timeout=60.0, transport_factory=UrllibTransport) -> tuple[Transport, Downloader]`:
- Builds `transport = transport_factory(ALLOWED_HOSTS, timeout=timeout)` and `Downloader(transport, raw_dir, allowed_hosts=ALLOWED_HOSTS, mount_check=mount_check)`.
- Redirects are checked by the transport against its own allowlist (`fetch.py:240–245`), so a redirect can only stay on `oncotree.mskcc.org`.
- This is the only supported wiring. Building a client starts no network activity.

`Downloader.download(..., unverified_length_cap: int | None = None)`. Validation happens with the URL check, before mount, filesystem or network:
- `type(cap) is bool`, a non-int, or `cap < 1` → `ValueError`.
- A cap together with `md5` or `md5_url` → `ValueError`. Cap mode is for sources without a checksum; mixing them would blur two integrity rules.
- `None` (the default) keeps the WU16 behaviour byte for byte.

Cap mode (`cap is not None`), in order:

1. **Lock (finding 6, race).**
   - After the symlink checks and `folder.mkdir`, open `<folder>/<name>.lock` with `os.open(path, O_RDWR | O_CREAT | O_NOFOLLOW, 0o600)`. The lock path is added to the symlink pre-check list.
   - Take `fcntl.flock(fd, LOCK_EX | LOCK_NB)`. `BlockingIOError` → `FetchError("another download of oncotree/<name> is in progress")`, with no transport call and no file touched.
   - The lock is released by closing the fd in `finally`. The lock file is not unlinked: unlinking a held lock would let a third process lock a new inode.
   - Why `flock` and not `O_EXCL` on `.part`: `flock` is released by the kernel on crash, so there is never a stale lock. With `O_EXCL`, a crash leaves a `.part` that blocks forever, and removing it would race with a live download. The decision row records that flock works on the share.
2. **Skip check, under the lock.** If the final file exists, return it (existing skip). A second run started after the first finished takes this path.
3. Remove any `.part` and `.part.validator`. No `Range` is sent, so cap-mode downloads are never resumed. No validator is stored.
4. **Status.** Any status other than 200 → delete `.part` and raise `FetchError`. A 206 or 416 cannot be valid without a `Range`.
5. **Declared length.** A `Content-Length` that is a digit string and is above the cap is refused before reading.
6. **Bounded read loop.**
   - Each step reads `response.read(min(chunk, cap - written + 1))`, so at most `cap + 1` bytes are ever read.
   - `written > cap` → delete `.part` and `.part.validator`, then raise `FetchError("... exceeds the 5 MiB cap")`.
   - The read, write, flush and fsync calls are wrapped in `try/except (http.client.HTTPException, OSError)`. `IncompleteRead` is an `HTTPException`; `TimeoutError`, `ssl.SSLError` and `URLError` are `OSError`s. On error: delete `.part` and `.part.validator`, then raise `FetchError(...) from exc`.
7. **Length check.** If `Content-Length` was present and differs from the bytes written: delete `.part` and `.part.validator`, then raise `FetchError`. This differs from WU16, which keeps the file for resume; cap mode never resumes.
8. A response with neither md5 nor `Content-Length` is accepted if it ended within the cap. Then `os.replace(.part, final)`.

The `fetch.py` module docstring gains one rule bullet for cap mode. Existing WU16 tests must pass unchanged.

### 3. Bronze (`OncotreeConnector._bronze` override, in `loader.py`)

1. Require a sandbox (`RuntimeError` otherwise, as in `_parse`).
2. `f = SourceFile.from_item(item)`. Check source and kind as the base does. `D = self.identifiers(f)["version"]`, which is host-side and taken from the file name on the share (the host knows the name; only the guest does not).
3. **Size guard.** If `f.size > min(self._max_object_bytes, TUMOR_TYPES_CAP)`, raise `ValueError`. OncoTree is always stored as an object, never with `storage: "share"`, and a file larger than the download cap was not produced by `fetch_release`.
4. Read the bytes and check sha256 and size against the item (`IntegrityError`), as in `bronze.py:314–318`.
5. Run `kras.connectors.oncotree_canonical:canonical_digest` in the sandbox on the raw file (stage `bronze-oncotree`).
   - Quarantine → `ParserQuarantined` with the message `"oncotree:<name> quarantined: <reason>; if the download was cut off, remove oncotree/<name> from the raw share (operations.raw_download_path) and fetch again"`. See Risks for the truncated-body case.
   - `result.input_sha256 != f.sha256` → `IntegrityError`.
   - The output must fully match `[0-9a-f]{64}` (ASCII), else `IntegrityError`.
6. **Before any write**, `select_release_record(read_fetch_records(store, "oncotree"), D)`:
   - **Found, same canonical sha256:** return `self._store.get(meta_key("oncotree", rec["sha256"], rec["file_name"]))`. These are the stored record bytes, as in `bronze.py:325–327`. `None` raises `FileNotFoundError`. Nothing is written: no object and no record (decision Q6).
   - **Found, different canonical sha256:** raise `VersionConflict`. The runner turns this into a dead letter with `error_class == "VersionConflict"` (`runner.py:280–281`, `deadletter.py:63`).
   - **Several records for D with different canonical values:** `select_release_record` itself raises `VersionConflict`.
   - **None:** call `put_if_absent(bronze_key, data)` first, then the WU16-schema record. Its `identifiers` are `{"version": D, "api_identifier": "oncotree_" + D.replace("-", "_"), "canonical_sha256": digest}`, with `storage: "object"`. Return its canonical bytes.

`select_release_record(records, version) -> Mapping | None` (in `loader.py`, pure):
- Filter to `identifiers.version == version`. Zero records → `None`.
- If the matching records do not all share `identifiers.canonical_sha256` → `VersionConflict`, listing the sha values.
- Otherwise return the record with the smallest (`datetime.fromisoformat(retrieved_at)`, `sha256`). Several records → an info log line with the count.
- Why pick rather than refuse: equal canonical sha256 means equal release content, which is the identity AC-0.7.2 defines. Earliest-first matches the existing "first retrieval wins" rule (`bronze.py:326`). Refusing would block a valid release until someone edits Bronze by hand.
- Why this differs from `pubmed.py:328–334`, which refuses two records for one name: for PubMed, the raw sha is the identity; for OncoTree, raw differences are expected.
- How duplicates can arise despite the override: records seeded before WU23 landed, or a refetch that races a concurrent Bronze run.

Canonical module `src/kras/connectors/oncotree_canonical.py`:
- Imports only `hashlib`, `json`, `typing` and `kras.sandbox.limits.ParserInput`. It must not import `kras.connectors.fetch`, `urllib`, `http` or `kras.terminology` (finding 13).
- `parse_nodes(raw)`:
  - strict UTF-8 decode;
  - `json.loads(..., object_pairs_hook=_no_duplicate_keys, parse_constant=_refuse_constant)`;
  - top level must be a list, entries dicts, each `code` a str, no duplicate `code` → else `ValueError`.
- `canonical_bytes_of(raw)` = `json.dumps(sorted(nodes, key=code), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`.
- `canonical_digest(inp)`:
  - requires `inp.kind == "plain"`;
  - reads `inp.open().read()` (bounded by `max_input_bytes`);
  - returns the ASCII hex digest;
  - never uses `inp.path`, its name or its parent (finding 1).
- A `RecursionError` from deep nesting quarantines in the guest (`guest.py:90–91`).

### 4. Parse in the sandbox (`parse_oncotree_tumor_types` in `loader.py`)

Input handling:
- Reads through `ParserInput.open()` only. Uses `oncotree_canonical.parse_nodes`, so duplicate keys, constants, non-list input and bad UTF-8 all quarantine.
- No information comes from the file name or path (finding 1).

Node mapping (AC-0.7.3):
- `code`: must be a str fully matching `[A-Z0-9][A-Z0-9_/-]{0,31}`, **untrimmed**. `" LUAD"` quarantines; AC-0.7.3 makes a malformed code a quarantine.
- `name`: a non-empty str after `clean_text`, else quarantine.
- Entity type `cancer_type`; ID `ONCOTREE:<code>`.
- `externalReferences.NCI`: str values matching `C\d+`; a leading `NCIT:` is stripped first. `externalReferences.UMLS`: str values, trimmed, matching `C[LN]?\d+`. Any other value, a non-list, or a non-str is dropped and counted: `nci_dropped`, `umls_dropped`.
- `parent`: must be `None` or a str, else quarantine. It is kept only if it is the code of a live node in the file; otherwise it is dropped and counted as `parents_dropped`. This covers `TISSUE`, which is a parent value only, and a parent that is only a retired code.

Retired-code strings, `history`/`precursors`/`revocations` (finding 5):
- A missing key or `None` means an empty list. A non-list, or any element that is not a str, quarantines (AC-0.7.3).
- Each str element is `v.strip()`, using default Python whitespace including Unicode whitespace.
- If the stripped value fully matches the code pattern, it is used **in its trimmed form**. If trimming changed the value, `retired_values_trimmed` is incremented. So `" ALL "` counts as `ALL`.
- Otherwise the value is dropped and `retired_values_dropped` is incremented. This includes `""` and whitespace-only values.

Retirement (AC-0.7.4):
- Built from the accepted values only.
- A listed code that is live stays live, is logged at info and is counted as `retired_listed_live`.
- One replacing node means replaced; two or more mean split; revocations only means revoked.

Output:
- Sorted by concept ID; node order never matters.
- Line 1 is `{"type":"header","canonical_sha256":<hex>}`. It has **no version key**; D comes only from the fetch record.
- The last line is the summary, with every counter above.

`load_from_items`, oncotree branch:
- Requires exactly one item (`ValueError` otherwise).
- Line 1 must be a header whose `canonical_sha256` matches `[0-9a-f]{64}`.
- `rec = select_release_record(...)` over the records whose `file_name` equals the item's name. `None` → `ValueError` (no fetch record).
- `version = _version_label("oncotree", rec)` (finding 1).
- The header sha must equal `rec["identifiers"]["canonical_sha256"]`, else `VersionConflict`. This also catches a share file that was replaced with different content after Bronze raised.
- `source_sha256` = the canonical sha256; `bronze_key = rec["bronze_key"]`.
- A refetch with reordered bytes therefore never trips `store_vocabulary`.
- Other vocabularies keep the current code path unchanged.

### 5. Link (`terminology/oncotree.py`, pure, on a reader that pins `mondo` and `oncotree`)

For each live `ONCOTREE:` concept:
- NCIt candidates: for each `NCIT` xref id c, the IDs from `by_xref("NCIT", c)`.
- ONCOTREE candidates: the IDs from `by_xref("ONCOTREE", code)`.
- In both cases, `get()` each ID and keep only live `vocab == "mondo"` concepts that carry that exact xref with `is_equivalent`.

Let U be the union of the two candidate sets:
- |U| = 1 → tentative link;
- |U| = 0 → `no_match`;
- each route has exactly one candidate and they differ → `route_conflict`;
- otherwise → `ambiguous`.

Guard: if a direct parent or child tentatively links to the same M, both nodes become `parent_child`.

Allowed and excluded:
- Several unrelated nodes may link to the same M.
- Obsolete OncoTree concepts are never linked.

Logging:
- One info line with counts: `linked=N no_match=a ambiguous=b route_conflict=c parent_child=d`. This is where `route_conflict` is logged, as required.
- **Silent-failure guard:** if at least one live node carries an NCIT xref and the link count is 0, log a warning, for example `"oncotree <D> / mondo <V>: 0 links although <k> live nodes carry NCIt xrefs; check the MONDO xref prefix and qualifier (design open questions 1-2)"`. The run is not refused, because zero links is a valid outcome.

### 6. Exclusion

- `export_synonyms` and `build_term_list` raise `ValueError` when `"oncotree"` is in `reader.versions`. The check comes first, before overrides are applied or rows are built.
- On a reader without `oncotree`, an override naming an `ONCOTREE:` ID raises the existing `OverrideError` (not live).

### 7. Attribution and artifacts

- `ONCOTREE_ATTRIBUTION` is the AC-0.7.1 literal.
- `provenance_from_fetch_records(records, oncotree_version, mondo_version)` selects the record with `select_release_record` (finding 4). It raises `ValueError` when no record exists.
- `OncotreeLinkSet.artifacts()` returns `dict[str, bytes]`: three canonical JSON documents shaped `{"provenance": {...}, "rows": [...]}`. **They are returned to the caller only.**
  - WU23 adds no writer.
  - The golden files are written by `tests/golden/test_oncotree_links.py` under `KRAS_UPDATE_GOLDEN`, as in WU17.
  - AC-0.7.9 ("every output WU23 writes") is met because each artifact embeds the provenance, so whatever later unit persists or exports them carries it.
  - The only output WU23 itself persists is the Bronze fetch record. It is not in AC-0.7.9's list (link set, unlinked log, retired log), but it carries `license_tag` and identifiers.
- Provenance fields:
  - the attribution;
  - `release_date` and `api_identifier`;
  - `source_sha256`: the raw sha256, from the selected fetch record;
  - `canonical_sha256`;
  - `oncotree_version` and `mondo_version`.

### Alternatives considered

| Alternative | Rejected because |
|---|---|
| Download `oncotree_latest_stable` and re-check `/api/versions` afterwards | The dated twin exists and is immutable, so there is no race to handle. |
| Separate capped download code in `connectors/oncotree.py` | Duplicates the HTTPS, allowlist, mount, symlink and atomic-rename checks. |
| Canonical sha256 computed on the host | Downloaded content is parsed only in the sandbox (`bronze.py` module rule). |
| Raw sha256 as release identity | The API reorders nodes, so every fetch would conflict. |
| Version in the parser header, from the file name | In Docker the input is `/sandbox/input` (`harness.py:78,261`), so the name is lost. Finding 1. |
| Canonical functions in `connectors/oncotree.py` | That module imports `fetch` (urllib, ssl), which the guest would then import. Finding 13. |
| `O_EXCL` `.part` creation for the race | A crash leaves a `.part` that blocks forever, and removing it races a live download. `flock` is released on crash. |
| Refuse when several records exist for D | Equal canonical content is the same release by definition (AC-0.7.2). Refusing would need manual Bronze cleanup. |
| Pass `allowed_hosts` checks to the caller only | A caller with a wide Downloader or transport could leave `oncotree.mskcc.org`. Finding 3. |
| Add a file writer for artifacts | No AC needs one. A writer would add paths, permissions and layout that the owner excluded ("no new object-store layout"). |
| Silently ignore `oncotree` in `export_synonyms` / `build_term_list` | Quietly changes which pins count. Refusing fails closed. |
| Persist links in a new table | Needs a migration; the owner ruled that out. |
| Entity type `disease` | Blurs "MONDO is primary". |
| Keep `VersionConflict` only in `service.py` | `loader.py` would have to import psycopg to raise it. |

## Interfaces and data

`src/kras/connectors/oncotree_canonical.py`. No network imports; this is the sandbox entry point.

    def parse_nodes(raw: bytes) -> list[dict[str, Any]]: ...   # ValueError: bad UTF-8, duplicate keys, NaN/Infinity, not a list of objects with str code, duplicate code
    def canonical_bytes_of(raw: bytes) -> bytes: ...           # nodes sorted by code, sort_keys, separators=(",", ":"), ensure_ascii=False
    def canonical_sha256(raw: bytes) -> str: ...
    def canonical_digest(inp: ParserInput) -> bytes: ...       # ASCII hex; never reads inp.path name

`src/kras/connectors/oncotree.py`. Stdlib plus `kras.connectors.fetch` and `oncotree_canonical`. It does not import `kras.terminology`, and importing it starts no network activity.

    ONCOTREE_HOST = "oncotree.mskcc.org"
    ALLOWED_HOSTS = frozenset({ONCOTREE_HOST})
    API_BASE = "https://oncotree.mskcc.org/api"
    VERSIONS_CAP = 1 * 1024 * 1024
    TUMOR_TYPES_CAP = 5 * 1024 * 1024

    @dataclass(frozen=True)
    class OncotreeRelease:
        release_date: str      # "2026-11-20"
        api_identifier: str    # must equal "oncotree_" + release_date.replace("-", "_"); __post_init__ raises ValueError

    def resolve_release(transport: Transport) -> OncotreeRelease: ...          # FetchError / InsecureUrl
    def fetch_release(downloader: Downloader, release: OncotreeRelease) -> Path: ...   # check_url(url, ALLOWED_HOSTS) first
    def build_fetch_clients(raw_dir: Path, *, mount_check: Callable[[Path], Path] = require_mounted_volume,
                            timeout: float = 60.0,
                            transport_factory: Callable[..., Transport] = UrllibTransport
                            ) -> tuple[Transport, Downloader]: ...

`src/kras/connectors/fetch.py`:

    Downloader.download(url, source, name, *, md5=None, md5_url=None,
                        unverified_length_cap: int | None = None) -> Path
    # ValueError: cap is bool / not int / < 1, or cap combined with md5 or md5_url
    # cap mode: flock on <name>.lock, no resume, no validator, 200 only, bounded reads,
    # .part deleted on any failure (cap, read error, length mismatch, status)

`src/kras/terminology/loader.py`:

    VOCABS = (..., "oncotree")
    def parse_oncotree_tumor_types(inp: ParserInput) -> bytes: ...
    def select_release_record(records: Iterable[Mapping[str, Any]], version: str) -> Mapping[str, Any] | None: ...
    class OncotreeConnector(SourceConnector):
        source = "oncotree"; license_tag = "CC-BY"; kinds = frozenset({"tumor_types"})
        # name: oncotree_tumor_types_<YYYY-MM-DD>.json (valid date)
        def identifiers(self, f: SourceFile) -> dict[str, Any]: ...  # {"version": D, "api_identifier": "oncotree_YYYY_MM_DD"}
        def _bronze(self, item: Item) -> bytes: ...                   # Approach 3
        def concepts_stage(self) -> Stage: ...                        # parser kras.terminology.loader:parse_oncotree_tumor_types
    # load_from_items: "oncotree" branch (Approach 4)

`src/kras/terminology/model.py`: `ENTITY_TYPES += ("cancer_type",)`. `class VersionConflict(Exception)` moves here. `service.py` does `from kras.terminology.model import VersionConflict` and keeps it in its namespace and `__all__`, if present.

`src/kras/terminology/oncotree.py`:

    @dataclass(frozen=True)
    class Attribution:
        credit: str; data_url: str; license: str; license_url: str
        license_source: str; modifications: str
    ONCOTREE_ATTRIBUTION: Attribution                       # AC-0.7.1 literal
    def vocabulary_attribution(vocab: str) -> Attribution | None: ...

    @dataclass(frozen=True)
    class OncotreeProvenance:
        attribution: Attribution
        release_date: str; api_identifier: str
        source_sha256: str; canonical_sha256: str
        oncotree_version: str; mondo_version: str
    def provenance_from_fetch_records(records: Iterable[Mapping[str, Any]], oncotree_version: str,
                                      mondo_version: str) -> OncotreeProvenance: ...   # select_release_record; VersionConflict / ValueError

    @dataclass(frozen=True)
    class OncotreeLink:   oncotree_code: str; oncotree_name: str; mondo_id: str; mondo_name: str; routes: str; ncit_codes: str
    @dataclass(frozen=True)
    class UnlinkedNode:   oncotree_code: str; reason: str; ncit_codes: str; ncit_mondo_ids: str; oncotree_mondo_ids: str
    @dataclass(frozen=True)
    class RetiredCode:    code: str; status: str; replaced_by: str     # replaced | split | revoked

    @dataclass(frozen=True)
    class OncotreeLinkSet:
        provenance: OncotreeProvenance
        links: tuple[OncotreeLink, ...]; unlinked: tuple[UnlinkedNode, ...]; retired: tuple[RetiredCode, ...]
        def artifacts(self) -> dict[str, bytes]: ...   # returned to the caller only; no writer

    def build_oncotree_links(reader: TerminologyReader, provenance: OncotreeProvenance) -> OncotreeLinkSet: ...
    # ValueError if reader does not pin both mondo and oncotree, or pins differ from provenance
    # logs per-reason counts (info) and the zero-link warning

Output artifacts. The change is output-producing, so functional QA applies.

| Artifact | Key | Columns |
|---|---|---|
| Bronze fetch record `bronze/oncotree/<sha256>.oncotree_tumor_types_<D>.json.meta.json` | sha256 + name | WU16 schema; `license_tag` `CC-BY`; `storage` `object`; `identifiers` {`version`, `api_identifier`, `canonical_sha256`} |
| `oncotree_mondo_links` | `oncotree_code` | `oncotree_code`, `oncotree_name`, `mondo_id`, `mondo_name`, `routes` (`ncit`, `oncotree`, `ncit,oncotree`), `ncit_codes` |
| `oncotree_unlinked` | `oncotree_code` | `oncotree_code`, `reason` (`no_match`, `ambiguous`, `route_conflict`, `parent_child`), `ncit_codes`, `ncit_mondo_ids`, `oncotree_mondo_ids` |
| `oncotree_retired` | `code` | `code`, `status`, `replaced_by` |

Multi-valued cells are sorted and comma-joined. The parser summary line gains `nci_dropped`, `umls_dropped`, `parents_dropped`, `retired_values_dropped`, `retired_values_trimmed` and `retired_listed_live`.

Golden files (`tests/golden/baselines/`, flat-row JSON lists sorted by key, WU17 style):
- `oncotree_mondo_links.json`, `oncotree_unlinked.json` and `oncotree_retired.json`.
- `oncotree_provenance.json`: one row keyed by `api_identifier`. The golden test asserts that each artifact's `provenance` equals this row.

Fixtures (`tests/fixtures/terminology/oncotree/`):
- `versions.json`. Variants for the refusal tests are built in the tests.
- `oncotree_tumor_types_2026-11-20.json`, synthetic and in the real shape. It contains:
  - **no `TISSUE` node**: `TISSUE` appears only as the `parent` value of top-level nodes, as in the real API;
  - `MDS/MPN`- and `HCL-V`-style codes;
  - UMLS `CL`/`CN` and padded values, a malformed NCI value and an `NCIT:`-prefixed NCI value;
  - retirement cases: replaced, split, revoked and still-live;
  - retired-string edge cases: `" ALL "` (trimmed, kept), `""`, `"   "` and `"bad code!"` (dropped and counted);
  - a parent that is only a retired code.
- `mondo_2026-12-05.obo`: NCIT and ONCOTREE xrefs with and without `equivalentTo`, an obsolete concept, and the conflict, ambiguity and parent/child cases.

`tests/support/terminology_files.py`: new `build_oncotree_loads(raw_dir) -> tuple[list[VocabularyLoad], InMemoryObjectStore]`. `build_loads` and `PINS` are unchanged.

## Acceptance criteria

The binding text lives in `docs/specs/kras-knowledge/spec.md`. Traceability (`# traces: AC-0.7.x`, `/trace docs/specs/kras-knowledge/spec.md`) runs against that spec. No new criteria are defined here; the fixes above refine how each criterion is met.

| ID | Summary |
|---|---|
| AC-0.7.1 | License pin (`CC-BY`, pinned attribution literal). Allowlist exactly `oncotree.mskcc.org`, enforced in `fetch_release`, the factory transport and the Downloader. Other hosts, including OncoKB, are refused before a request. No OncoKB. |
| AC-0.7.2 | Release pin via `/api/versions` (1 MiB cap) and the name-checked dated twin. 5 MiB stream cap for this source only. Existing file not re-downloaded. Bronze holds raw and canonical sha256 and version D. Same canonical content writes nothing (decision Q6); different content raises `VersionConflict`. No network in tests or on import/construction. |
| AC-0.7.3 | Sandboxed node-to-concept mapping, parent drop, xref and code rules, dropped-value counts, quarantine cases, service returns the concepts, order-independent output. |
| AC-0.7.4 | Deterministic retirement from precursors/history/revocations (replaced, split, revoked; still-live logged). Malformed retired strings are dropped and counted. |
| AC-0.7.5 | NCIt route: equivalentTo xrefs on live MONDO only. |
| AC-0.7.6 | ONCOTREE route, union-equals-one rule, parent/child guard, `routes`, the four unlinked reasons, many-to-one allowed, live nodes only. |
| AC-0.7.7 | Link set and unlinked log partition the live nodes. Deterministic. Both versions and the canonical sha256 recorded. |
| AC-0.7.8 | Cross-reference only. Synonym export and term list refuse an OncoTree pin; an ONCOTREE override is refused as not live. WU17 baselines byte-identical. |
| AC-0.7.9 | Attribution plus release provenance embedded in every returned artifact; `vocabulary_attribution("oncotree")`. |
| AC-11.5.1 | OncoTree load versioned in Bronze; the service returns the concepts for the pinned version. WU17 remains the main owner. |

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Version read from a name the guest cannot see (High finding 1) | High | The version comes only from the fetch record. The guest-name test runs `run_guest` on a file named `input`. |
| License changes upstream; the official site states none | Medium | License source and check date pinned in the literal and the decision row. Re-check when the pin moves. |
| Attribution lost in later display or export units | Medium | Provenance embedded in every artifact; `vocabulary_attribution`; the test fails on a missing record. |
| Streaming without a length or md5 gives no end-to-end integrity check | Medium | Hard cap while streaming, no resume, opt-in for this source only, canonical-sha identity, `VersionConflict` on changed content. |
| **Residual:** a body cut off cleanly with no `Content-Length` passes the download as complete | Medium | The truncated JSON fails `parse_nodes` in the sandbox. Bronze quarantines it (`ParserQuarantined` → dead letter), and nothing is stored. The quarantine message names `oncotree/<name>` under `operations.raw_download_path` as the file to remove. Recovery: remove that file and rerun the fetch. Until then, the existing-file skip keeps returning the bad file. A cut that still yields valid JSON is not detectable; it would show up as a different canonical sha and `VersionConflict`. |
| Read error mid-stream leaves a `.part` | Low | Cap mode deletes `.part` and the validator on any read/write error, length mismatch, cap breach or non-200 status. |
| Two concurrent fetches of the same file | Medium | Non-blocking `flock` on `<name>.lock`; the second gets `FetchError` before any request or file change. The lock is released on crash. One empty lock file stays on the share (accepted). |
| Wide-allowlist caller or redirect leaving the host | Medium | `check_url(url, ALLOWED_HOSTS)` in `fetch_release`. The factory builds the transport with `ALLOWED_HOSTS`, so redirects are confined. **Residual:** a caller who bypasses the factory and passes a Downloader whose transport allows wider redirects. Mitigated because the factory is the only wiring, and that is documented in the module docstring. |
| Mismatched dated twin | Medium | Name equality check in `resolve_release` and `OncotreeRelease.__post_init__`. |
| Several fetch records for one D | Medium | Equal canonical values: deterministic pick (earliest `retrieved_at`, then sha), logged. Unequal: `VersionConflict`. Shared by Bronze, the load and provenance. |
| Untrusted JSON | High | Tumor types parsed only in the sandbox, with a guest-side input hash. Duplicate keys and constants refused. `clean_text` on names. `build_load` re-validates. On the host, only the capped `/api/versions` reply is parsed, with the explicit refusals in Approach 1. |
| Wrong links | Medium | equivalentTo plus uniqueness plus guard. MONDO stays primary. Synonym file and term list cannot change. The guard is direct-only, as in the WU17 QA run 1 Low. |
| Silent zero links (wrong xref prefix or qualifier) | Medium | Warning when 0 links come out and live nodes carry NCIt xrefs (open questions 1–2). |
| Order changes inside node arrays flip the canonical sha256 | Low | Fails closed (`VersionConflict`); see open question 4. |
| Shared-code changes (`fetch.py`, `VersionConflict` move, `load_from_items` branch) break WU16/WU17 | Medium | The cap defaults to off. The new branch runs only for `oncotree`. Existing WU16/WU17 tests and baselines pass unchanged. The re-export keeps the class identity. A static test confirms only `connectors/oncotree.py` passes the cap. |
| Sandbox imports network code | Low | Canonical functions live in `oncotree_canonical.py`; `loader.py` imports that module, never `connectors/oncotree.py`. A subprocess import test checks `sys.modules`. |
| OncoTree concepts visible to `find`/`candidates`/`primary_ids` on a pinned reader | Low | Non-goal; flagged for the entity-linking units. Synonym and term-list paths refuse the pin. |

## Test strategy

All tests are deterministic: fake `Transport`, in-process `LocalSandbox` or direct `run_guest`, injected clock, no network. Each test carries `# traces:` tags.

| Test | Proves |
|---|---|
| `tests/unit/connectors/test_oncotree_fetch.py`, resolution: happy path. Each refusal: missing stable, duplicate stable, `visible` = `1`/`"true"`/missing, bad date, no twin, two twins, **twin name ≠ D** (`oncotree_2026_11_21` with `2026-11-20`), non-200, reply over 1 MiB, bad UTF-8, duplicate keys, `NaN`, nesting bomb (`RecursionError` → `FetchError`), top level not a list, entry not a dict, `release_date` not a str. Response closed on every path (fake records `close`). `OncotreeRelease` rejects a mismatched name. | AC-0.7.2 |
| Same file, allowlist: OncoKB and other hosts refused with zero transport calls. `fetch_release` with a Downloader whose allowlist is `{"evil.example", ONCOTREE_HOST}` and `API_BASE` monkeypatched to `https://evil.example/api` raises `InsecureUrl` with zero calls. `build_fetch_clients` calls `transport_factory` with exactly `ALLOWED_HOSTS` (boundary fake). | AC-0.7.1 |
| Same file, cap mode:<br>- stream within and over 5 MiB; `.part` and validator removed;<br>- reads never exceed `cap + 1` bytes (fake records request sizes);<br>- declared length over the cap refused before reading;<br>- `IncompleteRead`, `OSError` and `TimeoutError` mid-read each give `FetchError` and no `.part`;<br>- Content-Length mismatch gives no `.part`;<br>- 206 and 416 refused;<br>- stale `.part` removed, no `Range` sent;<br>- **lock held by the test (separate `os.open` + `flock`) gives `FetchError`, zero transport calls, other `.part` untouched**;<br>- existing file skipped;<br>- cap `True`, `0`, `-1` and `"5"` give `ValueError`; cap with `md5` or `md5_url` gives `ValueError`;<br>- other connectors still refuse a stream with no length;<br>- no network on import or construction. | AC-0.7.1, AC-0.7.2 |
| `tests/unit/connectors/test_oncotree_cap_callers.py`: scans `src/kras/**/*.py`. `unverified_length_cap` appears only in `connectors/fetch.py` (definition) and `connectors/oncotree.py` (the single caller). | AC-0.7.2 ("every other connector keeps the WU16 rule") |
| `tests/unit/connectors/test_oncotree_canonical.py`:<br>- **known-answer test pinning the fixture's canonical hex digest** (a constant in the test);<br>- stable under node and key reordering; changes with content;<br>- refuses duplicate codes, duplicate keys (top level and nested), `NaN`, non-list input, non-dict entries and bad UTF-8;<br>- subprocess `python -I -c` import of `kras.connectors.oncotree_canonical` leaves `kras.connectors.fetch`, `urllib.request` and `http.client` out of `sys.modules`. | AC-0.7.2, AC-0.7.3 |
| `tests/unit/terminology/test_oncotree_guest_name.py`: copies the fixture to `tmp/input` and calls `kras.sandbox.guest.run_guest` with both `kras.connectors.oncotree_canonical:canonical_digest` and `kras.terminology.loader:parse_oncotree_tumor_types`. Status is `ok`. The digest equals the known answer. The header has exactly the keys `type` and `canonical_sha256`. | AC-0.7.2, AC-0.7.3 |
| `tests/unit/terminology/test_oncotree_parse.py`:<br>- mapping; `TISSUE` and retired-code parents dropped and counted;<br>- NCI normalisation; UMLS trim and `CL`/`CN`; `/` and `-` codes; padded `code` quarantines;<br>- retired strings: `" ALL "` kept trimmed and counted, `""`/whitespace/`"bad code!"` dropped and counted, non-str element quarantines;<br>- every summary counter; each quarantine case; duplicate keys quarantine;<br>- shuffled input byte-identical;<br>- retirement replaced/split/revoked/still-live; `resolve()` behaviour. | AC-0.7.3, AC-0.7.4 |
| `tests/unit/terminology/test_oncotree_records.py`: `select_release_record` returns none for an empty list; one record; two records with equal canonical sha pick the earliest `retrieved_at` and tie-break by sha, input order irrelevant; unequal canonical raises `VersionConflict`; other versions ignored. `provenance_from_fetch_records` uses the same pick. | AC-0.7.2, AC-0.7.7 |
| `tests/unit/terminology/test_oncotree_links.py`:<br>- equivalentTo only; obsolete MONDO ignored; each route alone; both agree;<br>- `route_conflict`, `ambiguous`, `parent_child`; many-to-one; obsolete OncoTree not linked;<br>- partition; run-twice identical;<br>- `caplog`: per-reason info line including `route_conflict`; zero-link warning on a MONDO variant without `equivalentTo` qualifiers, and no warning on the normal fixture. | AC-0.7.5–AC-0.7.7 |
| `tests/unit/terminology/test_oncotree_exclusions.py`: both refusals on an oncotree-pinned reader, before overrides. An override naming `ONCOTREE:` on a mondo-only reader raises `OverrideError`. | AC-0.7.8 |
| `tests/unit/terminology/test_oncotree_attribution.py`: literal pinned; provenance (raw and canonical sha, both versions, release fields) present in every artifact returned by `artifacts()`; `vocabulary_attribution`. | AC-0.7.1, AC-0.7.7, AC-0.7.9 |
| `tests/integration/terminology/test_oncotree_pinned.py`, run through `PipelineRunner`:<br>- Bronze `put_if_absent`, record identifiers, `storage: "object"`;<br>- a reordered refetch adds no Bronze object and no record, and the stage output equals the stored record bytes;<br>- **two pre-seeded records** (equal canonical, different raw sha and `retrieved_at`): the load uses the earliest; with unequal canonical, the load raises `VersionConflict`;<br>- different content: the item fails and the dead letter has `error_class == "VersionConflict"`, with no new object or record;<br>- `VersionConflict` importable from `model` and `service`, same class;<br>- truncated JSON on the share: dead letter `ParserQuarantined` whose message names `oncotree/<name>`;<br>- `max_object_bytes` below the file size gives `ValueError` and no writes;<br>- Postgres store and read-back for the pin. | AC-0.7.2, AC-0.7.3, AC-11.5.1 |
| `tests/golden/test_oncotree_links.py` (4 baselines). Existing `tests/golden/test_synonym_file.py`, `test_kras_term_list.py`, `tests/integration/terminology/test_service_pinned.py` and the WU16 fetch tests unchanged. | AC-0.7.7–AC-0.7.9; golden comparison through functional QA (`/baseline`, `tools/diff_harness.py`) |

## Review run 2 corrections (binding on implementation; they override earlier text where they differ)

1. **(N1) Import property.** `oncotree_canonical.py` must not import `kras.connectors.fetch` or `urllib.request`. `kras.sandbox` and `kras.connectors` already pull in `http.client` and `ssl` through `kras.runner.objectstore`, so the subprocess import test asserts only those two modules are absent. Network isolation in the guest comes from `--network none` (harness.py), not from the import graph. The Context claim that the connector modules import no `urllib` is imprecise: `objectstore` imports `urllib.parse` and `http.client`.
2. **(N2) `TUMOR_TYPES_CAP` lives in `oncotree_canonical.py`.** `connectors/oncotree.py` re-exports it, and `loader.py` imports it from `oncotree_canonical`, never from `connectors/oncotree.py`. The subprocess import test also imports `kras.terminology.loader` and asserts `kras.connectors.fetch` and `urllib.request` are absent.
3. **(N3) Scope.** `src/kras/connectors/oncotree_canonical.py` and the test files `test_oncotree_canonical.py`, `test_oncotree_cap_callers.py`, `test_oncotree_guest_name.py` and `test_oncotree_records.py` are added to the WU23 row once the owner approves.
4. **(N4) Load path.** In `load_from_items`, D is parsed on the host from the item name with the connector's name regex (as `identifiers(f)` does). Every record passed to `select_release_record` must have `identifiers.version == D`, else `ValueError`.
5. **(N5) `retrieved_at`.** It must be present, a str, and timezone-aware, else `ValueError` naming the record key. Test a naive/aware mix.
6. **(N6) Cap mode is single-attempt.** It does not use the 416 delete-and-retry branch or `_store_validator`. A 416 gives exactly one transport call and a `FetchError` (tested).
7. **(N7) Bad headers and lock errors.** A non-digit `Content-Length` is treated as missing (the 5 MiB cap still applies). `OSError` from opening the lock or `.part` (e.g. `ELOOP` on a planted symlink) is mapped to `FetchError`.
8. **(N8) Host JSON.** Wrap `json.loads` in `except (ValueError, RecursionError)`. `ValueError` covers `JSONDecodeError`, the duplicate-key hook and Python's integer-digit limit.
9. **(N9) ASCII digits only.** Patterns use `[0-9]` (or `re.ASCII`), never a bare `\d`. Test a non-ASCII digit in the NCI and UMLS values.
10. **(N10) Type checks.** Apply the `/api/versions` type checks only to the `oncotree_latest_stable` entry and entries matching the twin pattern `oncotree_[0-9]{4}_[0-9]{2}_[0-9]{2}`. Other entries (development, candidate, legacy) are ignored, so an unrelated malformed entry cannot stop the fetch.
11. **(N11) Operations.** The sandbox image runs `--pull never`, so if code is baked into the image it must be rebuilt before the first OncoTree load. A quarantine record from a failed Bronze sandbox run is allowed bookkeeping; it is written only on failure, alongside the runner's per-run bookkeeping that the Q6 decision allows.

## Open questions

1. **MONDO NCIt xref form.** Assumed `xref: NCIT:C3512 {source="MONDO:equivalentTo"}`. Unverified; this is the same open item as the WU17 QA run 2 Low (`model.py` comment on `EQUIVALENT_QUALIFIER`). The accepted prefix is a pinned constant. Confirm it at the first real MONDO load. A wrong form now shows up as the zero-link warning, not a silent empty link set.
2. **MONDO ONCOTREE xrefs.** Unknown: whether the pinned release has them, how the prefix is written (`ONCOTREE` vs `OncoTree`; `by_xref` is case-sensitive), and whether they are qualified. With none, the route has zero candidates, which is allowed. The per-reason info line shows route usage; the zero-link warning covers a total miss.
3. **Revocation semantics.** Element types are confirmed as strings; 13 live nodes have entries (e.g. TLL with precursors ALL and TALL). Assumed:
   - precursors and history mean the same concept (replaced);
   - revocations mean a different concept, with no replacement (the "closest node" hint is not kept).

   Malformed or empty strings are dropped and counted, and padded values are trimmed. Confirm against OncoTree's documentation and check `retired_values_dropped` at the first live load.
4. **Order inside node arrays.** If the API also varies the order inside node arrays (UMLS/NCI lists, history), the canonical sha256 changes. AC-0.7.2 fixes the canonical form as sorted nodes and keys only, so sorting arrays as well would need an owner-approved amendment. Evidence so far (orchestrator, 2026-12-10): two downloads of the same release differed in raw bytes but were identical once nodes were sorted by code and keys sorted.
5. **Code pattern on real data.** Confirm that all 898 real codes match `[A-Z0-9][A-Z0-9_/-]{0,31}` untrimmed at the first live load. One outlier quarantines the release, which fails closed.

## Review log

| Round | Reviewer verdict | Critical/High findings addressed |
|---|---|---|
| 1 | CHANGES_REQUESTED | High 1 (version from fetch record, not the guest file name; `input`-named test). Mediums 2–6 (twin name check, allowlist in `fetch_release` plus factory, deterministic record selection, retired-string validation, cap-mode failure paths with `flock`). Lows 8–14 and the zero-link warning also fixed. Owner decisions 2026-12-10: Q6 (what "writes nothing" covers) and Q7 (`fetch.py`, `service.py` in scope) decided. |
| 2 | APPROVED | All run-1 findings resolved. Mediums N1 (import-test assertion), N2 (`TUMOR_TYPES_CAP` location) and N3 (scope of `oncotree_canonical.py`), plus Lows N4-N11, folded in as "Review run 2 corrections". |

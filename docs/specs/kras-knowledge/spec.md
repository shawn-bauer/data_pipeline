# Spec: Scientific Knowledge Curation & Semantic Search — Phase 0 (KRAS pilot foundations)

Design: [design.md](design.md) · Approved by sbauer on 2026-11-29

## Acceptance criteria

All [P0] clauses of the design body, condensed (full text: design.md "Requirements and acceptance criteria"). Where a clause also has [P1]/[P2] parts, only the [P0] part is listed. AC-0.* clauses are harness-level carried requirements from the owner's design-gate decision of 2026-11-29; they bind the named units and are not changes to design ACs.

- [AC-1.1.1] The policy module denies by default; every API endpoint existing in Phase 0 is in a default-deny suite where a user with no role assignment gets an authorization error or zero results.
- [AC-1.1.2] Roles are assigned only from IdP (Keycloak) groups; a role removed in the IdP stops granting access within 15 minutes (configurable).
- [AC-1.1.3] The Administrator role alone grants no read access to content whose license, entitlement or access group the administrator does not hold.
- [AC-1.1.4] Roles and their permissions are read from versioned configuration; adding a role or changing its permissions needs no code change and is audited.
- [AC-1.1.5] Keycloak admin events are ingested into the audit log; a self-granted role or entitlement raises an audit alert and is listed in the access report; the owner's bootstrap grants are recorded once as an approved exception and do not alert.
- [AC-1.2.3] A request sent directly to OpenSearch under a user's identity, without the application's filter, returns no documents that user may not see (document-level security).
- [AC-1.2.4] Queries on Postgres tables return only rows the user is entitled to under row-level security (local).
- [AC-1.5.1] Every allow and deny decision of the policy module writes an audit event (user, resource, action, decision, timestamp).
- [AC-1.5.2] Application roles cannot update or delete audit events.
- [AC-1.5.3] A quarterly access report lists users per role, entitlement and project.
- [AC-1.6.1] The API forwards the user's token on every OpenSearch request with no impersonation; the `openid` domain validates it and takes roles from the roles claim; two users in different groups sending the same request get different results matching their access.
- [AC-1.6.2] Each Postgres request sets groups and entitlements with `set_config(…, $1, true)` before any query; empty/NULL settings deny; startup check confirms no superuser connection; app role is not table owner, has no BYPASSRLS; tables use FORCE ROW LEVEL SECURITY; a query without session variables returns zero rows.
- [AC-1.6.3] Batch jobs run under the pipeline service identity, which can write only to pipeline tables and indexes, cannot read analyses, has every write audited, and is refused for user requests.
- [AC-1.6.4] Every app user maps to a single OpenSearch role carrying the DLS rule requiring every tag in `required_tags`; a group-A user without the non-commercial entitlement gets zero non-commercial documents from a direct group-A query; a group-B user gets no group-A documents.
- [AC-1.7.1] Documents under non-commercial licenses and COSMIC-derived data are tagged `noncommercial-use` and visible only to users holding that entitlement.
- [AC-1.7.2] Granting the entitlement requires a recorded, audited attestation of non-commercial use (date, terms version).
- [AC-1.7.4] Only the application writes the `noncommercial-use` Keycloak group, only after an attestation; the daily reconciliation job removes and alerts on any membership without an attestation; withdrawing an attestation removes membership within one day.
- [AC-2.5.1] XML parsing rejects DTDs and external entities (an XXE test file is refused).
- [AC-2.5.2] The parser sandbox harness runs parsers without outbound network access (tested with a parser that tries to connect).
- [AC-2.5.3] In the sandbox harness, files over the size or decompression limit and parsers over CPU, memory or time limits lead to quarantine with a reason.
- [AC-6.1.1] A daily job ingests new-version, correction, retraction, withdrawal and expression-of-concern signals from PubMed publication types and Crossref update metadata, each stored as a document event with source and date.
- [AC-8.1.1] In CI, the A1 index definition is created without error on the pinned OpenSearch version (2.19 or later) in Docker.
- [AC-8.1.2] The analyzer suite passes: "AMG 510"/"AMG-510"/"amg510"/"sotorasib" return a seeded sotorasib passage; "KRAS" matches "KRAS(G12C)," on the exact field; "inhibited" matches "inhibits"; a lung-cancer-linked query returns an NSCLC-only passage via `entity_ancestors`.
- [AC-8.1.3] Updating the local synonym file takes effect after `_plugins/_refresh_search_analyzers`, without re-indexing.
- [AC-8.1.4] The vector dimension is a per-index parameter tied to the embedding model ID; indexing a vector of the wrong dimension fails.
- [AC-8.1.5] DLS compatibility spike on the pinned version: keyword, vector and entity searches as separate requests by a DLS-restricted user return expected documents without errors; `${user.roles}` substitution in `terms_set` confirmed; vector search returns k results only from allowed documents; pinned version and result recorded.
- [AC-9.1.1] Every gold item records annotator or judge, date and guideline version; only adjudicated items enter a gold set.
- [AC-9.1.2] Every gold item belongs to exactly one split (development or test); tooling refuses to use a test item as a prompt example or for tuning.
- [AC-9.1.3] The judging tool pools top-20 results from several result lists, records judgments, and computes Cohen's kappa for items with two judges, tested on fixture result lists.
- [AC-9.1.4] Every reported metric includes a 95% bootstrap confidence interval.
- [AC-9.2.1] The regression gate has two modes: before target, fail if the paired-bootstrap 95% CI of the change lies entirely below −0.02; after target, also fail if the metric's 95% CI upper bound falls below the target; primary metrics as listed under Evaluation.
- [AC-9.2.2] Evaluations that call Bedrock run nightly or on merge, not on every commit, and their cost is charged to the batch budget.
- [AC-10.1.1] The corpus selection query and parameters are versioned; re-running on the same source snapshot produces an identical document manifest.
- [AC-10.1.2] The corpus includes a labeled control sample of non-KRAS oncology documents of about 5% of its size.
- [AC-10.1.3] The Phase 0 cost model works from a sample of 200 selected documents (configurable) with provisional JATS/abstract text extraction, a tokenizer, a cue-word candidate-passage share and a versioned Bedrock price table, and projects corpus size, tokens, and cost of backfill, weekly updates and interactive use, including Path-2-only volume.
- [AC-10.1.4] A document whose license is not on the allowlist is not imported; its ID, license and reason are logged; changing the allowlist is a configuration change.
- [AC-10.1.5] The date window (default 2013 onward), pilot compound list and priority fact types are versioned configuration; each corpus manifest records the versions used.
- [AC-10.1.6] KRAS papers in any species are selected (seeded mouse Kras, NCBI Gene 16653, cancer paper included); each manifest entry records the species detected.
- [AC-10.1.7] Only compounds flagged `kras_mechanism` select papers, in every path; a seeded MEK-inhibitor-plus-cancer paper with no KRAS mention is not selected by any path.
- [AC-10.1.8] The title/abstract/MeSH path runs on local PubMed files with a versioned term list from the terminology service and matches the seeded records ("K-Ras" + Neoplasms selected without PubTator KRAS annotation; KRAS MeSH term + cancer term selected; "G12C" with no KRAS/RAS/compound term not selected).
- [AC-10.1.9] Each manifest entry lists the discovery paths that found it; the selection report gives per-path counts and overlap; re-running on the same snapshot gives the same paths and counts.
- [AC-10.1.13] PubMed titles and abstracts carry licence class `pubmed-abstract` (on the allowlist; display yes, AI processing yes); abstract-only records are imported; the abstract is tagged separately from its full text.
- [AC-10.1.14] The owner judges a random sample of 100 (configurable) Path-2-only records and selection precision is reported; below 0.80 (configurable) the path's terms are tightened before Phase 1; a record with only a family-level RAS MeSH descriptor and no KRAS term is not selected.
- [AC-10.1.15] Every manifest header records the source snapshot (PubMed baseline year and last update file with deletions applied; PubTator release, ChEMBL, COSMIC versions, MeSH year; PMC OA file-list date; control-sample seed); duplicates merge through the PMID–PMCID–DOI map; same header gives an identical manifest.
- [AC-10.2.1] Every Bedrock call records model, input and output tokens, and estimated cost; a monthly cost report is available.
- [AC-10.2.2] Monthly spend is capped at batch + interactive budgets (default $80 + $20); alerts at 50% and 80% of each; each budget's work pauses at 100%; maximum cost is reserved atomically before submission from the versioned price table, refusing calls that would exceed the budget so concurrent requests cannot both pass; the cap covers Bedrock only, other AWS charges reported separately.
- [AC-10.2.4] The one-time backfill budget (default cap $800) is usable only when owner approval is recorded in configuration; it is tracked separately and stops at its cap.
- [AC-11.1.1] Every value marked (configurable) is read from a single versioned configuration source; changing a value needs no code change.
- [AC-11.1.2] Every pipeline run records the configuration version it used (Phase 0 scope per OC-1; alignment runs, KB releases and Q&A answers adopt the same stamp when built).
- [AC-11.4.1] No long-lived AWS access keys; the IAM policy allows only the listed models, profiles (restricted by `bedrock:InferenceProfileArn`), `iam:PassRole` for the batch role, KMS use of the bucket key and the one bucket; invocation logging off; service passwords from a gitignored `.env`.
- [AC-11.4.2] The Bedrock batch bucket is in us-west-2, SSE-KMS encrypted, with 7-day object expiry.
- [AC-11.4.3] The OpenSearch demo security configuration and demo certificates are not used; a startup check fails if they are present.
- [AC-11.4.4] A startup check confirms local services listen only on 127.0.0.1; Keycloak runs in production mode with TLS and an external database; API–OpenSearch–Keycloak connections use TLS; MinIO does not use default credentials.
- [AC-11.5.1] Vocabulary loads are versioned and stored in Bronze; for a pinned version the terminology service returns ID, preferred name, synonyms, parents, children, cross-references and orthologs.
- [AC-11.5.2] The exported synonym file contains only same-ID equivalents, no parent–child pairs (tested).
- [AC-11.5.3] Generating the KRAS term list twice from the same vocabulary versions gives an identical, versioned list.
- [AC-11.5.4] The pipeline runner is idempotent (re-running a stage with the same inputs writes no new outputs); failed items go to the dead-letter folder with a reason; every run writes a manifest.
- [AC-0.1.1] The protocols and data types `AuditEvent`, `AuditSink`, `ActivationStore`, `AuditLogReader`, `Activation`, `AuditedVersion` and `StoreCorrupt` live in a types module delivered by WU1.
- [AC-0.1.2] WU1 implements the D-5 change-detection orchestration (lock, repair, read last or store-missing lookup, compute, emit, record) inside `load_config` against those protocols, proven by fake-based unit tests covering D-5 tests 1, 2, 3, 4, 5, 7, 8 and 12.
- [AC-0.1.3] WU3 implements the file-backed `FileActivationStore`, `FileAuditSink` and file-backed `AuditLogReader`, torn-write handling, location checks and `build_production_runtime`.
- [AC-0.1.4] `LoadedConfig` is constructible only via `load_config` (private constructor; direct construction raises), and a static test fails if any production module other than the production factory module calls `load_config`.
- [AC-0.1.5] `Runtime` is a frozen type with exactly the fields `config: LoadedConfig` and `identity: str`.
- [AC-0.2.1] Torn-tail repair covers both the activation store and the audit file, runs under the activation lock in startup step 3, and the audit sink exposes `repair_tail()` called there before `last_activated()`.
- [AC-0.2.2] The config loader is the only writer of `config-events.jsonl` and writes only while holding the activation lock (emit or repair without the lock raises and leaves the file unchanged); each event line is written with a single `write()` of canonical JSON plus `"\n"`.
- [AC-0.3.1] Before truncating a torn tail, the torn bytes are copied to `<file>.torn-<UTC timestamp>` with mode 0600 and a warning is logged with the byte count and copy path; if the copy fails, nothing is truncated and startup fails closed.
- [AC-0.3.2] A parseable final line without a trailing `"\n"` is kept fail-closed: startup raises `StoreCorrupt` and the file is left byte-identical (D-5 test 9 as written).
- [AC-0.4.1] Change detection iterates `keys(last.audit_versions) ∪ keys(cfg.audit_versions)`; on removal the record keeps `audit_versions[r] = None` (type `Mapping[str, str | None]`) and `explained_by[r]` = the removal event's key; a re-add chains on that key, so removing then re-adding the genesis value yields a key different from the genesis key.
- [AC-0.4.2] On the store-missing path the iteration set is the resources in `cfg.audit_versions` plus the resources known to the reader (`AuditLogReader.known_resources()`) that are absent from cfg.
- [AC-0.5.1] On the store-missing path, a resource whose reader result already has `reason = "activation_store_missing"` and `version == new` emits no event and its key is copied into `explained_by`, so store missing → record failure → restart adds no fresh events and writes one record.
- [AC-0.6.1] When the store is missing and the reader returns nothing for every resource, startup logs a prominent warning and refuses unless the explicit `--initialize` flag (`initialize=True`) is given, emitting and recording nothing without it.
- [AC-0.6.2] `KRAS_STATE_DIR` unset, empty or relative causes startup refusal.
- [AC-0.6.3] Directories created under `KRAS_STATE_DIR` get mode 0700 and files get mode 0600 on creation, independent of umask.
- [AC-0.6.4] The runbook states that the service image pre-creates the `KRAS_STATE_DIR` mount point owned by the service uid.
- [AC-0.6.5] `claimed_vcs_author` is the author of the last commit touching the section's config file (`config/<file>.toml`), or null when git metadata is unavailable.
- [AC-0.6.6] A canonicalization change emits ordinary change events with no special reason; this accepted noise is documented in the config runbook, and such changes are always deliberate because the pinned-hash test fails on any canonicalization change.

Interface additions implied by AC-0.* (confirm in WU1 review): `Activation.audit_versions: Mapping[str, str | None]`, `AuditedVersion.reason: str | None`, `AuditLogReader.known_resources()`, `AuditSink.repair_tail()`, `load_config(..., initialize=False)`, `Runtime` frozen `(config, identity)`.

## Work units
| ID | Description | Files | AC clauses | Depends on | Tests |
|---|---|---|---|---|---|
| WU0 | Phase 0 CI and test framework (design WU-00), per Q2 (local-first): one local check script (pytest, ruff, mypy, secret scan of `config/`) run before each commit; a GitHub Actions workflow running the same script, active once a remote exists, with a separate nightly/on-merge job for Bedrock-calling evaluations; pytest markers `unit`/`integration`/`golden`; recorded-Bedrock fixtures; [P0] trace check | `scripts/check.sh`, `.github/workflows/ci.yml`, `pyproject.toml` (extends WU1's), `tests/conftest.py`, `tests/fixtures/bedrock/`, `tools/p0_trace_check.py` | AC-9.2.2 (CI-schedule part) | — | `tests/unit/tools/test_p0_trace_check.py`; `tests/unit/ci/test_eval_schedule.py` (Bedrock evals only on nightly/merge triggers); scanner run on a planted secret fixture |
| WU1 | Config loader core (design WU-01a plus D-5 orchestration per AC-0.1.2): manifest and file rules, strict TOML schema, canonical hashing (`config_version`, `section_versions`, `audit_versions`, `key_version`), VCS stamp and refusal rule, `stamp_record`, inventory; types module; change detection with tombstones, store-missing retries, `initialize` gate; private `LoadedConfig` constructor; minimal pytest setup | `pyproject.toml`, `src/kras/config/{types.py,loader.py,schema.py,canonical.py,vcs.py,stamp.py,change_detection.py}`, `config/manifest.toml`, `config/*.toml`, `docs/specs/kras-knowledge/config-inventory.toml`, `tests/fakes/audit.py` | AC-11.1.1, AC-11.1.2, AC-1.1.4 (audit detection via fakes), AC-0.1.1, AC-0.1.2, AC-0.1.4, AC-0.4.1, AC-0.4.2, AC-0.5.1, AC-0.6.1, AC-0.6.5, AC-0.6.6 | — (minimal pytest inside WU1) | `tests/unit/config/test_layout.py`, `test_schema_strict.py`, `test_canonical_pinned.py` (pinned literals), `test_vcs_stamp.py`, `test_stamp_record.py`, `test_inventory.py` (incl. marker sync, audit-hook no-open), `test_change_detection.py` (D-5 tests 1–5, 7, 8, 12, tombstone re-add, retry skip, initialize gate), `test_loadedconfig_private.py`, `test_static_load_config_callers.py` |
| WU2 | Permissions (design WU-01b): closed `Permission` vocabulary, role validation (no wildcards, unknown permissions, read-bypass or `Pipeline service` role), `resolve_permissions`, rename/split matrix, role-name lint | `src/kras/config/permissions.py`, `config/access.toml` (roles), `tests/fixtures/config_roles/` | AC-1.1.4 (config part), AC-1.1.3 (rejection test only) | WU1 | `tests/unit/config/test_permissions.py` (validation rejections), `test_role_rename_split.py`, `test_role_name_lint.py` (AST) |
| WU3 | File audit sink, activation store and production wiring (design WU-01c per AC-0.1.3): `FileActivationStore` (flock, O_APPEND, fsync), `FileAuditSink` (`repair_tail`, lock-held writes), file-backed `AuditLogReader`, torn-tail copy-then-truncate, location and permission checks, `KRAS_STATE_DIR` resolution, `build_production_runtime`, frozen `Runtime`, `--initialize` CLI flag, runbook | `src/kras/config/{file_store.py,file_sink.py,file_reader.py,runtime.py,cli.py}`, `docs/runbooks/config-state.md` | AC-1.1.4 (durable file sink; trace open until WU8), AC-0.1.3, AC-0.1.5, AC-0.2.1, AC-0.2.2, AC-0.3.1, AC-0.3.2, AC-0.6.1 (CLI flag), AC-0.6.2, AC-0.6.3, AC-0.6.4 | WU1 | `tests/unit/config/test_file_store.py`, `test_file_sink.py` (single write per line, refused without lock), `test_torn_tail.py` (D-5 test 9 for both files, torn copy 0600 plus warning, copy failure fails closed), `test_location_checks.py` (D-5 test 10, fake `lstat`), `test_state_dir_env.py`, `test_modes.py`, `test_concurrency_flock.py` (D-5 test 6), `test_production_wiring.py` (D-5 test 11, subprocess `sys.modules`), `test_runtime_frozen.py`; runbook review |
| WU4 | Local Docker stack hardening and startup checks: Docker Compose fixture with `KRAS_STATE_DIR` on a named volume (moved from WU0, owner 2026-11-30), OpenSearch 2.19+ with own certs (no demo config), Postgres+RDKit, Keycloak production mode with TLS and external DB, MinIO with non-default credentials, 127.0.0.1 bindings, `.env.example`, app image pre-creating the state mount point | `docker/compose.yaml`, `docker/opensearch/`, `docker/keycloak/`, `docker/app/Dockerfile`, `docker/certs/README.md`, `.env.example`, `src/kras/startup/checks.py` | AC-11.4.3, AC-11.4.4 | WU0, WU3 | `tests/unit/startup/test_checks.py` (each failing condition); `tests/integration/startup/test_stack_checks.py` (real stack passes; demo-cert and default-MinIO-credential variants fail) |
| WU5 | AWS footprint and IAM (manual checks): least-privilege IAM policy and bucket config as reviewed artifacts, static policy lint, owner check runbook and check log | `infra/aws/iam-policy.json`, `infra/aws/batch-bucket.json`, `src/kras/infra/iam_lint.py`, `docs/runbooks/aws-footprint-check.md`, `docs/checks/aws-check-log.md` | AC-11.4.1, AC-11.4.2 | WU0 | `tests/unit/infra/test_iam_policy_lint.py` (only allowed actions and resources, `bedrock:InferenceProfileArn` condition); documented manual check: owner runs read-only describe calls at every footprint change and quarterly (gap 9); CI/OIDC checklist before the `bedrock-eval` job gets `id-token: write`: pin all actions to full commit SHAs, scope the AWS role trust policy to `repo:<owner>/<repo>:ref:refs/heads/main`, and consider `enable-cache: false` on setup-uv in the credentialed job |
| WU6 | Postgres foundation: migration framework, app role (not owner, no BYPASSRLS, not superuser), FORCE RLS, `set_config(…, $1, true)` session helper, empty/NULL deny, superuser startup check, RLS leg of the Administrator test | `src/kras/db/{session.py,migrations/}`, `src/kras/startup/checks.py` (pg check), `docker/postgres/init/` | AC-1.2.4, AC-1.6.2, AC-1.1.3 (RLS integration leg) | WU0, WU1, WU4 | `tests/unit/db/test_session_vars.py`; `tests/integration/db/test_rls.py` (no vars → 0 rows, empty/NULL deny, owner/BYPASSRLS/FORCE checks, Administrator-only user → 0 restricted rows) |
| WU7 | Keycloak realm and identity: realm as code (groups, roles claim mapper, token lifespan from `access.token_lifespan_minutes`), API token validation, role resolution from IdP groups via Role assignment records | `docker/keycloak/realm-kras.json`, `src/kras/auth/{tokens.py,roles.py}`, `src/kras/db/migrations/*_role_assignment.py` | AC-1.1.2 (API and Postgres legs) | WU2, WU4, WU6 | `tests/unit/auth/test_tokens.py`, `test_roles_from_groups.py` (clock controlled); `tests/integration/auth/test_role_revocation.py` (shortened window; denied after removal) |
| WU8 | Policy module, Phase 0 API skeleton and append-only audit log: default-deny policy (permissions intersected with tags), route-introspecting default-deny suite, audit event per decision, Postgres append-only audit table, real-log `DurableAuditSink` and `AuditLogReader` replacing `FileAuditSink` in `DURABLE_SINK_TYPES` | `src/kras/policy/{module.py,decisions.py}`, `src/kras/api/app.py`, `src/kras/audit/{pg_log.py,pg_sink.py,pg_reader.py}`, `src/kras/config/runtime.py` (allowlist swap), `src/kras/db/migrations/*_audit_event.py` | AC-1.1.1, AC-1.1.3 (exhaustive "no tags, no content" unit), AC-1.1.4 (end-to-end real log; closes trace), AC-1.5.1, AC-1.5.2 | WU2, WU3, WU6, WU7 | `tests/unit/policy/test_default_deny.py`, `test_no_tags_no_content.py` (all permission subsets), `test_audit_event_shape.py`; `tests/integration/api/test_default_deny_suite.py` (every registered route); `tests/integration/audit/test_append_only.py` (UPDATE/DELETE refused); `tests/integration/audit/test_config_audit_e2e.py` |
| WU9 | Keycloak admin-event ingestion, self-grant alerts and access report: ingest admin events into the audit log, detect self-grants, bootstrap exception recorded once, quarterly access report | `src/kras/audit/{keycloak_events.py,alerts.py,access_report.py}`, `docs/runbooks/quarterly-access-review.md` | AC-1.1.5, AC-1.5.3 | WU7, WU8 | `tests/unit/audit/test_self_grant.py`; `tests/integration/audit/test_keycloak_admin_events.py`; `tests/golden/test_access_report.py` (seeded users); documented manual check: quarterly review by the owner |
| WU10 | OpenSearch index definition and analyzer: A1 index creation on pinned version, synonym analyzer (A4 fixture), refresh without re-index, per-index vector dimension tied to model ID | `src/kras/search/{index_a1.json,index_def.py,client.py}`, `docker/opensearch/synonyms/`, `tests/fixtures/opensearch/` | AC-8.1.1, AC-8.1.2, AC-8.1.3, AC-8.1.4 | WU0, WU1, WU4 | `tests/integration/search/test_index_create.py`, `test_analyzer_suite.py`, `test_synonym_refresh.py`, `test_vector_dimension.py`; `tests/golden/test_index_definition.py` |
| WU11 | OpenSearch identity propagation, DLS and compatibility spike: `openid` auth domain with `roles_key`, one role per user with `terms_set` over `required_tags`, API token forwarding, OpenSearch legs of revocation and Administrator tests, recorded spike result | `docker/opensearch/security/{config.yml,roles.yml,roles_mapping.yml}`, `src/kras/search/client.py` (token forwarding), `docs/specs/kras-knowledge/spikes/ac-8.1.5.md` | AC-1.2.3, AC-1.6.1, AC-1.6.4, AC-8.1.5, AC-1.1.2 (OpenSearch leg), AC-1.1.3 (direct OpenSearch leg) | WU7, WU8, WU10 | `tests/unit/search/test_token_forwarding.py`; `tests/integration/search/test_dls_direct.py` (group A/B, non-commercial), `test_two_users_same_request.py`, `test_dls_spike.py` (keyword, vector, entity; k from allowed docs only), `test_admin_no_read.py`, `test_revocation_opensearch.py` |
| WU12 | Pipeline service identity: Postgres and OpenSearch pipeline roles writing only to pipeline tables and indexes, no read on analyses (skeleton table), every write audited, refused for user requests | `src/kras/identity/pipeline.py`, `src/kras/db/migrations/*_pipeline_role.py`, `docker/opensearch/security/roles.yml` (pipeline role) | AC-1.6.3 | WU6, WU8, WU11, WU15 | `tests/unit/identity/test_pipeline_refused_for_users.py`; `tests/integration/identity/test_pipeline_grants.py` (write scope, no analyses read, audited writes) |
| WU13 | Non-commercial entitlement: license-to-`noncommercial-use` tagging (incl. COSMIC-derived), attestation table and grant endpoint, application-only Keycloak group writer, daily reconciliation job | `src/kras/entitlement/{tags.py,attestation.py,keycloak_group.py,reconcile.py}`, `src/kras/db/migrations/*_entitlement.py` | AC-1.7.1, AC-1.7.2, AC-1.7.4 | WU6, WU7, WU8, WU11 | `tests/unit/entitlement/test_tags.py`, `test_reconcile_logic.py` (clock controlled); `tests/integration/entitlement/test_grant_requires_attestation.py`, `test_direct_group_add_removed.py`, `test_withdrawal.py`, `test_noncommercial_visibility.py` |
| WU14 | Safe XML and parser sandbox harness: XML parsing with DTDs and external entities disabled; sandbox with no network and CPU/memory/time, size and decompression limits; quarantine with reason | `src/kras/sandbox/{xml_safe.py,harness.py,quarantine.py}`, `docker/sandbox/`, `tests/fixtures/sandbox/` (XXE, zip bomb, oversize) | AC-2.5.1, AC-2.5.2, AC-2.5.3 | WU0, WU4 | `tests/unit/sandbox/test_xml_safe.py`; `tests/integration/sandbox/test_no_network.py`, `test_limits_quarantine.py` |
| WU15 | Pipeline runner and run manifests: idempotent stages, dead-letter folder with reasons, run manifest stamped via `stamp_record`, writes to MinIO in S3 layout | `src/kras/runner/{runner.py,manifest.py,deadletter.py,objectstore.py}` | AC-11.5.4, AC-11.1.2 (pipeline-run manifest end to end, OC-1) | WU1, WU4 | `tests/unit/runner/test_idempotent.py`, `test_deadletter.py`, `test_manifest_stamp.py`; `tests/golden/test_run_manifest.py` |
| WU16 | Source connectors, Bronze snapshot and license gate: PubMed baseline/updates (with deletions), PubTator, PMC OA file list, ChEMBL, COSMIC, MeSH; fetch records; license allowlist gate with logging; `pubmed-abstract` class with separate abstract tagging | `src/kras/connectors/{pubmed.py,pubtator.py,pmc_oa.py,chembl.py,cosmic.py,mesh.py,license_gate.py}`, `tests/fixtures/sources/` | AC-10.1.4, AC-10.1.13 | WU1, WU14, WU15 | `tests/unit/connectors/test_license_gate.py`, `test_pubmed_abstract_class.py`; `tests/integration/connectors/test_bronze_snapshot.py` (fixture snapshots); `tests/golden/test_import_decisions.py` |
| WU17 | Terminology service, synonym export and KRAS term list: versioned vocabulary loads in Bronze, lookup API (ID, names, synonyms, parents, children, xrefs, orthologs), same-ID synonym file (A4), deterministic term list | `src/kras/terminology/{loader.py,service.py,synonyms.py,termlist.py}` | AC-11.5.1, AC-11.5.2, AC-11.5.3 | WU15, WU16 | `tests/unit/terminology/test_synonyms_same_id.py`; `tests/integration/terminology/test_service_pinned.py`, `test_synonyms_in_analyzer.py`; `tests/golden/test_synonym_file.py`, `test_kras_term_list.py` |
| WU18 | Corpus selection and manifests: Paths 1–3, `kras_mechanism` filter, species detection, control sample (seeded), manifest header and dedup, selection report, Path-2 precision sample | `src/kras/selection/{paths.py,manifest.py,control_sample.py,report.py,precision_sample.py}`, `config/selection.toml` | AC-10.1.1, AC-10.1.2, AC-10.1.5, AC-10.1.6, AC-10.1.7, AC-10.1.8, AC-10.1.9, AC-10.1.14, AC-10.1.15 | WU15, WU16, WU17 | `tests/unit/selection/test_kras_mechanism.py`, `test_paths_seeded.py` (10.1.6–10.1.8, family-level RAS); `tests/golden/test_manifest_rerun.py`, `test_control_sample.py`, `test_selection_report.py`, `test_manifest_header.py`; documented manual check: owner precision judgement (10.1.14 first part) |
| WU19 | Document events daily job: PubMed publication types and Crossref update metadata parsed to document events (recorded responses), stored with source and date | `src/kras/events/{pubmed_types.py,crossref.py,job.py}`, `src/kras/db/migrations/*_document_event.py`, `tests/fixtures/events/` | AC-6.1.1 | WU6, WU12, WU15, WU16 | `tests/unit/events/test_parse_signals.py`; `tests/integration/events/test_daily_job.py`; `tests/golden/test_event_list.py` |
| WU20 | Bedrock wrapper, metering and budgets: single call wrapper with per-call metering, atomic reservation in Postgres, 50/80/100% thresholds, backfill budget gated on `budgets.backfill_approval`, evaluation cost charged to batch budget, monthly cost report | `src/kras/bedrock/{client.py,metering.py,budgets.py,cost_report.py}`, `src/kras/db/migrations/*_budget.py` | AC-10.2.1, AC-10.2.2, AC-10.2.4, AC-9.2.2 (batch-budget charging) | WU1, WU6 | `tests/unit/bedrock/test_metering.py`, `test_reservation.py`, `test_thresholds.py`, `test_backfill_gate.py`, `test_eval_charged_to_batch.py`; `tests/integration/bedrock/test_concurrent_reservations.py`; `tests/golden/test_monthly_cost_report.py` |
| WU21 | Gold-set and evaluation tooling: gold item provenance and adjudication gate, split enforcement, top-20 pooling and Cohen's kappa, bootstrap CIs (fixed seed), two-mode regression gate, nightly evaluation entrypoint | `src/kras/gold/{items.py,splits.py,pooling.py,kappa.py,bootstrap.py,regression_gate.py,eval_job.py}` | AC-9.1.1, AC-9.1.2, AC-9.1.3, AC-9.1.4, AC-9.2.1, AC-9.2.2 (eval job wiring) | WU0, WU1, WU20 | `tests/unit/gold/test_items.py`, `test_splits.py`, `test_pooling_kappa.py` (fixture lists), `test_bootstrap.py`, `test_regression_gate.py`; `tests/golden/test_metric_report.py` |
| WU22 | Cost model: 200-document sample (configurable), provisional JATS/abstract text, tokenizer, cue-word candidate share, `pricing` section version, projections incl. Path-2-only volume | `src/kras/costmodel/{model.py,text.py,tokenizer.py}` | AC-10.1.3 | WU18, WU20 | `tests/unit/costmodel/test_projection.py`; `tests/golden/test_cost_projection.py` (fixture sample, records pricing section version) |

## Order
1. WU1 (this pipeline; minimal pytest setup inside WU1)
2. WU0
3. WU2
4. WU3
5. WU4
6. WU5
7. WU6
8. WU7
9. WU8
10. WU9
11. WU10
12. WU11
13. WU14
14. WU15
15. WU12
16. WU13
17. WU16
18. WU17
19. WU18
20. WU19
21. WU20
22. WU21
23. WU22

Parallelizable: WU0, WU2 and WU3 after WU1; WU5, WU10, WU14, WU20 once their dependencies land. Later units start with `pipeline.py adopt-design --spec docs/specs/kras-knowledge --from pl-20261129-133408-48c829 --unit WUn --task "..."`.

## Traceability
Put `# traces: AC-x.y.z` beside the code and tests for each clause. Check with `/trace docs/specs/kras-knowledge/spec.md`.

ACs shared across units stay open until every listed unit lands: AC-1.1.3 (WU2, WU6, WU8, WU11), AC-1.1.4 (WU1, WU2, WU3; closed by WU8 end-to-end), AC-1.1.2 (WU7, WU11), AC-11.1.2 (WU1, WU15), AC-9.2.2 (WU0, WU20, WU21). Manual checks (AC-1.5.3 schedule, AC-10.1.14 first part, AC-11.4.1, AC-11.4.2) are traced through their runbook and check-log entries.

## Classification per unit
| Unit | python_logic | output_producing |
|---|---|---|
| WU0 | yes | no |
| WU1 | yes | no |
| WU2 | yes | no |
| WU3 | yes | no |
| WU4 | yes | no |
| WU5 | yes | no |
| WU6 | yes | no |
| WU7 | yes | no |
| WU8 | yes | no |
| WU9 | yes | yes |
| WU10 | yes | yes |
| WU11 | yes | no |
| WU12 | yes | no |
| WU13 | yes | no |
| WU14 | yes | no |
| WU15 | yes | yes |
| WU16 | yes | yes |
| WU17 | yes | yes |
| WU18 | yes | yes |
| WU19 | yes | yes |
| WU20 | yes | yes |
| WU21 | yes | yes |
| WU22 | yes | yes |

## Open decisions before each unit
| Before | Decision | Status |
|---|---|---|
| WU1 | Q1 Python version | **Decided 2026-11-29 (owner): Python 3.11 via uv**, `tomllib` from the standard library. |
| WU1 | Q3 strict-schema library | Open. Developer proposes at WU1 start; prefer a standard-library validator (no new dependency) unless pydantic v2 strict is justified and vetted. Either way a custom decimal-string validator is needed. |
| WU0 | Q2 CI system | **Decided 2026-11-29 (owner): local first, GitHub later.** One local check script run before each commit; a GitHub Actions workflow running the same script, used once a remote is added. Secret scanner vetted under the dependency rules. |
| WU4 | Compose fixture | **Decided 2026-11-30 (owner): Compose fixture moved from WU0 to WU4.** The `KRAS_STATE_DIR` named volume is designed with the stack and the app image mount point. |
| WU4 | Container runtime | **Decided 2026-12-05 (owner): Docker Desktop.** The owner installs it; WU4 starts once `docker info` succeeds. |
| WU16, WU18 | OC-3: COSMIC | **Decided 2026-12-05 (owner): COSMIC is out of scope for Phase 0** (no institutional email for registration). No COSMIC connector in WU16. The COSMIC parts of AC-1.7.1 ("COSMIC-derived data") and AC-10.1.15 (COSMIC version in the manifest header) do not apply in Phase 0; the header records COSMIC as `not used`. Non-commercial tagging still applies to CC-BY-NC / CC-BY-NC-SA documents. `design.md` is not edited (its approval hash binds every unit adoption). |
| WU18 | AC-10.1.2 control-sample tolerance | **Decided 2026-12-05 (owner): control sample size is exactly round(0.05 × N)**, drawn with the recorded seed (AC-10.1.15); the test checks the exact count. |
| WU18 | Pilot compound list (`selection.pilot_compounds`) | **Decided 2026-12-05 (owner): direct KRAS inhibitors only** (matches `kras_mechanism`; SOS1/SHP2 and other indirect pathway drugs excluded — their papers still enter via the text/MeSH paths when they mention KRAS). Seed list, approved and clinical, discontinued kept: sotorasib (AMG 510), adagrasib (MRTX849), glecirasib (JAB-21822), fulzerasib (GFH925/IBI351), garsorasib (D-1553), divarasib (GDC-6036), olomorasib (LY3537982), calderasib (MK-1084), elironrasib (RMC-6291), BI 1823911, D3S-001, zoldonrasib (RMC-9805), daraxonrasib (RMC-6236), HRS-4642, ASP3082, INCB161734, opnurasib (JDQ443), MRTX1133. WU16/WU18 reconcile it against ChEMBL (mechanism target KRAS, max phase ≥ 1); the owner reviews additions and removals before the list is written to `config/selection.toml`. Statuses reflect knowledge to mid-2026 and are verified at reconciliation. |
| WU20, WU22 | Bedrock price table (`pricing`) | **Decided 2026-12-05 (owner):** at WU20 start, current us-west-2 prices for the chosen models are taken from AWS pricing documentation, recorded with date and source, and approved by the owner before they enter `config/pricing.toml`. Until then the table stays empty and WU20/WU22 refuse to run on it. |
| WU15, WU16 | Bulk storage on the network share | **Decided 2026-12-05 (owner):** raw source downloads (PubMed baseline and updates, PubTator, ChEMBL, MeSH, PMC OA file list) go to `raw/` and archives (manifest snapshots, Postgres dumps, old Bronze exports) go to `archive/` under the owner's NAS share, mounted locally at `/Volumes/home/pipeline_storage` (SMB 3.1.1, 1.6 TiB free, reached over Wi-Fi; measured 2026-12-05: write ≈46 MB/s, mkdir/rename/fsync/flock all work). MinIO (Bronze), Postgres, OpenSearch, Keycloak and `KRAS_STATE_DIR` stay on local disk and Docker volumes (network storage is too slow/unsafe for databases, and the design requires a named volume for state). Both locations are config keys under `operations` (raw-download path, archive path), not hard-coded. WU16 refuses to download unless the share is mounted at the configured path (so data never silently lands in an empty local mount point). The share carries public literature only — no credentials or sensitive data (transport encryption is off). Owner may add the share to Login Items to reconnect at login; Ethernet is recommended for the first full PubMed load. |
| Phase 1 | Entity-candidate confidence threshold | **Decided 2026-12-05 (owner):** keep the provisional 0.5 (unused in Phase 0); calibrate from the WU21 gold-set evaluation before Phase 1 uses it. |
| WU6, WU7, WU8 | Postgres migration tool, JWT/OIDC library, API framework; Phase 0 API endpoint list for the AC-1.1.1 suite | Open; vetted options proposed at each unit's start (owner agreed 2026-12-05). |

## Accepted findings and follow-ups (WU1, pipeline pl-20261129-133408-48c829)

Accepted by the owner on 2026-11-29 for the WU1 commit; tracked here until closed.

| Item | Source | Severity | Disposition |
|---|---|---|---|
| git calls in `vcs.py` honour repo-local config (`core.fsmonitor`, filter drivers) and discover repositories above `config/`; a planted `.git/config` could run a command at loader start | Security review | Medium | Done in pl-20261129-193254-b032ca (hardening flags, ceiling and toplevel check, signature-program neutralisation, marker-writing regression tests) |
| Third repo-config route to program execution: partial-clone lazy fetch (`remote.<n>.promisor` + `uploadpack` / ssh `core.sshCommand`, with a tree object deleted) run by `git log -- <file>` | QA review round 2 | High | Done in pl-20261129-193254-b032ca. OWNER DECISION 2026-11-29: close the class with a default-deny allowlist of repo-local config (not key by key), checked before any object/index read; `include.*`, `config.worktree` and object alternates also refused; `GIT_NO_LAZY_FETCH`, `protocol.allow=never`, `GIT_OPTIONAL_LOCKS=0` kept as belt and braces |
| pytest 8.4.2: CVE-2025-71176 / GHSA-6w46-j5rx-g56g (`/tmp/pytest-of-{user}`; local-user DoS or privilege gain), fixed in 9.0.3; dev-only | pip-audit (orchestrator) | — | Done in pl-20261129-193254-b032ca (pytest 9.0.3) |
| Check-then-use race: the repo-config gate runs once, so someone with write access to the git dir can swap config or `info/attributes` between the gate and the later git commands within one run. `--attr-source` does not cover `info/attributes` (confirmed on git 2.54); the gate refuses it instead | QA review round 3 | Low | Residual, accepted |
| `assume-unchanged` / `skip-worktree` index bits in an attacker-writable repo can still make git misreport `config/` as clean: `verified` is a claim made by the repository, not an attestation | QA review (pl-20261129-193254-b032ca) | Low | Residual, accepted |
| Check-then-open race in `_read_toml` (use `O_NOFOLLOW` + `fstat` + bounded read) | Security review | Low | Follow-up |
| Deep nesting / >4300-digit integers raise `RecursionError`/`ValueError` instead of `ConfigError` (still fail closed) | Security review | Low | Follow-up |
| `Str` allows Unicode `Cf` characters (bidi, zero-width) in role names and `approved_by` | Security review | Low | Follow-up; WU2 covers role names |
| `identity` accepts control characters; WU3 file sink must JSON-encode every field | Security review | Low | Follow-up / WU3 requirement |
| Secret-key rule misses hyphenated names (`api-key`) | Security review | Low | Follow-up |
| `.gitignore` lacks `.env.*`; hatchling build backend not hash-locked | Security review | Low | Follow-up |
| `build-stamp.json` read without size cap or symlink check; revision is self-declared | Security review | Info | Follow-up / document |
| QA stage overridden by the owner after the 4-run limit (round 5 loader path guard not QA-reviewed; covered by mutation run 3 and security review) | Pipeline | — | Recorded override |
| Mutation survivors G9/G10: loader guard with a relative or symlinked config root (fails closed) | Mutation run 3 | — | Optional test in follow-up |
| Reviewer roles cannot run `uv run` / `.venv/bin/python` (harness `bash_allowlist.py`), so QA/mutation/security relied on orchestrator-executed tests | Pipeline | — | Owner decision on harness allowlist |
| `GIT_CEILING_DIRECTORIES` is ineffective if the project path contains `:` (toplevel `samefile` check still rejects foreign repos) | Security review, pl-20261129-193254-b032ca | Low | Follow-up (optional): treat git as unavailable when the ceiling path contains `os.pathsep` |
| `_note_failure` logs git's first stderr line raw (may include repo paths or control characters) | Security review, pl-20261129-193254-b032ca | Low | Follow-up (optional): log `repr()` or strip non-printables |
| detect-secrets default filename filters skip paths containing `swagger`, lock files (`poetry.lock`, `package-lock.json`) and some extensions (`.lock`, `.css`, `.svg`, `.map`, `.sum`, `.prefs`, `.iml`), so a secret there passes as clean; `tools/secret_scan.py` docstring wrongly says the fixture dir is the only exclusion | Security review, pl-20261130-063923-52691c (WU0) | Medium | Accepted by the owner for the WU0 commit (2026-12-05); follow-up light pipeline: disable those filters (`--disable-filter ...heuristic.is_swagger_file`, `...is_lock_file`, review `is_non_text_file`), regression tests, fix docstring |
| `tools/secret_scan.py` prints file names verbatim (a name containing a newline can inject fake log lines; exit code still correct) | Security review, WU0 | Low | Same follow-up: escape control characters |
| `tools/secret_scan.py` decodes `git ls-files -z` strictly; a non-UTF-8 file name raises a traceback (fails closed) | Security review, WU0 | Low | Same follow-up: clear error, exit 2 |
| GitHub Actions pinned by tag, not commit SHA | Security review, WU0 | Medium | Accepted by the owner (TODO); must be done before the first remote run and before `id-token: write` (WU5 checklist) |
| A deleted or truncated `config-events.jsonl` with `activations.jsonl` intact is not detected; the next start emits nothing and the audit history silently restarts empty (documented in docs/runbooks/config-state.md as a Phase 0 limitation) | Security review, pl-20261205-105921-d1018a (WU3) | Medium | Accepted by the owner for the WU3 commit (2026-12-05); follow-up light pipeline: under the lock, require every `explained_by` idempotency key of the last activation record to be present in the audit file, else refuse with `StoreCorrupt` (moving the audit file aside then needs an explicit flag); update the runbook |
| `KRAS_STATE_DIR` ancestors not checked; `config/` and `audit/` not re-checked at open time (O_NOFOLLOW covers the leaf only); hard links (`st_nlink > 1`) not rejected | Security review, WU3 | Low | Same follow-up: open relative to checked directory fds, reject `st_nlink != 1`, warn on a non-sticky ancestor writable by another uid |
| State files read fully into memory with no size cap; the reader re-parses the audit file per call | Security review, WU3 | Low | Same follow-up: size cap → `StoreCorrupt`, or parse once per startup |
| CLI prints a traceback on unexpected errors (e.g. a non-dict JSON line raises TypeError instead of `StoreCorrupt`) | Security review and mutation run 2, WU3 | Low | Same follow-up: map non-dict lines to `StoreCorrupt`; CLI catch-all prints `refused: internal error: <type>` and exits 1 |
| Mutation survivors (non-critical): no fsync of the state root after creating `config/`/`audit/`; `append_line` single non-final newline case; `"deny"` decision untested end to end | Mutation run 2, WU3 | — | Same follow-up: add the tests |

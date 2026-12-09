# Local Docker stack

What you need to know: this directory holds the hardened local stack (OpenSearch with the security plugin, Postgres with RDKit, Keycloak in production mode, an S3-compatible object store, and the app image). Everything is pinned by tag **and** sha256 digest, every published port is bound to `127.0.0.1`, state lives on named Docker volumes, and every secret comes from a gitignored `.env`.

## Start, check, stop

Run from the repository root.

```bash
cp .env.example .env                      # fill every value (generate each with: openssl rand -hex 24)
docker/certs/generate.sh                  # local CA and certificates into docker/certs/out (gitignored)
docker compose -f docker/compose.yaml --env-file .env --profile app up -d --build
uv run --locked python -m kras.startup.cli --project kras --env-file .env   # exit 0 = all startup checks pass
docker compose -f docker/compose.yaml --env-file .env --profile app down    # add -v to delete the volumes (data loss)
```

Compose stops with a message naming the variable when a `.env` value is empty. `.env.example` lists the names only.

## Images

Chosen and verified on 2026-12-05 with the local docker CLI only. All have an arm64 variant (Docker Desktop on Apple silicon).

| Component | Image (tag and digest) | Why |
| --- | --- | --- |
| OpenSearch | `opensearchproject/opensearch:2.19.6@sha256:be67c71b8d0e5edf1e9825145501c0136c3b8221206e1ce782ce17b04d0280b5` (image created 2026-10-15) | The design pins 2.19+. 2.19.6 is the newest 2.19.x patch that exists (2.19.7 not found). A 3.x line exists but the document-level-security spike (WU11) is specified against 2.19, so we stay on the newest patch of it |
| Postgres + RDKit | `postgres:16@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a`, plus `postgresql-16-rdkit` (PGDG package 202503.1-5.pgdg13+1, Debian 13) installed by `docker/postgres/Dockerfile` | Official image, official package, no obscure third-party image |
| Keycloak | `quay.io/keycloak/keycloak:26.8@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3` (image created 2026-11-19) | Newest 26.x found (26.9 not found; 27.0 not found). Built with `kc.sh build` (`KC_DB=postgres`) and started with `start --optimized` |
| Object store | `chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d` (image created 2026-11-30, Apache-2.0, source github.com/seaweedfs/seaweedfs) | Owner decision 2026-12-05: replaces MinIO, whose community images are no longer distributed (`quay.io/minio/minio` and `minio/minio` are not pullable; the remaining `quay.io/minio/aistor/minio` is under a commercial licence). The digest is the multi-arch index digest, also reachable as `:latest` on the day it was checked |
| App base | `python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34` (image created 2026-11-24) | The project requires Python 3.11 (`requires-python = ">=3.11,<3.12"`) and has no runtime dependencies |

To upgrade an image: pull the new tag, read its digest (`docker buildx imagetools inspect <image>:<tag>`), change tag and digest together, update this table, and run `scripts/check.sh --integration`.

## Hardening (what the startup checks enforce)

| Clause | What | Where |
| --- | --- | --- |
| AC-11.4.3 | No OpenSearch demo configuration, found by name and by fingerprint: the demo installer and the stock `opensearch-security` directory are deleted from the image, `DISABLE_INSTALL_DEMO_CONFIG=true`, our own certificates and security files, no `admin/admin`. The admin password hash is rendered at container start from `OPENSEARCH_ADMIN_PASSWORD`, so the repository holds no credential or hash | `docker/opensearch/` |
| AC-11.4.4 | Published ports bind to `127.0.0.1` only | `docker/compose.yaml` |
| AC-11.4.4 | Keycloak `start --optimized` (never `start-dev`), plain HTTP off, TLS certificate and key, Postgres on another host (`postgres`). The check reads entrypoint and command together (`--opt value` and `--opt=value`), looks for `http-enabled` in `conf/keycloak.conf`, `KC_HTTP_ENABLED` and `JAVA_OPTS`, and probes the plain HTTP port (8080, plus any configured) from inside the container | `docker/keycloak/`, `docker/compose.yaml` |
| AC-11.4.4 | The API reaches OpenSearch and Keycloak over `https://`; both services refuse plain HTTP; certificates chain to the local CA and match the host names in the API URLs (`opensearch`, `keycloak`) | `docker/certs/`, `src/kras/startup/checks.py` |
| AC-11.4.4 | The object store requires S3 authentication: an unsigned request is refused, the keys come from `.env`, are at least 16 and 32 characters and are not a known default, and requests signed with common default keys are refused. SeaweedFS's master, volume server and filer (and their gRPC ports) listen on the container's loopback only, the object store sits on its own `objects` network shared only with the app, and the check fails if any other port listens beyond loopback or another service shares the network. This is the SeaweedFS form of the "MinIO has no default credentials" clause (owner decision 2026-12-05) | `src/kras/startup/checks.py` |
| AC-0.6.4 | The app image pre-creates `/var/lib/kras` owned by uid 10001 (mode 0700); the `kras-state` named volume inherits it. See `docs/runbooks/config-state.md` | `docker/app/Dockerfile` |

Sizing for a 6 GB Docker Desktop VM: OpenSearch heap 1 GB (container limit 2 GB), Keycloak heap 512 MB (limit 1 GB), Postgres 768 MB, object store 768 MB, app 256 MB.

## Container hardening

Every service has `no-new-privileges` and `cap_drop: [ALL]` (the `x-hardening` anchor in `compose.yaml`). Added back: Postgres gets `CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID` because its entrypoint fixes data-directory ownership and drops to the `postgres` user. The object store and the app run with a read-only root filesystem and a `/tmp` tmpfs; the object store runs as the image's `seaweed` user. OpenSearch (writes its rendered security files and logs under its install directory), Keycloak and Postgres keep a writable root filesystem: making them read-only needs per-image tmpfs maps that were not worth the risk for a local fixture.

## Object store isolation

SeaweedFS runs master, volume server, filer and S3 gateway in one process. The master, volume and filer HTTP and gRPC APIs have no authentication of their own, so they are bound to `127.0.0.1` inside the container (`-ip.bind=127.0.0.1`) and only the S3 gateway listens on the network (`-s3.ip.bind=0.0.0.0`); the Iceberg and Lance catalog ports are switched off. SeaweedFS JWT signing was not added: the master hands a write token to anyone who can call it, so once those APIs are unreachable the tokens add nothing, and signing does not cover gRPC.

Residual: the S3 gateway's own gRPC port (18333) listens on the network with the gateway and has no authentication; only the app shares that network, and the app already holds the S3 keys. Closing it needs gRPC mutual TLS (`security.toml` `[grpc]` with certificates from `docker/certs/`), which is left to the unit that gives the app a real object-store client.

## Pipeline runner on the object store

The runner (`kras.runner`) writes outputs, dead letters and manifests with `If-None-Match: *`. The pinned SeaweedFS answers 412 for an existing key (checked by `tests/integration/runner/test_runner_on_seaweedfs.py::test_if_none_match_on_an_existing_key`), so an object is not replaced. Precondition: run one writer per stage at a time; the guarantee rests on that server behaviour, so re-check the test when the SeaweedFS image pin changes.

## Parser sandbox (WU14)

`docker/sandbox/Dockerfile` builds the image the parser sandbox harness (`kras.sandbox.harness`) starts, one throw-away container per input: `docker build -f docker/sandbox/Dockerfile -t kras/sandbox:dev .` (build context is `src/` only). It uses the same pinned `python:3.11-slim` digest as the app image (a unit test keeps the two equal), runs as uid 10001 and has no entry point but `kras.sandbox.guest`.

The harness, not the Dockerfile, applies the isolation: `--pull never` (build the image first; an unbuilt tag fails with `SandboxUnavailable` instead of being pulled from Docker Hub, where `kras/sandbox` is not ours), `--network none`, read-only root, `cap_drop ALL`, `no-new-privileges`, memory (no swap), pids and CPU limits, a `noexec` tmpfs, and only the input file mounted (read-only). The one optional second mount is a read-only directory of parser code: `DockerSandbox(code_dir=...)` mounts it at `/sandbox/code`, where the guest appends it to `sys.path` so `package.module:function` parsers outside the image can be imported (the integration tests use it for `tests/fixtures/sandbox/parsers`). Without `code_dir` there is no second mount. The ID of the image that ran is in `SandboxResult.image_id` and in each quarantine record's `observed["image_id"]`. On macOS this is the Docker Desktop VM's kernel enforcing it; a container or VM escape is out of scope. Wall-clock is enforced by the host killing the container. Quarantine records go to the object store under `quarantine/<stage>/<run_id>/`.

## Things to know

- **Recreate an old `objectstore-data` volume.** The object store now runs as the image's `seaweed` user with a read-only root filesystem. A volume created by an earlier build that ran as root is owned by root and the store then fails with `permission denied`. Remove it and let compose create a fresh one (this deletes the stored objects): `docker compose -f docker/compose.yaml --env-file .env down` then `docker volume rm kras_objectstore-data`, then `up -d` again. Fresh volumes inherit the image's ownership of `/data`.
- The object store listens on plain HTTP on the `objects` network and on `127.0.0.1` on the host. AC-11.4.4 requires TLS only between the API, OpenSearch and Keycloak.
- The OpenSearch healthcheck reads the admin password from a mode 0600 netrc file that the entrypoint writes inside the container (`/tmp/healthcheck.netrc`), so it is not on a command line. The password is still in the container environment and, for a moment while it is hashed, in the arguments of `hash.sh`; both are visible only to someone who can already exec into the container.
- Keycloak ranks an environment variable above `conf/keycloak.conf`, so `http-enabled=true` in a mounted conf has no effect while `KC_HTTP_ENABLED=false` is set (as in `compose.yaml`). The check still reports the conf line (conservative: the setting would take effect if the variable were removed), and the live port probe reports what actually listens.
- The OpenSearch demo certificate fingerprints in `checks.py` are those of `opensearchproject/opensearch:2.19.6`. Older releases shipped other demo certificates; they are caught by name only. On an image upgrade, re-extract the fingerprints (start the stock image with the demo installer and hash `esnode.pem`, `kirk.pem` and `root-ca.pem`).
- OpenSearch reads its security configuration into the cluster once, on first start. Changing `OPENSEARCH_ADMIN_PASSWORD` later does not change the stored hash; delete the `opensearch-data` volume (a fresh pilot) or run `securityadmin.sh` with the admin certificate.
- Keycloak and OpenSearch keys are mounted from `docker/certs/out` as read-only single files; the CA key is never mounted.
- Data for the document-level security spike (WU11), Postgres roles and RLS (WU6) and the Keycloak realm (WU7) are added by those units; this unit only provides the hardened services.

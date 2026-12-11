# Local certificates

What you need to know: `generate.sh` creates a local CA and the certificates for OpenSearch (node and admin), Keycloak, Postgres and the API. Keys are written only to `docker/certs/out/`, which is gitignored. Nothing here is a demo certificate; the stack's startup check fails if OpenSearch serves one (AC-11.4.3).

## Generate

```bash
docker/certs/generate.sh            # writes docker/certs/out/, keeps an existing CA
openssl verify -CAfile docker/certs/out/ca.pem docker/certs/out/keycloak.pem
```

Needs only `openssl` (OpenSSL 3 or a recent LibreSSL). The output directory is mode 0700. Private keys are mode 0600, except the two that a container mounts: `opensearch-node-key.pem` and `keycloak-key.pem` are 0644, because the container user (uid 1000) does not own the host file and could not read it at 0600. The CA key, the OpenSearch admin key and the API key are never mounted and stay 0600. Keep `out/` on the workstation only.

| File | Used by |
| --- | --- |
| `ca.pem`, `ca-key.pem` | Trust anchor and signing key (the CA key is never mounted into a container) |
| `opensearch-node.pem`, `opensearch-node-key.pem` | OpenSearch HTTP and transport TLS (names `opensearch`, `localhost`, `127.0.0.1`) |
| `opensearch-admin.pem`, `opensearch-admin-key.pem` | Admin client certificate for `securityadmin.sh` (DN `CN=kras-os-admin,O=KRAS local stack`) |
| `keycloak.pem`, `keycloak-key.pem` | Keycloak HTTPS (names `keycloak`, `localhost`, `127.0.0.1`) |
| `api.pem`, `api-key.pem` | The API's server and client certificate |
| `postgres.pem`, `postgres-key.pem` | Postgres server certificate (names `postgres`, `localhost`, `127.0.0.1`; server auth only). Clients connect with `sslmode=verify-full` against `ca.pem`. The key stays 0600: the Postgres entrypoint starts as root, reads it, and installs a copy only the postgres user can read |

## Existing CA

With an existing CA (`ca.pem` and `ca-key.pem`), `generate.sh` keeps it and issues only the leaf certificates that are missing, so a leaf added by a later release (such as `postgres`) appears without changing what the other services trust. If everything exists it does nothing. If `ca.pem` exists without `ca-key.pem`, the script exits 1 and changes nothing. Leaf serial numbers are random.

Clients trust the stack by pointing at `ca.pem` (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, curl `--cacert`). Never disable verification.

## Rotate or regenerate

Leaf certificates last 365 days and the CA 1095 days (`KRAS_CERT_DAYS`, `KRAS_CA_DAYS`).

1. To rotate leaves only, keep `ca.pem` and `ca-key.pem`, delete the two files of each leaf to replace (for example `postgres.pem` and `postgres-key.pem`), and run `docker/certs/generate.sh`. It issues the missing leaves under the same CA. To replace everything, including the CA, run `KRAS_CERTS_FORCE=1 docker/certs/generate.sh`.
2. Restart the services: `docker compose -f docker/compose.yaml --env-file .env restart opensearch postgres keycloak`. After a new CA, Keycloak and every client must restart to trust it.
3. If the DNs changed (they do not with this script), update `plugins.security.nodes_dn` and `authcz.admin_dn` in `docker/opensearch/opensearch.yml` and rebuild the image.
4. Run the startup checks: `uv run --locked python -m kras.startup.cli --project kras --env-file .env`.

A suspected key leak: regenerate everything (step 1) and restart, then rotate the passwords in `.env`.

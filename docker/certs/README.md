# Local certificates

What you need to know: `generate.sh` creates a local CA and the certificates for OpenSearch (node and admin), Keycloak and the API. Keys are written only to `docker/certs/out/`, which is gitignored. Nothing here is a demo certificate; the stack's startup check fails if OpenSearch serves one (AC-11.4.3).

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

Clients trust the stack by pointing at `ca.pem` (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, curl `--cacert`). Never disable verification.

## Rotate or regenerate

Leaf certificates last 365 days and the CA 1095 days (`KRAS_CERT_DAYS`, `KRAS_CA_DAYS`).

1. `KRAS_CERTS_FORCE=1 docker/certs/generate.sh` creates a new CA and new leaves. To rotate leaves only, keep `ca.pem` and `ca-key.pem`, delete the leaf files, and run the script with a temporary output directory, then copy the new leaves in.
2. Restart the services: `docker compose -f docker/compose.yaml --env-file .env restart opensearch keycloak`.
3. If the DNs changed (they do not with this script), update `plugins.security.nodes_dn` and `authcz.admin_dn` in `docker/opensearch/opensearch.yml` and rebuild the image.
4. Run the startup checks: `uv run --locked python -m kras.startup.cli --project kras --env-file .env`.

A suspected key leak: regenerate everything (step 1) and restart, then rotate the passwords in `.env`.

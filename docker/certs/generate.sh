#!/usr/bin/env bash
# Create a local CA and the server/client certificates for the local stack (AC-11.4.3).
#
#   docker/certs/generate.sh [OUT_DIR]      default OUT_DIR: docker/certs/out (gitignored)
#   KRAS_CERTS_FORCE=1 docker/certs/generate.sh   new CA and new leaves, replacing everything
#
# With an existing CA (ca.pem and ca-key.pem) only the missing leaf certificates are issued.
#
# Needs only `openssl`. Private keys are written only under OUT_DIR, which is gitignored;
# nothing in this script contains a secret. See docker/certs/README.md for rotation.
set -euo pipefail
umask 077

here="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:-$here/out}"
days_ca="${KRAS_CA_DAYS:-1095}"
days_leaf="${KRAS_CERT_DAYS:-365}"

# An existing CA is kept. Leaf certificates that are missing are issued from it, so a leaf added
# in a later release (the Postgres one) appears without replacing the CA the other services
# already trust. To replace a leaf, delete its two files and run this again.
reuse_ca=0
if [ -f "$out/ca.pem" ] && [ "${KRAS_CERTS_FORCE:-0}" != "1" ]; then
  if [ ! -f "$out/ca-key.pem" ]; then
    echo "generate.sh: $out has ca.pem but no ca-key.pem; set KRAS_CERTS_FORCE=1 to regenerate" >&2
    exit 1
  fi
  reuse_ca=1
fi

mkdir -p "$out"
chmod 0700 "$out"
work="$(mktemp -d "${TMPDIR:-/tmp}/kras-certs.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# --- local CA (key stays in OUT_DIR so leaf certs can be re-issued; keep it off shared drives)
if [ "$reuse_ca" = "0" ]; then
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:${KRAS_CA_BITS:-3072} -out "$out/ca-key.pem" 2>/dev/null
  openssl req -x509 -new -key "$out/ca-key.pem" -sha256 -days "$days_ca" \
    -subj "/O=KRAS local stack/CN=KRAS local CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$out/ca.pem"
fi

issued=0
# leaf <name> <subject CN> <SAN list> <extendedKeyUsage>; skipped when both files exist
leaf() {
  local name="$1" cn="$2" san="$3" eku="$4"
  if [ "$reuse_ca" = "1" ] && [ -f "$out/$name.pem" ] && [ -f "$out/$name-key.pem" ]; then
    return 0
  fi
  issued=$((issued + 1))
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:${KRAS_LEAF_BITS:-2048} -out "$out/$name-key.pem" 2>/dev/null
  openssl req -new -key "$out/$name-key.pem" -subj "/O=KRAS local stack/CN=$cn" -out "$work/$name.csr"
  {
    echo "basicConstraints=critical,CA:FALSE"
    echo "keyUsage=critical,digitalSignature,keyEncipherment"
    echo "extendedKeyUsage=$eku"
    [ -n "$san" ] && echo "subjectAltName=$san"
    echo "subjectKeyIdentifier=hash"
    echo "authorityKeyIdentifier=keyid"
  } > "$work/$name.ext"
  openssl x509 -req -in "$work/$name.csr" -CA "$out/ca.pem" -CAkey "$out/ca-key.pem" \
    -set_serial "0x$(openssl rand -hex 15)" -sha256 -days "$days_leaf" \
    -extfile "$work/$name.ext" -out "$out/$name.pem" 2>/dev/null
}

# OpenSearch node: server + client (transport layer uses it in both roles). RID:1.2.3.4.5.5 is
# the OpenSearch node-certificate OID.
leaf opensearch-node "opensearch.kras.local" \
  "DNS:opensearch,DNS:localhost,IP:127.0.0.1,RID:1.2.3.4.5.5" "serverAuth,clientAuth"
# OpenSearch admin client certificate (securityadmin.sh only; never a server).
leaf opensearch-admin "kras-os-admin" "" "clientAuth"
# Keycloak HTTPS.
leaf keycloak "keycloak.kras.local" "DNS:keycloak,DNS:localhost,IP:127.0.0.1" "serverAuth"
# The API (server certificate and client certificate for calls to the other services).
leaf api "api.kras.local" "DNS:api,DNS:localhost,IP:127.0.0.1" "serverAuth,clientAuth"
# Postgres (server certificate). Clients connect with sslmode=verify-full, so the names are
# the compose service name (the app, Keycloak's JDBC) and the host-side loopback names (tests).
leaf postgres "postgres.kras.local" "DNS:postgres,DNS:localhost,IP:127.0.0.1" "serverAuth"

# Permissions. Certificates are public (0644). Private keys are 0600 (owner only) except the two
# that a container user must read through a read-only bind mount: the OpenSearch node key (uid
# 1000) and the Keycloak key (uid 1000) do not own the host file, so 0600 would lock them out.
# Those two stay 0644; OUT_DIR itself is 0700, so on the host only you can reach them. The CA
# key, the OpenSearch admin key and the API key are never mounted into a container. The
# Postgres key is mounted but stays 0600: the Postgres entrypoint starts as root, reads it, and
# installs a copy that only the postgres user can read (Postgres refuses a key that others can).
container_readable_keys="opensearch-node-key.pem keycloak-key.pem"
chmod 0644 "$out"/*.pem
chmod 0600 "$out"/*-key.pem
for k in $container_readable_keys; do chmod 0644 "$out/$k"; done
if [ "$reuse_ca" = "1" ] && [ "$issued" = "0" ]; then
  echo "generate.sh: $out already holds a CA and every certificate; set KRAS_CERTS_FORCE=1 to regenerate" >&2
elif [ "$reuse_ca" = "1" ]; then
  echo "generate.sh: kept the CA and issued $issued missing certificate(s) in $out"
else
  echo "generate.sh: wrote CA and certificates to $out"
fi

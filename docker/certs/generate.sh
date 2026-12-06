#!/usr/bin/env bash
# Create a local CA and the server/client certificates for the local stack (AC-11.4.3).
#
#   docker/certs/generate.sh [OUT_DIR]      default OUT_DIR: docker/certs/out (gitignored)
#   KRAS_CERTS_FORCE=1 docker/certs/generate.sh   regenerate even if files exist
#
# Needs only `openssl`. Private keys are written only under OUT_DIR, which is gitignored;
# nothing in this script contains a secret. See docker/certs/README.md for rotation.
set -euo pipefail
umask 077

here="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:-$here/out}"
days_ca="${KRAS_CA_DAYS:-1095}"
days_leaf="${KRAS_CERT_DAYS:-365}"

if [ -f "$out/ca.pem" ] && [ "${KRAS_CERTS_FORCE:-0}" != "1" ]; then
  echo "generate.sh: $out already holds a CA; set KRAS_CERTS_FORCE=1 to regenerate" >&2
  exit 0
fi

mkdir -p "$out"
chmod 0700 "$out"
work="$(mktemp -d "${TMPDIR:-/tmp}/kras-certs.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# --- local CA (key stays in OUT_DIR so leaf certs can be re-issued; keep it off shared drives)
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:${KRAS_CA_BITS:-3072} -out "$out/ca-key.pem" 2>/dev/null
openssl req -x509 -new -key "$out/ca-key.pem" -sha256 -days "$days_ca" \
  -subj "/O=KRAS local stack/CN=KRAS local CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out "$out/ca.pem"

# leaf <name> <subject CN> <SAN list> <extendedKeyUsage>
leaf() {
  local name="$1" cn="$2" san="$3" eku="$4"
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
    -CAcreateserial -CAserial "$work/ca.srl" -sha256 -days "$days_leaf" \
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

# Permissions. Certificates are public (0644). Private keys are 0600 (owner only) except the two
# that a container user must read through a read-only bind mount: the OpenSearch node key (uid
# 1000) and the Keycloak key (uid 1000) do not own the host file, so 0600 would lock them out.
# Those two stay 0644; OUT_DIR itself is 0700, so on the host only you can reach them. The CA
# key, the OpenSearch admin key and the API key are never mounted into a container.
container_readable_keys="opensearch-node-key.pem keycloak-key.pem"
chmod 0644 "$out"/*.pem
chmod 0600 "$out"/*-key.pem
for k in $container_readable_keys; do chmod 0644 "$out/$k"; done
echo "generate.sh: wrote CA and certificates to $out"

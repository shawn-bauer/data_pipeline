#!/bin/sh
# Install the server certificate and key where Postgres will read them, then hand over to the
# image's own entrypoint. Runs as root (the image's entrypoint drops to the postgres user).
#
# Compose mounts the certificate and key read-only under /run/kras-tls. Postgres refuses a key
# that is readable by group or others unless root owns it, and a bind mount keeps the host
# owner and mode, so the key is copied (not linked) to a directory only postgres can read.
set -eu

src=/run/kras-tls
dst=/var/lib/postgresql/tls

for f in postgres.pem postgres-key.pem; do
  if [ ! -r "$src/$f" ]; then
    echo "kras-postgres-entrypoint: $src/$f is missing; run docker/certs/generate.sh" >&2
    exit 1
  fi
done

install -d -m 0700 -o postgres -g postgres "$dst"
install -m 0644 -o postgres -g postgres "$src/postgres.pem" "$dst/server.crt"
install -m 0600 -o postgres -g postgres "$src/postgres-key.pem" "$dst/server.key"

exec docker-entrypoint.sh "$@"

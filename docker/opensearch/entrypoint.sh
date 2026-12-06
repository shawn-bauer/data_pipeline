#!/usr/bin/env bash
# Render the admin password hash from the environment, then hand over to the image entrypoint.
# The hash exists only inside the container; the repository holds no credential or hash.
set -euo pipefail

: "${OPENSEARCH_ADMIN_PASSWORD:?OPENSEARCH_ADMIN_PASSWORD must be set (from .env)}"
sec=/usr/share/opensearch/config/opensearch-security
tools=/usr/share/opensearch/plugins/opensearch-security/tools

hash="$(OPENSEARCH_JAVA_HOME=/usr/share/opensearch/jdk bash "$tools/hash.sh" -p "$OPENSEARCH_ADMIN_PASSWORD" | tail -n 1)"
case "$hash" in
  '$2'*) ;;
  *) echo "kras-opensearch-entrypoint: could not hash the admin password" >&2; exit 1 ;;
esac
# Single quotes: bcrypt hashes contain `$`.
sed "s|__ADMIN_HASH__|${hash}|" "$sec/internal_users.yml.tmpl" > "$sec/internal_users.yml"

# The compose healthcheck authenticates through this netrc file (mode 0600, inside the
# container), so the password never appears on a command line that `ps` or `docker top` shows.
case "$OPENSEARCH_ADMIN_PASSWORD" in
  *[[:space:]]*) echo "kras-opensearch-entrypoint: the admin password must not contain whitespace" >&2; exit 1 ;;
esac
( umask 077; printf 'machine localhost login admin password %s\n' "$OPENSEARCH_ADMIN_PASSWORD" > /tmp/healthcheck.netrc )
unset OPENSEARCH_ADMIN_PASSWORD
exec /usr/share/opensearch/opensearch-docker-entrypoint.sh "$@"

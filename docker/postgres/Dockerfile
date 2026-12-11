# Postgres 16 with the RDKit cartridge from the PGDG package in the official image's Debian.
# Pinned by digest; see docker/README.md.
FROM postgres:16@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-rdkit \
 && rm -rf /var/lib/apt/lists/*

COPY --chmod=0755 init-wu4/ /docker-entrypoint-initdb.d/
# TLS (WU6): the entrypoint installs the certificate and key, pg_hba.conf refuses plain text.
COPY --chmod=0755 entrypoint.sh /usr/local/bin/kras-postgres-entrypoint.sh
# The directory is made explicitly: COPY would create it with the mode of --chmod (0644, no
# search bit), which the postgres user could not enter.
RUN install -d -m 0755 /etc/kras
COPY --chmod=0644 pg_hba.conf /etc/kras/pg_hba.conf
ENTRYPOINT ["kras-postgres-entrypoint.sh"]
CMD ["postgres"]

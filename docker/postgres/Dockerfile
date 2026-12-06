# Postgres 16 with the RDKit cartridge from the PGDG package in the official image's Debian.
# Pinned by digest; see docker/README.md.
FROM postgres:16@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-rdkit \
 && rm -rf /var/lib/apt/lists/*

COPY --chmod=0755 init-wu4/ /docker-entrypoint-initdb.d/

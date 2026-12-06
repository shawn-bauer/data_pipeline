# Application image. It pre-creates the KRAS_STATE_DIR mount point owned by the service uid so
# that a named volume mounted there inherits that ownership on first use (AC-0.6.4,
# docs/runbooks/config-state.md). The loader never creates KRAS_STATE_DIR itself.
# Build context: the repository root (see docker/compose.yaml).
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

ARG KRAS_UID=10001
ARG KRAS_GID=10001
RUN groupadd --gid "${KRAS_GID}" kras \
 && useradd --uid "${KRAS_UID}" --gid "${KRAS_GID}" --no-create-home --shell /usr/sbin/nologin kras \
 && install -d -o "${KRAS_UID}" -g "${KRAS_GID}" -m 0700 /var/lib/kras

ENV KRAS_STATE_DIR=/var/lib/kras \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/kras/src

COPY src/ /opt/kras/src/
USER kras
VOLUME ["/var/lib/kras"]
CMD ["python", "-m", "kras.config.cli", "--help"]

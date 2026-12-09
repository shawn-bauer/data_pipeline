# Parser sandbox image (WU14, AC-2.5.2, AC-2.5.3). Runs kras.sandbox.guest for ONE input per
# container; the harness (kras.sandbox.harness) starts it with --network none, a read-only root,
# cap_drop ALL, no-new-privileges, memory/pids/cpu limits and the input bind-mounted read-only.
# Base: the same python:3.11-slim digest as docker/app/Dockerfile (a unit test keeps them equal).
# Build context: the repository root; only src/ is sent (docker/sandbox/Dockerfile.dockerignore).
#   docker build -f docker/sandbox/Dockerfile -t kras/sandbox:dev .
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

ARG KRAS_UID=10001
ARG KRAS_GID=10001
RUN groupadd --gid "${KRAS_GID}" kras \
 && useradd --uid "${KRAS_UID}" --gid "${KRAS_GID}" --no-create-home --shell /usr/sbin/nologin kras \
 && install -d -o root -g root -m 0755 /sandbox

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/kras/src

COPY src/ /opt/kras/src/
USER kras
WORKDIR /sandbox
ENTRYPOINT ["python", "-P", "-m", "kras.sandbox.guest"]

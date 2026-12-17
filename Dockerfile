# syntax=docker/dockerfile:1

FROM python:3.12-slim-bookworm AS build

ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --index-url "${PIP_INDEX_URL}" --upgrade pip \
 && /opt/venv/bin/pip install --index-url "${PIP_INDEX_URL}" .

FROM python:3.12-slim-bookworm AS runtime

ARG DEBIAN_MIRROR=mirrors.tencent.com
ARG VERSION=dev
ARG COMMIT=none
ARG DATE=unknown

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    if [ -n "${DEBIAN_MIRROR}" ]; then \
      for f in /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources; do \
        if [ -f "$f" ]; then sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g" "$f"; fi; \
      done; \
    fi; \
    apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tini tzdata \
 && useradd --system --create-home --home-dir /home/sie --shell /usr/sbin/nologin sie \
 && mkdir -p /opt/sie /data /backup \
 && chown -R sie:sie /data /backup

COPY --from=build /opt/venv /opt/venv

WORKDIR /opt/sie
COPY migrations ./migrations
COPY rules ./rules
COPY config ./config
COPY prompts ./prompts
COPY README.md LICENSE .env.example ./
COPY docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SIE_DB_PATH=/data/sie.db \
    SIE_BACKUP_DIR=/backup \
    SIE_MIGRATIONS_DIR=/opt/sie/migrations \
    SIE_RULES_DIR=/opt/sie/rules \
    SIE_CONFIG_DIR=/opt/sie/config \
    SIE_PROMPTS_DIR=/opt/sie/prompts

LABEL org.opencontainers.image.title="Signal Intelligence Engine" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${COMMIT}" \
      org.opencontainers.image.created="${DATE}"

USER sie

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["worker", "--poll", "30"]

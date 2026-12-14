# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
# Build from the repository root:  docker build -f deploy/Dockerfile -t rmt:latest .
# Every image the build pulls (the syntax frontend above, both FROM images, the uv binaries) is pinned by the digest of
# its multi-arch index, so amd64 and arm64 builds keep working; the tag only records where the digest came from.
# To update one:  docker buildx imagetools inspect node:22-alpine  (the first "Digest:").

# ---------------------------------------------------------------- stage 1: web UI
FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------------------------------------------------------------- stage 2: API + static UI
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /uvx /bin/
WORKDIR /app

# Dependencies first (cached layer), then the application itself.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
RUN uv sync --frozen --no-dev
COPY --from=frontend /build/dist /app/static
COPY deploy/healthcheck.py /app/healthcheck.py

# uid/gid 999 (the first system id Debian hands out, pinned so it cannot drift): the k8s manifests run as 999 and give
# their volume to group 999 (runAsUser / fsGroup), and existing /data volumes keep their owner.
RUN groupadd --system --gid 999 rmt && useradd --system --uid 999 --gid rmt --home-dir /app --shell /usr/sbin/nologin rmt \
    && mkdir -p /data && chown -R rmt:rmt /data /app
USER rmt

# The commit this image is built from, shown next to the version (startup banner, `python -m app --version`,
# Settings → About). Declared this late so a new commit only rebuilds the layers below.
#   docker build -f deploy/Dockerfile --build-arg RMT_GIT_SHA=$(git rev-parse HEAD) -t rmt:latest .
ARG RMT_GIT_SHA=dev
ENV PATH="/app/.venv/bin:$PATH" \
    RMT_DATA_DIR=/data \
    FRONTEND_DIST=/app/static \
    TLS_ENABLED=true \
    API_PORT=8000 \
    HOST=0.0.0.0 \
    RMT_GIT_SHA=$RMT_GIT_SHA
VOLUME ["/data"]
# 8443: admin Web UI + management API (HTTPS) · 8000: dedicated inference API (/v1 only) · 8080: admin listener when TLS_ENABLED=false
EXPOSE 8443 8000 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["python", "/app/healthcheck.py"]
CMD ["python", "-m", "app"]

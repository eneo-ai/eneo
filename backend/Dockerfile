ARG APP_VERSION=0.0.0-dev
ARG APP_REVISION=unknown
# web-build bundles the Vite app. A stack that leaves WEB_APP_ENABLED off (the
# Svelte E2E) passes no-web-app and skips that build.
ARG WEB_APP_STAGE=web-build

FROM python:3.11-slim-bookworm AS builder

# uv is copied in at a pinned version, on the same base as the final stage. The
# uv images that bundle Debian bookworm stopped at 0.9.30, so their floating tag
# no longer follows uv releases.
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /uvx /bin/

# Install system dependencies
RUN apt-get update && apt-get install -y ffmpeg libmagic1 && rm -rf /var/lib/apt/lists/*

# Set uv optimizations
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Copy dependency files for optimal layer caching
COPY pyproject.toml uv.lock ./

# Create venv and install dependencies only (optimal caching)
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv venv /app/.venv && \
    uv sync --frozen --no-dev --no-editable --no-install-project

# Copy application code
COPY . .

# Install the project itself
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable

# The Vite app served by FastAPI when WEB_APP_ENABLED is enabled.
# Build from the repository root with the required named frontend context:
# docker buildx build --build-context web=./frontend backend
FROM node:22.24.0-bookworm-slim AS web-build
ARG BUILDKIT_SBOM_SCAN_STAGE=true
COPY --from=oven/bun:1.4.4 /usr/local/bin/bun /usr/local/bin/bun
WORKDIR /repo

# Frozen workspace installation needs every member manifest and its patches.
COPY --from=web package.json bun.lock ./
COPY --from=web apps/web-next/package.json apps/web-next/package.json
COPY --from=web apps/web/package.json apps/web/package.json
COPY --from=web apps/docs-site/package.json apps/docs-site/package.json
COPY --from=web packages ./packages
COPY --from=web patches ./patches
RUN bun install --frozen-lockfile --ignore-scripts

COPY --from=web apps/web-next ./apps/web-next
WORKDIR /repo/apps/web-next
ARG APP_VERSION
ARG APP_REVISION
RUN bun run --cwd /repo/packages/widget-loader build
RUN mkdir -p /repo/packages/widget-loader/releases
RUN npm run build:vite

FROM python:3.11-slim-bookworm AS no-web-app
RUN mkdir -p /repo/apps/web-next/dist /repo/apps/web-next/node_modules/.cache \
    && echo '{}' > /repo/apps/web-next/node_modules/.cache/vite-bundle-report.json
RUN mkdir -p /repo/packages/widget-loader/dist /repo/packages/widget-loader/releases

FROM ${WEB_APP_STAGE} AS web-app

# Production stage
FROM python:3.11-slim-bookworm

# Install runtime dependencies. The runtime installs nothing, so apt goes once they are in.
RUN apt-get update && apt-get install -y ffmpeg libmagic1 && rm -rf /var/lib/apt/lists/* \
    && apt-get purge -y --allow-remove-essential --auto-remove apt

# Copy the Python environment and application from the builder
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app /app
COPY --from=web-app /repo/apps/web-next/dist /app/web-dist
COPY --from=web-app /repo/packages/widget-loader/dist /app/widget-loader/dist
COPY --from=web-app /repo/packages/widget-loader/releases /app/widget-loader/releases
# Browser tests resolve chunks from this exact build. Keep the map outside
# web-dist so module metadata is not served by the web app.
COPY --from=web-app /repo/apps/web-next/node_modules/.cache/vite-bundle-report.json /app/web-bundle-report.json

# Use the locked SDK's registry at startup and its beta header rules on the
# first Claude call. Neither should depend on live GitHub access.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TIKTOKEN_CACHE_DIR=/tiktoken \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=True

# Reuse the locked wheel's cache files even when tiktoken runs first. Leave
# out __init__.py so /tiktoken cannot shadow the installed Python package.
RUN --network=none mkdir -p "$TIKTOKEN_CACHE_DIR" && \
    ln -s /app/.venv/lib/python*/site-packages/litellm/litellm_core_utils/tokenizers/[0-9a-f]* "$TIKTOKEN_CACHE_DIR/"

# OTel service version — pass --build-arg OTEL_SERVICE_VERSION=<version> at
# build time so it surfaces as resource.service.version in every log line and
# span. CI passes the release tag / branch-sha here. Defaults to "unknown" for
# local builds that don't supply it.
ARG OTEL_SERVICE_VERSION=unknown
ENV OTEL_SERVICE_VERSION=${OTEL_SERVICE_VERSION}

WORKDIR /app

# Run as unprivileged user
USER 1000

# Check both first-use paths in fresh processes, with runtime permissions.
RUN --network=none python -IB -c "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base')" && \
    python -IB -c "import litellm; assert litellm.token_counter(model='gpt-4o', text='test') == 1"

CMD ["sh", "-c", "./run.sh"]
ARG APP_VERSION
ARG APP_REVISION
ENV APP_VERSION=${APP_VERSION} APP_REVISION=${APP_REVISION}

# Use BuildKit's bundled frontend to avoid a separate docker/dockerfile pull.
ARG NODE_IMAGE=node:22-alpine
ARG PYTHON_IMAGE=python:3.12-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.21
ARG RUNTIME_IMAGE=python_with_uv

FROM ${UV_IMAGE} AS uv_source

FROM ${NODE_IMAGE} AS web
WORKDIR /app/apps/web
COPY apps/web/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY apps/web/ ./
RUN npm run build

FROM ${PYTHON_IMAGE} AS python_with_uv
COPY --from=uv_source /uv /usr/local/bin/uv

# A Python image with uv preinstalled can replace the default preparation stage.
FROM ${RUNTIME_IMAGE} AS runtime
ENTRYPOINT []
WORKDIR /app
RUN useradd --uid 10001 --create-home xuntu \
    && mkdir /app/data \
    && chown xuntu /app/data
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src/ ./src/
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy uv sync --frozen --no-dev
COPY --from=web /app/apps/web/dist ./apps/web/dist
USER xuntu
EXPOSE 8010
HEALTHCHECK --interval=30s --timeout=8s --retries=3 \
    CMD [".venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/api/health', timeout=6)"]
CMD [".venv/bin/uvicorn", "xuntu.main:app", "--host", "0.0.0.0", "--port", "8010"]

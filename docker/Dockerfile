# Build from repository root. Keep GPU dependencies out of the application image.
FROM node:24.11.1-bookworm-slim@sha256:48abc13a19400ca3985071e287bd405a1d99306770eb81d61202fb6b65cf0b57 AS frontend
WORKDIR /build/frontend
RUN npm install --global pnpm@10.33.2
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
COPY definitions/ /build/definitions/
RUN pnpm run build -- --logLevel warn

FROM ghcr.io/astral-sh/uv:0.11.9@sha256:6b6fa841d71a48fbc9e2c55651c5ad570e01104d7a7d701f57b2b22c0f58e9b1 AS uv
FROM python:3.12.10-slim-bookworm@sha256:fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db AS runtime-base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    APP_ROOT=/app \
    FRONTEND_DIST=/app/frontend/dist \
    DATA_ROOT=/app/var \
    PATH="/app/backend/.venv/bin:$PATH"
COPY --from=uv /uv /uvx /usr/local/bin/
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN uv sync --locked --no-dev
# Playwright's bundled Node requires libatomic before it can install browsers.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && uv run --no-sync python -m playwright install-deps chromium \
    && rm -rf /var/lib/apt/lists/*
ARG PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
RUN PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=120000 \
    uv run --no-sync python -m playwright install --no-shell chromium \
    && chmod -R a+rX /opt/browsers
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/var \
    && chown app:app /app/var

# Cache the CUDA/PyTorch layer independently of application code and model weights.
FROM runtime-base AS embedding-dependencies
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --group image-embedding

FROM runtime-base AS runtime
COPY backend/app/ ./app/
COPY backend/migrations/ ./migrations/
COPY backend/alembic.ini ./
COPY definitions/ /app/definitions/
COPY --from=frontend /build/frontend/dist/ /app/frontend/dist/
RUN uv run --no-sync python -X utf8 -m app.cli check-templates
USER app:app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM embedding-dependencies AS textbook-worker
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1
COPY --from=runtime /app/backend/app/ ./app/
COPY --from=runtime /app/definitions/ /app/definitions/
COPY --from=runtime /app/frontend/dist/ /app/frontend/dist/
USER app:app
CMD ["python", "-m", "app.cli", "textbook-worker"]

# Preserve the lightweight application as the default docker build target.
FROM runtime AS application

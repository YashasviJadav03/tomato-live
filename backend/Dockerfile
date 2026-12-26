# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.11.26 AS uv
FROM python:3.12-slim-bookworm AS base

FROM base AS dependencies
COPY --from=uv /uv /bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev

FROM base AS runtime
ARG RELEASE_SHA=development
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RELEASE_REVISION=${RELEASE_SHA}
WORKDIR /app
RUN groupadd --gid 10001 tomato && useradd --uid 10001 --gid tomato --no-create-home tomato
COPY --from=dependencies /app/.venv .venv
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
USER tomato
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers", "--timeout-graceful-shutdown", "5"]

FROM node:22-bookworm-slim AS web-build
WORKDIR /web
COPY --from=web package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY --from=web index.html tsconfig.json vite.config.ts ./
COPY --from=web src ./src
RUN npm run build

FROM runtime AS release
COPY --from=web-build /web/dist /opt/tomato-web
ENV TOMATO_WEB_ROOT=/opt/tomato-web

FROM runtime AS development

# syntax=docker/dockerfile:1

# ── Build stage: install the app and its dependencies into a virtualenv with uv ─────────────
FROM python:3.12.15-slim-trixie@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704 AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.24 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# 1) Dependencies only: this layer is reused until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# 2) The application itself, installed as a regular (non-editable) package.
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ── Runtime stage: no uv, no build tools, runs as a non-root user ──────────────────────────
FROM python:3.12.15-slim-trixie@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704 AS runtime

RUN groupadd --system app && useradd --system --gid app --no-create-home app
WORKDIR /app

# Files stay owned by root: the app can read its code but cannot modify it.
COPY --from=build /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# 0.0.0.0 inside the container; Compose publishes the port on 127.0.0.1 only.
CMD ["uvicorn", "--factory", "vectapilot_api.main:create_app", "--host", "0.0.0.0", "--port", "8000"]

# Python base (both FROM lines above; at the end so the line numbers cited elsewhere hold): by
# digest, both stages on one, its release the one in .python-version (ledger N18: the local run,
# CI and the images run one CPython release; OpenSSL, SQLite and expat here are Debian's).
# `python:3.12.15-slim-trixie`'s multi-arch index digest, read 2026-12-22 by sofia-frontend from
# Docker Hub's tag API and `docker buildx imagetools inspect`, which agree. Bump by hand, with
# every file CLAUDE.md's Environment section names; tests/test_python_pin.py and CI's `api image`
# job (the image's interpreter against the runtime stage's tag) catch a partial bump.

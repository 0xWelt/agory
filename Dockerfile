# syntax=docker/dockerfile:1
FROM ghcr.io/voidzero-dev/vite-plus:1.12.0 AS terminal
WORKDIR /app
COPY --chown=vp:vp web/package.json web/package-lock.json ./
RUN vp env default node@26 && vp install --frozen-lockfile
COPY --chown=vp:vp web/ ./
RUN vp run build

FROM python:3.14-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY LICENSE PACKAGE.md ./
COPY src/agory/ ./src/agory/
COPY --from=terminal /app/dist/ ./src/agory/static/
RUN uv sync --locked --no-dev --no-editable

FROM python:3.14-slim
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=builder /app/.venv /app/.venv
RUN useradd --uid 10001 --create-home --home-dir /data agory
WORKDIR /data
USER agory
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=3s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health',timeout=2).read()"]
ENTRYPOINT ["agory"]
CMD ["serve", "--host", "0.0.0.0", "--db", "/data/agory.sqlite3"]

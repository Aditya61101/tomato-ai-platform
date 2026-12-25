FROM ghcr.io/astral-sh/uv:0.12.5 AS uv
FROM python:3.13.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache
ENV PATH="/app/.venv/bin:$PATH"
COPY tomato ./tomato
COPY platform_mcp/gateway_model.py ./platform_mcp/gateway_model.py
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001:10001
EXPOSE 8000

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --all-extras --no-install-project
COPY src ./src
COPY evals ./evals
RUN uv sync --frozen --no-dev --all-extras

RUN useradd --create-home --uid 1000 app && mkdir -p /results && chown app /results
USER app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["wikipulse-mcp", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]

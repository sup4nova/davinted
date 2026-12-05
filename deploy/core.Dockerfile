# Core: API + worker. Build context = repository root.
FROM python:3.12-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app/core
COPY core/pyproject.toml core/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY core/src ./src
RUN uv sync --frozen --no-dev

FROM python:3.12-slim
# Node + Claude Code CLI for the claude-cli LLM backend (token from `claude setup-token`)
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm tini libheif1 && rm -rf /var/lib/apt/lists/* \
 && npm install -g @anthropic-ai/claude-code && npm cache clean --force
RUN useradd -m -u 1000 app
COPY --from=build /app /app
COPY db /app/db
ENV PATH="/app/core/.venv/bin:$PATH" AUTOLISTER_CONFIG=/app/config.yaml PYTHONUNBUFFERED=1
WORKDIR /app/core
USER app
ENTRYPOINT ["tini", "--"]
CMD ["autolister", "serve", "--host", "0.0.0.0", "--port", "8100"]

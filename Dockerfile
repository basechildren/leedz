FROM node:26-slim AS console
WORKDIR /web
COPY console/package.json console/pnpm-lock.yaml ./
# Node 26 ships without corepack, so install the exact pnpm named in packageManager.
RUN npm install --global "$(node -p 'require("./package.json").packageManager')"
RUN pnpm install --frozen-lockfile
COPY console/ ./
RUN pnpm run build

FROM python:3.15-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY --from=console /web/dist ./src/leadpulse/static
RUN uv sync --frozen --no-dev --no-editable
ARG GIT_SHA=dev
ENV GIT_SHA=$GIT_SHA PATH="/app/.venv/bin:$PATH"
RUN useradd --create-home app && mkdir /app/.leadpulse && chown app /app/.leadpulse
USER app
CMD ["sh", "-c", "exec uvicorn leadpulse.api:app --host 0.0.0.0 --port ${PORT:-8080}"]

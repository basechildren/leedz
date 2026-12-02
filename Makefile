.PHONY: ui dev up down logs test lint format bench
ui:
	cd console && pnpm install --frozen-lockfile && pnpm run build
dev: ui
	uv run uvicorn leedz.main:app --host 127.0.0.1 --port 8010
up:
	docker compose up -d --build
down:
	docker compose down
logs:
	docker compose logs -f api
test:
	uv run pytest
lint:
	uv run ruff check . && uv run ruff format --check . && uv run pyright
	cd console && pnpm run lint
format:
	uv run ruff format . && uv run ruff check --fix .
bench:
	uv run python scripts/benchmark.py

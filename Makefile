# LeadPulse: every common task starts here. Run `make help` for the list.
.DEFAULT_GOAL := help
.PHONY: help install ui dev up down logs test lint format bench handbooks demo-personas

help: ## List available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-14s %s\n", $$1, $$2}'

install: ## Install Python (uv) and console (pnpm) dependencies
	uv sync
	cd console && pnpm install --frozen-lockfile

ui: ## Build the console into console/dist
	cd console && pnpm install --frozen-lockfile && pnpm run build

dev: ui ## Run the API + local workers on http://127.0.0.1:8010 without Docker
	uv run uvicorn leadpulse.api:app --host 127.0.0.1 --port 8010

up: ## Start the Docker stack: API :8010, Mailpit :8025, Redis
	docker compose up -d --build

down: ## Stop the Docker stack (data stays in the leadpulse-state volume)
	docker compose down

logs: ## Follow the API container logs
	docker compose logs -f api

test: ## Run the Python test suite
	uv run pytest

lint: ## Ruff, Pyright and oxlint
	uv run ruff check . && uv run ruff format --check . && uv run pyright
	cd console && pnpm run lint

format: ## Auto-format and auto-fix Python code
	uv run ruff format . && uv run ruff check --fix .

bench: ## Burst benchmark; results in .leadpulse/benchmark/
	uv run python scripts/benchmark.py

handbooks: ## Regenerate the synthetic handbook PDFs
	uv run python scripts/make_handbooks.py

demo-personas: ## Submit the persona sample emails to the running stack (make up first)
	uv run python scripts/demo_personas.py

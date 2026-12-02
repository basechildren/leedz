# LeadPulse: every common task starts here. Run `make help` for the list.
.DEFAULT_GOAL := help
.PHONY: help install ui dev up down logs test lint format bench packets demo-personas e2e gmail-drop voice-up voice-down brand

help: ## List available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-14s %s\n", $$1, $$2}'

install: ## Install Python (uv) and console (pnpm) dependencies
	uv sync
	cd console && pnpm install --frozen-lockfile

ui: ## Build the console into console/dist
	cd console && pnpm install --frozen-lockfile && pnpm run build

dev: ui ## Run the API + local workers on http://127.0.0.1:8010 without Docker
	uv run uvicorn leadpulse.api:app --host 127.0.0.1 --port 8010

up: ## Start the local stack (emulators, api, worker, ...): console :8010, Mailpit :8025
	mkdir -p .leadpulse/mailbox/aspen-court .leadpulse/mailbox/pine-court .leadpulse/mailbox/maple-flats
	docker compose up -d --build --remove-orphans

down: ## Stop the local stack (emulator data is in memory and is discarded)
	docker compose down

logs: ## Follow the api and worker logs
	docker compose logs -f api worker

test: ## Run the Python test suite
	uv run pytest

lint: ## Ruff, Pyright and oxlint
	uv run ruff check . && uv run ruff format --check . && uv run pyright
	cd console && pnpm run lint

format: ## Auto-format and auto-fix Python code
	uv run ruff format . && uv run ruff check --fix .

bench: ## Load test the compose stack with 1 and 4 workers; writes docs/evidence/local-load.md
	uv run python scripts/bench_stack.py --workers 1 4

packets: ## Rebuild the property packets from documents/templates and documents/properties
	uv run python scripts/make_packets.py

demo-personas: ## Submit the persona sample emails to the running stack (make up first)
	uv run python scripts/demo_personas.py

e2e: ## Recreate the stack with failpoints (2 workers) and run the end-to-end tests against it
	mkdir -p .leadpulse/mailbox/aspen-court .leadpulse/mailbox/pine-court .leadpulse/mailbox/maple-flats
	docker compose -f docker-compose.yaml -f docker-compose.e2e.yaml up -d --build --force-recreate --remove-orphans --scale worker=2
	E2E=1 uv run pytest tests/e2e -v

gmail-drop: ## Drop the persona emails into the fake Gmail inbox (picked up by the scheduler)
	uv run python scripts/gmail_drop.py

voice-up: ## Start the stack plus the Gemini Live phone at :8030 (USES VERTEX AI CREDITS)
	mkdir -p .leadpulse/mailbox/aspen-court .leadpulse/mailbox/pine-court .leadpulse/mailbox/maple-flats
	VOICE_MODE=simulated docker compose --profile voice up -d --build --remove-orphans

voice-down: ## Stop the voice service and turn simulated calling off again
	docker compose --profile voice stop voice
	docker compose up -d --remove-orphans

brand: ## Cut the logo mark, favicons and README lockup from documents/brand (needs Pillow via uv)
	uv run --with pillow python scripts/make_brand.py

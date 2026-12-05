.DEFAULT_GOAL := help
.PHONY: help setup install ui dev up down logs \
       cloud-up cloud-down cloud-stop cloud-start cloud-proxy cloud-verify \
       test lint format eval bench worker-sweep packets demo-personas e2e \
       gmail-drop gmail-load brand

help: ## List available commands
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-15s %s\n", $$1, $$2}'

setup: ## Interactive onboarding wizard for local (.env) and Google Cloud (.tfvars)
	uv run leadpulse setup

install: ## Install Python (uv) and console (pnpm) dependencies
	uv sync
	cd console && pnpm install --frozen-lockfile

ui: ## Build the console into console/dist
	cd console && pnpm install --frozen-lockfile && pnpm run build

dev: ui ## Run the API + local SQLite workers on http://127.0.0.1:8010 without Docker
	uv run uvicorn leadpulse.api:app --host 127.0.0.1 --port 8010

up: ## Start the full local Docker stack (auto-configures offline defaults on first run)
	uv run leadpulse up

down: ## Stop the local Docker stack cleanly
	uv run leadpulse down

logs: ## Follow the local api and worker logs
	docker compose logs -f api worker

cloud-up: ## Bootstrap GCP, build/push image, and deploy Cloud Run stack via Terraform
	uv run leadpulse cloud up

cloud-down: ## Tear down Cloud Run / Pub/Sub / Scheduler via Terraform (keeps Firestore & tfstate)
	uv run leadpulse cloud down

cloud-stop: ## Pause Cloud Scheduler jobs to cut idle costs without destroying infra
	uv run leadpulse cloud stop

cloud-start: ## Resume Cloud Scheduler jobs after cloud-stop
	uv run leadpulse cloud start

cloud-proxy: ## Open the private Cloud Run console locally on http://127.0.0.1:8011
	uv run leadpulse cloud proxy

cloud-verify: ## Verify the live Google Cloud deployment end to end
	uv run leadpulse cloud verify

test: ## Run the Python test suite
	uv run pytest

lint: ## Run Ruff, Pyright, and oxlint
	uv run ruff check . && uv run ruff format --check . && uv run pyright
	cd console && pnpm run lint

format: ## Auto-format and auto-fix Python code
	uv run ruff format . && uv run ruff check --fix .

eval: ## Score retrieval, field extraction, and escalation on eval/questions.jsonl
	uv run python scripts/eval.py

bench: ## Load-test the local Compose stack with 1 and 4 workers
	uv run python scripts/bench_stack.py --workers 1 4

worker-sweep: ## Compare SIZE (200) inquiries across 1, 2, 4, and 8 local workers
	uv run leadpulse load sweep --local --size $(or $(SIZE),200)

packets: ## Rebuild property lease packets from documents/templates and documents/properties
	uv run python scripts/make_packets.py

demo-personas: ## Submit persona sample emails to the running API
	uv run leadpulse demo

e2e: ## Recreate stack with failpoints (2 workers) and run Playwright/Compose e2e tests
	mkdir -p $(patsubst documents/properties/%.json,.leadpulse/mailbox/%,$(wildcard documents/properties/*.json))
	docker compose -f docker-compose.yaml -f docker-compose.e2e.yaml up -d --build --force-recreate --remove-orphans --scale worker=2
	E2E=1 uv run pytest tests/e2e -v

gmail-drop: ## Drop persona emails into the fake Gmail mailbox
	uv run leadpulse gmail drop

N ?= 10
gmail-load: ## Import N persona emails into Gmail / fake-gmail (N=10 PROPERTY=...)
	uv run leadpulse gmail load --count $(N) $(if $(PROPERTY),--property $(PROPERTY))

brand: ## Generate logo mark and favicons from documents/brand
	uv run --with pillow python scripts/make_brand.py

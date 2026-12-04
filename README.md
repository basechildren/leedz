<p align="center"><img src="console/public/brand/logo.png" alt="LeadPulse" width="240"></p>

# LeadPulse

[![CI](https://github.com/basechildren/leedz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/basechildren/leedz/actions/workflows/ci.yml)

**Event-Driven Rental Inquiry Processing on Google Cloud**

Vraj Patel · CSCI 5253 Datacenter Scale Computing, Fall 2026

LeadPulse answers lease questions with page-and-section citations, declines fair-housing trait queries, escalates rent/lease exceptions to the property manager, and supports live **Talk to an agent** calls via Gemini Live.

## System at a glance

```mermaid
flowchart LR
    Client["Console / CLI / Gmail"] -->|"POST /api/inquiries"| API["leadpulse-api"]
    Client <-->|"WebSocket audio (optional)"| API
    API -->|"1. Atomic outbox write"| DB["Firestore / SQLite"]
    API -->|"2. Publish task"| Queue["Pub/Sub (leadpulse-tasks)"]
    Queue -->|"3. Push + OIDC"| Worker["leadpulse-worker × N"]
    Worker -->|"4. Claim lease + RAG"| Docs["GCS Lease Packets + Property Details"]
    Worker -->|"5. Reply & summary"| Mail["Capture / Mailpit SMTP / Gmail"]
    API <-->|"Live Voice Tools"| Voice["Gemini Live (Vertex AI)"]
```

## Quickstart

Clone and run **one command** — first-clone interactive onboarding configures `.env` or `terraform.tfvars` automatically:

```sh
git clone https://github.com/basechildren/leedz.git
cd leedz
```

| Environment | Start | Stop | Access |
|---|---|---|---|
| **Local (Docker emulators)** | `make up` | `make down` | Console [127.0.0.1:8010](http://127.0.0.1:8010) · Mailpit [127.0.0.1:8025](http://127.0.0.1:8025) |
| **Local (no Docker / SQLite)** | `make dev` | `Ctrl-C` | Console [127.0.0.1:8010](http://127.0.0.1:8010) |
| **Google Cloud (Terraform)** | `make cloud-up` | `make cloud-down` | `make cloud-proxy` → [127.0.0.1:8011](http://127.0.0.1:8011) |

Re-run `make setup` anytime to switch offline demo mode vs. Gemini/Voice or customize your GCP project.

## Key commands

```sh
make help          # List all Make targets
make setup         # Interactive local & cloud configuration wizard
make up / down     # Clean local Compose startup / shutdown
make cloud-up      # Bootstrap Terraform, build/push amd64 image, deploy Cloud Run
make cloud-down    # Destroy Cloud Run / Pub/Sub / Scheduler (keeps Firestore & tfstate)
make cloud-stop    # Pause Cloud Scheduler jobs without tearing down infra
make cloud-verify  # Verify deployed GCP resources + smoke inquiry
make test          # Unit + integration tests
make lint          # Ruff, Pyright, and oxlint
make eval          # Retrieval, field extraction & escalation eval (41 questions)
make e2e           # Failpoint recovery + Playwright Compose suite
```

## CLI (`uv run leadpulse`)

```sh
uv run leadpulse submit --key demo-1 --wait
uv run leadpulse list
uv run leadpulse import-eml samples/inquiry.eml --property pine-court
uv run leadpulse demo
```

## Documentation & code map

| Topic | Location |
|---|---|
| Architecture, state machine, RAG & Voice flows | [Architecture](docs/architecture.md) |
| Terraform & Google Cloud deployment | [Cloud Deployment Guide](infra/README.md) |
| Demo property listings & rental notes | [Demo Rentals](docs/demo-rentals.md) |
| Benchmarks, cloud trace, cost & eval evidence | [Evidence](docs/evidence/) |
| Operator console UI | [Console Guide](console/README.md) |
| Python backend & CLI | [src/leadpulse/](src/leadpulse/) |

<p align="center"><img src="console/public/brand/logo.png" alt="LeadPulse" width="240"></p>

# LeadPulse

[![CI](https://github.com/basechildren/leedz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/basechildren/leedz/actions/workflows/ci.yml)

**Event-driven rental inquiry processing on Google Cloud**

Vraj Patel · CSCI 5253 Datacenter Scale Computing, Fall 2026 · individual project

LeadPulse reads a renter's email, answers what the lease covers with page and section citations,
declines fair-housing questions about other residents, and hands decisions it should not make
(rent negotiation, lease changes, tour requests) to the property manager. Prospects can also
use **Talk to an agent** for a live voice conversation in the browser via Gemini Live.

```mermaid
flowchart LR
    Client["Console / CLI / Gmail"] -->|"POST /api/inquiries"| API["leadpulse-api (Cloud Run)"]
    API -->|"1. Save inquiry + outbox in one transaction"| DB["Firestore"]
    API -->|"2. Publish inquiry id"| Queue["Pub/Sub"]
    Queue -->|"3. Authenticated push"| Worker["leadpulse-worker (Cloud Run, 0 to N)"]
    Worker -->|"4. Claim with a lease, search lease packet"| GCS["Cloud Storage (PDFs + BM25 index)"]
    Worker -->|"5. Reply to renter + summary to manager"| Mail["Gmail API / Mailpit / capture"]
    Sched["Cloud Scheduler"] -->|"Sweep every 5 min: republish stuck items"| API
    API <-->|"Voice (optional)"| Voice["Gemini Live (Vertex AI)"]
```

Every accepted inquiry uses a transactional outbox and lease-fenced worker claims (`generation` +
`lease_until`), so failed publishes are retried by the sweep and duplicate Pub/Sub deliveries or
crashed workers never send duplicate emails.

## 1. Run the Demo Locally

The local Docker stack runs the exact same event-driven pipeline against the official Firestore,
Pub/Sub, and Cloud Storage emulators plus Redis and Mailpit. **No Google Cloud account, API keys,
or credits are required.**

**Prerequisites:** Git, [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running),
and [uv](https://docs.astral.sh/uv/getting-started/installation/) (`brew install uv` on macOS).

```sh
git clone https://github.com/basechildren/leedz.git
cd leedz
make up
```

`make up` auto-configures offline defaults on the first run (no prompts), builds the image, and
starts the stack. Once running, open:

| Service | URL |
|---|---|
| LeadPulse console | http://127.0.0.1:8010 |
| Mailpit (captured outbound emails) | http://127.0.0.1:8025 |

### Demo walkthrough

1. Click **New inquiry**, choose **Aspen Court** (or pick any persona from the sample dropdown), and
   send:
   > Hi, I'm Maya. Can I bring my indoor cat? Would the owner consider a lower rent? My budget is
   > $1,800 and I'd like to move in on January 15.
2. Watch the inquiry move live across the **System Map** on the **Load test** tab with step-by-step
   timing.
3. Open the inquiry in **Inbox**: the pet policy answer cites the lease clause (click the citation to
   open the PDF directly on that page), while the rent question waits under **Needs your answer**.
4. Type an answer and click **Send follow-up**, then check **Mailpit** (`http://127.0.0.1:8025`) to
   see both the prospect reply and the manager summary.
5. On **Load test**, run 10 to 200 inquiries (or sweep 1, 2, 4, and 8 workers) to inspect throughput,
   p50/p95/p99 latency, and estimated GCP cost.

Stop the stack anytime with `make down`. Emulator state is stored in memory, so each `make up`
starts clean.

> **Optional modes:** Run `make setup` to enable Vertex AI Gemini extraction or **Talk to an agent**
> voice mode (requires a GCP project and `gcloud auth application-default login`). Without Docker,
> `make dev` runs the API with SQLite and in-process workers on port `8010` (requires `pnpm` for the
> frontend build).

## 2. Run Tests and Evaluation

Unit, integration, lint, and evaluation checks run completely offline with no Docker required:

```sh
make test   # unit and integration test suite
make lint   # Ruff, Pyright, and console oxlint
make eval   # retrieval, extraction, and escalation metrics on 41 labeled questions
```

Docker-based end-to-end failure recovery and scaling benchmarks:

```sh
make e2e    # failure-injection tests on Docker stack (dropped publish, worker crash, uncertain send)
make bench  # local Compose load benchmark comparing 1 vs 4 workers
```

Run `make help` for all Makefile targets, or `uv run leadpulse demo` against the running stack to
submit all 10 sample persona emails via the CLI.

## 3. Cloud Deployment and Report

- **Google Cloud deployment:** See [`infra/README.md`](infra/README.md) for Terraform setup
  (`make cloud-up`), private Cloud Run proxy (`make cloud-proxy`), end-to-end verification
  (`make cloud-verify`), IAM roles, and cleanup (`make cloud-down`).
- **Report and slides:** The final paper and presentation slides are in [`report/`](report/).

## Project Layout

| Path | Contents |
|---|---|
| `src/leadpulse/` | FastAPI app, worker workflow, Firestore/SQLite stores, BM25 retrieval, voice agent, CLI |
| `console/` | React + TypeScript management console (built into the Docker image and served by the API) |
| `infra/` | Terraform (`foundation` and `application`), local nginx config, and cloud deployment guide |
| `documents/` | Property metadata and blank lease templates used by `make packets` |
| `tests/`, `eval/` | Unit, integration, and e2e test suites plus labeled evaluation dataset |
| `scripts/` | Evaluation, benchmarking, packet generation, and brand asset scripts |
| `report/` | Final report (`.docx`, `.pdf`), presentation slides (`.pptx`), and screenshots |

All six demo properties and lease packet values are synthetic. Blank PDF templates in
`documents/templates/` originate from public template sites (RentalLeaseAgreements.com, eSign,
FreeForms). Google Cloud, Gemini, Gmail, and Redis icons belong to their respective owners.

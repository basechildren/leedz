<p align="center"><img src="console/public/brand/logo.png" alt="LeadPulse" width="240"></p>

# LeadPulse

[![CI](https://github.com/basechildren/leedz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/basechildren/leedz/actions/workflows/ci.yml)

**Event-driven rental inquiry processing on Google Cloud**

Vraj Patel · CSCI 5253 Datacenter Scale Computing, Fall 2026 · individual project

The final report and presentation slides are in [`report/`](report/).

LeadPulse reads a renter's email, answers what the lease covers with a page and section
citation, declines fair-housing questions about other residents, and hands anything it shouldn't
decide (a rent discount, a lease change) to the property manager. A renter can also choose
**Talk to an agent** for a live voice conversation in the browser through Gemini Live.

```mermaid
flowchart LR
    Client["Console / CLI / Gmail"] -->|"POST /api/inquiries"| API["leadpulse-api (Cloud Run)"]
    API -->|"1. Save inquiry + outbox in one transaction"| DB["Firestore"]
    API -->|"2. Publish inquiry id"| Queue["Pub/Sub"]
    Queue -->|"3. Authenticated push"| Worker["leadpulse-worker (Cloud Run, 0 to N)"]
    Worker -->|"4. Claim with a lease, search the lease packet"| GCS["Cloud Storage (PDFs + BM25 index)"]
    Worker -->|"5. Reply to renter + summary to manager"| Mail["Gmail API / Mailpit / capture"]
    Sched["Cloud Scheduler"] -->|"Sweep every 5 min: republish anything stuck"| API
    API <-->|"Voice (optional)"| Voice["Gemini Live (Vertex AI)"]
```

An accepted inquiry is never lost: if the publish fails, the scheduled sweep finds the pending
outbox record and publishes it again. Pub/Sub delivers at least once, so the worker claims each
inquiry with a lease and a generation number, and a duplicate push or a crashed worker cannot
send a second email.

## 1. Run it locally (recommended for the demo)

The local stack runs the same code as the cloud, with the official Firestore, Pub/Sub and Cloud
Storage emulators in Docker. It needs no Google account, spends no money and sends no real
email (Mailpit catches every message).

**You need:** Git, [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running),
and [uv](https://docs.astral.sh/uv/getting-started/installation/) (`brew install uv` on a Mac).
uv installs the right Python by itself.

```sh
git clone https://github.com/basechildren/leedz.git
cd leedz
make up
```

The first `make up` asks a few setup questions and writes `.env`. Press Enter to accept the
defaults: an offline demo with rule-based extraction and no voice. Then it builds the image and
starts the stack. When it finishes, open:

| What | Where |
|---|---|
| LeadPulse console | http://127.0.0.1:8010 |
| Mailpit (every email the system sends) | http://127.0.0.1:8025 |

**Try it:**

1. In the console, click **New inquiry**, choose a property such as Aspen Court, and send:
   "Hi, I'm Maya. Can I bring my indoor cat? Would the owner consider a lower rent? My budget is
   $1,800 and I'd like to move in on January 15."
2. The **Load test** page traces the inquiry across the live system map, with the time each step
   took.
3. Open the inquiry in **Inbox**: the pet answer cites the lease clause (click it to open the PDF
   on that page), and the rent question waits under **Needs your answer**.
4. Type an answer and click **Send follow-up**. Check Mailpit for the renter's reply and the
   manager summary.
5. On **Load test**, run 10 to 200 inquiries and watch throughput, p50/p95 latency and an
   estimated cost.

Stop with `make down`. Emulator data is kept in memory, so each `make up` starts fresh.

**Optional features.** Run `make setup` again to switch on Gemini extraction or **Talk to an
agent** (both need a Google Cloud project with Vertex AI and `gcloud auth application-default
login`). Without Docker, `make dev` runs the API with SQLite and in-process workers on the same
port.

## 2. Deploy to Google Cloud

Terraform creates everything in two steps: `infra/foundation` (APIs, a state bucket and an
Artifact Registry repository) and `infra/application` (Firestore, the lease packets in Cloud
Storage, Pub/Sub with a dead-letter topic, two Cloud Run services and Cloud Scheduler).
`make cloud-up` runs both and builds and pushes the image in between.

**You need:** everything from step 1, plus the
[Google Cloud CLI](https://cloud.google.com/sdk/docs/install), Terraform 1.6 or later
(`brew install terraform`), and a Google Cloud project with billing enabled.

```sh
gcloud auth login
gcloud auth application-default login
make setup        # choose "Google Cloud": project, region, your email for console access
make cloud-up     # foundation, image build and push (linux/amd64), application
make cloud-verify # checks IAM, services, packets, Firestore, Pub/Sub, Scheduler, then a test inquiry
```

Both services are private (an unauthenticated request gets 403). To open the console, install
the proxy once with `gcloud components install cloud-run-proxy`, then:

```sh
make cloud-proxy  # console at http://127.0.0.1:8011
```

By default the cloud runs in capture mode with rule-based extraction: emails are built and stored
but not sent, and no model is called. `make setup` can turn on Gemini (`gemini_model`, for example
`gemini-3.1-flash-lite`), Talk to an agent (`talk_to_agent`) and real Gmail delivery
(`gmail_secret`, which also needs `manager_email` and `gmail_test_recipient`). The settings are
saved in `infra/application/terraform.tfvars`.

**Stopping and cleaning up**

| Command | What it does |
|---|---|
| `make cloud-stop` / `make cloud-start` | Pause or resume the Scheduler jobs; nothing else changes |
| `make cloud-down` | Destroy Cloud Run, Pub/Sub and Scheduler; keeps Firestore data and the Terraform state |

If the project already has a `(default)` Firestore database, import it once before
`make cloud-up`:
`cd infra/application && terraform import google_firestore_database.leads "(default)"`.

**Service accounts**

| Account | Roles |
|---|---|
| `leadpulse-api` | `datastore.user`, read on the packet bucket, write on `properties/`, `pubsub.publisher`, `aiplatform.user` when voice is on. To pin worker counts from Load test it also needs `run.developer` on the worker, `iam.serviceAccountUser` on the worker's account and `artifactregistry.reader` on the image repository. Terraform doesn't grant these three, so without them Load test runs on the deployed worker count |
| `leadpulse-worker` | `datastore.user`, read on the packet bucket, `aiplatform.user` when Gemini is on |
| `leadpulse-trigger` | `run.invoker` on both services, used by Pub/Sub push and Cloud Scheduler |
| your account | `run.invoker` on the API only |

## 3. Tests

```sh
make test   # unit and integration tests
make lint   # Ruff, Pyright and oxlint
make eval   # retrieval, field extraction and escalation on 41 labeled questions
make e2e    # failure tests on the Docker stack: dropped publish, crashed worker, uncertain send
make bench  # local load test with 1 and 4 workers
```

`make help` lists every command. `uv run leadpulse --help` lists the CLI, for example
`uv run leadpulse submit --wait` or `uv run leadpulse demo`.

## Project layout

| Path | What's there |
|---|---|
| `report/` | Final report (Word and PDF) and the presentation slides |
| `src/leadpulse/` | FastAPI app, worker workflow, Firestore and SQLite storage, retrieval, voice agent, CLI |
| `console/` | React and TypeScript console, built into the image and served by the API |
| `infra/` | Terraform (`foundation`, `application`) and the local nginx config |
| `documents/` | Property profiles and the blank lease templates the packets are built from (`make packets`) |
| `tests/`, `eval/` | Test suites and the labeled evaluation set |
| `scripts/` | Benchmarks, evaluation and packet tools |

The six demo properties are fictional; every value filled into their lease packets is synthetic.
The blank PDF templates in `documents/templates/` come from public template sites
(RentalLeaseAgreements.com, eSign, FreeForms). The service icons on the system map are Google
Cloud product icons, the Gemini and Gmail marks served by Google, and the Redis logo from Devicon
(MIT); they remain trademarks of their owners.

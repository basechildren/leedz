<p align="center"><img src="console/public/brand/logo.png" alt="LeadPulse" width="240"></p>

# LeadPulse

[![CI](https://github.com/basechildren/leedz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/basechildren/leedz/actions/workflows/ci.yml)

**Event-Driven Inquiry Processing on Google Cloud**

Vraj Patel · Individual project · CSCI 5253 Datacenter Scale Computing, Fall 2026

A renter asks, “Can I bring my indoor cat? Would the owner consider a lower rent?”
LeadPulse looks up the pet clause in the selected property's lease, cites its page and section,
and sends the rent exception to the manager. The console shows the original inquiry, answers,
unresolved questions and delivery history. A record in the outbox lets a worker finish an
accepted inquiry after an interruption.

## Run locally

```sh
git clone https://github.com/basechildren/leedz.git
cd leedz
make up
```

The demo needs Docker with Compose and Make. Open the [inbox](http://127.0.0.1:8010),
select **New inquiry**, choose Aspen Court and submit the example above. The reply cites
**Aspen Court Residential Lease, page 3, §14 Pets**. Open the [Mailpit inbox](http://127.0.0.1:8025)
to inspect the prospect reply and manager summary. Questions the documents don't answer are
listed under **Needs manager** with the reason; type an answer and choose **Send follow-up** to
email the prospect. **Replay as duplicate** returns the same inquiry. The default Compose stack uses local emulators and deterministic extraction.

For Python and console development, install Python 3.15, uv, Node 26 and pnpm 12, then run
`make install`. Run **one** of these profiles on port 8010:

| Command | State and delivery | When to use it |
|---|---|---|
| `make dev` | SQLite in `.leadpulse/`, worker threads, captured email | Edit the API or console with minimal setup |
| `make up` | Firestore and Pub/Sub emulators, separate workers, fake Cloud Storage, Redis and Mailpit | Exercise the same service boundaries as the cloud deployment |
| `make voice-up` | Compose with Talk to an agent in the console | Talk to the Gemini Live agent from the browser. Uses Vertex AI credits. See [Talk to an agent](docs/talk-to-an-agent.md). |

Use `make logs` to follow an inquiry through the API and worker. `make down` stops Compose
and discards in-memory emulator state. `make help` lists the other commands.

### Configuration

Settings come from environment variables or a `.env` file (see `.env.example`). Compose and
Terraform set the rest; these are the ones you are likely to change:

| Variable | Default | Purpose |
|---|---|---|
| `PROFILE` | `local` | `local` uses SQLite and in-process workers; `gcp` uses Firestore and Pub/Sub (also against the emulators) |
| `LLM_BACKEND` | `fake` | `fake` is deterministic; `gemini` uses Vertex AI (set `GEMINI_MODEL`) |
| `DELIVERY_MODE` | `capture` | `capture` stores emails only; `smtp` sends to `SMTP_HOST`; `gmail` uses the Gmail API |
| `CACHE_MODE` | `memory` | Retrieval cache: `memory`, `redis` (with `REDIS_URL`) or `off` |
| `WORKER_THREADS` | `1` | In-process workers for the `local` profile |
| `LEASE_SECONDS` | `120` | How long a worker's claim on an inquiry lasts |
| `STATUS_INTERVAL_SECONDS` | `10` | Minimum seconds between Status checks (they run when the page asks) |
| `STATUS_GRACE_SECONDS` | `60` | A new instance's warm-up: results show as "Warming up" and open no incidents |
| `HANDBOOK_BUCKET` | empty | Cloud Storage bucket with the lease packets; empty reads the bundled packets |

## Submit from the CLI

```sh
uv run leadpulse submit --key demo-1 --wait
uv run leadpulse list
uv run leadpulse import-eml samples/inquiry.eml --property pine-court
```

`--key` becomes the inquiry's stable source ID. The HTTP endpoint also accepts the
`Idempotency-Key` header. A retry returns the original record. Reusing the key for a different
payload returns HTTP 409. Use `leadpulse --help` for the status and maintenance commands.

## Where to make a change

| If you are changing… | Start here |
|---|---|
| Intake, status or HTTP routes | [API](src/leadpulse/api.py), [route modules](src/leadpulse/routes/), [request models](src/leadpulse/models.py) |
| Duplicate handling, retries or email outcomes | [Workflow](src/leadpulse/workflow.py), [storage](src/leadpulse/storage.py), [delivery](src/leadpulse/delivery.py) |
| How a question gets answered | [Answer selection](src/leadpulse/answering.py), [retrieval](src/leadpulse/retrieval.py), [field extraction](src/leadpulse/extraction.py), [Gemini client](src/leadpulse/llm.py) |
| Property details (Properties page), photos, the fair-housing rule | [Property details](src/leadpulse/profiles.py), [fair housing](src/leadpulse/fair_housing.py), [photos](src/leadpulse/photos.py), [console page](console/src/components/PropertyProfiles.tsx) |
| A property or lease packet | Edit [property inputs](documents/properties/) and run `make packets`. The generator builds the PDFs and manifests in [packets](src/leadpulse/packets/). |
| Room subleases, a condo roommate opening or a direct whole-home lease | See the [demo rentals](docs/demo-rentals.md) for rates, room assignments and local rental references. |
| Inbox, documents or service status UI | [Console development guide](console/README.md) |
| Talk to an agent | [Gemini Live session](src/leadpulse/live.py), [voice prompt & tools](src/leadpulse/voice_agent.py), [console audio](console/src/agent.ts), [guide](docs/talk-to-an-agent.md) |
| Runtime settings | [Settings and defaults](src/leadpulse/config.py), [local environment example](.env.example), [Compose overrides](docker-compose.yaml) |

Follow an inquiry from acceptance to acknowledgement in the [architecture guide](docs/architecture.md).
It covers the transaction, queue, worker claim, citation checks and handling of an uncertain send.

## Test and debug

```sh
make test          # Unit and integration tests with local fixtures
make lint          # Ruff, Pyright and oxlint
make ui            # Type-check and build the production console
make eval          # Recall@5, field accuracy and escalation on 41 labeled questions
```

[Evaluation results](docs/evidence/eval.md) are regenerated by `make eval`; a unit test keeps
Recall@5 at or above its first recorded run. CI runs lint, types, tests and the console build on
every push and pull request to `main`.

For a running Compose stack, `make demo-personas` submits all ten [labeled sample emails](samples/personas/expected.json)
through the API. `make gmail-drop` puts them into the fake inbox for scheduled ingestion.

`make e2e` **recreates the stack** with two workers, short leases and fault injection. Use
it to observe a lost publish, an interrupted worker, an uncertain email send, a dead letter and a Redis
outage. `make bench` changes the worker count and writes [local workload results](docs/evidence/local-load.md).
Use a fresh demo stack after these experiments.

The console's **Load test** page runs 10 to 200 tagged inquiries from the browser (or through the
Gmail inbox when it is set up) and shows live throughput, end-to-end p50/p95/p99, a latency line
and the time spent in each stage ([mid-run](docs/evidence/screens/load-test-mid-run.png),
[finished](docs/evidence/screens/load-test-done.png)). Load inquiries always use the deterministic
extractor and captured email, and the inbox hides them unless you untick **Hide load test**.

## Deploy to Google Cloud

The [Terraform deployment guide](infra/README.md) covers authentication, building the image,
applying the two Terraform roots, opening the private console via a local proxy and teardown.
To set it up by hand instead, follow the [gcloud setup guide](infra/manual-setup.md), step by step
with a check after each.
Afterwards, `infra/verify-cloud.sh` checks the whole deployment and runs one smoke inquiry
([what it checks](infra/manual-setup.md#13-verify-everything)).
The course target is `leadpulse-cu` (`825143605547`) in `us-central1`. The
[cloud deployment record](docs/evidence/cloud-run.md) identifies the tested image and revision.
[Cost per 1,000 inquiries](docs/evidence/cost.md): about $0.018 with the deterministic backend and
$0.48 with Gemini 3.1 Flash-Lite, at list prices from measured per-inquiry operation counts.
The default deployment captures email. Gmail, Gemini and voice each require separate configuration.

## Scope

The corpus contains six properties (three with filled lease templates and three sample-packet demos). BM25 searches only the selected property. The worker refers low-confidence matches and exceptions to a manager. Filled checkbox clauses are restated from their selected values. The optional Gmail adapter polls property labels.
The [presentation plan](docs/presentation.md) identifies the demo sequence and which environment
produced each measurement.

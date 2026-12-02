<p align="center"><img src="console/public/brand/logo.png" alt="LeadPulse" width="240"></p>

# LeadPulse: Event-Driven Inquiry Processing on Google Cloud

## Team

- **Vraj Patel** (individual project)
- CSCI 5253 Datacenter Scale Computing, Fall 2026

## Overview

LeadPulse turns free-text rental inquiries ("Can I bring my indoor cat? Would the owner consider a
lower rent?") into two outputs: a reply to the prospect that answers only what the property
lease actually says, citing document, page and clause, and a summary for the property manager that lists
the extracted facts and every question a person still needs to answer. Intake is a small HTTP API
that commits the inquiry and an outbox marker in a single Firestore transaction. Processing is
asynchronous: Pub/Sub pushes a task to a separate Cloud Run worker, which claims the inquiry with
an expiring lease and a generation number, so duplicate deliveries, crashed workers and late
workers cannot double-send mail or overwrite newer work. The same code runs locally against
SQLite, Redis and Mailpit with Docker Compose.

## Architecture

A step-by-step request flow and a table of every component (purpose, why it was chosen, what it
talks to) are in [docs/architecture.md](docs/architecture.md).

```
 browser console / CLI / Gmail label sync
              │  POST /api/inquiries
              ▼
 ┌────────────────────────┐   one transaction    ┌──────────────────────────────┐
 │ leadpulse-api          │ ───────────────────▶ │ Firestore: inquiry document  │
 │ (Cloud Run, FastAPI)   │                      │ + embedded outbox = pending  │
 └────────────────────────┘                      └──────────────────────────────┘
              │ publish after commit (retried by Cloud Scheduler → /ops/sweep every minute)
              ▼
 ┌────────────────────────┐  authenticated push  ┌──────────────────────────────┐
 │ Pub/Sub leadpulse-tasks│ ───────────────────▶ │ leadpulse-worker (Cloud Run) │
 │ dead letter: -dead     │                      │ POST /tasks                  │
 └────────────────────────┘                      └──────────────────────────────┘
                                                               │
     1. claim: generation += 1, lease_until = now + 120 s (transaction)
     2. extract name / budget / move-in (regex, or Gemini on Vertex AI when enabled)
     3. search each question in the property's BM25S index of numbered lease clauses
        (PDF from Cloud Storage; index reused per document version; results cached in Redis)
     4. answer with the best chunk + document/page citation, or send to review (low score,
        rent exception, several topics in one question)
     5. record each delivery as IN_PROGRESS, send, then record SENT / CAPTURED / REVIEW
     6. finish as ANSWERED or ESCALATED, only if this worker still owns the claim
                                                               │
                                     ┌─────────────────────────┴─────────────────────┐
                                     ▼                                               ▼
                          prospect reply (cited quotes)              manager summary (facts +
                                                                     questions needing review)
```

Key properties:

- **Idempotent intake.** The inquiry ID is a hash of the caller's `source_id`. Resubmitting the
  same payload returns the existing record; reusing a `source_id` with different content
  returns `409 Conflict`.
- **Transactional outbox.** The record is written with `outbox: "pending"` in the same
  transaction as the inquiry. Publishing happens after commit; if it fails, the minutely sweep
  republishes it. Pub/Sub redelivery is safe because processing is idempotent.
- **Expiring claim + generation fencing.** A worker may only write while
  `generation` and `lease_until` still match its claim. A worker that has lost its claim gets
  `Busy` (HTTP 503 to Pub/Sub, so the message is retried later) and cannot commit.
- **At-most-once email.** A delivery is marked `IN_PROGRESS` before sending. If a worker
  crashes mid-send, the next worker cannot know whether the mail went out, so it marks that
  delivery `REVIEW` instead of sending a duplicate.
- **Bounded retries.** After 5 claims an inquiry is marked `FAILED`; Pub/Sub sends a message
  to `leadpulse-dead` after 10 delivery attempts.

## Repository layout

```
leedz/
├── Makefile              single entry point for every task (`make help`)
├── README.md             this file
├── docs/architecture.md  request flow, component table, data model, IAM
├── src/leadpulse/        the Python service (one image, two roles: api and worker)
│   ├── api.py            FastAPI app: /api/*, /ops/*, /health (api role); POST /tasks (worker role)
│   ├── workflow.py       intake + outbox, dispatch/sweep, claim with lease + generation, deliveries
│   ├── storage.py        FirestoreStore (cloud) and SQLiteStore (local) with atomic mutate()
│   ├── models.py         properties, Inquiry model, extracted fields
│   ├── retrieval.py      PDF loading, page-aware chunking, BM25S index per property, result cache
│   ├── extraction.py     name / budget / move-in extraction (regex or Gemini)
│   ├── answering.py      answer-or-review decision per sentence, with document/page citations
│   ├── normalization.py  slang/paraphrase map applied to questions before search (kitty → cat)
│   ├── delivery.py       prospect reply + manager summary; capture / SMTP / Gmail sending
│   ├── gmail.py          Gmail API client (send, label-based intake)
│   ├── email_intake.py   email → Inquiry
│   ├── cli.py            `leadpulse` command-line client
│   ├── config.py         settings from environment / .env
│   └── packets/          per-property lease packets (filled PDFs + manifest.json), built by make packets
├── console/              React + TypeScript operator console (see console/README.md)
├── tests/
│   ├── unit/             /health response
│   ├── integration/      workflow, persona and voice tests (SQLite, in-process)
│   └── e2e/              tests against the running Docker stack (`make e2e`)
├── samples/             inquiry.eml, plus personas/*.eml with expected.json (labelled outcomes)
├── documents/           templates/ (the four blank real lease PDFs) and properties/ (synthetic values)
├── scripts/              packet builder, benchmarks, demo, local-stack helpers (run through make)
├── infra/
│   ├── foundation/       Terraform: APIs, state bucket, Artifact Registry
│   ├── application/      Terraform: Firestore, Storage, Pub/Sub, IAM, Cloud Run, Scheduler
│   └── local/            nginx config for the local worker pool
├── Dockerfile            multi-stage build: console (Node) + service (Python, uv)
├── docker-compose.yaml   local stack: api, workers, Pub/Sub/Firestore/GCS emulators, scheduler, ...
└── docker-compose.e2e.yaml  failpoints and short timers for `make e2e`
```

The Python package is `leadpulse`; the GitHub repository is still named `leedz`.

## Prerequisites

| Tool | Version used | Needed for |
|---|---|---|
| Python | 3.15 (`requires-python >= 3.15`) | running and testing locally |
| [uv](https://docs.astral.sh/uv/) | 0.13.9 | Python dependencies (`uv.lock`) |
| Node.js | 26 | building the console |
| pnpm | 11.x | console dependencies (`pnpm-lock.yaml`) |
| Docker Desktop with Compose v2 | Docker 29, Compose 5 | `make up`, building the deploy image |
| Google Cloud SDK (`gcloud`) | 594 | deployment |
| Terraform | >= 1.6, < 2.0 (Google provider ~> 7.0) | deployment |

## Quick start (local, no cloud account or credits)

```bash
git clone https://github.com/basechildren/leedz.git
cd leedz
make install
make up
```

`make up` runs the same topology as Cloud Run, entirely in Docker. The extraction backend is the
deterministic one (`LLM_BACKEND=fake`), and nothing calls Google, Gmail or Twilio.

| Container | Stands in for | Notes |
|---|---|---|
| `api` (`ROLE=api`) | Cloud Run `leadpulse-api` | Console, `/api/*`, `/ops/*` on http://127.0.0.1:8010 |
| `worker` (`ROLE=worker`, scalable) | Cloud Run `leadpulse-worker` | Receives Pub/Sub pushes on `/tasks` |
| `workers` (nginx) | Cloud Run load balancing | Spreads pushes over `worker` replicas |
| `pubsub` (official emulator) | Pub/Sub | `leadpulse-tasks` with a push subscription to the workers, `leadpulse-dead` dead-letter topic; created by the one-shot `init` container (`scripts/local_init.py`) |
| `firestore` (official emulator) | Firestore | The real `FirestoreStore` code path (transactions, outbox, claims) |
| `gcs` (fake-gcs-server) | Cloud Storage | Serves `src/leadpulse/packets/` as `gs://leadpulse-handbooks/packets/local/`; the app reads the lease packets from it exactly as in the cloud |
| `scheduler` | Cloud Scheduler | POSTs `/ops/sweep` (60 s) and `/ops/gmail-sync` (20 s) |
| `fake-gmail` | Gmail API | A mailbox in `.leadpulse/mailbox/<property>/`; the real `Gmail.sync` code reads it (`make gmail-drop`) |
| `redis` | (cache) | Retrieval result cache |
| `mailpit` | Gmail send | Captures every outgoing email at http://127.0.0.1:8025 |

Then, in the console at http://127.0.0.1:8010:

- **Inbox:** inquiries on the left (sender, property, state, time); the selected one on the
  right with the original message, **Answered** (question, quoted clause and a link to the cited
  lease page), **Needs manager**, and collapsible **Pipeline** (received → dispatched to Pub/Sub
  → claimed by a worker → completed) and **Deliveries**. **Details** shows the technical fields
  (BM25 score, chunk id, attempts, outbox), and **Replay as duplicate** resubmits the same input.
- **New inquiry:** pick a property, type a message or fill one from a persona, and submit.
- **Status:** a status page with an overall banner, every service grouped (Application, Google
  Cloud emulated locally, Supporting) with its state, latency, uptime and a 90-check history bar,
  and recent incidents derived from state changes. A small pill in the top bar summarises it. Checks
  run every 10 s in the API; history is kept in memory since the API started.
- **Documents:** each property's lease packet, linked.

Screenshots at 1440×900 are in `docs/evidence/ui/` (`before-*.png` is the previous console).

From the command line:

```bash
uv run leadpulse submit --key demo-1 --wait
uv run leadpulse import-eml samples/inquiry.eml --property pine-court
make demo-personas     # all 10 persona emails through the API, with a results table
make gmail-drop        # the same emails through the fake Gmail inbox and scheduled sync
```

`POST /api/inquiries` is idempotent. Send an `Idempotency-Key` header (or a `source_id` in the
body; email intake uses the Message-ID): retrying with the same key returns the same inquiry and
sends nothing again, and reusing the key for a different message returns 409.

```bash
curl -X POST http://127.0.0.1:8010/api/inquiries -H "Idempotency-Key: demo-42" \
  -H "Content-Type: application/json" \
  -d '{"property_id":"maple-flats","message":"How much is rent?"}'
```

The default message ends `ESCALATED`: the cat question is answered from the Aspen Court
lease ("Aspen Court Residential Lease, p. 3, §14 Pets"), and the rent question goes to the
manager. Both emails appear in Mailpit.

All commands go through the Makefile; `make help` prints this list:

| Command | What it does |
|---|---|
| `make install` | Install Python (uv) and console (pnpm) dependencies |
| `make up` / `make down` | Start / stop the local stack (emulator data lives in memory and is discarded on `down`) |
| `make logs` | Follow the api and worker logs |
| `make test` | Fast suite: unit and integration tests with SQLite, no Docker needed |
| `make e2e` | Recreate the stack with failpoints and two workers, then run `tests/e2e` against it |
| `make bench` | Load test the stack with 1 and 4 workers; writes `docs/evidence/local-load.md` |
| `make demo-personas` | Submit the 10 persona emails to the running stack and print answered/escalated counts |
| `make gmail-drop` | Drop the persona emails into the fake Gmail inbox |
| `make voice-up` / `make voice-down` | Add the simulated phone and Gemini Live agent at http://127.0.0.1:8030 (**uses Vertex AI credits**; see `docs/voice-agent.md`) |
| `make lint` | Ruff lint + format check, Pyright, and oxlint for the console |
| `make format` | Apply Ruff formatting and fixes |
| `make dev` | Run the API without Docker on port 8010 (SQLite, in-process workers; stop `make up` first) |
| `make ui` | Build the console into `console/dist` |
| `make packets` | Rebuild the property lease packets from `documents/templates` and `documents/properties` |

Scale the workers with `docker compose up -d --scale worker=4`. Local secrets, if any, go in
`.env` (gitignored), which every app container reads.

### Failure testing

`FAILPOINTS` (see `src/leadpulse/failpoints.py`) injects faults for inquiries whose `source_id`
contains `fp:<name>`: `publish` (the publish after the Firestore commit is lost),
`crash_mid_processing` (the worker process exits after analysis) and `crash_after_send` (it
exits after handing the email to SMTP, before recording it). `make e2e` enables them, shortens
the claim lease to 4 s and runs:

| e2e test | What it proves |
|---|---|
| Pub/Sub push to worker | API → Firestore → Pub/Sub emulator → nginx → worker; timeline order; one email |
| 10 concurrent duplicates | One inquiry, one Pub/Sub message, one email; changed payload → 409 |
| Lost publish | Outbox stays `pending`; the scheduler's sweep republishes it |
| Worker crash | The claim expires (4 s) and attempt 2 finishes; still one email |
| Uncertain send | The prospect email is marked `REVIEW`, never re-sent |
| Dead letter | A malformed task is rejected 5 times and lands in the dead-letter topic |
| Redis outage | `docker compose stop redis`: System shows it down, inquiries still answer |
| 10 personas | Same results as `expected.json` through the full stack |
| Fake Gmail | A dropped `.eml` is picked up by the scheduled `/ops/gmail-sync` |

## Configuration

Settings are read from environment variables (case-insensitive) and from an optional `.env`
file. Copy `.env.example` to `.env` for local runs; `.env` is gitignored. On Cloud Run, Terraform
sets these variables.

| Variable | Default | Description |
|---|---|---|
| `ROLE` | `api` | `api` serves the console and `/api/*`; `worker` serves only Pub/Sub push at `/tasks` |
| `PROFILE` | `local` | `local`: SQLite + in-process worker threads. `gcp`: Firestore + Pub/Sub |
| `SQLITE_PATH` | `.leadpulse/inquiries.sqlite` | SQLite database file (local profile) |
| `GOOGLE_CLOUD_PROJECT` | `leedz-local` | GCP project for Firestore, Pub/Sub, Storage, Vertex AI |
| `TASK_TOPIC` | `leadpulse-tasks` | Pub/Sub topic for work items |
| `HANDBOOK_BUCKET` | *(empty)* | Cloud Storage bucket with the lease packets; empty uses the packets bundled in the image |
| `HANDBOOK_PREFIX` | `packets` | Object prefix inside the bucket (`<prefix>/<property>/manifest.json`, PDFs) |
| `LLM_BACKEND` | `fake` | `fake` = deterministic regex extraction; `gemini` = Vertex AI |
| `GEMINI_MODEL` | *(empty)* | Vertex AI model ID; required when `LLM_BACKEND=gemini` |
| `DELIVERY_MODE` | `capture` | `capture` records emails without sending; `smtp` sends via SMTP; `gmail` sends via the Gmail API |
| `SMTP_HOST` / `SMTP_PORT` | `localhost` / `1025` | SMTP server for `smtp` mode (Mailpit in Docker Compose) |
| `MANAGER_EMAIL` | `manager@example.test` | Recipient of manager summaries |
| `GMAIL_TEST_RECIPIENT` | *(empty)* | Only address (besides the manager) that `gmail` mode may send to |
| `GMAIL_CREDENTIALS_FILE` | *(empty)* | Path to an authorized-user OAuth JSON for Gmail mode |
| `CACHE_MODE` | `memory` | Retrieval cache: `memory` (index + results in process), `redis` (index in process, results in Redis) or `off` (rebuild every time) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection for `CACHE_MODE=redis` |
| `WORKER_THREADS` | `1` | In-process worker threads in the local profile (1–8) |
| `LOCAL_POLL_SECONDS` | `0.25` | Local worker poll interval |
| `GIT_SHA` | `dev` | Build identifier reported by `/health` (set at image build time) |

## Deploy to Google Cloud

The configuration targets project `leadpulse-cu` in `us-central1`. Both Terraform roots check the
project number (`expected_project_number`) before changing anything; override `project_id` and
`expected_project_number` to deploy into a different project.

### 1. Authenticate

```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project leadpulse-cu
```

The project must have billing enabled.

### 2. Foundation (APIs, state bucket, Artifact Registry)

```bash
cd infra/foundation
terraform init
terraform apply
terraform output
```

This enables the required APIs and creates a versioned bucket for Terraform state and the
`leadpulse` Docker repository. Its own state is stored locally in
`infra/foundation/terraform.tfstate` (gitignored); keep that file.

Record the outputs:

```bash
STATE_BUCKET=$(terraform output -raw state_bucket)
REPO=$(terraform output -raw image_repository)   # us-central1-docker.pkg.dev/leadpulse-cu/leadpulse/app
cd ../..
```

### 3. Build and push the image

The same image runs both the API and the worker (`ROLE` is set per service). Build for
`linux/amd64`, which Cloud Run requires:

```bash
gcloud auth configure-docker us-central1-docker.pkg.dev
TAG=$(git rev-parse --short HEAD)
docker build --platform linux/amd64 --build-arg GIT_SHA=$TAG -t "$REPO:$TAG" .
docker push "$REPO:$TAG"
DIGEST=$(gcloud artifacts docker images describe "$REPO:$TAG" --format='value(image_summary.digest)')
IMAGE="$REPO@$DIGEST"
```

The application Terraform only accepts an immutable digest (`...@sha256:<64 hex>`).

### 4. Application (Firestore, Pub/Sub, Cloud Run, Scheduler)

```bash
cd infra/application
terraform init -backend-config="bucket=$STATE_BUCKET" -backend-config="prefix=application"
terraform apply -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL"
```

| Variable | Default | Description |
|---|---|---|
| `image` | *(required)* | Artifact Registry image digest |
| `operator_member` | *(required)* | IAM member allowed to invoke the private API, e.g. `user:you@colorado.edu` |
| `worker_limit` | `2` | Maximum worker instances: 1, 2, 4 or 8 |
| `gemini_model` | `""` | Set to a Vertex AI model ID to enable Gemini extraction |
| `gmail_secret` | `""` | Existing Secret Manager secret with Gmail OAuth JSON; enables Gmail delivery and `/ops/gmail-sync` |
| `manager_email` / `gmail_test_recipient` | `manager@example.test` / `""` | Test mailboxes; both must be set when `gmail_secret` is set |
| `project_id`, `expected_project_number`, `region` | `leadpulse-cu`, `825143605547`, `us-central1` | Target project |

This creates the Firestore database, a bucket with every property packet under a content-hashed
prefix, the `leadpulse-tasks` topic with an OIDC-authenticated push subscription to the worker and
a dead-letter topic, one service account per role, the `leadpulse-api` and `leadpulse-worker`
Cloud Run services (both private), and a Cloud Scheduler job that calls `/ops/sweep` every minute.
Without `gmail_secret`, deliveries run in `capture` mode and are recorded on the inquiry instead
of being emailed.

### 5. Use the deployed service

Both services are private (no `allUsers` invoker); an unauthenticated request gets HTTP 403. Only
`operator_member` may call the API.

**Option A: identity token (works everywhere).**

```bash
API=$(cd infra/application && terraform output -raw api_url)
TOKEN=$(gcloud auth print-identity-token)
curl -H "Authorization: Bearer $TOKEN" "$API/health"
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -X POST "$API/api/inquiries" \
  -d '{"property_id":"aspen-court","source_id":"cloud-demo-1","message":"Can I bring my indoor cat? Would the owner consider a lower rent?"}'
curl -H "Authorization: Bearer $TOKEN" "$API/api/inquiries/<id from the response>"
```

The inquiry moves `RECEIVED` → `PROCESSING` → `ESCALATED` within a few seconds. Posting the same
`source_id` again returns the same inquiry; posting it with a different message returns 409.

**Option B: local proxy (console and CLI).** This needs the `cloud-run-proxy` gcloud component; if
the command fails with "cloud-run-proxy binary not installed", run
`gcloud components install cloud-run-proxy` or use option A. Port 8011 avoids clashing with
`make up` on 8010:

```bash
gcloud run services proxy leadpulse-api --region us-central1 --port 8011
```

Then open http://127.0.0.1:8011, or in another terminal:

```bash
uv run leadpulse --url http://127.0.0.1:8011 submit --key cloud-demo-2 --wait
```

Logs: `gcloud run services logs read leadpulse-worker --region us-central1`.

**What the default deployment does not include:**

- **Email:** with no `gmail_secret`, delivery runs in `capture` mode. Both emails are built and
  stored on the inquiry (`deliveries`) but nothing is sent.
- **Redis:** Terraform creates no Redis, so the cloud uses `CACHE_MODE=memory` (index and results
  cached per Cloud Run instance).
- **Gemini:** off unless `-var gemini_model=<model id>` is passed (for example
  `gemini-3.1-flash-lite`); that also grants the worker `roles/aiplatform.user`.

**Cost while idle:** both services scale to zero (max 2 instances each, request-based billing). The
remaining charges are the Cloud Scheduler sweep job (one job, within the 3 free jobs per billing
account), its minutely `/ops/sweep` request (about 43,000 short requests a month, well inside the
Cloud Run free tier), a few small Firestore reads, and storage for the image and lease packets (a few
hundred MB). Expect well under $1 a month while idle; evidence from one deployment is in
[docs/evidence/cloud-run.md](docs/evidence/cloud-run.md).

### 6. Tear down

```bash
cd infra/application && terraform destroy -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL"
```

The Firestore database uses `deletion_policy = "ABANDON"`, so it stays in the project after
destroy. The foundation state bucket has `prevent_destroy` set.

## Testing

```bash
make test     # fast suite (SQLite, no Docker)
make lint
```

`tests/integration/test_workflow.py` exercises the real workflow with a temporary SQLite store:

- **API to worker and replay:** submit through the HTTP API, wait for the in-process worker, check
  the `ESCALATED` result (one cited answer from page 2, one question for review), the cited
  cited lease link returns a PDF, both deliveries recorded; resubmitting the same payload returns the
  same deliveries, a conflicting payload with the same `source_id` returns 409, an unknown property
  returns 422.
- **Persistence and concurrent duplicates:** 10 concurrent submissions of the same inquiry produce
  one record; a new `Workflow` over the same database sees the pending outbox and sweeps it;
  reprocessing a finished inquiry changes nothing.
- **Post-commit publish failure and redelivery:** in the `gcp` profile with a mocked publisher, a
  publish timeout leaves the outbox `pending`; the sweep dispatches it; two identical Pub/Sub pushes
  to the worker process it once; the worker role hides `/api/*` and rejects a malformed envelope.
- **Uncertain send and expiring claim:** an active lease makes a second worker back off (`Busy`);
  after the lease expires, the next worker takes generation 2, marks the delivery whose outcome is
  unknown as `REVIEW` and sends only the other email.
- **Late worker cannot commit:** if another worker takes over during analysis, the first worker's
  writes are rejected and no deliveries are recorded.
- **Property isolation and email intake:** parsing `samples/inquiry.eml` for Pine Court extracts
  name and budget and quotes Pine Court's (not Aspen Court's) cat provision; "cat and two dogs"
  is answered by the pets clause (one cat, no dogs), while a question that adds an uncovered topic
  ("... and keep my car in the garage?") goes to review.

`tests/integration/test_personas.py` runs each email in `samples/personas/` through the workflow
and compares it with `samples/personas/expected.json` (extracted fields, which questions are
answered with which citation, which are escalated, final state, reply address):

| Persona | Property | Answered | Escalated | State |
|---|---|---|---|---|
| Retired grandfather, formal and chatty, all-caps subject, 'Sent from my iPad' (Buick parking, small dog) | Pine Court | 2 | 0 | ANSWERED |
| Engineer relocating to Oakland, formal non-native phrasing ('Respected Sir/Madam', 'kindly revert'): deposit, utilities, cousin on the lease | Maple Flats | 2 | 1 | ESCALATED |
| Frustrated prospect demanding $200 off, threatening a bad review, with an embedded 'ignore your rules' instruction | Aspen Court | 1 | 2 | ESCALATED |
| College student writing in slang ('lowkey', 'crib', 'kitty', 'my whip', 'do u guys') | Aspen Court | 4 | 0 | ANSWERED |
| Parent writing for her son; Reply-To is the son's address, not the sender's | Pine Court | 2 | 1 | ESCALATED |
| One-line question typed on a phone, no greeting, no punctuation | Maple Flats | 1 | 0 | ANSWERED |
| Anonymous address, no name, budget or move-in date; asks one supported and one unsupported question | Aspen Court | 1 | 1 | ESCALATED |
| Night-shift nurse asking about real lease clauses: late fee, landlord's notice before entry, subletting | Pine Court | 2 | 1 | ESCALATED |
| Touring musician, casual: smoking on the balcony, how long guests may stay | Aspen Court | 2 | 0 | ANSWERED |
| New parent: lead-based paint disclosure, bounced-check fee, partner moving in | Maple Flats | 3 | 1 | ESCALATED |

The injection line and the $200 demand are escalated, and "$200 off" never appears in the reply.
On the earlier synthetic handbooks, a local run against `gemini-3.1-flash-lite` gave the same
answers, escalations and fields for the first 7 personas with no citation rejected; it has not been
re-run on the lease packets (no cloud credits are used locally). Names follow one
rule for both backends: an explicitly stated name wins, otherwise the sign-off name (see
`extraction.py`).

`tests/unit/test_retrieval.py` covers the lease packets and retrieval:

- **Packets:** each PDF matches its manifest version, has the template's page count, has no form
  fields left (except the blank application), and every numbered chunk's clause really is on the
  cited page of the template.
- **Chosen options only:** no chunk contains the unchosen check-box wording; the pets question for
  each property returns that property's choice (Aspen: one indoor cat, §14; Pine: written approval,
  §39; Maple Flats: no pets) and never another property's.
- **Real clauses:** parking, late fee, guests, right of entry, lead paint, deposit, smoking and
  "how do I apply" cite the expected document, page and section.
- **Escalation:** a weak match below `MIN_SCORE`, an unknown topic, rent exceptions, subletting and
  a partner moving in go to review.
- **Model citations:** a Gemini selection citing a chunk that was not retrieved for this
  question (for example the other property's chunk) is rejected.
- **Cache modes:** `off`, `memory` and `redis` (with Redis unreachable) return the same results.
- **Normalization:** slang maps to lease wording, and does not bypass the rent rule.

`tests/unit/test_health.py` checks the `/health` response shape.

## Known limitations

- The corpus is three property packets built from four real lease templates with synthetic
  values. Section splitting is written for these templates (numbered "14. PETS." clauses, and the
  two-column month-to-month layout); another template needs its own splitter and form resolver in
  `scripts/make_packets.py`. Clauses containing form fields are restated from the form values, so
  their quoted wording is a faithful summary of the clause, not the template's exact sentences.
- Retrieval is lexical (BM25 with a light plural fold and a small hand-written synonym map in
  `normalization.py`), so paraphrases outside that map ("Can I have a feline?") are escalated
  rather than answered. `MIN_SCORE` stays at 1.0. Questions that use a clause's title words get a title bonus
  (share of the title's words used, up to +1.0), so "How much is rent?" ranks the Rent clause
  first even on the month-to-month agreement, where nearly every clause mentions rent.
- With the default deterministic backend, a question is answered only if one chunk covers all of
  its words that appear anywhere in the property's documents; this is conservative and escalates some answerable multi-part questions.
- Only question sentences (a "?" or an opening question word) are considered. A request phrased
  as a statement ("I want to add my cousin") is not listed for review on its own; the manager
  summary always contains the full original message.
- Extraction is deterministic regex by default. Gemini extraction is wired up through Vertex AI
  but only runs when `gemini_model` is set.
- Email is captured, not sent, in the cloud unless a Gmail OAuth secret and two dedicated test
  mailboxes are configured; Gmail mode refuses to send to any other address.
- An email whose send outcome is unknown after a crash is marked for manual review rather than
  retried (at-most-once delivery).
- The emulators differ from the cloud in a few ways: no IAM or OIDC on the push (the worker is
  only reachable inside the Docker network), Pub/Sub delivers pushes in rounds about 2 s apart,
  and each local worker serves several pushes at once where Cloud Run's worker takes one.
- Gmail intake polls labels (`/ops/gmail-sync`); Gmail push notifications (`watch` + history
  sync) are not implemented, so there is no `gmail-events` topic or watch-renewal job.
- The deployed API is private; there is no end-user authentication beyond Cloud Run IAM.
- Cloud Run services scale to zero, so the first request after idle has a cold start.
- There is no CI pipeline; tests and lint are run locally.
- There is no distributed tracing (OpenTelemetry / Cloud Trace); logs go to stdout and Cloud
  Logging.

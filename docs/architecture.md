# LeadPulse Architecture

## 1. Deployment topology

Both `make up` (local Docker Compose) and `make cloud-up` (Google Cloud) run the same `PROFILE=gcp` code paths. `make dev` runs SQLite + in-process worker threads for fast local iteration.

```mermaid
flowchart LR
    User["Browser / CLI"] -->|"HTTP / WebSocket"| API["leadpulse-api (ROLE=api)"]
    Gmail["Gmail / fake-gmail"] -->|"Pub/Sub or /ops/gmail-sync"| API
    Sched["Cloud Scheduler / local scheduler"] -->|"POST /ops/sweep"| API

    API -->|"Atomic mutate()"| Store["Firestore (or SQLite)"]
    API -->|"Publish task ID"| PubSub["Pub/Sub (leadpulse-tasks)"]
    PubSub -->|"Push + OIDC"| Workers["leadpulse-worker (ROLE=worker)"]
    PubSub -->|"After 10 failures"| DLQ["leadpulse-dead"]

    Workers -->|"Claim lease + save"| Store
    Workers -->|"Read PDFs + manifests"| GCS["Cloud Storage / fake-gcs"]
    Workers <-->|"Optional result cache"| Redis["Redis / In-memory"]
    Workers -->|"Send email"| Mail["Capture / Mailpit / Gmail API"]
```

## 2. Inquiry, outbox, and worker lease lifecycle

Every state transition is fenced inside a Firestore transaction (`storage.py`) using `generation` and `lease_until`, making duplicate Pub/Sub pushes and mid-flight crashes safe.

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: "accept_new() outbox=pending"
    RECEIVED --> PROCESSING: "claim() generation+=1, lease_until=+120s"
    PROCESSING --> CALLING: "voice_mode=browser & (phone or talk)"
    CALLING --> RECEIVED: "call_ended() or expire_calls() -> outbox=pending"
    PROCESSING --> ANSWERED: "all questions answered & delivered"
    PROCESSING --> ESCALATED: "open manager items, callback, or send REVIEW"
    PROCESSING --> FAILED: "generation >= 5"
    ESCALATED --> ANSWERED: "follow_up() + mark_called_back() settle all items"
```

## 3. Question answering & fair-housing pipeline

```mermaid
flowchart TD
    Msg["Inbound Message"] --> Parse["parsing.py: unwrap lines, extract fields, normalize slang"]
    Parse --> Q["Each Question / Sentence"]
    Q --> FH{"fair_housing.about_residents()?"}
    FH -->|Yes| Decline["Polite privacy decline + general household facts"]
    FH -->|No| Rules{"Rule match? (negotiation, lease_change, instruction, tour)"}
    Rules -->|Yes| Escalate["Escalate to manager (reason recorded)"]
    Rules -->|No| Search["Search Profile DetailsIndex + Lease BM25S"]
    Search --> Gate{"Score >= 1.0 & covers question & no money conflict?"}
    Gate -->|Yes| Cite["Cite exact clause / page / section"]
    Gate -->|No| Escalate
    Cite --> Deliver["delivery.py (Jinja2): prospect reply + manager summary"]
    Escalate --> Deliver
    Decline --> Deliver
```

## 4. Talk to an agent (Gemini Live voice)

When `VOICE_MODE=browser` and an inquiry includes a phone number or `talk=true`, email is deferred until the live session finishes or rings out (`VOICE_RING_SECONDS`, default `60` s).

```mermaid
sequenceDiagram
    participant C as "Browser (agent.ts)"
    participant A as "API WebSocket (live.py)"
    participant G as "Gemini Live (Vertex AI)"
    participant W as "Workflow / RAG"

    C->>A: "WS /api/inquiries/{id}/talk (16 kHz PCM)"
    A->>G: "LiveConnectConfig + instructions + tools"
    G-->>C: "24 kHz PCM audio + barge-in interrupt"
    G->>A: "search_handbook(question)"
    A->>W: "analyze(single_question=True)"
    W-->>G: "Cited quote, privacy reply, or flagged notice"
    G->>A: "record_details / request_tour / flag_for_manager"
    G->>A: "set_follow_up + end_call"
    A->>W: "call_ended() -> outbox=pending"
    W-->>C: "Recap email + manager transcript"
```

## 5. Module map

| Module | Responsibility |
|---|---|
| `api.py`, `routes/` | FastAPI entrypoints (`/api/inquiries`, `/api/properties`, `/api/load`, `/ops/*`, `/tasks`) |
| `workflow.py`, `storage.py` | Idempotent intake, outbox dispatch/sweep, leased claim, follow-ups, Firestore/SQLite stores |
| `parsing.py`, `fair_housing.py` | Email unwrapping, regex/Gemini extraction, slang normalization, fair-housing rules |
| `retrieval.py`, `profiles.py`, `photos.py` | Content-hashed GCS/local packets, BM25S search, property profile CRUD, detail suggestions, photos |
| `answering.py`, `delivery.py`, `llm.py` | Rule + RAG + Gemini selection, Jinja2 prospect/manager/follow-up email rendering, Vertex AI client |
| `gmail.py`, `fake_gmail.py` | `httpx` Gmail client, `.eml` intake, cursor-leased push/poll sync, local fake mailbox |
| `live.py`, `voice_agent.py` | Gemini Live WebSocket audio bridge, barge-in, watchdog, Jinja2 prompt & tool dispatch |
| `status.py`, `scaling.py`, `loadtest.py` | On-demand dependency probes, Compose/Cloud Run worker pinning, load metrics & cost estimation |
| `config.py`, `models.py` | `pydantic-settings` config, failpoints, Google `httpx` auth, `phonenumbers`/`email-validator` schemas |
| `cli.py`, `ops_local.py`, `ops_cloud.py` | Unified `typer` CLI, interactive `make setup` wizard, Compose sidecars, Terraform/Cloud verify |

## 6. Inquiry document & IAM summary

```json
{
  "id": "sha256(source_id)[:32]",
  "input": {"property_id": "...", "source_id": "...", "message": "...", "reply_to": "..."},
  "state": "RECEIVED | PROCESSING | CALLING | ANSWERED | ESCALATED | FAILED",
  "outbox": "pending | dispatched | done",
  "generation": 1,
  "lease_until": 0,
  "result": {"fields": {}, "answers": [], "review": [], "open": [], "resolved": []},
  "deliveries": {"prospect": {"status": "CAPTURED|SENT|REVIEW"}, "manager": {}},
  "followups": {}
}
```

| Service Account | IAM Roles |
|---|---|
| `leadpulse-api` | `datastore.user`, bucket `objectViewer`, `properties/` `objectUser`, `pubsub.publisher`, optional `aiplatform.user` (Voice) |
| `leadpulse-worker` | `datastore.user`, bucket `objectViewer`, optional `aiplatform.user` (Gemini extraction) |
| `leadpulse-trigger` | `run.invoker` on API & worker (for Pub/Sub OIDC push + Cloud Scheduler) |
| `operator_member` | `run.invoker` on API only (both services reject unauthenticated HTTP 403) |

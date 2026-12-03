# LeadPulse architecture

This document describes what the code in `src/leadpulse/` and `infra/` actually does. Module names
are given in `code` so each step can be found quickly.

## Request flow (Google Cloud and the local emulator stack)

```
 1. Client (console, `leadpulse` CLI, or Gmail label sync) ──POST /api/inquiries──▶ leadpulse-api
 2. api.py validates the Inquiry (models.py) and calls workflow.accept_new()
 3. accept_new(): one Firestore transaction (storage.py) creates the inquiry document with
      id = sha256(source_id)[:32], state = RECEIVED, generation = 0, outbox = "pending"
    - same source_id + same payload   → existing record returned (idempotent)
    - same source_id + other payload  → 409 Conflict
 4. HTTP 202 is returned; a background task then publishes {"id", "v": 1} to Pub/Sub
    `leadpulse-tasks` and marks outbox = "dispatched". If the publish fails, the outbox stays
    "pending" and Cloud Scheduler's minutely POST /ops/sweep republishes it.
 5. Pub/Sub pushes the task (OIDC-authenticated) to leadpulse-worker  POST /tasks
 6. workflow.process() claims the inquiry in a transaction:
      generation += 1, state = PROCESSING, lease_until = now + 120 s
    - lease still held by another worker → Busy → HTTP 503 → Pub/Sub retries later
    - already ANSWERED / ESCALATED / FAILED → no-op (duplicate delivery)
    - generation already 5 → FAILED
 7. answering.analyze():
      questions.sentences()  the email's lines joined where the client wrapped them, greeting
                             and sign-off block dropped, then split into whole sentences
      extraction.understand()  name / budget / move-in (regex, or Gemini on Vertex AI); with
                             Gemini the same call also returns each question rewritten as one
                             complete sentence plus the verbatim text it came from, which must
                             appear in the email (anything else is dropped)
      for each question (Gemini's, or each clause without a model):
        about residents' protected traits or contact details      → declined politely, with
          (profiles.about_residents: "what ethnicity are the         the household's general
           roommates", "are they all women"; never the prospect     details; not escalated;
           describing themselves, "can I have kids in the unit")    summary: "Declined: ..."
        rent exception (lower rent, discount, "$200 off"),
        lease change (co-signer, extra occupant, sublet),
        or an instruction to the system ("ignore your rules")    → review (application rules,
                                     also run on the email's own sentences so a request the
                                     model left out still reaches the manager)
        not a question (greeting, context, signature, facts)     → skipped
        tour booking request                                     → review (tour_request)
        photo request with photos saved                          → up to 3 photos attached
        question → property details (profiles.index: BM25 over the saved revision of
                   profile-<property>, keyed by revision + content hash, so an edit counts
                   from the next inquiry; protected-looking text is never indexed)
                 and, unless it asks about the current household, tours or availability,
        question → normalization.normalize_question()  (kitty → cat, whip → parking, ...)
                 → retrieval.Handbook.search(property, question, k=3)
          - Page-aware chunks from the prebuilt packet manifest in Cloud Storage
            (chunk id, property, document, page, section, text, content-hash version)
          - BM25S index for this property + document version, built once per process
          - results cached by property + version + normalised query (memory or Redis)
        best score < MIN_SCORE (1.0) or no hits                  → review
        best chunk covers the whole question                     → answer = chunk text,
          (fake backend: all document words of the question        cited by document, page, §
           are in that chunk; gemini backend: the model gets the
           original and the normalized question, cites chunk
           ids, and ids outside the retrieved set are rejected)
        otherwise (extra conditions, several topics)             → review
        a property-details hit covers it                         → answer, cited
                                                                   "Property details: <section>"
        lease and details both answer with different amounts     → review (conflict)
    Every question sent to review is also kept in result.open with why: negotiation,
    lease_change, instruction, tour_request, conflict, profile_needed, not_in_documents or
    partial. Before they are stored, review.questions() tidies the open questions so each
    reads as one complete question: with LLM_BACKEND=gemini the model rewrites and merges
    fragments using the email as context, and the code rejects any rewrite that leaves an input
    out, uses one twice, lacks a "?", quotes text the email does not contain, or adds a number
    or protected characteristic; on a rejection, error or 10 s timeout (and always on the fake
    backend and load runs) a rule puts each fragment back into its email sentence. Rule-held
    items (instruction, tenant_privacy) are never rewritten. The phone agent's search_handbook
    tool calls the same Workflow.analyze().
 8. delivery.messages() builds the prospect reply (greeting, each answer with "per Section N
    (Title) of the <document>, page P", the questions the manager will follow up on, sign-off)
    and the manager summary (contact, fields, answers, numbered open questions with reasons,
    the original message). Rule-flagged requests are named generically in the prospect reply,
    never quoted back. For each email:
      record IN_PROGRESS → delivery.send() → record SENT / CAPTURED / REVIEW
    A delivery found IN_PROGRESS by a later worker is marked REVIEW, never re-sent.
 9. Final write: state = ESCALATED if anything needs review, else ANSWERED; outbox = "done".
    Every write after the claim (steps 7–9) checks generation, state and lease_until in the same
    transaction, so a worker that lost its claim cannot commit anything.
10. After 10 failed push attempts Pub/Sub moves the message to `leadpulse-dead`.
11. Later, the manager answers open questions on the inquiry's page in the console:
      POST /api/inquiries/{id}/follow-up {follow_up_id, answers: [{question, answer,
      save_to_notes}]} on the API → the follow-up is recorded IN_PROGRESS, sent with the API's
      DELIVERY_MODE, then SENT / CAPTURED / REVIEW; the same follow_up_id never sends twice.
      Once every open question is answered, ESCALATED becomes ANSWERED. Answers marked
      "Save to property details" join the Q&A in profile-<property>, where the Properties page
      can edit or delete them (load runs never read the details).
      While the manager types, POST /api/properties/{id}/suggest {question, answer} proposes
      where the answer fits: one property-details field with its new text, or a Q&A entry
      (Gemini when the API runs LLM_BACKEND=gemini, checked in code; otherwise topic rules).
      Questions or answers about residents' protected characteristics get no proposal. It saves
      nothing: Apply in the console does the usual profile PUT with the revision it read.
      POST /api/inquiries/{id}/recheck-questions runs the question review again on a finished
      inquiry (older ones stored line-wrapped fragments); answered questions keep their wording,
      a second call changes nothing, and no email is sent.
12. The Properties page (GET/PUT /api/properties/{id}/profile) edits the details: template
    sections, units, rooms, consented tenant notes, Q&A. The first draft is filled from the
    lease packet. A save carries the revision it started from; a stale one gets 409. Photos
    (JPEG/PNG/WebP, 5 MB, 6 per property) are posted raw to /api/properties/{id}/photos and
    stored in the bucket under properties/<id>/photos/ (locally next to the SQLite file).
```

## Where each piece runs

`make up` runs the cloud code paths (`PROFILE=gcp`) against emulators in Docker: separate `api`
and `worker` containers, the Pub/Sub emulator pushing to the workers through nginx, the Firestore
emulator behind the real `FirestoreStore`, fake-gcs-server for the lease packets, a scheduler container
for `/ops/sweep` and `/ops/gmail-sync`, a fake Gmail mailbox, Redis and Mailpit. `PROFILE=local`
(SQLite plus in-process worker threads) remains for `make dev` and the fast test suite.

| Service | In code | In Terraform | Verified in the cloud (2026-12-02) | Local stack (`make up`) | Tests |
|---|---|---|---|---|---|
| Cloud Run API / worker | yes, `api.py` (`ROLE`) | yes | yes: revisions `00001`, traced inquiry, 403 without a token | separate `api` and `worker` containers | `test_workflow.py`, e2e |
| Cloud Run voice | yes, `voice_routes.py` and `voice.py` (`ROLE=voice`) | yes, only with `twilio_secret` | no | optional `make voice-up` profile | `test_voice.py` (fake dialer) |
| Pub/Sub tasks topic + push | yes, `workflow.dispatch`, `/tasks` | yes | yes | official emulator, push subscription created by `init` | e2e: push, duplicates |
| Pub/Sub dead letter | policy only | yes (10 attempts) | topic exists, never triggered | emulator honours the policy | e2e: dead letter after 5 |
| Push authentication (OIDC) | relies on Cloud Run IAM | yes | yes (403 / 204) | not emulated; workers are only reachable inside Docker | — |
| Pub/Sub `gmail-events` | no | no | no | no | — |
| Firestore transactions, outbox, claims | yes, `storage.FirestoreStore`, `workflow` | yes | yes | official emulator, same code | e2e (all); SQLite variant in `make test` |
| Cloud Scheduler sweep | yes, `/ops/sweep` | yes (every minute) | yes (HTTP 200) | `scheduler` container | e2e: lost publish recovered |
| Gmail watch renewal | no (Gmail is polled) | gmail-sync job only with `gmail_secret` | no | `scheduler` polls `/ops/gmail-sync` | e2e: fake Gmail |
| Cloud Storage lease packets | yes, `retrieval` reads `HANDBOOK_BUCKET` | yes (uploads PDFs + manifests) | yes | fake-gcs-server, same code | e2e (every inquiry) |
| Cloud Storage indexes | no; BM25 indexes are built in memory per instance | no | n/a | same | unit |
| Secret Manager | reads mounted files / env | yes (Gmail, Twilio) | no secret created | `.env` | — |
| Vertex AI Gemini | yes, `extraction`, `answering` | yes (IAM + env with `gemini_model`) | from a laptop only (7 personas, on the earlier synthetic handbooks), not on Cloud Run | off (`LLM_BACKEND=fake`) | citation-check unit test |
| Gmail API (send, label sync) | yes, `gmail.py` | secret only | no | `fake-gmail` for intake, Mailpit for sending | e2e: fake Gmail |
| Gmail watch + history | no | no | no | no | — |
| Redis | yes, retrieval cache | no (cloud uses the memory cache) | n/a | `redis` container | e2e: outage fallback; unit |
| Twilio voice | yes, `voice.py` | only with `twilio_secret` | no | no | `test_voice.py` |
| OpenTelemetry / Cloud Trace | no | no | no | no | — |
| Cloud Logging | stdout | default | yes | `docker compose logs` | — |
| Terraform | n/a | foundation + application | applied, validated | n/a | `terraform validate` |
| GitHub Actions CI | no | n/a | n/a | n/a | — |

## Components

| Component | Purpose | Why chosen | Interacts with |
|---|---|---|---|
| `api.py` (FastAPI on Cloud Run, `leadpulse-api`) | Intake, read APIs for the console, `/ops/sweep` and `/ops/gmail-sync` for Cloud Scheduler, serves the built console | Small typed HTTP layer; Cloud Run scales to zero and only allows IAM-authorized callers | `workflow`, `storage` (reads), Pub/Sub (via `workflow`), Cloud Scheduler |
| `api.py` with `ROLE=worker` (`leadpulse-worker`) | Pub/Sub push endpoint `POST /tasks`; nothing else is exposed | Separate service so worker concurrency (1 request per instance, 1–8 instances) is tuned independently of the API | Pub/Sub push subscription, `workflow.process` |
| `workflow.py` | Idempotent accept with outbox, dispatch/sweep, claim with lease + generation, fenced writes, delivery state machine | Puts every correctness rule (duplicates, crashes, late workers, uncertain sends) in one place that is tested without the cloud | `storage`, `answering`, `retrieval`, `delivery`, Pub/Sub publisher |
| `storage.py` | `FirestoreStore` (cloud) and `SQLiteStore` (local), both exposing an atomic read-modify-write `mutate()` | Firestore transactions give per-document atomicity with no servers to manage; SQLite `BEGIN IMMEDIATE` gives the same contract locally | `workflow`, `api` |
| Pub/Sub `leadpulse-tasks` / `leadpulse-dead` | Decouple intake from processing; at-least-once delivery with backoff (10–120 s) and dead-lettering | Managed push delivery with retries; duplicates are made harmless by the claim/generation design | `api` (publish), `leadpulse-worker` (push) |
| Cloud Scheduler `leadpulse-sweep` | Calls `/ops/sweep` every minute to republish inquiries whose post-commit publish failed | Closes the gap between the Firestore commit and the Pub/Sub publish | `api` |
| `scripts/make_packets.py` + `documents/` | Fill each real lease template with a property's synthetic values, flatten it, and write the chunk manifest: one chunk per numbered clause per page, with clauses that hold form fields restated from the chosen values only | A flattened form still prints every "(check one)" option and the check mark does not extract as text, so the chosen option has to come from the form data | `retrieval`, Terraform upload, fake-gcs |
| `retrieval.py` + Cloud Storage bucket | Load a property's packet manifest and PDFs (checked against their content hash), build one BM25S index across all of the property's documents, return top-k clauses with scores and a citation ("Aspen Court Residential Lease, p. 3, §14 Pets") | Answers must cite a real document and page; BM25S is fast, dependency-light lexical search that needs no embedding service; one index per property makes cross-property citations impossible; PDFs are uploaded by Terraform under a content-hashed prefix so a new edition gets a new path and a new index | `answering`, `api` (`/api/documents/{id}/{slug}`), Redis (optional cache) |
| Redis (local Docker stack) | Optional cache of retrieval results keyed by property, document version and normalised query (`CACHE_MODE=redis`) | Shows a shared cache across workers that degrades to searching the in-process index if Redis is down | `retrieval` |
| `extraction.py` | Pull name, budget and move-in date from the message | Deterministic regex by default so tests and demos are reproducible; Gemini (Vertex AI, structured JSON output) when `GEMINI_MODEL` is set, keeping only values that appear verbatim in the message. Both backends share one name rule: an explicitly stated name ("My name is", "Name:") wins, otherwise the sign-off name; never a greeting or device signature | `answering`, Vertex AI |
| `normalization.py` | Small explicit map from slang and paraphrases to lease wording (kitty → cat + pet, whip → parking, short lease → lease term), applied to questions only | Keeps the deterministic backend usable for real-world wording without an embedding model; one place to read and extend | `retrieval`, `answering` |
| `answering.py` | Decide, sentence by sentence, what can be answered from the retrieved chunks and what goes to the manager; rent exceptions, lease changes and instructions to the system always go to the manager | Score threshold plus a whole-question coverage check avoids answering a question that carries extra conditions ("cat and two dogs"); with Gemini, the model only chooses among this property's retrieved chunks and its citations are validated | `extraction`, `retrieval`, `workflow`, Vertex AI |
| `profiles.py` | Property details: template, first draft from the lease packet, search index per revision, fair-housing rule (`about_residents`, `decline_text`), photo storage | Facts the lease cannot know (current tenants, tours, units, photos) belong to the manager and change often; keeping them in one versioned document lets every engine read the same revision | `answering`, `workflow`, `api`, Cloud Storage |
| `delivery.py` + `gmail.py` | Build both emails; send by `capture`, `smtp` (Mailpit locally) or the Gmail API (allowlisted test mailboxes only) | Capture mode makes the cloud demo safe by default; Gmail needs an explicit OAuth secret in Secret Manager | `workflow`, Mailpit, Gmail API, Secret Manager |
| `email_intake.py` + `gmail.py` sync | Convert an `.eml` or Gmail message into an `Inquiry`, using the Message-ID / Gmail ID as `source_id` | Reuses the idempotent intake path, so re-reading the same email cannot create a second inquiry | `cli`, `api` (`/ops/gmail-sync`) |
| `cli.py` (`leadpulse`) | Command-line client for the same HTTP API | Scriptable demo and testing, works through `gcloud run services proxy` | `api` |
| `console/` | React operator console: submit, watch state, read citations and delivery history, replay | Makes the workflow visible to a reviewer | `api` |
| `config.py` | Typed settings from environment / `.env` | One place for every switch between local and cloud behaviour | every module |
| `infra/foundation` | Enables APIs, creates the Terraform state bucket and Artifact Registry repository | Bootstraps what the application root needs (remote state, image registry) | `infra/application` |
| `infra/application` | Firestore, lease-packet bucket, Pub/Sub, service accounts and IAM, both Cloud Run services, Scheduler | Whole deployment is reproducible from one `terraform apply` with an immutable image digest | Google Cloud |

## Inquiry document

```json
{
  "id": "32 hex chars",
  "input": {"property_id": "...", "source_id": "...", "message": "...", "reply_to": "..."},
  "state": "RECEIVED | PROCESSING | CALLING | ANSWERED | ESCALATED | FAILED",
  "created": 0.0, "completed": null, "claimed": 0.0,
  "outbox": "pending | dispatched | done",
  "generation": 0, "lease_until": 0,
  "result": {"fields": {}, "answers": [], "review": [],
             "open": [{"question": "...", "asked": "...", "kind": "...", "reason": "..."}],
             "resolved": [{"question": "...", "answer": "...", "follow_up": "..."}]},
  "deliveries": {"prospect": {"status": "...", "mode": "...",
                              "attachments": [{"id": "...", "name": "..."}]}, "manager": {}},
  "followups": {"<follow_up_id>": {"answers": [], "status": "...", "mode": "..."}},
  "last_error": "only after a failed attempt"
}
```

## Service accounts and access

| Account | Roles |
|---|---|
| `leadpulse-api` | Firestore user, packet bucket reader, object user on the bucket's `properties/` folder (photos), publisher on `leadpulse-tasks` |
| `leadpulse-worker` | Firestore user, packet bucket reader, Vertex AI user (only when Gemini is enabled) |
| `leadpulse-trigger` | Cloud Run invoker on both services; used by the Pub/Sub push and Cloud Scheduler OIDC tokens |
| `operator_member` (you) | Cloud Run invoker on the API only |

Both services are private; there is no unauthenticated access.

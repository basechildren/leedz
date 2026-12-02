# Cloud Run deployment evidence

First deployment of LeadPulse to Google Cloud project `leadpulse-cu` (us-central1) on
2026-12-02, following the README "Deploy to Google Cloud" steps. No secrets or tokens are recorded
here; requests were authenticated with `gcloud auth print-identity-token`.

## What was deployed

| Item | Value |
|---|---|
| Commit | `765e67b` (the image was built before the history rewrite of 2026-12-02 from the same tree, then named `5413bce`, which `/health` still reports as `git_sha`) |
| Image | `us-central1-docker.pkg.dev/leadpulse-cu/leadpulse/app@sha256:9d36b24ca136f905b8df4a3b7030eecf0db820bc7bda1ca7cc9ae45a9e95e8c9` (built with `docker build --platform linux/amd64`) |
| Foundation | `terraform apply` in `infra/foundation`: 13 resources (11 APIs, state bucket `leadpulse-cu-tfstate-825143605547`, Artifact Registry repo `leadpulse`) |
| Application | `terraform apply` in `infra/application`: 26 resources |
| API service | `leadpulse-api`, revision `leadpulse-api-00001-zvj`, https://leadpulse-api-ne4zp4gvzq-uc.a.run.app |
| Worker service | `leadpulse-worker`, revision `leadpulse-worker-00001-vtt`, https://leadpulse-worker-ne4zp4gvzq-uc.a.run.app |
| Scaling | min 0 instances; max 2 (API) and 2 (worker, `worker_limit` default) |
| Access | private: `GET /health` without a token returned **403** on the API, `POST /tasks` without a token returned **403** on the worker |
| Delivery | `capture` (no `gmail_secret`): emails are built and stored, nothing is sent |
| LLM backend | `fake` (deterministic) |
| Cache | `memory` (no Redis in Terraform) |
| Pub/Sub | topic `leadpulse-tasks`, push subscription `leadpulse-worker` → `/tasks`, ack deadline 110 s, dead letter `leadpulse-dead` after 10 attempts |

## Traced inquiry

Request (`POST /api/inquiries`, Aspen Court):

```json
{"property_id": "aspen-court", "source_id": "cloud-demo-20261202T052904Z",
 "message": "Can I bring my indoor cat? Would the owner consider a lower rent?"}
```

Inquiry id: **`e96c8dfa91c270cd3a7d157bb95d6ff1`**

| Time (UTC) | Step | Evidence |
|---|---|---|
| 05:29:04.85 | API receives `POST /api/inquiries` (first request to a cold instance) | request log: `202`, latency 3.28 s, revision `leadpulse-api-00001-zvj` |
| 05:29:08.08 | Firestore transaction creates the inquiry with `state=RECEIVED`, `outbox=pending`, `generation=0` | response body; Firestore `createTime` 05:29:08.136 |
| 05:29:08 | Client poll | `RECEIVED pending 0` |
| ~05:29:09 | API publishes to `leadpulse-tasks`, marks `outbox=dispatched` | poll at 05:29:10: `RECEIVED dispatched 0` |
| 05:29:09.52 | Pub/Sub pushes to the worker (cold start) | worker request log: `POST /tasks` `204`, latency 4.06 s, revision `leadpulse-worker-00001-vtt` |
| 05:29:12.25 | Worker claims: `generation=1`, `state=PROCESSING`, 120 s lease | `claimed` field; poll at 05:29:13: `PROCESSING dispatched 1` |
| 05:29:13.48 | Answer + both deliveries recorded, final state written | `completed` field; worker log `inquiry=e96c8dfa91c270cd3a7d157bb95d6ff1 generation=1 state=ESCALATED` at 05:29:13.603 |
| 05:29:13.60 | Firestore document final | `updateTime` 05:29:13.597: `state=ESCALATED`, `outbox=done`, `generation=1`, `lease_until=0` |

Accept to completion: **5.4 s** (including cold starts of both services).

Result stored in Firestore:

```json
{
  "fields": {"name": null, "budget": null, "move_in": null},
  "answers": [{
    "question": "Can I bring my indoor cat?",
    "quote": "One indoor cat is permitted per apartment.",
    "document": "Aspen Court resident handbook", "page": 2, "section": "Cats",
    "url": "/api/handbooks/aspen-court#page=2",
    "chunk_id": "aspen-court:c4fb026bda2e:p2:c5", "version": "c4fb026bda2e", "score": 2.4406
  }],
  "review": ["Would the owner consider a lower rent?"]
}
```

Deliveries (capture mode, nothing sent):

| Role | Status | Recipient | Provider id |
|---|---|---|---|
| prospect | `CAPTURED` | `prospect@example.test` | `capture:e96c8dfa91c270cd3a7d157bb95d6ff1-prospect` |
| manager | `CAPTURED` | `manager@example.test` | `capture:e96c8dfa91c270cd3a7d157bb95d6ff1-manager` |

Dead-letter subscription `leadpulse-inspect`: empty after the run.

### Cloud Logging excerpt

```
05:28:57.369 leadpulse-api    leadpulse-api-00001-zvj    GET  /health  200  0.110s   (with identity token)
05:28:57.659 leadpulse-api    leadpulse-api-00001-zvj    GET  /health  403  "The request was not authenticated..."
05:28:57.939 leadpulse-worker leadpulse-worker-00001-vtt POST /tasks   403  "The request was not authenticated..."
05:29:04.852 leadpulse-api    leadpulse-api-00001-zvj    POST /api/inquiries 202 3.277s
05:29:08.143 leadpulse-api    INFO: "POST /api/inquiries HTTP/1.1" 202 Accepted
05:29:09.519 leadpulse-worker leadpulse-worker-00001-vtt POST /tasks   204  4.065s
05:29:13.603 leadpulse-worker INFO: inquiry=e96c8dfa91c270cd3a7d157bb95d6ff1 generation=1 state=ESCALATED
05:29:13.603 leadpulse-worker INFO: "POST /tasks HTTP/1.1" 204 No Content
```

## Duplicate (idempotency) check

| Request | Response |
|---|---|
| Same `source_id` and same payload, after completion | HTTP **202**, same id `e96c8dfa91c270cd3a7d157bb95d6ff1`, `state=ESCALATED`, `generation=1`, same `created` timestamp; no new task and no new deliveries |
| Same `source_id`, different message | HTTP **409** `This source ID already belongs to a different submission` |
| `GET /api/inquiries` afterwards | 1 record |

## Not covered by this run

- **Gemini:** a direct Vertex AI call to `gemini-3.1-flash-lite` in `locations/global` from the
  project succeeded (API enabled, model available). Redeploying with
  `-var gemini_model=gemini-3.1-flash-lite` and sending one inquiry through it has not been done
  yet, so the deployed backend is still `fake`.
- **Cloud Scheduler sweep:** the `leadpulse-sweep` job (`* * * * *`, OIDC to `/ops/sweep`) was
  created and is `ENABLED`. It made its first attempt at 05:32:00 UTC, after the traced inquiry
  had finished, so the sweep played no part in it. The API logged `POST /ops/sweep` `200`
  (2.83 s, cold start).

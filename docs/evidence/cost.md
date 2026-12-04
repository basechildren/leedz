# Cost per 1,000 inquiries

**About $0.013 per 1,000 inquiries with the deterministic backend (capture mode) and about $0.49
with Gemini 3.1 Flash-Lite.** Both figures are marginal costs at list prices, before free tiers.
Gemini tokens make up ~85% of the second figure.

Both Cloud Run services (`leadpulse-api` and `leadpulse-worker`) run with request-based billing
(`cpu_idle = true`, 1 vCPU, 512 MiB, `startup_cpu_boost = true`) and `/ops/sweep` runs every
5 minutes (`*/5 * * * *`), so idle instances scale to zero without a continuous instance charge.

Prices were checked on 2026-12-02. They are us-central1 list prices in USD from the Cloud Billing
Catalog API (`GET https://cloudbilling.googleapis.com/v1/services/<id>/skus`), which is the source
for the pricing pages below. Operation counts come from a local run of
[`scripts/measure_ops.py`](../../scripts/measure_ops.py).

## Measured per inquiry

`uv run python scripts/measure_ops.py [--gemini]` runs the real `Workflow` against the local
stack's Firestore emulator (`make up`). It used the ten persona emails and counted every document
read and write, publish and model prompt. Publishes and model calls are recorded, not sent.

| Step | Firestore reads | Firestore writes | Other |
|---|---|---|---|
| API: accept (transaction) + publish + mark dispatched | 2 | 2 | 1 Pub/Sub publish of 50 bytes |
| Worker (capture mode): claim + consolidated result/deliveries/final save | 2 | 2 | 0 Cloud Storage operations once warm (real non-load inquiries also read `profile-<property>` once) |
| Worker (SMTP/Gmail delivery): claim, result, per-delivery `IN_PROGRESS` + sent, final merged into last delivery | 6 | 6 | 0 Cloud Storage operations once warm |
| Gemini backend only | | | 2 model calls on emails (extraction and clause selection), 1,874 prompt characters each on average in the Dec 2 run (~937 input tokens); voice `search_handbook` skips extraction |
| Sweep with nothing pending (every 5 minutes, not per inquiry) | 2 (empty outbox query + stale override check; +1 empty `CALLING` query if voice enabled) | 1 (heartbeat) | |

Local worker time per inquiry with the deterministic backend was 20 ms wall time (27 ms max) and
8 ms CPU. Cloud Storage is read only when an instance first needs a property: the manifest is one
Class B operation per property per instance, and it is cached in memory after that.

## Prices used

| Item | SKU (catalog description) | Price |
|---|---|---|
| Cloud Run CPU, instance-based (for comparison) | Services CPU (Instance-based billing) in us-central1 | $0.000018 per vCPU-second |
| Cloud Run memory, instance-based | Services Memory (Instance-based billing) in us-central1 | $0.000002 per GiB-second |
| Cloud Run CPU / memory, request-based (both services run with `cpu_idle = true`) | Services CPU / Memory (Request-based billing) | $0.000024 per vCPU-second, $0.0000025 per GiB-second |
| Cloud Run requests | Requests | first 2,000,000 free, then $0.40 per million |
| Firestore reads | Cloud Firestore Read Ops (with free tier) Iowa | first 50,000 free, then $0.30 per million |
| Firestore writes | Cloud Firestore Entity Writes (with free tier) Iowa | first 20,000 free, then $0.90 per million |
| Pub/Sub | Message Delivery Basic | first 10 GiB free, then $40 per TiB |
| Cloud Storage | Regional Standard Class A / Class B Operations | first 5,000 / 50,000 free, then $5 / $0.40 per million |
| Cloud Scheduler | Jobs | first 93 job-days free (3 jobs), then $0.10 per job a month |
| Gemini 3.1 Flash-Lite (global endpoint, as the code calls it) | Gemini 3.1 Flash Lite Global Text Input / Output - Predictions | $0.25 / $1.50 per million tokens |

Pricing pages for reference:
- https://cloud.google.com/run/pricing
- https://cloud.google.com/firestore/pricing
- https://cloud.google.com/pubsub/pricing
- https://cloud.google.com/storage/pricing
- https://cloud.google.com/scheduler/pricing
- https://cloud.google.com/vertex-ai/generative-ai/pricing

All were checked 2026-12-02. They render client-side, so the numbers above were taken from the
catalog API that backs them.

## Cost per 1,000 inquiries

| Item | Deterministic (capture) | Gemini (capture) |
|---|---|---|
| Firestore reads (4 per inquiry; +1 profile read on real inquiries) | $0.0012 | $0.0015 |
| Firestore writes (4 per inquiry) | $0.0036 | $0.0036 |
| Pub/Sub (publish + push, billed at the 1 KB minimum each) | $0.0001 | $0.0001 |
| Cloud Run API busy time (0.10 s each, 1 vCPU, 512 MiB, request-based) | $0.0025 | $0.0025 |
| Cloud Run worker busy time (0.20 s deterministic, 2.5 s with Gemini) | $0.0051 | $0.0631 |
| Gemini input (937 tokens per inquiry) | | $0.2342 |
| Gemini output (assumed 2 × 60 tokens per inquiry) | | $0.1800 |
| **Total** | **$0.0125** | **$0.485** |

## Assumptions

- **Worker and API time are estimates, not measurements of the cloud.** The Dec 2 local run took
  20 ms per inquiry (before capture-mode write consolidation). In the cloud each Firestore round
  trip takes several milliseconds, so 0.20 s is allowed for the deterministic capture-mode worker
  and 0.10 s for the API. With Gemini, 2.5 s is assumed for two model calls. Under request-based
  billing an instance is billed only while handling active requests.
- **Gemini output tokens are assumed**, not measured: the recorder returns an empty answer. The
  extraction answer is a three-field JSON object, and the selection answer lists one entry per
  question. About 60 tokens per call covers the persona emails.
- **Token counts are estimated** at 4 characters a token from the exact prompts the code builds.
- Console polling, the Status page checks and `verify-cloud.sh` are not counted. Neither are
  storage at rest (a few KB per inquiry), network egress or Artifact Registry storage.
- Cloud Storage costs nothing per inquiry once an instance is warm: one Class B read per property
  per new instance.

## Free tiers

At course volumes most of the per-inquiry cost is free. Firestore's free 20,000 writes per day
cover about 5,000 capture-mode inquiries a day at 4 writes each (or ~2,500 at 8 writes with real
email delivery), and the free 50,000 reads cover about 12,500 (10,000 with per-inquiry profile
reads).
Pub/Sub's 10 GiB free is about 5 million inquiries at 2 KB each. Three Scheduler jobs are free
(the sweep, plus Gmail sync and watch if step 12 is set up). The 2,000,000 free Cloud Run requests
apply to request-based billing. Gemini has no free tier on Vertex AI, so with Gemini the
$0.41 of tokens per 1,000 inquiries is paid from the first inquiry.

## Fixed costs

Both Cloud Run services run with request-based billing (`cpu_idle = true`, i.e. CPU throttled when
idle) and `min_instance_count = 0`, so idle containers are not billed between requests. Cloud
Scheduler calls `/ops/sweep` every 5 minutes (`*/5 * * * *`, ~8,640 runs/month); at ~50 ms of
active request CPU per sweep, that is ~432 vCPU-seconds/month (~$0.01/month before Cloud Run's
free tier), eliminating the ~$51.84/month 24/7 warm-instance cost of `cpu_idle = false` with a
1-minute sweep.

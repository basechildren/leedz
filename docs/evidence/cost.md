# Cost per 1,000 inquiries

**About $0.018 per 1,000 inquiries with the deterministic backend and about $0.48 with Gemini 3.1
Flash-Lite.** Both figures are marginal costs at list prices, before free tiers. Gemini tokens make
up 87% of the second figure. One fixed cost is larger than either at course volumes: the API keeps
a warm instance billed around the clock (see [Fixed costs](#fixed-costs)).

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
| Worker: claim, analyze, two deliveries, final state | 7 | 7 | 0 Cloud Storage operations once warm |
| Gemini backend only | | | 2 model calls (extraction and clause selection), 1,874 prompt characters each on average, about 937 input tokens per inquiry at 4 characters a token |
| Sweep with nothing pending (every minute, not per inquiry) | 1 (empty query) | 1 (heartbeat) | |

Local worker time per inquiry with the deterministic backend was 20 ms wall time (27 ms max) and
8 ms CPU. Cloud Storage is read only when an instance first needs a property: the manifest is one
Class B operation per property per instance, and it is cached in memory after that.

## Prices used

| Item | SKU (catalog description) | Price |
|---|---|---|
| Cloud Run CPU, instance-based (both services run with `cpu-throttling: false`) | Services CPU (Instance-based billing) in us-central1 | $0.000018 per vCPU-second |
| Cloud Run memory, instance-based | Services Memory (Instance-based billing) in us-central1 | $0.000002 per GiB-second |
| Cloud Run CPU / memory, request-based (for comparison) | Services CPU / Memory (Request-based billing) | $0.000024 per vCPU-second, $0.0000025 per GiB-second |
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

| Item | Deterministic | Gemini |
|---|---|---|
| Firestore reads (9 per inquiry) | $0.0027 | $0.0027 |
| Firestore writes (9 per inquiry) | $0.0081 | $0.0081 |
| Pub/Sub (publish + push, billed at the 1 KB minimum each) | $0.0001 | $0.0001 |
| Cloud Run API busy time (0.10 s each, 1 vCPU, 1 GiB) | $0.0020 | $0.0020 |
| Cloud Run worker busy time (0.25 s deterministic, 2.5 s with Gemini) | $0.0050 | $0.0500 |
| Gemini input (937 tokens per inquiry) | | $0.2342 |
| Gemini output (assumed 2 × 60 tokens per inquiry) | | $0.1800 |
| **Total** | **$0.018** | **$0.477** |

## Assumptions

- **Worker and API time are estimates, not measurements of the cloud.** The local run took 20 ms
  per inquiry. In the cloud each of the 14 Firestore round trips takes several milliseconds, so
  0.25 s is allowed for the deterministic worker and 0.10 s for the API. With Gemini, 2.5 s is
  assumed for two model calls. Under instance-based billing a busy instance is billed for its
  whole active time, so these figures are a floor when requests overlap little.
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
cover about 2,200 inquiries a day at 9 writes each, and the free 50,000 reads cover about 5,500.
Pub/Sub's 10 GiB free is about 5 million inquiries at 2 KB each. Three Scheduler jobs are free
(the sweep, plus Gmail sync and watch if step 12 is set up). The 2,000,000 free Cloud Run requests
apply to request-based billing. Gemini has no free tier on Vertex AI, so with Gemini the
$0.41 of tokens per 1,000 inquiries is paid from the first inquiry.

## Fixed costs

Both services run with CPU always allocated (`run.googleapis.com/cpu-throttling: false`), which
means instance-based billing: an instance is billed for its whole lifetime, idle or not.

Cloud Scheduler calls `/ops/sweep` on the API every minute. Cloud Run keeps an idle instance for
some minutes before it scales to zero, so a call every minute very likely keeps one API instance
running all month:

30 days × 86,400 s × ($0.000018 + $0.000002) = **$51.84 a month** for 1 vCPU and 1 GiB, before
any instance-based free tier.

The worker gets no periodic traffic and should scale to zero between bursts. Two ways to remove
most of the API's fixed cost:

- Set the API to request-based billing (`gcloud run services update leadpulse-api
  --cpu-throttling`). Its periodic work is the status monitor, which `/api/status` already
  refreshes on demand.
- Run the sweep every 5 minutes instead. Lost publishes are rare, and recovery would take 5
  minutes instead of 1.

Check the project's billing report before acting on this estimate: whether the instance actually
stays up depends on Cloud Run's idle scale-down timing, which this document does not measure.

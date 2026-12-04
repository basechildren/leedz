"""Estimated Google Cloud cost of a load test run, by service.

An estimate, not a bill: published list prices (us-central1, request-based Cloud Run, Firestore
Standard edition) times the usage a run's own records imply. Free tiers are ignored, so a small
project pays less than this, often nothing. Every price lives in PRICES; every usage assumption
lives next to it, so both are easy to check and update.
"""

PRICES_CHECKED = "2026-12-04"

# USD list prices. Sources: cloud.google.com/run/pricing, /firestore/pricing, /pubsub/pricing,
# /storage/pricing, /scheduler/pricing, /vertex-ai/generative-ai/pricing.
PRICES = {
    "run_vcpu_second": 0.000024,  # Cloud Run, request-based billing, tier 1 region
    "run_gib_second": 0.0000025,
    "run_request": 0.40 / 1_000_000,
    "firestore_read": 0.03 / 100_000,  # Firestore Standard, us-central1
    "firestore_write": 0.09 / 100_000,
    "pubsub_tib": 40.0,  # message delivery basic, per TiB published or delivered
    "storage_class_b_op": 0.0004 / 1_000,  # Cloud Storage object reads
    "scheduler_job_month": 0.10,  # Cloud Scheduler, per job per month
    "gemini_input_token": 0.30 / 1_000_000,  # Gemini 2.5 Flash on Vertex AI
    "gemini_output_token": 2.50 / 1_000_000,
}

# What one inquiry uses, from the code paths it takes (see workflow.py).
CPU = 1  # vCPU per Cloud Run instance (--cpu=1)
MEMORY_GIB = 1  # --memory=1Gi
TRANSACTIONS = 9  # accept, dispatch, claim, result, 2 per email x 2, finish: 1 read + 1 write each
PUBSUB_BYTES = 2 * 1000  # publish + push delivery, each billed at least 1,000 bytes
POLL_SECONDS = 1.5  # the console reads the whole run this often while it runs
INDEX_OBJECTS = 6  # lease files a worker reads from Cloud Storage when it starts
SCHEDULER_JOBS = 3  # sweep, Gmail sync, Gmail watch
API_REQUEST_SECONDS = 0.05  # a metrics poll, when no timestamps say otherwise
MONTH_SECONDS = 30 * 24 * 3600
TIB = 2**40


def _busy_seconds(intervals: list[tuple[float, float]]) -> float:
    """Total time covered by the intervals, overlaps counted once (one instance busy)."""
    total, end = 0.0, float("-inf")
    for a, b in sorted(intervals):
        if b <= end:
            continue
        total += b - max(a, end)
        end = b
    return total


def _run_cost(vcpu_seconds: float, requests: int) -> float:
    gib_seconds = vcpu_seconds / CPU * MEMORY_GIB
    return (
        vcpu_seconds * PRICES["run_vcpu_second"]
        + gib_seconds * PRICES["run_gib_second"]
        + requests * PRICES["run_request"]
    )


def estimate(rows: list[dict], elapsed_s: float, workers: int | None) -> dict:
    """{services: [{id, name, usage, usd}], total_usd, per_inquiry_usd} for one run."""
    n = len(rows)
    polls = int(elapsed_s / POLL_SECONDS) + 1 if n else 0

    # API: the inquiry requests overlap (concurrency 20), so its billed time is the time at
    # least one was in flight; each metrics poll adds a short request.
    short = API_REQUEST_SECONDS
    accepted = [(r["created"] - short, r["dispatched"]) for r in rows if r.get("dispatched")]
    api_seconds = (_busy_seconds(accepted) if accepted else n * short) + polls * short
    # Worker: one inquiry per instance at a time (concurrency 1), billed from claim to finish.
    worker_seconds = sum(
        max(0.0, r["completed"] - r["claimed"])
        for r in rows
        if r.get("claimed") and r.get("completed")
    )
    reads = n * TRANSACTIONS + polls * n
    writes = n * TRANSACTIONS
    pubsub_bytes = n * PUBSUB_BYTES
    index_reads = (workers or 1) * INDEX_OBJECTS if n else 0
    scheduler_share = SCHEDULER_JOBS * elapsed_s / MONTH_SECONDS

    services = [
        {
            "id": "api",
            "name": "Cloud Run API",
            "usage": f"{n + polls} requests · {api_seconds:.1f} vCPU-s",
            "usd": _run_cost(api_seconds * CPU, n + polls),
        },
        {
            "id": "worker",
            "name": "Cloud Run worker",
            "usage": f"{n} requests · {worker_seconds:.1f} vCPU-s",
            "usd": _run_cost(worker_seconds * CPU, n),
        },
        {
            "id": "firestore",
            "name": "Firestore",
            "usage": f"{reads:,} reads · {writes:,} writes",
            "usd": reads * PRICES["firestore_read"] + writes * PRICES["firestore_write"],
        },
        {
            "id": "pubsub",
            "name": "Pub/Sub",
            "usage": f"{n} messages · {pubsub_bytes / 1000:,.0f} KB billed",
            "usd": pubsub_bytes / TIB * PRICES["pubsub_tib"],
        },
        {
            "id": "gcs",
            "name": "Cloud Storage",
            "usage": f"{index_reads} object reads",
            "usd": index_reads * PRICES["storage_class_b_op"],
        },
        {
            "id": "scheduler",
            "name": "Cloud Scheduler",
            "usage": f"{SCHEDULER_JOBS} jobs for {elapsed_s:.0f} s",
            "usd": scheduler_share * PRICES["scheduler_job_month"],
        },
        {
            "id": "gemini",
            "name": "Gemini API",
            "usage": "Not used by load runs (real inquiries and Talk to an agent use it)",
            "usd": 0.0,
        },
        {
            "id": "gmail",
            "name": "Gmail API",
            "usage": "Emails are captured in load runs; Gmail itself has no per-call charge",
            "usd": 0.0,
        },
    ]
    total = sum(s["usd"] for s in services)
    return {
        "services": services,
        "total_usd": total,
        "per_inquiry_usd": total / n if n else 0.0,
    }


def add(spent: dict | None, run: dict) -> dict:
    """Running totals by service, with one more finished run's estimate added."""
    spent = spent or {"runs": 0, "inquiries": 0, "services": {}, "total_usd": 0.0}
    services = dict(spent.get("services") or {})
    for s in run["cost"]["services"]:
        before = services.get(s["id"], {}).get("usd", 0.0)
        services[s["id"]] = {"name": s["name"], "usd": before + s["usd"]}
    return {
        "runs": spent.get("runs", 0) + 1,
        "inquiries": spent.get("inquiries", 0) + run["inquiries"],
        "services": services,
        "total_usd": spent.get("total_usd", 0.0) + run["cost"]["total_usd"],
    }

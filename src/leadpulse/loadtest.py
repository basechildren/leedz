"""Load test runs: tagging, the Gmail source, and latency metrics from stored timestamps.

A run is a short id. Every inquiry in it carries ``load_run=<id>`` (API runs also use the
Idempotency-Key ``load-<id>-<n>``), which keeps it on the deterministic, capture-only path in the
worker and lets the console hide it. Metrics are computed from the timestamps each inquiry already
stores, so they work the same against SQLite, the emulators and Cloud Firestore, and nothing runs
in the background on the API.
"""

import math
import re
import statistics
import time
from email.message import EmailMessage

from leadpulse.models import PROPERTIES, TERMINAL

MAX_RUN = 200
RUN_ID = re.compile(r"^[a-z0-9]{4,16}$")
REGISTRY = "load-runs"  # meta document listing recent runs and the setup each ran against
KEEP_RUNS = 100
HEADER = "X-LeadPulse-Load-Run"
QUESTIONS = [
    "Can I bring my indoor cat? Would the owner consider a lower rent?",
    "How much is the security deposit?",
    "Is parking included?",
    "What is the lease length?",
]


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (the value at or below which q of the samples fall)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * q) - 1)]


def summary(values: list[float]) -> dict | None:
    if not values:
        return None
    return {
        "n": len(values),
        "p50": round(statistics.median(values), 1),
        "p95": round(percentile(values, 0.95), 1),
        "p99": round(percentile(values, 0.99), 1),
        "max": round(max(values), 1),
    }


def delivery_start(row: dict) -> float | None:
    starts = [d["started"] for d in (row.get("deliveries") or {}).values() if d.get("started")]
    return min(starts) if starts else None


def metrics(run_id: str, rows: list[dict], now: float | None = None) -> dict:
    """Counts, throughput, end-to-end and per-stage latency (ms) for one run's inquiries.

    Stages, from the inquiry's own timestamps:
      intake      email arrived in Gmail -> push (or poll) noticed it (Gmail runs only)
      publish     created -> dispatched (API stored it, Pub/Sub accepted the message)
      queue       dispatched (or created, locally) -> claimed by a worker
      processing  claimed -> first email started (retrieval, extraction, answer)
      delivery    first email started -> completed
    """
    now = time.time() if now is None else now
    done = [r for r in rows if r["state"] in TERMINAL and r.get("completed")]
    start = min((r["created"] for r in rows), default=now)
    end = max((r["completed"] for r in done), default=now)
    if len(done) < len(rows):
        end = now  # still running: throughput so far
    e2e = [(r["completed"] - r["created"]) * 1000 for r in done]

    def stage(a, b) -> list[float]:
        return [(b(r) - a(r)) * 1000 for r in done if a(r) and b(r) and b(r) >= a(r)]

    stages = {
        "intake": stage(
            lambda r: (r.get("intake") or {}).get("received"),
            lambda r: (r.get("intake") or {}).get("noticed"),
        ),
        "publish": stage(lambda r: r["created"], lambda r: r.get("dispatched")),
        "queue": stage(lambda r: r.get("dispatched") or r["created"], lambda r: r.get("claimed")),
        "processing": stage(lambda r: r.get("claimed"), delivery_start),
        "delivery": stage(delivery_start, lambda r: r["completed"]),
    }
    points = zip(done, e2e, strict=True)
    series = sorted(
        ({"t": round(r["completed"] - start, 2), "ms": round(ms, 1)} for r, ms in points),
        key=lambda p: p["t"],
    )
    elapsed = max(end - start, 1e-6)
    return {
        "run": run_id,
        "accepted": len(rows),
        "completed": len(done),
        "failed": sum(r["state"] == "FAILED" for r in done),
        "escalated": sum(r["state"] == "ESCALATED" for r in done),
        "in_flight": len(rows) - len(done),
        "retried": sum(r.get("generation", 0) > 1 for r in rows),
        "elapsed_s": round(end - start, 2) if rows else 0.0,
        "throughput_per_s": round(len(done) / elapsed, 2) if done else 0.0,
        "e2e_ms": summary(e2e),
        "stages": [{"name": name, **(summary(v) or {"n": 0})} for name, v in stages.items()],
        "series": series[-400:],
    }


def plan(count: int, properties: list[str] | None = None) -> list[tuple[str, str]]:
    """(property, question) for each inquiry of a run, cycling through the chosen properties."""
    props = [p for p in (properties or PROPERTIES) if p in PROPERTIES] or list(PROPERTIES)
    return [(props[i % len(props)], QUESTIONS[i % len(QUESTIONS)]) for i in range(count)]


def email(run_id: str, n: int, prop: str, question: str) -> bytes:
    """A synthetic inbound email for the Gmail source of a load run."""
    msg = EmailMessage()
    msg["From"] = f"load-{run_id}-{n}@example.test"
    msg["To"] = "leasing@example.test"
    msg["Subject"] = f"[load {run_id} #{n}] Question about {prop.replace('-', ' ').title()}"
    msg["Message-ID"] = f"<load-{run_id}-{n}@leadpulse.example.test>"
    msg[HEADER] = run_id
    msg.set_content(question)
    return bytes(msg)


def run_info(run_id: str, body: dict, now: float | None = None) -> dict:
    """Validate what a client says about a run: its size, source and the worker setup."""
    size = int(body.get("size", 0))
    if not 1 <= size <= MAX_RUN:
        raise ValueError(f"size must be 1 to {MAX_RUN}")
    source = body.get("source", "api")
    if source not in ("api", "gmail"):
        raise ValueError("source must be api or gmail")
    workers = body.get("workers")
    if workers is not None and not (isinstance(workers, int) and 1 <= workers <= 100):
        raise ValueError("workers must be a whole number from 1 to 100")
    group = body.get("group")
    if group is not None and not RUN_ID.fullmatch(str(group)):
        raise ValueError("a group id is 4 to 16 lowercase letters or digits")
    setup = body.get("setup") or {}
    if not isinstance(setup, dict) or len(setup) > 10:
        raise ValueError("setup is an object of at most 10 settings")
    setup = {str(k)[:40]: str(v)[:80] for k, v in setup.items()}
    named = f"{workers} worker{'s' if workers != 1 else ''}" if workers else ""
    if workers and body.get("pinned") is False:
        named = "up to " + named  # an autoscaling tier: at most this many workers
    label = str(body.get("label") or named)[:60]
    return {
        "run": run_id,
        "size": size,
        "source": source,
        "label": label,
        "workers": workers,
        "pinned": body.get("pinned") is not False,
        "group": group,
        "setup": setup,
        "started": time.time() if now is None else now,
    }


STALE_SECONDS = 10 * 60  # a run with no progress for this long may be deleted even if unfinished


def still_running(rows: list[dict], info: dict | None, now: float | None = None) -> bool:
    """True while a run is in progress: inquiries still being sent or processed recently."""
    now = time.time() if now is None else now
    recent = now - STALE_SECONDS
    for r in rows:
        if r["state"] in TERMINAL:
            continue
        touched = max(r.get("created") or 0, r.get("dispatched") or 0, r.get("claimed") or 0)
        if touched > recent:
            return True
    # Registered but not all of its inquiries have arrived yet (the browser is still sending).
    return bool(info) and len(rows) < info["size"] and info["started"] > recent


def unregister(registry: dict | None, run_id: str) -> dict:
    """The registry without this run (the money it spent stays in the running total)."""
    registry = registry or {}
    return {**registry, "runs": [r for r in registry.get("runs", []) if r["run"] != run_id]}


def register(registry: dict | None, info: dict) -> dict:
    """The registry with this run first (replacing an earlier entry for the same id)."""
    registry = registry or {}
    runs = [r for r in registry.get("runs", []) if r["run"] != info["run"]]
    return {**registry, "runs": [info, *runs][:KEEP_RUNS]}


def record_cost(registry: dict | None, run_id: str, estimate: dict, inquiries: int) -> dict | None:
    """Add a finished run's cost estimate to the running total, once per run."""
    registry = registry or {}
    runs = registry.get("runs", [])
    entry = next((r for r in runs if r["run"] == run_id), None)
    if not entry or "cost_usd" in entry:
        return None  # unknown run, or already counted: nothing to write
    run = {"inquiries": inquiries, "cost": estimate}
    return {
        **registry,
        "runs": [{**r, "cost_usd": estimate["total_usd"]} if r is entry else r for r in runs],
        "spent": add_spend(registry.get("spent"), run),
    }


# --- Cloud cost estimation --------------------------------------------------------------------

# USD list prices for us-central1, checked 2026-12-04. Load runs never call Gemini, so it has no
# rate here.
PRICES = {
    "run_vcpu_second": 0.000024,
    "run_gib_second": 0.0000025,
    "run_request": 0.40 / 1_000_000,
    "firestore_read": 0.03 / 100_000,
    "firestore_write": 0.09 / 100_000,
    "pubsub_tib": 40.0,
    "storage_class_b_op": 0.0004 / 1_000,
    "scheduler_job_month": 0.10,  # per job per 31 days
}

CPU = 1
MEMORY_GIB = 0.5
TRANSACTIONS = 4
PUBSUB_BYTES = 2 * 1000
POLL_SECONDS = 1.5
INDEX_OBJECTS = 6
SCHEDULER_JOBS = 2  # outbox sweep and Gmail sync (infra/application/main.tf)
API_REQUEST_SECONDS = 0.05
MONTH_SECONDS = 31 * 24 * 3600  # Scheduler bills a job per 31 days
TIB = 2**40


def _busy_seconds(intervals: list[tuple[float, float]]) -> float:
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


def estimate_cost(rows: list[dict], elapsed_s: float, workers: int | None) -> dict:
    """{services: [{id, name, usage, usd}], total_usd, per_inquiry_usd} for one run."""
    n = len(rows)
    polls = int(elapsed_s / POLL_SECONDS) + 1 if n else 0
    short = API_REQUEST_SECONDS
    accepted = [(r["created"] - short, r["dispatched"]) for r in rows if r.get("dispatched")]
    api_seconds = (_busy_seconds(accepted) if accepted else n * short) + polls * short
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


def add_spend(spent: dict | None, run: dict) -> dict:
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

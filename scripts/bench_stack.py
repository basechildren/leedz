"""Load test the local compose stack with different worker replica counts.

Usage: make bench   (or: uv run python scripts/bench_stack.py --workers 1 4 --count 100)
For each replica count it runs `docker compose up -d --scale worker=N`, sends a burst of unique
inquiries to the API, waits until every one is terminal, and records throughput and latency
(accepted → completed, from the inquiry records). Results go to docs/evidence/local-load.md.
"""

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8010"
TERMINAL = {"ANSWERED", "ESCALATED", "FAILED"}
MESSAGES = [
    "Can I bring my indoor cat? Would the owner consider a lower rent?",
    "How much is the security deposit?",
    "Is parking included?",
    "What is the lease length?",
]


def call(path: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(API + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=60) as response:
        return json.load(response)


def wait_healthy(timeout: float = 180) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if all(s["ok"] for s in call("/api/system")):
                return
        except OSError:
            pass
        time.sleep(1)
    raise SystemExit("stack did not become healthy")


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * q) - 1)]


def compose(*args: str, cache: str = "redis") -> None:
    env = {**os.environ, "CACHE_MODE": cache}
    subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True, capture_output=True, env=env)


def run(workers: int, count: int, concurrency: int, cache: str = "redis") -> dict:
    compose("up", "-d", "--scale", f"worker={workers}", cache=cache)
    wait_healthy()
    time.sleep(3)  # let nginx resolve every replica
    run_id = uuid.uuid4().hex[:8]
    for prop in ("aspen-court", "pine-court"):  # warm each worker's handbook index
        call(
            "/api/inquiries",
            {"property_id": prop, "source_id": f"warm-{run_id}-{prop}", "message": MESSAGES[0]},
        )
    time.sleep(3)

    def send(i: int) -> str:
        body = {
            "property_id": ("aspen-court", "pine-court")[i % 2],
            "source_id": f"bench-{run_id}-{i}",
            "message": MESSAGES[i % len(MESSAGES)],
            "reply_to": f"bench-{run_id}-{i}@example.com",
        }
        return call("/api/inquiries", body)["id"]

    started = time.time()
    with ThreadPoolExecutor(concurrency) as pool:
        ids = list(pool.map(send, range(count)))
    accepted = time.time()
    rows: dict[str, dict] = {}
    deadline = time.monotonic() + 600
    while len(rows) < count and time.monotonic() < deadline:
        for row in call("/api/inquiries?limit=200"):
            if row["id"] in ids and row["state"] in TERMINAL:
                rows[row["id"]] = row
        time.sleep(0.5)
    done = list(rows.values())
    latency = [(r["completed"] - r["created"]) * 1000 for r in done if r["completed"]]
    finished = max(r["completed"] for r in done) if done else time.time()
    return {
        "cache": cache,
        "workers": workers,
        "inquiries": count,
        "completed": len(done),
        "failed": sum(r["state"] == "FAILED" for r in done),
        "retried": sum(r["generation"] > 1 for r in done),
        "submit_seconds": round(accepted - started, 2),
        "total_seconds": round(finished - started, 2),
        "throughput_per_s": round(len(done) / (finished - started), 2),
        "p50_ms": round(statistics.median(latency), 1) if latency else None,
        "p95_ms": round(percentile(latency, 0.95), 1) if latency else None,
        "max_ms": round(max(latency), 1) if latency else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 4])
    parser.add_argument("--count", type=int, default=100, choices=range(1, 201), metavar="1..200")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cache", nargs="+", default=["redis", "off"], choices=["redis", "off"])
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "evidence" / "local-load.md")
    args = parser.parse_args()
    # Start from a fresh stack with the normal settings (e.g. after `make e2e`).
    compose("up", "-d", "--build", "--force-recreate", "--remove-orphans")
    results = []
    raw = []
    for cache in args.cache:
        for workers in args.workers:
            runs = []
            for repeat in range(1, args.repeats + 1):
                result = {"repeat": repeat, **run(workers, args.count, args.concurrency, cache)}
                print(result, flush=True)
                runs.append(result)
            raw.extend(runs)
            results.append(
                {
                    "cache": cache,
                    "workers": workers,
                    "runs": len(runs),
                    "completed": sum(r["completed"] for r in runs),
                    "retried": sum(r["retried"] for r in runs),
                    "median_throughput_per_s": statistics.median(
                        r["throughput_per_s"] for r in runs
                    ),
                    "median_p50_ms": statistics.median(r["p50_ms"] for r in runs),
                    "median_p95_ms": statistics.median(r["p95_ms"] for r in runs),
                    "worst_max_ms": max(r["max_ms"] for r in runs),
                }
            )
    compose("up", "-d", "--scale", "worker=1")

    def table(items: list[dict]) -> list[str]:
        header = "| " + " | ".join(items[0]) + " |"
        rule = "|" + "---|" * len(items[0])
        return [
            header,
            rule,
            *("| " + " | ".join(str(v) for v in r.values()) + " |" for r in items),
        ]

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "\n".join(
            [
                "# Local load test",
                "",
                "Generated by `make bench` (scripts/bench_stack.py) on "
                + time.strftime("%Y-%m-%d %H:%M %Z")
                + ".",
                "",
                "Setup: the docker compose stack (API, nginx, `worker` × N, Pub/Sub and Firestore",
                "emulators, fake-gcs-server, Redis cache, Mailpit SMTP, fake extraction backend).",
                f"Each run sends {args.count} unique inquiries from {args.concurrency} client",
                "threads, alternating Aspen Court and Pine Court and four question mixes, then",
                "waits until all are terminal. Latency is accepted → completed from the stored",
                "timestamps.",
                f"Host: {platform.system()} {platform.machine()}, "
                f"Python {platform.python_version()}.",
                "",
                "## Summary (median of the repeats)",
                "",
                *table(results),
                "",
                "## Every run",
                "",
                *table(raw),
                "",
                "`cache=redis` is the normal setting: each worker builds its BM25 index once and",
                "Redis holds search results, so an inquiry costs a few milliseconds of CPU.",
                "`cache=off` rebuilds the index from the PDF for every search, a CPU-heavy",
                "worst case that shows how the worker tier scales when it is the bottleneck.",
                "",
                "Caveats: every container shares one laptop, and both emulators are single",
                "processes, so these numbers show relative scaling of the worker tier, not cloud",
                "performance. Each local worker serves pushes concurrently (Cloud Run's worker is",
                "limited to one request per instance).",
                "",
            ]
        )
    )
    print("wrote", args.output.relative_to(ROOT))


if __name__ == "__main__":
    main()

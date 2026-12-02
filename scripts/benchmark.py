"""Burst through FastAPI and its normal workers, using a fresh store for each repetition.

Usage: make bench   (or: uv run python scripts/benchmark.py --count 50 --threads 1 2 --repeats 3)
"""

import argparse
import csv
import json
import math
import platform
import statistics
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import EXAMPLE


def run(count, threads, repeat, cache):
    with tempfile.TemporaryDirectory() as directory:
        cfg = Settings(
            _env_file=None,
            sqlite_path=Path(directory) / "db.sqlite",
            worker_threads=threads,
            local_poll_seconds=0.02,
            cache_mode=cache,
        )
        with TestClient(create_app(cfg)) as client:
            start = time.monotonic()
            for i in range(count):
                response = client.post(
                    "/api/inquiries",
                    json={
                        "property_id": ["aspen-court", "pine-court"][i % 2],
                        "source_id": str(i),
                        "message": EXAMPLE if i % 2 else "Is parking included?",
                    },
                )
                response.raise_for_status()
            while True:
                rows = client.get("/api/inquiries", params={"limit": count}).json()
                if all(r["completed"] for r in rows) or time.monotonic() - start > 120:
                    break
                time.sleep(0.02)
            elapsed = time.monotonic() - start
        good = [r for r in rows if r["state"] in ("ANSWERED", "ESCALATED")]
        lat = sorted((r["completed"] - r["created"]) * 1000 for r in good)
        metrics = {
            "repeat": repeat,
            "threads": threads,
            "cache": cache,
            "attempted": count,
            "completed": len(good),
            "failed": sum(r["state"] == "FAILED" for r in rows),
            "unfinished": sum(r["completed"] is None for r in rows),
            "seconds": round(elapsed, 3),
            "per_second": round(len(good) / elapsed, 2),
            "p50_ms": round(statistics.median(lat), 1) if lat else None,
            "p95_ms": round(lat[math.ceil(len(lat) * 0.95) - 1], 1) if lat else None,
        }
        detail = [
            {
                "repeat": repeat,
                "threads": threads,
                "cache": cache,
                "id": r["id"],
                "state": r["state"],
                "accepted": r["created"],
                "claimed": r.get("claimed"),
                "completed": r["completed"],
            }
            for r in rows
        ]
        return metrics, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=50, choices=range(1, 201), metavar="1..200")
    parser.add_argument("--threads", nargs="+", type=int, choices=range(1, 9), default=[1, 2])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cache", choices=["off", "memory"], default="memory")
    parser.add_argument("--output", type=Path, default=Path(".leadpulse/benchmark"))
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    summary = []
    details = []
    for workers in args.threads:
        for repeat in range(1, args.repeats + 1):
            row, raw = run(args.count, workers, repeat, args.cache)
            print(row, flush=True)
            summary.append(row)
            details.extend(raw)
    for name, values in [("summary", summary), ("inquiries", details)]:
        with (args.output / (name + ".csv")).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(values[0]))
            writer.writeheader()
            writer.writerows(values)
    (args.output / "environment.json").write_text(
        json.dumps(
            {
                "profile": (
                    "in-process FastAPI TestClient, SQLite WAL, PDF,"
                    " deterministic extraction, captured mail"
                ),
                "python": platform.python_version(),
                "os": platform.system(),
                "arch": platform.machine(),
                "poll_seconds": 0.02,
            },
            indent=2,
        )
        + "\n"
    )
    return int(any(row["completed"] != args.count for row in summary))


if __name__ == "__main__":
    raise SystemExit(main())

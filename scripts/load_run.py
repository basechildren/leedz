"""Run one tagged load test through the API, as the console's Load test page does, and wait for it.

Records the run (size and the worker setup it ran against) with POST /api/load/<run>, sends the
inquiries 8 at a time with Idempotency-Key load-<run>-<n>, polls /api/load/<run> until every
inquiry is finished, and prints one JSON line of metrics. Load inquiries always use the
deterministic extractor and captured email, so a run costs no model calls and sends no mail.

  uv run python scripts/load_run.py --size 200 --workers 4 --group sweep01
  uv run python scripts/load_run.py --api https://leadpulse-api-...run.app --identity-token ...

--identity-token adds `gcloud auth print-identity-token` as a bearer token, for the private
Cloud Run API.
"""

import argparse
import json
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from leadpulse.loadtest import plan  # noqa: E402

BATCH = 8


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--api", default="http://127.0.0.1:8010")
    parser.add_argument("--size", type=int, default=200)
    parser.add_argument("--workers", type=int, help="worker instances this run ran against")
    parser.add_argument("--group", help="sweep id shared by the runs of one comparison")
    parser.add_argument("--label", default="")
    parser.add_argument("--setup", default="{}", help="JSON object of other settings to record")
    parser.add_argument("--identity-token", action="store_true")
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()

    headers = {"Content-Type": "application/json"}
    if args.identity_token:
        token = subprocess.run(
            ["gcloud", "auth", "print-identity-token"], capture_output=True, text=True, check=True
        ).stdout.strip()
        headers["Authorization"] = "Bearer " + token

    def call(path: str, body: dict | None = None, extra: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = Request(args.api + path, data=data, headers={**headers, **(extra or {})})
        with urlopen(req, timeout=60) as response:
            return json.load(response)

    run = secrets.token_hex(4)
    setup = json.loads(args.setup)
    info: dict = {"size": args.size, "source": "api", "label": args.label, "setup": setup}
    if args.workers:
        info["workers"] = args.workers
    if args.group:
        info["group"] = args.group
    call(f"/api/load/{run}", info)

    def send(item: tuple[int, tuple[str, str]]) -> None:
        n, (prop, question) = item
        body = {
            "property_id": prop,
            "message": question,
            "reply_to": f"load-{run}-{n}@example.test",
            "load_run": run,
        }
        call("/api/inquiries", body, {"Idempotency-Key": f"load-{run}-{n}"})

    with ThreadPoolExecutor(BATCH) as pool:
        list(pool.map(send, enumerate(plan(args.size))))

    deadline = time.monotonic() + args.timeout
    while True:
        metrics = call(f"/api/load/{run}")
        if metrics["completed"] >= args.size or time.monotonic() > deadline:
            break
        time.sleep(1)
    stages = {s["name"]: s for s in metrics["stages"] if s.get("n")}
    e2e = metrics["e2e_ms"] or {}
    print(
        json.dumps(
            {
                "run": run,
                "workers": args.workers,
                "completed": metrics["completed"],
                "failed": metrics["failed"],
                "throughput_per_s": metrics["throughput_per_s"],
                "p50": e2e.get("p50"),
                "p95": e2e.get("p95"),
                "p99": e2e.get("p99"),
                "queue_p50": stages.get("queue", {}).get("p50"),
                "queue_p95": stages.get("queue", {}).get("p95"),
            }
        ),
        flush=True,
    )
    if metrics["completed"] < args.size:
        sys.exit(f"run {run}: only {metrics['completed']}/{args.size} finished in time")


if __name__ == "__main__":
    main()

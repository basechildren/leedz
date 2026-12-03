"""Local stand-in for Cloud Scheduler: POST /ops/sweep, /ops/gmail-sync and /ops/gmail-watch."""

import os
import time
from urllib.request import Request, urlopen

API = os.environ.get("API_URL", "http://api:8080")
JOBS = {
    "/ops/sweep": float(os.environ.get("SWEEP_SECONDS", "60")),
    "/ops/gmail-sync": float(os.environ.get("GMAIL_SYNC_SECONDS", "300")),
    "/ops/gmail-watch": float(os.environ.get("GMAIL_WATCH_SECONDS", "86400")),
}


def main() -> None:
    due = {path: time.monotonic() + 5 for path in JOBS}
    while True:
        now = time.monotonic()
        for path, interval in JOBS.items():
            if now < due[path]:
                continue
            due[path] = now + interval
            try:
                with urlopen(Request(API + path, method="POST"), timeout=60) as response:
                    print(path, response.status, response.read().decode(), flush=True)
            except Exception as exc:
                print(path, "failed", type(exc).__name__, exc, flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()

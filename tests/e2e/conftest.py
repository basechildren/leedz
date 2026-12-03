import json
import os
import time
from urllib.request import urlopen

import pytest


@pytest.fixture(scope="session", autouse=True)
def stack_ready():
    """Wait for the API and every dependency to report healthy (only under `make e2e`)."""
    if os.environ.get("E2E") != "1":
        return
    api = os.environ.get("E2E_API", "http://127.0.0.1:8010")
    deadline = time.monotonic() + 180
    while True:
        try:
            with urlopen(api + "/api/status", timeout=5) as response:
                report = json.load(response)
            services = [
                s
                for group in report["groups"]
                for s in group["services"]
                if s["state"] != "not_configured"
            ]
            # The last raw result, not just the state: one bad check still reads "operational".
            good = [s["history"] and s["history"][-1]["state"] == "operational" for s in services]
            if services and all(good):
                return
        except OSError:
            pass
        if time.monotonic() > deadline:
            pytest.exit("local stack did not become healthy; see `docker compose logs`")
        time.sleep(1)

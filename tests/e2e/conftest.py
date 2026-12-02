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
            with urlopen(api + "/api/system", timeout=5) as response:
                body = response.read().decode()
            if '"ok":false' not in body.replace(" ", ""):
                return
        except OSError:
            pass
        if time.monotonic() > deadline:
            pytest.exit("local stack did not become healthy; see `docker compose logs`")
        time.sleep(1)

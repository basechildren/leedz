import re

from fastapi.testclient import TestClient
from packaging.version import Version

from leadpulse.api import create_app


def test_health_check() -> None:
    response = TestClient(create_app()).get("/health")
    payload = response.json()

    assert response.status_code == 200
    assert set(payload) == {"status", "version", "git_sha"}
    assert payload["status"] == "ok"

    Version(payload["version"])
    git_sha = payload["git_sha"]
    assert git_sha == "dev" or re.fullmatch(r"[0-9a-f]{7,40}", git_sha) is not None

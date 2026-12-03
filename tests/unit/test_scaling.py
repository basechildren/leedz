"""Worker tier size: read for every run, pinned for comparisons, always restored. No cloud calls."""

import json

import pytest
from fastapi.testclient import TestClient

from leadpulse import scaling
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.workflow import Workflow


def settings(tmp_path, **overrides) -> Settings:
    values = {"sqlite_path": tmp_path / "db.sqlite", **overrides}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


class Response:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self.body = body or {}
        self.content = json.dumps(self.body).encode()

    def json(self):
        return self.body


class FakeCloudRun:
    """Just enough of the Cloud Run Admin API v2 for one service."""

    def __init__(self, low=0, high=2, allowed=True):
        self.service = {
            "name": "projects/p/locations/us-central1/services/leadpulse-worker",
            "ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY",
            "etag": "e1",
            "template": {
                "revision": "",
                "scaling": {"minInstanceCount": low, "maxInstanceCount": high},
                "maxInstanceRequestConcurrency": 1,
                "containers": [{"image": "app@sha256:abc", "env": [{"name": "A", "value": "1"}]}],
            },
            "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
            "reconciling": False,
        }
        self.allowed = allowed
        self.patches: list[dict] = []

    def get(self, url, timeout=None):
        return Response(200, json.loads(json.dumps(self.service)))

    def patch(self, url, params=None, data=None, headers=None, timeout=None):
        if not self.allowed:
            return Response(403, {"error": {"message": "Permission denied"}})
        body = json.loads(data or "{}")
        self.patches.append(body)
        self.service = {**body, "etag": "e" + str(len(self.patches) + 1)}
        return Response(200, {"name": "operations/x"})


@pytest.fixture
def cloud(monkeypatch):
    fake = FakeCloudRun()
    monkeypatch.setattr(scaling, "_session", lambda: fake)
    monkeypatch.setattr(scaling.time, "sleep", lambda s: None)
    monkeypatch.setattr(scaling, "backend", lambda cfg: "cloud run")
    return fake


def test_cloud_setup_reads_min_max_and_concurrency():
    setup = scaling.cloud_setup(FakeCloudRun(low=0, high=2).service)
    assert setup == {
        "platform": "cloud run",
        "min": 0,
        "max": 2,
        "concurrency": 1,
        "workers": 2,
        "pinned": False,
    }
    assert scaling.cloud_setup({"template": {}})["workers"] is None


def test_pin_and_restore_on_cloud_run_change_only_the_scaling(tmp_path, cloud):
    cfg = settings(tmp_path)
    store = Workflow(cfg).store
    now = scaling.pin(cfg, store, 4)
    assert now["workers"] == 4 and now["pinned"]
    sent = cloud.patches[-1]
    # Everything else goes back exactly as read: ingress, image, env.
    assert sent["ingress"] == "INGRESS_TRAFFIC_INTERNAL_ONLY" and sent["etag"] == "e1"
    assert sent["template"]["containers"][0]["image"] == "app@sha256:abc"
    assert sent["template"]["scaling"] == {"minInstanceCount": 4, "maxInstanceCount": 4}
    assert "revision" not in sent["template"]

    scaling.pin(cfg, store, 8)  # a sweep pins again; restore still goes to the original
    assert (store.meta(scaling.OVERRIDE) or {})["previous"]["max"] == 2
    assert (scaling.restore(cfg, store) or {})["max"] == 2
    assert cloud.service["template"]["scaling"] == {"minInstanceCount": 0, "maxInstanceCount": 2}
    assert not store.meta(scaling.OVERRIDE) and scaling.restore(cfg, store) is None


def test_missing_permission_is_a_clear_403(tmp_path, cloud):
    cloud.allowed = False
    cfg = settings(tmp_path)
    client = TestClient(create_app(cfg, Workflow(cfg)))
    answer = client.post("/api/load/workers", json={"workers": 2})
    assert answer.status_code == 403
    assert "roles/run.developer" in answer.json()["detail"]
    assert "iam.serviceAccountUser" in answer.json()["detail"]
    assert client.post("/api/load/workers", json={"workers": 3}).status_code == 400


def test_a_forgotten_pin_is_restored_by_the_sweep(tmp_path, cloud):
    cfg = settings(tmp_path)
    store = Workflow(cfg).store
    scaling.pin(cfg, store, 8)
    at = (store.meta(scaling.OVERRIDE) or {})["at"]
    assert scaling.restore_if_stale(cfg, store, now=at + 60) is None
    restored = scaling.restore_if_stale(cfg, store, now=at + scaling.OVERRIDE_TTL + 1)
    assert restored and restored["min"] == 0
    assert cloud.service["template"]["scaling"]["minInstanceCount"] == 0


def test_every_run_records_its_workers_even_when_the_client_does_not_say(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    client = TestClient(create_app(cfg, Workflow(cfg)))
    monkeypatch.setattr(
        scaling,
        "current",
        lambda cfg: {"platform": "cloud run", "min": 0, "max": 2, "workers": 2, "pinned": False},
    )
    info = client.post("/api/load/ab12cd", json={"size": 10, "source": "api"}).json()
    assert info["workers"] == 2 and info["label"] == "up to 2 workers" and not info["pinned"]
    assert info["setup"]["platform"] == "cloud run" and info["setup"]["max"] == "2"

    monkeypatch.setattr(scaling, "current", lambda cfg: {"platform": None, "workers": None})
    unknown = client.post("/api/load/ef34ab", json={"size": 10}).json()
    assert unknown["workers"] is None and unknown["label"] == ""
    # A client that knows (the sweep script) is believed.
    told = client.post("/api/load/cd56ef", json={"size": 10, "workers": 4}).json()
    assert told["workers"] == 4 and told["label"] == "4 workers"


def test_local_scaler_backend_and_tier_endpoint(tmp_path, monkeypatch):
    cfg = settings(tmp_path, scaler_url="http://scaler:8099")
    calls = []
    running = [2]

    def fake_scaler(cfg, body=None, timeout=5):
        calls.append(body)
        if body:
            running[0] = body["workers"]
        return {"running": running[0], "containers": running[0]}

    monkeypatch.setattr(scaling, "_scaler", fake_scaler)
    client = TestClient(create_app(cfg, Workflow(cfg)))
    tier = client.get("/api/load/workers").json()
    assert tier["backend"] == "docker compose" and tier["current"]["workers"] == 2
    assert tier["choices"] == [1, 2, 4, 8] and tier["override"] is None
    assert client.post("/api/load/workers", json={"workers": 4}).json()["workers"] == 4
    assert client.post("/api/load/workers/restore").json()["restored"]["workers"] == 2
    assert calls[-1] == {"workers": 2}


def test_no_backend_cannot_pin(tmp_path):
    cfg = settings(tmp_path)
    assert scaling.backend(cfg) is None
    client = TestClient(create_app(cfg, Workflow(cfg)))
    assert client.post("/api/load/workers", json={"workers": 2}).status_code == 400
    assert client.get("/api/load/workers").json()["current"]["platform"] == "in process"

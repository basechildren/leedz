import pytest
from fastapi.testclient import TestClient

from leadpulse import status
from leadpulse.api import create_app
from leadpulse.config import Settings


def test_state_thresholds():
    assert status.state_of(True, 40) == status.OPERATIONAL
    assert status.state_of(True, status.DEGRADED_MS) == status.OPERATIONAL
    assert status.state_of(True, status.DEGRADED_MS + 1) == status.DEGRADED
    assert status.state_of(False, 3) == status.DOWN


def test_overall_banner():
    o, d, x = status.OPERATIONAL, status.DEGRADED, status.DOWN
    assert status.overall([o, o, o]) == "operational"
    assert status.overall([o, d, o]) == "degraded"
    assert status.overall([o, x, o, o]) == "partial_outage"
    assert status.overall([x, x, o, o]) == "major_outage"
    assert status.overall([]) == "operational"


def test_history_uptime_and_incidents():
    monitor = status.Monitor([("redis", "redis://x"), ("api", "http://x")])
    t0 = 1_000_000.0
    for i in range(4):
        monitor.record("api", True, 20, at=t0 + i * 10)
    monitor.record("redis", True, 5, at=t0)
    monitor.record("redis", True, 400, at=t0 + 10)  # slow: degraded, opens an incident
    monitor.record("redis", False, 1000, "ConnectionError", at=t0 + 20)  # becomes an outage
    monitor.record("redis", True, 6, at=t0 + 140)  # recovered: incident closes

    snap = monitor.snapshot(emulated=True)
    services = {s["id"]: s for g in snap["groups"] for s in g["services"]}
    assert [g["name"] for g in snap["groups"]] == ["Application", "Supporting"]
    assert services["redis"]["state"] == status.OPERATIONAL and services["redis"]["ms"] == 6
    assert services["redis"]["uptime"] == 75.0  # 3 of 4 checks were not down
    assert [h["state"] for h in services["redis"]["history"]] == [
        "operational", "degraded", "down", "operational",
    ]  # fmt: skip
    assert snap["overall"] == "operational"
    [incident] = snap["incidents"]
    assert incident["service"] == "redis" and incident["name"] == "Redis"
    assert incident["state"] == status.DOWN
    assert (incident["start"], incident["end"], incident["minutes"]) == (t0 + 10, t0 + 140, 2.2)


def test_history_is_bounded_and_open_incidents_report_live_state():
    monitor = status.Monitor([("worker", "http://x")])
    for i in range(status.HISTORY + 10):
        monitor.record("worker", True, 10, at=float(i))
    monitor.record("worker", False, 2000, "URLError", at=1e9)
    snap = monitor.snapshot()
    service = snap["groups"][0]["services"][0]
    assert len(service["history"]) == status.HISTORY
    assert snap["overall"] == "major_outage"  # the only service is down
    assert snap["incidents"][0]["end"] is None


def test_check_all_uses_the_probe_and_status_endpoint(tmp_path):
    calls = []

    def fake(url):
        calls.append(url)
        return (url != "http://down", 12.0, "ok" if url != "http://down" else "URLError")

    monitor = status.Monitor([("api", "http://up"), ("mailpit", "http://down")], check=fake)
    monitor.check_all()
    assert sorted(calls) == ["http://down", "http://up"]
    assert monitor.snapshot()["overall"] == "major_outage"  # 1 of 2 down

    cfg = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
        system_checks="api=http://127.0.0.1:9",
    )
    body = TestClient(create_app(cfg)).get("/api/status").json()
    assert body["window"] == status.HISTORY and body["degraded_ms"] == status.DEGRADED_MS
    assert body["groups"][0]["services"][0]["name"] == "API"


def cloud_settings(tmp_path, **extra):
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
        profile="gcp",
        handbook_bucket="bucket",
        handbook_prefix="packets/abc",
        cache_mode="memory",
        delivery_mode="capture",
        voice_mode="off",
        **extra,
    )


def test_gcp_profile_lists_the_cloud_services(tmp_path):
    import time
    from types import SimpleNamespace

    from leadpulse.storage import SQLiteStore

    store = SQLiteStore(tmp_path / "db.sqlite")
    app = SimpleNamespace(store=store)
    checks, off = status.deployment_checks(cloud_settings(tmp_path), lambda: app)
    names = [n for n, _ in checks]
    assert names == ["api", "firestore", "pubsub", "worker", "gcs", "scheduler"]
    assert [n for n, _ in off] == ["redis", "gemini", "gmail", "mail", "voice"]

    # gcs needs a real bucket; everything else runs against the SQLite store.
    monitor = status.Monitor([c for c in checks if c[0] != "gcs"], unconfigured=off)
    monitor.check_all()
    snap = monitor.snapshot()
    services = {s["id"]: s for g in snap["groups"] for s in g["services"]}
    assert [g["name"] for g in snap["groups"]] == ["Application", "Google Cloud", "Supporting"]
    assert services["scheduler"]["state"] == status.DEGRADED  # no sweep recorded yet
    assert services["worker"]["detail"] == "idle, no inquiries yet"
    for name in ("redis", "gemini", "gmail", "mail", "voice"):
        assert services[name]["state"] == status.NOT_CONFIGURED
        assert services[name]["history"] == [] and services[name]["detail"]
    assert snap["overall"] == "degraded"  # unconfigured services never count

    store.beat("sweep")
    old = time.time() - 600
    stuck = {"id": "q1", "state": "RECEIVED", "outbox": "done", "created": old, "dispatched": old}
    store.mutate("q1", lambda _: {**stuck, "lease_until": 0})
    monitor.check_all()
    services = {s["id"]: s for g in monitor.snapshot()["groups"] for s in g["services"]}
    assert services["scheduler"]["state"] == status.OPERATIONAL
    assert services["worker"]["state"] == status.DOWN
    assert "not picked up" in services["worker"]["detail"]


def test_gemini_gmail_and_voice_show_when_configured(tmp_path):
    creds = tmp_path / "authorized.json"
    creds.write_text('{"refresh_token": "r"}')
    cfg = cloud_settings(
        tmp_path,
        llm_backend="gemini",
        gemini_model="gemini-x",
        gmail_credentials_file=str(creds),
    ).model_copy(update={"voice_mode": "twilio", "voice_base_url": "https://voice.example"})
    from types import SimpleNamespace

    from leadpulse.inbox import KEY
    from leadpulse.storage import SQLiteStore

    store = SQLiteStore(tmp_path / "db.sqlite")
    app = SimpleNamespace(store=store)
    checks, off = status.deployment_checks(cfg, lambda: app)
    named = dict(checks)
    assert named["voice"] == "https://voice.example/health"
    assert "not called" in named["gemini"]()  # pyright: ignore[reportCallIssue]
    with pytest.raises(status.Slow, match="push not started"):
        named["gmail"]()  # pyright: ignore[reportCallIssue]
    store.mutate_meta(KEY, lambda _: {"watch_expires": 4e9, "last_push": None})
    assert named["gmail"]().startswith("Push active")  # pyright: ignore[reportCallIssue]
    store.mutate_meta(KEY, lambda _: {"watch_expires": 1.0})
    with pytest.raises(RuntimeError, match="watch expired"):
        named["gmail"]()  # pyright: ignore[reportCallIssue]
    assert [n for n, _ in off] == ["redis", "mail"]


def test_status_is_computed_on_demand_and_slow_checks_time_out(monkeypatch):
    import time

    monkeypatch.setattr(status, "CHECK_TIMEOUT", 0.2)
    calls = []

    def hang():
        time.sleep(1)
        return "late"

    checks = [("api", lambda: calls.append(1) or "ok"), ("worker", hang)]
    monitor = status.Monitor(checks, interval=60)
    started = time.monotonic()
    monitor.refresh_if_stale()
    assert time.monotonic() - started < 0.9  # did not wait for the hung check
    monitor.refresh_if_stale()  # fresh: not checked again
    assert calls == [1]
    services = {s["id"]: s for g in monitor.snapshot()["groups"] for s in g["services"]}
    assert services["api"]["state"] == status.OPERATIONAL
    assert (services["worker"]["state"], services["worker"]["detail"]) == (status.DOWN, "timed out")

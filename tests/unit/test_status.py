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
    monitor.record("worker", False, 2000, "URLError", at=1e9 + 10)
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
    assert monitor.snapshot()["overall"] == "operational"  # one failed check is not an outage
    monitor.check_all()
    assert monitor.snapshot()["overall"] == "major_outage"  # confirmed: 1 of 2 down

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
    assert names == ["api", "firestore", "pubsub", "worker", "gcs", "scheduler", "gemini", "mail"]
    assert [n for n, _ in off] == ["redis", "gmail", "voice"]

    # gcs needs a real bucket; everything else runs against the SQLite store.
    monitor = status.Monitor([c for c in checks if c[0] != "gcs"], unconfigured=off)
    monitor.check_all()
    monitor.check_all()
    snap = monitor.snapshot()
    services = {s["id"]: s for g in snap["groups"] for s in g["services"]}
    assert [g["name"] for g in snap["groups"]] == ["Application", "Google Cloud", "Supporting"]
    assert services["scheduler"]["state"] == status.DEGRADED  # no sweep recorded yet
    assert services["worker"]["detail"] == "idle, no inquiries yet"
    for name in ("redis", "gmail", "voice"):
        assert services[name]["state"] == status.NOT_CONFIGURED
        assert services[name]["history"] == [] and services[name]["detail"]
    for name in ("gemini", "mail"):  # decided at check time from the worker's settings
        assert services[name]["state"] == status.NOT_CONFIGURED
    assert "no worker has reported" in services["gemini"]["detail"]
    assert [i["service"] for i in snap["incidents"]] == ["scheduler"]  # not gemini or mail
    assert snap["overall"] == "degraded"  # unconfigured services never count

    store.beat("sweep")
    old = time.time() - 600
    stuck = {"id": "q1", "state": "RECEIVED", "outbox": "done", "created": old, "dispatched": old}
    store.mutate("q1", lambda _: {**stuck, "lease_until": 0})
    monitor.check_all()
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
    ).model_copy(update={"voice_mode": "browser"})
    from types import SimpleNamespace

    from leadpulse.gmail import KEY
    from leadpulse.storage import SQLiteStore

    store = SQLiteStore(tmp_path / "db.sqlite")
    app = SimpleNamespace(store=store)
    checks, off = status.deployment_checks(cfg, lambda: app)
    named = dict(checks)
    assert "on the API" in named["voice"]()  # pyright: ignore[reportCallIssue]
    assert "gemini-x" in named["gemini"]()  # pyright: ignore[reportCallIssue]
    with pytest.raises(status.Slow, match="push not started"):
        named["gmail"]()  # pyright: ignore[reportCallIssue]
    store.mutate_meta(KEY, lambda _: {"watch_expires": 4e9, "last_push": None})
    assert named["gmail"]().startswith("Push active")  # pyright: ignore[reportCallIssue]
    store.mutate_meta(KEY, lambda _: {"watch_expires": 1.0})
    with pytest.raises(RuntimeError, match="watch expired"):
        named["gmail"]()  # pyright: ignore[reportCallIssue]
    assert [n for n, _ in off] == ["redis"]


def test_cloud_status_follows_the_worker_settings(tmp_path):
    """Gemini runs on the worker; the API may well run with LLM_BACKEND=fake."""
    from types import SimpleNamespace

    from leadpulse.storage import SQLiteStore

    store = SQLiteStore(tmp_path / "db.sqlite")
    checks, _ = status.deployment_checks(
        cloud_settings(tmp_path), lambda: SimpleNamespace(store=store)
    )
    named = dict(checks)
    with pytest.raises(status.NotConfigured, match="fake"):
        named["gemini"]()  # pyright: ignore[reportCallIssue]
    worker = cloud_settings(tmp_path, llm_backend="gemini", gemini_model="gemini-3.1-flash-lite")
    store.mutate_meta(status.WORKER_CONFIG, lambda _: status.worker_settings(worker))
    assert named["gemini"]() == "gemini-3.1-flash-lite on the worker (not called by this check)"  # pyright: ignore[reportCallIssue]
    with pytest.raises(status.NotConfigured, match="Capture"):
        named["mail"]()  # pyright: ignore[reportCallIssue]
    gmail = cloud_settings(tmp_path, gmail_credentials_file="/nope").model_copy(
        update={"delivery_mode": "gmail"}
    )
    store.mutate_meta(status.WORKER_CONFIG, lambda _: status.worker_settings(gmail))
    with pytest.raises(RuntimeError, match="no Gmail credentials"):
        named["mail"]()  # pyright: ignore[reportCallIssue]

    monitor = status.Monitor([("gemini", named["gemini"])], check=status.probe)
    monitor.record("gemini", status.DOWN, 5)
    monitor.record("gemini", status.DOWN, 5)
    monitor.check_all()  # now not configured: closes the incident instead of opening one
    assert monitor.snapshot()["incidents"][0]["end"] is not None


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
    worker = services["worker"]
    assert (worker["state"], worker["detail"]) == (status.OPERATIONAL, "timed out (checking again)")
    assert worker["history"][-1]["state"] == status.DOWN  # the bar still shows the failed check


def test_warm_up_results_are_shown_but_never_kept_or_counted():
    monitor = status.Monitor([("firestore", "x")], grace=60)
    t = monitor.started
    monitor.record("firestore", False, 2000, "token fetch timed out", at=t + 5)
    snap = monitor.snapshot()
    [service] = snap["groups"][0]["services"]
    assert service["state"] == status.WARMING and service["history"] == []
    assert service["detail"].startswith("Warming up") and not snap["incidents"]
    assert snap["overall"] == "operational"
    monitor.record("firestore", True, 40, at=t + 61)  # after the grace period: counted
    [service] = monitor.snapshot()["groups"][0]["services"]
    assert service["state"] == status.OPERATIONAL and len(service["history"]) == 1


def test_one_bad_check_opens_no_incident_two_in_a_row_do():
    monitor = status.Monitor([("firestore", "x")])
    monitor.record("firestore", False, 2000, "deadline exceeded", at=10.0)
    monitor.record("firestore", True, 40, at=20.0)
    assert not monitor.incidents
    monitor.record("firestore", False, 2000, "deadline exceeded", at=30.0)
    [service] = monitor.snapshot()["groups"][0]["services"]
    assert service["state"] == status.OPERATIONAL  # unconfirmed
    monitor.record("firestore", True, 900, at=40.0)  # slow (over 500 ms) right after: confirmed
    [incident] = monitor.incidents
    assert (incident["state"], incident["start"], incident["end"]) == (status.DOWN, 30.0, None)
    monitor.record("firestore", True, 30, at=50.0)
    assert incident["end"] == 50.0


def test_slow_thresholds_are_per_service():
    assert status.slow_ms("gcs") == 800 and status.slow_ms("firestore") == 500
    assert status.slow_ms("redis") == status.DEGRADED_MS
    monitor = status.Monitor([("gcs", "x"), ("redis", "y")], confirm=1)
    monitor.record("gcs", True, 700, at=1.0)
    monitor.record("redis", True, 700, at=1.0)
    states = {s["id"]: s["state"] for g in monitor.snapshot()["groups"] for s in g["services"]}
    assert states == {"gcs": status.OPERATIONAL, "redis": status.DEGRADED}
    # Slowness is judged per service, not inside the probe.
    assert status.probe(lambda: "ok")[0] == status.OPERATIONAL


def test_back_to_back_incidents_of_the_same_kind_merge():
    monitor = status.Monitor([("pubsub", "x")], confirm=1)
    monitor.record("pubsub", False, 10, at=100.0)
    monitor.record("pubsub", True, 10, at=110.0)
    monitor.record("pubsub", False, 10, at=150.0)  # 40 s later: the same outage continues
    monitor.record("pubsub", True, 10, at=160.0)
    [incident] = monitor.incidents
    assert (incident["start"], incident["end"]) == (100.0, 160.0)
    monitor.record("pubsub", True, 900, at=170.0)  # slow is a different state: a new incident
    monitor.record("pubsub", True, 10, at=180.0)
    monitor.record("pubsub", False, 10, at=1000.0)  # long after: a new incident
    assert [i["state"] for i in monitor.incidents] == [status.DOWN, status.DEGRADED, status.DOWN]


def test_check_all_deduplicates_store_reads_within_one_cycle(tmp_path):
    from types import SimpleNamespace

    from leadpulse.storage import SQLiteStore

    store = SQLiteStore(tmp_path / "db.sqlite")
    recent_calls = 0
    meta_calls = 0
    real_recent = store.recent
    real_meta = store.meta

    def count_recent(limit):
        nonlocal recent_calls
        recent_calls += 1
        return real_recent(limit)

    def count_meta(name):
        nonlocal meta_calls
        meta_calls += 1
        return real_meta(name)

    store.recent = count_recent  # type: ignore[method-assign]
    store.meta = count_meta  # type: ignore[method-assign]
    checks, off = status.deployment_checks(
        cloud_settings(tmp_path), lambda: SimpleNamespace(store=store)
    )
    monitor = status.Monitor([c for c in checks if c[0] != "gcs"], unconfigured=off)
    monitor.check_all()
    assert recent_calls == 1  # shared between firestore and worker checks
    assert meta_calls == 1  # shared between gemini and mail checks
    monitor.check_all()
    assert recent_calls == 2 and meta_calls == 2  # fresh on the next cycle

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
    assert calls == ["http://up", "http://down"]
    assert monitor.snapshot()["overall"] == "major_outage"  # 1 of 2 down

    cfg = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
        system_checks="api=http://127.0.0.1:9",
    )
    body = TestClient(create_app(cfg)).get("/api/status").json()
    assert body["window"] == status.HISTORY and body["degraded_ms"] == status.DEGRADED_MS
    assert body["groups"][0]["services"][0]["name"] == "API"

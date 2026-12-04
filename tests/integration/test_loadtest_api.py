"""Load test runs end to end on the local profile: tagging, the cheap path, metrics, filtering."""

import time

import pytest
from fastapi.testclient import TestClient

from leadpulse import delivery, extraction
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
        worker_threads=2,
    )


def test_a_load_run_never_uses_gemini_or_real_email(cfg, monkeypatch):
    workflow = Workflow(cfg.model_copy(update={"llm_backend": "gemini", "delivery_mode": "smtp"}))

    def no_network(*args, **kwargs):
        raise AssertionError("a load run must stay on the free path")

    monkeypatch.setattr(extraction, "gemini_extract", no_network, raising=False)
    monkeypatch.setattr(delivery.smtplib, "SMTP", no_network)
    row = workflow.accept(
        Inquiry(
            property_id="pine-court",
            source_id="load-ab12-0",
            message="Is parking included?",
            load_run="ab12",
        )  # fmt: skip
    )
    done = workflow.process(row["id"])
    assert done is not None
    assert done["state"] in ("ANSWERED", "ESCALATED") and done["input"]["load_run"] == "ab12"
    assert {d["mode"] for d in done["deliveries"].values()} == {"capture"}
    assert all(d["started"] for d in done["deliveries"].values())


def test_inputs_without_a_run_keep_their_old_shape(cfg):
    workflow = Workflow(cfg)
    row = workflow.accept(
        Inquiry(property_id="pine-court", source_id="k1", message="Is parking included?")
    )
    assert "load_run" not in row["input"]  # replays of records stored earlier still match


def test_load_endpoint_and_inbox_filter(cfg):
    with TestClient(create_app(cfg)) as client:
        assert client.get("/api/config").json()["load"]["max"] == 200
        client.post("/api/inquiries", json={"property_id": "aspen-court", "source_id": "real-1",
                                            "message": "Is parking included?"})  # fmt: skip
        for n in range(4):
            response = client.post(
                "/api/inquiries",
                headers={"Idempotency-Key": f"load-run7-{n}"},
                json={
                    "property_id": "pine-court",
                    "message": "Is parking included?",
                    "load_run": "run7",
                },  # fmt: skip
            )
            assert response.status_code == 202
        deadline = time.monotonic() + 20
        metrics: dict = {}
        while time.monotonic() < deadline:
            metrics = client.get("/api/load/run7").json()
            if metrics["completed"] == 4:
                break
            time.sleep(0.2)
        assert (metrics["accepted"], metrics["completed"], metrics["failed"]) == (4, 4, 0)
        assert metrics["e2e_ms"]["n"] == 4 and len(metrics["series"]) == 4

        inbox = client.get("/api/inquiries").json()
        hidden = client.get("/api/inquiries?hide_load=true").json()
        assert len(inbox) == 5
        assert [r["input"]["source_id"] for r in hidden] == ["real-1"]
        assert client.get("/api/load/Bad!").status_code == 400
        assert client.post("/api/load/run7/gmail", json={"count": 2}).status_code == 409


def test_runs_record_the_worker_setup_they_ran_against(cfg):
    with TestClient(create_app(cfg)) as client:
        body = {"size": 4, "workers": 2, "group": "sweep1", "setup": {"min_instances": 2}}
        assert client.post("/api/load/wk2run", json=body).status_code == 201
        client.post("/api/load/other1", json={"size": 1})
        assert client.post("/api/load/bad1", json={"size": 500}).status_code == 400
        assert client.post("/api/load/bad2", json={"size": 1, "workers": 0}).status_code == 400
        assert client.post("/api/load/BAD", json={"size": 1}).status_code == 400
        runs = client.get("/api/load").json()
        assert [r["run"] for r in runs] == ["other1", "wk2run"]  # newest first
        assert runs[1]["label"] == "2 workers" and runs[1]["setup"] == {"min_instances": "2"}
        for n in range(4):
            client.post(
                "/api/inquiries",
                headers={"Idempotency-Key": f"load-wk2run-{n}"},
                json={"property_id": "pine-court", "message": "Is parking included?",
                      "load_run": "wk2run"},
            )  # fmt: skip
        deadline = time.monotonic() + 20
        while (m := client.get("/api/load/wk2run").json())["completed"] < 4:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert m["info"]["workers"] == 2 and m["info"]["group"] == "sweep1"
        assert client.get("/api/load/nope1").json()["info"] is None

        # The finished run's estimated cost is counted into the total once, however often it
        # is read, and stays counted after the run is deleted.
        assert {s["id"] for s in m["cost"]["services"]} >= {"api", "worker", "firestore", "pubsub"}
        gemini = next(s for s in m["cost"]["services"] if s["id"] == "gemini")
        assert m["cost"]["total_usd"] > 0 and gemini["usd"] == 0  # load runs never call Gemini
        client.get("/api/load/wk2run")
        spend = client.get("/api/load/spend").json()
        assert (spend["runs"], spend["inquiries"]) == (1, 4)
        assert spend["total_usd"] == pytest.approx(m["cost"]["total_usd"], rel=0.5)
        assert client.delete("/api/load/wk2run").status_code in (200, 204)
        assert client.get("/api/load/spend").json() == spend


def test_cost_estimate_counts_overlapping_api_time_once():
    from leadpulse import cost

    rows = [
        {"created": 0.0, "dispatched": 1.0, "claimed": 1.0, "completed": 2.0},
        {"created": 0.5, "dispatched": 1.5, "claimed": 1.5, "completed": 2.5},
    ]
    est = cost.estimate(rows, elapsed_s=2.5, workers=1)
    api = next(s for s in est["services"] if s["id"] == "api")
    worker = next(s for s in est["services"] if s["id"] == "worker")
    assert "2.0 worker" not in api["usage"] and "2.0 vCPU-s" in worker["usage"]
    assert est["per_inquiry_usd"] == pytest.approx(est["total_usd"] / 2)
    assert cost.estimate([], 0, None)["total_usd"] == 0


def test_the_registry_keeps_recent_runs_once():
    from leadpulse import loadtest

    registry = None
    for n in range(loadtest.KEEP_RUNS + 5):
        registry = loadtest.register(registry, loadtest.run_info(f"r{n:04d}", {"size": 1}))
    registry = loadtest.register(registry, loadtest.run_info("r0104", {"size": 2}))
    runs = registry["runs"]
    assert len(runs) == loadtest.KEEP_RUNS and runs[0] == {**runs[0], "run": "r0104", "size": 2}
    assert [r["run"] for r in runs].count("r0104") == 1


def test_deleting_a_run_removes_only_its_tagged_inquiries(cfg):
    workflow = Workflow(cfg)
    client = TestClient(create_app(cfg, workflow))  # no lifespan: nothing processes by itself
    real = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="real-9", message="Is parking included?")
    )
    other = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="load-keep1-0", message="Pets?",
                load_run="keep1")
    )  # fmt: skip
    client.post("/api/load/del1", json={"size": 3, "workers": 2})
    keys = [
        workflow.accept(
            Inquiry(property_id="pine-court", source_id=f"load-del1-{n}",
                    message="Is parking included?", load_run="del1")
        )["id"]
        for n in range(3)
    ]  # fmt: skip

    # Still in flight: refused, and nothing is deleted.
    refused = client.delete("/api/load/del1")
    assert refused.status_code == 409 and len(workflow.store.by_load_run("del1", 10)) == 3

    for key in keys:
        workflow.process(key)
    gone = client.delete("/api/load/del1").json()
    assert gone == {"run": "del1", "deleted": 3, "record": True}
    assert workflow.store.by_load_run("del1", 10) == []
    assert [r["run"] for r in client.get("/api/load").json()] == []
    # Real inquiries and other runs are untouched; deleting again is fine.
    assert workflow.store.get(real["id"]) and workflow.store.get(other["id"])
    assert client.delete("/api/load/del1").json() == {"run": "del1", "deleted": 0, "record": False}
    assert client.delete("/api/load/Bad!").status_code == 400


def test_a_stalled_run_can_be_deleted():
    from leadpulse import loadtest

    now = 10_000.0
    stuck = [{"state": "PROCESSING", "created": now - 3600, "claimed": now - 3500}]
    fresh = [{"state": "PROCESSING", "created": now - 5}]
    info = {"size": 2, "started": now - 30}
    assert not loadtest.still_running(stuck, None, now)
    assert loadtest.still_running(fresh, None, now)
    assert loadtest.still_running([], info, now)  # registered, still being sent
    assert not loadtest.still_running([], {**info, "started": now - 3600}, now)


def test_hide_load_uses_small_window_when_possible_and_widens_when_needed(cfg):
    workflow = Workflow(cfg)
    client = TestClient(create_app(cfg, workflow))
    workflow.accept(Inquiry(property_id="aspen-court", source_id="real-old", message="Pets?"))
    for n in range(5):
        workflow.accept(
            Inquiry(
                property_id="pine-court",
                source_id=f"load-wide-{n}",
                message="Parking?",
                load_run="wide1",
            )
        )
    # limit=3: top 3 are all load runs, so hide_load widens and still finds real-old.
    rows = client.get("/api/inquiries?limit=3&hide_load=true").json()
    assert [r["input"]["source_id"] for r in rows] == ["real-old"]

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

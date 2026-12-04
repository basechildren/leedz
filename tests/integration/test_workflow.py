import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leadpulse.answering import analyze
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import EXAMPLE, Inquiry, Property
from leadpulse.storage import Record
from leadpulse.workflow import Busy, Workflow


def settings(**overrides) -> Settings:
    """Build settings that ignore any developer .env file."""
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def stored(workflow: Workflow, key: str) -> Record:
    row = workflow.store.get(key)
    assert row is not None
    return row


@pytest.fixture
def workflow(tmp_path):
    return Workflow(settings(sqlite_path=tmp_path / "db.sqlite"))


def sample(key: str = "one", property_id: Property = "aspen-court", message: str = EXAMPLE):
    return Inquiry(property_id=property_id, message=message, source_id=key)


def test_api_to_worker_and_replay(workflow):
    cfg = workflow.cfg
    with TestClient(create_app(cfg, workflow)) as client:
        req = sample().model_dump()
        response = client.post("/api/inquiries", json=req)
        assert response.status_code == 202
        key = response.json()["id"]
        deadline = time.monotonic() + 5
        row = {}
        while time.monotonic() < deadline:
            row = client.get("/api/inquiries/" + key).json()
            if row["completed"]:
                break
            time.sleep(0.02)
        assert row["state"] == "ESCALATED"
        assert len(row["result"]["answers"]) == len(row["result"]["review"]) == 1
        assert row["result"]["fields"]["budget"] is None
        answer = row["result"]["answers"][0]
        assert answer["page"] == 3 and "indoor cat" in answer["quote"]
        assert answer["citation"] == "Aspen Court Residential Lease, p. 3, §14 Pets"
        assert client.get(answer["url"]).content.startswith(b"%PDF")
        assert len(row["deliveries"]) == 2
        assert client.post("/api/inquiries", json=req).json()["deliveries"] == row["deliveries"]
        assert (
            client.post("/api/inquiries", json={**req, "message": "different"}).status_code == 409
        )
        assert len(client.get("/api/inquiries").json()) == 1
        assert client.get("/api/config").json()["profile"] == "local"
        assert (
            client.post("/api/inquiries", json={**req, "property_id": "unknown"}).status_code == 422
        )


def test_persistence_and_concurrent_duplicate(workflow):
    req = sample()
    with ThreadPoolExecutor(6) as pool:
        ids = list(pool.map(lambda _: workflow.accept(req)["id"], range(10)))
    assert len(set(ids)) == 1
    restored = Workflow(workflow.cfg)
    assert stored(restored, ids[0])["outbox"] == "pending"
    assert restored.sweep() == 1
    before = stored(restored, ids[0])
    assert restored.process(ids[0]) == before
    assert before["generation"] == 1


def test_post_commit_publish_failure_and_redelivery(workflow, monkeypatch):
    from unittest.mock import Mock

    cfg = settings(profile="gcp")
    cloud = Workflow(cfg, workflow.store)
    publisher = Mock()
    # Fill the cached_property directly: setattr would read it first and build a real client.
    monkeypatch.setitem(vars(cloud), "publisher", publisher)
    publisher.publish.return_value.result.side_effect = TimeoutError
    row = cloud.accept(sample())
    key = row["id"]
    assert not cloud.try_dispatch(row)
    assert stored(cloud, key)["outbox"] == "pending"
    publisher.publish.return_value.result.side_effect = None
    assert cloud.sweep() == 1
    assert stored(cloud, key)["outbox"] == "dispatched"
    worker = TestClient(create_app(cfg.model_copy(update={"role": "worker"}), cloud))
    payload = {
        "message": {"data": base64.b64encode(json.dumps({"v": 1, "id": key}).encode()).decode()}
    }
    for _ in range(2):
        assert worker.post("/tasks", json=payload).status_code == 204
    assert stored(cloud, key)["generation"] == 1
    assert worker.get("/api/inquiries").status_code == 404
    assert worker.post("/tasks", json={}).status_code == 400


def test_uncertain_send_and_expiring_claim(workflow, monkeypatch):
    row = workflow.accept(sample())

    def active(old):
        return {
            **old,
            "state": "PROCESSING",
            "generation": 1,
            "lease_until": time.time() + 120,
            "deliveries": {"prospect": {"status": "IN_PROGRESS"}},
        }

    workflow.store.mutate(row["id"], active)
    with pytest.raises(Busy):
        workflow.process(row["id"])
    workflow.store.mutate(row["id"], lambda old: {**old, "lease_until": 0})
    calls = []
    monkeypatch.setattr(
        "leadpulse.workflow.send", lambda *args: calls.append(args[1]) or "delivery-1"
    )
    completed = workflow.process(row["id"])
    assert completed["generation"] == 2 and calls == ["manager@example.test"]
    assert completed["deliveries"]["prospect"]["status"] == "REVIEW"


def test_late_worker_cannot_commit(workflow, monkeypatch):
    row = workflow.accept(sample())

    def takeover(req, cfg, book, notes=None, profile=None):
        workflow.store.mutate(row["id"], lambda old: {**old, "generation": old["generation"] + 1})
        return {"fields": {}, "answers": [], "review": []}

    monkeypatch.setattr("leadpulse.workflow.analyze", takeover)
    with pytest.raises(Busy):
        workflow.process(row["id"])
    assert stored(workflow, row["id"])["deliveries"] == {}


def test_property_isolation_and_email(workflow):
    msg = BytesParser(policy=policy.default).parsebytes(Path("samples/inquiry.eml").read_bytes())
    req = inquiry_from_email(msg, "pine-court", "eml:" + str(msg["Message-ID"]))
    result = analyze(req, workflow.cfg, workflow.book)
    assert result["fields"] == {"name": "Alex", "budget": "$1800", "move_in": None}
    assert result["answers"][0]["citation"] == "Pine Court Residential Lease, p. 3, §14 Pets"
    assert "prior written approval" in result["answers"][0]["quote"]
    assert len(result["review"]) == 1
    result = analyze(
        sample(message="Can I bring my indoor cat and two dogs?"), workflow.cfg, workflow.book
    )
    # The lease's pets clause covers both parts (one indoor cat, no dogs), so it answers this; a
    # question that also touches a topic the clause does not cover still goes to review.
    assert result["answers"][0]["citation"] == "Aspen Court Residential Lease, p. 3, §14 Pets"
    assert "no dogs" in result["answers"][0]["quote"]
    result = analyze(
        sample(message="Can I bring my indoor cat and keep my car in the garage?"),
        workflow.cfg,
        workflow.book,
    )
    assert result["review"] and not result["answers"]


def test_capture_mode_consolidates_writes_and_expire_calls_uses_state_query(workflow, monkeypatch):
    row = workflow.accept(sample("cap-writes"))
    mutates = 0
    real_mutate = workflow.store.mutate

    def count_mutate(key, change):
        nonlocal mutates
        mutates += 1
        return real_mutate(key, change)

    monkeypatch.setattr(workflow.store, "mutate", count_mutate)
    done = workflow.process(row["id"])
    assert done is not None and done["state"] == "ESCALATED"
    assert mutates == 2  # claim + single consolidated capture/final save
    assert all(d["started"] for d in done["deliveries"].values())

    monkeypatch.setattr(
        workflow.store,
        "recent",
        lambda *a: (_ for _ in ()).throw(AssertionError("expire_calls must not scan recent()")),
    )
    workflow.expire_calls()

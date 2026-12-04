"""The manager answers open questions from the console; the prospect gets one follow-up."""

import pytest
from fastapi.testclient import TestClient

from leadpulse import delivery, profiles
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import Inquiry
from leadpulse.profiles import PROFILE_KEY
from leadpulse.workflow import Workflow

TENANTS = "Are there any other tenants on the property?"
LAUNDRY = "Is there a laundry room in the building?"
MESSAGE = f"Hi,\n\nCan I bring my indoor cat? {TENANTS} {LAUNDRY}\n\nThanks,\nSam"


@pytest.fixture
def app(tmp_path):
    cfg = Settings(_env_file=None, sqlite_path=tmp_path / "db.sqlite")  # pyright: ignore[reportCallIssue]
    workflow = Workflow(cfg)
    return workflow, TestClient(create_app(cfg, workflow))


def processed(workflow: Workflow, key: str, message: str = MESSAGE, **extra) -> dict:
    row = workflow.accept(
        Inquiry(property_id="aspen-court", message=message, source_id=key, **extra)
    )
    final = workflow.process(row["id"])
    assert final is not None
    return final


def test_follow_up_is_sent_once_and_closes_the_inquiry(app, monkeypatch):
    workflow, client = app
    row = processed(workflow, "first")
    assert row["state"] == "ESCALATED"
    assert [o["question"] for o in row["result"]["open"]] == [TENANTS, LAUNDRY]

    sends = []
    real = delivery.send
    monkeypatch.setattr("leadpulse.workflow.send", lambda *a: sends.append(a[3]) or real(*a))
    body = {
        "follow_up_id": "fu-0001",
        "answers": [{"question": TENANTS, "answer": "Two other tenants share the house."}],
    }
    first = client.post(f"/api/inquiries/{row['id']}/follow-up", json=body).json()
    again = client.post(f"/api/inquiries/{row['id']}/follow-up", json=body).json()
    assert len(sends) == 1 and first == again  # same id: nothing is sent twice
    sent = first["followups"]["fu-0001"]
    assert sent["status"] == "CAPTURED" and sent["recipient"] == "prospect@example.test"
    assert sent["body"].startswith("Hi Sam,")
    assert f"{TENANTS}\nTwo other tenants share the house." in sent["body"]
    assert f"We are still looking into:\n- {LAUNDRY}" in sent["body"]
    assert first["state"] == "ESCALATED"  # one question is still open

    # An answered question cannot be answered again; an unknown one is refused.
    repeat = {**body, "follow_up_id": "fu-0002"}
    assert client.post(f"/api/inquiries/{row['id']}/follow-up", json=repeat).status_code == 400
    last = {
        "follow_up_id": "fu-0003",
        "answers": [
            {"question": LAUNDRY, "answer": "Yes, in the basement.", "save_to_notes": True}
        ],
    }
    done = client.post(f"/api/inquiries/{row['id']}/follow-up", json=last).json()
    assert done["state"] == "ANSWERED" and len(sends) == 2
    assert [r["question"] for r in done["result"]["resolved"]] == [TENANTS, LAUNDRY]
    assert done["deliveries"]["prospect"]["status"] == "CAPTURED"  # the first reply is untouched

    assert client.post("/api/inquiries/nope/follow-up", json=last).status_code == 404
    blank = {"follow_up_id": "fu-0004", "answers": [{"question": LAUNDRY, "answer": " "}]}
    assert client.post(f"/api/inquiries/{row['id']}/follow-up", json=blank).status_code == 400


def test_saved_notes_answer_later_inquiries_but_not_load_runs(app, monkeypatch):
    # Without the packet's starting details, so the saved answer is the only laundry fact.
    monkeypatch.setattr(profiles, "starting_details", lambda prop: {})
    workflow, client = app
    row = processed(workflow, "noted")
    client.post(
        f"/api/inquiries/{row['id']}/follow-up",
        json={
            "follow_up_id": "fu-notes",
            "answers": [
                {"question": LAUNDRY, "answer": "Yes, in the basement.", "save_to_notes": True},
                {"question": TENANTS, "answer": "Two others.", "save_to_notes": False},
            ],
        },
    )
    profile = client.get("/api/properties/aspen-court/profile").json()["profile"]
    saved = [(q["question"], q["answer"]) for q in profile["questions"]]
    assert saved == [(LAUNDRY, "Yes, in the basement.")]
    assert workflow.store.meta(PROFILE_KEY + "pine-court") is None

    later = processed(workflow, "later", "Hello, is there a laundry room in the building?")
    answer = later["result"]["answers"][0]
    assert answer["quote"] == "Yes, in the basement." and answer["source"] == "profile"
    assert answer["citation"] == f"Property details: {LAUNDRY}" and not answer["url"]
    assert f"(per Property details: {LAUNDRY})" in later["deliveries"]["prospect"]["body"]
    assert later["state"] == "ANSWERED"

    load = processed(workflow, "load", "Is there a laundry room?", load_run="ab12cd")
    assert all(a.get("source") != "profile" for a in load["result"]["answers"])


def test_follow_up_waits_for_processing(app):
    workflow, client = app
    row = workflow.accept(Inquiry(property_id="aspen-court", message=MESSAGE, source_id="wait"))
    body = {"follow_up_id": "fu-wait", "answers": [{"question": TENANTS, "answer": "Two."}]}
    assert client.post(f"/api/inquiries/{row['id']}/follow-up", json=body).status_code == 409

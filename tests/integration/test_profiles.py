"""Property profiles are shared by the console, email worker and both phone engines."""

import pytest
from fastapi.testclient import TestClient

from leadpulse import live
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import Inquiry, Property
from leadpulse.profiles import PRIVATE_REPLY
from leadpulse.workflow import Workflow

PROFILE_PATH = "/api/properties/aspen-court/profile"
PHOTO = "https://example.test/aspen/kitchen.jpg"


@pytest.fixture
def app(tmp_path):
    cfg = Settings(_env_file=None, sqlite_path=tmp_path / "db.sqlite")  # pyright: ignore[reportCallIssue]
    workflow = Workflow(cfg)
    return cfg, workflow, TestClient(create_app(cfg, workflow))


def process(workflow: Workflow, key: str, message: str, prop: Property = "aspen-court", **extra):
    row = workflow.accept(Inquiry(property_id=prop, source_id=key, message=message, **extra))
    result = workflow.process(row["id"])
    assert result
    return result


def test_profile_edits_are_property_specific_and_reject_stale_saves(app):
    _, workflow, client = app
    initial = client.get(PROFILE_PATH).json()
    assert "occupancy" in {field["key"] for field in initial["fields"]}
    original = initial["profile"]
    first = client.put(
        PROFILE_PATH,
        json={**original, "details": {"occupancy": "Two residents share the home."}},
    )
    assert first.status_code == 200
    question = "How many roommates live there?"
    draft = process(workflow, "first", question)
    assert draft["state"] == "ANSWERED"
    assert "Two residents" in draft["deliveries"]["prospect"]["body"]
    assert "(from the property profile)" in draft["deliveries"]["prospect"]["body"]
    assert process(workflow, "other", question, "pine-court")["state"] == "ESCALATED"
    assert not process(workflow, "load", question, load_run="ab12cd")["result"]["answers"]

    assert client.put(PROFILE_PATH, json=original).status_code == 409
    changed = client.put(
        PROFILE_PATH,
        json={**first.json(), "details": {"occupancy": "Three residents share the home."}},
    )
    assert changed.status_code == 200
    assert (
        "Three residents" in process(workflow, "second", question)["result"]["answers"][0]["quote"]
    )
    assert process(workflow, "lease", "Can I add a roommate?")["state"] == "ESCALATED"


def test_profile_photos_and_custom_questions_work_across_phone_and_email(app):
    cfg, workflow, client = app
    saved = client.put(
        PROFILE_PATH,
        json={
            "photos": [{"url": PHOTO, "caption": "Kitchen"}],
            "questions": [
                {"question": "Where is the bike rack?", "answer": "By the west entrance."}
            ],
        },
    )
    assert saved.status_code == 200
    voice_cfg = cfg.model_copy(update={"role": "voice", "voice_mode": "simulated"})
    voice_client = TestClient(create_app(voice_cfg, Workflow(voice_cfg)))
    row = process(workflow, "caller", "Is parking included?")
    key = row["id"]
    workflow.store.mutate(
        key, lambda old: {**old, "call": {"status": "DIALING", "turns": []}} if old else None
    )
    answer = voice_client.post(f"/sim/calls/{key}/turn", json={"speech": "Photos?"}).json()
    assert "photo links in your email recap" in " ".join(answer["say"])
    assert PHOTO not in " ".join(answer["say"])
    assert (
        PHOTO
        in process(workflow, "email", "Can you send photos?")["deliveries"]["prospect"]["body"]
    )
    response, turn = live.handbook_answer(cfg, workflow, row, "Where is the bike rack?")
    assert response["answers"][0]["quote"] == "By the west entrance."
    assert turn["answers"][0]["source"] == "profile"
    spoken, stored = live.handbook_answer(cfg, workflow, row, "Can you send photos?")
    assert PHOTO not in spoken["answers"][0]["quote"]
    assert PHOTO in stored["answers"][0]["quote"]
    assert process(workflow, "tour", "Can you book a tour and send photos?")["state"] == "ESCALATED"


def test_private_resident_questions_receive_a_decline_without_manager_escalation(app):
    cfg, workflow, client = app
    assert client.put(PROFILE_PATH, json={"details": {"gender": "example"}}).status_code == 422
    assert (
        client.put(
            PROFILE_PATH, json={"details": {"occupancy": "Two women share the unit."}}
        ).status_code
        == 422
    )
    assert (
        client.put(PROFILE_PATH, json={"photos": [{"url": "javascript:alert(1)"}]}).status_code
        == 422
    )
    question = "What ethnicity are the current roommates?"
    row = process(workflow, "privacy", question)
    assert row["state"] == "ANSWERED"
    assert not row["result"]["open"]
    reply = row["deliveries"]["prospect"]["body"]
    assert PRIVATE_REPLY in reply and question not in reply
    spoken, turn = live.handbook_answer(cfg, workflow, row, question)
    assert spoken["answers"][0]["quote"] == PRIVATE_REPLY
    assert not turn["review"]

"""Phone-first outreach: one call per inquiry, signed webhooks, leftovers reach the manager."""

from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from leadpulse import voice
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import EXAMPLE, Inquiry
from leadpulse.workflow import Workflow

PHONE = "+13035550123"
BASE = "https://voice.example.test"


def settings(tmp_path, **overrides) -> Settings:
    values = {
        "sqlite_path": tmp_path / "db.sqlite",
        "twilio_account_sid": "AC123",
        "twilio_auth_token": "secret",
        "twilio_from_number": "+17205550000",
        "voice_base_url": BASE,
        "voice_allowed_numbers": PHONE,
        "voice_engine": "gather",
        **overrides,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def run(workflow: Workflow, key: str) -> dict:
    row = workflow.process(key)
    assert row is not None
    return row


@pytest.fixture
def dialed(monkeypatch):
    calls = []

    def fake(cfg, key, phone):
        calls.append((key, phone))
        return "CA" + str(len(calls))

    monkeypatch.setattr(voice, "place_call", fake)
    return calls


def post(client, cfg, path, params):
    url_path = path
    sig = voice.signature(cfg.twilio_auth_token, BASE + url_path, params)
    return client.post(
        url_path,
        content=urlencode(params),
        headers={
            "X-Twilio-Signature": sig,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )


def test_phone_is_found_in_message():
    req = Inquiry(
        property_id="aspen-court",
        source_id="p",
        message="Can I bring my cat? Call me at (303) 555-0123.",
    )
    assert req.phone == PHONE
    assert Inquiry(property_id="aspen-court", source_id="q", message="No number").phone is None
    with pytest.raises(ValueError):
        Inquiry(property_id="aspen-court", source_id="r", message="x", phone="12")


def test_call_first_then_recap(tmp_path, dialed):
    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    key = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="c", message=EXAMPLE, phone=PHONE)
    )["id"]

    parked = run(workflow, key)
    assert parked["state"] == "CALLING" and parked["deliveries"] == {}
    assert parked["call"]["status"] == "DIALING" and dialed == [(key, PHONE)]
    # A duplicate Pub/Sub delivery neither redials nor sends mail.
    assert run(workflow, key)["state"] == "CALLING" and len(dialed) == 1

    voice_cfg = cfg.model_copy(update={"role": "voice"})
    with TestClient(create_app(voice_cfg, workflow)) as client:
        assert client.post(f"/voice/answer?id={key}", content="").status_code == 403
        spoken = post(client, voice_cfg, f"/voice/answer?id={key}", {"CallSid": "CA1"}).text
        assert "page 3" in spoken and "<Gather" in spoken and "property manager" in spoken

        heard = post(
            client,
            voice_cfg,
            f"/voice/turn?id={key}",
            {"SpeechResult": "Can you give me a discount on the rent?"},
        ).text
        assert "flagged it for the property manager" in heard and "<Gather" in heard
        bye = post(client, voice_cfg, f"/voice/turn?id={key}", {"SpeechResult": "No thanks"})
        assert "<Hangup/>" in bye.text

        post(
            client,
            voice_cfg,
            f"/voice/status?id={key}",
            {"CallStatus": "completed", "CallDuration": "42"},
        )

    final = run(workflow, key)
    assert final["state"] == "ESCALATED"
    assert final["call"]["answered"] and final["call"]["status"] == "COMPLETED"
    assert final["deliveries"]["prospect"]["subject"].startswith("Recap of our call")
    summary = final["deliveries"]["manager"]["body"]
    assert "Caller asked: Can you give me a discount on the rent?" in summary
    assert "2. Can you give me a discount on the rent?\n   Why: Asked on the call. Rent" in summary


def test_console_phone_field_starts_a_simulated_call(tmp_path):
    """The New inquiry dialog sends `phone` as typed; the API normalizes it and the worker calls."""
    cfg = settings(tmp_path, voice_mode="simulated")
    workflow = Workflow(cfg)
    client = TestClient(create_app(cfg, workflow))  # no lifespan: nothing processes in background
    assert client.get("/api/config").json()["voice"] == "simulated"
    body = {
        "property_id": "aspen-court",
        "source_id": "console-1",
        "reply_to": "prospect@example.test",
        "message": EXAMPLE,
        "phone": "(303) 555-0123",
    }
    created = client.post("/api/inquiries", json=body)
    assert created.status_code == 202 and created.json()["input"]["phone"] == PHONE
    parked = run(workflow, created.json()["id"])
    assert parked["state"] == "CALLING" and parked["call"]["phone"] == PHONE
    assert parked["call"]["sid"].startswith("SIM")
    bad = client.post("/api/inquiries", json={**body, "source_id": "console-2", "phone": "12"})
    assert bad.status_code == 422
    off = settings(tmp_path / "off", voice_mode="off")
    assert TestClient(create_app(off, Workflow(off))).get("/api/config").json()["voice"] == "off"
    unset = settings(tmp_path / "unset", voice_base_url="")  # code default twilio, no service
    assert (
        TestClient(create_app(unset, Workflow(unset))).get("/api/config").json()["voice"] == "off"
    )
    cloud = settings(tmp_path / "cloud", twilio_auth_token="")  # the API has no token
    assert (
        TestClient(create_app(cloud, Workflow(cloud))).get("/api/config").json()["voice"]
        == "twilio"
    )


def test_no_answer_falls_back_to_email(tmp_path, dialed):
    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    key = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="n", message=EXAMPLE, phone=PHONE)
    )["id"]
    run(workflow, key)
    workflow.call_ended(key, "no-answer")
    final = run(workflow, key)
    assert final["call"]["status"] == "NO-ANSWER"
    assert final["deliveries"]["prospect"]["subject"].startswith("Your inquiry")


def test_only_allowlisted_numbers_are_called(tmp_path, dialed):
    workflow = Workflow(settings(tmp_path, voice_allowed_numbers="+17205559999"))
    key = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="a", message=EXAMPLE, phone=PHONE)
    )["id"]
    final = run(workflow, key)
    assert final["state"] == "ESCALATED" and dialed == []
    assert final["call"]["status"] == "NOT_CALLED"
    assert final["deliveries"]["prospect"]["subject"].startswith("Your inquiry")
    summary = final["deliveries"]["manager"]["body"]
    assert f"Phone call to {PHONE}: NOT_CALLED (number not on VOICE_ALLOWED_NUMBERS)" in summary


def test_crash_mid_dial_never_redials(tmp_path, dialed):
    workflow = Workflow(settings(tmp_path))
    key = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="m", message=EXAMPLE, phone=PHONE)
    )["id"]

    def placing(old):
        return {**old, "call": {"status": "PLACING", "phone": PHONE, "turns": []}}

    workflow.store.mutate(key, placing)
    final = run(workflow, key)
    assert dialed == [] and final["call"]["status"] == "UNKNOWN"
    assert final["deliveries"]["prospect"]["status"] == "CAPTURED"


def test_is_done():
    assert voice.is_done("No thanks.") and voice.is_done("that's all") and voice.is_done("")
    assert not voice.is_done("No, but is parking included?")

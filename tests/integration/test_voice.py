"""Talk to an agent first: which inquiries wait for a session, and how they fall back to email."""

import time

import pytest
from fastapi.testclient import TestClient

from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import EXAMPLE, Inquiry
from leadpulse.workflow import Workflow

PHONE = "+13035550123"


def settings(tmp_path, **overrides) -> Settings:
    values = {"sqlite_path": tmp_path / "db.sqlite", "voice_mode": "browser", **overrides}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def run(workflow: Workflow, key: str) -> dict:
    row = workflow.process(key)
    assert row is not None
    return row


def accept(workflow: Workflow, source: str, **fields) -> str:
    return workflow.accept(
        Inquiry(property_id="aspen-court", source_id=source, message=EXAMPLE, **fields)
    )["id"]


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


def test_phone_or_talk_waits_for_a_session(tmp_path):
    workflow = Workflow(settings(tmp_path))
    by_phone = run(workflow, accept(workflow, "a", phone=PHONE))
    assert by_phone["state"] == "CALLING" and by_phone["deliveries"] == {}
    assert by_phone["call"]["status"] == "RINGING" and by_phone["call"]["phone"] == PHONE
    # A duplicate Pub/Sub delivery neither starts a second session nor sends mail.
    assert run(workflow, by_phone["id"])["state"] == "CALLING"
    asked = run(workflow, accept(workflow, "b", talk=True))
    assert asked["state"] == "CALLING" and asked["call"]["phone"] is None
    plain = run(workflow, accept(workflow, "c"))
    assert plain.get("call") is None and plain["deliveries"]["prospect"]["status"] == "CAPTURED"
    off = Workflow(settings(tmp_path / "off", voice_mode="off"))
    assert run(off, accept(off, "d", talk=True)).get("call") is None


def test_unanswered_session_falls_back_to_email(tmp_path):
    workflow = Workflow(settings(tmp_path, voice_ring_seconds=30))
    key = run(workflow, accept(workflow, "n", talk=True))["id"]
    workflow.expire_calls(now=time.time() + 5)
    assert workflow.store.get(key)["state"] == "CALLING"  # pyright: ignore[reportOptionalSubscript]
    workflow.expire_calls(now=time.time() + 31)
    final = run(workflow, key)
    assert final["call"]["status"] == "NO-ANSWER"
    assert final["deliveries"]["prospect"]["subject"].startswith("Your inquiry")
    assert "Phone call" not in final["deliveries"]["prospect"]["body"]


def test_answered_session_is_not_timed_out(tmp_path):
    workflow = Workflow(settings(tmp_path, voice_ring_seconds=30))
    key = run(workflow, accept(workflow, "s", talk=True))["id"]

    def answered(old):
        return {**old, "call": {**old["call"], "answered": True}}

    workflow.store.mutate(key, answered)
    workflow.expire_calls(now=time.time() + 31)  # still talking: the ring timeout does not apply
    assert workflow.store.get(key)["state"] == "CALLING"  # pyright: ignore[reportOptionalSubscript]
    workflow.expire_calls(now=time.time() + 540 + 121)  # the server went away mid-session
    assert workflow.store.get(key)["call"]["status"] == "COMPLETED"  # pyright: ignore[reportOptionalSubscript]


def test_console_talk_checkbox_and_decline(tmp_path):
    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    client = TestClient(create_app(cfg, workflow))  # no lifespan: nothing processes in background
    body = {
        "property_id": "aspen-court",
        "source_id": "console-1",
        "reply_to": "prospect@example.test",
        "message": EXAMPLE,
        "talk": True,
    }
    created = client.post("/api/inquiries", json=body)
    assert created.status_code == 202 and created.json()["input"]["talk"] is True
    key = created.json()["id"]
    assert run(workflow, key)["state"] == "CALLING"
    declined = client.post(f"/api/inquiries/{key}/decline")
    assert declined.status_code == 200 and declined.json()["call"] == "DECLINED"
    assert run(workflow, key)["deliveries"]["prospect"]["status"] == "CAPTURED"
    assert client.post("/api/inquiries/unknown/decline").status_code == 404
    off = settings(tmp_path / "off", voice_mode="off")
    assert TestClient(create_app(off, Workflow(off))).get("/api/config").json()["voice"] == "off"


def test_answers_from_property_details_reach_the_recap(tmp_path):
    from leadpulse import profiles, voice_agent
    from leadpulse.delivery import messages, open_items

    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    key = run(workflow, accept(workflow, "d", talk=True))["id"]
    record = workflow.store.get(key)
    assert record is not None
    details = profiles.seed(workflow.book, "aspen-court")
    reply, turn = voice_agent.handbook_answer(
        cfg, workflow, record, "Can I sublet to a roommate?", details
    )
    assert reply["found"] and turn["review"] == []
    assert "written consent" in reply["answers"][0]["quote"]
    record["call"] = {**record["call"], "answered": True, "email": True, "turns": [turn]}
    body = messages(record, record["result"], cfg)["prospect"][2]  # no KeyError: 'question'
    assert "Can I sublet to a roommate?" in body
    assert "sublet" not in " ".join(o["question"] for o in open_items(record)).lower()
    # A negotiation is never answered from the details.
    assert voice_agent.from_details("Can you lower the rent?", details) == []
    assert voice_agent.talk_only("Would you be available to discuss the rental property?")
    assert not voice_agent.talk_only("Can I talk to the manager about lowering the rent?")


def test_handbook_answer_skips_llm_extraction_even_under_gemini(tmp_path, monkeypatch):
    from leadpulse import answering, voice_agent

    workflow = Workflow(settings(tmp_path))
    key = run(workflow, accept(workflow, "g", talk=True))["id"]
    record = workflow.store.get(key)
    assert record is not None

    monkeypatch.setattr(
        answering,
        "understand",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("understand must not run")),
    )
    monkeypatch.setattr(
        answering,
        "select_with_gemini",
        lambda _cfg, cands: [hits[0] if hits else None for _, hits in cands],
    )
    gemini_cfg = settings(tmp_path, llm_backend="gemini", gemini_model="gemini-test")
    reply, _ = voice_agent.handbook_answer(gemini_cfg, workflow, record, "pet policy")
    assert reply["found"] and reply["answers"][0]["section"] == "Pets"


def test_out_of_domain_voice_queries_do_not_cite_unrelated_clauses(tmp_path):
    from leadpulse import voice_agent

    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    key = run(workflow, accept(workflow, "ood", talk=True))["id"]
    record = workflow.store.get(key)
    assert record is not None

    bus_reply, bus_turn = voice_agent.handbook_answer(
        cfg, workflow, record, "How consistent is the bus schedule and are there delays?"
    )
    assert not bus_reply["found"] and not bus_turn["answers"]

    student_reply, student_turn = voice_agent.handbook_answer(
        cfg, workflow, record, "Are there many college students living here?"
    )
    assert student_reply["found"]
    assert student_reply["answers"][0]["source"] == "privacy"
    assert not student_turn["review"]

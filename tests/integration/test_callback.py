"""A request to be called is a contact request for the property manager. It is never a question
under "Needs your answer" and never echoed back to the prospect as one."""

import pytest

from leadpulse import answering
from leadpulse.answering import rule_kind
from leadpulse.config import Settings
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow

PHONE = "+13035550123"
ASK = (
    "Hey I am interested in this rental property, would you give me a call so I can get all the"
    " details."
)


def settings(tmp_path, **overrides) -> Settings:
    values = {"sqlite_path": tmp_path / "db.sqlite", "voice_mode": "off", **overrides}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def process(workflow: Workflow, message: str, source: str = "s") -> dict:
    key = workflow.accept(Inquiry(property_id="aspen-court", source_id=source, message=message))
    row = workflow.process(key["id"])
    assert row is not None
    return row


def bodies(row: dict) -> tuple[str, str]:
    return row["deliveries"]["prospect"]["body"], row["deliveries"]["manager"]["body"]


@pytest.mark.parametrize(
    "text",
    [
        "would you give me a call so I can get all the details.",
        "Can someone phone me?",
        "Please call me back tomorrow.",
        "Feel free to reach me at 303-555-0123.",
        "Could you call me about the unit?",
    ],
)
def test_callback_requests_are_recognized(text):
    assert rule_kind(text) == "callback_request"


@pytest.mark.parametrize(
    "text",
    [
        "Can I call you tomorrow?",
        "Is there a call box at the gate?",
        "Who do I call about repairs?",
        "You can reach me at sam@example.com.",
    ],
)
def test_other_mentions_of_calls_are_not(text):
    assert rule_kind(text) != "callback_request"


def test_an_email_that_only_asks_for_a_call(tmp_path):
    row = process(Workflow(settings(tmp_path)), ASK)
    result = row["result"]
    assert result["open"] == []  # nothing under "Needs your answer", so no "Save to details"
    assert result["callback"] == {"asked": [ASK]}
    assert row["state"] == "ESCALATED"  # the manager has something to do
    reply, summary = bodies(row)
    # It still reads naturally: no empty answers section, the request not echoed back.
    assert reply == (
        "Hello,\n\nThank you for your interest in Aspen Court.\n\n"
        "Our property manager will give you a call: just reply with the best number to reach"
        " you.\n\nIf anything else comes up, just reply to this email.\n\n"
        "Best regards,\nThe Aspen Court leasing team"
    )
    assert "Callback requested: no number given" in summary
    assert "Needs your answer" not in summary


def test_the_number_the_prospect_gave_is_shown(tmp_path):
    row = process(Workflow(settings(tmp_path)), f"{ASK} My number is (303) 555-0123.")
    reply, summary = bodies(row)
    assert f"Our property manager will give you a call at {PHONE}." in reply
    assert f"Callback requested: {PHONE}" in summary
    assert "give me a call" not in reply


def test_a_request_below_the_sign_off_counts(tmp_path):
    message = "Is there a pet fee?\n\nThanks,\nSam\nFeel free to call me at 303-555-0123."
    row = process(Workflow(settings(tmp_path)), message)
    assert row["result"]["callback"]
    assert f"Callback requested: {PHONE}" in bodies(row)[1]


def test_questions_beside_the_request_are_still_answered(tmp_path):
    rent = "What is covered in the rent and what is the total price?"
    row = process(Workflow(settings(tmp_path)), f"{rent} {ASK}")
    reply, summary = bodies(row)
    assert row["result"]["answers"] and "Here are the answers" in reply
    assert "will give you a call" in reply and ASK not in reply
    assert all("call" not in o["question"] for o in row["result"]["open"])
    assert summary.index("Callback requested") < summary.index("Original message")


def test_no_request_no_callback(tmp_path):
    row = process(Workflow(settings(tmp_path)), "Is there a pet fee?")
    reply, summary = bodies(row)
    assert "callback" not in row["result"]
    assert "Callback requested" not in summary and "give you a call" not in reply


def test_gemini_path_flags_the_request_whether_or_not_the_model_lists_it(tmp_path, monkeypatch):
    cfg = settings(tmp_path, llm_backend="gemini", gemini_model="test-model")
    book = Workflow(cfg).book
    reworded = [{"question": "Could you call me with all the details?", "source": ASK}]
    for modeled in (reworded, []):
        monkeypatch.setattr(answering, "understand", lambda message, cfg, m=modeled: ({}, m))
        inquiry = Inquiry(property_id="aspen-court", source_id="g", message=ASK)
        result = answering.analyze(inquiry, cfg, book)
        assert result["open"] == [] and result["callback"] == {"asked": [ASK]}


# --- the manager marks the callback done -----------------------------------------------------


def client_for(tmp_path):
    from fastapi.testclient import TestClient

    from leadpulse.api import create_app

    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    return workflow, TestClient(create_app(cfg, workflow))


def test_marking_a_callback_done_records_who_and_when_once(tmp_path):
    workflow, client = client_for(tmp_path)
    row = process(workflow, ASK)
    assert row["state"] == "ESCALATED"

    body = {"by": "Dana", "note": "Left a voicemail, will try again Friday."}
    done = client.post(f"/api/inquiries/{row['id']}/called-back", json=body).json()
    mark = done["result"]["callback"]["done"]
    assert mark["by"] == "Dana" and mark["note"] == body["note"] and mark["at"] > 0
    assert done["state"] == "ANSWERED"  # nothing else was waiting
    assert "Callback requested." not in done["result"]["review"]
    assert done["deliveries"] == row["deliveries"]  # no email

    again = client.post(
        f"/api/inquiries/{row['id']}/called-back", json={"by": "Someone else"}
    ).json()
    assert again["result"]["callback"]["done"] == mark  # the first record stands


def test_an_open_question_keeps_the_inquiry_waiting(tmp_path):
    workflow, client = client_for(tmp_path)
    tenants = "Are there any other tenants on the property?"
    row = process(workflow, f"{tenants} {ASK}")
    done = client.post(f"/api/inquiries/{row['id']}/called-back", json={}).json()
    assert done["result"]["callback"]["done"]["by"] == "manager"
    assert done["state"] == "ESCALATED"
    answered = client.post(
        f"/api/inquiries/{row['id']}/follow-up",
        json={"follow_up_id": "fu-callback", "answers": [{"question": tenants, "answer": "Two."}]},
    ).json()
    assert answered["state"] == "ANSWERED"


def test_answering_questions_first_still_waits_for_callback(tmp_path):
    workflow, client = client_for(tmp_path)
    tenants = "Are there any other tenants on the property?"
    row = process(workflow, f"{tenants} {ASK}", source="cb-second")
    answered = client.post(
        f"/api/inquiries/{row['id']}/follow-up",
        json={"follow_up_id": "fu-first", "answers": [{"question": tenants, "answer": "Two."}]},
    ).json()
    assert answered["state"] == "ESCALATED"
    done = client.post(f"/api/inquiries/{row['id']}/called-back", json={}).json()
    assert done["state"] == "ANSWERED"


def test_the_identity_proxy_names_the_manager(tmp_path):
    workflow, client = client_for(tmp_path)
    row = process(workflow, ASK)
    headers = {"X-Goog-Authenticated-User-Email": "accounts.google.com:dana@example.com"}
    done = client.post(
        f"/api/inquiries/{row['id']}/called-back", json={"by": "typed"}, headers=headers
    ).json()
    assert done["result"]["callback"]["done"]["by"] == "dana@example.com"


def test_marking_needs_a_finished_inquiry_that_asked_for_a_call(tmp_path):
    workflow, client = client_for(tmp_path)
    plain = process(workflow, "Is there a pet fee?", source="plain")
    assert client.post(f"/api/inquiries/{plain['id']}/called-back", json={}).status_code == 409
    waiting = workflow.accept(Inquiry(property_id="aspen-court", source_id="new", message=ASK))
    assert client.post(f"/api/inquiries/{waiting['id']}/called-back", json={}).status_code == 409
    assert client.post("/api/inquiries/nope/called-back", json={}).status_code == 404

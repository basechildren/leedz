"""Re-check an old inquiry's open questions, and suggest where a manager's answer belongs."""

import pytest
from fastapi.testclient import TestClient

from leadpulse import delivery, profiles
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow

MESSAGE = (
    "To whom it may concern,\r\n\r\nI saw this rental property online and wanted to get more"
    " information about\r\nit. Are there any other tenants on the property? Would you be able"
    " to\r\nschedule a tour of the property and send over any recent pictures of the\r\navailable"
    " rooms? What is covered in the rent and what is the total price?\r\n\r\nThank you,\r\nVraj"
)
TENANTS = "Are there any other tenants on the property?"
TOUR = (
    "Would you be able to schedule a tour of the property and send over any recent pictures"
    " of the available rooms?"
)


@pytest.fixture
def app(tmp_path):
    cfg = Settings(_env_file=None, sqlite_path=tmp_path / "db.sqlite")  # pyright: ignore[reportCallIssue]
    workflow = Workflow(cfg)
    return workflow, TestClient(create_app(cfg, workflow))


def legacy(workflow: Workflow) -> str:
    """An inquiry as an older image stored it: open questions only as ``review`` strings, cut
    where Gmail wrapped the lines."""
    row = workflow.accept(Inquiry(property_id="aspen-court", source_id="old", message=MESSAGE))
    workflow.process(row["id"])

    def as_before(old):
        result = {k: v for k, v in old["result"].items() if k != "open"}
        result["review"] = [TENANTS, "Would you be able to", "available rooms?"]
        return {**old, "result": result, "state": "ESCALATED"}

    workflow.store.mutate(row["id"], as_before)
    return row["id"]


def test_recheck_fixes_an_old_inquiry_once_and_sends_nothing(app, monkeypatch):
    workflow, client = app
    key = legacy(workflow)
    before = workflow.store.get(key)
    assert before
    assert [o["question"] for o in delivery.open_items(before)][1] == "Would you be able to"

    sent = []
    monkeypatch.setattr("leadpulse.workflow.send", lambda *a, **k: sent.append(a))
    fixed = client.post(f"/api/inquiries/{key}/recheck-questions").json()
    assert [o["question"] for o in fixed["result"]["open"]] == [TENANTS, TOUR]
    assert fixed["result"]["open"][1]["kind"] == "tour_request"
    assert fixed["result"]["review"] == [TENANTS, TOUR]
    assert fixed["deliveries"] == before["deliveries"] and fixed["state"] == "ESCALATED"
    assert fixed["result"]["answers"] == before["result"]["answers"]
    assert sent == []

    again = client.post(f"/api/inquiries/{key}/recheck-questions").json()
    assert again["result"] == fixed["result"]  # idempotent: nothing changes the second time

    # The tidied questions can be answered as usual.
    answered = client.post(
        f"/api/inquiries/{key}/follow-up",
        json={"follow_up_id": "fu-recheck", "answers": [{"question": TOUR, "answer": "Yes."}]},
    )
    assert answered.status_code == 200
    # An answered question keeps its wording on a later re-check.
    later = client.post(f"/api/inquiries/{key}/recheck-questions").json()
    assert TOUR in [o["question"] for o in later["result"]["open"]]


def test_recheck_waits_for_processing_and_knows_missing_inquiries(app):
    workflow, client = app
    row = workflow.accept(Inquiry(property_id="aspen-court", source_id="new", message=MESSAGE))
    assert client.post(f"/api/inquiries/{row['id']}/recheck-questions").status_code == 409
    assert client.post("/api/inquiries/nope/recheck-questions").status_code == 404


def test_new_inquiries_already_arrive_tidy(app):
    workflow, _ = app
    row = workflow.accept(Inquiry(property_id="aspen-court", source_id="fresh", message=MESSAGE))
    done = workflow.process(row["id"])
    assert done
    assert [o["question"] for o in done["result"]["open"]] == [TENANTS, TOUR]


def test_a_suggestion_saves_nothing_and_applies_through_the_profile_put(app, monkeypatch):
    monkeypatch.setattr(profiles, "starting_details", lambda prop: {})  # lease clauses only
    workflow, client = app
    body = {"question": TENANTS, "answer": "Two tenants share the house."}
    proposal = client.post("/api/properties/aspen-court/suggest", json=body).json()
    assert proposal["target"] == "field" and proposal["field"] == "occupancy"
    assert proposal["value"] == "Two tenants share the house." and proposal["revision"] == 0
    assert workflow.profile("aspen-court").revision == 0  # nothing saved yet

    # What the console's Apply does: the current profile, the one field changed, revision kept.
    view = client.get("/api/properties/aspen-court/profile").json()
    profile = view["profile"]
    profile["details"]["occupancy"] = proposal["value"]
    assert client.put("/api/properties/aspen-court/profile", json=profile).status_code == 200
    assert client.put("/api/properties/aspen-court/profile", json=profile).status_code == 409

    answered = workflow.process(
        workflow.accept(
            Inquiry(property_id="aspen-court", source_id="after", message=f"Hi, {TENANTS}")
        )["id"]
    )
    assert answered and answered["state"] == "ANSWERED"

    private = {"question": "What religion are the roommates?", "answer": "Catholic."}
    assert (
        client.post("/api/properties/aspen-court/suggest", json=private).json()["target"] == "none"
    )
    assert (
        client.post(
            "/api/properties/aspen-court/suggest", json={"question": "Hi?", "answer": ""}
        ).status_code
        == 422
    )


def test_recheck_turns_an_old_call_me_question_into_a_callback_request(app):
    """Before callback requests existed, "call me" was stored as a question to answer."""
    workflow, client = app
    ask = "Would you give me a call so I can get all the details about the rental property?"
    row = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="old-call", message=f"Hi, {TENANTS}")
    )
    workflow.process(row["id"])

    def as_before(old):
        result = {k: v for k, v in old["result"].items() if k not in ("open", "callback")}
        result["review"] = [TENANTS, ask]
        return {**old, "result": result, "state": "ESCALATED"}

    workflow.store.mutate(row["id"], as_before)
    fixed = client.post(f"/api/inquiries/{row['id']}/recheck-questions").json()
    assert [o["question"] for o in fixed["result"]["open"]] == [TENANTS]
    assert fixed["result"]["callback"]["asked"] == [ask]
    assert fixed["result"]["review"][-1] == "Callback requested."
    assert fixed["state"] == "ESCALATED"
    again = client.post(f"/api/inquiries/{row['id']}/recheck-questions").json()
    assert again["result"] == fixed["result"]
    done = client.post(f"/api/inquiries/{row['id']}/called-back", json={"by": "Sam", "note": ""})
    assert done.status_code == 200

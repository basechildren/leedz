"""Property details: edited in the console, searched by the email worker and the phone agent."""

import struct
import zlib

import pytest
from fastapi.testclient import TestClient

from leadpulse import delivery, profiles, voice_agent
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.fair_housing import PRIVATE_REPLY
from leadpulse.models import PROPERTIES, Inquiry, Property
from leadpulse.workflow import Workflow

PROFILE_PATH = "/api/properties/aspen-court/profile"
DECLINED = "Declined: question about residents' personal characteristics"


def png(seed: int = 0) -> bytes:
    """A real 1x1 PNG; ``seed`` changes the pixel so each file differs."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixel = zlib.compress(bytes([0, seed % 256, 0, 0]))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")
    )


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


def save(client: TestClient, **changes) -> dict:
    current = client.get(PROFILE_PATH).json()["profile"]
    details = {**current["details"], **changes.pop("details", {})}
    response = client.put(PROFILE_PATH, json={**current, **changes, "details": details})
    assert response.status_code == 200, response.text
    return response.json()


def test_first_draft_starts_from_the_packet_details(app):
    _, _, client = app
    details = client.get(PROFILE_PATH).json()["profile"]["details"]
    keys = {
        "rent",
        "deposits",
        "fees",
        "utilities",
        "availability",
        "lease_term",
        "location",
        "parking",
        "laundry",
        "pets",
        "amenities",
        "tour_times",
        "application",
        "contact",
    }
    assert keys <= details.keys() and "$75 a month" in details["parking"]
    assert "Dogs are not allowed" in details["pets"]  # consistent with the lease


def test_first_draft_is_seeded_from_the_lease_packet(app):
    _, _, client = app
    view = client.get(PROFILE_PATH).json()
    assert view["seeded"] and view["profile"]["revision"] == 0
    assert "$1,850" in view["profile"]["details"]["rent"]
    keys = {f["key"] for f in view["fields"]}
    assert {"rent", "utilities", "parking", "laundry", "pets", "tour_times", "contact"} <= keys
    groups = {f["group"] for f in view["fields"]}
    assert groups >= {"Household and house rules", "Tours and applying"}
    assert view["limits"] == {"photos": 6, "photo_bytes": 5 * 1024 * 1024}


@pytest.mark.parametrize(
    ("prop", "name", "questions"),
    [
        (
            "bay-laurel-house",
            "Bay Laurel House",
            {
                "What is the rent for Extended Room 2?": "$1,450",
                "Does the Master Suite have a private bathroom?": "private en suite bathroom",
                "Is Xfinity Wi-Fi included?": "paid for by the landlord",
                "How many roommates are there?": "Two tenants currently live in the home",
                "When was the house built?": "built in 1969",
            },
        ),
        (
            "creekside-condo",
            "Creekside Condo",
            {
                "How many square feet is it?": "817 square feet",
                "Is the bathroom shared?": "Both roommates share the condo's only bathroom",
                "Where does the current roommate sleep?": "sleeps in a nook in the living area",
            },
        ),
        (
            "mission-oak-house",
            "Mission Oak House",
            {
                "Do I rent the entire house?": "directly from the owner under one lease",
                "Are there current tenants?": "The home is vacant",
            },
        ),
    ],
)
def test_demo_profiles_answer_inquiries_before_a_manager_saves(app, prop, name, questions):
    _, workflow, client = app
    assert client.get("/api/config").json()["properties"][prop] == name
    view = client.get(f"/api/properties/{prop}/profile").json()
    assert view["seeded"] and view["profile"]["revision"] == 0 and not view["warnings"]
    docs = client.get(f"/api/documents/{prop}").json()
    assert [d["slug"] for d in docs] == ["rental-terms", "application-guide"]
    for doc in docs:
        assert client.get(doc["url"]).content.startswith(b"%PDF-")
    for index, (question, expected) in enumerate(questions.items()):
        result = process(workflow, f"demo-{index}", question, prop)
        assert result["state"] == "ANSWERED"
        assert expected in result["result"]["answers"][0]["quote"]


def test_bay_laurel_profile_lists_all_rates_and_only_open_rooms_in_availability_answers(app):
    _, workflow, client = app
    prop = "bay-laurel-house"
    profile = client.get(f"/api/properties/{prop}/profile").json()["profile"]
    assert len(profile["rooms"]) == len({unit["price"] for unit in profile["units"]}) == 6
    assert len([room for room in profile["rooms"] if room["status"] == "available"]) == 4
    result = process(workflow, "availability", "Which rooms are available?", prop)
    [answer] = result["result"]["answers"]
    assert "available Occupied" not in answer["quote"]
    assert all(
        f"Unit {room['room']}:" in answer["quote"]
        for room in profile["rooms"]
        if room["status"] == "available"
    )


def test_an_edit_answers_the_next_inquiry_and_is_property_specific(app, monkeypatch):
    monkeypatch.setattr(profiles, "starting_details", lambda prop: {})  # lease clauses only
    _, workflow, client = app
    question = "Is there laundry in the building?"
    before = process(workflow, "before", question)
    assert before["state"] == "ESCALATED"

    saved = save(client, details={"laundry": "Free washers and dryers in the basement."})
    assert saved["profile"]["revision"] == 1 and saved["profile"]["updated"]
    assert saved["profile"]["details"]["rent"].startswith("Monthly rent is $1,850")  # seed kept

    after = process(workflow, "after", question)
    assert after["state"] == "ANSWERED"
    answer = after["result"]["answers"][0]
    assert answer["source"] == "profile" and answer["citation"] == "Property details: Laundry"
    body = after["deliveries"]["prospect"]["body"]
    assert "Free washers and dryers in the basement. (per Property details: Laundry)" in body
    assert process(workflow, "other", question, "pine-court")["state"] == "ESCALATED"
    assert not process(workflow, "load", question, load_run="ab12cd")["result"]["answers"]

    # A second edit takes effect on the very next inquiry (the search is keyed by revision).
    save(client, details={"laundry": "Coin laundry on floor 2."})
    again = process(workflow, "again", question)
    assert again["result"]["answers"][0]["quote"] == "Coin laundry on floor 2."


def test_stale_saves_are_refused(app):
    _, _, client = app
    original = client.get(PROFILE_PATH).json()["profile"]
    assert client.put(PROFILE_PATH, json=original).status_code == 200
    assert client.put(PROFILE_PATH, json=original).status_code == 409
    unknown = client.put(PROFILE_PATH, json={**original, "details": {"gender": "x"}})
    assert unknown.status_code == 422  # only template fields; there is no field for traits


def test_protected_text_saves_with_a_warning_and_is_never_used(app):
    _, workflow, client = app
    saved = save(
        client,
        details={"occupancy": "Two tenants live here. Both are Christian women."},
        tenants=[{"label": "Room 2", "notes": "Works nights, quiet days.", "consent": True}],
    )
    assert saved["warnings"] == ["Current tenants or roommates"]
    result = process(workflow, "how-many", "How many tenants live there?")
    quote = result["result"]["answers"][0]["quote"]
    assert "Two tenants live here." in quote and "Christian" not in quote and "women" not in quote


def test_lease_and_profile_conflicts_are_flagged_to_the_manager(app):
    _, workflow, client = app
    save(client, details={"rent": "Rent is $1,700 a month."})
    result = process(workflow, "rent", "How much is the monthly rent?")
    assert result["state"] == "ESCALATED"
    [item] = result["result"]["open"]
    assert item["kind"] == "conflict" and "different amounts" in item["reason"]
    assert "Rent is $1,700" not in result["deliveries"]["prospect"]["body"]

    save(client, details={"rent": "Rent is $1,850 a month, due on the 1st."})
    agreed = process(workflow, "rent-ok", "What is the rent?")
    assert agreed["state"] == "ANSWERED"
    assert agreed["result"]["answers"][0]["source"] == "profile"


def test_units_and_household_answer_current_questions(app):
    _, workflow, client = app
    save(
        client,
        units=[{"unit": "2B", "beds": "2", "baths": "1", "price": "$1,850", "available": "Feb 1"}],
        rooms=[{"room": "1", "status": "occupied"}, {"room": "2", "status": "available"}],
        details={"occupancy": "Two tenants.", "quiet_hours": "Quiet after 10 pm."},
    )
    units = process(workflow, "units", "Which units are available?")
    assert units["state"] == "ANSWERED"
    assert "2B" in units["result"]["answers"][0]["quote"]
    quiet = process(workflow, "quiet", "What are the quiet hours?")
    assert quiet["result"]["answers"][0]["quote"] == "Quiet after 10 pm."


def test_photo_upload_storage_and_attachment(app, monkeypatch):
    cfg, workflow, client = app
    url = "/api/properties/aspen-court/photos"
    first = client.post(f"{url}?name=kitchen.png&caption=Kitchen", content=png(1))
    assert first.status_code == 200, first.text
    [photo] = first.json()["profile"]["photos"]
    assert photo["caption"] == "Kitchen" and photo["content_type"] == "image/png"
    assert client.get(f"{url}/{photo['id']}").content == png(1)
    assert client.post(url, content=b"GIF89a not allowed").status_code == 400
    assert client.post(url, content=b"x" * (5 * 1024 * 1024 + 1)).status_code == 413
    for n in range(2, 5):
        assert client.post(f"{url}?name=room{n}.png", content=png(n)).status_code == 200

    result = process(workflow, "photos", "Could you send me some photos of the apartment?")
    assert result["state"] == "ANSWERED"
    assert len(result["result"]["photos"]) == 3
    prospect = result["deliveries"]["prospect"]
    assert [a["name"] for a in prospect["attachments"]][0] == "kitchen.png"
    assert "attached 3 photos of Aspen Court" in prospect["body"]
    assert "attachments" not in result["deliveries"]["manager"]

    # Outside capture mode the image bytes go out with the email.
    sent = []
    monkeypatch.setattr(
        "leadpulse.workflow.send", lambda cfg, r, s, b, i, files=None: sent.append(files) or "id"
    )
    workflow.cfg = cfg.model_copy(update={"delivery_mode": "smtp"})
    process(workflow, "photos-smtp", "Do you have pictures?")
    files = [f for f in sent if f]
    assert files and files[0][0] == ("kitchen.png", "image/png", png(1))
    workflow.cfg = cfg

    removed = client.delete(f"{url}/{photo['id']}").json()
    assert photo["id"] not in {p["id"] for p in removed["profile"]["photos"]}
    assert client.get(f"{url}/{photo['id']}").status_code == 404


def test_saved_answers_are_editable(app):
    _, workflow, client = app
    question = "Is there an EV charger?"
    view = save(
        client,
        questions=[{"question": question, "answer": "By the west door."}],
    )
    assert view["protected_pattern"]
    assert [q["question"] for q in view["profile"]["questions"]] == [question]
    answered = process(workflow, "ev", question)
    assert answered["result"]["answers"][0]["citation"] == f"Property details: {question}"

    edited = save(
        client,
        questions=[{**view["profile"]["questions"][0], "answer": "Behind building B."}],
    )
    assert edited["profile"]["questions"][0]["answer"] == "Behind building B."
    assert process(workflow, "ev2", question)["result"]["answers"][0]["quote"] == (
        "Behind building B."
    )

    save(client, questions=[])
    assert process(workflow, "ev3", question)["state"] == "ESCALATED"


def test_a_suggestion_saves_nothing_and_applies_through_the_profile_put(app, monkeypatch):
    monkeypatch.setattr(profiles, "starting_details", lambda prop: {})
    _, workflow, client = app
    tenants = "Are there any other tenants on the property?"
    body = {"question": tenants, "answer": "Two tenants share the house."}
    proposal = client.post("/api/properties/aspen-court/suggest", json=body).json()
    assert proposal["target"] == "field" and proposal["field"] == "occupancy"
    assert proposal["value"] == "Two tenants share the house." and proposal["revision"] == 0
    assert workflow.profiles.get("aspen-court").revision == 0  # nothing saved yet

    view = client.get("/api/properties/aspen-court/profile").json()
    profile = view["profile"]
    profile["details"]["occupancy"] = proposal["value"]
    assert client.put("/api/properties/aspen-court/profile", json=profile).status_code == 200
    assert client.put("/api/properties/aspen-court/profile", json=profile).status_code == 409

    answered = workflow.process(
        workflow.accept(
            Inquiry(property_id="aspen-court", source_id="after", message=f"Hi, {tenants}")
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


def test_resident_trait_questions_are_declined_with_household_info(app):
    _, workflow, client = app
    save(client, details={"occupancy": "Three tenants.", "quiet_hours": "Quiet after 10 pm."})
    result = process(workflow, "ethnicity", "What ethnicity are the roommates?")
    assert result["state"] == "ANSWERED"  # declined, not escalated
    body = result["deliveries"]["prospect"]["body"]
    assert PRIVATE_REPLY in body and "Three tenants." in body
    summary = result["deliveries"]["manager"]["body"]
    assert DECLINED in summary and "What ethnicity are the roommates?" in summary


def test_a_declined_part_never_takes_a_legitimate_question_with_it(app):
    _, workflow, client = app
    save(client, details={"quiet_hours": "Quiet after 10 pm."})
    result = process(workflow, "mixed", "Are the roommates all women and what are the quiet hours?")
    sources = [a["source"] for a in result["result"]["answers"]]
    assert sources == ["privacy", "profile"]
    assert "Quiet after 10 pm." in result["deliveries"]["prospect"]["body"]


@pytest.mark.parametrize(
    "message",
    [
        "Can I have kids in the unit?",
        "I'm a woman, are the roommates quiet?",
        "Is it a straight walk to campus?",
        "I have two kids, are the neighbors quiet?",
    ],
)
def test_prospects_describing_themselves_are_never_declined(app, message):
    _, workflow, _ = app
    result = process(workflow, "self", message)
    assert all(a.get("source") != "privacy" for a in result["result"]["answers"])
    assert DECLINED not in result["deliveries"]["manager"]["body"]


def test_adding_a_roommate_is_a_lease_question_not_a_lease_change_by_default(app):
    _, workflow, _ = app
    asked = process(workflow, "add", "Can I add a roommate to my lease?")
    assert [o["kind"] for o in asked["result"]["open"]] == ["lease_change"]
    plain = process(workflow, "like", "What are the roommates like?")
    assert all(o["kind"] != "lease_change" for o in plain["result"]["open"])


def test_the_phone_agent_uses_the_same_lookup(app):
    cfg, workflow, client = app
    save(client, details={"laundry": "Free washers in the basement."})
    record = process(workflow, "call", "Hello")
    response, turn = voice_agent.handbook_answer(cfg, workflow, record, "Is there laundry?")
    assert response["found"] and response["answers"][0]["source"] == "profile"
    assert response["answers"][0]["citation"] == "Property details: Laundry"
    declined, _ = voice_agent.handbook_answer(cfg, workflow, record, "Are the roommates all men?")
    assert declined["answers"][0]["quote"].startswith(PRIVATE_REPLY)
    assert not declined.get("also_flagged_for_manager")
    assert turn["answers"]


def test_manager_summary_lists_declines_separately():
    record = {"input": {"property_id": "aspen-court", "reply_to": "p@x.test", "message": "Hi"}}
    result = {
        "answers": [
            {"question": "Q", "quote": "No.", "source": "privacy", "citation": DECLINED},
        ],
        "review": [],
        "open": [],
    }
    summary = delivery.manager_summary(record, result, [], [])
    assert "Answered" not in summary and DECLINED in summary


def test_run_gaps_and_edge_case_qas_across_all_properties(app):
    _, workflow, client = app
    for prop in PROPERTIES:
        view = client.get(f"/api/properties/{prop}/profile").json()
        assert not view["warnings"], (
            f"Unexpected fair housing warnings for {prop}: {view['warnings']}"
        )
        assert view["profile"]["questions"], f"Expected seeded Q&As for {prop}"

    cases: list[tuple[Property, str, str]] = [
        (
            "bay-laurel-house",
            "What is the difference between Standard Room 2 and Standard Room 3?",
            "~150 sq ft",
        ),
        (
            "bay-laurel-house",
            "Is Standard Room 3 larger than Standard Room 2?",
            "~150 sq ft",
        ),
        (
            "bay-laurel-house",
            "How do shared utilities work and who do I pay?",
            "master tenant",
        ),
        ("bay-laurel-house", "Can a friend tour the house for me?", "on your behalf"),
        ("creekside-condo", "Is the living room furnished?", "partially furnished"),
        (
            "creekside-condo",
            "What is the rental process and how long does approval take?",
            "1 to 2 business days",
        ),
        ("mission-oak-house", "Can I charge an EV in the garage?", "120V outlets"),
        ("mission-oak-house", "Do you accept housing vouchers?", "rental assistance"),
    ]
    for idx, (prop, question, expected) in enumerate(cases):
        result = process(workflow, f"edge-{idx}", question, prop)
        assert result["state"] == "ANSWERED", (prop, question, result["result"]["open"])
        assert expected in result["result"]["answers"][0]["quote"]

    privacy = process(
        workflow,
        "creekside-tenure",
        "How long has the current roommate lived there?",
        "creekside-condo",
    )
    assert privacy["state"] == "ANSWERED"
    assert privacy["result"]["answers"][0]["source"] == "privacy"
    assert PRIVATE_REPLY in privacy["deliveries"]["prospect"]["body"]
    assert "parking spot" not in privacy["deliveries"]["prospect"]["body"].lower()

    wiggle = process(
        workflow, "bay-wiggle", "Is there any wiggle room on the rent?", "bay-laurel-house"
    )
    assert wiggle["state"] == "ESCALATED"
    assert [o["kind"] for o in wiggle["result"]["open"]] == ["negotiation"]

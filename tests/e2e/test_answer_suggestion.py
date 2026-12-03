"""The manager's answer suggests a property-details update; Apply saves it, and Re-check
questions tidies an inquiry without sending anything.

Runs under `make e2e`, or against any running API: E2E_API=http://127.0.0.1:8011 pytest <this>.
"""

import json
import os
import time
import uuid
from urllib.request import Request, urlopen

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("E2E") != "1" and not os.environ.get("E2E_API"), reason="needs a running API"
)

API = os.environ.get("E2E_API", "http://127.0.0.1:8010")
TENANTS = "Are there any other tenants on the property?"
# Wrapped the way Gmail sends it: the tour question spans two lines.
MESSAGE = (
    f"Hello,\r\n\r\n{TENANTS} Would you be able to\r\nschedule a tour of the property and send"
    " over any recent pictures of the\r\navailable rooms?\r\n\r\nThanks,\r\nSam"
)
TOUR = (
    "Would you be able to schedule a tour of the property and send over any recent pictures"
    " of the available rooms?"
)


def call(path: str, payload: dict | None = None, method: str | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(
        API + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def submit(message: str) -> dict:
    unique = uuid.uuid4().hex[:10]
    return call(
        "/api/inquiries",
        {
            "property_id": "aspen-court",
            "source_id": f"e2e-suggest-{unique}",
            "message": message,
            "reply_to": f"suggest-{unique}@example.com",
        },
    )


def settled(key: str, timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        row = call("/api/inquiries/" + key)
        if row["state"] in {"ANSWERED", "ESCALATED", "FAILED"}:
            return row
        assert time.monotonic() < deadline, f"timed out in state {row['state']}"
        time.sleep(0.5)


def test_an_answer_becomes_a_property_detail_only_on_apply():
    from playwright.sync_api import sync_playwright

    row = settled(submit(MESSAGE)["id"])
    assert row["state"] == "ESCALATED"
    open_questions = [o["question"] for o in row["result"]["open"]]
    assert TOUR in open_questions  # the wrapped question arrives whole

    edited = "Two tenants share the house; one room is open."
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Inbox", exact=True).click()
        page.locator(".row").first.click()  # the newest inquiry: this one
        page.get_by_label(f"Answer: {TENANTS}").fill("Two tenants share the house.")

        suggestion = page.get_by_label("Property details suggestion")
        suggestion.get_by_text("Current tenants or roommates").wait_for()
        before = call("/api/properties/aspen-court/profile")["profile"]["revision"]
        assert call("/api/properties/aspen-court/profile")["profile"]["revision"] == before

        suggestion.get_by_role("button", name="Edit").click()
        suggestion.get_by_label("Suggested property details text").fill(edited)
        suggestion.get_by_role("button", name="Apply").click()
        page.get_by_text("Saved to Property details → Current tenants or roommates").wait_for()

        page.get_by_role("button", name="Re-check questions").click()
        page.get_by_text("Questions re-checked.").wait_for()
        if os.environ.get("E2E_SCREENS"):
            page.screenshot(path=os.environ["E2E_SCREENS"] + "/answer-suggestion.png")
        browser.close()

    profile = call("/api/properties/aspen-court/profile")["profile"]
    assert profile["details"]["occupancy"] == edited and profile["revision"] == before + 1
    after = call("/api/inquiries/" + row["id"])
    assert after["state"] == "ESCALATED" and not after.get("followups")  # nothing was sent
    assert after["deliveries"] == row["deliveries"]

    # The saved detail answers the next prospect who asks.
    assert settled(submit(f"Hi, {TENANTS} Thanks, Sam")["id"])["state"] == "ANSWERED"


def test_a_request_to_be_called_is_an_action_not_a_question():
    from playwright.sync_api import sync_playwright

    ask = "Hey I am interested in this rental property, would you give me a call so I can get"
    row = settled(submit(f"{ask} all the details.")["id"])
    assert row["state"] == "ESCALATED" and row["result"]["open"] == []
    reply = row["deliveries"]["prospect"]["body"]
    assert "will give you a call" in reply and "give me a call" not in reply

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Inbox", exact=True).click()
        page.locator(".row").first.click()
        page.get_by_role("note", name="Callback requested").get_by_text(
            "no number given"
        ).wait_for()
        assert page.get_by_text("Save to property details").count() == 0
        assert page.get_by_role("button", name="Send follow-up").count() == 0
        if os.environ.get("E2E_SCREENS"):
            page.screenshot(path=os.environ["E2E_SCREENS"] + "/callback-requested.png")
        page.get_by_label("Your name").fill("Dana")
        page.get_by_label("Callback note").fill("Spoke for ten minutes.")
        page.get_by_role("button", name="Mark as called back").click()
        page.get_by_text("Marked as called back.").wait_for()
        notice = page.get_by_role("note", name="Callback requested")
        notice.get_by_text("Spoke for ten minutes.").wait_for()
        if os.environ.get("E2E_SCREENS"):
            page.screenshot(path=os.environ["E2E_SCREENS"] + "/called-back.png")
        browser.close()

    done = call("/api/inquiries/" + row["id"])
    assert done["state"] == "ANSWERED" and done["result"]["callback"]["done"]["by"] == "Dana"

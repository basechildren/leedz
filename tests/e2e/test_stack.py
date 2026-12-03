"""End-to-end tests against the running emulator stack; skipped unless E2E=1 (make e2e)."""

import json
import os
import shutil
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("E2E") != "1", reason="needs `make e2e`")

API = os.environ.get("E2E_API", "http://127.0.0.1:8010")
MAILPIT = os.environ.get("E2E_MAILPIT", "http://127.0.0.1:8025")
ROOT = Path(__file__).resolve().parents[2]
PERSONAS = ROOT / "samples" / "personas"
TERMINAL = {"ANSWERED", "ESCALATED", "FAILED"}
MESSAGE = "Can I bring my indoor cat? Would the owner consider a lower rent?"
COMPOSE = ["docker", "compose", "-f", "docker-compose.yaml", "-f", "docker-compose.e2e.yaml"]


def call(path: str, payload: dict | None = None, method: str | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(
        API + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urlopen(req, timeout=30) as response:
        return response.status, json.load(response)


def submit(tag: str, **extra) -> tuple[dict, str]:
    """Post one inquiry with a unique source id and reply address; returns (row, address)."""
    unique = uuid.uuid4().hex[:10]
    address = f"{tag.replace(':', '-')}-{unique}@example.com"
    body = {
        "property_id": "aspen-court",
        "source_id": f"e2e-{tag}-{unique}",
        "message": MESSAGE,
        "reply_to": address,
        **extra,
    }
    status, row = call("/api/inquiries", body)
    assert status == 202
    return row, address


def wait(key: str, done=lambda r: r["state"] in TERMINAL, timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        _, row = call("/api/inquiries/" + key)
        if done(row):
            return row
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting; last state {row['state']} {row['outbox']}")
        time.sleep(0.25)


def mail_to(address: str) -> list[dict]:
    query = quote(f'to:"{address}"')
    with urlopen(f"{MAILPIT}/api/v1/search?query={query}", timeout=10) as response:
        return json.load(response)["messages"]


def logs(service: str) -> str:
    out = subprocess.run(
        [*COMPOSE, "logs", "--no-color", service], cwd=ROOT, capture_output=True, text=True
    )
    return out.stdout


def services() -> dict[str, dict]:
    _, report = call("/api/status")
    return {s["id"]: s for group in report["groups"] for s in group["services"]}


def test_stack_is_healthy():
    expected = ["api", "worker", "pubsub", "firestore", "gcs", "scheduler", "mailpit", "fake-gmail",
                "gmail", "redis"]  # fmt: skip
    deadline = time.monotonic() + 40  # the scheduler's first sweep and watch run a few s in
    while True:
        found = services()
        states = {
            name: s["history"][-1]["state"] if s["history"] else s["state"]
            for name, s in found.items()
            if s["state"] != "not_configured"
        }
        if states == dict.fromkeys(expected, "operational") or time.monotonic() > deadline:
            break
        time.sleep(1)
    assert states == dict.fromkeys(expected, "operational"), found
    assert found["gmail"]["detail"].startswith("Push active")
    _, config = call("/api/config")
    assert config["emulators"] and config["profile"] == "gcp" and config["model"] == "fake"


def test_pubsub_push_to_worker():
    row, address = submit("happy")
    done = wait(row["id"])
    assert done["state"] == "ESCALATED" and done["generation"] == 1 and done["outbox"] == "done"
    assert done["created"] <= done["dispatched"] <= done["claimed"] <= done["completed"]
    assert done["result"]["answers"][0]["page"] == 3
    assert {d["status"] for d in done["deliveries"].values()} == {"SENT"}
    assert len(mail_to(address)) == 1
    assert f"inquiry={row['id']} generation=1" in logs("worker")


def test_duplicate_submissions_make_one_inquiry_and_one_email():
    unique = uuid.uuid4().hex[:10]
    address = f"dup-{unique}@example.com"
    body = {
        "property_id": "pine-court",
        "source_id": f"e2e-dup-{unique}",
        "message": MESSAGE,
        "reply_to": address,
    }
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda _: call("/api/inquiries", body), range(10)))
    ids = {row["id"] for status, row in results if status == 202}
    assert len(ids) == 1
    done = wait(ids.pop())
    assert done["generation"] == 1
    time.sleep(2)  # let any duplicate push deliveries land before counting mail
    assert len(mail_to(address)) == 1
    with pytest.raises(HTTPError) as conflict:
        call("/api/inquiries", {**body, "message": "different"})
    assert conflict.value.code == 409


def test_lost_publish_is_recovered_by_scheduled_sweep():
    row, _ = submit("fp:publish")
    _, fresh = call("/api/inquiries/" + row["id"])
    assert fresh["outbox"] == "pending" and "dispatched" not in fresh
    done = wait(row["id"], timeout=60)
    assert done["state"] in {"ANSWERED", "ESCALATED"} and done["generation"] == 1
    assert f"publish deferred inquiry={row['id']}" in logs("api")
    assert "/ops/sweep 200" in logs("scheduler")


def test_worker_crash_claim_expires_and_another_attempt_finishes():
    row, address = submit("fp:crash_mid_processing")
    done = wait(row["id"])
    assert done["generation"] == 2
    assert done["state"] == "ESCALATED"
    assert done["claimed"] - done["created"] >= 4  # waited for the 4 s lease to expire
    assert {d["status"] for d in done["deliveries"].values()} == {"SENT"}
    assert len(mail_to(address)) == 1
    assert "failpoint crash_mid_processing" in logs("worker")


def test_uncertain_send_is_flagged_not_resent():
    row, address = submit("fp:crash_after_send")
    done = wait(row["id"])
    assert done["generation"] == 2 and done["state"] == "ESCALATED"
    assert done["deliveries"]["prospect"]["status"] == "REVIEW"
    assert done["deliveries"]["prospect"]["reason"] == "Previous send outcome unknown"
    assert done["deliveries"]["manager"]["status"] == "SENT"
    assert len(mail_to(address)) == 1  # sent once before the crash, never again


def redis_status() -> tuple[str, list[dict]]:
    _, report = call("/api/status")
    redis = next(s for g in report["groups"] for s in g["services"] if s["id"] == "redis")
    return redis["state"], [i for i in report["incidents"] if i["service"] == "redis"]


def until(predicate, timeout: float = 30):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.5)


def test_redis_outage_falls_back_to_the_index_and_shows_as_an_incident():
    subprocess.run([*COMPOSE, "stop", "redis"], cwd=ROOT, check=True, capture_output=True)
    try:
        row, _ = submit("redis-down", message="Is there a pet deposit?")
        done = wait(row["id"])
        assert done["state"] == "ANSWERED"
        assert done["result"]["answers"][0]["section"] == "Pets"
        until(lambda: redis_status()[0] == "down")  # the status monitor (every 2 s) saw it
        _, report = call("/api/status")
        assert report["overall"] in {"partial_outage", "major_outage"}
    finally:
        subprocess.run([*COMPOSE, "start", "redis"], cwd=ROOT, check=True, capture_output=True)
    until(lambda: redis_status()[0] == "operational")
    _, incidents = redis_status()
    assert incidents and incidents[0]["state"] == "down" and incidents[0]["end"] is not None


EXPECTED = json.loads((PERSONAS / "expected.json").read_text())["personas"]


@pytest.mark.parametrize("expected", EXPECTED, ids=[e["file"] for e in EXPECTED])
def test_persona_through_the_stack(expected):
    _, row = call("/api/samples/" + quote(expected["file"]), method="POST")
    done = wait(row["id"])
    result = done["result"]
    assert result["fields"] == expected["fields"]
    answered = [(a["question"], a["citation"]) for a in result["answers"]]
    assert answered == [(a["question"], a["citation"]) for a in expected["answered"]]
    assert result["review"] == expected["escalated"]
    assert done["state"] == expected["state"]
    assert done["deliveries"]["prospect"]["recipient"] == expected["reply_to"]
    for text in expected.get("must_not_contain", []):
        assert text not in done["deliveries"]["prospect"]["body"]


def test_gmail_intake_through_fake_mailbox():
    mailbox = ROOT / ".leadpulse" / "mailbox" / "pine-court"
    mailbox.mkdir(parents=True, exist_ok=True)
    stem = "e2e-" + uuid.uuid4().hex[:10]
    shutil.copy(PERSONAS / "06-terse-phone.eml", mailbox / (stem + ".eml"))
    deadline = time.monotonic() + 60
    match = None
    while match is None and time.monotonic() < deadline:
        _, rows = call("/api/inquiries?limit=200")
        match = next((r for r in rows if r["input"]["source_id"] == "gmail:" + stem), None)
        time.sleep(0.5)
    assert match is not None, "gmail intake did not pick up the message"
    done = wait(match["id"])
    assert done["result"]["answers"][0]["section"] == "Parking"
    processed = ROOT / ".leadpulse" / "mailbox" / "processed" / (stem + ".eml")
    deadline = time.monotonic() + 30
    while not processed.is_file() and time.monotonic() < deadline:
        time.sleep(0.5)  # the label poll (every 15 s here) removes the label afterwards
    assert processed.is_file()


def test_gmail_push_is_event_driven():
    """fake-gmail announces a new message on the Gmail topic; Pub/Sub pushes it to /gmail/push."""
    mailbox = ROOT / ".leadpulse" / "mailbox" / "maple-flats"
    mailbox.mkdir(parents=True, exist_ok=True)
    stem = "push-" + uuid.uuid4().hex[:10]
    dropped = time.time()
    shutil.copy(PERSONAS / "06-terse-phone.eml", mailbox / (stem + ".eml"))
    deadline = time.monotonic() + 10  # far shorter than the poll interval
    match = None
    while match is None and time.monotonic() < deadline:
        _, rows = call("/api/inquiries?limit=50")
        match = next((r for r in rows if r["input"]["source_id"] == "gmail:" + stem), None)
        time.sleep(0.2)
    assert match is not None, "push did not deliver the message"
    done = wait(match["id"])
    assert done["intake"]["via"] == "push"
    assert done["intake"]["noticed"] - dropped < 5
    assert "gmail push history=" in logs("api")


# Pub/Sub (and its emulator) slows pushes to an endpoint that keeps failing, per subscription.
# So this test makes its own push subscription to the same worker endpoint, with the same
# dead-letter policy as the stack's, instead of failing the shared one the tests above rely on.
def test_dead_letter_after_max_delivery_attempts():
    os.environ.setdefault("PUBSUB_EMULATOR_HOST", "127.0.0.1:8085")
    from google.cloud import pubsub_v1

    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()
    run = uuid.uuid4().hex[:8]
    project = "projects/leadpulse-local"
    topic, dead_topic = f"{project}/topics/e2e-tasks-{run}", f"{project}/topics/e2e-dead-{run}"
    push, dead = (
        f"{project}/subscriptions/e2e-push-{run}",
        f"{project}/subscriptions/e2e-dead-{run}",
    )
    publisher.create_topic(name=topic)
    publisher.create_topic(name=dead_topic)
    subscriber.create_subscription(request={"name": dead, "topic": dead_topic})
    subscriber.create_subscription(
        request={
            "name": push,
            "topic": topic,
            "ack_deadline_seconds": 10,
            "push_config": {"push_endpoint": "http://workers:8080/tasks"},
            "dead_letter_policy": {"dead_letter_topic": dead_topic, "max_delivery_attempts": 5},
        }
    )
    try:
        marker = "not-a-task-" + run
        publisher.publish(topic, marker.encode()).result()
        message = None
        deadline = time.monotonic() + 120
        while message is None and time.monotonic() < deadline:
            response = subscriber.pull(
                request={"subscription": dead, "max_messages": 10}, timeout=15
            )
            message = next(
                (
                    m.message
                    for m in response.received_messages
                    if m.message.data == marker.encode()
                ),
                None,
            )
        assert message is not None, "message was not dead-lettered"
        assert message.attributes["CloudPubSubDeadLetterSourceDeliveryCount"] == "5"
        assert logs("worker").count('"POST /tasks HTTP/1.1" 400') >= 5
    finally:
        subscriber.delete_subscription(request={"subscription": push})
        subscriber.delete_subscription(request={"subscription": dead})
        publisher.delete_topic(request={"topic": topic})
        publisher.delete_topic(request={"topic": dead_topic})


def test_every_view_scrolls_to_its_end_in_a_short_window():
    """Wheel-scroll each view in a 1280x600 window; the last element must come into view."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")  # the installed Chrome; nothing to download
        page = browser.new_page(viewport={"width": 1280, "height": 600})
        page.goto(API)
        page.get_by_role("button", name="Status", exact=True).click()
        page.get_by_role("heading", name="Incidents").wait_for()
        for _ in range(40):
            page.mouse.wheel(0, 400)
        page.wait_for_timeout(300)
        incidents = page.get_by_role("heading", name="Incidents").bounding_box()
        assert incidents and incidents["y"] + incidents["height"] <= 600

        page.get_by_role("button", name="Inbox", exact=True).click()
        page.locator(".row").first.wait_for()
        page.mouse.move(380, 400)  # over the list pane, right of the sidebar
        for _ in range(40):
            page.mouse.wheel(0, 400)
        page.mouse.move(800, 400)  # over the detail pane
        for _ in range(40):
            page.mouse.wheel(0, 400)
        page.wait_for_timeout(300)
        last_row = page.locator(".row").last.bounding_box()
        replay = page.get_by_role("button", name="Replay as duplicate").bounding_box()
        assert last_row and last_row["y"] + last_row["height"] <= 600
        assert replay and replay["y"] + replay["height"] <= 600
        browser.close()


def test_load_panel_runs_a_tagged_batch_and_reports_metrics():
    """Start a 10-inquiry run from the console; the run finishes and stays out of the inbox."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Load test", exact=True).click()
        page.get_by_role("button", name="Start").click()
        run_id = page.locator(".run-line .mono").inner_text()
        page.get_by_role("button", name="Start").wait_for(timeout=60_000)
        browser.close()

    until(lambda: call(f"/api/load/{run_id}")[1]["completed"] == 10)
    _, metrics = call(f"/api/load/{run_id}")
    assert metrics["failed"] == 0 and metrics["e2e_ms"]["p50"] > 0
    assert {s["name"] for s in metrics["stages"] if s["n"]} >= {"publish", "queue", "processing"}
    _, hidden = call("/api/inquiries?hide_load=true")
    assert not [r for r in hidden if r["input"].get("load_run") == run_id]
    _, shown = call("/api/inquiries?hide_load=false&limit=200")
    assert len([r for r in shown if r["input"].get("load_run") == run_id]) == 10


def test_status_page_names_unused_services_once_at_the_end():
    """Services this deployment does not use are not listed; a footer names them."""
    from playwright.sync_api import sync_playwright

    off = [s["name"] for s in services().values() if s["state"] == "not_configured"]
    assert "Gemini" in off
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.goto(API)
        page.get_by_role("button", name="Status", exact=True).click()
        footer = page.locator(".not-enabled")
        footer.wait_for()
        assert footer.inner_text() == "Not enabled: " + ", ".join(off)
        listed = page.locator(".services .service-name").all_inner_texts()
        assert "API" in listed and not set(off) & set(listed)
        assert page.get_by_text("Not configured").count() == 0
        browser.close()


def test_deleting_a_run_from_compare_runs_removes_only_its_load_inquiries():
    """Delete a finished run from the console; Firestore keeps every other inquiry."""
    from playwright.sync_api import sync_playwright

    run = uuid.uuid4().hex[:8]
    call(f"/api/load/{run}", {"size": 3, "source": "api"})
    tagged = [submit(f"load-{run}-{n}", load_run=run)[0] for n in range(3)]
    real, _ = submit("keep-real")
    for row in tagged:
        wait(row["id"])
    wait(real["id"])

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Load test", exact=True).click()
        page.get_by_role("tab", name="Compare runs").click()
        button = page.locator('button[aria-label^="Delete run"][aria-label*="N=3 · API"]').first
        button.wait_for(state="attached", timeout=15_000)
        button.hover()
        button.click()
        dialog = page.get_by_role("dialog")
        assert "This removes its 3 load-test inquiries" in dialog.inner_text()
        assert "can't be undone" in dialog.inner_text()
        dialog.get_by_role("button", name="Delete run").click()
        dialog.wait_for(state="detached")
        browser.close()

    _, runs = call("/api/load")
    assert run not in [r["run"] for r in runs]
    _, metrics = call(f"/api/load/{run}")
    assert metrics["accepted"] == 0
    _, kept = call(f"/api/inquiries/{real['id']}")
    assert kept["id"] == real["id"]
    status, again = call(f"/api/load/{run}", method="DELETE")
    assert status == 200 and again["deleted"] == 0


def test_manager_answers_an_open_question_and_the_prospect_gets_one_follow_up():
    """Type an answer in the inquiry's Needs manager block; one follow-up reaches the mailbox."""
    from playwright.sync_api import sync_playwright

    question = "Are there any other tenants on the property?"
    row, address = submit("followup", message=f"Hello,\n\n{question}\n\nThanks,\nSam")
    escalated = wait(row["id"])
    assert escalated["state"] == "ESCALATED"
    assert [o["question"] for o in escalated["result"]["open"]] == [question]

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Inbox", exact=True).click()
        preview = page.locator(".row-open .ellipsis", has_text=question).first
        preview.wait_for()
        preview.click()
        box = page.get_by_label(f"Answer: {question}")
        box.fill("Two other tenants live in the building; you would have your own unit.")
        send = page.get_by_role("button", name="Send follow-up")
        send.click()
        page.get_by_text("Follow-up sent.").wait_for()
        page.get_by_text("Two other tenants live in the building").first.wait_for()
        if os.environ.get("E2E_SCREENS"):
            page.screenshot(path=os.environ["E2E_SCREENS"] + "/inquiry-follow-up.png")
        browser.close()

    done = wait(row["id"], lambda r: r["state"] == "ANSWERED", timeout=30)
    [follow_up] = done["followups"].values()
    assert follow_up["status"] == "SENT" and follow_up["recipient"] == address
    subjects = sorted(m["Subject"] for m in mail_to(address))
    assert subjects == ["Re: Your inquiry about Aspen Court", "Your inquiry about Aspen Court"]


def test_an_edit_on_the_properties_page_answers_the_next_inquiry():
    """Fill in Laundry and upload a photo in the console; the next inquiry is answered from
    the property details and its reply carries the photo."""
    import struct
    import tempfile
    import zlib

    from playwright.sync_api import sync_playwright

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    image = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes([0, 120, 160, 200])))
        + chunk(b"IEND", b"")
    )
    question = "Is there laundry in the building? Could you send me some photos?"
    row, _ = submit("details-before", message=f"Hello,\n\n{question}\n\nThanks,\nSam")
    assert wait(row["id"])["state"] == "ESCALATED"

    screens = os.environ.get("E2E_SCREENS")
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as p:
        photo = Path(folder) / "laundry-room.png"
        photo.write_bytes(image)
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Properties", exact=True).click()
        page.locator(".profile-property select").select_option("aspen-court")
        form = page.locator(".profile-form")
        laundry = form.get_by_label("Laundry", exact=True)
        laundry.fill("Free washers and dryers in the basement, open 7 am to 10 pm.")
        form.get_by_label("Current tenants or roommates").fill("Two tenants share the house.")
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Saved. The next inquiry uses these details.").wait_for()
        page.locator("input[type=file]").set_input_files(str(photo))
        page.get_by_text("Photo added.").wait_for()
        page.locator(".photo-card img").first.wait_for()
        page.get_by_text("Last edited").wait_for()
        if screens:
            page.screenshot(path=screens + "/properties-page.png", full_page=True)
        browser.close()

    row, address = submit("details-after", message=f"Hello,\n\n{question}\n\nThanks,\nSam")
    done = wait(row["id"])
    assert done["state"] == "ANSWERED", done["result"]
    answer = done["result"]["answers"][0]
    assert answer["citation"] == "Property details: Laundry"
    prospect = done["deliveries"]["prospect"]
    assert [a["name"] for a in prospect["attachments"]] == ["laundry-room.png"]
    [mail] = mail_to(address)
    assert mail["Attachments"] == 1

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(API)
        page.get_by_role("button", name="Inbox", exact=True).click()
        page.locator(".row").first.click()  # the newest inquiry: the one just answered
        page.get_by_text(prospect["subject"]).first.wait_for(state="attached")
        page.get_by_text("Deliveries (2)").click()
        page.get_by_text("Attached: laundry-room.png").wait_for()
        if screens:
            page.screenshot(path=screens + "/inquiry-answered-from-details.png", full_page=True)
        browser.close()

"""Gmail push intake against the fake mailbox, in-process: no network, no Pub/Sub."""

import base64
import importlib.util
import json
import shutil
import threading
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.gmail import Gmail
from leadpulse.inbox import KEY, Inbox
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow

ROOT = Path(__file__).resolve().parents[2]
PERSONA = ROOT / "samples/personas/06-terse-phone.eml"  # Maple Flats, "how much is parking"
TOPIC = "projects/leadpulse-local/topics/leadpulse-gmail-events"


class Session:
    """requests.Session stand-in that serves the Gmail client from the fake app."""

    def __init__(self, client):
        self.client = client

    def request(self, method, url, timeout=None, **kwargs):
        response = self.client.request(method, url, **kwargs)
        if response.status_code >= 400:
            error = requests.HTTPError(str(response.status_code))
            error.response = response  # pyright: ignore[reportAttributeAccessIssue]
            raise error
        return response


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    folder = tmp_path / "mailbox"
    (folder / "maple-flats").mkdir(parents=True)
    monkeypatch.setenv("MAILBOX_DIR", str(folder))
    monkeypatch.setenv("SCAN_SECONDS", "3600")  # scan only when the API asks
    spec = importlib.util.spec_from_file_location("fake_gmail_push", ROOT / "scripts/fake_gmail.py")
    assert spec and spec.loader
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    published: list[int] = []
    monkeypatch.setattr(fake, "publish", published.append)
    setattr(fake, "published", published)  # noqa: B010 (keeps the type checker quiet)
    setattr(fake, "folder", folder)  # noqa: B010
    setattr(fake, "client", TestClient(fake.app))  # noqa: B010
    return fake


@pytest.fixture
def workflow(tmp_path, mailbox):
    cfg = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
        gmail_api_base="http://testserver",
    )
    return Workflow(cfg)


def make_inbox(workflow, mailbox, accept=None) -> Inbox:
    gmail = Gmail(workflow.cfg)
    gmail.http = Session(mailbox.client)  # pyright: ignore[reportAttributeAccessIssue]
    return Inbox(gmail, workflow.store, accept or workflow.accept)


def drop(mailbox, name: str, text: bytes | None = None) -> None:
    target = mailbox.folder / "maple-flats" / (name + ".eml")
    if text is None:
        shutil.copy(PERSONA, target)
    else:
        target.write_bytes(text)


def gmail_rows(workflow) -> list[dict]:
    return [r for r in workflow.store.recent(50) if r["input"]["source_id"].startswith("gmail:")]


def test_push_creates_one_inquiry_and_records_the_path(workflow, mailbox):
    inbox = make_inbox(workflow, mailbox)
    inbox.watch(TOPIC)
    drop(mailbox, "m1")
    mailbox.scan(announce=True)
    assert len(mailbox.published) == 1  # the fake announced it on the Gmail topic

    assert inbox.sync("push") == 1
    [row] = gmail_rows(workflow)
    assert row["input"]["source_id"] == "gmail:m1" and row["input"]["property_id"] == "maple-flats"
    assert row["intake"]["via"] == "push" and row["intake"]["received"] <= row["intake"]["noticed"]
    cursor = workflow.store.meta(KEY)
    assert cursor and int(cursor["history_id"]) == mailbox.current() and not cursor["holder"]


def test_duplicate_and_out_of_order_notifications_change_nothing(workflow, mailbox):
    inbox = make_inbox(workflow, mailbox)
    inbox.watch(TOPIC)
    drop(mailbox, "m1")
    drop(mailbox, "m2")
    assert inbox.sync("push") == 2
    inbox.notified("1")  # an old notification arriving late
    assert inbox.sync("push") == 0
    assert inbox.sync("push") == 0  # the same notification again
    assert len(gmail_rows(workflow)) == 2


def test_concurrent_pushes_read_the_mailbox_once(workflow, mailbox):
    started, release = threading.Event(), threading.Event()
    accepted: list[str] = []

    def slow_accept(req, extra=None):
        accepted.append(req.source_id)
        if len(accepted) == 1:
            started.set()
            release.wait(5)
        return workflow.accept(req, extra)

    inbox = make_inbox(workflow, mailbox, slow_accept)
    inbox.watch(TOPIC)
    drop(mailbox, "m1")
    results: list[int] = []
    first = threading.Thread(target=lambda: results.append(inbox.sync("push")))
    first.start()
    assert started.wait(5)
    drop(mailbox, "m2")  # arrives while the first push is still reading
    assert inbox.sync("push") == 0  # lease held: marks the mailbox dirty and returns at once
    release.set()
    first.join(5)
    assert results == [2]  # the holder saw the flag and read the new message too
    assert sorted(accepted) == ["gmail:m1", "gmail:m2"]
    assert not workflow.store.meta(KEY)["dirty"]  # pyright: ignore[reportOptionalSubscript]


def test_an_expired_cursor_falls_back_to_a_resync(workflow, mailbox):
    inbox = make_inbox(workflow, mailbox)
    drop(mailbox, "m1")
    workflow.store.mutate_meta(KEY, lambda _: {"history_id": str(mailbox.FLOOR - 10)})
    assert inbox.sync("poll") == 1  # history.list answered 404
    cursor = workflow.store.meta(KEY)
    assert cursor and cursor["resynced"] and int(cursor["history_id"]) >= mailbox.FLOOR


def test_poll_after_push_creates_no_duplicate(workflow, mailbox):
    inbox = make_inbox(workflow, mailbox)
    inbox.watch(TOPIC)
    drop(mailbox, "m1")
    assert inbox.sync("push") == 1
    label_poll = Gmail(workflow.cfg)
    label_poll.http = Session(mailbox.client)  # pyright: ignore[reportAttributeAccessIssue]
    assert label_poll.sync(workflow.accept) == 1  # accepted again: same id, nothing new
    assert inbox.sync("poll") == 0
    [row] = gmail_rows(workflow)
    assert row["intake"]["via"] == "push"  # the first path to see it keeps the record


def test_our_own_mail_is_ignored(workflow, mailbox):
    inbox = make_inbox(workflow, mailbox)
    inbox.watch(TOPIC)
    own = PERSONA.read_bytes().replace(
        b"From: m.ortiz@example.com", b"From: leadpulse.cu@gmail.com"
    )
    drop(mailbox, "mine", own)
    assert inbox.sync("push") == 0

    class Sent:
        def message(self, message_id):
            return {"labelIds": ["SENT"], "raw": base64.urlsafe_b64encode(b"x").decode()}

    sent = Inbox(Sent(), workflow.store, workflow.accept, address="leadpulse.cu@gmail.com")
    assert sent._ingest("s1", "push") == 0
    assert gmail_rows(workflow) == []


def test_push_endpoint(workflow, mailbox, monkeypatch):
    monkeypatch.setattr(requests, "Session", lambda: Session(mailbox.client))
    drop(mailbox, "m1")
    fast_status = workflow.cfg.model_copy(
        update={"status_interval_seconds": 0.01, "status_grace_seconds": 0}
    )
    with TestClient(create_app(fast_status, workflow)) as client:
        assert client.post("/ops/gmail-watch").status_code == 200
        drop(mailbox, "m2")
        data = base64.b64encode(json.dumps({"emailAddress": "x", "historyId": 9}).encode())
        push = {"message": {"data": data.decode(), "messageId": "1"}, "subscription": "s"}
        assert client.post("/gmail/push", json=push).status_code == 204
        assert client.post("/gmail/push", json={"message": {"data": "bad"}}).status_code == 400
        assert [r["input"]["source_id"] for r in gmail_rows(workflow)] == ["gmail:m2"]
        status = {
            s["id"]: s for g in client.get("/api/status").json()["groups"] for s in g["services"]
        }
        assert status["gmail"]["detail"].startswith("Push active, expires")
        # m1 predates the watch: it is old mail, left to the label poll
        assert client.post("/ops/gmail-sync").json()["accepted"] >= 1
        assert len(gmail_rows(workflow)) == 2


def test_intake_is_stored_with_the_new_inquiry(workflow, mailbox):
    """The intake record is part of the write that creates the inquiry. accept() publishes the
    task, so a record stamped afterwards could reach a reader (or finish) without it."""
    seen = []

    def accept_then_read(req, extra=None):
        row = workflow.accept(req, extra)
        seen.append(workflow.store.get(row["id"]))  # what a fast worker or reader sees now
        return row

    inbox = make_inbox(workflow, mailbox, accept_then_read)
    inbox.watch(TOPIC)
    drop(mailbox, "fast")
    assert inbox.sync("push") == 1
    [row] = seen
    assert row and row["intake"]["via"] == "push" and row["intake"]["noticed"]

    # The same message read again (the poll path) keeps the first record.
    again = workflow.accept_new(
        Inquiry(**row["input"]), {"intake": {"via": "poll", "noticed": 1.0}}
    )[0]
    assert again["intake"]["via"] == "push"

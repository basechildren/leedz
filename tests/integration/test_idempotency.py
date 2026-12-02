"""Retries at every boundary: HTTP intake, email sends and call status callbacks."""

import time

import pytest
from fastapi.testclient import TestClient

from leadpulse import delivery
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow

BODY = {"property_id": "pine-court", "message": "How much is the security deposit?"}


@pytest.fixture
def workflow(tmp_path):
    cfg = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        sqlite_path=tmp_path / "db.sqlite",
    )
    return Workflow(cfg)


def test_idempotency_key_header(workflow):
    with TestClient(create_app(workflow.cfg, workflow)) as client:
        first = client.post("/api/inquiries", json=BODY, headers={"Idempotency-Key": "abc-1"})
        again = client.post("/api/inquiries", json=BODY, headers={"Idempotency-Key": "abc-1"})
        assert first.status_code == again.status_code == 202
        assert first.json()["id"] == again.json()["id"]
        assert first.json()["input"]["source_id"] == "abc-1"

        changed = {**BODY, "message": "Is parking included?"}
        clash = client.post("/api/inquiries", json=changed, headers={"Idempotency-Key": "abc-1"})
        assert clash.status_code == 409

        # The body's source_id is the same key, so header and body may both carry it.
        same = client.post(
            "/api/inquiries",
            json={**BODY, "source_id": "abc-1"},
            headers={"Idempotency-Key": "abc-1"},
        )
        assert same.json()["id"] == first.json()["id"]
        disagree = client.post(
            "/api/inquiries",
            json={**BODY, "source_id": "zzz"},
            headers={"Idempotency-Key": "abc-1"},
        )
        assert disagree.status_code == 400
        assert client.post("/api/inquiries", json=BODY).status_code == 400  # no key at all


def test_email_message_id_is_stable_per_inquiry_and_recipient(workflow, monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send_message(self, msg):
            sent.append(msg["Message-ID"])

    monkeypatch.setattr(delivery.smtplib, "SMTP", FakeSMTP)
    cfg = workflow.cfg.model_copy(update={"delivery_mode": "smtp"})
    first = delivery.send(cfg, "a@example.com", "s", "b", "inq123-prospect")
    second = delivery.send(cfg, "a@example.com", "s", "b", "inq123-prospect")
    assert first == second == sent[0] == sent[1] == "<inq123-prospect@leadpulse.example.test>"
    assert delivery.send(cfg, "m@example.com", "s", "b", "inq123-manager") != first


def test_repeated_call_status_callback_publishes_once(workflow, monkeypatch):
    row = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="call-1", message="Is parking included?")
    )
    workflow.store.mutate(
        row["id"],
        lambda old: {
            **old,
            "state": "CALLING",
            "outbox": "done",
            "call": {"status": "DIALING", "started": time.time()},
        },
    )
    published = []
    monkeypatch.setattr(workflow, "try_dispatch", lambda record, *a: published.append(record["id"]))

    first = workflow.call_ended(row["id"], "completed", "42")
    assert first is not None and first["state"] == "RECEIVED" and first["outbox"] == "pending"
    again = workflow.call_ended(row["id"], "completed", "42")
    late = workflow.call_ended(row["id"], "no-answer")
    assert published == [row["id"]]
    assert again is not None and late is not None
    assert again["call"]["status"] == late["call"]["status"] == "COMPLETED"


def test_gmail_resync_never_duplicates(workflow, tmp_path, monkeypatch):
    import importlib.util
    import shutil
    from pathlib import Path

    from leadpulse.gmail import Gmail

    root = Path(__file__).resolve().parents[2]
    mailbox = tmp_path / "mailbox"
    (mailbox / "pine-court").mkdir(parents=True)
    shutil.copy(root / "samples/personas/06-terse-phone.eml", mailbox / "pine-court/m1.eml")
    monkeypatch.setenv("MAILBOX_DIR", str(mailbox))
    spec = importlib.util.spec_from_file_location("fake_gmail", root / "scripts/fake_gmail.py")
    assert spec and spec.loader
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)

    cfg = workflow.cfg.model_copy(update={"gmail_api_base": "http://testserver"})
    gmail = Gmail(cfg)
    client = TestClient(fake.app)

    class Session:  # the Gmail client's calls, served in-process by the fake mailbox
        def request(self, method, url, timeout=None, **kwargs):
            return client.request(method, url, **kwargs)

    monkeypatch.setattr(gmail, "http", Session())
    accepted: list[str] = []
    assert gmail.sync(lambda req: accepted.append(workflow.accept(req)["id"])) == 1
    assert gmail.sync(lambda req: accepted.append(workflow.accept(req)["id"])) == 0  # label gone

    # A crash between storing the inquiry and removing the label replays the same message id:
    shutil.copy(mailbox / "processed/m1.eml", mailbox / "pine-court/m1.eml")
    assert gmail.sync(lambda req: accepted.append(workflow.accept(req)["id"])) == 1
    assert len(accepted) == 2 and len(set(accepted)) == 1  # one inquiry, accepted twice

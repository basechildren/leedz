"""Outbound email: build the prospect reply and manager summary, then send them.

``DELIVERY_MODE`` selects ``capture`` (record only), ``smtp`` (e.g. Mailpit locally) or ``gmail``.
Gmail mode refuses any recipient other than the two configured test mailboxes.
"""

import base64
import json
import smtplib
from email.message import EmailMessage

from leadpulse.config import Settings
from leadpulse.gmail import Gmail
from leadpulse.models import PROPERTIES


def send(cfg: Settings, recipient: str, subject: str, body: str, identifier: str) -> str:
    if cfg.delivery_mode == "capture":
        return "capture:" + identifier
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["To"] = recipient
    msg["From"] = "leadpulse@example.test"
    msg["Message-ID"] = "<" + identifier + "@leadpulse.example.test>"
    msg.set_content(body)
    if cfg.delivery_mode == "smtp":
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=8) as server:
            server.send_message(msg)
        return msg["Message-ID"]
    if recipient not in {cfg.gmail_test_recipient, cfg.manager_email}:
        raise ValueError("Recipient outside configured test mailboxes")
    del msg["From"]
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return Gmail(cfg).request("POST", "/messages/send", json={"raw": raw})["id"]


def messages(record, result, cfg: Settings):
    name = PROPERTIES[record["input"]["property_id"]]
    supported = [f"{a['quote']} ({a['document']}, p. {a['page']})" for a in result["answers"]]
    unresolved = result["review"]
    reply = "\n".join(
        supported
        + (["Your remaining questions have been referred to the manager."] if unresolved else [])
    )
    summary = "\n".join(
        [
            name,
            record["input"]["message"],
            "Extracted: " + json.dumps(result["fields"]),
            *supported,
            *["Review: " + q for q in unresolved],
        ]
    )
    return {
        "prospect": (record["input"]["reply_to"], f"Your inquiry about {name}", reply),
        "manager": (cfg.manager_email, f"Inquiry summary · {name}", summary),
    }

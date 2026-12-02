"""Test mailbox adapters. The cloud mail recipient is explicitly allowlisted."""

import base64
import json
import smtplib
from email.message import EmailMessage
from email.utils import getaddresses
from urllib.parse import quote, urlencode

from leedz.settings import Settings


class Gmail:
    def __init__(self, cfg: Settings):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        self.http = AuthorizedSession(
            Credentials.from_authorized_user_file(cfg.gmail_credentials_file)
        )
        self.base = "https://gmail.googleapis.com/gmail/v1/users/me"

    def request(self, method, path, **kwargs):
        response = self.http.request(method, self.base + path, timeout=15, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def sync(self, accept):
        from email import policy
        from email.parser import BytesParser

        from leedz.policy import PROPERTIES

        labels = {v["name"]: v["id"] for v in self.request("GET", "/labels").get("labels", [])}
        accepted = 0
        for prop in PROPERTIES:
            label = labels.get("LeadPulse/" + prop)
            if not label:
                continue
            # Consume a bounded first page. Removal after durable acceptance advances the worklist.
            items = self.request(
                "GET",
                "/messages?"
                + urlencode({"labelIds": label, "maxResults": 25, "q": "-in:sent -in:drafts"}),
            )
            for item in items.get("messages", []):
                path = "/messages/" + quote(item["id"], safe="")
                data = self.request("GET", path + "?format=raw")
                msg = BytesParser(policy=policy.default).parsebytes(
                    base64.urlsafe_b64decode(data["raw"])
                )
                req = inquiry_from_email(msg, prop, "gmail:" + item["id"])
                accept(req)  # Idempotent across a crash before removing the label.
                self.request("POST", path + "/modify", json={"removeLabelIds": [label]})
                accepted += 1
        return accepted


def inquiry_from_email(msg, prop, source):
    from leedz.policy import Inquiry

    addresses = getaddresses(msg.get_all("Reply-To") or msg.get_all("From") or [])
    if len(addresses) != 1:
        raise ValueError("Expected exactly one reply address")
    part = msg.get_body(preferencelist=("plain",))
    if part is None:
        raise ValueError("A plain-text body is required")
    return Inquiry(
        property_id=prop,
        source_id=source,
        message=part.get_content().strip(),
        reply_to=addresses[0][1],
    )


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
    from leedz.policy import PROPERTIES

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

"""Gmail API client for the dedicated test inbox.

Used for sending (``DELIVERY_MODE=gmail``) and for intake: ``sync`` accepts messages labelled
``LeadPulse/<property-id>`` and removes the label only after the inquiry is durably stored.
"""

import base64
from urllib.parse import quote, urlencode

from leadpulse.config import Settings
from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import PROPERTIES


class Gmail:
    def __init__(self, cfg: Settings):
        if cfg.gmail_api_base:
            # Local stack: the same calls against a fake mailbox (scripts/fake_gmail.py).
            import requests

            self.http = requests.Session()
            self.base = cfg.gmail_api_base.rstrip("/") + "/gmail/v1/users/me"
            return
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

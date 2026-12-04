"""Gmail API client for the test inbox: sends mail, and imports messages labelled
LeadPulse/<property>. Needs the gmail.modify scope (read, relabel, import) and gmail.send.
"""

import base64
import threading
from urllib.parse import quote, urlencode

from leadpulse.config import Settings
from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import PROPERTIES

_THREAD_LOCAL = threading.local()


def cached_gmail(cfg: Settings) -> Gmail:
    """Thread-local Gmail client so OAuth sessions are reused without cross-thread races."""
    key = (cfg.gmail_api_base, cfg.gmail_credentials_file)
    cache: dict[tuple[str, str], Gmail] = getattr(_THREAD_LOCAL, "clients", {})
    if key not in cache:
        cache[key] = Gmail(cfg)
        _THREAD_LOCAL.clients = cache
    return cache[key]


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

    def label_id(self, prop: str) -> str:
        """Id of the LeadPulse/<property> label, created if it does not exist yet."""
        name = "LeadPulse/" + prop
        for label in self.request("GET", "/labels").get("labels", []):
            if label["name"] == name:
                return label["id"]
        return self.request("POST", "/labels", json={"name": name})["id"]

    def import_raw(self, raw: bytes, label: str) -> str:
        """Add an email to the inbox as if it had arrived, without sending anything.

        messages.import runs the message through normal delivery processing (unlike insert), so
        it lands in INBOX like real mail; neverMarkSpam keeps the synthetic sender out of spam.
        """
        body = {"raw": base64.urlsafe_b64encode(raw).decode(), "labelIds": ["INBOX", label]}
        return self.request("POST", "/messages/import?neverMarkSpam=true", json=body)["id"]

    def profile(self) -> dict:
        """The mailbox address and its current historyId."""
        return self.request("GET", "/profile")

    def history(self, start: str, page: str | None = None) -> dict:
        """One page of INBOX additions since ``start``; HTTP 404 means the cursor expired."""
        query = {"startHistoryId": start, "historyTypes": "messageAdded", "labelId": "INBOX"}
        if page:
            query["pageToken"] = page
        return self.request("GET", "/history?" + urlencode(query))

    def message(self, message_id: str) -> dict:
        """raw, labelIds and internalDate (ms) of one message."""
        return self.request("GET", "/messages/" + quote(message_id, safe="") + "?format=raw")

    def inbox(self, limit: int) -> list[str]:
        """Ids of the newest INBOX messages (for a full resync)."""
        query = {"labelIds": "INBOX", "maxResults": limit, "q": "-in:sent -in:drafts"}
        found = self.request("GET", "/messages?" + urlencode(query)).get("messages", [])
        return [m["id"] for m in found]

    def labels(self) -> dict[str, str]:
        """Label id -> name."""
        return {v["id"]: v["name"] for v in self.request("GET", "/labels").get("labels", [])}

    def watch(self, topic: str) -> dict:
        """Publish INBOX changes to ``topic``; returns historyId and expiration (ms)."""
        return self.request("POST", "/watch", json={"topicName": topic, "labelIds": ["INBOX"]})

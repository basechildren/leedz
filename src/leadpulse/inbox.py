"""Event-driven Gmail intake: users.watch -> Pub/Sub -> POST /gmail/push -> history.list.

A Gmail notification only says "the mailbox changed, historyId is now N". The API keeps one cursor
document per mailbox (the last historyId it fully processed) and reads history.list from there.

- One reader at a time: a push takes a short lease on the cursor document. A push that finds the
  lease held marks the mailbox dirty and returns at once; the holder sees the flag before letting
  go and reads history again. A burst of notifications costs one pass, not one per email.
- The cursor moves only after a page's inquiries are stored, so a crash replays that page. Every
  message becomes an inquiry through the idempotent path (source id ``gmail:<message id>``), so
  replays, duplicate or out-of-order notifications and the 5-minute poll never create a second
  inquiry.
- An expired cursor (history.list answers 404) falls back to a bounded resync of recent INBOX
  messages, then restarts from the mailbox's current historyId.
- Our own mail is skipped: anything labelled SENT or DRAFT, and anything from the mailbox address.
"""

import logging
import re
import time
import uuid
from collections.abc import Callable
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr

import requests

from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import PROPERTIES, Inquiry

log = logging.getLogger("uvicorn.error")

KEY = "gmail-mailbox"
LEASE_SECONDS = 60
MAX_MESSAGES = 500  # per call; the rest waits for the next push or poll
RESYNC_LIMIT = 50

Accept = Callable[[Inquiry], dict]


def route(msg, label_names: list[str]) -> str | None:
    """Which property an email is about: its LeadPulse/<property> label, a +<property> address,
    or the property's name in the subject or body."""
    for name in label_names:
        if name.startswith("LeadPulse/") and name.removeprefix("LeadPulse/") in PROPERTIES:
            return name.removeprefix("LeadPulse/")
    for _, address in getaddresses(msg.get_all("To", []) + msg.get_all("Delivered-To", [])):
        tag = address.partition("@")[0].partition("+")[2].lower()
        if tag in PROPERTIES:
            return tag
    body = msg.get_body(preferencelist=("plain",))
    text = " ".join([msg.get("Subject", ""), body.get_content() if body else ""]).lower()
    for prop, title in PROPERTIES.items():
        if re.search(r"\b" + re.escape(title.lower()) + r"\b", text):
            return prop
    return None


class Inbox:
    def __init__(self, gmail, store, accept: Accept, address: str = ""):
        self.gmail = gmail
        self.store = store
        self.accept = accept
        self._address = address.lower()
        self._labels: dict[str, str] | None = None

    @property
    def address(self) -> str:
        if not self._address:
            self._address = self.gmail.profile()["emailAddress"].lower()
        return self._address

    # --- the cursor document and its lease ---------------------------------------------------

    def _acquire(self) -> str | None:
        token = uuid.uuid4().hex
        got = False

        def change(old):
            nonlocal got
            old = old or {}
            if old.get("lease_until", 0) > time.time():
                got = False
                return {**old, "dirty": True}
            got = True
            until = time.time() + LEASE_SECONDS
            return {**old, "lease_until": until, "holder": token, "dirty": False}

        self.store.mutate_meta(KEY, change)
        return token if got else None

    def _release(self, token: str) -> bool:
        """Let go of the lease; True (and the lease kept) if a push arrived meanwhile."""
        again = False

        def change(old):
            nonlocal again
            if not old or old.get("holder") != token:
                again = False
                return None
            if old.get("dirty"):
                again = True
                return {**old, "dirty": False, "lease_until": time.time() + LEASE_SECONDS}
            again = False
            return {**old, "lease_until": 0, "holder": None}

        self.store.mutate_meta(KEY, change)
        return again

    def _drop(self, token: str) -> None:
        def change(old):
            if not old or old.get("holder") != token:
                return None
            return {**old, "lease_until": 0, "holder": None}

        self.store.mutate_meta(KEY, change)

    def _save(self, token: str, **fields) -> None:
        def change(old):
            if not old or old.get("holder") != token:
                raise RuntimeError("Gmail cursor lease lost")
            if "history_id" in fields and old.get("history_id"):
                fields["history_id"] = str(max(int(old["history_id"]), int(fields["history_id"])))
            return {**old, **fields}

        self.store.mutate_meta(KEY, change)

    # --- reading the mailbox -------------------------------------------------------------------

    def sync(self, via: str) -> int:
        """Read everything new since the cursor; returns how many inquiries were accepted.

        ``via`` is "push" or "poll" and is recorded on each inquiry and on the cursor document.
        Returns 0 at once if another call holds the lease (it will pick up this change).
        """
        token = self._acquire()
        if token is None:
            return 0
        self._labels = None  # labels may have been added since the last call
        accepted = 0
        try:
            while True:
                accepted += self._read(token, via)
                if accepted >= MAX_MESSAGES or not self._release(token):
                    break
        except Exception:
            self._drop(token)
            raise
        if accepted >= MAX_MESSAGES:
            self._drop(token)
        return accepted

    def _read(self, token: str, via: str) -> int:
        start = (self.store.meta(KEY) or {}).get("history_id")
        if not start:
            return self._resync(token, via)
        accepted, page = 0, None
        while True:
            try:
                response = self.gmail.history(start, page)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    log.warning("gmail cursor %s expired; resyncing recent messages", start)
                    return self._resync(token, via)
                raise
            records = response.get("history", [])
            ids = list(
                dict.fromkeys(
                    added["message"]["id"]
                    for record in records
                    for added in record.get("messagesAdded", [])
                )
            )
            for message_id in ids:
                accepted += self._ingest(message_id, via)
            page = response.get("nextPageToken")
            last = response.get("historyId") if not page else records[-1]["id"] if records else None
            if last:
                self._save(token, history_id=str(last), last_read=time.time())
            if not page or accepted >= MAX_MESSAGES:
                return accepted

    def _resync(self, token: str, via: str) -> int:
        # Take the mailbox's historyId first: anything that arrives during the resync is newer
        # and is replayed by the next history read (idempotently).
        current = self.gmail.profile()["historyId"]
        accepted = sum(self._ingest(i, via) for i in self.gmail.inbox(RESYNC_LIMIT))
        self._save(token, history_id=str(current), last_read=time.time(), resynced=time.time())
        return accepted

    def _ingest(self, message_id: str, via: str) -> int:
        noticed = time.time()
        try:
            data = self.gmail.message(message_id)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return 0  # deleted since the notification
            raise
        labels = data.get("labelIds", [])
        if "SENT" in labels or "DRAFT" in labels:
            return 0
        msg = BytesParser(policy=policy.default).parsebytes(_decode(data["raw"]))
        if parseaddr(msg.get("From", ""))[1].lower() == self.address:
            return 0
        names: dict[str, str] = self._labels or self.gmail.labels()
        self._labels = names
        prop = route(msg, [names.get(str(x), str(x)) for x in labels])
        if prop is None:
            log.info("gmail message %s skipped: no property found", message_id)
            return 0
        try:
            req = inquiry_from_email(msg, prop, "gmail:" + message_id)
        except ValueError as exc:
            log.info("gmail message %s skipped: %s", message_id, exc)
            return 0
        row = self.accept(req)
        received = int(data.get("internalDate", 0)) / 1000 or None
        intake = {"via": via, "received": received, "noticed": noticed}

        def mark(old):
            if old is None or old.get("intake"):
                return None  # the first path to see the message keeps the record
            return {**old, "intake": intake}

        self.store.mutate(row["id"], mark)
        return 1

    def watch(self, topic: str) -> dict:
        """Start or renew users.watch; the first call also sets the starting cursor."""
        response = self.gmail.watch(topic)
        expires = int(response["expiration"]) / 1000

        def change(old):
            old = old or {}
            return {
                **old,
                "history_id": old.get("history_id") or str(response["historyId"]),
                "watch_expires": expires,
                "watched": time.time(),
            }

        self.store.mutate_meta(KEY, change)
        return {"history_id": response["historyId"], "expires": expires}

    def notified(self, history_id: str | None) -> None:
        """Record that a push arrived (shown on the Status page)."""

        def change(old):
            return {**(old or {}), "last_push": time.time(), "last_push_history": history_id}

        self.store.mutate_meta(KEY, change)


def _decode(raw: str) -> bytes:
    import base64

    return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))

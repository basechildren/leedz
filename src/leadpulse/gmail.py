"""Gmail API client, ``.eml`` parsing, property routing, and cursor-leased push/poll sync."""

import base64
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from leadpulse.config import Settings, google_http_client
from leadpulse.loadtest import HEADER, RUN_ID
from leadpulse.models import PROPERTIES, Inquiry, Property

log = logging.getLogger("uvicorn.error")

KEY = "gmail-mailbox"
LEASE_SECONDS = 60
MAX_MESSAGES = 500  # per call; the rest waits for the next push or poll
RESYNC_LIMIT = 50

Accept = Callable[[Inquiry, dict], dict]
_THREAD_LOCAL = threading.local()


def inquiry_from_email(msg, prop: Property, source: str) -> Inquiry:
    """Convert an ``email.message.EmailMessage`` into a validated ``Inquiry``."""
    run = (msg.get(HEADER) or "").strip()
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
        load_run=run if RUN_ID.fullmatch(run) else None,
    )


def read_eml(path: Path, prop: Property) -> Inquiry:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    message_id = message.get("Message-ID")
    if not message_id:
        raise ValueError("Email needs a stable Message-ID header")
    return inquiry_from_email(message, prop, f"eml:{message_id}")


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
            self.http: httpx.Client = httpx.Client(timeout=15.0)
            self.base = cfg.gmail_api_base.rstrip("/") + "/gmail/v1/users/me"
            return
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_file(cfg.gmail_credentials_file)
        self.http = google_http_client(creds, timeout=15.0)
        self.base = "https://gmail.googleapis.com/gmail/v1/users/me"

    def request(self, method: str, path: str, **kwargs) -> dict:
        response = self.http.request(method, self.base + path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def sync(self, accept: Callable[[Inquiry], object]) -> int:
        labels = {v["name"]: v["id"] for v in self.request("GET", "/labels").get("labels", [])}
        accepted = 0
        for prop in PROPERTIES:
            label = labels.get("LeadPulse/" + prop)
            if not label:
                continue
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
                req = inquiry_from_email(msg, prop, "gmail:" + item["id"])  # pyright: ignore[reportArgumentType]
                accept(req)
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
        body = {"raw": base64.urlsafe_b64encode(raw).decode(), "labelIds": ["INBOX", label]}
        return self.request("POST", "/messages/import?neverMarkSpam=true", json=body)["id"]

    def profile(self) -> dict:
        return self.request("GET", "/profile")

    def history(self, start: str, page: str | None = None) -> dict:
        query = {"startHistoryId": start, "historyTypes": "messageAdded", "labelId": "INBOX"}
        if page:
            query["pageToken"] = page
        return self.request("GET", "/history?" + urlencode(query))

    def message(self, message_id: str) -> dict:
        return self.request("GET", "/messages/" + quote(message_id, safe="") + "?format=raw")

    def inbox(self, limit: int) -> list[str]:
        query = {"labelIds": "INBOX", "maxResults": limit, "q": "-in:sent -in:drafts"}
        found = self.request("GET", "/messages?" + urlencode(query)).get("messages", [])
        return [m["id"] for m in found]

    def labels(self) -> dict[str, str]:
        return {v["id"]: v["name"] for v in self.request("GET", "/labels").get("labels", [])}

    def watch(self, topic: str) -> dict:
        return self.request("POST", "/watch", json={"topicName": topic, "labelIds": ["INBOX"]})


def route(msg, label_names: list[str]) -> Property | None:
    """Which property an email is about: LeadPulse/<property> label, +<property>, or text."""
    for name in label_names:
        if name.startswith("LeadPulse/") and name.removeprefix("LeadPulse/") in PROPERTIES:
            return name.removeprefix("LeadPulse/")  # pyright: ignore[reportReturnType]
    for _, address in getaddresses(msg.get_all("To", []) + msg.get_all("Delivered-To", [])):
        tag = address.partition("@")[0].partition("+")[2].lower()
        if tag in PROPERTIES:
            return tag  # pyright: ignore[reportReturnType]
    body = msg.get_body(preferencelist=("plain",))
    text = " ".join([msg.get("Subject", ""), body.get_content() if body else ""]).lower()
    for prop, title in PROPERTIES.items():
        if re.search(r"\b" + re.escape(title.lower()) + r"\b", text):
            return prop  # pyright: ignore[reportReturnType]
    return None


class Inbox:
    """Cursor-leased Gmail history reader with push wakeups and bounded resync."""

    def __init__(self, gmail: Any, store: Any, accept: Accept, address: str = ""):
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
            return {
                **old,
                "lease_until": time.time() + LEASE_SECONDS,
                "holder": token,
                "dirty": False,
            }

        self.store.mutate_meta(KEY, change)
        return token if got else None

    def _release(self, token: str) -> bool:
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

    def sync(self, via: str) -> int:
        token = self._acquire()
        if token is None:
            return 0
        self._labels = None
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
            except Exception as exc:
                if _is_not_found(exc):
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
        current = self.gmail.profile()["historyId"]
        accepted = sum(self._ingest(i, via) for i in self.gmail.inbox(RESYNC_LIMIT))
        self._save(token, history_id=str(current), last_read=time.time(), resynced=time.time())
        return accepted

    def _ingest(self, message_id: str, via: str) -> int:
        noticed = time.time()
        try:
            data = self.gmail.message(message_id)
        except Exception as exc:
            if _is_not_found(exc):
                return 0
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
        received = int(data.get("internalDate", 0)) / 1000 or None
        self.accept(req, {"intake": {"via": via, "received": received, "noticed": noticed}})
        return 1

    def watch(self, topic: str) -> dict:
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
        def change(old):
            return {**(old or {}), "last_push": time.time(), "last_push_history": history_id}

        self.store.mutate_meta(KEY, change)


def _is_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    return response is not None and getattr(response, "status_code", None) == 404


def _decode(raw: str) -> bytes:
    return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))

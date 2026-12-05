"""Fake Gmail API mailbox for the local stack: each folder in .leadpulse/mailbox is a label.
Runs as the fake-gmail compose service; fill it with `leadpulse gmail drop`.

Besides labels and messages it emulates push: every new file gets a history id, and once
/watch has been called each one is announced on the Pub/Sub emulator topic as a Gmail-shaped
notification ({emailAddress, historyId}), which the emulator pushes to the API's /gmail/push.
"""

import base64
import json
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

BASE = "/gmail/v1/users/me"
ADDRESS = os.environ.get("MAILBOX_ADDRESS", "leadpulse.cu@gmail.com")

FLOOR = int(time.time())
history: list[tuple[int, str, str]] = []
seen: set[str] = set()
watch: dict = {}
lock = threading.Lock()


def root_dir() -> Path:
    return Path(os.environ.get("MAILBOX_DIR", "/mailbox"))


def reset_state() -> None:
    global FLOOR
    with lock:
        FLOOR = int(time.time())
        history.clear()
        seen.clear()
        watch.clear()


def folders() -> list[Path]:
    root = root_dir()
    root.mkdir(parents=True, exist_ok=True)
    return sorted(p for p in root.iterdir() if p.is_dir() and p.name != "processed")


def find(message_id: str) -> Path:
    for folder in [*folders(), root_dir() / "processed"]:
        path = folder / (message_id + ".eml")
        if path.is_file():
            return path
    raise HTTPException(404, "message not found")


def current() -> int:
    return history[-1][0] if history else FLOOR


def scan(announce: bool) -> None:
    """Give each new file a history id; announce it if a watch is active."""
    with lock:
        new = []
        for folder in folders():
            for path in sorted(folder.glob("*.eml"), key=lambda p: p.stat().st_mtime):
                if path.stem not in seen:
                    seen.add(path.stem)
                    history.append((current() + 1, path.stem, "Label_" + folder.name))
                    new.append(current())
    if announce and new and watch:
        publish(new[-1])


def publish(history_id: int) -> None:
    try:
        from google.cloud import pubsub_v1

        data = json.dumps({"emailAddress": ADDRESS, "historyId": history_id}).encode()
        pubsub_v1.PublisherClient().publish(watch["topicName"], data).result(timeout=5)
    except Exception as exc:
        print("push failed", type(exc).__name__, exc, flush=True)


@asynccontextmanager
async def _lifespan(_app):
    stop = threading.Event()
    interval = float(os.environ.get("SCAN_SECONDS", "0.3"))

    def scanner() -> None:
        scan(announce=False)
        while not stop.wait(interval):
            scan(announce=True)

    thread = threading.Thread(target=scanner, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


app = FastAPI(title="fake-gmail", lifespan=_lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get(BASE + "/profile")
def profile():
    scan(announce=True)
    return {"emailAddress": ADDRESS, "historyId": str(current())}


@app.post(BASE + "/watch")
def start_watch(body: dict):
    watch.update(topicName=body["topicName"])
    scan(announce=False)
    return {"historyId": str(current()), "expiration": str(int((time.time() + 7 * 86400) * 1000))}


@app.get(BASE + "/history")
def list_history(startHistoryId: str, historyTypes: str = "", labelId: str = ""):  # noqa: N803
    start = int(startHistoryId)
    if start < FLOOR:
        raise HTTPException(404, "Requested entity was not found.")
    scan(announce=False)
    records = [
        {"id": str(h), "messagesAdded": [{"message": {"id": m, "labelIds": ["INBOX", label]}}]}
        for h, m, label in history
        if h > start
    ]
    return {"history": records, "historyId": str(current())}


@app.get(BASE + "/labels")
def labels():
    return {"labels": [{"id": "Label_" + f.name, "name": "LeadPulse/" + f.name} for f in folders()]}


@app.post(BASE + "/labels")
def create_label(body: dict):
    prop = body["name"].removeprefix("LeadPulse/")
    (root_dir() / prop).mkdir(parents=True, exist_ok=True)
    return {"id": "Label_" + prop, "name": body["name"]}


@app.post(BASE + "/messages/import")
def import_message(body: dict, neverMarkSpam: bool = False):  # noqa: N803
    label = next((x for x in body.get("labelIds", []) if x.startswith("Label_")), None)
    if label is None:
        raise HTTPException(400, "import needs a LeadPulse label")
    message_id = uuid.uuid4().hex[:16]
    folder = root_dir() / label.removeprefix("Label_")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (message_id + ".eml")).write_bytes(base64.urlsafe_b64decode(body["raw"]))
    return {"id": message_id, "labelIds": body["labelIds"]}


@app.get(BASE + "/messages")
def messages(labelIds: str, maxResults: int = 25, q: str = ""):  # noqa: N803
    root = root_dir()
    if labelIds == "INBOX":
        files = [f for d in folders() for f in d.glob("*.eml")]
        files = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:maxResults]
    else:
        folder = root / labelIds.removeprefix("Label_")
        files = sorted(folder.glob("*.eml"))[:maxResults] if folder.is_dir() else []
    return {"messages": [{"id": f.stem} for f in files], "resultSizeEstimate": len(files)}


@app.get(BASE + "/messages/{message_id}")
def message(message_id: str):
    path = find(message_id)
    raw = base64.urlsafe_b64encode(path.read_bytes()).decode()
    label = [] if path.parent.name == "processed" else ["Label_" + path.parent.name]
    return {
        "id": message_id,
        "raw": raw,
        "labelIds": ["INBOX", *label],
        "internalDate": str(int(path.stat().st_mtime * 1000)),
    }


@app.post(BASE + "/messages/{message_id}/modify")
def modify(message_id: str, body: dict):
    path = find(message_id)
    if "Label_" + path.parent.name in body.get("removeLabelIds", []):
        done = root_dir() / "processed"
        done.mkdir(exist_ok=True)
        path.rename(done / path.name)
    return {"id": message_id}

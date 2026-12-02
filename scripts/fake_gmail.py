"""A fake Gmail API mailbox for the local stack, so the Gmail intake code runs without an account.

Usage: runs as the `fake-gmail` service in docker-compose.yaml; drop mail with
`make gmail-drop` (or copy an .eml into .leadpulse/mailbox/<property-id>/).

It serves the subset of the Gmail API that leadpulse.gmail.Gmail.sync calls: list labels, list
messages by label, fetch a raw message, and remove a label. Each folder under the mailbox is one
label named LeadPulse/<property-id>; removing the label moves the file to processed/.
"""

import base64
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException

ROOT = Path(os.environ.get("MAILBOX_DIR", "/mailbox"))
BASE = "/gmail/v1/users/me"
app = FastAPI(title="fake-gmail")


def folders() -> list[Path]:
    ROOT.mkdir(parents=True, exist_ok=True)
    return sorted(p for p in ROOT.iterdir() if p.is_dir() and p.name != "processed")


def find(message_id: str) -> Path:
    for folder in folders():
        path = folder / (message_id + ".eml")
        if path.is_file():
            return path
    raise HTTPException(404, "message not found")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get(BASE + "/labels")
def labels():
    return {"labels": [{"id": "Label_" + f.name, "name": "LeadPulse/" + f.name} for f in folders()]}


@app.get(BASE + "/messages")
def messages(labelIds: str, maxResults: int = 25, q: str = ""):  # noqa: N803 (Gmail's names)
    folder = ROOT / labelIds.removeprefix("Label_")
    files = sorted(folder.glob("*.eml"))[:maxResults] if folder.is_dir() else []
    return {"messages": [{"id": f.stem} for f in files], "resultSizeEstimate": len(files)}


@app.get(BASE + "/messages/{message_id}")
def message(message_id: str):
    raw = base64.urlsafe_b64encode(find(message_id).read_bytes()).decode()
    return {"id": message_id, "raw": raw}


@app.post(BASE + "/messages/{message_id}/modify")
def modify(message_id: str, body: dict):
    path = find(message_id)
    if "Label_" + path.parent.name in body.get("removeLabelIds", []):
        done = ROOT / "processed"
        done.mkdir(exist_ok=True)
        path.rename(done / path.name)
    return {"id": message_id}

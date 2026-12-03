"""The manager marks a requested callback as done: who, when and an optional note.

Recording it twice changes nothing. Once nothing else waits for the manager, an ESCALATED
inquiry becomes ANSWERED. No email is sent.
"""

import time
from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from leadpulse.delivery import open_items
from leadpulse.models import TERMINAL
from leadpulse.storage import Store

CALLBACK_REVIEW = "Callback requested."
NO_ANSWER_NEEDED = {"instruction", "tenant_privacy"}
# Set by Identity-Aware Proxy in front of the console, as "accounts.google.com:<email>".
IAP_USER = "X-Goog-Authenticated-User-Email"


class CalledBack(BaseModel):
    by: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=500)


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def settled(record: dict) -> bool:
    """Every question that needs the manager's answer has one."""
    done = {r["question"] for r in (record["result"].get("resolved") or [])}
    return all(
        o["question"] in done for o in open_items(record) if o.get("kind") not in NO_ANSWER_NEEDED
    )


def mark_called_back(store: Store, key: str, by: str, note: str) -> dict:
    def change(old):
        if not old:
            raise NotFound(key)
        result = old.get("result")
        if old["state"] not in TERMINAL or not result:
            raise Conflict("The inquiry is still being processed")
        wanted = result.get("callback")
        if not wanted:
            raise Conflict("The prospect did not ask to be called")
        if wanted.get("done"):
            return None  # already recorded: keep the first who and when
        done = {"by": by.strip() or "manager", "at": time.time(), "note": note.strip()}
        fixed = {
            **result,
            "callback": {**wanted, "done": done},
            "review": [q for q in result.get("review") or [] if q != CALLBACK_REVIEW],
        }
        new = {**old, "result": fixed}
        if old["state"] == "ESCALATED" and settled(new):
            new["state"] = "ANSWERED"
        return new

    record = store.mutate(key, change)
    assert record is not None
    return record


def register_callback_routes(app: FastAPI, store: Callable[[], Store]) -> None:
    @app.post("/api/inquiries/{key}/called-back")
    def called_back(key: str, req: CalledBack, request: Request):
        """Record that the manager called the prospect back. Sends no email."""
        who = request.headers.get(IAP_USER, "").split(":")[-1] or req.by
        try:
            return mark_called_back(store(), key, who, req.note)
        except NotFound as exc:
            raise HTTPException(404, "Inquiry not found") from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

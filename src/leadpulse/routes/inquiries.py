"""Inquiry intake, follow-ups, callbacks, samples, and Talk to an agent routes."""

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request, WebSocket

from leadpulse import live, loadtest
from leadpulse.email_intake import read_eml
from leadpulse.models import (
    CalledBack,
    Conflict,
    FollowUpRequest,
    Inquiry,
    InquiryRequest,
    NotFound,
)
from leadpulse.routes import AppContext

IAP_USER = "X-Goog-Authenticated-User-Email"


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()
    cfg = ctx.cfg

    def samples() -> list[dict]:
        folder = Path(cfg.samples_dir) if cfg.samples_dir else None
        if not folder or not (folder / "expected.json").is_file():
            return []
        return json.loads((folder / "expected.json").read_text())["personas"]

    @api.get("/api/samples")
    def list_samples():
        return [
            {
                "file": s["file"],
                "persona": s["persona"],
                "property": s["property"],
                "reply_to": s["reply_to"],
                "message": read_eml(Path(cfg.samples_dir) / s["file"], s["property"]).message,
            }
            for s in samples()
        ]

    @api.post("/api/samples/{name}", status_code=202)
    def submit_sample(name: str, background: BackgroundTasks):
        sample = next((s for s in samples() if s["file"] == name), None)
        if sample is None:
            raise HTTPException(404, "Unknown sample")
        inquiry = read_eml(Path(cfg.samples_dir) / name, sample["property"])
        try:
            return ctx.accept_inquiry(inquiry, background)
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/inquiries", status_code=202)
    def submit(
        req: InquiryRequest,
        background: BackgroundTasks,
        idempotency_key: str | None = Header(default=None, max_length=200),
    ):
        key = (idempotency_key or "").strip()
        if key and req.source_id and key != req.source_id:
            raise HTTPException(400, "Idempotency-Key and source_id disagree")
        key = key or req.source_id
        if not key:
            raise HTTPException(400, "Send an Idempotency-Key header or a source_id")
        try:
            return ctx.accept_inquiry(Inquiry(**{**req.model_dump(), "source_id": key}), background)
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/api/inquiries")
    def recent(limit: int = Query(50, ge=1, le=200), hide_load: bool = False):
        store = ctx.svc().store
        if not hide_load:
            return store.recent(limit)
        # Try the small window first; widen only if load-test entries displaced real inquiries.
        rows = store.recent(limit)
        visible = [r for r in rows if not r["input"].get("load_run")]
        if len(visible) >= limit or len(rows) < limit:
            return visible[:limit]
        wider = store.recent(min(limit + loadtest.MAX_RUN, 400))
        return [r for r in wider if not r["input"].get("load_run")][:limit]

    @api.get("/api/inquiries/{key}")
    def detail(key: str):
        row = ctx.svc().store.get(key)
        if not row:
            raise HTTPException(404, "Inquiry not found")
        return row

    @api.post("/api/inquiries/{key}/follow-up")
    def send_follow_up(key: str, req: FollowUpRequest):
        """Email the prospect the manager's answers to the inquiry's open questions."""
        try:
            return ctx.svc().follow_up(key, req.follow_up_id, [a.model_dump() for a in req.answers])
        except NotFound as exc:
            raise HTTPException(404, "Inquiry not found") from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.post("/api/inquiries/{key}/called-back")
    def called_back(key: str, req: CalledBack, request: Request):
        """Record that the manager called the prospect back. Sends no email."""
        who = request.headers.get(IAP_USER, "").split(":")[-1] or req.by
        try:
            return ctx.svc().mark_called_back(key, who, req.note)
        except NotFound as exc:
            raise HTTPException(404, "Inquiry not found") from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.websocket("/api/inquiries/{key}/talk")
    async def talk(ws: WebSocket, key: str):
        """Stream browser audio to Gemini Live while the inquiry is waiting in CALLING."""
        await ws.accept()
        claimed = False

        def answer(old):
            nonlocal claimed
            claimed = False
            call = (old or {}).get("call") or {}
            if not old or old["state"] != "CALLING" or not call or call.get("answered"):
                return None
            if call.get("ended") or not old.get("result"):
                return None
            claimed = True
            return {**old, "call": {**call, "answered": True, "status": "IN_PROGRESS"}}

        if cfg.voice_mode == "browser":
            await asyncio.to_thread(ctx.svc().store.mutate, key, answer)
        if not claimed:
            return await ws.close(code=1008)
        await live.Call(cfg, ctx.svc(), key, live.BrowserTransport(ws)).run()

    @api.post("/api/inquiries/{key}/decline")
    def decline(key: str):
        """The prospect declined the voice session: send the email reply now."""
        row = ctx.svc().call_ended(key, "declined", unanswered_only=True)
        if row is None:
            raise HTTPException(404, "No session waiting for this inquiry")
        return {"state": row["state"], "call": row["call"]["status"]}

    return api

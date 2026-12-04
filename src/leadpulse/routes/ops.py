"""Configuration, service status, Cloud Scheduler ops, and Gmail push intake routes."""

import base64
import json
import logging
import os

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from leadpulse import loadtest, scaling
from leadpulse.gmail import cached_gmail
from leadpulse.models import EXAMPLE, PROPERTIES
from leadpulse.routes import AppContext

log = logging.getLogger("uvicorn.error")


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()
    cfg = ctx.cfg

    @api.get("/api/config")
    def config():
        return {
            "properties": PROPERTIES,
            "profile": cfg.profile,
            "model": cfg.llm_backend,
            "example": EXAMPLE,
            "emulators": bool(os.environ.get("FIRESTORE_EMULATOR_HOST")),
            "gmail": ctx.gmail_configured,
            "load": {"max": loadtest.MAX_RUN, "questions": loadtest.QUESTIONS},
            "voice": cfg.voice_mode,
        }

    @api.get("/api/status")
    def status_page():
        """Status page data: overall state, per-service history and uptime, recent incidents."""
        ctx.monitor.refresh_if_stale()
        return ctx.monitor.snapshot(emulated=bool(os.environ.get("FIRESTORE_EMULATOR_HOST")))

    @api.post("/ops/sweep")
    def sweep():
        processed = ctx.svc().sweep()
        try:
            restored = scaling.restore_if_stale(cfg, ctx.svc().store)
            if restored:
                log.warning("restored the worker tier after a stale load-test pin: %s", restored)
        except Exception:
            log.exception("could not restore a stale worker pin")
        ctx.svc().store.beat("sweep")
        return {"processed": processed}

    @api.post("/gmail/push", status_code=204)
    def gmail_push(body: dict):
        """Pub/Sub push of a Gmail notification ({emailAddress, historyId})."""
        try:
            data = json.loads(base64.b64decode(body["message"]["data"]))
            history_id = str(data["historyId"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Not a Gmail notification") from exc
        reader = ctx.inbox()
        try:
            reader.notified(history_id)
            accepted = reader.sync("push")
        except Exception as exc:
            log.warning("gmail push failed history=%s error=%s", history_id, type(exc).__name__)
            raise HTTPException(503, "Gmail read failed; Pub/Sub will retry") from exc
        log.info("gmail push history=%s accepted=%d", history_id, accepted)
        return Response(status_code=204)

    @api.post("/ops/gmail-sync")
    def gmail_sync():
        """Safety net for missed pushes: read history since cursor, then labeled mail."""
        reader = ctx.inbox()
        from_history = reader.sync("poll")
        from_labels = cached_gmail(cfg).sync(ctx.intake_email)
        return {"accepted": from_history + from_labels}

    @api.post("/ops/gmail-watch")
    def gmail_watch():
        """Start or renew users.watch (daily; a watch lasts 7 days)."""
        return ctx.inbox().watch(f"projects/{cfg.google_cloud_project}/topics/{cfg.gmail_topic}")

    return api

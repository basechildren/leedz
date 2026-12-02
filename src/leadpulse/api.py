"""HTTP entry point (``uvicorn leadpulse.api:app``).

``ROLE=api`` serves the console, ``/api/*`` and the scheduler hooks under ``/ops``; in the local
profile it also runs worker threads in-process. ``ROLE=worker`` exposes only ``POST /tasks``, the
Pub/Sub push endpoint.
"""

import base64
import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qsl

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__, voice
from leadpulse.answering import analyze
from leadpulse.config import Settings, get_settings
from leadpulse.gmail import Gmail
from leadpulse.models import EXAMPLE, PROPERTIES, Inquiry, Property
from leadpulse.workflow import Busy, Conflict, Workflow

log = logging.getLogger("uvicorn.error")


def create_app(settings: Settings | None = None, workflow: Workflow | None = None) -> FastAPI:
    cfg = settings or get_settings()
    services = [] if workflow is None else [workflow]
    init_lock = threading.Lock()

    def svc() -> Workflow:
        with init_lock:
            if not services:
                services.append(Workflow(cfg))
            return services[0]

    @asynccontextmanager
    async def lifespan(app):
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                try:
                    rows = svc().store.pending(25)
                    for row in rows:
                        if stop.is_set():
                            break
                        try:
                            svc().process(row["id"])
                        except Busy:
                            continue
                except Exception:
                    log.exception("local worker cycle failed")
                stop.wait(cfg.local_poll_seconds)

        def warm():
            # Load both handbook indexes before Twilio's first webhook needs one.
            for prop in get_args(Property):
                try:
                    svc().book.index(prop)
                except Exception:
                    log.exception("handbook warm-up failed property=%s", prop)

        threads = []
        if cfg.role == "voice":
            threading.Thread(target=warm, daemon=True).start()
        if cfg.profile == "local" and cfg.role == "api":
            for _ in range(cfg.worker_threads):
                t = threading.Thread(target=loop, daemon=True)
                t.start()
                threads.append(t)
        yield
        stop.set()
        for t in threads:
            t.join(timeout=10)

    app = FastAPI(title="LeadPulse", version=__version__, lifespan=lifespan)

    @app.get("/health")
    def health_check():
        return {"status": "ok", "version": __version__, "git_sha": cfg.git_sha}

    if cfg.role == "voice":
        xml = "application/xml"

        async def twilio(request: Request) -> dict[str, str]:
            params = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
            path = request.url.path + ("?" + request.url.query if request.url.query else "")
            if not voice.verify(cfg, path, params, request.headers.get("X-Twilio-Signature", "")):
                raise HTTPException(403, "Invalid Twilio signature")
            return params

        def calling(key: str):
            row = svc().store.get(key)
            return row if row and row.get("call") and row.get("result") else None

        @app.post("/voice/answer")
        async def answer(request: Request, id: str):
            await twilio(request)
            row = calling(id)
            if row is None:
                return Response(voice.unknown_call(), media_type=xml)

            def picked_up(old):
                return {**old, "call": {**old["call"], "answered": True}} if old else None

            svc().store.mutate(id, picked_up)
            return Response(voice.answer_call(cfg, row), media_type=xml)

        @app.post("/voice/turn")
        async def turn(request: Request, id: str):
            params = await twilio(request)
            row = calling(id)
            if row is None:
                return Response(voice.unknown_call(), media_type=xml)
            speech = params.get("SpeechResult", "").strip()
            if voice.is_done(speech):
                return Response(voice.turn_response(cfg, id, None, 0), media_type=xml)
            asked = Inquiry(
                property_id=row["input"]["property_id"],
                source_id="call:" + id,
                message=speech,
            )
            analysis = analyze(asked, cfg, svc().book)

            def heard(old):
                return {**old, "call": voice.record_turn(old["call"], speech, analysis)}

            updated = svc().store.mutate(id, heard) or row
            turns = len(updated["call"]["turns"])
            return Response(voice.turn_response(cfg, id, analysis, turns), media_type=xml)

        @app.post("/voice/status", status_code=204)
        async def status(request: Request, id: str):
            params = await twilio(request)
            state = params.get("CallStatus", "")
            if state in voice.FINAL_STATUSES:
                svc().call_ended(id, state, params.get("CallDuration", ""))
            return Response(status_code=204)

        return app

    if cfg.role == "worker":

        @app.post("/tasks", status_code=204)
        def push(body: dict):
            try:
                data = json.loads(base64.b64decode(body["message"]["data"], validate=True))
                key = data["id"]
                if data.get("v") != 1 or not isinstance(key, str) or len(key) != 32:
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(400, "Invalid task envelope") from exc
            try:
                svc().process(key)
            except Busy as exc:
                raise HTTPException(503, str(exc)) from exc
            return Response(status_code=204)

        return app

    @app.get("/api/config")
    def config():
        return {
            "properties": PROPERTIES,
            "profile": cfg.profile,
            "delivery": cfg.delivery_mode,
            "model": cfg.llm_backend,
            "example": EXAMPLE,
        }

    @app.post("/api/inquiries", status_code=202)
    def submit(req: Inquiry, background: BackgroundTasks):
        try:
            row = svc().accept(req)
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if cfg.profile == "gcp":
            background.add_task(svc().try_dispatch, row)
        return row

    @app.get("/api/inquiries")
    def recent(limit: int = Query(50, ge=1, le=200)):
        return svc().store.recent(limit)

    @app.get("/api/inquiries/{key}")
    def detail(key: str):
        row = svc().store.get(key)
        if not row:
            raise HTTPException(404, "Inquiry not found")
        return row

    @app.get("/api/handbooks/{property_id}")
    def handbook(property_id: Property):
        return Response(svc().book.pdf(property_id), media_type="application/pdf")

    @app.post("/ops/sweep")
    def sweep():
        return {"processed": svc().sweep()}

    @app.post("/ops/gmail-sync")
    def gmail_sync():
        if not cfg.gmail_credentials_file:
            raise HTTPException(409, "Configure the dedicated Gmail test inbox first")
        return {"accepted": Gmail(cfg).sync(lambda req: svc().try_dispatch(svc().accept(req)))}

    static = Path(__file__).parent / "static"
    dev = Path(__file__).resolve().parents[2] / "console/dist"
    if static.is_dir() or dev.is_dir():
        app.mount(
            "/",
            StaticFiles(directory=static if static.is_dir() else dev, html=True),
            name="console",
        )
    return app


app = create_app()

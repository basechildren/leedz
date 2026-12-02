"""HTTP entry point (``uvicorn leadpulse.api:app``).

``ROLE=api`` serves the console, ``/api/*`` and the scheduler hooks under ``/ops``; in the local
profile it also runs worker threads in-process. ``ROLE=worker`` exposes only ``POST /tasks``, the
Pub/Sub push endpoint.
"""

import base64
import hmac
import json
import logging
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qsl

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__, live, voice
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

        def unanswered():
            # A simulated phone rings for voice_ring_seconds, then counts as no-answer.
            while not stop.wait(2):
                try:
                    cutoff = time.time() - cfg.voice_ring_seconds
                    for row in svc().store.recent(100):
                        call = row.get("call") or {}
                        if (
                            row["state"] == "CALLING"
                            and not call.get("answered")
                            and call.get("started", time.time()) < cutoff
                        ):
                            svc().call_ended(row["id"], "no-answer")
                except Exception:
                    log.exception("simulated ring timeout failed")

        if cfg.role == "voice":
            threading.Thread(target=warm, daemon=True).start()
            if cfg.voice_mode == "simulated":
                threading.Thread(target=unanswered, daemon=True).start()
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

        def pick_up(key: str) -> voice.Script:
            row = calling(key)
            if row is None:
                return voice.unknown_call()

            def picked_up(old):
                return {**old, "call": {**old["call"], "answered": True}} if old else None

            svc().store.mutate(key, picked_up)
            return voice.answer_call(row)

        def hear(key: str, speech: str) -> voice.Script:
            row = calling(key)
            if row is None:
                return voice.unknown_call()
            speech = speech.strip()
            if voice.is_done(speech):
                return voice.turn_response(None, 0)
            asked = Inquiry(
                property_id=row["input"]["property_id"], source_id="call:" + key, message=speech
            )
            analysis = analyze(asked, cfg, svc().book)

            def heard(old):
                return {**old, "call": voice.record_turn(old["call"], speech, analysis)}

            updated = svc().store.mutate(key, heard) or row
            return voice.turn_response(analysis, len(updated["call"]["turns"]))

        @app.post("/voice/answer")
        async def answer(request: Request, id: str):
            await twilio(request)
            if cfg.voice_engine == "live":
                if calling(id) is None:
                    return Response(voice.twiml(cfg, id, voice.unknown_call()), media_type=xml)
                token = secrets.token_urlsafe(24)

                def issue(old):
                    return {**old, "call": {**old["call"], "stream_token": token}} if old else None

                svc().store.mutate(id, issue)
                return Response(voice.stream_twiml(cfg, id, token), media_type=xml)
            return Response(voice.twiml(cfg, id, pick_up(id)), media_type=xml)

        @app.websocket("/voice/stream")
        async def twilio_stream(ws: WebSocket):
            # Only the TwiML from a signed /voice/answer knows this call's one-time token.
            await ws.accept()
            started = await live.twilio_start(ws)
            if started is None:
                return await ws.close()
            sid, params = started
            key = str(params.get("id", ""))
            row = calling(key)
            expected = (row or {}).get("call", {}).get("stream_token", "")
            if not expected or not hmac.compare_digest(expected, str(params.get("token", ""))):
                return await ws.close(code=1008)

            def spent(old):
                if not old:
                    return None
                call = {k: v for k, v in old["call"].items() if k != "stream_token"}
                return {**old, "call": call}

            svc().store.mutate(key, spent)
            await live.Call(cfg, svc(), key, live.TwilioTransport(ws, sid)).run()

        @app.post("/voice/turn")
        async def turn(request: Request, id: str):
            params = await twilio(request)
            script = hear(id, params.get("SpeechResult", ""))
            return Response(voice.twiml(cfg, id, script), media_type=xml)

        @app.post("/voice/status", status_code=204)
        async def status(request: Request, id: str):
            params = await twilio(request)
            state = params.get("CallStatus", "")
            if state in voice.FINAL_STATUSES:
                svc().call_ended(id, state, params.get("CallDuration", ""))
            return Response(status_code=204)

        if cfg.voice_mode == "simulated":
            # Credit-free local phone: the same conversation, driven from a browser page.

            @app.get("/sim/calls")
            def ringing():
                return [
                    {
                        "id": r["id"],
                        "phone": r["call"].get("phone"),
                        "property": PROPERTIES[r["input"]["property_id"]],
                        "message": r["input"]["message"],
                        "status": r["call"]["status"],
                        "answered": bool(r["call"].get("answered")),
                        "started": r["call"].get("started"),
                        "engine": cfg.voice_engine,
                    }
                    for r in svc().store.recent(100)
                    if r["state"] == "CALLING" and r.get("call")
                ]

            @app.websocket("/sim/stream/{key}")
            async def sim_stream(ws: WebSocket, key: str):
                await ws.accept()
                if calling(key) is None:
                    return await ws.close(code=1008)
                await live.Call(cfg, svc(), key, live.BrowserTransport(ws)).run()

            @app.post("/sim/calls/{key}/answer")
            def sim_answer(key: str):
                return pick_up(key).json()

            @app.post("/sim/calls/{key}/turn")
            def sim_turn(key: str, body: dict):
                return hear(key, str(body.get("speech", ""))).json()

            @app.post("/sim/calls/{key}/end")
            def sim_end(key: str, body: dict):
                state = str(body.get("status", "completed"))
                if state not in voice.FINAL_STATUSES:
                    raise HTTPException(422, "Unknown call status")
                row = svc().call_ended(key, state)
                if row is None:
                    raise HTTPException(404, "Call not found")
                return {"state": row["state"], "call": row["call"]["status"]}

            app.mount(
                "/",
                StaticFiles(directory=Path(__file__).parent / "phone", html=True),
                name="phone",
            )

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

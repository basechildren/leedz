"""HTTP entry point (``uvicorn leadpulse.api:app``).

``ROLE=api`` serves the console, ``/api/*`` and the scheduler hooks under ``/ops``; in the local
profile it also runs worker threads in-process. ``ROLE=worker`` exposes only ``POST /tasks``, the
Pub/Sub push endpoint.
"""

import base64
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qsl
from urllib.request import urlopen

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__, voice
from leadpulse.answering import analyze
from leadpulse.config import Settings, get_settings
from leadpulse.email_intake import inquiry_from_email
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
            "emulators": bool(os.environ.get("FIRESTORE_EMULATOR_HOST")),
            "cache": cfg.cache_mode,
            "git_sha": cfg.git_sha,
        }

    def probe(name: str, url: str) -> dict:
        started = time.perf_counter()
        try:
            if url.startswith("redis://"):
                from redis import Redis

                Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1).ping()
            else:
                with urlopen(url, timeout=2) as response:
                    response.read(256)
            ok, detail = True, "ok"
        except Exception as exc:
            ok, detail = False, type(exc).__name__
        ms = round((time.perf_counter() - started) * 1000, 1)
        return {"name": name, "ok": ok, "detail": detail, "ms": ms}

    @app.get("/api/system")
    def system():
        """Health of the services this deployment depends on (configured by SYSTEM_CHECKS)."""
        checks = [tuple(item.split("=", 1)) for item in cfg.system_checks.split(",") if "=" in item]
        if cfg.cache_mode == "redis":
            checks.append(("redis", cfg.redis_url))
        with ThreadPoolExecutor(max(1, len(checks))) as pool:
            return list(pool.map(lambda c: probe(*c), checks))

    def samples() -> list[dict]:
        folder = Path(cfg.samples_dir) if cfg.samples_dir else None
        if not folder or not (folder / "expected.json").is_file():
            return []
        return json.loads((folder / "expected.json").read_text())["personas"]

    @app.get("/api/samples")
    def list_samples():
        return [
            {"file": s["file"], "persona": s["persona"], "property": s["property"]}
            for s in samples()
        ]

    @app.post("/api/samples/{name}", status_code=202)
    def submit_sample(name: str, background: BackgroundTasks):
        sample = next((s for s in samples() if s["file"] == name), None)
        if sample is None:
            raise HTTPException(404, "Unknown sample")
        raw = (Path(cfg.samples_dir) / sample["file"]).read_bytes()
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        req = inquiry_from_email(msg, sample["property"], "eml:" + str(msg["Message-ID"]))
        return submit(req, background)

    @app.post("/api/inquiries", status_code=202)
    def submit(req: Inquiry, background: BackgroundTasks):
        try:
            row, created = svc().accept_new(req)
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        # Only the request that created the inquiry publishes it; a duplicate whose original
        # publish was lost is picked up by the sweep instead of adding more Pub/Sub messages.
        if cfg.profile == "gcp" and created:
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
        if not (cfg.gmail_credentials_file or cfg.gmail_api_base):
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

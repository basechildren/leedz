"""HTTP entry point. ROLE=api serves the console, /api and /ops; ROLE=worker only /tasks."""

import base64
import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import get_args

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__
from leadpulse import status as service_status
from leadpulse.config import Settings, get_settings
from leadpulse.models import Busy, Property
from leadpulse.routes import AppContext, inquiries, loadtest, ops, properties
from leadpulse.workflow import Workflow

log = logging.getLogger("uvicorn.error")


def create_app(settings: Settings | None = None, workflow: Workflow | None = None) -> FastAPI:
    cfg = settings or get_settings()
    ctx = AppContext(cfg, workflow)

    @asynccontextmanager
    async def lifespan(_app):
        # Local profile polls SQLite in-process; cloud worker posts its config once at boot.
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                try:
                    for row in ctx.svc().store.pending(25):
                        if stop.is_set():
                            break
                        try:
                            ctx.svc().process(row["id"])
                        except Busy:
                            continue
                    if cfg.voice_mode == "browser":
                        ctx.svc().expire_calls()
                except Exception:
                    log.exception("local worker cycle failed")
                stop.wait(cfg.local_poll_seconds)

        def warm():
            for prop in get_args(Property):
                try:
                    ctx.svc().book.index(prop)
                except Exception:
                    log.exception("handbook warm-up failed property=%s", prop)

        threads = []
        if cfg.role == "api" and cfg.voice_mode == "browser":
            threading.Thread(target=warm, daemon=True).start()
        if cfg.profile == "local" and cfg.role == "api":
            for _ in range(cfg.worker_threads):
                t = threading.Thread(target=loop, daemon=True)
                t.start()
                threads.append(t)
        if cfg.role == "worker":

            def report():
                try:
                    worker_cfg = service_status.worker_settings(cfg)
                    ctx.svc().store.mutate_meta(service_status.WORKER_CONFIG, lambda _: worker_cfg)
                except Exception:
                    log.exception("could not record the worker settings")

            threading.Thread(target=report, daemon=True).start()
        yield
        stop.set()
        for t in threads:
            t.join(timeout=10)

    app = FastAPI(title="LeadPulse", version=__version__, lifespan=lifespan)

    # --- Health & worker push endpoint ---------------------------------------------------------

    @app.get("/health")
    def health_check():
        return {"status": "ok", "version": __version__, "git_sha": cfg.git_sha}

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
                ctx.svc().process(key)
            except Busy as exc:
                raise HTTPException(503, str(exc)) from exc
            return Response(status_code=204)

        return app

    # --- API routers & built console UI --------------------------------------------------------

    app.include_router(ops.router(ctx))
    app.include_router(inquiries.router(ctx))
    app.include_router(properties.router(ctx))
    app.include_router(loadtest.router(ctx))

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

"""HTTP entry point. ROLE=api serves the console, /api and /ops; ROLE=worker only the Pub/Sub push
endpoint; ROLE=voice the call webhooks.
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

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__
from leadpulse import status as service_status
from leadpulse.config import Settings, get_settings
from leadpulse.email_intake import read_eml
from leadpulse.gmail import Gmail
from leadpulse.models import EXAMPLE, PROPERTIES, Inquiry, InquiryRequest, Property
from leadpulse.workflow import Busy, Conflict, Workflow

log = logging.getLogger("uvicorn.error")


def create_app(settings: Settings | None = None, workflow: Workflow | None = None) -> FastAPI:
    cfg = settings or get_settings()

    checks: list[tuple[str, str]] = []
    for item in cfg.system_checks.split(","):
        if "=" in item:
            name, url = item.split("=", 1)
            checks.append((name.strip(), url.strip()))
    if cfg.cache_mode == "redis":
        checks.append(("redis", cfg.redis_url))
    monitor = service_status.Monitor(checks, interval=cfg.status_interval_seconds)
    init_lock = threading.Lock()

    def svc() -> Workflow:
        nonlocal workflow
        with init_lock:
            if workflow is None:
                workflow = Workflow(cfg)
            return workflow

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
            # Warm the property indexes before the first call.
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
        if cfg.role == "api" and checks:
            monitor.start()
        yield
        monitor.stop()
        stop.set()
        for t in threads:
            t.join(timeout=10)

    app = FastAPI(title="LeadPulse", version=__version__, lifespan=lifespan)

    @app.get("/health")
    def health_check():
        return {"status": "ok", "version": __version__, "git_sha": cfg.git_sha}

    if cfg.role == "voice":
        from leadpulse.voice_routes import register_voice_routes

        register_voice_routes(app, cfg, svc)
        return app

    if cfg.role == "worker":
        # Pub/Sub retries non-2xx responses. An active lease must remain retryable.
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

    @app.get("/api/system")
    def system():
        """Live health of the services this deployment depends on (configured by SYSTEM_CHECKS)."""

        def one(check: tuple[str, str]) -> dict:
            ok, ms, detail = service_status.probe(check[1])
            return {"name": check[0], "ok": ok, "detail": detail, "ms": ms}

        with ThreadPoolExecutor(max(1, len(checks))) as pool:
            return list(pool.map(one, checks))

    @app.get("/api/status")
    def status_page():
        """Status page data: overall state, per-service history and uptime, recent incidents."""
        return monitor.snapshot(emulated=bool(os.environ.get("FIRESTORE_EMULATOR_HOST")))

    def samples() -> list[dict]:
        folder = Path(cfg.samples_dir) if cfg.samples_dir else None
        if not folder or not (folder / "expected.json").is_file():
            return []
        return json.loads((folder / "expected.json").read_text())["personas"]

    @app.get("/api/samples")
    def list_samples():
        return [
            {
                "file": s["file"],
                "persona": s["persona"],
                "property": s["property"],
                "reply_to": s["reply_to"],
                "message": sample_message(s["file"]),
            }
            for s in samples()
        ]

    def sample_message(file: str) -> str:
        raw = (Path(cfg.samples_dir) / file).read_bytes()
        part = (
            BytesParser(policy=policy.default).parsebytes(raw).get_body(preferencelist=("plain",))
        )
        return part.get_content().strip() if part is not None else ""

    @app.post("/api/samples/{name}", status_code=202)
    def submit_sample(name: str, background: BackgroundTasks):
        sample = next((s for s in samples() if s["file"] == name), None)
        if sample is None:
            raise HTTPException(404, "Unknown sample")
        inquiry = read_eml(Path(cfg.samples_dir) / name, sample["property"])
        return accept(inquiry, background)

    @app.post("/api/inquiries", status_code=202)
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
        return accept(Inquiry(**{**req.model_dump(), "source_id": key}), background)

    def accept(req: Inquiry, background: BackgroundTasks):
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

    @app.get("/api/documents/{property_id}")
    def documents(property_id: Property):
        manifest = svc().book.manifest(property_id)
        return [
            {
                "slug": d["slug"],
                "title": d["title"],
                "pages": d["pages"],
                "template": d["template"],
                "url": f"/api/documents/{property_id}/{d['slug']}",
            }
            for d in manifest["documents"]
        ]

    @app.get("/api/documents/{property_id}/{slug}")
    def document(property_id: Property, slug: str):
        try:
            data = svc().book.document(property_id, slug)
        except KeyError as exc:
            raise HTTPException(404, "Unknown document") from exc
        return Response(data, media_type="application/pdf")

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

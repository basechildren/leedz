"""HTTP entry point. ROLE=api serves the console, /api (including the Talk to an agent WebSocket)
and /ops; ROLE=worker only the Pub/Sub push endpoint.
"""

import asyncio
import base64
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import get_args

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import __version__, cost, live, loadtest, scaling
from leadpulse import status as service_status
from leadpulse.config import Settings, get_settings
from leadpulse.email_intake import read_eml
from leadpulse.gmail import Gmail
from leadpulse.inbox import KEY as INBOX_KEY
from leadpulse.inbox import Inbox
from leadpulse.models import (
    EXAMPLE,
    PROPERTIES,
    DetailSuggestionRequest,
    FollowUpRequest,
    Inquiry,
    InquiryRequest,
    Property,
)
from leadpulse.profiles import MAX_PHOTO_BYTES, MAX_PHOTOS, Profile, template, warnings
from leadpulse.workflow import Busy, Conflict, NotFound, Workflow

log = logging.getLogger("uvicorn.error")


def create_app(settings: Settings | None = None, workflow: Workflow | None = None) -> FastAPI:
    cfg = settings or get_settings()

    init_lock = threading.Lock()
    gmail_configured = bool(cfg.gmail_credentials_file or cfg.gmail_api_base)

    def svc() -> Workflow:
        nonlocal workflow
        with init_lock:
            if workflow is None:
                workflow = Workflow(cfg)
            return workflow

    checks, unconfigured = service_status.deployment_checks(cfg, svc)
    monitor = service_status.Monitor(
        checks,
        interval=cfg.status_interval_seconds,
        unconfigured=unconfigured,
        grace=cfg.status_grace_seconds,
    )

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
                    if cfg.voice_mode == "browser":
                        svc().expire_calls()  # in the cloud, /ops/sweep does this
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

        if cfg.role == "api" and cfg.voice_mode == "browser":
            threading.Thread(target=warm, daemon=True).start()
        if cfg.profile == "local" and cfg.role == "api":
            for _ in range(cfg.worker_threads):
                t = threading.Thread(target=loop, daemon=True)
                t.start()
                threads.append(t)
        if cfg.role == "worker":

            def report():
                # The Status page runs on the API; it reads the worker's modes from here.
                try:
                    settings = service_status.worker_settings(cfg)
                    svc().store.mutate_meta(service_status.WORKER_CONFIG, lambda _: settings)
                except Exception:
                    log.exception("could not record the worker settings")

            threading.Thread(target=report, daemon=True).start()
        yield
        stop.set()
        for t in threads:
            t.join(timeout=10)

    app = FastAPI(title="LeadPulse", version=__version__, lifespan=lifespan)

    @app.get("/health")
    def health_check():
        return {"status": "ok", "version": __version__, "git_sha": cfg.git_sha}

    if cfg.role == "worker":
        # Pub/Sub acks a 2xx and redelivers anything else with backoff, dead-lettering after
        # max_delivery_attempts. So a malformed envelope is 400 (it can never succeed and should
        # end in the dead-letter topic), a claim held by another worker is 503 (try later), and
        # finished or duplicate work is 204.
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
            "model": cfg.llm_backend,
            "example": EXAMPLE,
            "emulators": bool(os.environ.get("FIRESTORE_EMULATOR_HOST")),
            "gmail": gmail_configured,
            "load": {"max": loadtest.MAX_RUN, "questions": loadtest.QUESTIONS},
            # The worker parks inquiries for a session; the API's setting should match it.
            "voice": cfg.voice_mode,
        }

    @app.get("/api/status")
    def status_page():
        """Status page data: overall state, per-service history and uptime, recent incidents."""
        monitor.refresh_if_stale()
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
                "message": read_eml(Path(cfg.samples_dir) / s["file"], s["property"]).message,
            }
            for s in samples()
        ]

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
    def recent(limit: int = Query(50, ge=1, le=200), hide_load: bool = False):
        if not hide_load:
            return svc().store.recent(limit)
        # Firestore cannot query for a missing field without a composite index, so read a wider
        # window and drop load-test inquiries here.
        rows = svc().store.recent(min(limit + loadtest.MAX_RUN, 400))
        return [r for r in rows if not r["input"].get("load_run")][:limit]

    def run_id(run: str) -> str:
        if not loadtest.RUN_ID.fullmatch(run):
            raise HTTPException(400, "A run id is 4 to 16 lowercase letters or digits")
        return run

    def registered() -> list[dict]:
        return (svc().store.meta(loadtest.REGISTRY) or {}).get("runs", [])

    @app.get("/api/load")
    def load_runs():
        """Recent load runs with the worker setup each ran against (newest first)."""
        return registered()

    @app.get("/api/load/spend")
    def load_spend():
        """Estimated cost of all finished load runs so far, by service (deleted runs included)."""
        spent = (svc().store.meta(loadtest.REGISTRY) or {}).get("spent")
        return spent or {"runs": 0, "inquiries": 0, "services": {}, "total_usd": 0.0}

    # Registered before /api/load/{run}, which would otherwise match "workers" as a run id.
    @app.get("/api/load/workers")
    def worker_tier():
        """The worker tier now, whether this deployment can pin it, and any pin in place."""
        return {
            "backend": scaling.backend(cfg),
            "choices": scaling.CHOICES,
            "current": scaling.current(cfg),
            "override": svc().store.meta(scaling.OVERRIDE) or None,
        }

    @app.post("/api/load/workers")
    def pin_workers(body: dict):
        """Run exactly N workers until restored (Cloud Run: min = max = N on the worker)."""
        try:
            return scaling.pin(cfg, svc().store, int(body.get("workers", 0)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "workers must be a whole number") from exc
        except scaling.ScaleError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/load/workers/restore")
    def restore_workers():
        """Put the worker tier back to its size before the first pin."""
        try:
            return {"restored": scaling.restore(cfg, svc().store)}
        except scaling.ScaleError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/load/{run}", status_code=201)
    def start_load_run(run: str, body: dict):
        """Record a run before its inquiries are sent: size, source and the worker setup."""
        if body.get("workers") is None:
            # Every run records the tier it ran against; a client that does not say, asks us.
            now = scaling.current(cfg)
            body = {**body, "workers": now.get("workers"), "pinned": now.get("pinned", True)}
            skip = ("workers", "error", "pinned")
            extra = {k: v for k, v in now.items() if k not in skip and v is not None}
            body["setup"] = {**extra, **(body.get("setup") or {})}
        try:
            info = loadtest.run_info(run_id(run), body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        svc().store.mutate_meta(loadtest.REGISTRY, lambda old: loadtest.register(old, info))
        return info

    @app.get("/api/load/{run}")
    def load_metrics(run: str):
        """Live numbers for one load test run, from the stored timestamps of its inquiries."""
        rows = svc().store.by_load_run(run_id(run), loadtest.MAX_RUN + 10)
        info = next((r for r in registered() if r["run"] == run), None)
        numbers = loadtest.metrics(run, rows)
        estimate = cost.estimate(rows, numbers["elapsed_s"], (info or {}).get("workers"))
        finished = bool(rows) and not numbers["in_flight"]
        if info and finished and len(rows) >= info["size"] and "cost_usd" not in info:
            # Counted once, the first time anyone sees the run finished.
            svc().store.mutate_meta(
                loadtest.REGISTRY,
                lambda old: loadtest.record_cost(old, run, estimate, len(rows)),
            )
        return {**numbers, "info": info, "cost": estimate}

    @app.delete("/api/load/{run}")
    def delete_load_run(run: str):
        """Delete a finished (or stalled) load run: its tagged inquiries and its record.

        Only documents whose input.load_run equals this run id are deleted; real inquiries have
        no load tag and are never touched. Deleting a run that is already gone succeeds.
        """
        key = run_id(run)
        info = next((r for r in registered() if r["run"] == key), None)
        rows = svc().store.by_load_run(key, loadtest.MAX_RUN + 10)
        if loadtest.still_running(rows, info):
            raise HTTPException(409, "This run is still in progress; delete it when it finishes")
        deleted = svc().store.delete_load_run(key)
        svc().store.mutate_meta(loadtest.REGISTRY, lambda old: loadtest.unregister(old, key))
        log.info("deleted load run %s: %d inquiries", key, deleted)
        return {"run": key, "deleted": deleted, "record": info is not None}

    @app.post("/api/load/{run}/gmail")
    def load_from_gmail(run: str, body: dict):
        """Import a run's emails into the Gmail test inbox, then sync it. Bounded; sends nothing."""
        if not gmail_configured:
            raise HTTPException(409, "Gmail intake is not configured")
        count = int(body.get("count", 10))
        if not 1 <= count <= loadtest.MAX_RUN:
            raise HTTPException(400, f"count must be 1 to {loadtest.MAX_RUN}")
        gmail = Gmail(cfg)
        labels: dict[str, str] = {}
        for n, (prop, question) in enumerate(loadtest.plan(count, body.get("properties"))):
            label = labels.get(prop) or labels.setdefault(prop, gmail.label_id(prop))
            gmail.import_raw(loadtest.email(run_id(run), n, prop, question), label)
        accepted = 0
        # With push set up, Gmail notifies /gmail/push for each import and intake starts while
        # this request is still importing. Without it, read the new messages here.
        if not (svc().store.meta(INBOX_KEY) or {}).get("watch_expires"):
            accepted = inbox().sync("poll")
        return {"imported": count, "accepted": accepted}

    @app.get("/api/inquiries/{key}")
    def detail(key: str):
        row = svc().store.get(key)
        if not row:
            raise HTTPException(404, "Inquiry not found")
        return row

    @app.post("/api/inquiries/{key}/follow-up")
    def send_follow_up(key: str, req: FollowUpRequest):
        """Email the prospect the manager's answers to the inquiry's open questions."""
        try:
            return svc().follow_up(key, req.follow_up_id, [a.model_dump() for a in req.answers])
        except NotFound as exc:
            raise HTTPException(404, "Inquiry not found") from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/inquiries/{key}/recheck-questions")
    def recheck_questions(key: str):
        """Tidy the inquiry's stored open questions again; sends no email."""
        try:
            return svc().recheck_questions(key)
        except NotFound as exc:
            raise HTTPException(404, "Inquiry not found") from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    from leadpulse.callbacks import register_callback_routes

    register_callback_routes(app, lambda: svc().store)

    @app.post("/api/properties/{property_id}/suggest")
    def suggest_detail(property_id: Property, req: DetailSuggestionRequest):
        """Propose the property-details field a manager's answer fits. Saves nothing."""
        try:
            return svc().suggest_detail(property_id, req.question, req.answer)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def profile_view(property_id: Property, profile: Profile, seeded: bool = False) -> dict:
        return {
            "fields": template(),
            "profile": profile.model_dump(mode="json"),
            "seeded": seeded,
            "warnings": warnings(profile),
            "limits": {"photos": MAX_PHOTOS, "photo_bytes": MAX_PHOTO_BYTES},
        }

    @app.get("/api/properties/{property_id}/profile")
    def property_profile(property_id: Property):
        """The property details the console edits; a first draft from the lease when unsaved."""
        profile, seeded = svc().profile_draft(property_id)
        return profile_view(property_id, profile, seeded)

    @app.put("/api/properties/{property_id}/profile")
    def save_property_profile(property_id: Property, profile: Profile):
        """Save an edit made from ``revision``; answers use it from the next inquiry on."""
        try:
            return profile_view(property_id, svc().save_profile(property_id, profile))
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/properties/{property_id}/photos")
    async def upload_photo(
        property_id: Property, request: Request, name: str = "", caption: str = ""
    ):
        """Add one photo: the raw image as the request body (JPEG, PNG or WebP, at most 5 MB)."""
        if int(request.headers.get("content-length") or 0) > MAX_PHOTO_BYTES:
            raise HTTPException(413, "Photos can be at most 5 MB")
        data = await request.body()
        try:
            profile = await asyncio.to_thread(
                svc().add_photo, property_id, name[:120], caption[:120], data
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return profile_view(property_id, profile)

    @app.get("/api/properties/{property_id}/photos/{photo_id}")
    def photo(property_id: Property, photo_id: str):
        try:
            item, data = svc().photo(property_id, photo_id)
        except NotFound as exc:
            raise HTTPException(404, "Photo not found") from exc
        return Response(
            data, media_type=item.content_type, headers={"Cache-Control": "private, max-age=3600"}
        )

    @app.delete("/api/properties/{property_id}/photos/{photo_id}")
    def delete_photo(property_id: Property, photo_id: str):
        try:
            return profile_view(property_id, svc().remove_photo(property_id, photo_id))
        except NotFound as exc:
            raise HTTPException(404, "Photo not found") from exc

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

    @app.websocket("/api/inquiries/{key}/talk")
    async def talk(ws: WebSocket, key: str):
        """Talk to an agent: the console streams the mic here and plays the agent's audio. Only
        one session per inquiry, and only while it is waiting (state CALLING, not answered)."""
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
            await asyncio.to_thread(svc().store.mutate, key, answer)
        if not claimed:
            return await ws.close(code=1008)
        await live.Call(cfg, svc(), key, live.BrowserTransport(ws)).run()

    @app.post("/api/inquiries/{key}/decline")
    def decline(key: str):
        """The prospect declined the session: send the email reply now."""
        row = svc().call_ended(key, "declined", unanswered_only=True)
        if row is None:
            raise HTTPException(404, "No session waiting for this inquiry")
        return {"state": row["state"], "call": row["call"]["status"]}

    @app.post("/ops/sweep")
    def sweep():
        processed = svc().sweep()
        try:
            restored = scaling.restore_if_stale(cfg, svc().store)
            if restored:
                log.warning("restored the worker tier after a stale load-test pin: %s", restored)
        except Exception:
            log.exception("could not restore a stale worker pin")
        svc().store.beat("sweep")  # the Status page shows when the scheduler last ran
        return {"processed": processed}

    def intake(req: Inquiry, extra: dict | None = None) -> dict:
        """Store an emailed inquiry; only the call that created it publishes the task."""
        row, created = svc().accept_new(req, extra)
        if created and cfg.profile == "gcp":
            svc().try_dispatch(row)
        return row

    mailbox: list[Inbox] = []

    def inbox() -> Inbox:
        if not gmail_configured:
            raise HTTPException(409, "Configure the dedicated Gmail test inbox first")
        store = svc().store  # svc() takes init_lock itself
        with init_lock:
            if not mailbox:
                mailbox.append(Inbox(Gmail(cfg), store, intake))
            return mailbox[0]

    @app.post("/gmail/push", status_code=204)
    def gmail_push(body: dict):
        """Pub/Sub push of a Gmail notification ({emailAddress, historyId}, no message content).

        204 once everything new is stored; 503 on a transient error so Pub/Sub retries; 400 for a
        message that is not a Gmail notification (it can never succeed and is dead-lettered).
        """
        try:
            data = json.loads(base64.b64decode(body["message"]["data"]))
            history_id = str(data["historyId"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Not a Gmail notification") from exc
        reader = inbox()
        try:
            reader.notified(history_id)
            accepted = reader.sync("push")
        except Exception as exc:
            log.warning("gmail push failed history=%s error=%s", history_id, type(exc).__name__)
            raise HTTPException(503, "Gmail read failed; Pub/Sub will retry") from exc
        log.info("gmail push history=%s accepted=%d", history_id, accepted)
        return Response(status_code=204)

    @app.post("/ops/gmail-sync")
    def gmail_sync():
        """Safety net for missed pushes (Cloud Scheduler, every 5 minutes): read history since
        the cursor, then any message still carrying a LeadPulse/<property> label."""
        reader = inbox()
        from_history = reader.sync("poll")
        from_labels = Gmail(cfg).sync(intake)
        return {"accepted": from_history + from_labels}

    @app.post("/ops/gmail-watch")
    def gmail_watch():
        """Start or renew users.watch (Cloud Scheduler, daily; a watch lasts 7 days)."""
        return inbox().watch(f"projects/{cfg.google_cloud_project}/topics/{cfg.gmail_topic}")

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

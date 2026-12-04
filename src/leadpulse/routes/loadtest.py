"""Load test run registry, metrics, cost tracking, and worker-tier pinning routes."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, HTTPException

from leadpulse import loadtest, scaling
from leadpulse.gmail import KEY as INBOX_KEY
from leadpulse.gmail import Gmail
from leadpulse.routes import AppContext

log = logging.getLogger("uvicorn.error")


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()
    cfg = ctx.cfg

    def run_id(run: str) -> str:
        if not loadtest.RUN_ID.fullmatch(run):
            raise HTTPException(400, "A run id is 4 to 16 lowercase letters or digits")
        return run

    def registered() -> list[dict]:
        return (ctx.svc().store.meta(loadtest.REGISTRY) or {}).get("runs", [])

    @api.get("/api/load")
    def load_runs():
        """Recent load runs with the worker setup each ran against (newest first)."""
        return registered()

    @api.get("/api/load/spend")
    def load_spend():
        """Estimated cost of all finished load runs so far, by service (deleted runs included)."""
        spent = (ctx.svc().store.meta(loadtest.REGISTRY) or {}).get("spent")
        return spent or {"runs": 0, "inquiries": 0, "services": {}, "total_usd": 0.0}

    # Registered before /api/load/{run}, which would otherwise match "workers" as a run id.
    @api.get("/api/load/workers")
    def worker_tier():
        """The worker tier now, whether this deployment can pin it, and any pin in place."""
        return {
            "backend": scaling.backend(cfg),
            "choices": scaling.CHOICES,
            "current": scaling.current(cfg),
            "override": ctx.svc().store.meta(scaling.OVERRIDE) or None,
        }

    @api.post("/api/load/workers")
    def pin_workers(body: dict):
        """Run exactly N workers until restored (Cloud Run: min = max = N on the worker)."""
        try:
            return scaling.pin(cfg, ctx.svc().store, int(body.get("workers", 0)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "workers must be a whole number") from exc
        except scaling.ScaleError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @api.post("/api/load/workers/restore")
    def restore_workers():
        """Put the worker tier back to its size before the first pin."""
        try:
            return {"restored": scaling.restore(cfg, ctx.svc().store)}
        except scaling.ScaleError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @api.post("/api/load/{run}", status_code=201)
    def start_load_run(run: str, body: dict):
        """Record a run before its inquiries are sent: size, source and the worker setup."""
        if body.get("workers") is None:
            now = scaling.current(cfg)
            body = {**body, "workers": now.get("workers"), "pinned": now.get("pinned", True)}
            skip = ("workers", "error", "pinned")
            extra = {k: v for k, v in now.items() if k not in skip and v is not None}
            body["setup"] = {**extra, **(body.get("setup") or {})}
        try:
            info = loadtest.run_info(run_id(run), body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        ctx.svc().store.mutate_meta(loadtest.REGISTRY, lambda old: loadtest.register(old, info))
        return info

    @api.get("/api/load/{run}")
    def load_metrics(run: str):
        """Live numbers for one load test run, from the stored timestamps of its inquiries."""
        rows = ctx.svc().store.by_load_run(run_id(run), loadtest.MAX_RUN + 10)
        info = next((r for r in registered() if r["run"] == run), None)
        numbers = loadtest.metrics(run, rows)
        estimate = loadtest.estimate_cost(rows, numbers["elapsed_s"], (info or {}).get("workers"))
        finished = bool(rows) and not numbers["in_flight"]
        if info and finished and len(rows) >= info["size"] and "cost_usd" not in info:
            ctx.svc().store.mutate_meta(
                loadtest.REGISTRY,
                lambda old: loadtest.record_cost(old, run, estimate, len(rows)),
            )
        return {**numbers, "info": info, "cost": estimate}

    @api.delete("/api/load/{run}")
    def delete_load_run(run: str):
        """Delete a finished (or stalled) load run: its tagged inquiries and its record."""
        key = run_id(run)
        info = next((r for r in registered() if r["run"] == key), None)
        rows = ctx.svc().store.by_load_run(key, loadtest.MAX_RUN + 10)
        if loadtest.still_running(rows, info):
            raise HTTPException(409, "This run is still in progress; delete it when it finishes")
        deleted = ctx.svc().store.delete_load_run(key)
        ctx.svc().store.mutate_meta(loadtest.REGISTRY, lambda old: loadtest.unregister(old, key))
        log.info("deleted load run %s: %d inquiries", key, deleted)
        return {"run": key, "deleted": deleted, "record": info is not None}

    @api.post("/api/load/{run}/gmail")
    def load_from_gmail(run: str, body: dict):
        """Import a run's emails into the Gmail test inbox, then sync it."""
        if not ctx.gmail_configured:
            raise HTTPException(409, "Gmail intake is not configured")
        count = int(body.get("count", 10))
        if not 1 <= count <= loadtest.MAX_RUN:
            raise HTTPException(400, f"count must be 1 to {loadtest.MAX_RUN}")
        gmail = Gmail(cfg)
        labels: dict[str, str] = {}
        items = loadtest.plan(count, body.get("properties"))
        for prop, _ in items:
            if prop not in labels:
                labels[prop] = gmail.label_id(prop)
        local = threading.local()

        def import_one(item: tuple[int, tuple[str, str]]) -> None:
            n, (prop, question) = item
            client = getattr(local, "gmail", None)
            if client is None:
                client = Gmail(cfg)
                local.gmail = client
            client.import_raw(loadtest.email(run_id(run), n, prop, question), labels[prop])

        with ThreadPoolExecutor(max_workers=min(8, count)) as pool:
            list(pool.map(import_one, enumerate(items)))
        accepted = 0
        if not (ctx.svc().store.meta(INBOX_KEY) or {}).get("watch_expires"):
            accepted = ctx.inbox().sync("poll")
        return {"imported": count, "accepted": accepted}

    return api

"""Health checks with an in-memory history per service, uptime and derived incidents.

A check is either a URL (probed over HTTP or Redis) or a function that returns a detail string,
raises Slow for a degraded result, NotConfigured for a service this deployment does not use, or
anything else for an outage.

Checks run only on demand, inside GET /api/status when the last run is older than the interval,
so each one is timed while the request holds the CPU. (On Cloud Run with CPU throttling a
background loop gets almost no CPU between requests; its checks overran and showed as outages.)
Three rules keep the page from crying wolf:
- results in an instance's first GRACE_SECONDS (client creation, token fetches) show as
  "warming up" and never open incidents;
- a service is reported slow or down only after CONFIRM bad checks in a row, and an incident of
  the same service and state that ended less than MERGE_SECONDS earlier is reopened, not repeated;
- each service has its own slow threshold, in SLOW_MS below.
"""

import contextvars
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from urllib.request import urlopen

_CYCLE_MEMO: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "_cycle_memo", default=None
)

HISTORY = 90
MAX_INCIDENTS = 20
CHECK_TIMEOUT = 2.0
GRACE_SECONDS = 60.0  # default warm-up of a new instance (STATUS_GRACE_SECONDS overrides)
CONFIRM = 2  # bad checks in a row before a service counts as slow or down
MERGE_SECONDS = 120.0  # a repeat incident starting this soon after the last one continues it

# Slow thresholds in ms, per service. A check is timed around the call itself; clients are
# created once and reused. Cloud calls (a Firestore query, a GCS metadata read) routinely take
# 100-400 ms from Cloud Run, so they get more room than the local URL probes (DEGRADED_MS).
DEGRADED_MS = 250.0
SLOW_MS = {
    "firestore": 500.0,
    "pubsub": 500.0,  # a Firestore query for outbox entries still pending
    "gcs": 800.0,
    "scheduler": 1000.0,  # a Firestore read of the sweep heartbeat
    "worker": 1000.0,  # a Firestore query of recent inquiries
    "gemini": 500.0,
    "mail": 500.0,
    "gmail": 800.0,
}

OPERATIONAL, DEGRADED, DOWN = "operational", "degraded", "down"
NOT_CONFIGURED = "not_configured"
WARMING = "warming_up"
BAD = (DEGRADED, DOWN)


def slow_ms(name: str) -> float:
    return SLOW_MS.get(name, DEGRADED_MS)


class Slow(Exception):
    """Raised by a check whose service works but needs attention (shown as degraded)."""


class NotConfigured(Exception):
    """Raised by a check whose service this deployment does not use (decided at check time)."""


Check = str | Callable[[], str]

# name -> (group, display name, description). Unknown names are shown under "Other".
SERVICES = {
    "api": ("Application", "API", "Intake, console and read API"),
    "worker": ("Application", "Worker", "Processes queued inquiries"),
    "voice": ("Application", "Talk to an agent", "Gemini Live voice sessions in the console"),
    "pubsub": ("Google Cloud", "Pub/Sub", "Task queue with push delivery and dead letters"),
    "firestore": ("Google Cloud", "Firestore", "Inquiries, outbox and worker claims"),
    "gcs": ("Google Cloud", "Cloud Storage", "Lease document packets"),
    "scheduler": ("Google Cloud", "Cloud Scheduler", "Outbox sweep every 5 minutes"),
    "gemini": ("Google Cloud", "Gemini", "Inquiry extraction on Vertex AI"),
    "redis": ("Supporting", "Redis", "Retrieval result cache"),
    "mailpit": ("Supporting", "Mail", "Outgoing email (captured by Mailpit)"),
    "mail": ("Supporting", "Email delivery", "Prospect replies and manager summaries"),
    "fake-gmail": ("Supporting", "Gmail inbox", "Inbound email intake (local mailbox)"),
    "gmail": ("Supporting", "Gmail intake", "Push notifications, with a 5-minute poll as backup"),
}
GROUP_ORDER = ["Application", "Google Cloud", "Supporting", "Other"]


def fetch(url: str) -> str:
    if url.startswith("redis://"):
        from redis import Redis

        Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1).ping()
    else:
        with urlopen(url, timeout=CHECK_TIMEOUT) as response:
            response.read(256)
    return "ok"


def probe(check: Check) -> tuple[str, float, str]:
    """Run one check: (state, latency in ms, detail). Slowness is judged later, per service."""
    started = time.perf_counter()
    try:
        detail = fetch(check) if isinstance(check, str) else check()
        state = OPERATIONAL
    except Slow as exc:
        state, detail = DEGRADED, str(exc)
    except NotConfigured as exc:
        state, detail = NOT_CONFIGURED, str(exc)
    except Exception as exc:
        state, detail = DOWN, str(exc)[:120] or type(exc).__name__
    return state, round((time.perf_counter() - started) * 1000, 1), detail


def state_of(ok: bool, ms: float, limit: float = DEGRADED_MS) -> str:
    if not ok:
        return DOWN
    return DEGRADED if ms > limit else OPERATIONAL


def overall(states: list[str]) -> str:
    """Banner state from the current state of every configured service."""
    states = [s for s in states if s not in (NOT_CONFIGURED, WARMING)]
    if not states or all(s == OPERATIONAL for s in states):
        return "operational"
    down = states.count(DOWN)
    if down and (down * 2 >= len(states)):
        return "major_outage"
    if down:
        return "partial_outage"
    return "degraded"


@dataclass
class Service:
    name: str
    check: Check | None  # None: not configured in this deployment
    note: str = ""
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY))
    warming: dict | None = None  # the latest result from the warm-up period, shown but not kept


class Monitor:
    def __init__(
        self,
        checks: list[tuple[str, Check]],
        interval: float = 10.0,
        check: Callable[[Check], tuple[str, float, str]] = probe,
        unconfigured: list[tuple[str, str]] | None = None,
        grace: float = 0.0,
        confirm: int = CONFIRM,
    ):
        self.services = {name: Service(name, c) for name, c in checks}
        for name, note in unconfigured or []:
            self.services[name] = Service(name, None, note)
        self.interval = interval
        self.check = check
        self.grace = grace
        self.confirm = max(1, confirm)
        self.started = time.time()
        self.last_run = 0.0
        self.incidents: deque = deque(maxlen=MAX_INCIDENTS)
        self._open: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._running = threading.Lock()

    def _confirmed(self, service: Service) -> bool:
        """The last CONFIRM results are all slow or down."""
        recent = list(service.history)[-self.confirm :]
        return len(recent) == self.confirm and all(h["state"] in BAD for h in recent)

    def state(self, service: Service) -> str:
        if service.check is None:
            return NOT_CONFIGURED
        if not service.history:
            return WARMING if service.warming else OPERATIONAL
        last = service.history[-1]["state"]
        if last in BAD and not self._confirmed(service):
            return OPERATIONAL  # one bad check: shown in the bar, rechecked before it counts
        return last

    def record(
        self,
        name: str,
        ok: bool | str,
        ms: float,
        detail: str = "",
        at: float | None = None,
    ):
        """Add one check result (ok flag or explicit state) and open or close incidents."""
        at = time.time() if at is None else at
        limit = slow_ms(name)
        state = ok if isinstance(ok, str) else state_of(ok, ms, limit)
        if state == OPERATIONAL and ms > limit:
            state = DEGRADED
        entry = {"t": at, "state": state, "ms": ms, "detail": detail}
        with self._lock:
            service = self.services[name]
            if self.grace and self.started <= at < self.started + self.grace:
                service.warming = entry  # first calls create clients and fetch tokens
                return
            service.history.append(entry)
            incident = self._open.get(name)
            if incident is None and self._confirmed(service):
                recent = list(service.history)[-self.confirm :]
                worst = DOWN if any(h["state"] == DOWN for h in recent) else DEGRADED
                last = next((i for i in self.incidents if i["service"] == name), None)
                if (
                    last is not None
                    and last["state"] == worst
                    and recent[0]["t"] - last["end"] <= MERGE_SECONDS
                ):
                    last["end"] = None  # the same trouble again: continue that incident
                    incident = last
                else:
                    incident = {"service": name, "state": worst, "start": recent[0]["t"]}
                    incident["end"] = None
                    self.incidents.appendleft(incident)
                self._open[name] = incident
            elif incident is not None:
                if state not in BAD:  # back to normal, or the service was turned off
                    incident["end"] = at
                    del self._open[name]
                elif state == DOWN:
                    incident["state"] = DOWN  # a degraded spell that became an outage

    def check_all(self) -> None:
        """Run every configured check in parallel; a check that hangs counts as down."""
        active = {n: s.check for n, s in self.services.items() if s.check is not None}
        if not active or not self._running.acquire(blocking=False):
            return  # another request or the loop is already checking
        memo = {"lock": threading.Lock(), "data": {}}
        token = _CYCLE_MEMO.set(memo)
        try:
            pool = ThreadPoolExecutor(max_workers=len(active), thread_name_prefix="status-check")
            futures = {
                n: pool.submit(contextvars.copy_context().run, self.check, c)
                for n, c in active.items()
            }
            deadline = time.monotonic() + CHECK_TIMEOUT + 0.5
            for name, future in futures.items():
                try:
                    state, ms, detail = future.result(timeout=max(0.0, deadline - time.monotonic()))
                except TimeoutError:
                    state, ms, detail = DOWN, CHECK_TIMEOUT * 1000, "timed out"
                self.record(name, state, ms, detail)
            pool.shutdown(wait=False, cancel_futures=True)
            self.last_run = time.time()
        finally:
            _CYCLE_MEMO.reset(token)
            self._running.release()

    def refresh_if_stale(self) -> None:
        """Check now when the last run is older than the interval (or never happened)."""
        if time.time() - self.last_run >= self.interval:
            self.check_all()

    def snapshot(self, emulated: bool = False) -> dict:
        with self._lock:
            groups: dict[str, list[dict]] = {}
            for name, service in self.services.items():
                group, title, description = SERVICES.get(name, ("Other", name, ""))
                history = list(service.history)
                up = sum(h["state"] != DOWN for h in history)
                state = self.state(service)
                last = history[-1] if history else service.warming
                detail = last["detail"] if last else ""
                if service.check is None:
                    last, detail = {"ms": None}, service.note
                elif state == WARMING:
                    detail = "Warming up: results count after the first minute"
                elif last and last["state"] in BAD and state not in BAD:
                    detail = f"{detail} (checking again)" if detail else "checking again"
                groups.setdefault(group, []).append(
                    {
                        "id": name,
                        "name": title,
                        "description": description,
                        "state": state,
                        "ms": last["ms"] if last else None,
                        "detail": detail,
                        "slow_ms": slow_ms(name),
                        "uptime": round(100 * up / len(history), 2) if history else None,
                        "history": history,
                    }
                )
            incidents = [
                {
                    **i,
                    "name": SERVICES.get(i["service"], ("", i["service"], ""))[1],
                    "minutes": round(((i["end"] or time.time()) - i["start"]) / 60, 1),
                }
                for i in self.incidents
            ]
            states = [self.state(s) for s in self.services.values()]
        label = {"Google Cloud": "Google Cloud (emulated locally)"} if emulated else {}
        return {
            "overall": overall(states),
            "started": self.started,
            "interval": self.interval,
            "window": HISTORY,
            "degraded_ms": DEGRADED_MS,
            "groups": [
                {"name": label.get(g, g), "services": groups[g]} for g in GROUP_ORDER if g in groups
            ],
            "incidents": incidents,
        }


WORKER_CONFIG = "worker-config"  # meta document the worker writes at startup


def worker_settings(cfg) -> dict:
    """What the worker runs with, for the Status page; no secrets, only modes and names."""
    from pathlib import Path

    creds = cfg.gmail_credentials_file
    return {
        "llm_backend": cfg.llm_backend,
        "gemini_model": cfg.gemini_model,
        "delivery_mode": cfg.delivery_mode,
        "smtp_host": cfg.smtp_host if cfg.delivery_mode == "smtp" else "",
        "gmail_credentials": bool(creds and Path(creds).is_file()),
        "git_sha": cfg.git_sha,
        "t": time.time(),
    }


STUCK_SECONDS = 120  # an inquiry waiting longer than this for a publish or a worker needs attention
SWEEP_LATE_SECONDS = 600  # the sweep runs every 5 minutes; two missed runs is an outage


def ago(t: float) -> str:
    seconds = max(0, time.time() - t)
    return f"{seconds:.0f} s ago" if seconds < 120 else f"{seconds / 60:.0f} min ago"


def deployment_checks(cfg, svc) -> tuple[list[tuple[str, Check]], list[tuple[str, str]]]:
    """The checks for this deployment and the services it does not use.

    The local Compose stack lists URL probes in SYSTEM_CHECKS. In the cloud there is nothing to
    probe by URL without extra IAM, so each service is checked through what LeadPulse itself can
    see: a Firestore read, the packet manifest, the outbox and recent inquiries, and the heartbeat
    that /ops/sweep writes. Nothing here calls Gemini or Gmail.
    """
    checks: list[tuple[str, Check]] = [("api", lambda: "serving this page")]
    off: list[tuple[str, str]] = []
    urls = [i.split("=", 1) for i in cfg.system_checks.split(",") if "=" in i]
    for name, url in urls:
        if name.strip() != "api":
            checks.append((name.strip(), url.strip()))

    def _cycle_read[T](key: str, loader: Callable[[], T]) -> T:
        memo = _CYCLE_MEMO.get()
        if memo is None:
            return loader()
        with memo["lock"]:
            if key not in memo["data"]:
                memo["data"][key] = loader()
            return memo["data"][key]

    def _recent_50() -> list[dict]:
        return _cycle_read("recent50", lambda: svc().store.recent(50))

    def firestore() -> str:
        _recent_50()
        return "read ok"

    def outbox() -> str:
        now = time.time()
        late = [r for r in svc().store.pending(50) if now - r["created"] > STUCK_SECONDS]
        if late:
            raise Slow(f"{len(late)} inquiries waiting to be published; the sweep retries them")
        return "nothing waiting to be published"

    def worker() -> str:
        now = time.time()
        rows = _recent_50()
        waiting = [
            r
            for r in rows
            if r["state"] in ("RECEIVED", "PROCESSING")
            and r.get("outbox") == "done"
            and r.get("lease_until", 0) < now
            and now - (r.get("dispatched") or r["created"]) > STUCK_SECONDS
        ]
        if waiting:
            raise RuntimeError(f"{len(waiting)} queued inquiries not picked up for over 2 min")
        done = [r["completed"] for r in rows if r.get("completed")]
        return f"last inquiry finished {ago(max(done))}" if done else "idle, no inquiries yet"

    blobs: list = []  # the client is built once; each check times only the metadata read

    def packets() -> str:
        if not blobs:
            from google.cloud import storage

            name = f"{cfg.handbook_prefix}/aspen-court/manifest.json"
            client = storage.Client(project=cfg.google_cloud_project)
            blobs.append(client.bucket(cfg.handbook_bucket).blob(name))
        blobs[0].reload(timeout=int(CHECK_TIMEOUT))
        return f"{cfg.handbook_prefix}/ readable"

    def sweep() -> str:
        last = svc().store.last_beat("sweep")
        if last is None:
            raise Slow("no sweep recorded yet")
        if time.time() - last > SWEEP_LATE_SECONDS:
            raise RuntimeError(f"last sweep {ago(last)}; check the leadpulse-sweep job")
        return f"last sweep {ago(last)}"

    def gmail_credentials() -> str:
        import json
        from pathlib import Path

        data = json.loads(Path(cfg.gmail_credentials_file).read_text())
        if not data.get("refresh_token"):
            raise RuntimeError("authorized.json has no refresh_token")
        return "credentials mounted (not called by this check)"

    def gmail_push() -> str:
        from datetime import datetime

        from leadpulse.inbox import KEY

        if cfg.gmail_credentials_file:
            gmail_credentials()
        mailbox = svc().store.meta(KEY) or {}
        expires = mailbox.get("watch_expires")
        if not expires:
            raise Slow("push not started (POST /ops/gmail-watch); polling only")
        if expires < time.time():
            raise RuntimeError(f"watch expired {ago(expires)}; renew it with /ops/gmail-watch")
        last = mailbox.get("last_push")
        when = datetime.fromtimestamp(expires).strftime("%b %d %H:%M")
        return f"Push active, expires {when}, last event {ago(last) if last else 'none yet'}"

    if cfg.profile == "gcp":
        if not urls:  # the cloud: no URL probes, check through the application itself
            checks += [("firestore", firestore), ("pubsub", outbox), ("worker", worker)]
            if cfg.handbook_bucket:
                checks.append(("gcs", packets))
        checks.append(("scheduler", sweep))
    if cfg.cache_mode == "redis":
        checks.append(("redis", cfg.redis_url))
    elif not urls:
        off.append(("redis", "Not used: each instance caches search results in memory"))

    def reported() -> dict:
        """The settings the worker last reported (it writes them at startup), else the API's."""
        worker = _cycle_read(WORKER_CONFIG, lambda: svc().store.meta(WORKER_CONFIG))
        return worker or {**worker_settings(cfg), "from_api": True}

    def gemini() -> str:
        seen = reported()
        where = (
            "this API's settings; no worker has reported yet"
            if seen.get("from_api")
            else ("worker")
        )
        if seen["llm_backend"] != "gemini":
            raise NotConfigured(f"Deterministic extraction (LLM_BACKEND=fake on the {where})")
        return f"{seen['gemini_model']} on the {where} (not called by this check)"

    def mail() -> str:
        seen = reported()
        mode = seen["delivery_mode"]
        if mode == "capture":
            raise NotConfigured("Capture mode: emails are stored on the inquiry, not sent")
        if mode == "gmail" and not seen.get("gmail_credentials"):
            raise RuntimeError("DELIVERY_MODE=gmail but the worker has no Gmail credentials")
        if mode == "gmail":
            return "Gmail API, to the manager and the test recipient only (not called)"
        return f"SMTP via {seen.get('smtp_host')} (not called by this check)"

    cloud = cfg.profile == "gcp" and not urls
    if cloud:  # the worker's settings decide these, and the worker may differ from the API
        checks += [("gemini", gemini), ("mail", mail)]
    elif cfg.llm_backend == "gemini":
        model = cfg.gemini_model
        checks.append(("gemini", lambda: f"{model} configured (not called by this check)"))
    else:
        off.append(("gemini", "Deterministic extraction (LLM_BACKEND=fake)"))
    if cfg.gmail_credentials_file or cfg.gmail_api_base:
        checks.append(("gmail", gmail_push))
    else:
        off.append(("gmail", "No Gmail credentials; inquiries arrive through the API"))
    if cloud:
        pass
    elif cfg.delivery_mode == "capture":
        off.append(("mail", "Capture mode: emails are stored on the inquiry, not sent"))
    elif cfg.delivery_mode == "gmail" and cfg.gmail_credentials_file:
        checks.append(("mail", gmail_credentials))
    if cfg.voice_mode == "browser":
        model = cfg.voice_model
        checks.append(("voice", lambda: f"{model} on the API (not called by this check)"))
    else:
        off.append(("voice", "Talk to an agent is off (VOICE_MODE=off)"))
    return checks, off

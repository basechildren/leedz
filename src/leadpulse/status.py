"""Service status: periodic health checks, a rolling history per service, and derived incidents.

The API (``ROLE=api``) runs one background thread that probes every dependency listed in
``SYSTEM_CHECKS`` (plus Redis when it is the cache) every ``STATUS_INTERVAL_SECONDS``. Each
service keeps its last ``HISTORY`` checks in memory, which ``GET /api/status`` turns into a status
page: an overall banner, per-service state, latency, uptime over the window and a tick history,
and a list of recent incidents derived from state changes. History is not persisted; it starts
when the API process starts.
"""

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.request import urlopen

HISTORY = 90
DEGRADED_MS = 250.0
MAX_INCIDENTS = 20

OPERATIONAL, DEGRADED, DOWN = "operational", "degraded", "down"

# name -> (group, display name, description). Unknown names are shown under "Other".
SERVICES = {
    "api": ("Application", "API", "Intake, console and read API"),
    "worker": ("Application", "Worker", "Processes queued inquiries"),
    "voice": ("Application", "Voice agent", "Simulated phone calls"),
    "pubsub": ("Google Cloud", "Pub/Sub", "Task queue with push delivery and dead letters"),
    "firestore": ("Google Cloud", "Firestore", "Inquiries, outbox and worker claims"),
    "gcs": ("Google Cloud", "Cloud Storage", "Lease document packets"),
    "redis": ("Supporting", "Redis", "Retrieval result cache"),
    "mailpit": ("Supporting", "Mail", "Outgoing email (captured by Mailpit)"),
    "fake-gmail": ("Supporting", "Gmail inbox", "Inbound email intake (local mailbox)"),
}
GROUP_ORDER = ["Application", "Google Cloud", "Supporting", "Other"]


def probe(url: str) -> tuple[bool, float, str]:
    """One check: (ok, latency in ms, detail)."""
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
    return ok, round((time.perf_counter() - started) * 1000, 1), detail


def state_of(ok: bool, ms: float) -> str:
    if not ok:
        return DOWN
    return DEGRADED if ms > DEGRADED_MS else OPERATIONAL


def overall(states: list[str]) -> str:
    """Banner state from the current state of every service."""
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
    url: str
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY))

    @property
    def state(self) -> str:
        return self.history[-1]["state"] if self.history else OPERATIONAL


class Monitor:
    def __init__(
        self,
        checks: list[tuple[str, str]],
        interval: float = 10.0,
        check: Callable[[str], tuple[bool, float, str]] = probe,
    ):
        self.services = {name: Service(name, url) for name, url in checks}
        self.interval = interval
        self.check = check
        self.started = time.time()
        self.incidents: deque = deque(maxlen=MAX_INCIDENTS)
        self._open: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def record(self, name: str, ok: bool, ms: float, detail: str = "", at: float | None = None):
        """Add one check result and open or close incidents on state changes."""
        at = time.time() if at is None else at
        state = state_of(ok, ms)
        with self._lock:
            service = self.services[name]
            service.history.append({"t": at, "state": state, "ms": ms, "detail": detail})
            incident = self._open.get(name)
            if state != OPERATIONAL and incident is None:
                incident = {"service": name, "state": state, "start": at, "end": None}
                self._open[name] = incident
                self.incidents.appendleft(incident)
            elif incident is not None:
                if state == OPERATIONAL:
                    incident["end"] = at
                    del self._open[name]
                elif state == DOWN:
                    incident["state"] = DOWN  # a degraded spell that became an outage

    def check_all(self) -> None:
        for name, service in list(self.services.items()):
            ok, ms, detail = self.check(service.url)
            self.record(name, ok, ms, detail)

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                self.check_all()
                self._stop.wait(self.interval)

        threading.Thread(target=loop, daemon=True, name="status-monitor").start()

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self, emulated: bool = False) -> dict:
        with self._lock:
            groups: dict[str, list[dict]] = {}
            for name, service in self.services.items():
                group, title, description = SERVICES.get(name, ("Other", name, ""))
                history = list(service.history)
                up = sum(h["state"] != DOWN for h in history)
                last = history[-1] if history else None
                groups.setdefault(group, []).append(
                    {
                        "id": name,
                        "name": title,
                        "description": description,
                        "state": service.state,
                        "ms": last["ms"] if last else None,
                        "detail": last["detail"] if last else "",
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
            states = [s.state for s in self.services.values()]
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

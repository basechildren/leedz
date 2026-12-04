"""The worker tier's size: read it for every load run, and pin it to N workers for a comparison.

Two backends:

- Cloud Run (gcp profile, real services): reads and updates ``leadpulse-worker`` through the
  Cloud Run Admin API v2 as the API's service account. Pinning sets the revision template's
  min = max = N, which rolls out a new worker revision. Changing it needs
  ``roles/run.developer`` on that one service and ``roles/iam.serviceAccountUser`` on the
  worker's service account; reading needs only ``run.services.get`` (in either role, or
  ``roles/run.viewer``).
- Docker Compose (local stack): asks the dev-only ``scaler`` sidecar (scripts/local_scaler.py),
  which adds or removes ``worker`` containers the way ``docker compose --scale`` does.

The size before a pin is kept in the meta document ``worker-override``. Restoring puts it back,
and /ops/sweep restores an override that has outlived ``OVERRIDE_TTL`` (a closed tab, a crash),
so min instances cannot stay billed by accident.
"""

import json
import logging
import os
import socket
import threading
import time
import urllib.error
import urllib.request

from leadpulse.config import Settings

log = logging.getLogger("uvicorn.error")

OVERRIDE = "worker-override"
OVERRIDE_TTL = 15 * 60
CHOICES = (1, 2, 4, 8)
RUN_API = "https://run.googleapis.com/v2"


class ScaleError(Exception):
    """A pin or restore failed; ``status`` is the HTTP status to return to the console."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def backend(cfg: Settings) -> str | None:
    if cfg.scaler_url:
        return "docker compose"
    emulated = bool(os.environ.get("FIRESTORE_EMULATOR_HOST"))
    if cfg.profile == "gcp" and not emulated and cfg.worker_service:
        return "cloud run"
    return None


# --- Cloud Run -------------------------------------------------------------------------------


_SESSION_LOCAL = threading.local()


def _session():
    session = getattr(_SESSION_LOCAL, "session", None)
    if session is None:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        session = AuthorizedSession(credentials)
        _SESSION_LOCAL.session = session
    return session


def _service_url(cfg: Settings) -> str:
    return (
        f"{RUN_API}/projects/{cfg.google_cloud_project}/locations/{cfg.region}"
        f"/services/{cfg.worker_service}"
    )


def _google_message(response) -> str:
    try:
        return str(response.json().get("error", {}).get("message", ""))
    except ValueError:
        return ""


def _fix_for(cfg: Settings, message: str) -> str:
    """What to grant, from the permission Google names in a 403."""
    if "artifactregistry" in message:
        return (
            "Cloud Run checks that whoever updates a service can pull its image: grant the API's "
            "service account roles/artifactregistry.reader on the image's repository."
        )
    if "iam.serviceAccounts.actAs" in message:
        return "Grant the API's account roles/iam.serviceAccountUser on the worker's account."
    if "run.services" in message:
        return f"Grant the API's service account roles/run.developer on {cfg.worker_service}."
    return "See infra/manual-setup.md, Comparing worker counts, for the grants."


def _refused(cfg: Settings, action: str, response) -> ScaleError:
    """A ScaleError carrying Google's own reason, which is also logged."""
    message = _google_message(response)
    log.warning(
        "cloud run admin api refused to %s %s: %s %s",
        action, cfg.worker_service, response.status_code, message,
    )  # fmt: skip
    if response.status_code == 403:
        return ScaleError(
            f"Cloud Run refused to {action} {cfg.worker_service}: {message or 'permission denied'} "
            f"{_fix_for(cfg, message)}",
            403,
        )
    status = 409 if response.status_code in (409, 412) else 502
    return ScaleError(
        f"Cloud Run Admin API answered {response.status_code} to {action} "
        f"{cfg.worker_service}: {message}"[:500],
        status,
    )


def _cloud_get(cfg: Settings, session=None, timeout: float = 5) -> dict:
    session = session or _session()
    response = session.get(_service_url(cfg), timeout=timeout)
    if response.status_code >= 400:
        raise _refused(cfg, "read", response)
    return response.json()


def manual_instances(service: dict) -> int | None:
    """The instance count when the service uses manual scaling (``gcloud run services update
    --scaling=N``), else None. At 0 Cloud Run answers every request "503 Service is disabled"."""
    scaling = service.get("scaling") or {}
    if str(scaling.get("scalingMode", "")).upper() != "MANUAL":
        return None
    return int(scaling.get("manualInstanceCount") or 0)


def cloud_setup(service: dict) -> dict:
    """The worker setup a run ran against, from a Cloud Run v2 Service resource."""
    template = service.get("template") or {}
    scaling = template.get("scaling") or {}
    low = int(scaling.get("minInstanceCount") or 0)
    high = int(scaling.get("maxInstanceCount") or 0) or None  # unset: Cloud Run's default
    manual = manual_instances(service)
    if manual is not None:
        # The revision's min and max are ignored while the service runs a fixed count.
        return {"platform": "cloud run", "min": manual, "max": manual, "manual": manual,
                "concurrency": int(template.get("maxInstanceRequestConcurrency") or 80),
                "workers": manual, "pinned": True}  # fmt: skip
    return {
        "platform": "cloud run",
        "min": low,
        "max": high,
        "concurrency": int(template.get("maxInstanceRequestConcurrency") or 80),
        # Pinned (min = max) is an exact count; otherwise the tier autoscales up to max.
        "workers": high,
        "pinned": bool(high) and low == high,
    }


def _cloud_scale(
    cfg: Settings, low: int, high: int | None, session=None, wait: float = 180
) -> None:
    """Set the worker template's min and max instances and wait for the new revision."""
    session = session or _session()
    service = _cloud_get(cfg, session)
    manual = manual_instances(service)
    if manual is not None:
        # Changing the revision's min and max does nothing while the service is in manual
        # scaling, and leaving that mode is the owner's call (it may be a deliberate pause).
        raise ScaleError(
            f"{cfg.worker_service} uses manual scaling with {manual} instance(s), so its min and"
            " max instances are ignored. Switch it back with: gcloud run services update"
            f" {cfg.worker_service} --region {cfg.region} --scaling=auto",
            409,
        )
    template = dict(service.get("template") or {})
    template.pop("revision", None)  # let Cloud Run name the new revision
    scaling = dict(template.get("scaling") or {})
    scaling["minInstanceCount"] = low
    if high:
        scaling["maxInstanceCount"] = high
    else:
        scaling.pop("maxInstanceCount", None)
    template["scaling"] = scaling
    # Read-modify-write of the whole resource: with or without the update mask, everything but
    # the scaling (ingress, traffic, env, secrets, image) goes back exactly as it was read. The
    # etag makes a concurrent change fail instead of being overwritten.
    # The service-level scaling block (manual mode, its count) is never sent back.
    body = {k: v for k, v in service.items() if k != "scaling"} | {"template": template}
    response = session.patch(
        _service_url(cfg),
        params={"updateMask": "template.scaling,template.revision"},
        data=json.dumps(body),
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    if response.status_code >= 400:
        raise _refused(cfg, "update", response)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(2)
        now = _cloud_get(cfg, session)
        state = (now.get("terminalCondition") or {}).get("state")
        if not now.get("reconciling") and state == "CONDITION_SUCCEEDED":
            return
        if not now.get("reconciling") and state == "CONDITION_FAILED":
            raise ScaleError("The new worker revision failed to become ready")
    raise ScaleError("The worker revision was not ready in time", 504)


# --- Docker Compose (local) ------------------------------------------------------------------


def _scaler(cfg: Settings, body: dict | None = None, timeout: float = 5) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        cfg.scaler_url.rstrip("/") + "/workers",
        data=data,
        headers={"Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        try:
            text = json.loads(text).get("error", text)
        except ValueError:
            pass
        raise ScaleError(text[:300] or f"scaler answered {exc.code}", 400) from exc
    except OSError as exc:
        raise ScaleError(f"The local scaler is not reachable ({type(exc).__name__})", 503) from exc


def _dns_count(host: str) -> int | None:
    """Running replicas of a compose service, from Docker's DNS (one address per container)."""
    try:
        return len({a[4][0] for a in socket.getaddrinfo(host, 8080, proto=socket.IPPROTO_TCP)})
    except OSError:
        return None


# --- Public ----------------------------------------------------------------------------------


def current(cfg: Settings) -> dict:
    """The worker setup right now. ``workers`` is None when it cannot be read."""
    kind = backend(cfg)
    try:
        if kind == "cloud run":
            return cloud_setup(_cloud_get(cfg))
        if kind == "docker compose":
            running = int(_scaler(cfg)["running"])
            return {"platform": "docker compose", "workers": running, "pinned": True}
    except ScaleError as exc:
        return {"platform": kind, "workers": None, "error": str(exc)}
    except Exception as exc:  # a run is still recorded when the setup cannot be read
        return {"platform": kind, "workers": None, "error": type(exc).__name__}
    if cfg.worker_host:
        count = _dns_count(cfg.worker_host)
        return {"platform": "docker compose", "workers": count, "pinned": count is not None}
    return {"platform": "in process" if cfg.profile == "local" else None, "workers": None}


def pin(cfg: Settings, store, workers: int) -> dict:
    """Run exactly ``workers`` workers; remember the earlier size so it can be restored."""
    if workers not in CHOICES:
        raise ScaleError(f"workers must be one of {', '.join(map(str, CHOICES))}", 400)
    kind = backend(cfg)
    if kind is None:
        raise ScaleError("This deployment cannot change its worker count", 400)
    before = current(cfg)
    if before.get("error"):
        raise ScaleError(before["error"], 403 if "refused" in before["error"] else 502)
    if kind == "cloud run":
        _cloud_scale(cfg, workers, workers)
    else:
        _scaler(cfg, {"workers": workers}, timeout=120)

    def remember(old):
        # A pin on top of a pin keeps the original size, which is what restore puts back.
        previous = (old or {}).get("previous") or before
        return {"previous": previous, "workers": workers, "at": time.time(), "backend": kind}

    store.mutate_meta(OVERRIDE, remember)
    return current(cfg)


def restore(cfg: Settings, store) -> dict | None:
    """Put back the size from before the first pin. Returns what was restored, or None."""
    override = store.meta(OVERRIDE) or {}
    previous = override.get("previous")
    if not previous:
        return None
    if backend(cfg) == "cloud run":
        _cloud_scale(cfg, int(previous.get("min") or 0), previous.get("max"))
    elif backend(cfg) == "docker compose" and previous.get("workers"):
        _scaler(cfg, {"workers": int(previous["workers"])}, timeout=120)
    store.mutate_meta(OVERRIDE, lambda _: {})
    return previous


def restore_if_stale(cfg: Settings, store, now: float | None = None) -> dict | None:
    """Safety net for /ops/sweep: undo a pin nobody restored within OVERRIDE_TTL."""
    override = store.meta(OVERRIDE) or {}
    if not override.get("previous"):
        return None
    if (now if now is not None else time.time()) - float(override.get("at", 0)) < OVERRIDE_TTL:
        return None
    return restore(cfg, store)

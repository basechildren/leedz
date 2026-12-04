"""Runtime configuration, failpoints, and shared Google HTTP/Storage helpers."""

import logging
import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("uvicorn.error")

FAILPOINTS = {"publish", "crash_mid_processing", "crash_after_send"}
_GCS_LOCK = threading.Lock()
_GCS_CLIENTS: dict[tuple[Any, str], Any] = {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    role: Literal["api", "worker"] = "api"
    profile: Literal["local", "gcp"] = "local"
    sqlite_path: Path = Path(".leadpulse/inquiries.sqlite")
    google_cloud_project: str = "leedz-local"
    task_topic: str = "leadpulse-tasks"
    handbook_bucket: str = ""
    handbook_prefix: str = "packets"
    llm_backend: Literal["fake", "gemini"] = "fake"
    gemini_model: str = ""
    delivery_mode: Literal["capture", "smtp", "gmail"] = "capture"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    manager_email: str = "manager@example.test"
    gmail_test_recipient: str = ""
    gmail_credentials_file: str = ""
    # Gmail push: users.watch publishes to this topic, whose push subscription calls /gmail/push.
    gmail_topic: str = "leadpulse-gmail-events"
    cache_mode: Literal["memory", "off", "redis"] = "memory"
    redis_url: str = "redis://localhost:6379/0"
    worker_threads: int = Field(default=1, ge=1, le=8)
    local_poll_seconds: float = Field(default=0.25, gt=0)
    # browser: an inquiry with a phone number (or "talk") waits for the prospect to talk to the
    # Gemini Live agent from the console before any email is sent.
    voice_mode: Literal["browser", "off"] = "off"
    voice_model: str = "gemini-live-2.5-flash-native-audio"
    voice_location: str = "us-central1"
    voice_project: str = ""  # Vertex AI project for Gemini Live; defaults to GOOGLE_CLOUD_PROJECT
    voice_name: str = ""
    voice_language: str = "en-US"
    voice_ring_seconds: float = Field(default=60, gt=0)
    # A Gemini Live connection lasts about 10 minutes, so a session wraps up before that.
    voice_max_call_seconds: float = Field(default=540, ge=60, le=570)
    git_sha: str = "dev"
    # Load test worker counts (scaling.py). Cloud: the worker's Cloud Run service and region.
    worker_service: str = "leadpulse-worker"
    region: str = "us-central1"
    # Local stack only: the dev scaler sidecar, and the compose service whose replicas to count.
    scaler_url: str = ""
    worker_host: str = ""
    # Seconds a worker's claim lasts (Cloud Run timeout is 100 s; e2e tests shorten it).
    lease_seconds: float = Field(default=120, gt=0)
    # Comma-separated fault-injection points for local failure tests.
    failpoints: str = ""
    # Local stack only: Gmail API base URL of a fake mailbox (leadpulse.fake_gmail).
    gmail_api_base: str = ""
    # Local stack only: folder of persona .eml files offered by the console.
    samples_dir: str = ""
    # Local stack only: Dependencies shown on the Status page, as "name=url" pairs.
    system_checks: str = ""
    # The Status page re-checks services when its last check is older than this (on demand only).
    status_interval_seconds: float = Field(default=10, gt=0)
    # Results in a new instance's first seconds are shown as "warming up" and open no incidents.
    status_grace_seconds: float = Field(default=60, ge=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def armed(cfg: Settings, name: str, source_id: str) -> bool:
    """True when failpoint ``name`` is enabled and the inquiry's source_id carries ``fp:<name>``."""
    enabled = {p.strip() for p in cfg.failpoints.split(",") if p.strip()}
    return name in FAILPOINTS and name in enabled and f"fp:{name}" in source_id


def crash(cfg: Settings, name: str, source_id: str) -> None:
    """Exit the process immediately (no cleanup) when an armed failpoint triggers."""
    if armed(cfg, name, source_id):
        log.warning("failpoint %s: exiting process", name)
        os._exit(1)


class GoogleBearerAuth(httpx.Auth):
    """Attach and refresh Google OAuth2 bearer credentials for ``httpx.Client``."""

    def __init__(self, credentials: Any) -> None:
        self._credentials = credentials
        self._request: Any = None

    def auth_flow(self, request: httpx.Request):
        if not self._credentials.valid or not self._credentials.token:
            if self._request is None:
                from google.auth.transport.requests import Request

                self._request = Request()
            self._credentials.refresh(self._request)
        request.headers["Authorization"] = f"Bearer {self._credentials.token}"
        response = yield request
        if response.status_code == 401:
            if self._request is None:
                from google.auth.transport.requests import Request

                self._request = Request()
            self._credentials.refresh(self._request)
            request.headers["Authorization"] = f"Bearer {self._credentials.token}"
            yield request


def google_http_client(credentials: Any, **kwargs: Any) -> httpx.Client:
    """Return an ``httpx.Client`` authenticated with Google OAuth credentials."""
    return httpx.Client(auth=GoogleBearerAuth(credentials), **kwargs)


def gcs_client(project: str):
    """Cached thread-safe Cloud Storage client per ``(Client class, project)``."""
    from google.cloud import storage

    key = (storage.Client, project)
    with _GCS_LOCK:
        client = _GCS_CLIENTS.get(key)
        if client is None:
            client = storage.Client(project=project)
            _GCS_CLIENTS[key] = client
        return client

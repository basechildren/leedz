"""Runtime configuration read from environment variables and an optional ``.env`` file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    role: Literal["api", "worker", "voice"] = "api"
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
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    voice_base_url: str = ""
    voice_mode: Literal["twilio", "simulated", "off"] = "twilio"
    voice_engine: Literal["live", "gather"] = "live"
    voice_model: str = "gemini-live-2.5-flash-native-audio"
    voice_location: str = "us-central1"
    voice_project: str = ""  # Vertex AI project for Gemini Live; defaults to GOOGLE_CLOUD_PROJECT
    voice_name: str = ""
    voice_ring_seconds: float = Field(default=60, gt=0)
    # Twilio's trial caps calls at 10 minutes, and a Gemini Live connection lasts about 10.
    voice_max_call_seconds: float = Field(default=540, ge=60, le=570)
    voice_allowed_numbers: str = ""
    git_sha: str = "dev"
    # Load test worker counts (scaling.py). Cloud: the worker's Cloud Run service and region.
    worker_service: str = "leadpulse-worker"
    region: str = "us-central1"
    # Local stack only: the dev scaler sidecar, and the compose service whose replicas to count.
    scaler_url: str = ""
    worker_host: str = ""
    # Seconds a worker's claim lasts (Cloud Run timeout is 100 s; e2e tests shorten it).
    lease_seconds: float = Field(default=120, gt=0)
    # Comma-separated fault-injection points for local failure tests (see failpoints.py).
    failpoints: str = ""
    # Local stack only: Gmail API base URL of a fake mailbox (scripts/fake_gmail.py).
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

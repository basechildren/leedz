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
    handbook_prefix: str = "handbooks/v1"
    llm_backend: Literal["fake", "gemini"] = "fake"
    gemini_model: str = ""
    delivery_mode: Literal["capture", "smtp", "gmail"] = "capture"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    manager_email: str = "manager@example.test"
    gmail_test_recipient: str = ""
    gmail_credentials_file: str = ""
    cache_mode: Literal["memory", "off", "redis"] = "memory"
    redis_url: str = "redis://localhost:6379/0"
    worker_threads: int = Field(default=1, ge=1, le=8)
    local_poll_seconds: float = Field(default=0.25, gt=0)
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    voice_base_url: str = ""
    voice_allowed_numbers: str = ""
    git_sha: str = "dev"


@lru_cache
def get_settings() -> Settings:
    return Settings()

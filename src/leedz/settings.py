from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    role: Literal["api", "worker"] = "api"
    google_cloud_project: str = "leedz-local"
    llm_backend: Literal["fake", "gemini"] = "fake"
    mail_backend: Literal["smtp", "gmail"] = "smtp"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    docstore: str = "local:./data"
    redis_url: str = "redis://localhost:6379/0"
    failpoints: str = ""  # Empty in prod, comma-separated list of failpoints in dev/test
    git_sha: str = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()

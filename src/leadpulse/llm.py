"""Shared Vertex AI Gemini structured-output client."""

import threading
from typing import Any

from pydantic import BaseModel

from leadpulse.config import Settings

_CLIENT_LOCK = threading.Lock()
_CLIENTS: dict[tuple[Any, str, int], Any] = {}


def _client(cfg: Settings, timeout_ms: int):
    from google import genai
    from google.genai import types

    cls = genai.Client
    key = (cls, cfg.google_cloud_project, timeout_ms)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = cls(
                vertexai=True,
                project=cfg.google_cloud_project,
                location="global",
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
            _CLIENTS[key] = client
        return client


def generate[Parsed: BaseModel](
    cfg: Settings, system: str, contents: str, schema: type[Parsed], timeout_ms: int = 20000
) -> Parsed:
    """Call Gemini with a JSON response schema and parse the result."""
    from google.genai import types

    if not cfg.gemini_model:
        raise ValueError("GEMINI_MODEL is required")
    client = _client(cfg, timeout_ms)
    result = client.models.generate_content(
        model=cfg.gemini_model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0,
        ),
    )
    return schema.model_validate_json(result.text or "{}")

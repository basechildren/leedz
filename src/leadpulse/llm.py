"""Shared Vertex AI Gemini structured-output client."""

from pydantic import BaseModel

from leadpulse.config import Settings


def generate[Parsed: BaseModel](
    cfg: Settings, system: str, contents: str, schema: type[Parsed], timeout_ms: int = 20000
) -> Parsed:
    """Call Gemini with a JSON response schema and parse the result."""
    from google import genai
    from google.genai import types

    if not cfg.gemini_model:
        raise ValueError("GEMINI_MODEL is required")
    with genai.Client(
        vertexai=True,
        project=cfg.google_cloud_project,
        location="global",
        http_options=types.HttpOptions(timeout=timeout_ms),
    ) as client:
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

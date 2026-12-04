"""Property photo validation and binary storage (local disk or Cloud Storage)."""

import re
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from leadpulse.config import Settings

MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
PHOTOS_PER_REPLY = 3

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]


class Photo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^[a-f0-9]{12,32}$")
    name: Short = ""
    caption: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    content_type: str = Field(pattern=r"^image/(jpeg|png|webp)$")
    size: int = Field(default=0, ge=0)
    at: float = 0


def photo_kind(data: bytes) -> str | None:
    """Detect JPEG/PNG/WebP from magic bytes; never trust the client Content-Type."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def new_photo(name: str, caption: str, data: bytes) -> Photo:
    kind = photo_kind(data)
    if kind is None:
        raise ValueError("Upload a JPEG, PNG or WebP image")
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("Photos can be at most 5 MB")
    clean = re.sub(r"[^\w. -]+", "", name)[:60] or "photo"
    return Photo(
        id=uuid.uuid4().hex[:16],
        name=clean,
        caption=caption[:120],
        content_type=kind,
        size=len(data),
        at=time.time(),
    )


def photo_path(prop: str, photo: Photo) -> str:
    return f"properties/{prop}/photos/{photo.id}.{PHOTO_TYPES[photo.content_type]}"


def _local_dir(cfg: Settings) -> Path:
    return Path(cfg.sqlite_path).parent / "photos"


_STORAGE_LOCK = threading.Lock()
_STORAGE_CLIENTS: dict[tuple[Any, str], Any] = {}


def _blob(cfg: Settings, path: str):
    from google.cloud import storage

    key = (storage.Client, cfg.google_cloud_project)
    with _STORAGE_LOCK:
        client = _STORAGE_CLIENTS.get(key)
        if client is None:
            client = storage.Client(project=cfg.google_cloud_project)
            _STORAGE_CLIENTS[key] = client
    return client.bucket(cfg.handbook_bucket).blob(path)


def write_photo(cfg: Settings, prop: str, photo: Photo, data: bytes) -> None:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        _blob(cfg, path).upload_from_string(data, content_type=photo.content_type, timeout=30)
        return
    target = _local_dir(cfg) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def read_photo(cfg: Settings, prop: str, photo: Photo) -> bytes:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        return _blob(cfg, path).download_as_bytes(timeout=15)
    return (_local_dir(cfg) / path).read_bytes()


def delete_photo(cfg: Settings, prop: str, photo: Photo) -> None:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        from google.api_core.exceptions import NotFound

        try:
            _blob(cfg, path).delete(timeout=15)
        except NotFound:
            pass
        return
    (_local_dir(cfg) / path).unlink(missing_ok=True)

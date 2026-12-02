"""Handbook retrieval: load a property's PDF and pull the cited policy text for each topic.

PDFs come from Cloud Storage when HANDBOOK_BUCKET is set, otherwise from the copies bundled in
``leadpulse/handbooks``. Parsed evidence is cached in process memory or in Redis, keyed by the PDF
content hash so a new handbook version is never served stale.
"""

import hashlib
import io
import json
from pathlib import Path

from pypdf import PdfReader

from leadpulse.config import Settings
from leadpulse.models import INTENTS, PROPERTIES, Property


class Handbook:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.cache = None
        self._pdfs: dict[str, bytes] = {}
        self._evidence: dict[str, dict] = {}
        if cfg.cache_mode == "redis":
            from redis import Redis

            self.cache = Redis.from_url(
                cfg.redis_url, socket_connect_timeout=0.3, socket_timeout=0.3
            )

    def pdf(self, prop: Property) -> bytes:
        if prop not in self._pdfs:
            self._pdfs[prop] = self._load(prop)
        return self._pdfs[prop]

    def _load(self, prop: Property) -> bytes:
        if self.cfg.handbook_bucket:
            from google.cloud import storage

            blob = (
                storage.Client(project=self.cfg.google_cloud_project)
                .bucket(self.cfg.handbook_bucket)
                .blob(f"{self.cfg.handbook_prefix}/{prop}.pdf")
            )
            return blob.download_as_bytes(timeout=12)
        return (Path(__file__).parent / "handbooks" / f"{prop}.pdf").read_bytes()

    def read(self, prop: Property) -> dict:
        data = self.pdf(prop)
        lines = (PdfReader(io.BytesIO(data)).pages[1].extract_text() or "").splitlines()
        version = hashlib.sha256(data).hexdigest()[:12]
        return {
            label: {
                "page": 2,
                "quote": lines[lines.index(label) + 1],
                "document": PROPERTIES[prop] + " resident handbook",
                "url": f"/api/handbooks/{prop}#page=2",
                "version": version,
            }
            for label in INTENTS
        }

    def memory(self, prop: Property) -> dict:
        if prop not in self._evidence:
            self._evidence[prop] = self.read(prop)
        return self._evidence[prop]

    def evidence(self, prop: Property) -> dict:
        if self.cfg.cache_mode == "memory":
            return self.memory(prop)
        if self.cache is None:
            return self.read(prop)
        from redis.exceptions import RedisError

        key = "leadpulse:v1:" + prop + ":" + hashlib.sha256(self.pdf(prop)).hexdigest()
        try:
            entry = self.cache.get(key)
            if isinstance(entry, (bytes, str)):
                return json.loads(entry)
        except RedisError, ValueError:
            pass
        data = self.read(prop)
        try:
            self.cache.setex(key, 3600, json.dumps(data))
        except RedisError:
            pass
        return data

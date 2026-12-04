"""BM25S search over each property's lease packet (built by scripts/make_packets.py), with
citations such as "Aspen Court Residential Lease, p. 3, §14 Pets".
"""

import hashlib
import json
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import bm25s

from leadpulse.config import Settings
from leadpulse.models import Property
from leadpulse.normalization import normalize_question

STOPWORDS = frozenset(
    "a about after an and are at be before by can could do does for from get give gives have how "
    "i if in is it "
    "long many me much my of on or our per policy policies rule rules the there this to we what "
    "when where which will with "
    "would you your".split()
)
PACKETS = Path(__file__).parent / "packets"
TITLE_BONUS = 1.0
RESULT_TTL_SECONDS = 3600
MEMORY_RESULT_LIMIT = 1024


def tokenize(text: str) -> list[str]:
    """Lower-case words without stopwords, with light folds (cats -> cat, entering -> enter)."""
    tokens = []
    for word in re.findall(r"[a-z0-9$]+", text.lower()):
        if word in STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        elif len(word) > 5 and word.endswith("ing"):
            word = word[:-3]  # entering -> enter, painting -> paint
        tokens.append(word)
    return tokens


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    property_id: str
    document: str
    document_slug: str
    page: int
    section: str  # section title, e.g. "Pets"
    section_number: str  # e.g. "14", "6F", "A2", or "" for the application
    text: str
    version: str

    @property
    def url(self) -> str:
        return f"/api/documents/{self.property_id}/{self.document_slug}#page={self.page}"

    @property
    def citation(self) -> str:
        where = f"§{self.section_number} {self.section}" if self.section_number else self.section
        return f"{self.document}, p. {self.page}, {where}"

    @property
    def tokens(self) -> list[str]:
        # The section title counts twice: "14. PETS" is the strongest signal of what a clause is.
        return tokenize(self.section) * 2 + tokenize(self.text)


def document_version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def chunks_from_manifest(prop: str, manifest: dict) -> list[Chunk]:
    chunks = []
    for doc in manifest["documents"]:
        for number, clause in enumerate(doc["chunks"], 1):
            chunk_id = f"{prop}:{doc['slug']}:{doc['version']}:p{clause['page']}:c{number}"
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    property_id=prop,
                    document=doc["title"],
                    document_slug=doc["slug"],
                    page=clause["page"],
                    section=clause["title"],
                    section_number=clause["section"],
                    text=clause["text"],
                    version=doc["version"],
                )
            )
    return chunks


def packet_version(manifest: dict) -> str:
    joined = "".join(d["version"] for d in manifest["documents"])
    return hashlib.sha256(joined.encode()).hexdigest()[:12]


class ChunkIndex:
    """BM25S search over chunks with section-title overlap boosting."""

    def __init__(self, chunks: Sequence[Chunk], version: str = ""):
        self.version = version
        self.chunks = list(chunks)
        corpus = [c.tokens for c in self.chunks]
        self.vocabulary = frozenset(t for tokens in corpus for t in tokens)
        self.bm25 = bm25s.BM25() if corpus else None
        if self.bm25 is not None:
            self.bm25.index(corpus, show_progress=False)

    def search(
        self,
        query: str,
        k: int,
        extra_bonus: Callable[[Chunk], float] | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> list[dict]:
        tokens = [t for t in tokenize(normalize_question(query)) if t in self.vocabulary]
        if not tokens or self.bm25 is None:
            return []
        wide = min(max(k * 4, 12), len(self.chunks))
        ids, scores = self.bm25.retrieve([tokens], k=wide, show_progress=False)
        asked = set(tokens)
        ranked = []
        for i, score in zip(ids[0], scores[0], strict=True):
            if score <= 0:
                continue
            chunk = self.chunks[int(i)]
            # BM25 alone fails on words that appear in nearly every clause: on the month-to-month
            # agreement "rent" is everywhere, so "How much is rent?" scored below MIN_SCORE. A
            # clause whose title the question names gets a bonus: the share of the title's words
            # used (1.0 for "Rent", 0.5 for "Rent Notices"), so the Rent clause ranks first.
            title = set(tokenize(chunk.section))
            bonus = TITLE_BONUS * len(asked & title) / len(title) if title else 0.0
            if extra_bonus is not None:
                bonus += extra_bonus(chunk)
            ranked.append((float(score) + bonus, chunk))
        ranked.sort(key=lambda pair: -pair[0])
        suffix = extra_fields or {}
        return [
            {
                **asdict(chunk),
                "url": chunk.url,
                "citation": chunk.citation,
                "score": round(score, 4),
                **suffix,
            }
            for score, chunk in ranked[:k]
        ]


class PropertyIndex(ChunkIndex):
    """BM25S index built from one property's packet manifest."""

    @classmethod
    def build(cls, prop: str, manifest: dict) -> PropertyIndex:
        return cls(chunks_from_manifest(prop, manifest), packet_version(manifest))


class Handbook:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.cache = None
        self._manifests: dict[str, dict] = {}
        self._pdfs: dict[tuple[str, str], bytes] = {}
        self._indexes: dict[tuple[str, str], PropertyIndex] = {}
        self._results: dict[str, list[dict]] = {}
        self._storage_lock = threading.Lock()
        self._storage_key: tuple[Any, str] | None = None
        self._storage_client: Any = None
        if cfg.cache_mode == "redis":
            from redis import Redis

            self.cache = Redis.from_url(
                cfg.redis_url, socket_connect_timeout=0.3, socket_timeout=0.3
            )

    def _storage(self):
        from google.cloud import storage

        key = (storage.Client, self.cfg.google_cloud_project)
        with self._storage_lock:
            if self._storage_client is None or self._storage_key != key:
                self._storage_client = storage.Client(project=self.cfg.google_cloud_project)
                self._storage_key = key
            return self._storage_client

    def _read(self, prop: str, name: str) -> bytes:
        if self.cfg.handbook_bucket:
            blob = (
                self._storage()
                .bucket(self.cfg.handbook_bucket)
                .blob(f"{self.cfg.handbook_prefix}/{prop}/{name}")
            )
            return blob.download_as_bytes(timeout=12)
        return (PACKETS / prop / name).read_bytes()

    def manifest(self, prop: Property) -> dict:
        if prop not in self._manifests:
            self._manifests[prop] = json.loads(self._read(prop, "manifest.json"))
        return self._manifests[prop]

    def document(self, prop: Property, slug: str) -> bytes:
        """A packet PDF, checked against the version its chunks were built for."""
        key = (prop, slug)
        if key not in self._pdfs:
            doc = next((d for d in self.manifest(prop)["documents"] if d["slug"] == slug), None)
            if doc is None:
                raise KeyError(slug)
            data = self._read(prop, doc["file"])
            # Chunks quote a specific build of each PDF; a mismatch would cite pages that moved.
            if document_version(data) != doc["version"]:
                raise ValueError(
                    f"{prop}/{doc['file']} does not match its manifest; rebuild packets"
                )
            self._pdfs[key] = data
        return self._pdfs[key]

    def index(self, prop: Property) -> PropertyIndex:
        manifest = self.manifest(prop)
        if self.cfg.cache_mode == "off":
            return PropertyIndex.build(prop, manifest)
        key = (prop, packet_version(manifest))
        if key not in self._indexes:
            self._indexes[key] = PropertyIndex.build(prop, manifest)
        return self._indexes[key]

    def chunks(self, prop: Property) -> list[Chunk]:
        return self.index(prop).chunks

    def search(self, prop: Property, query: str, k: int = 3) -> list[dict]:
        # Results are cached per packet version, so rebuilding the packets can never serve a
        # stale citation. Redis being down only costs a fresh search, never a failed inquiry.
        if self.cfg.cache_mode == "off":
            return self.index(prop).search(query, k)
        version = packet_version(self.manifest(prop))
        normalised = " ".join(tokenize(normalize_question(query)))
        digest = hashlib.sha256(normalised.encode()).hexdigest()[:16]
        key = f"leadpulse:v4:{prop}:{version}:{digest}:k{k}"
        if self.cfg.cache_mode == "memory":
            if key not in self._results:
                if len(self._results) >= MEMORY_RESULT_LIMIT:
                    self._results.clear()
                self._results[key] = self.index(prop).search(query, k)
            return self._results[key]
        if self.cache is None:
            return self.index(prop).search(query, k)
        from redis.exceptions import RedisError

        try:
            entry = self.cache.get(key)
            if isinstance(entry, (bytes, str)):
                return json.loads(entry)
        except RedisError, ValueError:
            pass
        hits = self.index(prop).search(query, k)
        try:
            self.cache.set(key, json.dumps(hits), ex=RESULT_TTL_SECONDS)
        except RedisError:
            pass
        return hits

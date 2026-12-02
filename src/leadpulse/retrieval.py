"""Handbook retrieval: page-aware chunks and a versioned BM25S index per property.

1. ``pdf`` loads a property's handbook from Cloud Storage (``HANDBOOK_BUCKET``) or from the copies
   bundled in ``leadpulse/handbooks``.
2. ``chunk_pdf`` turns each page into chunks: a heading line followed by its paragraph. Every chunk
   keeps its id, property, document name, page number and the document version (content hash).
3. ``index`` builds one BM25S index per property and document version. It is kept in process, so
   a worker parses and indexes each handbook once (unless ``CACHE_MODE=off``).
4. ``search`` normalizes the question (``normalization``) and returns the top-k chunks with
   scores. Results are cached in process
   memory or in Redis, keyed by property, document version and normalised query; if Redis is
   unreachable the search simply runs again.

Only the selected property's index is ever searched, so a citation can never come from another
property's handbook.
"""

import hashlib
import io
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import bm25s
from pypdf import PdfReader

from leadpulse.config import Settings
from leadpulse.models import PROPERTIES, Property
from leadpulse.normalization import normalize_question

STOPWORDS = frozenset(
    "a about an and are at be by can could do does for from have how i if in is it me my of "
    "on or our per the there this to we what when where which will with would you your".split()
)
RESULT_TTL_SECONDS = 3600
MEMORY_RESULT_LIMIT = 1024


def tokenize(text: str) -> list[str]:
    """Lower-case words without stopwords, with a light plural fold (cats -> cat)."""
    tokens = []
    for word in re.findall(r"[a-z0-9$]+", text.lower()):
        if word in STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.append(word)
    return tokens


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    property_id: str
    document: str
    page: int
    section: str
    text: str
    version: str

    @property
    def url(self) -> str:
        return f"/api/handbooks/{self.property_id}#page={self.page}"

    @property
    def tokens(self) -> list[str]:
        return tokenize(self.section + " " + self.text)


def document_version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def chunk_pdf(prop: Property, data: bytes) -> list[Chunk]:
    """Split each page into heading + paragraph chunks (see scripts/make_handbooks.py)."""
    version = document_version(data)
    document = PROPERTIES[prop] + " resident handbook"
    chunks: list[Chunk] = []
    for page_no, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1):
        heading = ""
        paragraph: list[str] = []
        for line in (page.extract_text() or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if not paragraph and not re.search(r"[.!?;:]$", line):
                heading = line
                continue
            paragraph.append(line)
            if line.endswith((".", "!", "?")):
                text = " ".join(paragraph)
                chunk_id = f"{prop}:{version}:p{page_no}:c{len(chunks) + 1}"
                chunks.append(Chunk(chunk_id, prop, document, page_no, heading, text, version))
                paragraph = []
        if paragraph:
            text = " ".join(paragraph)
            chunk_id = f"{prop}:{version}:p{page_no}:c{len(chunks) + 1}"
            chunks.append(Chunk(chunk_id, prop, document, page_no, heading, text, version))
    return chunks


@dataclass
class PropertyIndex:
    version: str
    chunks: list[Chunk]
    bm25: bm25s.BM25
    vocabulary: frozenset[str]

    @classmethod
    def build(cls, prop: Property, data: bytes) -> PropertyIndex:
        chunks = chunk_pdf(prop, data)
        corpus = [c.tokens for c in chunks]
        bm25 = bm25s.BM25()
        bm25.index(corpus, show_progress=False)
        vocabulary = frozenset(t for tokens in corpus for t in tokens)
        return cls(document_version(data), chunks, bm25, vocabulary)

    def search(self, query: str, k: int) -> list[dict]:
        tokens = [t for t in tokenize(normalize_question(query)) if t in self.vocabulary]
        if not tokens:
            return []
        k = min(k, len(self.chunks))
        ids, scores = self.bm25.retrieve([tokens], k=k, show_progress=False)
        hits = []
        for i, score in zip(ids[0], scores[0], strict=True):
            if score <= 0:
                continue
            chunk = self.chunks[int(i)]
            hits.append({**asdict(chunk), "url": chunk.url, "score": round(float(score), 4)})
        return hits


class Handbook:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.cache = None
        self._pdfs: dict[str, bytes] = {}
        self._indexes: dict[tuple[str, str], PropertyIndex] = {}
        self._results: dict[str, list[dict]] = {}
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

    def index(self, prop: Property) -> PropertyIndex:
        data = self.pdf(prop)
        if self.cfg.cache_mode == "off":
            return PropertyIndex.build(prop, data)
        key = (prop, document_version(data))
        if key not in self._indexes:
            self._indexes[key] = PropertyIndex.build(prop, data)
        return self._indexes[key]

    def chunks(self, prop: Property) -> list[Chunk]:
        return self.index(prop).chunks

    def search(self, prop: Property, query: str, k: int = 3) -> list[dict]:
        if self.cfg.cache_mode == "off":
            return self.index(prop).search(query, k)
        version = document_version(self.pdf(prop))
        normalised = " ".join(tokenize(normalize_question(query)))
        digest = hashlib.sha256(normalised.encode()).hexdigest()[:16]
        key = f"leadpulse:v2:{prop}:{version}:{digest}:k{k}"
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

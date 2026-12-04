"""Both stores atomically transform one inquiry, including its embedded outbox and deliveries."""

import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

Record = dict[str, Any]
Change = Callable[[Record | None], Record | None]


class Store(Protocol):
    def mutate(self, key: str, change: Change) -> Record | None: ...
    def get(self, key: str) -> Record | None: ...
    def recent(self, limit: int) -> list[Record]: ...
    def pending(self, limit: int) -> list[Record]: ...
    def by_state(self, state: str, limit: int) -> list[Record]: ...
    def by_load_run(self, run: str, limit: int) -> list[Record]: ...
    def delete_load_run(self, run: str) -> int: ...
    def beat(self, name: str) -> None: ...
    def meta(self, name: str) -> Record | None: ...
    def mutate_meta(self, name: str, change: Change) -> Record | None: ...
    def last_beat(self, name: str) -> float | None: ...


class SQLiteStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS leads (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS beats (name TEXT PRIMARY KEY, t REAL NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, data TEXT NOT NULL)"
            )  # noqa: E501
            for field in ("created", "outbox", "state"):
                db.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{field} "
                    f"ON leads(json_extract(data,'$.{field}'))"
                )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def mutate(self, key: str, change: Change) -> Record | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM leads WHERE id=?", (key,)).fetchone()
            old = json.loads(row[0]) if row else None
            new = change(old)
            if new is not None:
                db.execute("INSERT OR REPLACE INTO leads VALUES (?, ?)", (key, json.dumps(new)))
            return new if new is not None else old

    def get(self, key: str) -> Record | None:
        with self.connect() as db:
            row = db.execute("SELECT data FROM leads WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def recent(self, limit: int) -> list[Record]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT data FROM leads ORDER BY json_extract(data,'$.created') DESC LIMIT ?",
                (limit,),
            )
            return [json.loads(s[0]) for s in rows]

    def pending(self, limit: int) -> list[Record]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT data FROM leads WHERE json_extract(data,'$.outbox')='pending' "
                "ORDER BY rowid LIMIT ?",
                (limit,),
            )
            return [json.loads(s[0]) for s in rows]

    def by_state(self, state: str, limit: int) -> list[Record]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT data FROM leads WHERE json_extract(data,'$.state')=? "
                "ORDER BY rowid LIMIT ?",
                (state, limit),
            )
            return [json.loads(s[0]) for s in rows]

    def by_load_run(self, run: str, limit: int) -> list[Record]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT data FROM leads WHERE json_extract(data,'$.input.load_run')=? LIMIT ?",
                (run, limit),
            )
            return [json.loads(s[0]) for s in rows]

    def delete_load_run(self, run: str) -> int:
        """Delete the inquiries tagged with this load run, and nothing else."""
        if not run:
            return 0
        with self.connect() as db:
            cursor = db.execute(
                "DELETE FROM leads WHERE json_extract(data,'$.input.load_run')=?", (run,)
            )
            return cursor.rowcount

    def beat(self, name: str) -> None:
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO beats VALUES (?, ?)", (name, time.time()))

    def last_beat(self, name: str) -> float | None:
        with self.connect() as db:
            row = db.execute("SELECT t FROM beats WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def meta(self, name: str) -> Record | None:
        with self.connect() as db:
            row = db.execute("SELECT data FROM meta WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def mutate_meta(self, name: str, change: Change) -> Record | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM meta WHERE name=?", (name,)).fetchone()
            old = json.loads(row[0]) if row else None
            new = change(old)
            if new is not None:
                db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, json.dumps(new)))
            return new if new is not None else old


class FirestoreStore:
    def __init__(self, project: str):
        from google.cloud import firestore

        self.db = firestore.Client(project=project)
        self.collection = self.db.collection("leadpulse_inquiries")
        self.beats = self.db.collection("leadpulse_heartbeats")
        self.meta_docs = self.db.collection("leadpulse_meta")

    def mutate(self, key: str, change: Change) -> Record | None:
        return self._transact(self.collection.document(key), change)

    def _transact(self, ref, change: Change) -> Record | None:
        from google.cloud import firestore

        @firestore.transactional
        def write(tx):
            old = ref.get(transaction=tx).to_dict()
            new = change(old)
            if new is not None:
                tx.set(ref, new)
            return new if new is not None else old

        return write(self.db.transaction())

    def get(self, key: str) -> Record | None:
        return self.collection.document(key).get().to_dict()

    def recent(self, limit: int) -> list[Record]:
        query = self.collection.order_by("created", direction="DESCENDING").limit(limit)
        return [d for s in query.stream() if (d := s.to_dict()) is not None]

    def pending(self, limit: int) -> list[Record]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self.collection.where(filter=FieldFilter("outbox", "==", "pending")).limit(limit)
        return [d for s in query.stream() if (d := s.to_dict()) is not None]

    def by_state(self, state: str, limit: int) -> list[Record]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self.collection.where(filter=FieldFilter("state", "==", state)).limit(limit)
        return [d for s in query.stream() if (d := s.to_dict()) is not None]

    def by_load_run(self, run: str, limit: int) -> list[Record]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self.collection.where(filter=FieldFilter("input.load_run", "==", run)).limit(limit)
        return [d for s in query.stream() if (d := s.to_dict()) is not None]

    def delete_load_run(self, run: str, batch: int = 400) -> int:
        """Delete the inquiries tagged with this load run, in batches. Each document's tag is
        checked again before it is deleted, so an untagged (real) inquiry is never touched."""
        from google.cloud.firestore_v1.base_query import FieldFilter

        if not run:
            return 0
        deleted = 0
        while True:
            query = self.collection.where(filter=FieldFilter("input.load_run", "==", run))
            snaps = [
                s
                for s in query.limit(batch).stream()
                if ((s.to_dict() or {}).get("input") or {}).get("load_run") == run
            ]
            if not snaps:
                return deleted
            writes = self.db.batch()
            for snap in snaps:
                writes.delete(snap.reference)
            writes.commit()
            deleted += len(snaps)

    def beat(self, name: str) -> None:
        self.beats.document(name).set({"t": time.time()})

    def last_beat(self, name: str) -> float | None:
        data = self.beats.document(name).get(timeout=2).to_dict()
        return data["t"] if data else None

    def meta(self, name: str) -> Record | None:
        return self.meta_docs.document(name).get(timeout=5).to_dict()

    def mutate_meta(self, name: str, change: Change) -> Record | None:
        return self._transact(self.meta_docs.document(name), change)

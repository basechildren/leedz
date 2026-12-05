"""Inquiry workflow: idempotent intake with an outbox, dispatch to the queue, processing
fenced by an expiring claim, follow-ups, callbacks, and voice-call handoff.
"""

import hashlib
import json
import logging
import time
from functools import cached_property

from leadpulse import photos as photo_store
from leadpulse import profiles
from leadpulse.answering import analyze, rule_kind
from leadpulse.config import Settings, armed, crash
from leadpulse.delivery import (
    CALLBACK_REVIEW,
    follow_up,
    is_settled,
    messages,
    open_items,
    send,
)
from leadpulse.models import TERMINAL, Busy, Conflict, Inquiry, NotFound
from leadpulse.photos import Photo
from leadpulse.profiles import ProfileStore
from leadpulse.retrieval import Handbook
from leadpulse.storage import FirestoreStore, SQLiteStore, Store

log = logging.getLogger("uvicorn.error")
MAX_ATTEMPTS = 5


class Workflow:
    def __init__(self, cfg: Settings, store: Store | None = None):
        self.cfg = cfg
        self.store = store or (
            FirestoreStore(cfg.google_cloud_project)
            if cfg.profile == "gcp"
            else SQLiteStore(cfg.sqlite_path)
        )
        self.book = Handbook(cfg)
        self.profiles = ProfileStore(cfg, self.store, self.book)

    @cached_property
    def publisher(self):
        from google.cloud import pubsub_v1

        return pubsub_v1.PublisherClient()

    # --- Intake & outbox ----------------------------------------------------------------------

    def accept(self, req: Inquiry, extra: dict | None = None):
        return self.accept_new(req, extra)[0]

    def accept_new(self, req: Inquiry, extra: dict | None = None) -> tuple[dict, bool]:
        """Store the inquiry idempotently and return ``(record, created)``.

        ``extra`` holds fields stored in the same write (such as Gmail intake timing), so
        nothing reading the record after task dispatch misses them.
        """
        key = hashlib.sha256(req.source_id.encode()).hexdigest()[:32]
        # Omit unset optional fields so legacy inquiries compare equal on replay.
        omit = {k for k in ("load_run", "name", "budget", "move_in") if getattr(req, k) is None}
        payload = req.model_dump(exclude=omit or None)
        created = False

        def create(old):
            nonlocal created
            created = old is None  # Firestore may rerun this callback.
            if old:
                if old["input"] != payload:
                    raise Conflict("This source ID already belongs to a different submission")
                missing = {k: v for k, v in (extra or {}).items() if k not in old}
                return {**old, **missing} if missing else None
            return {
                "id": key,
                "input": payload,
                "state": "RECEIVED",
                "created": time.time(),
                "completed": None,
                "outbox": "pending",
                "generation": 0,
                "lease_until": 0,
                "deliveries": {},
                "result": None,
                **(extra or {}),
            }

        record = self.store.mutate(key, create)
        assert record is not None
        return record, created

    def dispatch(self, record, from_sweep: bool = False):
        """Publish an accepted inquiry's outbox message to Pub/Sub and mark it dispatched."""
        if record["outbox"] != "pending" or self.cfg.profile != "gcp":
            return
        key = record["id"]
        if not from_sweep and armed(self.cfg, "publish", record["input"]["source_id"]):
            raise RuntimeError("failpoint publish")
        topic = self.publisher.topic_path(self.cfg.google_cloud_project, self.cfg.task_topic)
        self.publisher.publish(topic, json.dumps({"id": key, "v": 1}).encode()).result(timeout=8)

        def sent(old):
            if old and old["outbox"] == "pending":
                return {**old, "outbox": "dispatched", "dispatched": time.time()}
            return None

        self.store.mutate(key, sent)

    def try_dispatch(self, record, from_sweep: bool = False) -> bool:
        try:
            self.dispatch(record, from_sweep)
        except Exception as exc:
            log.warning("publish deferred inquiry=%s error=%s", record["id"], type(exc).__name__)
            return False
        return True

    def sweep(self) -> int:
        """Republish pending outbox entries (cloud) or process pending items (local)."""
        if self.cfg.voice_mode == "browser":
            self.expire_calls()
        count = 0
        for row in self.store.pending(100):
            if self.cfg.profile == "gcp":
                count += int(self.try_dispatch(row, from_sweep=True))
            else:
                try:
                    self.process(row["id"])
                    count += 1
                except Busy:
                    continue
        return count

    # --- Worker claim & execution -------------------------------------------------------------

    def reply_photos(self, record: dict, result: dict) -> list[Photo]:
        """Photos to attach to the prospect's email (analysis picks, or call-promised photos)."""
        picked = [Photo(**p) for p in result.get("photos") or []]
        if picked:
            return picked
        turns = (record.get("call") or {}).get("turns", [])
        if any(a.get("source") == "photos" for t in turns for a in t["answers"]):
            prop = record["input"]["property_id"]
            return self.profiles.get(prop).photos[: photo_store.PHOTOS_PER_REPLY]
        return []

    def call_documents(self, record: dict) -> list[tuple[str, str, bytes]]:
        """The lease packet's PDFs when the prospect asked for them during Talk to an agent."""
        if not (record.get("call") or {}).get("documents"):
            return []
        prop = record["input"]["property_id"]
        return [
            (doc["file"], "application/pdf", self.book.document(prop, doc["slug"]))
            for doc in self.book.manifest(prop)["documents"]
        ]

    def photo_files(self, prop: str, photos: list[Photo], cfg) -> list[tuple[str, str, bytes]]:
        """(file name, content type, bytes) for each photo; capture mode reads nothing."""
        if cfg.delivery_mode == "capture":
            return []
        out = []
        for photo in photos:
            ext = photo_store.PHOTO_TYPES[photo.content_type]
            name = photo.name or f"photo-{photo.id}"
            if not name.lower().endswith((f".{ext}", ".jpeg" if ext == "jpg" else f".{ext}")):
                name = f"{name}.{ext}"
            out.append((name, photo.content_type, photo_store.read_photo(self.cfg, prop, photo)))
        return out

    def process(self, key: str):
        """Claim an inquiry with a lease, analyze it, park for voice if enabled, and send mail."""

        def claim(old):
            if old is None or old["state"] in TERMINAL or old["state"] == "CALLING":
                return None
            if old["lease_until"] > time.time():
                raise Busy("An active worker owns this inquiry")
            if old["generation"] >= MAX_ATTEMPTS:
                return {**old, "state": "FAILED", "outbox": "done", "completed": time.time()}
            return {
                **old,
                "state": "PROCESSING",
                "generation": old["generation"] + 1,
                "claimed": time.time(),
                "lease_until": time.time() + self.cfg.lease_seconds,
            }

        record = self.store.mutate(key, claim)
        if not record or record["state"] in TERMINAL or record["state"] == "CALLING":
            return record
        generation = record["generation"]

        def save(changes):
            def update(old):
                if (
                    not old
                    or old["generation"] != generation
                    or old["state"] != "PROCESSING"
                    or old["lease_until"] <= time.time()
                ):
                    raise Busy("Worker claim has expired")
                return {**old, **changes}

            return self.store.mutate(key, update)

        # Load-test inquiries never spend model credits, never ring voice, and only capture email.
        load = bool(record["input"].get("load_run"))
        cfg = (
            self.cfg.model_copy(update={"llm_backend": "fake", "delivery_mode": "capture"})
            if load
            else self.cfg
        )
        try:
            result = record["result"] or self.analyze(Inquiry(**record["input"]), cfg)
            source = record["input"]["source_id"]
            needs_voice = not load and self.call_first_needed(record)
            failpoint_armed = generation == 1 and (
                armed(self.cfg, "crash_mid_processing", source)
                or armed(self.cfg, "crash_after_send", source)
            )
            capture_fast = (
                cfg.delivery_mode == "capture"
                and not needs_voice
                and not failpoint_armed
                and not (record.get("call") or {}).get("documents")
                and all(
                    deliveries_item.get("status") != "IN_PROGRESS"
                    for deliveries_item in record["deliveries"].values()
                )
            )
            if not capture_fast:
                save({"result": result})
                if generation == 1:
                    crash(self.cfg, "crash_mid_processing", source)
                parked = None if load else self.call_first(record, save)
                if parked:
                    log.info("inquiry=%s generation=%d state=CALLING", key, generation)
                    return parked

            deliveries = record["deliveries"].copy()
            photos = self.reply_photos(record, result)
            outgoing = list(messages(record, result, cfg).items())
            pending_changes: dict = {"result": result} if capture_fast else {}
            for idx, (role, (recipient, subject, body)) in enumerate(outgoing):
                is_last = idx == len(outgoing) - 1
                prior = deliveries.get(role, {})
                if prior.get("status") == "IN_PROGRESS":
                    deliveries[role] = {
                        **prior,
                        "status": "REVIEW",
                        "reason": "Previous send outcome unknown",
                    }
                    if not is_last:
                        save({"deliveries": deliveries})
                    continue
                if prior:
                    continue
                delivery = {
                    "recipient": recipient,
                    "subject": subject,
                    "body": body,
                    "mode": cfg.delivery_mode,
                    "status": "IN_PROGRESS",
                    "started": time.time(),
                }
                attach = photos if role == "prospect" else []
                if attach:
                    delivery["attachments"] = [{"id": p.id, "name": p.name} for p in attach]
                deliveries[role] = delivery
                if not capture_fast:
                    save({"deliveries": deliveries})
                docs = self.call_documents(record) if role == "prospect" else []
                if docs:
                    delivery["documents"] = [name for name, _, _ in docs]
                    save({"deliveries": {**deliveries, role: delivery}})
                try:
                    files = self.photo_files(record["input"]["property_id"], attach, cfg) + docs
                    provider_id = send(cfg, recipient, subject, body, key + "-" + role, files)
                    if generation == 1 and role == "prospect":
                        crash(self.cfg, "crash_after_send", source)
                except Exception as exc:
                    deliveries[role] = {
                        **delivery,
                        "status": "REVIEW",
                        "reason": type(exc).__name__,
                    }
                else:
                    deliveries[role] = {
                        **delivery,
                        "status": "CAPTURED" if cfg.delivery_mode == "capture" else "SENT",
                        "provider_id": provider_id,
                    }
                if not is_last and not capture_fast:
                    save({"deliveries": deliveries})

            call_review = any(t["review"] for t in (record.get("call") or {}).get("turns", []))
            review = (
                result["review"]
                or call_review
                or any(v["status"] == "REVIEW" for v in deliveries.values())
            )
            final = save(
                {
                    **pending_changes,
                    "deliveries": deliveries,
                    "state": "ESCALATED" if review else "ANSWERED",
                    "completed": time.time(),
                    "lease_until": 0,
                    "outbox": "done",
                }
            )
            assert final is not None
            log.info("inquiry=%s generation=%d state=%s", key, generation, final["state"])
            return final
        except Busy:
            raise
        except Exception as exc:
            log.warning(
                "worker retry inquiry=%s attempt=%d error=%s", key, generation, type(exc).__name__
            )
            save({"lease_until": 0, "last_error": type(exc).__name__})
            raise

    def analyze(self, inquiry: Inquiry, cfg: Settings | None = None, single_question: bool = False):
        """Shared entry point for email and Talk to an agent. Load runs never read profiles."""
        if inquiry.load_run:
            if single_question:
                return analyze(inquiry, cfg or self.cfg, self.book, single_question=True)
            return analyze(inquiry, cfg or self.cfg, self.book)
        prop = inquiry.property_id
        profile = self.profiles.get(prop)
        if not profile.revision and profiles.starting_details(prop).get("sample_packet"):
            profile = profiles.seed(self.book, prop)
        if single_question:
            return analyze(inquiry, cfg or self.cfg, self.book, profile, single_question=True)
        return analyze(inquiry, cfg or self.cfg, self.book, profile)

    # --- Manager follow-ups & callbacks -------------------------------------------------------

    def follow_up(self, key: str, follow_up_id: str, replies: list[dict]) -> dict:
        """Send the manager's answers to open questions, at most once per ``follow_up_id``."""
        record = self.store.get(key)
        if not record:
            raise NotFound(key)
        if record["state"] not in TERMINAL or not record.get("result"):
            raise Conflict("The inquiry is still being processed")
        if (record.get("followups") or {}).get(follow_up_id):
            return record

        resolved = {r["question"] for r in (record["result"].get("resolved") or [])}
        pending = [o["question"] for o in open_items(record)]
        waiting = [q for q in pending if q not in resolved]
        answered = [
            {"question": r["question"], "answer": r["answer"].strip()}
            for r in replies
            if r["answer"].strip()
        ]
        if not answered:
            raise ValueError("Type an answer to at least one question")
        unknown = [a["question"] for a in answered if a["question"] not in waiting]
        if unknown:
            raise ValueError(f"Not an open question on this inquiry: {unknown[0]}")
        if any(rule_kind(a["question"]) == "tenant_privacy" for a in answered):
            raise ValueError("Residents’ personal details are private")

        remaining = [q for q in waiting if q not in {a["question"] for a in answered}]
        subject, body = follow_up(record, answered, remaining)
        recipient = record["input"]["reply_to"]
        cfg = (
            self.cfg.model_copy(update={"delivery_mode": "capture"})
            if record["input"].get("load_run")
            else self.cfg
        )
        entry = {
            "id": follow_up_id,
            "answers": answered,
            "recipient": recipient,
            "subject": subject,
            "body": body,
            "mode": cfg.delivery_mode,
            "status": "IN_PROGRESS",
            "started": time.time(),
        }
        claimed = {"won": False}

        def start(old):
            if (old.get("followups") or {}).get(follow_up_id):
                return None
            claimed["won"] = True
            return {**old, "followups": {**(old.get("followups") or {}), follow_up_id: entry}}

        record = self.store.mutate(key, start) or record
        if not claimed["won"]:
            return record
        try:
            provider_id = send(cfg, recipient, subject, body, f"{key}-followup-{follow_up_id}")
            sent = {
                **entry,
                "status": "CAPTURED" if cfg.delivery_mode == "capture" else "SENT",
                "provider_id": provider_id,
            }
        except Exception as exc:
            sent = {**entry, "status": "REVIEW", "reason": type(exc).__name__}
        now = time.time()

        def finish(old):
            followups = {**(old.get("followups") or {}), follow_up_id: sent}
            result = dict(old["result"])
            if sent["status"] != "REVIEW":
                result["resolved"] = [
                    *(result.get("resolved") or []),
                    *[{**a, "at": now, "follow_up": follow_up_id} for a in answered],
                ]
            candidate = {**old, "followups": followups, "result": result}
            if old["state"] == "ESCALATED" and is_settled(candidate):
                candidate["state"] = "ANSWERED"
            return candidate

        final = self.store.mutate(key, finish)
        if sent["status"] != "REVIEW":
            chosen = {r["question"] for r in replies if r.get("save_to_notes")}
            keep = [
                a
                for a in answered
                if a["question"] in chosen and rule_kind(a["answer"]) != "tenant_privacy"
            ]
            if keep:
                self.profiles.save_notes(record["input"]["property_id"], keep, key)
        log.info("inquiry=%s follow_up=%s status=%s", key, follow_up_id, sent["status"])
        assert final is not None
        return final

    def mark_called_back(self, key: str, by: str, note: str) -> dict:
        """Record that the manager called the prospect back (idempotent; sends no email)."""

        def change(old):
            if not old:
                raise NotFound(key)
            result = old.get("result")
            if old["state"] not in TERMINAL or not result:
                raise Conflict("The inquiry is still being processed")
            wanted = result.get("callback")
            if not wanted:
                raise Conflict("The prospect did not ask to be called")
            if wanted.get("done"):
                return None
            done = {"by": by.strip() or "manager", "at": time.time(), "note": note.strip()}
            fixed = {
                **result,
                "callback": {**wanted, "done": done},
                "review": [q for q in result.get("review") or [] if q != CALLBACK_REVIEW],
            }
            new = {**old, "result": fixed}
            if old["state"] == "ESCALATED" and is_settled(new):
                new["state"] = "ANSWERED"
            return new

        record = self.store.mutate(key, change)
        assert record is not None
        return record

    # --- Voice session handoff ----------------------------------------------------------------

    def call_first_needed(self, record) -> bool:
        """True when this inquiry should park in CALLING before emailing."""
        data = record["input"]
        if record.get("call") or self.cfg.voice_mode != "browser":
            return False
        return bool(data.get("talk") or data.get("phone"))

    def call_first(self, record, save):
        """Park an inquiry in CALLING for browser voice before emailing, if enabled."""
        if not self.call_first_needed(record):
            return None
        data = record["input"]
        call = {
            "status": "RINGING",
            "phone": data.get("phone"),
            "turns": [],
            "started": time.time(),
            "queued": record.get("dispatched"),
            "claimed": record.get("claimed"),
        }
        return save({"call": call, "state": "CALLING", "lease_until": 0, "outbox": "done"})

    def expire_calls(self, now: float | None = None) -> None:
        """Fall back to email for unanswered or abandoned voice sessions."""
        now = time.time() if now is None else now
        for row in self.store.by_state("CALLING", 100):
            call = row.get("call") or {}
            if row["state"] != "CALLING" or not call:
                continue
            started = call.get("started", now)
            if not call.get("answered") and now - started > self.cfg.voice_ring_seconds:
                self.call_ended(row["id"], "no-answer", unanswered_only=True)
            elif call.get("answered") and now - started > self.cfg.voice_max_call_seconds + 120:
                self.call_ended(row["id"], "completed")

    def call_ended(self, key: str, status: str, duration: str = "", unanswered_only=False):
        """Return the inquiry to the outbox once a voice session ends so emails go out."""
        ended_now = False

        def end(old):
            nonlocal ended_now
            ended_now = False
            if not old or not old.get("call") or old["call"].get("ended"):
                return None
            if unanswered_only and old["call"].get("answered"):
                return None
            ended_now = True
            call = {**old["call"], "status": status.upper(), "ended": time.time()}
            if duration:
                call["duration"] = duration
            if old["state"] != "CALLING":
                return {**old, "call": call}
            return {**old, "call": call, "state": "RECEIVED", "outbox": "pending"}

        record = self.store.mutate(key, end)
        if ended_now and record and record["outbox"] == "pending":
            self.try_dispatch(record)
        return record

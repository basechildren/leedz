"""The inquiry workflow: idempotent intake with an outbox, dispatch, and fenced processing.

``accept`` stores the inquiry and ``outbox=pending`` in one transaction. ``dispatch``/``sweep``
publish pending work to Pub/Sub (gcp) or process it directly (local). ``process`` claims an
inquiry with an expiring lease and a generation number; every later write checks that the claim is
still held, so a late or duplicate worker cannot overwrite newer work or send mail twice.
"""

import hashlib
import json
import logging
import time
from functools import cached_property

from leadpulse import voice
from leadpulse.answering import analyze
from leadpulse.config import Settings
from leadpulse.delivery import messages, send
from leadpulse.failpoints import armed, crash
from leadpulse.models import Inquiry
from leadpulse.retrieval import Handbook
from leadpulse.storage import FirestoreStore, SQLiteStore, Store

log = logging.getLogger("uvicorn.error")
TERMINAL = {"ANSWERED", "ESCALATED", "FAILED"}
MAX_ATTEMPTS = 5


class Conflict(Exception):
    pass


class Busy(Exception):
    pass


class Workflow:
    def __init__(self, cfg: Settings, store: Store | None = None):
        self.cfg = cfg
        self.store = store or (
            FirestoreStore(cfg.google_cloud_project)
            if cfg.profile == "gcp"
            else SQLiteStore(cfg.sqlite_path)
        )
        self.book = Handbook(cfg)

    @cached_property
    def publisher(self):
        from google.cloud import pubsub_v1

        return pubsub_v1.PublisherClient()

    def accept(self, req: Inquiry):
        return self.accept_new(req)[0]

    def accept_new(self, req: Inquiry) -> tuple[dict, bool]:
        """Store the inquiry idempotently; also says whether this call created it."""
        key = hashlib.sha256(req.source_id.encode()).hexdigest()[:32]
        payload = req.model_dump()
        created: list[bool] = []

        def create(old):
            created.clear()  # a retried transaction starts over
            if old:
                if old["input"] != payload:
                    raise Conflict("This source ID already belongs to a different submission")
                return None
            created.append(True)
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
            }

        record = self.store.mutate(key, create)
        assert record is not None
        return record, bool(created)

    def dispatch(self, record, from_sweep: bool = False):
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

    def try_dispatch(self, record, from_sweep: bool = False):
        try:
            self.dispatch(record, from_sweep)
        except Exception as exc:
            log.warning("publish deferred inquiry=%s error=%s", record["id"], type(exc).__name__)
            return False
        return True

    def sweep(self):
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

    def process(self, key: str):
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

        try:
            result = record["result"] or analyze(Inquiry(**record["input"]), self.cfg, self.book)
            save({"result": result})
            source = record["input"]["source_id"]
            if generation == 1:
                crash(self.cfg, "crash_mid_processing", source)
            parked = self.call_first(record, save)
            if parked:
                log.info("inquiry=%s generation=%d state=CALLING", key, generation)
                return parked
            deliveries = record["deliveries"].copy()
            for role, (recipient, subject, body) in messages(record, result, self.cfg).items():
                prior = deliveries.get(role, {})
                if prior.get("status") == "IN_PROGRESS":
                    deliveries[role] = {
                        **prior,
                        "status": "REVIEW",
                        "reason": "Previous send outcome unknown",
                    }
                    save({"deliveries": deliveries})
                    continue
                if prior:
                    continue
                delivery = {
                    "recipient": recipient,
                    "subject": subject,
                    "body": body,
                    "mode": self.cfg.delivery_mode,
                    "status": "IN_PROGRESS",
                }
                deliveries[role] = delivery
                save({"deliveries": deliveries})
                try:
                    provider_id = send(self.cfg, recipient, subject, body, key + "-" + role)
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
                        "status": "CAPTURED" if self.cfg.delivery_mode == "capture" else "SENT",
                        "provider_id": provider_id,
                    }
                save({"deliveries": deliveries})
            call_review = any(t["review"] for t in (record.get("call") or {}).get("turns", []))
            review = (
                result["review"]
                or call_review
                or any(v["status"] == "REVIEW" for v in deliveries.values())
            )
            final = save(
                {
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

    def call_first(self, record, save):
        """Phone the prospect before any email. Returns the parked record if a call started.

        Like email, a call is placed at most once: ``PLACING`` is recorded before dialing, and a
        worker that finds ``PLACING`` (an earlier worker crashed mid-dial) does not redial; the
        inquiry falls back to email instead.
        """
        phone = record["input"].get("phone")
        call = record.get("call")
        if call is None and voice.allowed(self.cfg, phone):
            call = {"status": "PLACING", "phone": phone, "turns": []}
            save({"call": call})
            try:
                sid = voice.place_call(self.cfg, record["id"], phone)
            except Exception as exc:
                log.warning("call failed inquiry=%s error=%s", record["id"], type(exc).__name__)
                record["call"] = {**call, "status": "FAILED", "reason": type(exc).__name__}
                save({"call": record["call"]})
                return None
            return save(
                {
                    "call": {**call, "status": "DIALING", "sid": sid, "started": time.time()},
                    "state": "CALLING",
                    "lease_until": 0,
                    "outbox": "done",
                }
            )
        if call and call["status"] == "PLACING":
            record["call"] = {
                **call,
                "status": "UNKNOWN",
                "reason": "Previous dial outcome unknown",
            }
            save({"call": record["call"]})
        return None

    def call_ended(self, key: str, status: str, duration: str = ""):
        """Twilio status callback: send the inquiry back through the outbox for its emails."""

        def end(old):
            if not old or not old.get("call"):
                return None
            call = {**old["call"], "status": status.upper(), "ended": time.time()}
            if duration:
                call["duration"] = duration
            if old["state"] != "CALLING":
                return {**old, "call": call}
            return {**old, "call": call, "state": "RECEIVED", "outbox": "pending"}

        record = self.store.mutate(key, end)
        if record and record["outbox"] == "pending":
            self.try_dispatch(record)
        return record

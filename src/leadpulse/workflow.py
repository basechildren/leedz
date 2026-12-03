"""Inquiry workflow: idempotent intake with an outbox, dispatch to the queue, and processing
fenced by an expiring claim.
"""

import hashlib
import json
import logging
import time
from functools import cached_property

from leadpulse import voice
from leadpulse.answering import analyze, rule_kind
from leadpulse.config import Settings
from leadpulse.delivery import follow_up, messages, open_items, send
from leadpulse.failpoints import armed, crash
from leadpulse.models import TERMINAL, Inquiry, Property
from leadpulse.profiles import PROFILE_KEY, Profile
from leadpulse.retrieval import Handbook
from leadpulse.storage import FirestoreStore, SQLiteStore, Store

log = logging.getLogger("uvicorn.error")
MAX_ATTEMPTS = 5
NOTES = "notes-"  # meta document per property: answers the manager chose to keep


class Conflict(Exception):
    pass


class Busy(Exception):
    pass


class NotFound(Exception):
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

    def accept(self, req: Inquiry, extra: dict | None = None):
        return self.accept_new(req, extra)[0]

    def accept_new(self, req: Inquiry, extra: dict | None = None) -> tuple[dict, bool]:
        """``extra`` holds fields stored with the new document in the same write (how a Gmail
        message arrived), so nothing that reads it after the task is published misses them."""
        """Store the inquiry idempotently; also says whether this call created it."""
        # The document id is derived from the caller's key (Idempotency-Key, email Message-ID,
        # Gmail id), so a retried submission lands on the same document. The same key with a
        # different body is a client bug, not a retry, and gets a Conflict (HTTP 409).
        key = hashlib.sha256(req.source_id.encode()).hexdigest()[:32]
        # load_run is stored only when set, so inputs stored before it existed still compare equal.
        payload = req.model_dump(exclude={"load_run"} if req.load_run is None else None)
        created = False

        def create(old):
            nonlocal created
            created = old is None  # Firestore may rerun this callback.
            if old:
                if old["input"] != payload:
                    raise Conflict("This source ID already belongs to a different submission")
                # The first path to see the message keeps its record; a document created
                # without one (an older version, the API) gets this one.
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
        # Publishing happens after the intake transaction committed, so a crash in between
        # leaves outbox=pending rather than a lost task; the scheduled sweep republishes it.
        # A publish that succeeded but was not marked dispatched just yields a duplicate
        # message, which the worker's claim check absorbs.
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
        # Cloud Scheduler calls this every minute. In the cloud it only republishes outbox
        # entries still pending (lost publishes); locally it processes them directly.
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
        # A claim is a lease plus a generation number, taken in one transaction. Pub/Sub may
        # deliver the same task twice or to two workers at once: the second sees a live lease and
        # gets Busy (HTTP 503, redelivered later); a finished inquiry is a no-op (HTTP 204). If a
        # worker dies, its lease expires and the next delivery claims generation n+1.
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

        # Every write after the claim re-checks it: a worker whose lease expired (or was
        # overtaken by a newer generation) must not overwrite the newer worker's results.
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

        # A load-test inquiry always uses the deterministic extractor, never phones and only
        # captures its emails, whatever this deployment is configured to do: a load run must not
        # spend model credits or send real mail.
        load = bool(record["input"].get("load_run"))
        cfg = (
            self.cfg.model_copy(update={"llm_backend": "fake", "delivery_mode": "capture"})
            if load
            else self.cfg
        )
        try:
            result = record["result"] or self.analyze(Inquiry(**record["input"]), cfg)
            save({"result": result})
            source = record["input"]["source_id"]
            if generation == 1:
                crash(self.cfg, "crash_mid_processing", source)
            parked = None if load else self.call_first(record, save)
            if parked:
                log.info("inquiry=%s generation=%d state=CALLING", key, generation)
                return parked
            # Email is at-most-once. Each delivery is marked IN_PROGRESS before the send and
            # updated after it. Finding IN_PROGRESS on a later attempt means a worker died
            # mid-send, and we cannot know whether the email left, so it goes to REVIEW rather
            # than being sent a second time.
            deliveries = record["deliveries"].copy()
            for role, (recipient, subject, body) in messages(record, result, cfg).items():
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
                    "mode": cfg.delivery_mode,
                    "status": "IN_PROGRESS",
                    "started": time.time(),
                }
                deliveries[role] = delivery
                save({"deliveries": deliveries})
                try:
                    provider_id = send(cfg, recipient, subject, body, key + "-" + role)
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

    def notes(self, prop: Property) -> list[dict]:
        return list((self.store.meta(NOTES + prop) or {}).get("items", []))

    def profile(self, prop: Property) -> Profile:
        return Profile.model_validate(self.store.meta(PROFILE_KEY + prop) or {})

    def save_profile(self, prop: Property, profile: Profile) -> Profile:
        def save(old):
            if (old or {}).get("revision", 0) != profile.revision:
                raise Conflict(
                    "This profile changed since you opened it. Reopen it for the latest version."
                )
            return {**profile.model_dump(mode="json"), "revision": profile.revision + 1}

        return Profile.model_validate(self.store.mutate_meta(PROFILE_KEY + prop, save))

    def analyze(self, inquiry: Inquiry, cfg: Settings | None = None):
        if inquiry.load_run:
            return analyze(inquiry, cfg or self.cfg, self.book)
        return analyze(
            inquiry,
            cfg or self.cfg,
            self.book,
            self.notes(inquiry.property_id),
            self.profile(inquiry.property_id),
        )

    def follow_up(self, key: str, follow_up_id: str, replies: list[dict]) -> dict:
        """Send the prospect the manager's answers to open questions, once per follow_up_id.

        ``replies`` is [{question, answer, save_to_notes}]. Like the first reply, the email is
        at-most-once: the follow-up is recorded IN_PROGRESS before the send, and a retry with
        the same id returns that record instead of sending again.
        """
        record = self.store.get(key)
        if not record:
            raise NotFound(key)
        if record["state"] not in TERMINAL or not record.get("result"):
            raise Conflict("The inquiry is still being processed")
        done = (record.get("followups") or {}).get(follow_up_id)
        if done:
            return record
        resolved = {r["question"] for r in (record["result"].get("resolved") or [])}
        # Questions flagged on the phone call can be answered the same way as the email's.
        items = open_items(record)
        pending = [o["question"] for o in items]
        needed = [
            o["question"] for o in items if o.get("kind") not in {"instruction", "tenant_privacy"}
        ]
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
        # A follow-up is real mail even for an inquiry that came from a load run, so load runs
        # keep capturing theirs.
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
                return None  # a concurrent request with the same id got here first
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
            done = {r["question"] for r in result.get("resolved") or []}
            # Text aimed at the assistant needs no answer, so it does not keep an inquiry open.
            settled = all(q in done for q in needed)
            state = "ANSWERED" if old["state"] == "ESCALATED" and settled else old["state"]
            return {**old, "followups": followups, "result": result, "state": state}

        final = self.store.mutate(key, finish)
        if sent["status"] != "REVIEW":
            chosen = {r["question"] for r in replies if r.get("save_to_notes")}
            keep = [
                a
                for a in answered
                if a["question"] in chosen and rule_kind(a["answer"]) != "tenant_privacy"
            ]
            if keep:
                self.save_notes(record["input"]["property_id"], keep, key)
        log.info("inquiry=%s follow_up=%s status=%s", key, follow_up_id, sent["status"])
        assert final is not None
        return final

    def save_notes(self, prop: str, answered: list[dict], key: str) -> None:
        """Keep the manager's answers; later inquiries about the same thing get them."""
        now = time.time()

        def add(old):
            items = list((old or {}).get("items", []))
            for a in answered:
                same = [
                    i for i, n in enumerate(items) if n["question"].lower() == a["question"].lower()
                ]
                note = {**a, "at": now, "inquiry": key}
                if same:
                    items[same[0]] = note
                else:
                    items.append(note)
            return {"items": items}

        self.store.mutate_meta(NOTES + prop, add)

    def call_first(self, record, save):
        """Phone the prospect before any email; returns the parked record if a call started."""
        # Like email, a call is placed at most once: PLACING is saved (under the claim) before
        # dialing. A worker that finds PLACING knows an earlier one died mid-dial, so it never
        # redials; the inquiry falls back to email.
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
        if call is None and phone and voice.enabled(self.cfg):
            # Not on the allowlist (trial accounts reach only verified numbers): reply by email
            # and tell the manager why nobody called.
            record["call"] = {
                "status": "NOT_CALLED",
                "phone": phone,
                "reason": "number not on VOICE_ALLOWED_NUMBERS",
                "turns": [],
            }
            save({"call": record["call"]})
            return None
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

        # Twilio retries status callbacks, and the simulator's ring timeout can race a hang-up.
        # Only the first final status moves the inquiry back to the outbox and publishes it.
        ended_now = False

        def end(old):
            nonlocal ended_now
            ended_now = False
            if not old or not old.get("call") or old["call"].get("ended"):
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

"""Inquiry workflow: idempotent intake with an outbox, dispatch to the queue, and processing
fenced by an expiring claim.
"""

import hashlib
import json
import logging
import time
from functools import cached_property

from leadpulse import profiles
from leadpulse.answering import analyze, rule_kind
from leadpulse.config import Settings
from leadpulse.delivery import follow_up, messages, open_items, send
from leadpulse.failpoints import armed, crash
from leadpulse.models import TERMINAL, Inquiry, Property
from leadpulse.profiles import LEGACY_NOTES, PROFILE_KEY, Photo, Profile, ProfileQuestion
from leadpulse.retrieval import Handbook
from leadpulse.storage import FirestoreStore, SQLiteStore, Store

log = logging.getLogger("uvicorn.error")
MAX_ATTEMPTS = 5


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

    def reply_photos(self, record: dict, result: dict) -> list[Photo]:
        """Photos to attach to the prospect's email: those the analysis picked, or, when the
        phone agent promised photos on the call, the property's first few."""
        picked = [Photo(**p) for p in result.get("photos") or []]
        if picked:
            return picked
        turns = (record.get("call") or {}).get("turns", [])
        if any(a.get("source") == "photos" for t in turns for a in t["answers"]):
            prop = record["input"]["property_id"]
            return self.profile(prop).photos[: profiles.PHOTOS_PER_REPLY]
        return []

    def call_documents(self, record: dict, cfg) -> list[tuple[str, str, bytes]]:
        """The lease packet's PDFs, when the prospect asked for them during Talk to an agent."""
        if not (record.get("call") or {}).get("documents"):
            return []
        prop = record["input"]["property_id"]
        out = []
        for doc in self.book.manifest(prop)["documents"]:  # pyright: ignore[reportArgumentType]
            out.append((doc["file"], "application/pdf", self.book.document(prop, doc["slug"])))  # pyright: ignore[reportArgumentType]
        return out

    def photo_files(self, prop: str, photos: list[Photo], cfg) -> list[tuple[str, str, bytes]]:
        """(file name, content type, bytes) for each photo; capture mode reads nothing."""
        if cfg.delivery_mode == "capture":
            return []
        out = []
        for photo in photos:
            ext = profiles.PHOTO_TYPES[photo.content_type]
            name = photo.name or f"photo-{photo.id}"
            if not name.lower().endswith((f".{ext}", ".jpeg" if ext == "jpg" else f".{ext}")):
                name = f"{name}.{ext}"
            out.append((name, photo.content_type, profiles.read_photo(self.cfg, prop, photo)))
        return out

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
            photos = self.reply_photos(record, result)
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
                attach = photos if role == "prospect" else []
                if attach:
                    delivery["attachments"] = [{"id": p.id, "name": p.name} for p in attach]
                deliveries[role] = delivery
                save({"deliveries": deliveries})
                docs = self.call_documents(record, cfg) if role == "prospect" else []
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

    def profile(self, prop: Property) -> Profile:
        """The saved property details (revision 0 when nothing is saved yet)."""
        return self._with_legacy(prop, self.store.meta(PROFILE_KEY + prop))

    def _with_legacy(self, prop: Property, stored: dict | None) -> Profile:
        """Answers kept before profiles existed (``notes-<property>``) join the Q&A; the next
        save moves them into the profile for good."""
        profile = Profile.model_validate(stored or {})
        legacy = (self.store.meta(LEGACY_NOTES + prop) or {}).get("items", [])
        known = {q.question.lower() for q in profile.questions}
        extra = [
            ProfileQuestion(
                question=n["question"],
                answer=n["answer"],
                at=n.get("at", 0),
                inquiry=n.get("inquiry", ""),
            )
            for n in legacy
            if n["question"].lower() not in known
        ]
        if not extra:
            return profile
        questions = [*profile.questions, *extra]
        return profile.model_copy(
            update={"questions": questions, "revision": profile.revision or 1}
        )

    def profile_draft(self, prop: Property) -> tuple[Profile, bool]:
        """What the console edits: the saved profile, or a first draft from the lease packet."""
        profile = self.profile(prop)
        if profile.revision:
            return profile, False
        return profiles.seed(self.book, prop), True

    def _change_profile(self, prop: Property, change) -> Profile:
        def apply(old):
            current = self._with_legacy(prop, old)
            if not current.revision:
                current = profiles.seed(self.book, prop)
            new = change(current)
            return {
                **new.model_dump(mode="json"),
                "revision": current.revision + 1,
                "updated": time.time(),
            }

        saved = Profile.model_validate(self.store.mutate_meta(PROFILE_KEY + prop, apply))
        self.store.mutate_meta(LEGACY_NOTES + prop, lambda old: {"items": []} if old else None)
        return saved

    def save_profile(self, prop: Property, profile: Profile) -> Profile:
        """Save the console's edit. Photos are added and removed through their own endpoints;
        here only their captions and order change."""

        def change(current: Profile) -> Profile:
            if current.revision != profile.revision:
                raise Conflict(
                    "These property details changed since you opened them. Reload to see the"
                    " latest version."
                )
            stored = {p.id: p for p in current.photos}
            photos = [
                stored[p.id].model_copy(update={"caption": p.caption})
                for p in profile.photos
                if p.id in stored
            ]
            photos += [p for p in current.photos if p.id not in {x.id for x in photos}]
            return profile.model_copy(update={"photos": photos})

        return self._change_profile(prop, change)

    def add_photo(self, prop: Property, name: str, caption: str, data: bytes) -> Profile:
        photo = profiles.new_photo(name, caption, data)
        if len(self.profile(prop).photos) >= profiles.MAX_PHOTOS:
            raise ValueError(f"A property can have at most {profiles.MAX_PHOTOS} photos")
        profiles.write_photo(self.cfg, prop, photo, data)

        def change(current: Profile) -> Profile:
            if len(current.photos) >= profiles.MAX_PHOTOS:
                raise ValueError(f"A property can have at most {profiles.MAX_PHOTOS} photos")
            return current.model_copy(update={"photos": [*current.photos, photo]})

        try:
            return self._change_profile(prop, change)
        except ValueError:
            profiles.delete_photo(self.cfg, prop, photo)
            raise

    def photo(self, prop: Property, photo_id: str) -> tuple[Photo, bytes]:
        photo = next((p for p in self.profile(prop).photos if p.id == photo_id), None)
        if photo is None:
            raise NotFound(photo_id)
        return photo, profiles.read_photo(self.cfg, prop, photo)

    def remove_photo(self, prop: Property, photo_id: str) -> Profile:
        photo = next((p for p in self.profile(prop).photos if p.id == photo_id), None)
        if photo is None:
            raise NotFound(photo_id)
        updated = self._change_profile(
            prop,
            lambda current: current.model_copy(
                update={"photos": [p for p in current.photos if p.id != photo_id]}
            ),
        )
        profiles.delete_photo(self.cfg, prop, photo)
        return updated

    def analyze(self, inquiry: Inquiry, cfg: Settings | None = None):
        """Answer one inquiry or one spoken question: the shared entry point for email and
        Talk to an agent. Load runs never read the profile."""
        if inquiry.load_run:
            return analyze(inquiry, cfg or self.cfg, self.book)
        prop = inquiry.property_id
        profile = self.profile(prop)
        if not profile.revision and profiles.starting_details(prop).get("sample_packet"):
            profile = profiles.seed(self.book, prop)
        return analyze(inquiry, cfg or self.cfg, self.book, profile)

    def recheck_questions(self, key: str) -> dict:
        """Tidy the stored open questions of a processed inquiry (fragments merged, wording
        made whole) without running it again or sending any email. Answered questions keep
        their wording. Running it twice changes nothing the second time."""
        from leadpulse import review
        from leadpulse.delivery import open_questions

        record = self.store.get(key)
        if not record:
            raise NotFound(key)
        if record["state"] not in TERMINAL or not record.get("result"):
            raise Conflict("The inquiry is still being processed")
        load = bool(record["input"].get("load_run"))
        cfg = self.cfg.model_copy(update={"llm_backend": "fake"}) if load else self.cfg
        result = record["result"]
        resolved = {r["question"] for r in (result.get("resolved") or [])}
        items = open_questions(result)
        done = [o for o in items if o["question"] in resolved]
        todo = [o for o in items if o["question"] not in resolved]
        tidied = review.questions(record["input"]["message"], todo, cfg) if todo else []
        # Inquiries stored before callback requests existed list "call me" as a question. It
        # is an action for the manager (Callback requested), not something to answer.
        from leadpulse.answering import CALLBACK

        def wants_call(o: dict) -> bool:
            return bool(CALLBACK.search(o["question"]) or CALLBACK.search(o.get("asked") or ""))

        callback = dict(result.get("callback") or {"asked": []})
        for o in tidied:
            source = o.get("asked") or o["question"]
            if wants_call(o) and source not in callback["asked"]:
                callback["asked"] = [*callback["asked"], source]
        tidied = [o for o in tidied if not wants_call(o)]
        new_open = [*done, *tidied]
        if new_open == result.get("open") and callback == (result.get("callback") or {"asked": []}):
            return record

        def change(old):
            if not old or old.get("result") is None or old["state"] not in TERMINAL:
                raise Conflict("The inquiry is still being processed")
            if old["result"].get("resolved") != result.get("resolved"):
                raise Conflict("A follow-up was sent meanwhile; try again")
            questions = [o["question"] for o in new_open]
            extra = {}
            if callback["asked"]:
                questions.append("Callback requested.")
                extra["callback"] = callback
            return {
                **old,
                "result": {
                    **old["result"],
                    "open": new_open,
                    "review": questions,
                    "rechecked": time.time(),
                    **extra,
                },
            }

        updated = self.store.mutate(key, change)
        assert updated is not None
        return updated

    def suggest_detail(self, prop: Property, question: str, answer: str) -> dict:
        """Where the manager's answer could go in the property details. Saves nothing."""
        from leadpulse import suggest

        profile, _ = self.profile_draft(prop)
        return {
            **suggest.suggest(self.cfg, profile, question, answer),
            "revision": profile.revision,
        }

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

    def save_notes(self, prop: Property, answered: list[dict], key: str) -> None:
        """Keep the manager's answers in the property details' Q&A, where they can be edited
        or deleted; later inquiries about the same thing are answered from them."""
        now = time.time()

        def change(current: Profile) -> Profile:
            questions = list(current.questions)
            for a in answered:
                entry = ProfileQuestion(
                    question=a["question"], answer=a["answer"], at=now, inquiry=key
                )
                same = [
                    i
                    for i, q in enumerate(questions)
                    if q.question.lower() == entry.question.lower()
                ]
                if same:
                    questions[same[0]] = entry.model_copy(update={"id": questions[same[0]].id})
                else:
                    questions.append(entry)
            return current.model_copy(update={"questions": questions})

        self._change_profile(prop, change)

    def call_first(self, record, save):
        """Invite the prospect to talk to the agent before any email; returns the parked record.

        With VOICE_MODE=browser, an inquiry that gives a phone number or asks to talk waits in
        CALLING (call RINGING) until someone answers it in the console. An unanswered session
        falls back to the email reply after VOICE_RING_SECONDS (expire_calls)."""
        data = record["input"]
        if record.get("call") or self.cfg.voice_mode != "browser":
            return None
        if not (data.get("talk") or data.get("phone")):
            return None
        call = {
            "status": "RINGING",
            "phone": data.get("phone"),
            "turns": [],
            "started": time.time(),
            # The email pass after the session queues and claims the inquiry again, which
            # overwrites these; the console's trace reads the first pass from here.
            "queued": record.get("dispatched"),
            "claimed": record.get("claimed"),
        }
        return save({"call": call, "state": "CALLING", "lease_until": 0, "outbox": "done"})

    def expire_calls(self, now: float | None = None) -> None:
        """End sessions nobody answered within VOICE_RING_SECONDS, and answered ones whose
        server went away (well past the length cap), so their inquiries get the email reply."""
        now = time.time() if now is None else now
        for row in self.store.recent(100):
            call = row.get("call") or {}
            if row["state"] != "CALLING" or not call:
                continue
            started = call.get("started", now)
            if not call.get("answered") and now - started > self.cfg.voice_ring_seconds:
                self.call_ended(row["id"], "no-answer", unanswered_only=True)
            elif call.get("answered") and now - started > self.cfg.voice_max_call_seconds + 120:
                self.call_ended(row["id"], "completed")

    def call_ended(self, key: str, status: str, duration: str = "", unanswered_only=False):
        """The session is over: send the inquiry back through the outbox for its emails."""

        # The ring timeout can race an answer or a hang-up. Only the first end moves the inquiry
        # back to the outbox and publishes it, and a timeout never ends an answered session.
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

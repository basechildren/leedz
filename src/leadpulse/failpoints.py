"""Fault injection for local failure tests. Disabled unless ``FAILPOINTS`` names a point.

A point fires only for an inquiry whose ``source_id`` contains ``fp:<name>``, so a demo stack can
keep failpoints enabled while ordinary inquiries run normally. The e2e suite (tests/e2e) uses:

``publish``
    The publish after the intake commit fails, as if the API crashed between the Firestore commit
    and the Pub/Sub publish. The outbox stays ``pending`` until the sweep republishes it.
``crash_mid_processing``
    The worker process exits after saving the analysis on its first attempt, leaving its claim
    to expire before another worker takes over.
``crash_after_send``
    The worker exits right after the prospect email was handed to SMTP but before the send was
    recorded, so the next attempt cannot know whether it went out (it is marked REVIEW).
``crash_always``
    The worker exits on every attempt, until the inquiry is marked FAILED after MAX_ATTEMPTS.
"""

import logging
import os

from leadpulse.config import Settings

log = logging.getLogger("uvicorn.error")
POINTS = {"publish", "crash_mid_processing", "crash_after_send", "crash_always"}


def armed(cfg: Settings, name: str, source_id: str) -> bool:
    enabled = {p.strip() for p in cfg.failpoints.split(",") if p.strip()}
    return name in POINTS and name in enabled and f"fp:{name}" in source_id


def crash(cfg: Settings, name: str, source_id: str) -> None:
    """Exit the process immediately (no cleanup), like a killed container."""
    if armed(cfg, name, source_id):
        log.warning("failpoint %s: exiting process", name)
        os._exit(1)

"""Fault injection for the e2e tests. A point listed in FAILPOINTS fires only for inquiries whose
source id contains fp:<name>, so ordinary inquiries on the same stack are unaffected.
"""

import logging
import os

from leadpulse.config import Settings

log = logging.getLogger("uvicorn.error")
# publish: the publish after the intake commit fails, as if the API died between the two.
# crash_mid_processing: the worker exits after saving the analysis, leaving its claim to expire.
# crash_after_send: the worker exits after SMTP accepted the email but before recording it.
POINTS = {"publish", "crash_mid_processing", "crash_after_send"}


def armed(cfg: Settings, name: str, source_id: str) -> bool:
    enabled = {p.strip() for p in cfg.failpoints.split(",") if p.strip()}
    return name in POINTS and name in enabled and f"fp:{name}" in source_id


def crash(cfg: Settings, name: str, source_id: str) -> None:
    """Exit the process immediately (no cleanup), like a killed container."""
    if armed(cfg, name, source_id):
        log.warning("failpoint %s: exiting process", name)
        os._exit(1)

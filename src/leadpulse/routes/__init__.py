"""Shared application context and route registration for the LeadPulse HTTP API."""

import logging
import threading

from fastapi import BackgroundTasks, HTTPException

from leadpulse import status as service_status
from leadpulse.config import Settings
from leadpulse.gmail import Gmail
from leadpulse.inbox import Inbox
from leadpulse.models import Inquiry
from leadpulse.workflow import Workflow

log = logging.getLogger("uvicorn.error")


class AppContext:
    """Lazy-initialized workflow, Gmail inbox, and service monitor shared across routers."""

    def __init__(self, settings: Settings, workflow: Workflow | None = None):
        self.cfg = settings
        self._workflow = workflow
        self._lock = threading.Lock()
        self._inbox: Inbox | None = None
        self.gmail_configured = bool(settings.gmail_credentials_file or settings.gmail_api_base)
        checks, unconfigured = service_status.deployment_checks(settings, self.svc)
        self.monitor = service_status.Monitor(
            checks,
            interval=settings.status_interval_seconds,
            unconfigured=unconfigured,
            grace=settings.status_grace_seconds,
        )

    def svc(self) -> Workflow:
        with self._lock:
            if self._workflow is None:
                self._workflow = Workflow(self.cfg)
            return self._workflow

    def accept_inquiry(self, req: Inquiry, background: BackgroundTasks | None = None) -> dict:
        row, created = self.svc().accept_new(req)
        # Only the creating request publishes; run inline so CPU throttling after 202 cannot
        # stall Pub/Sub publishing (lost publishes are still retried by /ops/sweep).
        if self.cfg.profile == "gcp" and created:
            self.svc().try_dispatch(row)
        return row

    def intake_email(self, req: Inquiry, extra: dict | None = None) -> dict:
        """Store an emailed inquiry; only the call that created it publishes the task."""
        row, created = self.svc().accept_new(req, extra)
        if created and self.cfg.profile == "gcp":
            self.svc().try_dispatch(row)
        return row

    def inbox(self) -> Inbox:
        if not self.gmail_configured:
            raise HTTPException(409, "Configure the dedicated Gmail test inbox first")
        store = self.svc().store
        with self._lock:
            if self._inbox is None:
                self._inbox = Inbox(Gmail(self.cfg), store, self.intake_email)
            return self._inbox

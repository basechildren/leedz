"""Turn an inbound email into an Inquiry (shared by the CLI ``import-eml`` and Gmail sync)."""

from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path

from leadpulse.loadtest import HEADER, RUN_ID
from leadpulse.models import Inquiry, Property


def inquiry_from_email(msg, prop, source):
    # A load-test email (see loadtest.py) carries its run id in a header. Anyone can set a header,
    # so it only ever tags the inquiry: tagged inquiries take the free, capture-only path.
    run = (msg.get(HEADER) or "").strip()
    addresses = getaddresses(msg.get_all("Reply-To") or msg.get_all("From") or [])
    if len(addresses) != 1:
        raise ValueError("Expected exactly one reply address")
    part = msg.get_body(preferencelist=("plain",))
    if part is None:
        raise ValueError("A plain-text body is required")
    return Inquiry(
        property_id=prop,
        source_id=source,
        message=part.get_content().strip(),
        reply_to=addresses[0][1],
        load_run=run if RUN_ID.fullmatch(run) else None,
    )


def read_eml(path: Path, prop: Property) -> Inquiry:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    message_id = message.get("Message-ID")
    if not message_id:
        raise ValueError("Email needs a stable Message-ID header")
    return inquiry_from_email(message, prop, f"eml:{message_id}")

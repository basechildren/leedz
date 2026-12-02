"""Turn an inbound email into an Inquiry (shared by the CLI ``import-eml`` and Gmail sync)."""

from email.utils import getaddresses

from leadpulse.models import Inquiry


def inquiry_from_email(msg, prop, source):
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
    )

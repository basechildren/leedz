"""Supported properties, the inquiry request model and the extracted fields."""

from typing import Literal

import phonenumbers
from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, Field, field_validator, model_validator

Property = Literal[
    "aspen-court",
    "pine-court",
    "maple-flats",
    "bay-laurel-house",
    "creekside-condo",
    "mission-oak-house",
]
PROPERTIES = {
    "aspen-court": "Aspen Court",
    "pine-court": "Pine Court",
    "maple-flats": "Maple Flats",
    "bay-laurel-house": "Bay Laurel House",
    "creekside-condo": "Creekside Condo",
    "mission-oak-house": "Mission Oak House",
}
TERMINAL = frozenset({"ANSWERED", "ESCALATED", "FAILED"})
EXAMPLE = "Can I bring my indoor cat? Would the owner consider a lower rent?"


def find_phone(text: str) -> str | None:
    """Return the first US phone number in ``text`` in E.164 form, e.g. ``+13035550123``."""
    matcher = phonenumbers.PhoneNumberMatcher(text, "US", leniency=phonenumbers.Leniency.POSSIBLE)
    match = next(iter(matcher), None)
    if match is None:
        return None
    return phonenumbers.format_number(match.number, phonenumbers.PhoneNumberFormat.E164)


def strip_phones(text: str) -> str:
    """Remove any US phone numbers from ``text``."""
    matches = list(
        phonenumbers.PhoneNumberMatcher(text, "US", leniency=phonenumbers.Leniency.POSSIBLE)
    )
    if not matches:
        return text
    parts, pos = [], 0
    for m in matches:
        parts.append(text[pos : m.start])
        pos = m.end
    parts.append(text[pos:])
    return "".join(parts)


class Inquiry(BaseModel):
    property_id: Property
    source_id: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=6000)
    reply_to: str = Field(max_length=254, default="prospect@example.test")
    name: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    budget: str | None = Field(default=None, max_length=60)
    move_in: str | None = Field(default=None, max_length=60)
    # Ask the prospect to talk to the agent first (as an inquiry with a phone number does).
    talk: bool = False
    # Marks an inquiry as part of a load test run (see loadtest.py); None for real inquiries.
    load_run: str | None = Field(default=None, pattern=r"^[a-z0-9]{4,16}$")

    @field_validator("source_id", "message", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("name", "budget", "move_in", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if not isinstance(value, str):
            return value
        cleaned = " ".join(value.split())
        return cleaned or None

    @field_validator("reply_to")
    @classmethod
    def address(cls, value: str):
        try:
            validate_email(value, check_deliverability=False, test_environment=True)
        except EmailNotValidError as exc:
            raise ValueError("Enter one valid reply address") from exc
        return value

    @field_validator("phone")
    @classmethod
    def e164(cls, value: str | None):
        if value in (None, ""):
            return None
        number = find_phone(value)
        if number is None:
            raise ValueError("Enter a US phone number")
        return number

    @model_validator(mode="after")
    def phone_from_message(self):
        """Prospects often leave a callback number in the message or signature."""
        if self.phone is None:
            self.phone = find_phone(self.message)
        return self


class InquiryRequest(Inquiry):
    """POST /api/inquiries body: the source id may come from the Idempotency-Key header instead."""

    source_id: str = Field(default="", max_length=200)


class Extracted(BaseModel):
    name: str | None = None
    budget: str | None = None
    move_in: str | None = None


class FollowUpAnswer(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=4000)
    save_to_notes: bool = False


class FollowUpRequest(BaseModel):
    """The manager's answers to an inquiry's open questions. Sending the same follow_up_id again
    returns the first result instead of emailing the prospect twice."""

    follow_up_id: str = Field(min_length=6, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    answers: list[FollowUpAnswer] = Field(min_length=1, max_length=50)


class DetailSuggestionRequest(BaseModel):
    """An open question and the manager's answer to it, for a property-details suggestion."""

    question: str = Field(min_length=2, max_length=500)
    answer: str = Field(min_length=1, max_length=2000)


class CalledBack(BaseModel):
    """Optional manager metadata when marking a requested callback as completed."""

    by: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=500)


class Conflict(Exception):
    pass


class Busy(Exception):
    pass


class NotFound(Exception):
    pass

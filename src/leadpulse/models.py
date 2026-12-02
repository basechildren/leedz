"""Domain definitions shared by every component.

The supported properties, the inquiry request model, the fields extracted from an inquiry, and the
policy topics that can be answered from a handbook (each topic is a handbook section heading plus
the question patterns that it answers).
"""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Property = Literal["aspen-court", "pine-court"]
PROPERTIES = {"aspen-court": "Aspen Court", "pine-court": "Pine Court"}
EXAMPLE = "Can I bring my indoor cat? Would the owner consider a lower rent?"
EMAIL = r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
# Whole-question matching keeps additional conditions and multi-part requests in review.
INTENTS = {
    "Cats": (
        r"(can i (?:bring|have|keep) (?:my |an? |one )?(?:indoor )?cat"
        r"|are (?:indoor )?cats (?:allowed|permitted)"
        r"|(?:what is |what's )?(?:the |your )?cat policy)"
    ),
    "Parking": (
        r"(is parking (?:included|available)"
        r"|(?:how much (?:does parking cost|is parking))"
        r"|(?:what is |what's )?(?:the |your )?parking policy)"
    ),
    "Security deposit": (
        r"(how much is (?:the |a )?(?:security )?deposit"
        r"|(?:what is |what's )(?:the |your )?(?:security )?deposit)"
    ),
}


class Inquiry(BaseModel):
    property_id: Property
    source_id: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=6000)
    reply_to: str = Field(max_length=254, default="prospect@example.test")

    @field_validator("source_id", "message", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("reply_to")
    @classmethod
    def address(cls, value: str):
        if not re.fullmatch(EMAIL, value) or ".." in value:
            raise ValueError("Enter one valid reply address")
        return value


class Extracted(BaseModel):
    name: str | None = None
    budget: str | None = None
    move_in: str | None = None

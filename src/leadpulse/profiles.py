"""Manager-maintained, prospect-facing property facts."""

import re
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator

PROFILE_KEY = "profile-"

PRIVATE_TENANT_QUESTION = re.compile(
    r"\b(?:ethnic\w*|demographics?|race|racial\w*|nationalit\w*|national origins?|where (?:are|is) "
    r"(?:they|the (?:other )?(?:tenants?|roommates?|residents?)) from|religio\w*|"
    r"gender\w*|sex|sexual orientation|(?:wo)?m[ae]n|(?:fe)?males?|girls?|boys?|"
    r"(?:non[- ]?)binary|transgender|lgbtq?\w*|straight|gay|lesbian|"
    r"familial status|(?:their|have|any) (?:kids|children))\b"
    r"|\b(?:tenants?|roommates?|residents?|occupants?)\b.{0,35}"
    r"\b(?:names?|ages?|phone numbers?|emails?|contact info|disabilit\w*|disabled)\b"
    r"|\b(?:names?|ages?|phone numbers?|emails?|contact info)\b.{0,25}"
    r"\b(?:tenants?|roommates?|residents?|occupants?)\b"
    r"|\b(?:who (?:else )?(?:currently )?(?:lives?|is living)|"
    r"who (?:are|is) (?:the |my )(?:other )?(?:tenants?|roommates?|residents?))\b"
    r"|\b(?:what (?:kind|type) of people|what are (?:the |my )(?:other )?"
    r"(?:tenants?|roommates?|residents?) like)\b"
    r"|\b(?:are (?:they|the (?:other )?(?:tenants?|roommates?|residents?))|"
    r"(?:other|current) (?:tenants?|roommates?|residents?) (?:all |mostly )?are)\s+"
    r"(?:guys|disabled|black|white|asian|hispanic|latino|latina|indian|arab|"
    r"muslim|christian|jewish)\b",
    re.I,
)
PRIVATE_REPLY = (
    "We keep current residents’ personal details private. We can share household occupancy, "
    "room availability, shared spaces, and house rules."
)


@dataclass(frozen=True)
class Topic:
    key: str
    label: str
    group: str
    pattern: str


TOPICS = (
    Topic("rent", "Monthly rent", "Listing", r"rent|monthly (?:price|cost)|total price"),
    Topic("deposits", "Deposits", "Listing", r"(?:security |pet )?deposits?"),
    Topic("fees", "Fees", "Listing", r"fees?"),
    Topic("lease_term", "Lease terms", "Listing", r"lease (?:length|terms?)|month[- ]to[- ]month"),
    Topic(
        "utilities",
        "Utilities and internet",
        "Listing",
        r"utilit(?:y|ies)|bills|electricity|water bill|internet|wi-?fi|covered in (?:the )?rent",
    ),
    Topic(
        "availability",
        "Availability and move-in",
        "Listing",
        r"move[- ]in|available (?:rooms?|units?)"
        r"|(?:rooms?|units?) (?:are |is )?(?:available|open)|(?:is|still) (?:it )?available",
    ),
    Topic("parking", "Parking", "Amenities", r"park(?:ing)?|garages?|carports?|driveway"),
    Topic("laundry", "Laundry", "Amenities", r"laundry|washers?|dryers?"),
    Topic("pets", "Pets", "Amenities", r"pets?|dogs?|cats?|kitten|kitty|pupp(?:y|ies)"),
    Topic("furnishings", "Furnishings", "Amenities", r"(?:un)?furnished|furnishings|furniture"),
    Topic("amenities", "Other amenities", "Amenities", r"amenities|air conditioning|storage|gym"),
    Topic(
        "tour_times",
        "Tour times and instructions",
        "Tours",
        r"tours?|showings?|viewings?|see (?:the )?(?:place|property|unit|room)",
    ),
    Topic("application", "How to apply", "Tours", r"apply|applying|application process"),
    Topic(
        "occupancy",
        "Current occupancy",
        "Household",
        r"(?:other|current|existing) (?:tenants?|roommates?|residents?|occupants?)"
        r"|(?:any|many) (?:people|tenants?|roommates?|residents?|occupants?)"
        r"|(?:people|roommates?|tenants?|residents?) (?:are |currently )?(?:live|living|share)"
        r"|(?:people|tenants?|roommates?|residents?) (?:are )?(?:already )?there"
        r"|there (?:any )?(?:tenants?|roommates?|residents?)"
        r"|household (?:size|occupancy|setup|like)|current occupancy",
    ),
    Topic(
        "rooms",
        "Occupied and open rooms",
        "Household",
        r"(?:rooms?|bedrooms?) (?:are |is )?(?:taken|occupied|vacant)"
        r"|(?:taken|occupied|vacant) (?:rooms?|bedrooms?)",
    ),
    Topic(
        "shared_spaces",
        "Shared spaces",
        "Household",
        r"shared (?:spaces?|areas?|kitchens?|bathrooms?|living rooms?)"
        r"|(?:kitchens?|bathrooms?) (?:is |are )?shared|share (?:a |the )?(?:kitchen|bathroom)",
    ),
    Topic("quiet_hours", "Quiet hours", "Household", r"quiet hours|noise"),
    Topic("smoking", "Smoking", "Household", r"smok\w*|vap(?:e|ing)"),
    Topic("guests", "Guests", "Household", r"guests?|visitors?"),
    Topic("house_rules", "Other house rules", "Household", r"house rules|chores|cleaning schedule"),
    Topic(
        "household_routines",
        "Shared household routines",
        "Household",
        r"routines?|household schedules?|work schedules?|lifestyle",
    ),
)
FIELD_KEYS = {topic.key for topic in TOPICS}
HOUSEHOLD_KEYS = {topic.key for topic in TOPICS if topic.group == "Household"}
TOPIC_PATTERNS = [(t, re.compile(rf"\b(?:{t.pattern})\b", re.I)) for t in TOPICS]
HOUSEHOLD_TOPIC = next(pattern for topic, pattern in TOPIC_PATTERNS if topic.key == "occupancy")
CURRENT_FACTS = [
    pattern
    for topic, pattern in TOPIC_PATTERNS
    if topic.key in {"rooms", "occupancy", "tour_times", "household_routines"}
]
PHOTOS = re.compile(r"\b(?:photos?|pictures?|images?|gallery|pics)\b", re.I)
BOOK_TOUR = re.compile(
    r"\b(?:book|schedule|arrange|reserve|confirm|set up)\s+(?:(?:me|us)\s+)?"
    r"(?:(?:a|an|the|my|our)\s+)?(?:tour|showing|viewing)\b"
    r"|\b(?:can|could|may) (?:i|we) tour\b.{0,25}\b(?:today|tomorrow|at \d|this weekend|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)
Detail = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


class Photo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    caption: Annotated[Detail, StringConstraints(max_length=120)] = ""

    @field_validator("url")
    @classmethod
    def shareable_url(cls, url: HttpUrl) -> HttpUrl:
        if url.username or url.password:
            raise ValueError("Use a public photo link without embedded credentials")
        return url


class ProfileQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[Detail, StringConstraints(min_length=2, max_length=240)]
    answer: Annotated[Detail, StringConstraints(min_length=1)]

    @field_validator("question", "answer")
    @classmethod
    def shareable(cls, text: str) -> str:
        if PRIVATE_TENANT_QUESTION.search(text):
            raise ValueError("Keep residents’ personal details out of reusable answers")
        return text


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(default=0, ge=0)
    details: dict[str, Detail] = Field(default_factory=dict)
    photos: list[Photo] = Field(default_factory=list, max_length=12)
    questions: list[ProfileQuestion] = Field(default_factory=list, max_length=20)

    @field_validator("details")
    @classmethod
    def known_fields(cls, details: dict[str, str]) -> dict[str, str]:
        if details.keys() - FIELD_KEYS:
            raise ValueError("Use the fields in the property profile template")
        if any(
            PRIVATE_TENANT_QUESTION.search(details[key]) for key in details.keys() & HOUSEHOLD_KEYS
        ):
            raise ValueError("Use aggregate household details and omit residents’ personal traits")
        return {key: value for key, value in details.items() if value}


def template() -> list[dict[str, str]]:
    return [{"key": t.key, "label": t.label, "group": t.group} for t in TOPICS]


def needs_current_details(question: str) -> bool:
    return bool(PHOTOS.search(question)) or any(
        pattern.search(question) for pattern in CURRENT_FACTS
    )


def profile_hit(prop: str, profile: Profile, question: str) -> dict | None:
    """Return a single citable answer when the manager filled all recognized topics."""
    photo_match = PHOTOS.search(question)
    photos = photo_match is not None
    # In "photos of the shared kitchen", the kitchen identifies the photo subject.
    topic_question = question
    if photo_match and re.match(r"\s+(?:of|for|showing)\b", question[photo_match.end() :], re.I):
        subject_end = re.search(
            r"\band\s+(?:what|when|can|could|is|are|how|do)\b", question[photo_match.end() :], re.I
        )
        topic_question = question[: photo_match.start()]
        if subject_end:
            topic_question += question[photo_match.end() + subject_end.start() :]
    topics = [t for t, pattern in TOPIC_PATTERNS if pattern.search(topic_question)]
    keys = {t.key for t in topics}
    if "utilities" in keys and not re.search(
        r"\b(?:how much|price|cost|what is (?:the )?rent)\b", question, re.I
    ):
        topics = [t for t in topics if t.key != "rent"]
    if not (topics or photos):
        return None
    if any(t.key not in profile.details for t in topics) or (photos and not profile.photos):
        return None
    lines = [f"{t.label}: {profile.details[t.key]}" for t in topics]
    spoken = ""
    if photos:
        spoken = " ".join([*lines, "I’ll include the property photo links in your email recap."])
        lines.extend(f"{photo.caption or 'Photo'}: {photo.url}" for photo in profile.photos)
    keys = [t.key for t in topics] + (["photos"] if photos else [])
    labels = [t.label for t in topics] + (["Photos"] if photos else [])
    return {
        "chunk_id": f"{prop}:profile:{'+'.join(keys)}",
        "section": ", ".join(labels),
        "text": "\n".join(lines),
        "version": str(profile.revision),
        "spoken_quote": spoken,
    }

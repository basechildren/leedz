"""Property details: what the manager knows that the lease packet does not say.

Each property has one profile, edited live in the console (Properties) and stored in the meta
document ``profile-<property>``. Every save raises ``revision``; the search index is kept per
revision and content digest, so the next inquiry sees an edit without a rebuild or a stale
cache. The profile is searched next to the lease packet and cited as "Property details:
Parking". Answers the manager types in a follow-up and chooses to keep land in its Q&A.

Fair housing: there are no fields for protected characteristics (race, color, national origin,
religion, sex, familial status, disability; Colorado and many cities add age, sexual
orientation and more). Free text that looks like one gets a warning in the console and is left
out of answers sentence by sentence. Per-tenant notes are used only when the tenant agreed to
share them. Questions about current residents' protected traits are declined politely, with
the household's general details instead (``about_residents``).
"""

import functools
import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import bm25s
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from leadpulse.config import Settings
from leadpulse.normalization import normalize_question
from leadpulse.retrieval import PACKETS, Chunk, Handbook, tokenize

PROFILE_KEY = "profile-"
LEGACY_NOTES = "notes-"  # answers saved before the profile existed; read into its Q&A
DOCUMENT = "Property details"
MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
PHOTOS_PER_REPLY = 3


# --- Fair housing ---------------------------------------------------------------------------

# Age words mark a question about residents ("how old are the roommates"), but in a
# property's own text they are ordinary ("100-year-old house", "applicants over age 18").
_AGE = r"young|old|older|ages?|how old"
_TRAITS = (
    r"race|racial|races|ethnic(?:ity|ities)?|asian|hispanic|latin[oax]s?|african|caucasian|arab|"
    r"nationalit(?:y|ies)|national origins?|immigrants?|citizens?(?:hip)?|"
    r"religion|religious|christians?|muslims?|jewish|jews|hindus?|catholics?|buddhists?|"
    r"atheists?|sikhs?|gay|lesbian|bisexual|transgender|queer|lgbtq?|sexual orientation|"
    r"gender|male|female|men|women|girls?|guys|boys?|ladies|"
    r"kids?|child(?:ren)?|bab(?:y|ies)|toddlers?|teens?|teenagers?|pregnant|"
    r"(?<!single-)(?<!single )famil(?:y|ies)|married|"
    r"disabled|disabilit(?:y|ies)|handicap(?:ped)?|wheelchair|mental(?:ly)? ill|"
    r"elderly|seniors?|retirees?|" + _AGE
)
TRAIT = re.compile(rf"\b(?:{_TRAITS})\b", re.I)
# Colour words count only when they describe people: "white kitchen cabinets" is fine.
COLOR = re.compile(
    r"\b(?:black|white|brown)\s+(?:people|persons?|tenants?|roommates?|housemates?|folks|"
    r"residents?|neighbou?rs?|famil(?:y|ies)|guys|men|women|girls|boys)\b"
    r"|\b(?:are|is)\s+(?:they|he|she|everyone|the\s+\w+)\s+(?:all\s+)?(?:black|white)\b",
    re.I,
)
# Who a question is about: current residents or neighbours (not the prospect).
RESIDENTS = re.compile(
    r"\b(?:roommates?|housemates?|flatmates?|tenants?|residents?|neighbou?rs?|occupants?|"
    r"people (?:who )?(?:live|living)|other people|who (?:else )?lives?|living there|"
    r"live there|in the house|household)\b"
    r"|\bare there (?:any )?(?=" + _TRAITS + r")",
    re.I,
)
# "they" only as the subject of a trait question: "are they all women", "what religion are
# they". "Do they allow kids?" asks about the landlord's policy and is answered normally.
THEY = re.compile(
    rf"\b(?:are|is)\s+(?:they|everyone|all of them)\s+(?:all\s+|mostly\s+)?(?:{_TRAITS})\b"
    rf"|\b(?:{_TRAITS})\s+(?:are|is)\s+(?:they|everyone)\b",
    re.I,
)
# The prospect talking about themselves: "I'm a woman", "my kids", "we have a baby".
SELF = re.compile(
    r"(?:\b(?:i am|i'm|im|i have|i've got|we are|we're|we have|my|our|me and my|with my|"
    r"as an?|for my|bring my|bringing my)\s+(?:an?\s+|two\s+|\d+\s+)?(?:\w+\s+)?)$",
    re.I,
)
# Private regardless of trait: names and contact details of residents.
CONTACT = re.compile(
    r"\b(?:names?|phone numbers?|numbers?|emails?|contact (?:info|details)|instagram|socials?)\b"
    r".{0,30}\b(?:roommates?|housemates?|tenants?|residents?|neighbou?rs?|occupants?)\b"
    r"|\b(?:roommates?|housemates?|tenants?|residents?|neighbou?rs?|occupants?)(?:'s?)?\s+"
    r"(?:names?|phone numbers?|emails?|contact (?:info|details))\b",
    re.I,
)
_STORED = _TRAITS.removesuffix("|" + _AGE)
PROTECTED = re.compile(rf"\b(?:{_STORED})\b|(?:{COLOR.pattern})", re.I)


def looks_protected(text: str) -> bool:
    return bool(PROTECTED.search(text or ""))


def safe_text(text: str) -> str:
    """The text without any sentence that mentions a protected characteristic."""
    parts = re.split(r"(?<=[.!?;])\s+|\n+", text or "")
    return " ".join(p.strip() for p in parts if p.strip() and not looks_protected(p))


def about_residents(text: str) -> bool:
    """True for a question about current residents' or neighbours' protected traits or
    contact details ("what ethnicity are the roommates", "are they all women", "any kids
    living there"). False when the prospect describes themselves or their own household
    ("I'm a woman, are the roommates quiet?", "Can I have kids in the unit?")."""
    if CONTACT.search(text) or COLOR.search(text) or THEY.search(text):
        return True
    if not RESIDENTS.search(text):
        return False
    for match in TRAIT.finditer(text):
        if not SELF.search(text[: match.start()]):
            return True
    return False


CLAUSE = re.compile(
    r",?\s+(?:and|also|plus|but)\s+(?=(?:what|when|where|how|is|are|do|does|can|could|would|"
    r"will|any)\b)|;\s*|,\s+(?=(?:what|when|where|how|is|are|do|does|can|could)\b)",
    re.I,
)


def clauses(sentence: str) -> list[str]:
    """A sentence split where it starts a new question ("Are they all women and what are the
    quiet hours?"), so a declined part never takes a legitimate question with it."""
    parts = [c.strip(" ,") for c in CLAUSE.split(sentence) if c and c.strip(" ,")]
    if len(parts) < 2:
        return parts
    end = "?" if sentence.rstrip().endswith("?") else ""
    return [p[0].upper() + p[1:] + ("" if p[-1] in ".?!" else end) for p in parts]


PRIVATE_REPLY = "We don't share personal characteristics of the people who live here"


def decline_text(profile: Profile | None) -> str:
    house = household_text(profile) if profile else ""
    if house:
        return f"{PRIVATE_REPLY}, but here is what I can tell you about the household: {house}"
    return (
        f"{PRIVATE_REPLY}. We're happy to tell you about the home itself, like the rooms,"
        " shared spaces and house rules."
    )


# --- Template ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Topic:
    key: str
    label: str
    group: str
    pattern: str  # what questions about it look like (for "needs current details")
    hint: str = ""


# The sections follow the order a prospect asks: what it costs, when they can move in, what
# the home has, who they would live with, then how to see it and apply.
COST, MOVE_IN, HOME, HOUSEHOLD, TOURS, APPLY, OTHER = (
    "Price and fees",
    "Availability and lease",
    "The home",
    "Household and house rules",
    "Tours and applying",
    "Screening, signing and move-in",
    "Contact and other",
)
TOPICS = (
    Topic(
        "rent",
        "Rent and what's included",
        COST,
        r"rent|monthly (?:price|cost)|total price",
        "$1,450 a month per room, water and trash included",
    ),
    Topic(
        "deposits",
        "Deposit",
        COST,
        r"(?:security |pet )?deposits?",
        "One month's rent, refunded within 30 days of move-out",
    ),
    Topic("fees", "Fees", COST, r"fees?", "$45 application fee, $250 pet fee, no admin fee"),
    Topic(
        "utilities",
        "Utilities and internet",
        COST,
        r"utilit(?:y|ies)|bills|electricity|water bill|internet|wi-?fi|covered in (?:the )?rent",
        "Electricity split between rooms (about $40 each), 1 Gbps Wi-Fi included",
    ),
    Topic(
        "availability",
        "Move-in dates",
        MOVE_IN,
        r"move[- ]in|available (?:rooms?|units?)|(?:rooms?|units?) (?:are |is )?(?:available|open)"
        r"|(?:is|still) (?:it )?available",
        "Earliest and usual move-in dates. List open units below.",
    ),
    Topic(
        "unit_types",
        "Floor plans and other units",
        MOVE_IN,
        r"floor ?plans?|unit types?|studios?|(?:one|two|three|1|2|3)[- ]bed(?:room)?s?|other units?"
        r"|square (?:feet|footage)|sq\.? ?ft|waitlist|wait list",
        "Studios, 1 and 2 bedrooms; what is open now; waitlist",
    ),
    Topic(
        "lease_term",
        "Lease terms",
        MOVE_IN,
        r"lease (?:length|terms?)|month[- ]to[- ]month",
        "12-month lease; 6 months for a $100 a month premium",
    ),
    Topic(
        "location",
        "Location and transit",
        HOME,
        r"neighbou?rhood|location|located|transit|commute|bus (?:stop|line|route)s?"
        r"|walk(?:ing|able)? (?:distance|to)|close to|near(?:by)? (?:campus|downtown|transit)",
        "10-minute walk to campus, bus stop on the corner, grocery store two blocks away",
    ),
    Topic(
        "parking",
        "Parking",
        HOME,
        r"park(?:ing)?|garages?|carports?|driveway",
        "Free street parking; one driveway spot for $50 a month",
    ),
    Topic(
        "laundry",
        "Laundry",
        HOME,
        r"laundry|washers?|dryers?",
        "Free washer and dryer in the basement",
    ),
    Topic(
        "pets",
        "Pets",
        HOME,
        r"pets?|dogs?|cats?|kitten|kitty|pupp(?:y|ies)",
        "Cats and dogs under 40 lb, $250 pet fee, service animals always welcome",
    ),
    Topic(
        "furnishings",
        "Furnishings",
        HOME,
        r"(?:un)?furnished|furnishings|furniture",
        "Bedrooms unfurnished; kitchen and living room furnished",
    ),
    Topic(
        "amenities",
        "Other amenities",
        HOME,
        r"amenities|air conditioning|storage|gym",
        "Central air, dishwasher, backyard, bike storage",
    ),
    Topic(
        "occupancy",
        "Current tenants or roommates",
        HOUSEHOLD,
        r"(?:other|current|existing) (?:tenants?|roommates?|residents?|occupants?)"
        r"|(?:any|many) (?:people|tenants?|roommates?|residents?|occupants?)"
        r"|(?:people|roommates?|tenants?|residents?) (?:are |currently )?(?:live|living|share)"
        r"|household",
        'How many people live there now, e.g. "2 roommates"',
    ),
    Topic(
        "shared_spaces",
        "Shared spaces",
        HOUSEHOLD,
        r"shared (?:spaces?|areas?|kitchens?|bathrooms?|living rooms?)|share (?:a |the )?\w+",
        "Kitchen, bathrooms, living room, yard",
    ),
    Topic(
        "quiet_hours",
        "Quiet hours",
        HOUSEHOLD,
        r"quiet hours|noise|quiet",
        "10 pm to 7 am on weeknights",
    ),
    Topic("smoking", "Smoking", HOUSEHOLD, r"smok\w*|vap(?:e|ing)", "No smoking or vaping indoors"),
    Topic(
        "guests",
        "Guests",
        HOUSEHOLD,
        r"guests?|visitors?|overnight",
        "Overnight guests up to 3 nights a week",
    ),
    Topic(
        "house_rules",
        "Other house norms",
        HOUSEHOLD,
        r"house rules|chores|clean\w*",
        "Pets in the home, cleaning, other norms",
    ),
    Topic(
        "tour_times",
        "Tours and how to book",
        TOURS,
        r"tours?|showings?|viewings?|see (?:the )?(?:place|property|unit|room)",
        "Weekdays 4-7 pm and Saturdays; reply with a time or book at example.com/tour",
    ),
    Topic(
        "application",
        "How to apply",
        TOURS,
        r"apply|applying|application process|requirements|credit (?:check|score)|income",
        "Online form, photo ID, proof of income of 3x rent, credit check",
    ),
    Topic(
        "screening",
        "Screening and verification",
        APPLY,
        r"screening|background check|credit (?:check|score|history)|no credit|verif\w*|pay ?stubs?"
        r"|proof of income|income requirement|employment|evictions?|ssn|social security|itin",
        "Income 3x rent checked with pay stubs or an offer letter; credit and eviction check",
    ),
    Topic(
        "guarantor",
        "Guarantors and co-signers",
        APPLY,
        r"guarant\w*|co-?signers?|cosign\w*|parents? (?:sign|pay)",
        "Guarantor earning 5x rent signs a guaranty; verified like an applicant",
    ),
    Topic(
        "co_applicants",
        "Roommates and co-applicants",
        APPLY,
        r"roommates?|co-?applicants?|share (?:the )?(?:apartment|unit|room)|split (?:the )?rent"
        r"|another person|partner|matching|sub-?let\w*|sub-?leas\w*",
        "Every adult applies and signs; rent does not change with the number of residents",
    ),
    Topic(
        "payment",
        "Payment methods",
        APPLY,
        r"cashier'?s? checks?|money orders?|certified (?:funds|check)|cash|pay(?:ing|ment)? "
        r"(?:the )?(?:deposit|rent|first month)|how (?:do|can) i pay|zelle|venmo|ach|portal",
        "Deposit by cashier's check, money order or portal ACH; rent through the portal",
    ),
    Topic(
        "lease_documents",
        "Lease documents and signing",
        APPLY,
        r"lease (?:documents?|copy|agreement)|sign(?:ing)? (?:the )?lease|e-?sign|docusign"
        r"|send (?:me )?(?:the )?(?:lease|application)|holding",
        "Lease and application emailed on request; e-signed; deposit holds the unit",
    ),
    Topic(
        "move_in_costs",
        "Move-in costs and move-in day",
        APPLY,
        r"move[- ]in (?:costs?|day|total|fees?)|due at (?:signing|move[- ]in)|first month|prorat\w*"
        r"|keys?|inspection|renter'?s insurance",
        "First month plus deposit due before keys; move-in inspection; renter's insurance",
    ),
    Topic(
        "contact",
        "Contact",
        OTHER,
        r"contact|reach|call|phone|email",
        "Best way and hours to reach the manager",
    ),
    Topic("other", "Other details", OTHER, r"", "Anything else prospects ask about"),
)
FIELD_KEYS = {topic.key for topic in TOPICS}
LABELS = {topic.key: topic.label for topic in TOPICS}
TOPIC_PATTERNS = [(t, re.compile(rf"\b(?:{t.pattern})\b", re.I)) for t in TOPICS if t.pattern]
# Questions only today's details answer: who lives there, tours, what is open now. A lease
# clause about "move-in inspection" or "move-in fees" is still searched in the lease.
CURRENT_FACTS = [
    pattern for topic, pattern in TOPIC_PATTERNS if topic.key in {"occupancy", "tour_times"}
] + [
    re.compile(
        r"\b(?:available (?:rooms?|units?)|(?:rooms?|units?) (?:are |is )?(?:available|open)"
        r"|(?:is|still) (?:it )?available|when can (?:i|we) move in|earliest move[- ]in)\b",
        re.I,
    )
]
# Where a lease packet already says something, the first draft starts from that clause.
SEED_FROM = {
    "rent": ("Rent",),
    "deposits": ("Security Deposit", "Deposits"),
    "utilities": ("Utilities", "Shared Utilities"),
    "parking": ("Parking",),
    "pets": ("Pets", "Permitted Items"),
    "lease_term": ("Lease Term",),
    "smoking": ("Smoking Policy",),
    "guests": ("Guests",),
    "application": ("How to apply (rental application)",),
}

PHOTOS = re.compile(r"\b(?:photos?|pictures?|images?|gallery|pics|video tour)\b", re.I)
# Words a photo request may use besides the photo word; anything else is another question.
PHOTO_ONLY = frozenset(
    "able send over recent current latest new available room unit apartment place property "
    "building house home see share some more few interior exterior kitchen bedroom bathroom "
    "also please us email attach look view".split()
)
BOOK_TOUR = re.compile(
    r"\b(?:book|schedule|arrange|reserve|confirm|set up)\s+(?:(?:me|us)\s+)?"
    r"(?:(?:a|an|the|my|our)\s+)?(?:tour|showing|viewing)\b"
    r"|\b(?:can|could|may) (?:i|we) tour\b.{0,25}\b(?:today|tomorrow|at \d|this weekend|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)

Detail = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]


class Unit(BaseModel):
    model_config = ConfigDict(extra="ignore")
    unit: Short = ""
    beds: Short = ""
    baths: Short = ""
    price: Short = ""
    available: Short = ""


class Room(BaseModel):
    model_config = ConfigDict(extra="ignore")
    room: Short = ""
    status: str = Field(default="available", pattern="^(occupied|available)$")
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class TenantNote(BaseModel):
    """A lifestyle note a current tenant agreed to share ("works night shifts")."""

    model_config = ConfigDict(extra="ignore")
    label: Short = ""  # "Room 2", never a name
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    consent: bool = False


class Photo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^[a-f0-9]{12,32}$")
    name: Short = ""
    caption: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    content_type: str = Field(pattern=r"^image/(jpeg|png|webp)$")
    size: int = Field(default=0, ge=0)
    at: float = 0


class ProfileQuestion(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12], max_length=40)
    question: Annotated[Detail, StringConstraints(min_length=2, max_length=240)]
    answer: Annotated[Detail, StringConstraints(min_length=1)]
    at: float = 0
    inquiry: str = ""


class Profile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    revision: int = Field(default=0, ge=0)
    updated: float | None = None
    details: dict[str, Detail] = Field(default_factory=dict)
    units: list[Unit] = Field(default_factory=list, max_length=50)
    rooms: list[Room] = Field(default_factory=list, max_length=20)
    tenants: list[TenantNote] = Field(default_factory=list, max_length=20)
    photos: list[Photo] = Field(default_factory=list, max_length=MAX_PHOTOS)
    questions: list[ProfileQuestion] = Field(default_factory=list, max_length=200)

    @field_validator("details")
    @classmethod
    def known_fields(cls, details: dict[str, str]) -> dict[str, str]:
        if details.keys() - FIELD_KEYS:
            raise ValueError("Use the fields in the property profile template")
        return {key: value for key, value in details.items() if value}


def template() -> list[dict[str, str]]:
    return [{"key": t.key, "label": t.label, "group": t.group, "hint": t.hint} for t in TOPICS]


def warnings(profile: Profile) -> list[str]:
    """Labels of fields whose text looks like a protected characteristic. That text is never
    used in answers; the console shows these so the manager can remove it."""
    out = [LABELS[k] for k, v in profile.details.items() if looks_protected(v)]
    out += [
        f"Room {r.room or i + 1}" for i, r in enumerate(profile.rooms) if looks_protected(r.notes)
    ]
    out += [
        f"Tenant note {t.label or i + 1}"
        for i, t in enumerate(profile.tenants)
        if looks_protected(t.notes)
    ]
    out += [
        f"Q&A: {q.question[:40]}"
        for q in profile.questions
        if looks_protected(q.question) or looks_protected(q.answer)
    ]
    return out


@functools.cache
def starting_details(prop: str) -> dict:
    """The demo profile shipped with a property's packet (``details.json``), if any."""
    path = PACKETS / prop / "details.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text())


def seed(book: Handbook, prop: str) -> Profile:
    """A first draft for a property nobody has edited yet: the packet's demo details, with the
    lease packet's clauses for any field they leave empty."""
    start = starting_details(prop)
    chunks = book.chunks(prop)  # pyright: ignore[reportArgumentType]
    details = dict(start.get("details", {}))
    for key, titles in SEED_FROM.items():
        if key in details:
            continue
        for title in titles:
            hit = next((c for c in chunks if c.section.lower() == title.lower()), None)
            if hit:
                details[key] = hit.text.strip()[:2000]
                break
    return Profile(details=details, units=start.get("units", []), rooms=start.get("rooms", []))


def needs_current_details(question: str) -> bool:
    """Questions only current information answers (occupancy, tours, availability, photos)."""
    return bool(PHOTOS.search(question)) or any(p.search(question) for p in CURRENT_FACTS)


def photo_only(question: str) -> bool:
    """A request for photos and nothing else ("Could you send recent pictures of the rooms?")."""
    if not PHOTOS.search(question):
        return False
    words = [w for w in tokenize(PHOTOS.sub(" ", question)) if w not in PHOTO_ONLY]
    return not words


# --- What answers may use ---------------------------------------------------------------------


def household_text(profile: Profile) -> str:
    """The household as a prospect may hear it: counts, rooms, shared spaces, norms, and only
    the tenant notes shared with consent. Protected characteristics never appear."""
    d = profile.details
    lines = []
    if safe_text(d.get("occupancy", "")):
        lines.append(f"Current tenants: {safe_text(d['occupancy']).rstrip('.')}.")
    rooms = [r for r in profile.rooms if r.room]
    if rooms:
        listed = "; ".join(
            f"{r.room}: {r.status}" + (f" ({safe_text(r.notes)})" if safe_text(r.notes) else "")
            for r in rooms
        )
        lines.append(f"Rooms: {listed}.")
    for key in ("shared_spaces", "quiet_hours", "smoking", "guests", "house_rules"):
        if safe_text(d.get(key, "")):
            lines.append(f"{LABELS[key]}: {safe_text(d[key])}".rstrip(".") + ".")
    shared = [
        f"{t.label or 'a tenant'}: {safe_text(t.notes)}"
        for t in profile.tenants
        if t.consent and safe_text(t.notes)
    ]
    if shared:
        lines.append("Shared by the current tenants: " + "; ".join(shared) + ".")
    return " ".join(lines)


def facts_text(profile: Profile) -> str:
    """Every detail a prospect may hear, one line each, for the voice agent's instructions.
    Protected characteristics are left out exactly as in search results."""
    lines = []
    household = {"occupancy", "shared_spaces", "quiet_hours", "smoking", "guests", "house_rules"}
    for topic in TOPICS:
        text = safe_text(profile.details.get(topic.key, ""))
        if text and topic.key not in household:
            lines.append(f"- {topic.label}: {text}")
    for key in ("quiet_hours", "smoking", "guests", "shared_spaces", "house_rules"):
        text = safe_text(profile.details.get(key, ""))
        if text:
            lines.append(f"- {LABELS[key]}: {text}")
    for c in chunks("", profile):
        if c.chunk_id.endswith(":units") or c.chunk_id.endswith(":household"):
            lines.append(f"- {c.section}: {c.text}")
    for item in profile.questions:
        answer = safe_text(item.answer)
        if answer and not looks_protected(item.question):
            lines.append(f"- Q: {item.question} A: {answer}")
    return "\n".join(lines)


@dataclass(frozen=True)
class DetailChunk(Chunk):
    """A piece of the property details, searched like a lease clause."""

    @property
    def url(self) -> str:
        return ""

    @property
    def citation(self) -> str:
        return f"{DOCUMENT}: {self.section}"


def chunks(prop: str, profile: Profile) -> list[DetailChunk]:
    version = str(profile.revision)

    def chunk(key: str, title: str, text: str) -> DetailChunk:
        return DetailChunk(
            chunk_id=f"{prop}:details:r{version}:{key}",
            property_id=prop,
            document=DOCUMENT,
            document_slug="details",
            page=0,
            section=title,
            section_number="",
            text=text,
            version=version,
        )

    household = {"occupancy", "shared_spaces", "quiet_hours", "smoking", "guests", "house_rules"}
    out = []
    for topic in TOPICS:
        text = safe_text(profile.details.get(topic.key, ""))
        if text and topic.key not in household:
            out.append(chunk(topic.key, topic.label, text))
    for key in sorted(household):  # each norm on its own, so "quiet hours?" quotes just that
        text = safe_text(profile.details.get(key, ""))
        if text and key != "occupancy":
            out.append(chunk(key, LABELS[key], text))
    units = [u for u in profile.units if u.unit and u.available.casefold() != "occupied"]
    if units:
        lines = []
        for u in units:
            parts = [
                f"{u.beds} bed" if u.beds else "",
                f"{u.baths} bath" if u.baths.isdecimal() else u.baths,
                u.price,
                f"available {u.available}" if u.available else "",
            ]
            lines.append(f"Unit {u.unit}: " + ", ".join(p for p in parts if p) + ".")
        out.append(chunk("units", "Available units", " ".join(lines)))
    house = household_text(profile)
    if house:
        out.append(chunk("household", "Current household and roommates", house))
    for item in profile.questions:
        answer = safe_text(item.answer)
        if answer and not looks_protected(item.question):
            out.append(chunk(f"qa-{item.id}", item.question, answer))
    return out


# Chunks that carry a topic under another name: the household summary answers occupancy
# questions and the units table answers availability questions.
TOPIC_CHUNKS = {"occupancy": "household", "availability": "units"}


class DetailsIndex:
    """BM25 over one revision of a property's details."""

    def __init__(self, prop: str, profile: Profile):
        self.version = str(profile.revision)
        self.chunks = chunks(prop, profile)
        corpus = [c.tokens for c in self.chunks]
        self.vocabulary = frozenset(t for tokens in corpus for t in tokens)
        self.bm25 = None
        if corpus:
            self.bm25 = bm25s.BM25()
            self.bm25.index(corpus, show_progress=False)

    def search(self, query: str, k: int) -> list[dict]:
        tokens = [t for t in tokenize(normalize_question(query)) if t in self.vocabulary]
        if not tokens or self.bm25 is None:
            return []
        ids, scores = self.bm25.retrieve(
            [tokens], k=min(max(k * 4, 12), len(self.chunks)), show_progress=False
        )
        asked = set(tokens)
        # A question that names a topic ("monthly rent", "how many roommates") prefers that
        # topic's section over one that merely shares a word ("paid monthly" under Parking).
        topics = {t.key for t, pattern in TOPIC_PATTERNS if pattern.search(query)}
        if "occupancy" in topics:
            topics.discard("co_applicants")
        topics |= {TOPIC_CHUNKS[k] for k in topics if k in TOPIC_CHUNKS}
        ranked = []
        for i, score in zip(ids[0], scores[0], strict=True):
            if score <= 0:
                continue
            c = self.chunks[int(i)]
            title = set(tokenize(c.section))
            bonus = len(asked & title) / len(title) if title else 0.0
            if c.chunk_id.rsplit(":", 1)[1] in topics:
                bonus += 1.0
            ranked.append((float(score) + bonus, c))
        ranked.sort(key=lambda pair: -pair[0])
        return [
            {
                **c.__dict__,
                "url": c.url,
                "citation": c.citation,
                "score": round(score, 4),
                "source": "profile",
            }
            for score, c in ranked[:k]
        ]


_INDEXES: dict[tuple[str, int, str], DetailsIndex] = {}


def index(prop: str, profile: Profile | None) -> DetailsIndex | None:
    """The details index for exactly this revision and content. Keyed by a digest as well, so
    two stores that reuse a revision number (tests, a reset emulator) never share one."""
    if not profile or not (profile.revision or profile.details):
        return None
    digest = hashlib.sha256(profile.model_dump_json().encode()).hexdigest()[:16]
    key = (prop, profile.revision, digest)
    if key not in _INDEXES:
        if len(_INDEXES) > 64:
            _INDEXES.clear()
        _INDEXES[key] = DetailsIndex(prop, profile)
    return _INDEXES[key]


# --- Photos -----------------------------------------------------------------------------------


def photo_kind(data: bytes) -> str | None:
    """The image type from its first bytes; the browser's content type is not trusted."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def new_photo(name: str, caption: str, data: bytes) -> Photo:
    kind = photo_kind(data)
    if kind is None:
        raise ValueError("Upload a JPEG, PNG or WebP image")
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("Photos can be at most 5 MB")
    clean = re.sub(r"[^\w. -]+", "", name)[:60] or "photo"
    return Photo(
        id=uuid.uuid4().hex[:16],
        name=clean,
        caption=caption[:120],
        content_type=kind,
        size=len(data),
        at=time.time(),
    )


def photo_path(prop: str, photo: Photo) -> str:
    return f"properties/{prop}/photos/{photo.id}.{PHOTO_TYPES[photo.content_type]}"


def _local(cfg: Settings) -> Path:
    return Path(cfg.sqlite_path).parent / "photos"


def _blob(cfg: Settings, path: str):
    from google.cloud import storage

    return storage.Client(project=cfg.google_cloud_project).bucket(cfg.handbook_bucket).blob(path)


def write_photo(cfg: Settings, prop: str, photo: Photo, data: bytes) -> None:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        _blob(cfg, path).upload_from_string(data, content_type=photo.content_type, timeout=30)
        return
    target = _local(cfg) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def read_photo(cfg: Settings, prop: str, photo: Photo) -> bytes:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        return _blob(cfg, path).download_as_bytes(timeout=15)
    return (_local(cfg) / path).read_bytes()


def delete_photo(cfg: Settings, prop: str, photo: Photo) -> None:
    path = photo_path(prop, photo)
    if cfg.handbook_bucket:
        from google.api_core.exceptions import NotFound

        try:
            _blob(cfg, path).delete(timeout=15)
        except NotFound:
            pass
        return
    (_local(cfg) / path).unlink(missing_ok=True)

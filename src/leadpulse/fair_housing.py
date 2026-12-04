"""Fair-housing safeguards for resident privacy and property profile text.

Protected characteristics (race, colour, religion, sex, national origin, disability, family
status, age, sexual orientation) are never shared about current residents and never indexed
into property-details answers. Questions asking about current residents' traits are declined
politely, while questions about the prospect's own household are answered normally.
"""

import re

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
    r"people (?:who )?(?:live|living)|other people|who (?:else )?lives?|living (?:there|here)|"
    r"live (?:there|here)|in the (?:house|building|complex)|household)\b"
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
# Private regardless of trait: names, contact details, and personal history/tenure of residents.
_RESIDENT = r"(?:roommates?|housemates?|flatmates?|tenants?|residents?|neighbou?rs?|occupants?)"
CONTACT = re.compile(
    rf"\b(?:names?|phone numbers?|numbers?|emails?|contact (?:info|details)|instagram|socials?)\b"
    rf".{{0,30}}\b{_RESIDENT}\b"
    rf"|\b{_RESIDENT}(?:'s?)?\s+"
    rf"(?:names?|phone numbers?|emails?|contact (?:info|details)|jobs?|majors?|workplaces?)\b"
    rf"|\bhow long\b.{{0,35}}\b{_RESIDENT}\b.{{0,25}}\b(?:live|lived|living|stay|stayed|been)\b"
    rf"|\bwhen did\b.{{0,30}}\b{_RESIDENT}\b.{{0,20}}\bmove in\b"
    rf"|\b(?:where|what)\b.{{0,25}}\b{_RESIDENT}\b.{{0,25}}\b(?:work|do for a living|study)\b"
    rf"|\b(?:are there|many|most|all)\b.{{0,25}}\b(?:college )?students?\b"
    rf".{{0,20}}\b(?:living|live)\s+(?:here|there|in the \w+)\b"
    rf"|\b{_RESIDENT}\b.{{0,20}}\b(?:college )?students?\b",
    re.I,
)
_STORED = _TRAITS.removesuffix("|" + _AGE)
PROTECTED = re.compile(rf"\b(?:{_STORED})\b|(?:{COLOR.pattern})", re.I)

CLAUSE = re.compile(
    r",?\s+(?:and|also|plus|but)\s+(?=(?:what|when|where|how|is|are|do|does|can|could|would|"
    r"will|any)\b)|;\s*|,\s+(?=(?:what|when|where|how|is|are|do|does|can|could)\b)",
    re.I,
)
PRIVATE_REPLY = "We don't share personal characteristics of the people who live here"


def looks_protected(text: str) -> bool:
    return bool(PROTECTED.search(text or ""))


def safe_text(text: str) -> str:
    """Return ``text`` without any sentence that mentions a protected characteristic."""
    parts = re.split(r"(?<=[.!?;])\s+|\n+", text or "")
    return " ".join(p.strip() for p in parts if p.strip() and not looks_protected(p))


def about_residents(text: str) -> bool:
    """True for a question about current residents' or neighbours' protected traits or
    contact details; False when the prospect describes themselves or their own household."""
    if CONTACT.search(text) or COLOR.search(text) or THEY.search(text):
        return True
    if not RESIDENTS.search(text):
        return False
    for match in TRAIT.finditer(text):
        if not SELF.search(text[: match.start()]):
            return True
    return False


def clauses(sentence: str) -> list[str]:
    """Split a sentence where a new question starts so a declined clause stays isolated."""
    parts = [c.strip(" ,") for c in CLAUSE.split(sentence) if c and c.strip(" ,")]
    if len(parts) < 2:
        return parts
    end = "?" if sentence.rstrip().endswith("?") else ""
    return [p[0].upper() + p[1:] + ("" if p[-1] in ".?!" else end) for p in parts]

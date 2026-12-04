"""Map slang and paraphrases in a question to the wording the leases use, before BM25 search."""

import re

from leadpulse.models import PROPERTIES


def _property_name_pattern() -> str:
    """Build a regex matching all configured property titles and distinctive prefixes."""
    names: set[str] = set()
    for title in PROPERTIES.values():
        lower = title.lower()
        names.add(re.escape(lower))
        # Also match shortened references like "Aspen" or "Bay Laurel" without the housing noun.
        parts = lower.split()
        if len(parts) >= 2:
            names.add(re.escape(" ".join(parts[:-1])))
    return "|".join(sorted(names, key=len, reverse=True))


# (pattern, replacement), applied in order to whole words, ignoring case. Housing nouns and the
# property's own name are dropped: every clause is about the apartment, so they only add noise
# to the coverage check. Animal words also add "pet", because some agreements only say "no pets".
SYNONYMS: list[tuple[str, str]] = [
    # Lease length and term
    (
        r"month[- ]to[- ]month|short[- ]term(?: lease)?|short leases?|semester lease"
        r"|lease length|length of (?:the )?lease",
        "lease term",
    ),
    # Pets: name the animal and the general word, since some leases only say "no pets"
    (r"cats?|kitty|kitties|kitten|kittens|kitteh", "cat pet"),
    (r"dogs?|pup|puppy|puppies|doggo|doggy|doggie|pooch|shih tzu", "dog pet"),
    (r"pet[- ]friendly", "pets"),
    # Vehicles -> parking
    (r"whip|car|cars|truck|suv|vehicle|vehicles|buick|garage", "parking"),
    # Money terms
    (r"security money|damage deposit|caution deposit|advance deposit", "security deposit"),
    (r"bills|utility|electric bill|electricity bill|water bill", "utilities"),
    (r"wi-?fi", "internet"),
    (r"paint(?:ing)? (?:the |my )?walls?|repaint\w*|decorate|decorating", "painting alterations"),
    (r"bounced? checks?|nsf", "returned check"),
    # The landlord coming in: leases call it "right of entry"
    (r"enters?|entering|come in|comes in|let (?:him|her|themselves) in", "entry enter"),
    # Applying
    (r"apply|applying|application process|sign up", "application"),
    # Property names: the property is already selected, so its name is not a topic
    (_property_name_pattern(), ""),
    # Generic housing nouns carry no topic
    (r"crib|place|pad|unit|flat|apartment|apt|home|house|building", ""),
    # Texting abbreviations
    (r"u", "you"),
    (r"r", "are"),
    (r"ur", "your"),
]

_COMPILED = [(re.compile(r"\b(?:" + p + r")\b", re.I), r) for p, r in SYNONYMS]


def normalize_question(text: str) -> str:
    for pattern, replacement in _COMPILED:
        text = pattern.sub(replacement, text)
    return re.sub(r"\s+", " ", text).strip()

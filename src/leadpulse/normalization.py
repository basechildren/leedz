"""Query normalization for the deterministic backend: map slang and paraphrases to lease wording.

BM25 only matches words, so "can i bring my kitty" would miss a lease's "Pets" section.
``normalize_question`` rewrites a question before it is tokenized and searched (and before the
coverage check in ``answering``). Only questions are rewritten; the document index is unchanged.

The map is deliberately small and explicit. Every entry maps an informal or alternative wording to
the term the lease documents use. Generic housing nouns ("crib", "place", "unit", "apartment") are
dropped because every lease clause is about the apartment, so they carry no topic; property
names are dropped because the property is already chosen. Animal words also add "pet", because
some agreements only say "no pets of any kind".

The Gemini backend normalizes questions itself (it reads the question and picks among the
retrieved chunks), but the same normalized query is used for retrieval in both backends.
"""

import re

# (pattern, replacement). Patterns are matched case-insensitively on whole words, in order.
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
    (r"aspen court|pine court|maple flats|aspen|pine|maple", ""),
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

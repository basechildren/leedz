"""Query normalization for the deterministic backend: map slang and paraphrases to handbook words.

BM25 only matches words, so "can i bring my kitty" would miss the handbook's "Cats" section.
``normalize_question`` rewrites a question before it is tokenized and searched (and before the
coverage check in ``answering``). Only questions are rewritten; the handbook index is unchanged.

The map is deliberately small and explicit. Every entry maps an informal or alternative wording to
the term the handbooks use. Generic housing nouns ("crib", "place", "unit", "apartment") are
dropped because every handbook passage is about the apartment, so they carry no topic; property
names are dropped because the property is already chosen. "utilities" is expanded to the services
the handbooks list (electricity, gas, water, sewer, trash).

The Gemini backend normalizes questions itself (it reads the question and picks among the
retrieved chunks), but the same normalized query is used for retrieval in both backends.
"""

import re

# (pattern, replacement). Patterns are matched case-insensitively on whole words, in order.
SYNONYMS: list[tuple[str, str]] = [
    # Lease length
    (r"month[- ]to[- ]month|short[- ]term(?: lease)?|short leases?|semester lease", "lease length"),
    # Pets
    (r"kitty|kitties|kitten|kittens|kitteh", "cat"),
    (r"pup|puppy|puppies|doggo|doggy|doggie|pooch|shih tzu", "dog"),
    (r"pet[- ]friendly", "pets and animals"),
    # Vehicles -> parking
    (r"whip|car|cars|truck|suv|vehicle|vehicles|buick|garage", "parking"),
    # Money terms
    (r"security money|damage deposit|caution deposit|advance deposit", "security deposit"),
    # Utilities: expand to the concrete services the handbooks name.
    (
        r"utilities|utility|bills|electric bill|electricity bill|water bill",
        "utilities electricity gas water sewer trash",
    ),
    (r"wi-?fi", "internet"),
    # Property names: the property is already selected, so its name is not a topic
    (r"aspen court|pine court|aspen|pine", ""),
    # Generic housing nouns carry no topic
    (r"crib|place|pad|unit|flat|apartment|apt|home|house", ""),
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

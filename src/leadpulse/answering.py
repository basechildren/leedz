"""Answer an inquiry: match each sentence to a supported policy topic or send it to review.

Only whole sentences that match a topic's question pattern are answered, with the handbook quote
and page as the citation. Everything else (extra conditions, negotiation, unsupported topics) is
listed for the property manager.
"""

import re

from leadpulse.config import Settings
from leadpulse.extraction import extract
from leadpulse.models import INTENTS, Inquiry
from leadpulse.retrieval import Handbook


def analyze(inquiry: Inquiry, cfg: Settings, book: Handbook):
    facts = extract(inquiry.message, cfg)
    passages = book.evidence(inquiry.property_id)
    answers = []
    review = []
    for phrase in re.split(r"(?<=[?!.])\s+|\n+", inquiry.message):
        phrase = phrase.strip()
        if not phrase:
            continue
        q = phrase.lower().strip(" .!?")
        label = next((k for k, pattern in INTENTS.items() if re.fullmatch(pattern, q)), None)
        if label:
            answers.append({"question": phrase, **passages[label]})
        elif (
            not any(v and v.lower() in q for v in facts.values())
            or "?" in phrase
            or re.search(r"\b(please|can|could|would|rent|what|how|is it)\b", q)
        ):
            review.append(phrase)
    if not answers and not review:
        review.append("No supported policy question identified.")
    return {"fields": facts, "answers": answers, "review": review}

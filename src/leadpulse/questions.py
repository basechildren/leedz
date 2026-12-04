"""Turn an email into whole sentences, and the questions in it into clean, self-contained text.

Email clients wrap long lines, so a question often spans two or three lines ("Would you be able
to" / "schedule a tour ..."). Splitting on line breaks turns that into fragments. Here a
paragraph's lines are joined first, the greeting and the sign-off block are dropped, and only
then is the text split into sentences.

With Gemini, the model rewrites each question as one complete sentence and returns the verbatim
text it came from. That source must appear in the email; anything else is dropped, and the
deterministic questions are used if nothing valid is left.
"""

import re

from pydantic import BaseModel

GREETING = re.compile(
    r"^(?:to whom it may concern|dear\b.*|hi\b.*|hello\b.*|hey\b.*|good (?:morning|afternoon|"
    r"evening)\b.*|greetings\b.*)$",
    re.I,
)
CLOSING = re.compile(
    r"^(?:thanks|thank you|thx|ty|regards|best|best regards|kind regards|cheers|sincerely|"
    r"thanks and regards|warm regards|many thanks|all the best|respectfully|yours truly)\b",
    re.I,
)
DEVICE = re.compile(r"^(?:sent from my|get outlook for)\b", re.I)
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "apt", "e.g", "i.e", "etc", "no", "vs", "approx"}
WORD = re.compile(r"[A-Za-z']+")
WRAP_MIN = 66  # mail clients wrap at 70 to 78 characters; shorter lines were ended by the writer


def _short(line: str, words: int) -> bool:
    return len(WORD.findall(line)) <= words and "?" not in line


def body(message: str) -> list[str]:
    """The email's content as blocks of text: lines joined within each paragraph, bullets kept
    apart, the greeting line and everything from the sign-off on removed."""
    lines = [line.strip() for line in message.replace("\r\n", "\n").split("\n")]
    content = [i for i, line in enumerate(lines) if line]
    if content and GREETING.match(lines[content[0]].rstrip(",:!")) and _short(lines[content[0]], 6):
        lines[content[0]] = ""
    # The sign-off: a short closing line ("Thank you,", "Best") after some content. It and all
    # that follows (name, phone, device signature) are not part of the message's questions.
    seen_text = False
    for i, line in enumerate(lines):
        if not line:
            continue
        if seen_text and CLOSING.match(line) and _short(line, 4):
            lines = lines[:i]
            break
        if DEVICE.match(line):
            lines = lines[:i]
            break
        seen_text = True
    # A line the client wrapped is nearly as long as the longest line: the next word did not fit.
    # Any other line was ended by the writer ("do u do short leases" / "also is there parking"),
    # which ends a sentence even without punctuation.
    width = max((len(line) for line in lines), default=0)

    def wrapped(line: str, after: str) -> bool:
        first = after.split()[0] if after.split() else ""
        return width >= WRAP_MIN and len(line) + 1 + len(first) > width

    blocks: list[str] = []
    current = ""
    previous = ""
    for line in [*lines, ""]:
        # A blank line, a bullet, or a line after "...details:" starts a new block.
        if not line or BULLET.match(line) or previous.endswith(":"):
            if current:
                blocks.append(current)
            current = BULLET.sub("", line) if line else ""
        elif current:
            current += (" " if wrapped(previous, line) else "\n") + line
        else:
            current = line
        previous = line
    return [b for b in blocks if b.strip()]


def split(text: str) -> list[str]:
    """Sentences of one block. A line break ends a sentence; a period after a common
    abbreviation does not."""
    if "\n" in text:
        return [s for part in text.split("\n") for s in split(part)]
    out: list[str] = []
    start = 0
    for match in re.finditer(r"[.?!]+[\"')\]]*\s+", text):
        before = text[start : match.start()].split()
        last = before[-1].lower().rstrip(".") if before else ""
        if match.group().startswith(".") and last in ABBREVIATIONS:
            continue
        out.append(text[start : match.end()].strip())
        start = match.end()
    if text[start:].strip():
        out.append(text[start:].strip())
    return out


def sentences(message: str) -> list[str]:
    """Every sentence of the email's content, whole even when the email wrapped it."""
    return [s for block in body(message) for s in split(block)]


def compact(text: str) -> str:
    return " ".join(text.split())


def question_key(text: str) -> str:
    """Normalized key for deduplicating questions (ignores case, punctuation, and extra spaces)."""
    return " ".join(re.sub(r"[^\w$]+", " ", text.lower()).split())


# --- Gemini --------------------------------------------------------------------------------


class AskedQuestion(BaseModel):
    question: str  # one complete, self-contained question in plain English
    source: str  # the verbatim text of the email it came from


def valid_questions(message: str, asked: list[AskedQuestion]) -> list[dict]:
    """Keep the model's questions whose source really is in the email; drop duplicates."""
    flat = compact(message).lower()
    out: list[dict] = []
    seen: set[str] = set()
    for item in asked:
        question, source = compact(item.question), compact(item.source)
        if len(WORD.findall(question)) < 3 or not source or source.lower() not in flat:
            continue
        if question.lower() in seen:
            continue
        seen.add(question.lower())
        out.append({"question": question, "source": source})
    return out


QUESTIONS_INSTRUCTION = (
    " Also list every question or request the prospect makes, in the order asked. Rewrite each"
    " as one complete, self-contained question in plain, polite English: join text an email"
    " client wrapped across lines, name what 'it' refers to when the email makes that clear,"
    " and keep the prospect's meaning without adding details. If one sentence asks about two"
    " unrelated things, list two questions with the same source. Requests count too (a tour,"
    " photos, a discount, adding someone to the lease). Skip greetings, sign-offs, thanks and"
    " statements that ask nothing. For each, set source to the exact text of the email it came"
    " from, copied character for character."
)

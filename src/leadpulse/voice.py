"""Phone-first outreach: call the prospect, answer from the handbook, flag the rest for review.

Twilio places the call and does speech recognition and text-to-speech; this module only builds
TwiML (Twilio's XML call script) and handles its webhooks. The conversation uses the same
``analyze`` path as email, so a spoken answer is held to the same rules: a handbook quote with a
page citation, or a note that the manager will follow up. Rent exceptions never get an answer.

Flow (``ROLE=voice`` serves the webhooks, which must be reachable by Twilio):

1. The worker analyzes the inquiry, then ``place_call`` dials the prospect and parks the inquiry
   in ``CALLING`` (see ``workflow``).
2. ``/voice/answer``: greet, read each cited answer, name what goes to the manager, then ask for
   more questions with a speech ``<Gather>``.
3. ``/voice/turn``: each follow-up question is analyzed and answered or flagged. Up to
   ``MAX_TURNS`` turns, then goodbye.
4. ``/voice/status``: when the call ends, the inquiry goes back to the outbox so the worker sends
   the recap email and the manager summary, which includes the transcript and flagged questions.

Every webhook request must carry a valid ``X-Twilio-Signature``.
"""

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

from leadpulse.config import Settings
from leadpulse.models import PHONE, PROPERTIES

MAX_TURNS = 4
VOICE = "Polly.Joanna"
FINAL_STATUSES = {"completed", "busy", "no-answer", "failed", "canceled"}
DONE = re.compile(
    r"^\W*(no|nope|nah|no thanks?( you)?|that'?s (it|all)|i'?m good|all good|goodbye|bye|"
    r"nothing( else)?)\b",
    re.I,
)


def enabled(cfg: Settings) -> bool:
    if cfg.voice_mode != "twilio":
        return cfg.voice_mode == "simulated"
    return bool(
        cfg.twilio_account_sid
        and cfg.twilio_auth_token
        and cfg.twilio_from_number
        and cfg.voice_base_url
    )


def allowed(cfg: Settings, phone: str | None) -> bool:
    """Only call numbers on the allowlist (trial accounts can only reach verified numbers)."""
    if not phone or not enabled(cfg):
        return False
    if cfg.voice_mode == "simulated":
        return True  # Nothing is dialed; the call rings in the local simulator.
    allow = {n.strip() for n in cfg.voice_allowed_numbers.split(",") if n.strip()}
    return "*" in allow or phone in allow


# --- Twilio REST and signatures ------------------------------------------------------------


def place_call(cfg: Settings, key: str, phone: str) -> str:
    """Start an outbound call and return its Call SID."""
    if cfg.voice_mode == "simulated":
        return "SIM" + key[:16]
    base = cfg.voice_base_url.rstrip("/")
    query = "?id=" + key
    form = {
        "To": phone,
        "From": cfg.twilio_from_number,
        "Url": base + "/voice/answer" + query,
        "StatusCallback": base + "/voice/status" + query,
        "StatusCallbackEvent": "completed",
        "Timeout": "25",
    }
    request = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid}/Calls.json",
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Authorization": "Basic "
            + base64.b64encode(
                f"{cfg.twilio_account_sid}:{cfg.twilio_auth_token}".encode()
            ).decode()
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())["sid"]


def signature(token: str, url: str, params: dict[str, str]) -> str:
    """Twilio's request signature: HMAC-SHA1 over the URL plus sorted POST parameters."""
    payload = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def verify(cfg: Settings, path_and_query: str, params: dict[str, str], header: str) -> bool:
    url = cfg.voice_base_url.rstrip("/") + path_and_query
    return bool(header) and hmac.compare_digest(
        signature(cfg.twilio_auth_token, url, params), header
    )


# --- What the agent says --------------------------------------------------------------------


def speakable(text: str, limit: int = 320) -> str:
    """Trim a handbook quote to whole sentences that fit a spoken answer."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "."


def cite(answer: dict) -> str:
    return (
        f"The {answer['section'] or 'handbook'} section, page {answer['page']}, says: "
        f"{speakable(answer['quote'])}"
    )


def opening(record: dict) -> list[str]:
    name = record["result"]["fields"].get("name")
    prop = PROPERTIES[record["input"]["property_id"]]
    lines = [
        f"Hi{' ' + name if name else ''}, this is the LeadPulse assistant for {prop}, "
        "calling about the inquiry you just sent us. I'm an automated assistant and "
        "I can answer questions from the property handbook."
    ]
    for answer in record["result"]["answers"]:
        lines.append(f"You asked: {answer['question']} {cite(answer)}")
    review = spoken_review(record["result"]["review"])
    if review:
        lines.append(
            "I've passed the following to the property manager, who will follow up: "
            + " ".join(review)
        )
    return lines


def spoken_review(review: list[str]) -> list[str]:
    """Flagged items worth saying aloud: no bare phone numbers or placeholder notes."""
    cleaned = (PHONE.sub("", r).strip() for r in review)
    return [q for q in cleaned if any(c.isalpha() for c in q) and not q.startswith("No supported")]


def reply(analysis: dict) -> list[str]:
    lines = [cite(a) for a in analysis["answers"]]
    flagged = [q for q in analysis["review"] if not q.startswith("No supported")]
    if flagged or not lines:
        lines.append(
            "I can't answer that from the handbook, so I've flagged it for the property "
            "manager, who will get back to you."
        )
    return lines


# --- Call scripts --------------------------------------------------------------------------


@dataclass
class Script:
    """One step of the call: lines to say, then either listen (``prompt``) or hang up."""

    say: list[str]
    prompt: str | None = None
    silence: list[str] = field(default_factory=list)  # said if the caller stays silent

    def json(self) -> dict:
        return {
            "say": self.say,
            "prompt": self.prompt,
            "listening": self.prompt is not None,
            "silence": self.silence,
        }


def answer_call(record: dict) -> Script:
    return Script(
        say=opening(record),
        prompt="Do you have any other questions? You can ask me now.",
        silence=["I didn't hear anything, so I'll send you an email recap. Goodbye!"],
    )


def turn_response(analysis: dict | None, turns: int) -> Script:
    """The step after one follow-up. ``analysis`` is None when the caller is done."""
    if analysis is None:
        return Script(say=["Thanks for your time. I'll email you a recap shortly. Goodbye!"])
    lines = reply(analysis)
    if turns >= MAX_TURNS:
        return Script(say=lines + ["I'll email you a recap of everything we covered. Goodbye!"])
    return Script(say=lines, prompt="Anything else?", silence=["I'll email you a recap. Goodbye!"])


def unknown_call() -> Script:
    return Script(
        say=["Sorry, I couldn't find the inquiry for this call. Please reply to our email."]
    )


# --- TwiML --------------------------------------------------------------------------------


def say(lines: list[str]) -> str:
    return "".join(f"<Say voice={quoteattr(VOICE)}>{escape(line)}</Say>" for line in lines)


def stream_twiml(cfg: Settings, key: str, token: str) -> str:
    """Hand the call's audio to the Gemini Live bridge over a Media Stream WebSocket."""
    url = cfg.voice_base_url.rstrip("/").replace("https://", "wss://", 1) + "/voice/stream"
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Response><Connect>'
        f"<Stream url={quoteattr(url)}>"
        f'<Parameter name="id" value={quoteattr(key)}/>'
        f'<Parameter name="token" value={quoteattr(token)}/>'
        "</Stream></Connect></Response>"
    )


def twiml(cfg: Settings, key: str, script: Script) -> str:
    body = say(script.say)
    if script.prompt is None:
        body += "<Hangup/>"
    else:
        action = cfg.voice_base_url.rstrip("/") + "/voice/turn?id=" + key
        body += (
            f'<Gather input="speech" speechTimeout="auto" language="en-US" '
            f'actionOnEmptyResult="true" action={quoteattr(action)} method="POST">'
            f"{say([script.prompt])}</Gather>" + say(script.silence)
        )
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'


def turn_entry(question: str, analysis: dict | None) -> dict:
    return {
        "at": time.time(),
        "question": question,
        "answers": analysis["answers"] if analysis else [],
        "review": [q for q in (analysis or {}).get("review", []) if not q.startswith("No ")],
    }


def record_turn(call: dict, question: str, analysis: dict | None) -> dict:
    return {**call, "turns": [*call.get("turns", []), turn_entry(question, analysis)]}


def is_done(speech: str) -> bool:
    words = speech.split()
    return not words or ("?" not in speech and len(words) <= 5 and DONE.search(speech) is not None)

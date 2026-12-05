"""Build the prospect reply, manager summary, and follow-up emails using Jinja2 templates."""

import base64
import smtplib
from email.message import EmailMessage

from jinja2 import Environment

from leadpulse.answering import REASONS, rule_kind
from leadpulse.config import Settings
from leadpulse.gmail import cached_gmail
from leadpulse.models import PROPERTIES
from leadpulse.parsing import question_key
from leadpulse.profiles import starting_details

_ENV = Environment(
    autoescape=False, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=False
)

CALLBACK_REVIEW = "Callback requested."
NO_ANSWER_NEEDED = {"instruction", "tenant_privacy"}
LABELS = {
    "move_in": "Move-in",
    "budget": "Budget",
    "occupants": "Occupants",
    "pets": "Pets",
    "notes": "Notes",
}
FOR_PROSPECT = {
    "negotiation": "Your question about the rent, fees or discounts",
    "lease_change": "Your question about who can live in or sign the lease",
    "instruction": None,
    "tenant_privacy": None,
}

# --- Email templates --------------------------------------------------------------------------

_PROSPECT_TMPL = _ENV.from_string("""\
{{ greeting }}

{% if talked %}
Thanks for speaking with us. Here is a recap of what we covered on the call.

{% if documents %}
{% if sample_packet %}
The sample rental terms and application guide are attached.
{% else %}
As promised, the lease and the rental application are attached so you can get started. \
Fill in and sign the application, and reply to this email with any questions.
{% endif %}

{% endif %}
{% elif blocks %}
Thank you for your interest in {{ name }}. Here are the answers to your questions.

{% else %}
Thank you for your interest in {{ name }}.

{% endif %}
{% for block in blocks %}
{{ block }}

{% endfor %}
{% if photo_note %}
{{ photo_note }}

{% endif %}
{% if callback_line %}
{{ callback_line }}

{% endif %}
{% if pending %}
Our property manager will follow up with you personally on:
{% for q in pending %}
- {{ q }}
{% endfor %}

{% elif not blocks and not callback_line %}
Our property manager will review your message and get back to you shortly.

{% endif %}
If anything else comes up, just reply to this email.

Best regards,
The {{ name }} leasing team\
""")

_MANAGER_TMPL = _ENV.from_string("""\
New inquiry for {{ name }}
{{ contact }}
{% if facts %}
{{ facts }}
{% endif %}

{% if answered %}
Answered ({{ answered | length }})
{% for a in answered %}
- {{ a.question }}
  {{ a.cited }}
{% endfor %}

{% endif %}
{% if declined %}
Declined: question about residents' personal characteristics
{% for a in declined %}
- {{ a.question }}
{% endfor %}
  The reply shared the household's general details instead.

{% endif %}
{% if photo_count %}
Photos attached to the reply: {{ photo_count }}

{% endif %}
{% if wanted %}
Callback requested: {{ wanted.phone or 'no number given' }}

{% endif %}
{% if pending %}
Needs your answer ({{ pending | length }})
{% for item in pending %}
{{ loop.index }}. {{ item.question }}
{% if item.reason %}
   Why: {{ item.reason }}
{% endif %}
{% endfor %}

Answer these on the inquiry's page in the LeadPulse console to send the prospect a \
follow-up. Add lasting answers under Properties so later replies cover them.

{% endif %}
{% if call_section %}
{{ call_section }}

{% endif %}
Original message
{% for line in original_lines %}
> {{ line }}
{% endfor %}\
""")

_FOLLOWUP_TMPL = _ENV.from_string("""\
{{ greeting }}

Following up on your inquiry about {{ name }}: our property manager has answered the \
questions we could not answer from the lease documents.

{% for item in answered %}
{{ item.question }}
{{ item.answer.strip() }}

{% endfor %}
{% if remaining %}
We are still looking into:
{% for q in remaining %}
- {{ q }}
{% endfor %}

{% endif %}
If anything else comes up, just reply to this email.

Best regards,
The {{ name }} leasing team\
""")


# --- Outbound delivery ------------------------------------------------------------------------


def send(
    cfg: Settings,
    recipient: str,
    subject: str,
    body: str,
    identifier: str,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> str:
    """Send one email (capture, SMTP, or Gmail API)."""
    if cfg.delivery_mode == "capture":
        return "capture:" + identifier
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["To"] = recipient
    msg["From"] = "leadpulse@example.test"
    msg["Message-ID"] = "<" + identifier + "@leadpulse.example.test>"
    msg.set_content(body)
    for name, content_type, data in attachments or []:
        main, sub = content_type.split("/", 1)
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    if cfg.delivery_mode == "smtp":
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=8) as server:
            server.send_message(msg)
        return msg["Message-ID"]
    if recipient not in {cfg.gmail_test_recipient, cfg.manager_email}:
        raise ValueError("Recipient outside configured test mailboxes")
    del msg["From"]
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return cached_gmail(cfg).request("POST", "/messages/send", json={"raw": raw})["id"]


# --- Citation & call state helpers ------------------------------------------------------------


def where(answer: dict) -> str:
    if answer.get("source") == "manager":
        return "from our property manager"
    if answer.get("source") == "profile":
        return f"per Property details: {answer.get('section', '')}".rstrip(": ")
    if answer.get("source") in ("privacy", "photos"):
        return ""
    document, page = answer.get("document", ""), answer.get("page", "")
    on_page = f", page {page}" if page not in ("", None) else ""
    if answer.get("section_number"):
        section = answer.get("section") or ""
        title = f" ({section})" if section else ""
        return f"per Section {answer['section_number']}{title} of the {document}{on_page}"
    if document:
        return f"per the {document}{on_page}"
    return answer.get("citation", "")


def cited(answer: dict) -> str:
    source = answer.get("citation") or f"{answer['document']}, p. {answer['page']}"
    return f"{answer['quote']} ({source})"


def call_lines(call: dict) -> tuple[list[str], list[dict], list[str]]:
    transcript, answered, flagged = [], [], []
    spoken = call.get("transcript")
    seen: set[tuple[str, str]] = set()
    for turn in call.get("turns", []):
        if not spoken:
            transcript.append("Caller asked: " + turn["question"])
        for answer in turn["answers"]:
            if not spoken:
                transcript.append("  Agent cited: " + cited(answer))
            if (answer["quote"], answer.get("citation", "")) not in seen:
                seen.add((answer["quote"], answer.get("citation", "")))
                answered.append({"question": turn["question"], **answer})
        for question in turn["review"]:
            if not spoken:
                transcript.append("  Flagged for review")
            flagged.append(question)
    if spoken:
        names = {"agent": "Agent", "caller": "Caller"}
        transcript = [f"{names.get(t['who'], t['who'])}: {t['text']}" for t in spoken]
    return transcript, answered, distinct(flagged)


def distinct(questions: list[str]) -> list[str]:
    out, seen = [], set()
    for q in questions:
        key = question_key(q)
        if key and key not in seen:
            seen.add(key)
            out.append(q)
    return out


def open_questions(result: dict) -> list[dict]:
    return list(result.get("open") or [])


def pending_for_prospect(result: dict) -> list[str]:
    out = []
    for item in open_questions(result):
        kind = item.get("kind") or ""
        text = FOR_PROSPECT[kind] if kind in FOR_PROSPECT else item["question"]
        if text and text not in out:
            out.append(text)
    return out


def call_reason(question: str) -> str:
    kind = rule_kind(question)
    return f"Asked on the call. {REASONS[kind]}" if kind else "Asked on the call."


def with_call(items: list[dict], flagged: list[str]) -> list[dict]:
    seen = {question_key(o["question"]) for o in items}
    extra = []
    for q in distinct(flagged):
        if question_key(q) not in seen:
            kind = rule_kind(q) or ""
            extra.append({"question": q, "asked": q, "kind": kind, "reason": call_reason(q)})
    return [*items, *extra]


def open_items(record: dict) -> list[dict]:
    flagged = call_lines(record.get("call") or {})[2]
    return with_call(open_questions(record.get("result") or {}), flagged)


def is_settled(record: dict) -> bool:
    result = record.get("result") or {}
    done = {r["question"] for r in (result.get("resolved") or [])}
    questions_done = all(
        o["question"] in done for o in open_items(record) if o.get("kind") not in NO_ANSWER_NEEDED
    )
    callback_info = result.get("callback")
    return questions_done and (not callback_info or bool(callback_info.get("done")))


def callback(record: dict, result: dict) -> dict | None:
    return {"phone": record["input"].get("phone")} if result.get("callback") else None


def greeting(fields: dict) -> str:
    name = (fields or {}).get("name")
    return f"Hi {name}," if name else "Hello,"


# --- Email body builders ----------------------------------------------------------------------


def _answer_text(answer: dict) -> str:
    if answer.get("source") == "privacy":
        return answer["quote"]
    source = where(answer)
    quote = answer["quote"].strip()
    return f"{answer['question']}\n{f'{quote} ({source})' if source else quote}"


def prospect_reply(record: dict, result: dict, call_answers: list[dict], flagged: list[str]) -> str:
    prop = record["input"]["property_id"]
    name = PROPERTIES[prop]
    call = record.get("call") or {}
    answers = list(result["answers"]) + call_answers
    blocks, privacy_sent = [], False
    for answer in answers:
        if answer.get("source") == "privacy":
            if privacy_sent:
                continue
            privacy_sent = True
        blocks.append(_answer_text(answer))
    photos = result.get("photos") or []
    photo_note = ""
    if photos and not any(a.get("source") == "photos" for a in answers):
        plural = "photo" if len(photos) == 1 else "photos"
        photo_note = f"I've attached {len(photos)} {plural} of {name} to this email."
    wanted = callback(record, result)
    callback_line = ""
    if wanted:
        callback_line = (
            f"Our property manager will give you a call at {wanted['phone']}."
            if wanted["phone"]
            else "Our property manager will give you a call: just reply with the best number "
            "to reach you."
        )
    pending = distinct(
        [
            q
            for q in pending_for_prospect(result)
            + [FOR_PROSPECT.get(rule_kind(q) or "", q) for q in flagged]
            if q
        ]
    )
    return _PROSPECT_TMPL.render(
        greeting=greeting(result.get("fields") or {}),
        name=name,
        talked=bool(call.get("answered")),
        documents=bool(call.get("documents")),
        sample_packet=bool(starting_details(prop).get("sample_packet")),
        blocks=blocks,
        photo_note=photo_note,
        callback_line=callback_line,
        pending=list(dict.fromkeys(pending)),
    )


def _call_section(record: dict, transcript: list[str]) -> str:
    call = record.get("call") or {}
    if not call:
        return ""
    reason = f" ({call['reason']})" if call.get("reason") else ""
    lines = [f"Talk to an agent: {call.get('status')}{reason}"]
    if call.get("answered"):
        follow = "no email (declined)"
        if call.get("email"):
            follow = "recap email"
            if call.get("documents"):
                suffix = (
                    "with sample rental terms and application guide"
                    if starting_details(record["input"]["property_id"]).get("sample_packet")
                    else "with lease and application"
                )
                follow += f" {suffix}"
        elif call.get("email") is None:
            follow = "no email (not asked)"
        lines.append(f"Follow-up: {follow}")
    if details := call.get("details") or {}:
        lines.append(
            "Learned on the call: "
            + "; ".join(f"{LABELS.get(k, k)}: {v}" for k, v in details.items())
        )
    if tour := call.get("tour"):
        notes = f" ({tour['notes']})" if tour.get("notes") else ""
        lines.append(f"Tour requested: {tour['proposed_time']}{notes}, to confirm")
    lines.extend(transcript)
    return "\n".join(lines)


def manager_summary(record: dict, result: dict, transcript: list[str], flagged: list[str]) -> str:
    name = PROPERTIES[record["input"]["property_id"]]
    data = record["input"]
    fields = result.get("fields") or {}
    contact = [f"From: {data.get('reply_to', '')}"]
    if data.get("phone"):
        contact.append(f"Phone: {data['phone']}")
    facts = [
        f"{label}: {fields[key]}"
        for key, label in (("name", "Name"), ("budget", "Budget"), ("move_in", "Move-in"))
        if fields.get(key)
    ]
    answered = [{**a, "cited": cited(a)} for a in result["answers"] if a.get("source") != "privacy"]
    declined = [a for a in result["answers"] if a.get("source") == "privacy"]
    return _MANAGER_TMPL.render(
        name=name,
        contact=" · ".join(contact),
        facts=" · ".join(facts),
        answered=answered,
        declined=declined,
        photo_count=len(result.get("photos") or []),
        wanted=callback(record, result),
        pending=with_call(open_questions(result), flagged),
        call_section=_call_section(record, transcript),
        original_lines=data["message"].splitlines(),
    )


def messages(record: dict, result: dict, cfg: Settings) -> dict[str, tuple[str, str, str]]:
    name = PROPERTIES[record["input"]["property_id"]]
    call = record.get("call") or {}
    talked = bool(call.get("answered"))
    transcript, call_answers, flagged = call_lines(call)
    subject = f"Recap of our call about {name}" if talked else f"Your inquiry about {name}"
    out = {
        "prospect": (
            record["input"]["reply_to"],
            subject,
            prospect_reply(record, result, call_answers, flagged),
        ),
        "manager": (
            cfg.manager_email,
            f"Inquiry summary · {name}",
            manager_summary(record, result, transcript, flagged),
        ),
    }
    if talked and call.get("email") is not True:
        del out["prospect"]
    return out


def follow_up(record: dict, answered: list[dict], remaining: list[str]) -> tuple[str, str]:
    name = PROPERTIES[record["input"]["property_id"]]
    result = record.get("result") or {}
    body = _FOLLOWUP_TMPL.render(
        greeting=greeting(result.get("fields") or {}),
        name=name,
        answered=answered,
        remaining=remaining,
    )
    return f"Re: Your inquiry about {name}", body

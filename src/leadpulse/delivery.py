"""Build the prospect reply and the manager summary, and send them (capture, SMTP or Gmail)."""

import base64
import smtplib
from email.message import EmailMessage

from leadpulse.answering import REASONS, rule_kind
from leadpulse.config import Settings
from leadpulse.gmail import cached_gmail
from leadpulse.models import PROPERTIES
from leadpulse.profiles import starting_details
from leadpulse.questions import question_key


def send(
    cfg: Settings,
    recipient: str,
    subject: str,
    body: str,
    identifier: str,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> str:
    """Send one email. ``attachments`` is [(file name, content type, bytes)]; capture mode
    stores only their names on the inquiry."""
    if cfg.delivery_mode == "capture":
        return "capture:" + identifier
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["To"] = recipient
    msg["From"] = "leadpulse@example.test"
    # identifier is "<inquiry id>-<prospect|manager>", so a resend of the same email carries the
    # same Message-ID and a mail server or the recipient can recognise it as a duplicate.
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


NOTHING_ASKED = "No supported policy question identified."


def where(answer: dict) -> str:
    """A short source line for an answer: "per Section 14 (Pets) of the ... Lease, page 3"."""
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


LABELS = {
    "move_in": "Move-in",
    "budget": "Budget",
    "occupants": "Occupants",
    "pets": "Pets",
    "notes": "Notes",
}


def call_lines(call: dict) -> tuple[list[str], list[dict], list[str]]:
    """Transcript, answers given and questions flagged during a phone call."""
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


CALLBACK_REVIEW = "Callback requested."
NO_ANSWER_NEEDED = {"instruction", "tenant_privacy"}


def distinct(questions: list[str]) -> list[str]:
    """Drop repeats that differ only in case, punctuation or spacing."""
    out, seen = [], set()
    for q in questions:
        key = question_key(q)
        if key and key not in seen:
            seen.add(key)
            out.append(q)
    return out


def open_questions(result: dict) -> list[dict]:
    """Questions the documents did not settle, as [{question, kind, reason}]."""
    return list(result.get("open") or [])


# Requests that go to the manager by rule are not repeated back word for word: they can carry
# threats or text aimed at the assistant. The prospect sees what the manager will look at.
FOR_PROSPECT = {
    "negotiation": "Your question about the rent, fees or discounts",
    "lease_change": "Your question about who can live in or sign the lease",
    "instruction": None,
    "tenant_privacy": None,
}


def pending_for_prospect(result: dict) -> list[str]:
    out = []
    for item in open_questions(result):
        kind = item.get("kind") or ""
        text = FOR_PROSPECT[kind] if kind in FOR_PROSPECT else item["question"]
        if text and text not in out:
            out.append(text)
    return out


def with_call(items: list[dict], flagged: list[str]) -> list[dict]:
    """The email's open questions plus those flagged on the phone call, without repeats."""
    seen = {question_key(o["question"]) for o in items}
    extra = []
    for q in distinct(flagged):
        if question_key(q) not in seen:
            kind = rule_kind(q) or ""
            extra.append({"question": q, "asked": q, "kind": kind, "reason": call_reason(q)})
    return [*items, *extra]


def open_items(record: dict) -> list[dict]:
    """Every question waiting for the manager on this inquiry: from the email and the call."""
    flagged = call_lines(record.get("call") or {})[2]
    return with_call(open_questions(record.get("result") or {}), flagged)


def is_settled(record: dict) -> bool:
    """True when every question needing an answer is resolved and any callback is marked done."""
    result = record.get("result") or {}
    done = {r["question"] for r in (result.get("resolved") or [])}
    questions_done = all(
        o["question"] in done for o in open_items(record) if o.get("kind") not in NO_ANSWER_NEEDED
    )
    callback_info = result.get("callback")
    callback_done = not callback_info or bool(callback_info.get("done"))
    return questions_done and callback_done


def callback(record: dict, result: dict) -> dict | None:
    """The prospect's request to be called ("give me a call"), as {"phone"} (None when they gave
    no number), or None if they did not ask. The manager calls; it is never an open question."""
    if not result.get("callback"):
        return None
    return {"phone": record["input"].get("phone")}


def callback_line(wanted: dict | None) -> list[str]:
    """What the prospect reply says about their request to be called."""
    if not wanted:
        return []
    if wanted["phone"]:
        return [f"Our property manager will give you a call at {wanted['phone']}.", ""]
    return [
        "Our property manager will give you a call: just reply with the best number to reach you.",
        "",
    ]


def greeting(fields: dict) -> str:
    name = (fields or {}).get("name")
    return f"Hi {name}," if name else "Hello,"


def sign_off(property_name: str) -> list[str]:
    return ["Best regards,", f"The {property_name} leasing team"]


def answer_block(answer: dict) -> list[str]:
    if answer.get("source") == "privacy":
        return [answer["quote"], ""]
    source = where(answer)
    quote = answer["quote"].strip()
    return [answer["question"], f"{quote} ({source})" if source else quote, ""]


def follow_up_list(questions: list[str]) -> list[str]:
    return [
        "Our property manager will follow up with you personally on:",
        *[f"- {q}" for q in questions],
        "",
    ]


def prospect_reply(record: dict, result: dict, call_answers: list[dict], flagged: list[str]):
    name = PROPERTIES[record["input"]["property_id"]]
    talked = bool((record.get("call") or {}).get("answered"))
    pending = pending_for_prospect(result) + [
        FOR_PROSPECT.get(rule_kind(q) or "", q) for q in flagged
    ]
    pending = distinct([q for q in pending if q])
    answers = list(result["answers"]) + call_answers
    calls = callback_line(callback(record, result))
    lines = [greeting(result.get("fields") or {}), ""]
    if talked:
        lines += [
            "Thanks for speaking with us. Here is a recap of what we covered on the call.",
            "",
        ]
        if (record.get("call") or {}).get("documents"):
            if starting_details(record["input"]["property_id"]).get("sample_packet"):
                lines += ["The sample rental terms and application guide are attached.", ""]
            else:
                lines += [
                    "As promised, the lease and the rental application are attached so you can"
                    " get started. Fill in and sign the application, and reply to this email with"
                    " any questions.",
                    "",
                ]
    elif answers:
        lines += [
            f"Thank you for your interest in {name}. Here are the answers to your questions.",
            "",
        ]
    else:
        lines += [f"Thank you for your interest in {name}.", ""]
    privacy_sent = False
    for answer in answers:
        if answer.get("source") == "privacy":
            if privacy_sent:
                continue
            privacy_sent = True
        lines += answer_block(answer)
    photos = result.get("photos") or []
    if photos and not any(a.get("source") == "photos" for a in answers):
        plural = "photo" if len(photos) == 1 else "photos"
        lines += [f"I've attached {len(photos)} {plural} of {name} to this email.", ""]
    lines += calls
    if pending:
        lines += follow_up_list(list(dict.fromkeys(pending)))
    elif not answers and not calls:
        lines += ["Our property manager will review your message and get back to you shortly.", ""]
    lines += ["If anything else comes up, just reply to this email.", "", *sign_off(name)]
    return "\n".join(lines)


def call_reason(question: str) -> str:
    kind = rule_kind(question)
    return f"Asked on the call. {REASONS[kind]}" if kind else "Asked on the call."


def manager_summary(record: dict, result: dict, transcript: list[str], flagged: list[str]):
    name = PROPERTIES[record["input"]["property_id"]]
    data = record["input"]
    fields = result.get("fields") or {}
    call = record.get("call") or {}
    facts = [
        f"{label}: {fields[key]}"
        for key, label in (("name", "Name"), ("budget", "Budget"), ("move_in", "Move-in"))
        if fields.get(key)
    ]
    contact = [f"From: {data.get('reply_to', '')}"]
    if data.get("phone"):
        contact.append(f"Phone: {data['phone']}")
    lines = [f"New inquiry for {name}", " · ".join(contact)]
    if facts:
        lines.append(" · ".join(facts))
    lines.append("")
    answered = [a for a in result["answers"] if a.get("source") != "privacy"]
    declined = [a for a in result["answers"] if a.get("source") == "privacy"]
    if answered:
        lines.append(f"Answered ({len(answered)})")
        for answer in answered:
            lines += [f"- {answer['question']}", f"  {cited(answer)}"]
        lines.append("")
    if declined:
        lines.append("Declined: question about residents' personal characteristics")
        lines += [f"- {a['question']}" for a in declined]
        lines += ["  The reply shared the household's general details instead.", ""]
    if result.get("photos"):
        lines += [f"Photos attached to the reply: {len(result['photos'])}", ""]
    wanted = callback(record, result)
    if wanted:
        lines += [f"Callback requested: {wanted['phone'] or 'no number given'}", ""]
    pending = with_call(open_questions(result), flagged)
    if pending:
        lines.append(f"Needs your answer ({len(pending)})")
        for n, item in enumerate(pending, start=1):
            lines.append(f"{n}. {item['question']}")
            if item.get("reason"):
                lines.append(f"   Why: {item['reason']}")
        lines += [
            "",
            "Answer these on the inquiry's page in the LeadPulse console to send the prospect"
            " a follow-up. Add lasting answers under Properties so later replies cover them.",
            "",
        ]
    if call:
        reason = f" ({call['reason']})" if call.get("reason") else ""
        lines.append(f"Talk to an agent: {call.get('status')}{reason}")
        if call.get("answered"):
            wanted = "no email (declined)"
            if call.get("email"):
                wanted = "recap email"
                if call.get("documents"):
                    if starting_details(record["input"]["property_id"]).get("sample_packet"):
                        wanted += " with sample rental terms and application guide"
                    else:
                        wanted += " with lease and application"
            elif call.get("email") is None:
                wanted = "no email (not asked)"
            lines.append(f"Follow-up: {wanted}")
        details = call.get("details") or {}
        if details:
            lines.append(
                "Learned on the call: "
                + "; ".join(f"{LABELS.get(k, k)}: {v}" for k, v in details.items())
            )
        if call.get("tour"):
            tour = call["tour"]
            notes = f" ({tour['notes']})" if tour.get("notes") else ""
            lines.append(f"Tour requested: {tour['proposed_time']}{notes}, to confirm")
        lines += [*transcript, ""]
    lines += ["Original message", *[f"> {line}" for line in data["message"].splitlines()]]
    return "\n".join(lines)


def messages(record, result, cfg: Settings):
    name = PROPERTIES[record["input"]["property_id"]]
    call = record.get("call") or {}
    talked = bool(call.get("answered"))
    transcript, call_answers, flagged = call_lines(call)
    reply = prospect_reply(record, result, call_answers, flagged)
    summary = manager_summary(record, result, transcript, flagged)
    subject = f"Recap of our call about {name}" if talked else f"Your inquiry about {name}"
    out = {
        "prospect": (record["input"]["reply_to"], subject, reply),
        "manager": (cfg.manager_email, f"Inquiry summary · {name}", summary),
    }
    if talked and call.get("email") is not True:
        # After Talk to an agent the recap is opt-in: the agent asks before hanging up.
        del out["prospect"]
    return out


def follow_up(record: dict, answered: list[dict], remaining: list[str]) -> tuple[str, str]:
    """The subject and body of the manager's follow-up to the prospect."""
    name = PROPERTIES[record["input"]["property_id"]]
    result = record.get("result") or {}
    lines = [
        greeting(result.get("fields") or {}),
        "",
        f"Following up on your inquiry about {name}: our property manager has answered the"
        " questions we could not answer from the lease documents.",
        "",
    ]
    for item in answered:
        lines += [item["question"], item["answer"].strip(), ""]
    if remaining:
        lines += ["We are still looking into:", *[f"- {q}" for q in remaining], ""]
    lines += ["If anything else comes up, just reply to this email.", "", *sign_off(name)]
    return f"Re: Your inquiry about {name}", "\n".join(lines)

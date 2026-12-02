"""Build the prospect reply and the manager summary, and send them (capture, SMTP or Gmail)."""

import base64
import json
import smtplib
from email.message import EmailMessage

from leadpulse.config import Settings
from leadpulse.gmail import Gmail
from leadpulse.models import PROPERTIES


def send(cfg: Settings, recipient: str, subject: str, body: str, identifier: str) -> str:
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
    if cfg.delivery_mode == "smtp":
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=8) as server:
            server.send_message(msg)
        return msg["Message-ID"]
    if recipient not in {cfg.gmail_test_recipient, cfg.manager_email}:
        raise ValueError("Recipient outside configured test mailboxes")
    del msg["From"]
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return Gmail(cfg).request("POST", "/messages/send", json={"raw": raw})["id"]


def cited(answer: dict) -> str:
    where = answer.get("citation") or f"{answer['document']}, p. {answer['page']}"
    return f"{answer['quote']} ({where})"


def call_lines(call: dict) -> tuple[list[str], list[str], list[str]]:
    """Transcript, answers given and questions flagged during a phone call."""
    transcript, answered, flagged = [], [], []
    spoken = call.get("transcript")
    for turn in call.get("turns", []):
        if not spoken:
            transcript.append("Caller asked: " + turn["question"])
        for answer in turn["answers"]:
            if not spoken:
                transcript.append("  Agent cited: " + cited(answer))
            answered.append(cited(answer))
        for question in turn["review"]:
            if not spoken:
                transcript.append("  Flagged for review")
            flagged.append(question)
    if spoken:
        names = {"agent": "Agent", "caller": "Caller"}
        transcript = [f"{names.get(t['who'], t['who'])}: {t['text']}" for t in spoken]
    return transcript, list(dict.fromkeys(answered)), list(dict.fromkeys(flagged))


def messages(record, result, cfg: Settings):
    name = PROPERTIES[record["input"]["property_id"]]
    supported = [cited(a) for a in result["answers"]]
    unresolved = list(result["review"])
    call = record.get("call") or {}
    talked = bool(call.get("answered"))
    transcript, call_answers, call_flagged = call_lines(call)
    unresolved += call_flagged
    intro = (
        ["Thanks for speaking with us. Here is a recap of what we covered on the call."]
        if talked
        else []
    )
    reply = "\n".join(
        intro
        + supported
        + call_answers
        + (["Your remaining questions have been referred to the manager."] if unresolved else [])
    )
    call_summary = (
        [f"Phone call to {call.get('phone')}: {call.get('status')}", *transcript] if call else []
    )
    summary = "\n".join(
        [
            name,
            record["input"]["message"],
            "Extracted: " + json.dumps(result["fields"]),
            *supported,
            *call_summary,
            *["Review: " + q for q in unresolved],
        ]
    )
    subject = f"Recap of our call about {name}" if talked else f"Your inquiry about {name}"
    return {
        "prospect": (record["input"]["reply_to"], subject, reply),
        "manager": (cfg.manager_email, f"Inquiry summary · {name}", summary),
    }

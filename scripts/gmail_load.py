"""Put persona inquiries into the Gmail test inbox and report when LeadPulse picks each one up.

Usage:
  make gmail-load N=10 PROPERTY=maple-flats                local stack (fake Gmail on :8090)
  uv run python scripts/gmail_load.py --count 10 \\
      --credentials .leadpulse/authorized.json --api-url https://leadpulse-api-....run.app

Modes:
  import (default)  users.messages.import: the email appears in INBOX as if it had arrived, with
                    the persona's own From address. Nothing is sent, so there are no sending limits
                    and no spam risk, and LeadPulse does not mistake it for its own mail.
  smtp              really sends from a separate sender account: SMTP_HOST, SMTP_USER and
                    SMTP_PASSWORD (an app password). One email every 2 s, at most 20.

Every email carries a run id in its subject and in the X-LeadPulse-Load-Run header, so the worker
treats it as a load-test inquiry: deterministic extraction, no calls, emails captured, never sent.
"""

import argparse
import hashlib
import json
import os
import smtplib
import subprocess
import sys
import time
import uuid
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from leadpulse.config import Settings  # noqa: E402
from leadpulse.gmail import Gmail  # noqa: E402
from leadpulse.loadtest import HEADER, MAX_RUN  # noqa: E402
from leadpulse.models import PROPERTIES  # noqa: E402

PERSONAS = ROOT / "samples" / "personas"
INBOX = "leadpulse.cu@gmail.com"


def personas(prop: str | None) -> list[dict]:
    items = json.loads((PERSONAS / "expected.json").read_text())["personas"]
    chosen = [p for p in items if prop in (None, p["property"])]
    if not chosen:
        raise SystemExit(f"no persona emails for property {prop}")
    return chosen


def email(item: dict, run: str, n: int, to: str):
    msg = BytesParser(policy=policy.default).parsebytes((PERSONAS / item["file"]).read_bytes())
    subject = msg["Subject"] or ""
    for name in ("Subject", "Message-ID", "To", HEADER):
        del msg[name]
    msg["Subject"] = f"[run {run} #{n}] {subject}"
    msg["Message-ID"] = f"<{run}-{n}-{uuid.uuid4().hex[:8]}@load.example.test>"
    msg["To"] = to
    msg[HEADER] = run
    return msg


def token(api: str) -> str | None:
    if api.startswith(("http://127.0.0.1", "http://localhost")):
        return None
    out = subprocess.run(["gcloud", "auth", "print-identity-token"], capture_output=True, text=True)
    return out.stdout.strip() or None


def get(api: str, path: str, bearer: str | None) -> dict | None:
    headers = {"Authorization": "Bearer " + bearer} if bearer else {}
    try:
        with urlopen(Request(api + path, headers=headers), timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--property", choices=sorted(PROPERTIES))
    parser.add_argument("--mode", choices=["import", "smtp"], default="import")
    parser.add_argument("--credentials", type=Path, help="authorized.json; omit for the local fake")
    parser.add_argument(
        "--gmail-api", default=os.environ.get("GMAIL_API_BASE", "http://127.0.0.1:8090")
    )
    parser.add_argument("--api-url", default=os.environ.get("API_URL", "http://127.0.0.1:8010"))
    parser.add_argument("--to", default=INBOX, help="the test inbox address")
    parser.add_argument("--wait", type=float, default=120, help="seconds to wait for pickup")
    args = parser.parse_args()
    if not 1 <= args.count <= MAX_RUN:
        raise SystemExit(f"--count must be 1 to {MAX_RUN}")
    if args.mode == "smtp" and args.count > 20:
        raise SystemExit("smtp mode sends real email: at most 20 per run")

    run = uuid.uuid4().hex[:8]
    items = personas(args.property)
    sent: list[tuple[int, str, str, float]] = []
    if args.mode == "import":
        cfg = Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            gmail_credentials_file=str(args.credentials) if args.credentials else "",
            gmail_api_base="" if args.credentials else args.gmail_api,
        )
        gmail = Gmail(cfg)
        labels: dict[str, str] = {}
        for n in range(args.count):
            item = items[n % len(items)]
            prop = item["property"]
            label = labels.get(prop) or labels.setdefault(prop, gmail.label_id(prop))
            message_id = gmail.import_raw(email(item, run, n, args.to).as_bytes(), label)
            sent.append((n, message_id, prop, time.time()))
    else:
        host, user, password = (os.environ[k] for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=30) as server:
            server.starttls()
            server.login(user, password)
            for n in range(args.count):
                item = items[n % len(items)]
                msg = email(item, run, n, args.to)
                del msg["From"]
                msg["From"] = user
                msg["Reply-To"] = item["reply_to"]
                server.send_message(msg)
                sent.append((n, "", item["property"], time.time()))
                time.sleep(2)
    print(f"run {run}: {len(sent)} emails via {args.mode}")

    bearer = token(args.api_url)
    picked: dict[int, dict] = {}
    deadline = time.monotonic() + args.wait
    while len(picked) < len(sent) and time.monotonic() < deadline:
        if args.mode == "smtp":
            metrics = get(args.api_url, f"/api/load/{run}", bearer) or {}
            if metrics.get("accepted", 0) >= len(sent):
                break
        else:
            for n, message_id, _, _ in sent:
                if n not in picked:
                    key = hashlib.sha256(f"gmail:{message_id}".encode()).hexdigest()[:32]
                    row = get(args.api_url, f"/api/inquiries/{key}", bearer)
                    if row:
                        picked[n] = row
        time.sleep(1)

    if args.mode == "smtp":
        print(json.dumps(get(args.api_url, f"/api/load/{run}", bearer), indent=2))
        return
    print(f"{'#':>3}  {'gmail id':<18} {'property':<12} {'picked up':<10} {'via':<5} {'state'}")
    for n, message_id, prop, at in sent:
        row = picked.get(n)
        intake = (row or {}).get("intake") or {}
        delay = f"{intake['noticed'] - at:.1f} s" if intake.get("noticed") else "-"
        state = row["state"] if row else "not yet"
        print(
            f"{n:>3}  {message_id:<18} {prop:<12} {delay:<10} {intake.get('via', '-'):<5} {state}"
        )
    print(f"{len(picked)}/{len(sent)} picked up. Metrics: GET {args.api_url}/api/load/{run}")


if __name__ == "__main__":
    main()

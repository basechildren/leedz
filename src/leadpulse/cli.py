"""Operate the same HTTP API used by the browser, including through a Cloud Run proxy."""

import argparse
import json
import os
import sys
import time
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import EXAMPLE, PROPERTIES
from leadpulse.workflow import TERMINAL


def main(argv=None):
    parser = argparse.ArgumentParser(prog="leadpulse")
    parser.add_argument("--url", default=os.environ.get("LEADPULSE_URL", "http://127.0.0.1:8010"))
    commands = parser.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("submit")
    submit.add_argument("--property", choices=PROPERTIES, default="aspen-court")
    submit.add_argument("--key", required=True)
    submit.add_argument("--message", default=EXAMPLE)
    submit.add_argument("--reply-to", default="prospect@example.test")
    submit.add_argument("--wait", action="store_true")
    commands.add_parser("list")
    commands.add_parser("show").add_argument("id")
    commands.add_parser("sweep")
    commands.add_parser("gmail-sync")
    email = commands.add_parser("import-eml")
    email.add_argument("path", type=Path)
    email.add_argument("--property", choices=PROPERTIES, required=True)
    args = parser.parse_args(argv)

    def call(path, method="GET", payload=None):
        req = Request(
            args.url.rstrip("/") + path,
            method=method,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=60) as response:
            return json.load(response)

    try:
        if args.command == "submit":
            result = call(
                "/api/inquiries",
                "POST",
                {
                    "property_id": args.property,
                    "source_id": args.key,
                    "message": args.message,
                    "reply_to": args.reply_to,
                },
            )
            if args.wait:
                deadline = time.monotonic() + 120
                while result["state"] not in TERMINAL:
                    if time.monotonic() >= deadline:
                        raise ValueError("Timed out waiting for " + result["id"])
                    time.sleep(0.25)
                    result = call("/api/inquiries/" + result["id"])
        elif args.command == "import-eml":
            msg = BytesParser(policy=policy.default).parsebytes(args.path.read_bytes())
            if not msg.get("Message-ID"):
                raise ValueError("Email needs a stable Message-ID header")
            result = call(
                "/api/inquiries",
                "POST",
                inquiry_from_email(
                    msg, args.property, "eml:" + str(msg["Message-ID"])
                ).model_dump(),
            )
        elif args.command == "list":
            result = call("/api/inquiries")
        elif args.command == "show":
            result = call("/api/inquiries/" + args.id)
        else:
            result = call("/ops/" + args.command, "POST")
        print(json.dumps(result, indent=2))
        return 1 if isinstance(result, dict) and result.get("state") == "FAILED" else 0
    except (HTTPError, URLError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

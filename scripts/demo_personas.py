"""Submit every persona email in samples/personas to a running LeadPulse API and print outcomes.

Usage: make demo-personas   (or: uv run python scripts/demo_personas.py --url http://127.0.0.1:8010)
Start the local stack first with `make up`; results appear in the console and in Mailpit.
Each email is parsed exactly like `leadpulse import-eml` and posted to /api/inquiries.
"""

import argparse
import json
import os
import sys
import time
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from leadpulse.email_intake import inquiry_from_email

PERSONAS = Path(__file__).resolve().parents[1] / "samples" / "personas"
TERMINAL = {"ANSWERED", "ESCALATED", "FAILED"}


def call(url: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=os.environ.get("LEADPULSE_URL", "http://127.0.0.1:8010"))
    base = parser.parse_args().url.rstrip("/")
    expected = json.loads((PERSONAS / "expected.json").read_text())["personas"]

    ids = {}
    for item in expected:
        msg = BytesParser(policy=policy.default).parsebytes((PERSONAS / item["file"]).read_bytes())
        req = inquiry_from_email(msg, item["property"], "eml:" + str(msg["Message-ID"]))
        try:
            ids[item["file"]] = call(base + "/api/inquiries", req.model_dump())["id"]
        except HTTPError as exc:
            if exc.code != 409:
                raise
            # The emulators still hold an older version of this sample (e.g. another property).
            print(f"skipped {item['file']}: already submitted with different content;"
                  " restart the stack (make down && make up) for a clean demo")  # fmt: skip
    expected = [item for item in expected if item["file"] in ids]

    print(f"{'persona':<24} {'property':<12} {'answered':>8} {'escalated':>9}  state")
    for item in expected:
        deadline = time.monotonic() + 60
        row = call(f"{base}/api/inquiries/{ids[item['file']]}")
        while row["state"] not in TERMINAL and time.monotonic() < deadline:
            time.sleep(0.5)
            row = call(f"{base}/api/inquiries/{ids[item['file']]}")
        result = row["result"] or {"answers": [], "review": []}
        print(
            f"{item['file'][:-4]:<24} {item['property']:<12} "
            f"{len(result['answers']):>8} {len(result['review']):>9}  {row['state']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

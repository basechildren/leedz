"""Submit the persona emails in samples/personas to a running API and print the outcomes.
Usage: make demo-personas (after make up)
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from leadpulse.email_intake import read_eml
from leadpulse.models import TERMINAL

PERSONAS = Path(__file__).resolve().parents[1] / "samples" / "personas"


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
        req = read_eml(PERSONAS / item["file"], item["property"])
        try:
            ids[item["file"]] = call(base + "/api/inquiries", req.model_dump())["id"]
        except HTTPError as exc:
            if exc.code != 409:
                raise
            print(f"Skipped {item['file']}: its Message-ID already belongs to a different inquiry.")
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

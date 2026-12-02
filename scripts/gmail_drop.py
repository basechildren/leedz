"""Copy the persona emails into the local fake Gmail inbox, one folder (label) per property.

Usage: make gmail-drop   (needs `make up`; the scheduler's /ops/gmail-sync picks them up)
Each run uses fresh message ids, so the same personas can be dropped again for a demo.
"""

import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PERSONAS = ROOT / "samples" / "personas"
MAILBOX = ROOT / ".leadpulse" / "mailbox"


def main() -> None:
    stamp = time.strftime("%H%M%S")
    for item in json.loads((PERSONAS / "expected.json").read_text())["personas"]:
        folder = MAILBOX / item["property"]
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{stamp}-{item['file']}"
        shutil.copy(PERSONAS / item["file"], target)
        print("dropped", target.relative_to(ROOT))


if __name__ == "__main__":
    main()

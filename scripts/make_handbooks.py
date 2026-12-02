"""Regenerate the synthetic, text-based handbook PDFs with the standard library.

Usage: make handbooks   (or: uv run python scripts/make_handbooks.py)

Layout convention read by leadpulse.retrieval: a line without final punctuation is a heading, and
the lines that follow it up to one ending in "." form one paragraph (one retrievable chunk).
The two properties deliberately differ (Aspen allows one indoor cat, Pine needs approval).
"""

import textwrap
from pathlib import Path

DEST = Path(__file__).resolve().parents[1] / "src/leadpulse/handbooks"

# Each page is a list of (heading, paragraph) pairs. The first heading is the page title.
HANDBOOKS = {
    "aspen-court": (
        "Aspen Court",
        [
            [
                ("Aspen Court resident handbook", "Synthetic course fixture, edition 2."),
                (
                    "About this handbook",
                    "These community rules apply to every apartment at Aspen Court.",
                ),
                ("Leasing office", "The leasing office is open Monday to Friday, 9 am to 5 pm."),
            ],
            [
                ("Pets and animals", "Animals must be registered with the leasing office."),
                ("Cats", "One indoor cat is permitted per apartment."),
                ("Dogs", "Dogs are not permitted at Aspen Court."),
                ("Pet fee", "A pet fee of $25 per month applies to each registered cat."),
                ("Assistance animals", "Assistance animals are reviewed under fair housing law."),
            ],
            [
                ("Parking and utilities", "Residents receive one parking hang tag per lease."),
                ("Parking", "One assigned parking space is included."),
                ("Guest parking", "Guests may use the visitor spaces for up to 48 hours."),
                ("Utilities", "Water, sewer and trash are billed at $60 per month."),
                ("Internet", "Fiber internet service is available from the local provider."),
            ],
            [
                ("Deposits and lease terms", "All charges are listed in the lease agreement."),
                ("Security deposit", "The standard security deposit is $900."),
                ("Lease length", "Leases run for 12 months; 6 month leases are not offered."),
                ("Rent payment", "Rent is due on the first day of each month through the portal."),
                ("Early termination", "Ending a lease early requires 60 days written notice."),
            ],
        ],
    ),
    "pine-court": (
        "Pine Court",
        [
            [
                ("Pine Court resident handbook", "Synthetic course fixture, edition 2."),
                ("About this handbook", "These community rules apply to every Pine Court home."),
                (
                    "Leasing office",
                    "The leasing office is open Tuesday to Saturday, 10 am to 6 pm.",
                ),
            ],
            [
                ("Pets and animals", "Every animal needs an approved pet agreement."),
                ("Cats", "Indoor cats require prior written approval."),
                ("Dogs", "Dogs under 40 pounds may be approved after a pet interview."),
                ("Pet deposit", "A refundable pet deposit of $300 is collected per pet."),
            ],
            [
                ("Parking, utilities and lease terms", "Questions go to the leasing office."),
                ("Parking", "Parking permits are available for $45 per month."),
                ("Utilities", "Residents set up electricity and gas in their own name."),
                ("Security deposit", "The standard security deposit is $700."),
                ("Lease length", "Leases are offered for 9 or 12 months."),
                ("Rent payment", "Rent is due on the first day of each month by bank transfer."),
            ],
        ],
    ),
}


def page_lines(sections):
    lines = []
    for heading, paragraph in sections:
        lines.append(heading)
        lines.extend(textwrap.wrap(paragraph, 80))
    return lines


def write(slug, pages):
    count = len(pages)
    kids = " ".join(f"{4 + i * 2} 0 R" for i in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {count} /Kids [{kids}] >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, sections in enumerate(pages):
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + i * 2} 0 R >>"
            ).encode()
        )
        text = " T* ".join(f"({line}) Tj" for line in page_lines(sections))
        body = "BT /F1 12 Tf 60 720 Td 22 TL " + text + " ET"
        objects.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream".encode())
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        out.extend(f"{offset:010} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    )
    (DEST / (slug + ".pdf")).write_bytes(out)


if __name__ == "__main__":
    for slug, (_title, pages) in HANDBOOKS.items():
        write(slug, pages)

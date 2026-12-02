"""Regenerate the two synthetic, text-based handbook PDFs with the standard library.

Usage: make handbooks   (or: uv run python scripts/make_handbooks.py)
"""

from pathlib import Path

DEST = Path(__file__).resolve().parents[1] / "src/leadpulse/handbooks"
POLICIES = {
    "aspen-court": (
        "Aspen Court",
        "One indoor cat is permitted per apartment.",
        "One assigned parking space is included.",
        "The standard security deposit is $900.",
    ),
    "pine-court": (
        "Pine Court",
        "Indoor cats require prior written approval.",
        "Parking permits are available for $45 per month.",
        "The standard security deposit is $700.",
    ),
}


def write(slug, title, cat, parking, deposit):
    pages = [
        [
            title + " resident handbook",
            "Synthetic course fixture | Edition 1",
            "Leasing information for the LeadPulse demonstration.",
        ],
        [
            title + " | Community policies",
            "Cats",
            cat,
            "Parking",
            parking,
            "Security deposit",
            deposit,
        ],
    ]
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 2 /Kids [4 0 R 6 0 R] >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + i * 2} 0 R >>"
            ).encode()
        )
        body = (
            "BT /F1 15 Tf 60 700 Td 30 TL " + " T* ".join(f"({line}) Tj" for line in lines) + " ET"
        )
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
    for slug, policy in POLICIES.items():
        write(slug, *policy)

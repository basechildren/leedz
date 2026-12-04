"""Build each property's lease packet (filled, flattened PDFs and a chunk manifest) from
documents/templates and documents/properties. Usage: make packets
"""

import hashlib
import json
import re
import string
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject, DictionaryObject, NameObject
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

from leadpulse.profiles import LABELS, Profile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "documents" / "templates"
PROPERTIES = ROOT / "documents" / "properties"
OUT = ROOT / "src" / "leadpulse" / "packets"


# --- reading the blank templates -------------------------------------------------------------


def lines_by_column(page, columns: int) -> list[str]:
    """Page text as lines, top to bottom; two-column pages are read left column first."""
    runs: list[tuple[float, float, str]] = []

    def visit(text, cm, tm, _font, _size):
        if text.strip():
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            runs.append((x, y, text))

    page.extract_text(visitor_text=visit)
    width = float(page.mediabox.width)
    out: list[str] = []
    for column in range(columns):
        lo, hi = width * column / columns, width * (column + 1) / columns
        mine = sorted((r for r in runs if lo <= r[0] < hi), key=lambda r: (-r[1], r[0]))
        line: list[tuple[float, float, str]] = []
        for run in mine:
            if line and abs(line[-1][1] - run[1]) > 3:
                out.append(" ".join(t.strip() for _, _, t in sorted(line)).strip())
                line = []
            line.append(run)
        if line:
            out.append(" ".join(t.strip() for _, _, t in sorted(line)).strip())
    return [re.sub(r"\s+", " ", line) for line in out if line.strip()]


def clean(text: str) -> str:
    text = re.sub(r"Page \d+ of \d+", " ", text)
    text = re.sub(r"\b\d of\s+4\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


NUMBERED = re.compile(r"^(\d{1,2})\.\s+([A-Z][A-Z’'&/,()\- ]{2,}?)(?:\.\s|\.$|$)")
LETTERED = re.compile(r"^([A-G])\)\s+([A-Z][A-Z’'&/,\- ]{3,})$")
# Unnumbered headings of the month-to-month agreement (other all-caps lines are body text).
SUBHEADINGS = {
    "INTEREST:": "Interest",
    "RENT NOTICES": "Rent Notices",
    "VACATE NOTICES": "Vacate Notices",
    "OTHER CHANGES": "Other Changes",
    "RESPONSIBILITY": "Responsibility",
    "ADDITIONAL AGREEMENTS": "Additional Agreements",
    "Megan's Law": "Megan's Law",
    "Lead-Based Paint Disclosure": "Lead-Based Paint Disclosure",
}


STANDALONE = {"Additional Agreements", "Megan's Law", "Lead-Based Paint Disclosure"}


def heading(text: str) -> str:
    return string.capwords(re.sub(r"\s+", " ", text).strip().lower())


def sections_standard_lease(reader: PdfReader) -> list[dict]:
    """Single-column leases: '14. PETS. The Tenant ...' starts section 14."""
    chunks: list[dict] = []
    current: dict | None = None
    last, addendum = 0, False
    for page_no, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        # Headings can wrap ("1. THE\nPARTIES."), so match on the page text with newlines kept.
        parts = re.split(
            r"(?m)^(\d{1,2})\.\s+((?:[A-Z(&][A-Z’'&/,()\-]*\s*\n?\s*)+?)\.(?:\s|$)", text
        )
        lead, rest = parts[0], parts[1:]
        if current is not None and clean(lead):
            chunks.append({**current, "page": page_no, "text": clean(lead), "continued": True})
        for i in range(0, len(rest), 3):
            number, title, body = rest[i], clean(rest[i + 1]), rest[i + 2]
            title = title.replace("PARTI ES", "PARTIES")
            if int(number) < last:
                addendum = True  # numbering restarts in an attached disclosures page
            last = int(number)
            label = f"A{number}" if addendum else number
            current = {"section": label, "title": heading(title)}
            chunks.append({**current, "page": page_no, "text": clean(body)})
    return chunks


def sections_month_to_month(reader: PdfReader) -> list[dict]:
    """Two-column agreement with numbered sections, lettered subsections and caps headings."""
    chunks: list[dict] = []
    number, label, title = "0", "0", "Parties"
    body: list[str] = []

    def flush(page_no: int) -> None:
        # Empty sections are kept for now: a form-field section has no printed body text.
        if body or title == "Additional Agreements":
            text = clean(" ".join(body))
            chunks.append({"section": label, "title": title, "page": page_no, "text": text})
        body.clear()

    for page_no, page in enumerate(reader.pages, 1):
        for line in lines_by_column(page, 2):
            numbered, lettered = NUMBERED.match(line), LETTERED.match(line)
            if numbered and numbered.group(2).strip().upper() == numbered.group(2).strip():
                flush(page_no)
                number = label = numbered.group(1)
                title = heading(numbered.group(2))
                continue
            if title == "Condition Of Rental Property" and line == "CHECKLIST":
                title += " Checklist"
                continue
            if lettered:
                flush(page_no)
                label, title = number + lettered.group(1), heading(lettered.group(2))
                continue
            if line.strip() in SUBHEADINGS:
                flush(page_no)
                title = SUBHEADINGS[line.strip()]
                # The closing pages' headings stand alone; the others belong to the open section.
                label = "" if title in STANDALONE else number
                continue
            body.append(line)
        flush(page_no)
    return chunks


def sections_application(reader: PdfReader) -> list[dict]:
    """The blank application is one form page: describe what applying involves, from its text."""
    text = clean(reader.pages[0].extract_text() or "")
    asks = [
        label
        for label in (
            "Primary Applicant", "Secondary Applicant", "Income Information", "Residential History",
            "References", "Questions", "eviction", "Bankruptcy", "Pets",
        )
        if label.lower() in text.lower()
    ]  # fmt: skip
    over_18 = "Anyone over age 18 must complete the application" in text
    summary = (
        "How to apply: fill in and sign the one-page Rental Application and return it to the"
        f" landlord. It asks for: {', '.join(asks)}, plus the name, age and relationship of"
        " everyone who will live in the property."
        + (" Anyone over age 18 must complete their own application." if over_18 else "")
    )
    return [
        {"section": "", "title": "How to apply (rental application)", "page": 1, "text": summary}
    ]


# --- restating field sections from the form values ----------------------------------------------


def split_provisions(text: str) -> list[str]:
    """One chunk per labelled provision ("Pets: ...", "Parking: ..."), so answers stay short."""
    parts = re.split(r"(?<=\.)\s+(?=[A-Z][a-z]+:)", text.strip())
    return [p.strip() for p in parts if p.strip()]


def money(value: str) -> str:
    return "$" + value


def standard_lease(doc: dict) -> dict[str, Callable[[], str]]:
    f = doc["fields"]
    on = lambda name, state: f.get(name) == state  # noqa: E731
    provisions = "38" if doc.get("state") == "Colorado" else "39"
    return {
        "1": lambda: (
            f"This {doc['state']} Residential Lease Agreement is made on {f['Current Date']}"
            f" between {f['Landlord Name (1)']}, {f['Landlord Address']} (the Landlord), and"
            f" {f['Tenant Name(s)']} (the Tenant)."
        ),
        "2": lambda: f"The Landlord leases the property located at {f['Property Address']}.",
        "3": lambda: (
            f"This is a fixed lease from {f['Lease Start Date']} to {f['Lease End Date']}. At the"
            " end of the Lease Term the Tenant "
            + (
                "can continue to lease the Premises on a month-to-month basis under the same terms."
                if on("End of Lease Term", "/Month-to-Month Lease")
                else "must vacate (leave) the Premises."
            )
        ),
        "4": lambda: (
            f"Monthly rent is {money(f['Monthly Rent ($)'])}, due on the {f['Rent Due Day']} day"
            f" of each month, paid {f['Rent Payment Instructions']}."
        ),
        "5": lambda: (
            f"Rent is late if not paid within {f['Grace Period']} day(s) after the due date; a late"
            f" fee of {money(f['Rent Late Fee ($)'])} is then charged."
            if on("Late Fee (Y/N)", "/Late Fee")
            else "There is no late fee if the rent is late."
        ),
        "6": lambda: (
            "The Tenant shall not take possession of the Premises before the start of the Lease"
            " Term."
            if on("Proration Period (Y/N)", "/NO Proration Period")
            else "The Tenant takes possession before the Lease Term and pays proration rent."
        ),
        "7": lambda: (
            "The Landlord requires a security deposit of"
            f" {money(f['Security Deposit Amount ($)'])}, due when this Agreement is signed. It is"
            f" returned within {f['Days to Return Deposit']} days after the end of the Lease Term,"
            " less itemized deductions, and is not credited towards rent without the Landlord's"
            " written consent."
            if on("Security Deposit (Y/N)", "/Security Deposit REQUIRED")
            else "The Landlord does not require a security deposit."
        ),
        "8": lambda: (
            "Returned (bounced) check fee: a rent check returned for insufficient funds costs"
            f" {money(f['Bounced Check Fee ($)'])} per incident."
            if on("Returned Check (NSF) Fees (Y/N)", "/Fee for Bounced Checks")
            else "There is no fee for a returned check."
        ),
        "9": lambda: (
            "The Premises is occupied strictly as a residential dwelling; there are no occupants"
            " in addition to the Tenant named in this Agreement."
            if on("Additional Occupant(s) (Y/N)", "/NO Additional Occupants")
            else f"Occupants in addition to the Tenant: {f.get('Additional Occupants (If any)')}."
        ),
        "10": lambda: (
            "The Landlord and Tenant agree to inspect the Premises at move-in and record any damage"
            " or needed repairs on a move-in checklist."
            if on("Move-In Inspection (Y/N)", "/Complete Move-in Checklist")
            else "There is no move-in inspection or checklist."
        ),
        "11": lambda: (
            "The Premises is not furnished."
            if on("Furnishings (Y/N)", "/NOT Furnished")
            else f"The Premises is furnished with: {f.get('Furnishings (if applicable)')}."
        ),
        "12": lambda: (
            "Utilities included in the rent (paid by the Landlord): "
            f"{f['Landlord Utilities (if applicable)']}. All other utilities are paid by the"
            " Tenant."
        ),
        "13": lambda: (
            "The Tenant is not provided parking."
            if on("Parking (Y/N)", "/NO Parking")
            else f"The Tenant is allotted {f['Parking Spaces (#)']} parking space(s) "
            + (
                "free of charge (included in the Rent)."
                if on("Parking Costs Money (Y/N)", "/NO Fee Required")
                else f"at a cost of {money(f['Parking Space Fee ($)'])}, paid "
                + ("monthly" if on("Parking Fee is Recurring (Y/N)", "/Monthly") else "once")
                + "; parking is not included in the Rent."
            )
        ),
        "14": lambda: (
            f"Pets are allowed: the Tenant may have {f['Number (#) of Pets']} pet(s) on the"
            f" Premises, only {f['Permitted Pet Type(s)']}. The Landlord charges a refundable pet"
            f" deposit of {money(f['Pet Deposit ($)'])} to cover damage caused by the pet(s)."
            if on("Pets (Y/N)", "/Pet(s) Allowed")
            else "Pets are not allowed: the Tenant may not have pets of any nature on the Premises."
        ),
        "15": lambda: (
            "Smoking is not allowed: it is prohibited on the Premises and all Common Areas."
            if on("Smoking Permitted (Y/N)", "/Smoking NOT Allowed")
            else f"Smoking is allowed only in: {f.get('Permitted Smoking Area(s)')}."
        ),
        "16": lambda: (
            "If the Premises is sold during the Lease Term, the Tenant is told the new owner's"
            " contact details, and the new owner "
            + (
                "does not have the right to terminate this Agreement."
                if on("Sale of Property Termination (Y/N)", "/CANNOT Terminate Lease")
                else "may terminate this Agreement with notice."
            )
        ),
        "17": lambda: (
            f"Notices go to the Landlord at {f['Landlord Mailing Address']} and to the Tenant at"
            f" {f['Tenant Mailing Address']}."
        ),
        "37": lambda: (
            "The Premises was built before 1978. A Disclosure of Information on Lead-Based Paint"
            " and/or Lead-Based Paint Hazards is attached and must be signed by the Parties."
            if on("Built Before 1978 (Y/N)", "/Built Before 1978")
            else "The Premises was not built before 1978, so no lead-based paint disclosure is"
            " required."
        ),
        provisions: lambda: split_provisions(f["Additional Provisions"]),
    }


def month_to_month(doc: dict) -> dict[str, Callable[[], str]]:
    f = doc["fields"]
    items = [
        "Gas", "Garbage", "Electric", "Water", "Dishwasher", "Range", "Refrigerator", "Washer",
        "Furnishings", "Dryer", "Cable TV", "Internet", "Parking",
    ]  # fmt: skip
    included = [i.lower() for i in items if f.get(i) == "/Yes"]
    agreement_fields = ("additional agreements", "agreements continued", "more agreements")
    extra = [value for key, value in sorted(f.items()) if key.lower().startswith(agreement_fields)]
    return {
        "0": lambda: (
            f"This Month-to-Month Rental Agreement begins {f['Date']}. The Owner/Agent is"
            f" {f['OWNER or AGENT']}; the Renter(s): {f['RENTERS']}. Address of the rental:"
            f" {f['Address of Rental']}. It is a month-to-month tenancy with no fixed lease term,"
            " and it cannot be changed into a lease; either side ends it with thirty (30) days'"
            " written notice."
        ),
        "1": lambda: (
            f"Monthly rent is {money(f['paid per month'])}, due in advance on the {f['number']}"
            f" day of each month. Utilities and items included in the rent: {', '.join(included)}."
            " Not included (paid by the Renter): "
            f"{', '.join(i.lower() for i in items if i.lower() not in included)}. Rent is paid at"
            f" {f['Address']}, {f['Address cont']}."
        ),
        "2": lambda: (
            "If rent is not paid within five (5) days after the due date, the Renter pays a late"
            f" fee (late charge) of {money(f['Charge agreed upon'])} for late rent and/or each"
            " dishonored bank"
            " check, unless waived by written agreement. The Owner may serve a three (3) day notice"
            " to pay rent or vacate (California Code of Civil Procedure Section 1161)."
        ),
        "3": lambda: (
            f"Occupancy is limited to {f['Number of occupants']} occupants who sign this Agreement."
            " The Renter(s) will not sublet, assign, share or rent space, or have guests stay more"
            f" than {f['Number of days']} days a month without the Owner's prior written consent."
            " Each"
            " signer is responsible for all provisions if another signer defaults."
        ),
        "4": lambda: (
            f"Permitted items. Animals: {f['Animals']} Vehicles: {f['Vehicles']}. Other:"
            f" {f['Other']}. Parking: {f['designated areas 1']} {f['designated areas 2']}"
        ),
        "5": lambda: (
            f"The refundable security deposit is {money(f['Amount of security deposit'])} (not more"
            " than two months' rent unfurnished). The Owner may use it only for damage the Renter"
            " caused, cleaning beyond normal wear and tear, and unpaid rent or utilities"
            " (California Civil Code 1950.5)."
        ),
        "5@2": lambda: (
            f"Pet deposit: {f['refundable pet deposit']}. No deposit may be charged for a service"
            " or emotional support animal. Within 21 days after move-out the Owner returns the"
            " deposit less lawful deductions, with an itemized statement."
        ),
        "6D": lambda: (
            "The Renter(s) are responsible for maintaining: "
            + "; ".join(f[k] for k in sorted(f) if k.startswith("Maintenance responsibility"))
            + "."
        ),
        "Additional Agreements": lambda: extra,
    }


RESOLVERS = {"standard-lease": standard_lease, "month-to-month": month_to_month}
SPLITTERS = {
    "standard-lease": sections_standard_lease,
    "month-to-month": sections_month_to_month,
    "application": sections_application,
}


def resolve(doc: dict, chunks: list[dict]) -> list[dict]:
    # A flattened form still prints both options of every "(check one)" clause, and the check
    # mark does not extract as text, so the PDF alone cannot tell which option was chosen. Any
    # clause holding form fields is therefore restated from the form values, keeping only the
    # chosen option; retrieval can never cite an option the landlord did not pick.
    resolvers = RESOLVERS.get(doc["family"], lambda _doc: {})(doc)
    used: set[str] = set()
    out = []
    for chunk in chunks:
        keys = [f"{chunk['section']}@{chunk['page']}", chunk["section"], chunk["title"]]
        key = next((k for k in keys if k in resolvers), None)
        if key is not None:
            if key in used:
                continue  # the restated text already covers this continuation
            used.add(key)
            restated = resolvers[key]()
            for text in [restated] if isinstance(restated, str) else restated:
                out.append({**chunk, "text": text, "from_form": True})
            continue
        previous = out[-1] if out else None
        if (
            previous
            and not previous.get("from_form")
            and (previous["section"], previous["title"]) == (chunk["section"], chunk["title"])
        ):
            # A clause continued on the next page or column stays one chunk, cited at its start.
            previous["text"] = previous["text"] + " " + chunk["text"]
            previous["pages"] = sorted({*previous.get("pages", [previous["page"]]), chunk["page"]})
            continue
        out.append({k: v for k, v in chunk.items() if k != "continued"})
    out = [c for c in out if c["text"]]
    missing = set(resolvers) - used
    if missing:
        raise SystemExit(f"{doc['slug']}: no section found for {sorted(missing)}")
    return out


# --- filling and flattening ---------------------------------------------------------------------


def field_name(annot) -> str:
    name = annot.get("/T")
    if name is None and "/Parent" in annot:
        name = annot["/Parent"].get_object().get("/T")
    return str(name or "")


def field_type(annot) -> str:
    kind = annot.get("/FT")
    if kind is None and "/Parent" in annot:
        kind = annot["/Parent"].get_object().get("/FT")
    return str(kind or "")


def stamp_checkboxes(writer: PdfWriter, page, fields: dict[str, str]) -> None:
    """Draw only the chosen check box of each option group, then the form can be flattened."""
    # pypdf's own flattening drew every option of a "(check one)" group as ticked. These
    # templates give each option its own box under one field name, each with its own "on"
    # state ("/Pet(s) Allowed", "/NO Pets Allowed"), so only the box whose state equals the
    # chosen value is stamped into the page.
    resources = page["/Resources"].get_object()
    if "/XObject" not in resources:
        resources[NameObject("/XObject")] = DictionaryObject()
    xobjects = resources["/XObject"].get_object()
    ops = []
    for ref in page.get("/Annots") or []:
        annot = ref.get_object()
        if annot.get("/Subtype") != "/Widget" or field_type(annot) != "/Btn":
            continue
        chosen = fields.get(field_name(annot))
        states = annot.get("/AP", {}).get("/N", {})
        if not chosen or chosen not in states:
            continue
        stream = states[chosen]
        name = f"/LPCheck{len(xobjects)}"
        xobjects[NameObject(name)] = stream.indirect_reference or writer._add_object(stream)  # noqa: SLF001
        x, y = float(annot["/Rect"][0]), float(annot["/Rect"][1])
        ops.append(f"q 1 0 0 1 {x:.2f} {y:.2f} cm {name} Do Q")
    if ops:
        stream = DecodedStreamObject()
        original = ContentStream(page.get_contents(), writer).get_data()
        stream.set_data(original + b"\n" + "\n".join(ops).encode())
        page.replace_contents(ContentStream(stream, writer))


def fill(template: Path, fields: dict[str, str]) -> bytes:
    """Fill the form with the given values, then flatten it (no fields remain)."""
    writer = PdfWriter(clone_from=template)
    if fields:
        text = {k: v for k, v in fields.items() if not v.startswith("/")}
        checks = {k: v for k, v in fields.items() if v.startswith("/")}
        for page in writer.pages:
            stamp_checkboxes(writer, page, checks)
            names = {field_name(a.get_object()) for a in page.get("/Annots") or []}
            mine = {k: v for k, v in text.items() if k in names}
            if mine:
                writer.update_page_form_field_values(
                    page, mine, auto_regenerate=False, flatten=True
                )
        writer.remove_annotations(subtypes="/Widget")
        if "/AcroForm" in writer._root_object:  # noqa: SLF001
            del writer._root_object["/AcroForm"]  # noqa: SLF001
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def sample_document(
    folder: Path,
    spec: dict,
    slug: str,
    title: str,
    groups: list[list[tuple[str, str]]],
) -> dict:
    """Publish sample terms directly from the profile so the PDF and citations agree."""
    pages: list[list[tuple[list[str], list[str], str, str]]] = []
    for group in groups:
        if not group:
            continue
        current: list[tuple[list[str], list[str], str, str]] = []
        y = 651
        for raw_heading, raw_text in group:
            heading = " ".join(raw_heading.split())
            text = " ".join(raw_text.split())
            h_lines = simpleSplit(heading, "Helvetica-Bold", 12, 504)
            t_lines = simpleSplit(text, "Helvetica", 11, 504)
            needed = 14 * len(h_lines) + 3 + 14 * len(t_lines)
            if y - needed < 57 and current:
                pages.append(current)
                current = []
                y = 651
            if y - needed < 57:
                raise ValueError(f"{title}: {heading} does not fit on one page")
            current.append((h_lines, t_lines, heading, text))
            y -= needed + 12
        if current:
            pages.append(current)

    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=letter, invariant=True)
    pdf.setTitle(title)
    chunks = []
    total = len(pages)
    for page_no, entries in enumerate(pages, 1):
        pdf.setFillColor(HexColor("#1c3c34"))
        pdf.setFont("Helvetica-Bold", 20)
        pdf.drawString(54, 730, title)
        pdf.setFont("Helvetica", 11)
        pdf.drawString(54, 709, spec["city"])
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(54, 684, "FICTIONAL RENTAL DEMO")
        pdf.setStrokeColor(HexColor("#9daaa6"))
        pdf.line(54, 673, 558, 673)
        y = 651
        for h_lines, t_lines, heading, text in entries:
            pdf.setFillColor(HexColor("#1c3c34"))
            pdf.setFont("Helvetica-Bold", 12)
            for line in h_lines:
                pdf.drawString(54, y, line)
                y -= 14
            y -= 3
            pdf.setFillColor(HexColor("#242b29"))
            pdf.setFont("Helvetica", 11)
            for line in t_lines:
                pdf.drawString(54, y, line)
                y -= 14
            y -= 12
            chunks.append({"section": "", "title": heading, "page": page_no, "text": text})
        pdf.setFont("Helvetica", 9)
        pdf.drawString(54, 39, "Sample information for LeadPulse")
        pdf.drawRightString(558, 39, f"{page_no} / {total}")
        pdf.showPage()
    pdf.save()
    data = buffer.getvalue()
    filename = f"{slug}.pdf"
    (folder / filename).write_bytes(data)
    return {
        "slug": slug,
        "title": title,
        "file": filename,
        "template": "",
        "pages": total,
        "version": hashlib.sha256(data).hexdigest()[:12],
        "chunks": chunks,
    }


def sample_packet(folder: Path, spec: dict) -> list[dict]:
    profile = spec["profile"]
    Profile.model_validate(profile)
    (folder / "details.json").write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n")
    details = profile["details"]

    def entries(keys: list[str]) -> list[tuple[str, str]]:
        return [
            ("Rent" if key == "rent" else LABELS[key], details[key])
            for key in keys
            if details.get(key)
        ]

    qa_entries = [
        (q["question"], q["answer"]) for q in profile.get("questions", []) if q.get("answer")
    ]
    guide_groups = [
        entries(
            ["application", "screening", "guarantor", "co_applicants", "lease_documents", "contact"]
        )
    ]
    if qa_entries:
        guide_groups.append(qa_entries)
    return [
        sample_document(
            folder,
            spec,
            "rental-terms",
            f"{spec['name']} Sample Rental Terms",
            [
                entries(
                    [
                        "rent",
                        "deposits",
                        "fees",
                        "utilities",
                        "payment",
                        "lease_term",
                        "move_in_costs",
                    ]
                ),
                entries(
                    [
                        "unit_types",
                        "location",
                        "parking",
                        "laundry",
                        "furnishings",
                        "amenities",
                        "shared_spaces",
                    ]
                ),
                entries(["pets", "quiet_hours", "smoking", "guests", "house_rules", "other"]),
            ],
        ),
        sample_document(
            folder,
            spec,
            "application-guide",
            f"{spec['name']} Application Guide",
            guide_groups,
        ),
    ]


def build(path: Path) -> dict:
    spec = json.loads(path.read_text())
    folder = OUT / spec["id"]
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"property": spec["id"], "name": spec["name"], "city": spec["city"], "documents": []}
    if spec.get("profile", {}).get("sample_packet"):
        manifest["documents"] = sample_packet(folder, spec)
    for doc in spec.get("documents", []):
        template = TEMPLATES / doc["template"]
        data = fill(template, doc["fields"])
        (folder / f"{doc['slug']}.pdf").write_bytes(data)
        reader = PdfReader(template)
        chunks = resolve(doc, SPLITTERS[doc["family"]](reader))
        manifest["documents"].append(
            {
                "slug": doc["slug"],
                "title": doc["title"],
                "file": f"{doc['slug']}.pdf",
                "template": doc["template"],
                "pages": len(reader.pages),
                "version": hashlib.sha256(data).hexdigest()[:12],
                "chunks": chunks,
            }
        )
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    return manifest


def main() -> None:
    for path in sorted(PROPERTIES.glob("*.json")):
        manifest = build(path)
        counts = ", ".join(f"{d['slug']} {len(d['chunks'])} chunks" for d in manifest["documents"])
        print(f"{manifest['property']}: {counts}")


if __name__ == "__main__":
    main()

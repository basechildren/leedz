import hashlib
import json
import re
from pathlib import Path

import pytest
from pypdf import PdfReader

from leadpulse.answering import MIN_SCORE, Selection, analyze, validate_selection
from leadpulse.config import Settings
from leadpulse.models import PROPERTIES, Inquiry, Property
from leadpulse.retrieval import PACKETS, Handbook

ROOT = Path(__file__).resolve().parents[2]
# The pet choice each property's packet records, and wording only the unchosen options use.
PET_CHOICE = {
    "aspen-court": ("one (1) indoor cat", "Aspen Court Residential Lease, p. 3, §14 Pets"),
    "pine-court": ("prior written approval", "Pine Court Residential Lease, p. 3, §14 Pets"),
    "maple-flats": ("no pets of any kind", "Maple Flats Month-to-Month Rental Agreement, p. 4"),
}
UNCHOSEN = ["NOT permitted to have pets", "Permitted ONLY in the following area", "☐"]


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def book() -> Handbook:
    return Handbook(settings())


def ask(book: Handbook, prop: Property, message: str) -> dict:
    return analyze(Inquiry(property_id=prop, source_id="t", message=message), settings(), book)


def page_texts(path: Path) -> list[str]:
    return [re.sub(r"\s+", " ", p.extract_text() or "") for p in PdfReader(path).pages]


@pytest.mark.parametrize("prop", list(PROPERTIES))
def test_packet_matches_template_pages_and_manifest(book, prop):
    manifest = json.loads((PACKETS / prop / "manifest.json").read_text())
    assert manifest["documents"]
    for doc in manifest["documents"]:
        packet = PACKETS / prop / doc["file"]
        assert hashlib.sha256(packet.read_bytes()).hexdigest()[:12] == doc["version"]
        assert len(PdfReader(packet).pages) == doc["pages"]
        if doc["template"]:
            template = ROOT / "documents" / "templates" / doc["template"]
            assert len(PdfReader(template).pages) == doc["pages"]
            texts = page_texts(template)
        else:
            texts = page_texts(packet)
        if doc["slug"] != "rental-application":  # the application stays a blank fillable form
            assert not PdfReader(packet).get_fields()  # flattened: no form fields left
        for chunk in doc["chunks"]:
            assert 1 <= chunk["page"] <= doc["pages"] and chunk["text"]
            text = texts[chunk["page"] - 1]
            if not doc["template"]:
                assert chunk["title"] in text and chunk["text"] in text
            elif chunk["section"].isdigit() and chunk["section"] != "0":
                # The cited page really carries that numbered clause.
                assert re.search(rf"(^| ){chunk['section']}\. ", text)


@pytest.mark.parametrize("prop", list(PROPERTIES))
def test_chunks_carry_document_page_section_and_version(book, prop):
    chunks = book.chunks(prop)
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    for c in chunks:
        assert c.property_id == prop and c.chunk_id.startswith(f"{prop}:{c.document_slug}:")
        assert c.version and c.page >= 1 and c.section
        assert not any(marker in c.text for marker in UNCHOSEN)


@pytest.mark.parametrize("prop", list(PET_CHOICE))
def test_pet_question_returns_this_propertys_choice(book, prop):
    hits = book.search(prop, "Can I bring my indoor cat?")
    assert hits and hits[0]["score"] >= MIN_SCORE
    assert all(h["property_id"] == prop for h in hits)
    assert scores_descending(hits)
    answer = ask(book, prop, "Can I bring my indoor cat?")["answers"][0]
    phrase, citation = PET_CHOICE[prop]
    assert phrase in answer["quote"] and answer["citation"].startswith(citation)
    assert answer["chunk_id"].startswith(prop + ":")
    for other, (other_phrase, _) in PET_CHOICE.items():
        if other != prop:
            assert other_phrase not in answer["quote"]


def test_aspen_pets_clause_states_only_the_chosen_option(book):
    pets = next(c for c in book.chunks("aspen-court") if c.section_number == "14")
    assert pets.text.startswith("Pets are allowed") and "$300" in pets.text
    assert "not permitted to have pets" not in pets.text.lower()


def scores_descending(hits: list[dict]) -> bool:
    return all(a["score"] >= b["score"] for a, b in zip(hits, hits[1:], strict=False))


LEASE = {p: f"{n} Residential Lease" for p, n in (("aspen-court", "Aspen Court"),
                                                     ("pine-court", "Pine Court"))}  # fmt: skip


@pytest.mark.parametrize(
    ("prop", "question", "citation"),
    [
        ("aspen-court", "Is parking included?", LEASE["aspen-court"] + ", p. 3, §13 Parking"),
        ("aspen-court", "What is the late fee?", LEASE["aspen-court"] + ", p. 1, §5 Late Fee"),
        ("aspen-court", "How long can guests stay?", "Aspen Court Residential Lease, p. 4, §22"),
        ("aspen-court", "How much notice before the landlord enters?", "Aspen Court Residential"
         " Lease, p. 4, §19 Right Of Entry"),
        ("pine-court", "Is there a lead paint disclosure?", LEASE["pine-court"] + ", p. 7, §37"),
        ("pine-court", "How much is the security deposit?", LEASE["pine-court"] + ", p. 2, §7"),
        ("pine-court", "Is smoking allowed?", "Pine Court Residential Lease, p. 3, §15 Smoking"),
        ("maple-flats", "How long can guests stay?", "Maple Flats Month-to-Month Rental Agreement,"
         " p. 1, §3 Occupancy And Subletting"),
        ("maple-flats", "How do I apply?", "Rental Application, p. 1, How to apply"),
    ],
)  # fmt: skip
def test_real_lease_clauses_cite_document_page_and_section(book, prop, question, citation):
    answer = ask(book, prop, question)["answers"][0]
    assert answer["citation"].startswith(citation)
    assert answer["url"].startswith(f"/api/documents/{prop}/")


def test_low_score_and_unknown_topics_escalate(book):
    weak = book.search("maple-flats", "Is it quiet?")
    assert weak and weak[0]["score"] < MIN_SCORE
    assert ask(book, "maple-flats", "Is it quiet?")["review"] == ["Is it quiet?"]
    assert book.search("pine-court", "Is there a gym?") == []
    assert ask(book, "pine-court", "Is there a gym?")["review"] == ["Is there a gym?"]


def test_rent_exceptions_and_lease_changes_always_go_to_review(book):
    assert book.search("aspen-court", "Can you lower the rent?")[0]["section"] == "Rent"
    result = ask(book, "aspen-court", "Can you lower the rent? When is rent due?")
    assert result["review"] == ["Can you lower the rent?"]
    assert [a["section"] for a in result["answers"]] == ["Rent"]
    for question in ("Can I sublet my apartment?", "Can my boyfriend move in?"):
        assert ask(book, "pine-court", question)["review"] == [question]


def test_model_citations_must_come_from_retrieved_chunks(book):
    hits = book.search("pine-court", "Can I bring my indoor cat?")
    aspen_cat = book.search("aspen-court", "Can I bring my indoor cat?")[0]["chunk_id"]
    valid = Selection(question_index=0, answerable=True, chunk_ids=[hits[0]["chunk_id"]])
    assert validate_selection(valid, hits) == hits[0]
    foreign = Selection(question_index=0, answerable=True, chunk_ids=[aspen_cat])
    assert validate_selection(foreign, hits) is None
    assert validate_selection(Selection(question_index=0, answerable=True), hits) is None
    declined = Selection(question_index=0, answerable=False, chunk_ids=[hits[0]["chunk_id"]])
    assert validate_selection(declined, hits) is None


@pytest.mark.parametrize("mode", ["off", "memory", "redis"])
def test_cache_modes_return_same_results(book, mode):
    # The redis URL points at a closed port: search must fall back to the index.
    cached = Handbook(settings(cache_mode=mode, redis_url="redis://127.0.0.1:1/0"))
    question = "Is there a pet deposit?"
    expected = book.search("aspen-court", question)
    assert cached.search("aspen-court", question) == expected
    assert cached.search("aspen-court", question) == expected


@pytest.mark.parametrize(
    ("question", "normalized"),
    [
        ("can i bring my kitty?", "can i bring my cat pet?"),
        ("is there parking for my whip", "is there parking for my parking"),
        ("do u guys do short leases?", "do you guys do lease term?"),
        ("Are cats allowed at Pine Court?", "Are cat pet allowed at ?"),
        ("Are pets allowed at Bay Laurel House?", "Are pets allowed at ?"),
        ("Is parking included at Creekside Condo?", "Is parking included at ?"),
        ("What is the rent at Mission Oak House?", "What is the rent at ?"),
        ("is the crib pet friendly?", "is the pets?"),
    ],
)
def test_normalize_question(question, normalized):
    from leadpulse.normalization import normalize_question

    assert normalize_question(question) == normalized


def test_normalization_does_not_bypass_rent_rule(book):
    result = ask(book, "aspen-court", "Can my kitty get a discount on rent?")
    assert result["answers"] == []
    assert result["review"] == ["Can my kitty get a discount on rent?"]


@pytest.mark.parametrize(
    ("message", "name"),
    [
        ("How much is parking?\n\nDerek", "Derek"),
        ("can i bring my kitty?\nthx!!\njay", "jay"),
        ("Are dogs allowed?\n\nThanks", None),
        ("how much is parking\n\nSent from my iPhone", None),
        ("Which month?", None),
        ("Name: Ethan Park\nAre cats allowed?\nThank you,\nLinda Park", "Ethan Park"),
    ],
)
def test_name_rule_explicit_then_sign_off(message, name):
    from leadpulse.extraction import extract

    assert extract(message, settings())["name"] == name


RENT = {
    "aspen-court": ("$1,850", "Aspen Court Residential Lease, p. 1, §4 Rent"),
    "pine-court": ("$2,100", "Pine Court Residential Lease, p. 1, §4 Rent"),
    "maple-flats": ("$2,250", "Maple Flats Month-to-Month Rental Agreement, p. 1, §1 Rent"),
}


@pytest.mark.parametrize("prop", list(RENT))
def test_plain_rent_questions_are_answered_and_exceptions_are_not(book, prop):
    amount, citation = RENT[prop]
    for question in ("How much is rent?", "When is rent due?", "What is the monthly rent?"):
        answer = ask(book, prop, question)["answers"][0]
        assert answer["citation"] == citation and amount in answer["quote"]
        assert "1st day" in answer["quote"]
    for question in ("Can I get $100 off rent?", "Would you lower the rent for me?"):
        result = ask(book, prop, question)
        assert result["answers"] == [] and result["review"] == [question]

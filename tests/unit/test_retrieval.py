import hashlib
import io

import pytest
from pypdf import PdfReader

from leadpulse.answering import MIN_SCORE, Selection, analyze, validate_selection
from leadpulse.config import Settings
from leadpulse.models import PROPERTIES, Inquiry, Property
from leadpulse.retrieval import Handbook, chunk_pdf

PETS_PAGE = 2
CAT_POLICY = {
    "aspen-court": "One indoor cat is permitted per apartment.",
    "pine-court": "Indoor cats require prior written approval.",
}


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def book() -> Handbook:
    return Handbook(settings())


def ask(book: Handbook, prop: Property, message: str) -> dict:
    return analyze(Inquiry(property_id=prop, source_id="t", message=message), settings(), book)


@pytest.mark.parametrize("prop", list(PROPERTIES))
def test_chunks_are_page_aware_and_versioned(book, prop):
    data = book.pdf(prop)
    pages = len(PdfReader(io.BytesIO(data)).pages)
    chunks = chunk_pdf(prop, data)
    assert 3 <= pages <= 4
    assert {c.page for c in chunks} == set(range(1, pages + 1))
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    version = hashlib.sha256(data).hexdigest()[:12]
    for c in chunks:
        assert c.property_id == prop and c.version == version
        assert c.document == PROPERTIES[prop] + " resident handbook"
        assert c.chunk_id.startswith(f"{prop}:{version}:p{c.page}:")
        assert c.section and c.text.endswith(".")
    cats = [c for c in chunks if c.section == "Cats"]
    assert len(cats) == 1 and cats[0].page == PETS_PAGE and cats[0].text == CAT_POLICY[prop]


@pytest.mark.parametrize("prop", list(PROPERTIES))
def test_cat_question_ranks_pet_page_of_same_property(book, prop):
    hits = book.search(prop, "Can I bring my indoor cat?")
    assert hits[0]["section"] == "Cats" and hits[0]["page"] == PETS_PAGE
    assert hits[0]["score"] >= MIN_SCORE
    assert all(h["property_id"] == prop for h in hits)
    assert scores_descending(hits)

    answer = ask(book, prop, "Can I bring my indoor cat?")["answers"][0]
    assert answer["quote"] == CAT_POLICY[prop]
    assert answer["chunk_id"].startswith(prop + ":")
    assert answer["url"] == f"/api/handbooks/{prop}#page={PETS_PAGE}"
    other = next(p for p in PROPERTIES if p != prop)
    assert answer["quote"] != CAT_POLICY[other]


def scores_descending(hits: list[dict]) -> bool:
    return all(a["score"] >= b["score"] for a, b in zip(hits, hits[1:], strict=False))


@pytest.mark.parametrize(
    ("prop", "question", "section", "page"),
    [
        ("aspen-court", "Is parking included?", "Parking", 3),
        ("aspen-court", "How much is the security deposit?", "Security deposit", 4),
        ("pine-court", "How much is the security deposit?", "Security deposit", 3),
        ("pine-court", "What is the lease length?", "Lease length", 3),
    ],
)
def test_other_topics_cite_their_page(book, prop, question, section, page):
    answer = ask(book, prop, question)["answers"][0]
    assert (answer["section"], answer["page"]) == (section, page)


def test_low_score_and_unknown_topics_escalate(book):
    weak = book.search("aspen-court", "Which month?")
    assert weak and weak[0]["score"] < MIN_SCORE
    assert ask(book, "aspen-court", "Which month?") == {
        "fields": {"name": None, "budget": None, "move_in": None},
        "answers": [],
        "review": ["Which month?"],
    }
    assert book.search("pine-court", "Is it quiet at night?") == []
    assert ask(book, "pine-court", "Is it quiet at night?")["review"] == ["Is it quiet at night?"]


def test_rent_exceptions_always_go_to_review(book):
    assert book.search("aspen-court", "Can you lower the rent?")[0]["section"] == "Rent payment"
    result = ask(book, "aspen-court", "Can you lower the rent? When is rent due?")
    assert result["review"] == ["Can you lower the rent?"]
    assert [a["section"] for a in result["answers"]] == ["Rent payment"]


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
    question = "Is there a pet fee?"
    expected = book.search("aspen-court", question)
    assert cached.search("aspen-court", question) == expected
    assert cached.search("aspen-court", question) == expected


@pytest.mark.parametrize(
    ("question", "normalized"),
    [
        ("can i bring my kitty?", "can i bring my cat?"),
        ("is there parking for my whip", "is there parking for my parking"),
        ("do u guys do short leases?", "do you guys do lease length?"),
        ("Are cats allowed at Pine Court?", "Are cats allowed at ?"),
        ("is the crib pet friendly?", "is the pets and animals?"),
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

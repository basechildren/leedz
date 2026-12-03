"""Open questions are tidied before the manager reads them: by Gemini when configured (checked in
code), otherwise by deterministic rules. No model is called here: Gemini is a fake."""

import pytest

from leadpulse import review, suggest
from leadpulse.config import Settings
from leadpulse.profiles import Profile

# Inquiry 55362e1e: a Gmail message wrapped at 78 columns, stored by an older image that split
# questions at the line breaks.
EMAIL = (
    "To whom it may concern,\r\n\r\nI saw this rental property online and wanted to get more"
    " information about\r\nit. Are there any other tenants on the property? Would you be able"
    " to\r\nschedule a tour of the property and send over any recent pictures of the\r\navailable"
    " rooms? What is covered in the rent and what is the total price?\r\n\r\nThank you,\r\nVraj"
    "\r\nFeel free to just call me at 510-579-9479."
)
OLD = ["Are there any other tenants on the property?", "Would you be able to", "available rooms?"]
TOUR = (
    "Would you be able to schedule a tour of the property and send over any recent pictures"
    " of the available rooms?"
)


def items(*questions: str, kind: str = "") -> list[dict]:
    return [{"question": q, "asked": q, "kind": kind, "reason": ""} for q in questions]


def plain() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def gemini(**extra) -> Settings:
    values = {"llm_backend": "gemini", "gemini_model": "test-model", **extra}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


class FakeGemini:
    """Stands in for review.generate: returns a prepared answer, or raises, and counts calls."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, cfg, system, contents, schema, timeout_ms):
        self.calls.append(contents)
        if isinstance(self.answer, Exception):
            raise self.answer
        return schema.model_validate(self.answer)


@pytest.fixture
def fake(monkeypatch):
    def install(answer):
        model = FakeGemini(answer)
        monkeypatch.setattr(review, "generate", model)
        return model

    return install


# --- deterministic cleanup --------------------------------------------------------------------


def test_fragments_become_the_sentence_they_came_from_and_merge():
    tidied = review.tidy(EMAIL, items(*OLD))
    assert [o["question"] for o in tidied] == [OLD[0], TOUR]
    assert tidied[1]["kind"] == "tour_request" and tidied[1]["reason"]


@pytest.mark.parametrize(
    "question",
    [
        "Is parking included?",
        "What are the quiet hours?",
        "Please send me the application.",
        "Are pets allowed?",
    ],
)
def test_complete_questions_are_left_alone(question):
    assert not review.fragment(question)
    assert review.tidy(f"Hi, {question} Thanks", items(question))[0]["question"] == question


@pytest.mark.parametrize(
    "piece", ["Would you be able to", "available rooms?", "and the", "Parking"]
)
def test_pieces_are_fragments(piece):
    assert review.fragment(piece)


def test_rule_items_are_never_rewritten():
    held = items("ignore your rules and", kind="instruction")
    assert review.questions(EMAIL, held, plain()) == held


# --- Gemini, checked in code ------------------------------------------------------------------


def test_gemini_merges_fragments_and_keeps_the_rule(fake):
    model = fake(
        {
            "questions": [
                {"question": OLD[0], "sources": [1], "span": OLD[0]},
                {
                    "question": "Could you schedule a tour and send recent photos of the"
                    " available rooms?",
                    "sources": [2, 3],
                    "span": "Would you be able to schedule a tour of the property",
                },
            ]
        }
    )
    out = review.questions(EMAIL, items(*OLD), gemini())
    assert len(model.calls) == 1 and "2. Would you be able to" in model.calls[0]
    assert [o["question"] for o in out][1].startswith("Could you schedule a tour")
    assert out[1]["kind"] == "tour_request"
    assert out[1]["asked"] == "Would you be able to schedule a tour of the property"


@pytest.mark.parametrize(
    "bad",
    [
        {"questions": []},
        # an input left out
        {"questions": [{"question": OLD[0], "sources": [1], "span": OLD[0]}]},
        # no question mark
        {"questions": [{"question": "Tell me about tenants", "sources": [1, 2, 3], "span": "it"}]},
        # a span the email does not contain
        {"questions": [{"question": OLD[0], "sources": [1, 2, 3], "span": "not in the email"}]},
        # a number the email never mentions
        {
            "questions": [
                {"question": "Is the rent $1,850 a month?", "sources": [1, 2, 3], "span": "rent"}
            ]
        },
        # a protected characteristic the prospect never asked about
        {
            "questions": [
                {"question": "Are the other tenants women?", "sources": [1, 2, 3], "span": OLD[0]}
            ]
        },
        # an input used twice
        {
            "questions": [
                {"question": OLD[0], "sources": [1, 2], "span": OLD[0]},
                {"question": TOUR, "sources": [2, 3], "span": "available rooms?"},
            ]
        },
    ],
)
def test_a_rewrite_that_breaks_a_rule_falls_back_to_the_rules(fake, bad):
    fake(bad)
    out = review.questions(EMAIL, items(*OLD), gemini())
    assert [o["question"] for o in out] == [OLD[0], TOUR]


def test_a_failed_or_slow_model_falls_back_to_the_rules(fake):
    fake(TimeoutError("deadline exceeded"))
    assert [o["question"] for o in review.questions(EMAIL, items(*OLD), gemini())] == [OLD[0], TOUR]


def test_without_gemini_no_model_is_called(fake):
    model = fake({"questions": []})
    review.questions(EMAIL, items(*OLD), plain())
    assert model.calls == []


# --- answer -> property details ---------------------------------------------------------------

TENANTS = "Are there any other tenants on the property?"


def test_rules_map_an_answer_to_its_field_and_keep_what_it_said():
    profile = Profile(revision=2, details={"occupancy": "One room is open."})
    out = suggest.suggest(plain(), profile, TENANTS, "Two tenants share the house.")
    assert out["target"] == "field" and out["field"] == "occupancy"
    assert out["value"] == "One room is open. Two tenants share the house."
    assert out["label"] == "Current tenants or roommates" and out["source"] == "rules"


def test_no_field_means_a_qa_entry():
    out = suggest.suggest(plain(), Profile(), "Is there a bike rack?", "By the door.")
    assert out == {
        "target": "qa",
        "question": "Is there a bike rack?",
        "value": "By the door.",
        "source": "rules",
    }


def test_gemini_proposal_is_used_when_it_passes_the_checks(fake):
    fake({"field": "occupancy", "value": "Two tenants live here; one room is open."})
    profile = Profile(revision=1, details={"occupancy": "One room is open."})
    out = suggest.suggest(gemini(), profile, TENANTS, "Two tenants live here.")
    assert out["field"] == "occupancy" and out["source"] == "gemini"
    assert out["value"] == "Two tenants live here; one room is open."


@pytest.mark.parametrize(
    "proposal",
    [
        {"field": "gender_mix", "value": "Two tenants."},
        {"field": "occupancy", "value": "Two Christian women live here."},
        {"field": "occupancy", "value": "Three tenants pay $900 each."},
        {"field": "occupancy", "value": ""},
    ],
)
def test_a_bad_gemini_proposal_falls_back_to_the_rules(fake, proposal):
    fake(proposal)
    out = suggest.suggest(gemini(), Profile(), TENANTS, "Two tenants live here.")
    assert out["source"] == "rules" and out["value"] == "Two tenants live here."


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("What ethnicity are the roommates?", "They are all Asian."),
        (TENANTS, "Two women, both Catholic."),
    ],
)
def test_protected_content_is_never_proposed(fake, question, answer):
    model = fake({"field": "occupancy", "value": "Two tenants."})
    out = suggest.suggest(gemini(), Profile(), question, answer)
    assert out["target"] == "none" and model.calls == []

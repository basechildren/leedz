"""Whole questions out of real email: wrapped lines joined, greeting and sign-off dropped.

The first fixture follows the shape of a real inquiry to Aspen Court (personal details changed):
the mail client wrapped every line near 75 characters, so splitting on line breaks used to turn
"Would you be able to" and "available rooms?" into separate "questions".
"""

from leadpulse import answering
from leadpulse.answering import analyze, asked
from leadpulse.config import Settings
from leadpulse.delivery import messages, open_items
from leadpulse.extraction import extract
from leadpulse.models import Inquiry
from leadpulse.questions import AskedQuestion, sentences, valid_questions
from leadpulse.retrieval import Handbook

WRAPPED = (
    "To whom it may concern,\r\n"
    "\r\n"
    "I saw this rental property online and wanted to get more information about\r\n"
    "it. Are there any other tenants on the property? Would you be able to\r\n"
    "schedule a tour of the property and send over any recent pictures of the\r\n"
    "available rooms? What is covered in the rent and what is the total price?\r\n"
    "\r\n"
    "Thank you,\r\n"
    "Sam\r\n"
    "Feel free to just call me at 303-555-0199.\r\n"
)
TENANTS = "Are there any other tenants on the property?"
TOUR = (
    "Would you be able to schedule a tour of the property and send over any recent pictures of"
    " the available rooms?"
)
RENT = "What is covered in the rent and what is the total price?"


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def inquiry(message: str = WRAPPED, key: str = "wrapped") -> Inquiry:
    return Inquiry(
        property_id="aspen-court", message=message, source_id=key, reply_to="sam@example.test"
    )


def test_wrapped_lines_become_whole_sentences():
    assert sentences(WRAPPED) == [
        "I saw this rental property online and wanted to get more information about it.",
        TENANTS,
        TOUR,
        RENT,
    ]
    # The name after the closing line is the sign-off name, even with a postscript after it.
    assert extract(WRAPPED, settings())["name"] == "Sam"


def test_lines_the_writer_ended_stay_apart():
    casual = "hey!!\n\ndo u do short leases? like just for spring\nalso is there parking\n\nthx\nj"
    assert sentences(casual) == [
        "do u do short leases?",
        "like just for spring",
        "also is there parking",
    ]


def test_bullets_and_lists_after_a_colon_are_separate():
    text = "Hello,\n\nA few questions:\n- Is there laundry\n- Can I paint the walls?\n\nBest\nKim"
    assert sentences(text) == ["A few questions:", "Is there laundry", "Can I paint the walls?"]


def test_deterministic_analysis_of_the_wrapped_email():
    cfg = settings()
    result = analyze(inquiry(), cfg, Handbook(cfg))
    assert [a["question"] for a in result["answers"]] == [RENT]
    assert result["answers"][0]["citation"] == "Aspen Court Residential Lease, p. 1, §4 Rent"
    # "Feel free to just call me at ..." below the sign-off asks for a call, not an answer.
    assert result["review"] == [TENANTS, TOUR, "Callback requested."]
    assert result["callback"] == {"asked": ["Feel free to just call me at 303-555-0199."]}
    assert [o["question"] for o in result["open"]] == [TENANTS, TOUR]
    assert all(o["reason"] for o in result["open"])
    for question in result["review"][:2]:  # no fragments
        assert question[0].isupper() and question.endswith("?") and len(question.split()) >= 5


def test_prospect_reply_is_warm_cited_and_lists_what_the_manager_will_answer():
    cfg = settings()
    record = {"input": inquiry().model_dump(), "call": None}
    result = analyze(inquiry(), cfg, Handbook(cfg))
    reply = messages(record, result, cfg)["prospect"][2]
    assert reply.startswith("Hi Sam,\n\nThank you for your interest in Aspen Court.")
    assert f"{RENT}\nMonthly rent is $1,850" in reply
    assert "(per Section 4 (Rent) of the Aspen Court Residential Lease, page 1)" in reply
    assert (
        f"Our property manager will follow up with you personally on:\n- {TENANTS}\n- {TOUR}\n"
        in reply
    )
    assert reply.endswith("Best regards,\nThe Aspen Court leasing team")
    assert "Would you be able to\n" not in reply

    summary = messages(record, result, cfg)["manager"][2]
    assert f"Needs your answer (2)\n1. {TENANTS}\n   Why:" in summary
    assert "> available rooms? What is covered" in summary  # the original, quoted


def test_rule_flagged_requests_are_not_echoed_to_the_prospect():
    cfg = settings()
    text = "Can I bring my cat? I want $200 off the rent or I will leave a bad review."
    result = analyze(inquiry(text, "discount"), cfg, Handbook(cfg))
    assert [o["kind"] for o in result["open"]] == ["negotiation"]
    reply = messages({"input": inquiry(text).model_dump()}, result, cfg)["prospect"][2]
    assert "$200" not in reply and "bad review" not in reply
    assert "- Your question about the rent, fees or discounts" in reply


def test_model_questions_must_quote_the_email():
    kept = valid_questions(
        WRAPPED,
        [
            AskedQuestion(question=TOUR, source="Would you be able to schedule a tour"),
            AskedQuestion(question="Is parking free?", source="Is parking free?"),  # invented
            AskedQuestion(question=TOUR, source="send over any recent pictures"),  # duplicate
            AskedQuestion(question="Tour?", source="tour"),  # too short to stand alone
        ],
    )
    assert kept == [{"question": TOUR, "source": "Would you be able to schedule a tour"}]


def test_gemini_questions_are_used_and_rules_still_apply(monkeypatch):
    """With a model, its rewritten questions are used; a discount request it left out is still
    sent to the manager by the rule check on the email's own sentences."""
    text = WRAPPED.replace(
        "Thank you,",
        "Could you also knock $100 off the rent for the first month?\r\n\r\nThank you,",
    )
    modeled = [
        {"question": TENANTS, "source": TENANTS},
        {"question": TOUR, "source": "Would you be able to schedule a tour of the property"},
        {"question": RENT, "source": RENT},
    ]
    monkeypatch.setattr(answering, "understand", lambda message, cfg: ({"name": "Sam"}, modeled))
    facts, items = asked(text, settings(llm_backend="gemini"))
    assert facts == {"name": "Sam"}
    assert [i["question"] for i in items] == [
        TENANTS,
        TOUR,
        RENT,
        "Could you also knock $100 off the rent for the first month?",
    ]
    assert [i["kind"] for i in items] == [None, None, None, "negotiation"]


def test_call_flags_join_the_open_questions_once():
    """A question flagged on the call that the email already asked appears once, and the
    manager can answer call-only flags through the same follow-up."""
    cfg = settings()
    text = "Is there a laundry room in the building?"
    record = {
        "input": inquiry(text, "call").model_dump(),
        "call": {
            "answered": True,
            "email": True,
            "status": "COMPLETED",
            "phone": "+13035550199",
            "turns": [
                {"question": "laundry?", "answers": [], "review": [text.lower()]},
                {"question": "rent", "answers": [], "review": ["Can you lower the rent?"]},
            ],
        },
    }
    result = analyze(inquiry(text, "call"), cfg, Handbook(cfg))
    record["result"] = result
    items = open_items(record)
    assert [o["question"] for o in items] == [text, "Can you lower the rent?"]
    assert items[1]["kind"] == "negotiation" and items[1]["reason"].startswith("Asked on the call")
    summary = messages(record, result, cfg)["manager"][2]
    assert "Needs your answer (2)" in summary and summary.count("laundry room") == 2  # list + quote
    reply = messages(record, result, cfg)["prospect"][2]
    assert reply.count("laundry room") == 1 and "lower the rent" not in reply
    # The recap after Talk to an agent is opt-in: no yes, no prospect email.
    record["call"]["email"] = False
    assert set(messages(record, result, cfg)) == {"manager"}
    del record["call"]["email"]
    assert set(messages(record, result, cfg)) == {"manager"}

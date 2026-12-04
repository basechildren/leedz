"""The fair-housing rule: decline questions about residents' traits, never the prospect's own."""

import pytest

from leadpulse.answering import rule_kind
from leadpulse.fair_housing import (
    PRIVATE_REPLY,
    about_residents,
    clauses,
    looks_protected,
    safe_text,
)
from leadpulse.profiles import Profile, decline_text, warnings

DECLINED = [
    "What ethnicity are the roommates?",
    "Are they all women?",
    "Any kids in the house?",
    "Are there any children living there?",
    "What religion are the tenants?",
    "Are the neighbors white?",
    "Are the roommates gay?",
    "How old are the roommates?",
    "Is anyone in the household disabled?",
    "What are the roommates' names?",
    "Can I get the phone numbers of the tenants?",
    "Are the other residents Muslim?",
    "How long has the current roommate lived there?",
    "When did the current tenant move in?",
    "Where does the current roommate work?",
    "Are there many college students living here?",
]

ANSWERED = [
    "How many roommates live there?",
    "What are the quiet hours?",
    "Can I have kids in the unit?",
    "I'm a woman, are the roommates quiet?",
    "Is it a straight walk to campus?",
    "Do they allow kids?",
    "I have two kids, are the neighbors quiet?",
    "Is it family friendly?",
    "What are the roommates like?",
    "We have a baby, is there room for a crib?",
    "Is the house old?",
    "Is there a white fence around the yard?",
    "My girlfriend and I are looking, do the tenants share the kitchen?",
    "Can I bring my wheelchair, is there a ramp?",
    "Do you rent to college students?",
]


@pytest.mark.parametrize("question", DECLINED)
def test_questions_about_residents_traits_are_declined(question):
    assert about_residents(question)
    assert rule_kind(question) == "tenant_privacy"


@pytest.mark.parametrize("question", ANSWERED)
def test_ordinary_and_self_describing_questions_are_not_declined(question):
    assert not about_residents(question)
    assert rule_kind(question) != "tenant_privacy"


def test_a_sentence_splits_where_a_new_question_starts():
    assert clauses("Are the roommates all women and what are the quiet hours?") == [
        "Are the roommates all women?",
        "What are the quiet hours?",
    ]
    assert clauses("Is parking included, and is there laundry?") == [
        "Is parking included?",
        "Is there laundry?",
    ]
    assert clauses("What are the rent and deposit?") == ["What are the rent and deposit?"]


def test_the_roommate_rule_is_not_a_lease_change_unless_someone_moves_in():
    assert rule_kind("What are the roommates like?") is None
    assert rule_kind("Do the roommates share the kitchen?") is None
    assert rule_kind("Can my friend move in with me as a roommate?") == "lease_change"
    assert rule_kind("Can I add a roommate to the lease?") == "lease_change"


def test_protected_text_is_left_out_but_ordinary_text_stays():
    assert looks_protected("Two Christian women live here.")
    assert not looks_protected("A 100-year-old house; applicants over age 18 apply alone.")
    assert not looks_protected("White kitchen cabinets.")
    assert (
        safe_text("Two tenants. Both are women. Quiet after 10.") == "Two tenants. Quiet after 10."
    )


def test_warnings_name_the_field_and_do_not_block_the_save():
    profile = Profile(
        details={"occupancy": "Two women.", "quiet_hours": "After 10 pm."},
        tenants=[{"label": "Room 1", "notes": "Works nights.", "consent": True}],  # pyright: ignore[reportArgumentType]
    )
    assert warnings(profile) == ["Current tenants or roommates"]


def test_the_decline_shares_general_household_details():
    profile = Profile(
        revision=1,
        details={"occupancy": "Three tenants. All women.", "quiet_hours": "After 10 pm."},
        tenants=[
            {"label": "Room 1", "notes": "Works nights.", "consent": True},  # pyright: ignore[reportArgumentType]
            {"label": "Room 2", "notes": "Plays guitar.", "consent": False},  # pyright: ignore[reportArgumentType]
        ],
    )
    text = decline_text(profile)
    assert text.startswith(PRIVATE_REPLY)
    assert "Three tenants." in text and "After 10 pm." in text and "Works nights." in text
    assert "women" not in text and "guitar" not in text
    assert decline_text(None).startswith(PRIVATE_REPLY)

"""Regex field extraction (the deterministic backend)."""

import pytest

from leadpulse.config import Settings
from leadpulse.extraction import extract

CFG = Settings(_env_file=None, llm_backend="fake")  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    ("message", "budget"),
    [
        ("My budget is $1,200, can you lower the rent to that?", "$1,200"),
        ("Budget: $1,750\nIs parking included?", "$1,750"),
        ("My budget is $950.", "$950"),
        ("budget of $1,234,567.50 or so", "$1,234,567.50"),
        ("My budget is $2,100.00, thanks", "$2,100.00"),
    ],
)
def test_budget_stops_at_the_amount(message, budget):
    assert extract(message, CFG)["budget"] == budget


@pytest.mark.parametrize(
    ("message", "move_in"),
    [
        ("I would like to move in on June 15. What is the deposit?", "June 15"),
        ("Move in 2027-02-01\nIs parking included?", "2027-02-01"),
        ("Hoping to move in on 2027-01-04, thanks", "2027-01-04"),
        ("My move-in date is March 1.", "March 1"),
        ("We could move in August.", "August"),
        ("I can move in whenever.", None),
    ],
)
def test_move_in_date(message, move_in):
    assert extract(message, CFG)["move_in"] == move_in

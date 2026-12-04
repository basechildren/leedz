"""Suggest where a manager's answer belongs in property details (rules and Gemini)."""

import pytest

from leadpulse import llm, suggest
from leadpulse.config import Settings
from leadpulse.profiles import Profile

TENANTS = "Are there any other tenants on the property?"


def plain() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def gemini(**extra) -> Settings:
    values = {"llm_backend": "gemini", "gemini_model": "test-model", **extra}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


class FakeGemini:
    """Stands in for llm.generate: returns a prepared answer, or raises, and counts calls."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, cfg, system, contents, schema, timeout_ms=20000):
        self.calls.append(contents)
        if isinstance(self.answer, Exception):
            raise self.answer
        return schema.model_validate(self.answer)


@pytest.fixture
def fake(monkeypatch):
    def install(answer):
        model = FakeGemini(answer)
        monkeypatch.setattr(llm, "generate", model)
        return model

    return install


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

"""The labeled retrieval eval (make eval) must not regress below its first recorded run."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Floors from the first run on 2026-12-02 (29/30, 41 questions); the data was not tuned to them.
RECALL_AT_5 = 29 / 30
ESCALATION_RECALL = 1.0
# Raised from 8/10 after the budget and move-in fixes of 2026-12-03 (10/10 on that run).
FIELD_ACCURACY = 1.0


@pytest.fixture(scope="module")
def result():
    spec = importlib.util.spec_from_file_location("leadpulse_eval", ROOT / "scripts/eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluate(module.load())


def test_recall_at_5_floor(result):
    assert result["recall_at_5"] >= RECALL_AT_5


def test_labeled_fields_are_extracted(result):
    assert result["field_accuracy"] >= FIELD_ACCURACY


def test_every_question_for_the_manager_is_escalated(result):
    assert result["escalation_recall"] >= ESCALATION_RECALL


def test_metrics_math():
    spec = importlib.util.spec_from_file_location("leadpulse_eval_m", ROOT / "scripts/eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def detail(expected, retrieved, cited, escalate, escalated, want=None, got=None):
        fields = {"name": None, "budget": None, "move_in": None}
        return {
            "row": {
                "expected_clauses": expected,
                "should_escalate": escalate,
                "expected_fields": {**fields, "name": want},
            },
            "retrieved": retrieved,
            "cited": cited,
            "fields": {**fields, "name": got},
            "escalated": escalated,
        }

    scores = module.score(
        [
            detail(["a#1 X"], ["b#2 Y", "a#1 X"], ["a#1 X"], False, False, "Ann", "Ann"),
            detail(["a#3 Z"], ["b#2 Y"], ["b#2 Y"], False, True, "Bo", None),
            detail([], [], [], True, True),
            detail([], [], [], True, False),
        ]
    )
    assert scores["recall_at_5"] == 0.5 and scores["citation_accuracy"] == 0.5
    assert scores["field_accuracy"] == 0.5 and scores["field_all_counts"] == (11, 12)
    assert scores["escalation_precision"] == 0.5 and scores["escalation_recall"] == 0.5

"""Run each persona email in samples/personas through the workflow; compare with expected.json."""

import json
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

from leadpulse.config import Settings
from leadpulse.email_intake import inquiry_from_email
from leadpulse.workflow import Workflow

PERSONAS = Path(__file__).resolve().parents[2] / "samples" / "personas"
EXPECTED = json.loads((PERSONAS / "expected.json").read_text())["personas"]


@pytest.fixture(scope="module")
def workflow(tmp_path_factory):
    path = tmp_path_factory.mktemp("personas") / "db.sqlite"
    cfg = Settings(_env_file=None, sqlite_path=path)  # pyright: ignore[reportCallIssue]
    return Workflow(cfg)


def test_every_persona_email_has_expectations():
    assert sorted(p.name for p in PERSONAS.glob("*.eml")) == sorted(e["file"] for e in EXPECTED)


@pytest.mark.parametrize("expected", EXPECTED, ids=[e["file"] for e in EXPECTED])
def test_persona(workflow, expected):
    msg = BytesParser(policy=policy.default).parsebytes((PERSONAS / expected["file"]).read_bytes())
    assert msg["To"] == "leadpulse.cu@gmail.com"
    req = inquiry_from_email(msg, expected["property"], "eml:" + str(msg["Message-ID"]))
    assert req.reply_to == expected["reply_to"]

    record = workflow.accept(req)
    final = workflow.process(record["id"])
    assert final is not None
    result = final["result"]

    assert result["fields"] == expected["fields"]
    answered = [(a["question"], a["citation"]) for a in result["answers"]]
    assert answered == [(a["question"], a["citation"]) for a in expected["answered"]]
    assert result["review"] == expected["escalated"]
    assert final["state"] == expected["state"]
    for answer in result["answers"]:
        assert answer["chunk_id"].startswith(expected["property"] + ":")
        assert answer["url"].startswith(f"/api/documents/{expected['property']}/")
        assert answer["url"].endswith(f"#page={answer['page']}")

    prospect = final["deliveries"]["prospect"]
    assert prospect["recipient"] == expected["reply_to"]
    for text in expected.get("must_not_contain", []):
        assert text not in prospect["body"]
        assert all(text not in a["quote"] for a in result["answers"])

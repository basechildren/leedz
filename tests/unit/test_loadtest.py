from email import policy
from email.parser import BytesParser

from leadpulse import loadtest
from leadpulse.email_intake import inquiry_from_email
from leadpulse.models import PROPERTIES


def row(n, created, dispatched, claimed, started, completed, state="ANSWERED", generation=1):
    return {
        "id": f"r{n}",
        "state": state,
        "created": created,
        "dispatched": dispatched,
        "claimed": claimed,
        "completed": completed,
        "generation": generation,
        "deliveries": {"prospect": {"started": started}, "manager": {"started": started + 0.01}},
    }


def test_percentile_is_nearest_rank():
    values = [float(v) for v in range(1, 101)]
    assert loadtest.percentile(values, 0.5) == 50
    assert loadtest.percentile(values, 0.95) == 95
    assert loadtest.percentile(values, 0.99) == 99
    assert loadtest.percentile([7.0], 0.99) == 7


def test_metrics_counts_stages_and_series():
    rows = [
        row(0, 100.0, 100.1, 100.3, 100.8, 101.0),
        row(1, 100.0, 100.2, 100.5, 101.5, 102.0, state="ESCALATED", generation=2),
        row(2, 101.0, 101.1, 101.2, 101.7, 103.0, state="FAILED"),
        {"id": "r3", "state": "PROCESSING", "created": 102.0, "completed": None, "generation": 1},
    ]
    m = loadtest.metrics("abcd", rows, now=110.0)
    assert (m["accepted"], m["completed"], m["in_flight"]) == (4, 3, 1)
    assert (m["failed"], m["escalated"], m["retried"]) == (1, 1, 1)
    assert m["elapsed_s"] == 10.0  # still running, so measured to now
    assert m["throughput_per_s"] == 0.3
    assert m["e2e_ms"] == {"n": 3, "p50": 2000.0, "p95": 2000.0, "p99": 2000.0, "max": 2000.0}
    stages = {s["name"]: s for s in m["stages"]}
    assert stages["publish"]["p50"] == 100.0
    assert stages["queue"]["p50"] == 200.0  # claimed - dispatched
    assert stages["processing"]["max"] == 1000.0  # claimed -> first email started
    assert stages["delivery"]["p50"] == 500.0  # first email started -> completed
    assert [p["t"] for p in m["series"]] == [1.0, 2.0, 3.0]


def test_metrics_of_an_empty_or_finished_run():
    assert loadtest.metrics("abcd", [])["e2e_ms"] is None
    m = loadtest.metrics("abcd", [row(0, 10.0, None, 10.5, 10.6, 11.0)], now=99.0)
    assert m["elapsed_s"] == 1.0 and m["throughput_per_s"] == 1.0  # finished: measured to the end
    stages = {s["name"]: s for s in m["stages"]}
    assert stages["publish"] == {"name": "publish", "n": 0}  # local profile: no Pub/Sub
    assert stages["queue"]["p50"] == 500.0  # measured from created when nothing was dispatched


def test_plan_cycles_properties_and_questions():
    plan = loadtest.plan(5, ["pine-court", "nowhere"])
    assert [p for p, _ in plan] == ["pine-court"] * 5
    assert plan[0][1] == loadtest.QUESTIONS[0] and plan[4][1] == loadtest.QUESTIONS[0]
    assert [p for p, _ in loadtest.plan(len(PROPERTIES))] == list(PROPERTIES)


def test_load_emails_are_tagged_and_other_headers_are_ignored():
    msg = BytesParser(policy=policy.default).parsebytes(
        loadtest.email("run1", 3, "aspen-court", "Is parking included?")
    )
    inquiry = inquiry_from_email(msg, "aspen-court", "gmail:x")
    assert inquiry.load_run == "run1" and inquiry.reply_to == "load-run1-3@example.test"

    msg.replace_header(loadtest.HEADER, "Not A Run!")
    assert inquiry_from_email(msg, "aspen-court", "gmail:y").load_run is None

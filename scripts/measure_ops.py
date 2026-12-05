"""Count the billable operations one inquiry costs, as input to the cost estimate.

Runs the real Workflow with PROFILE=gcp against the Firestore emulator of the local stack (make up)
and counts, per inquiry: Firestore document reads and writes, Pub/Sub publishes and their bytes,
Cloud Storage downloads, and the worker's CPU and wall time. Publishing is counted, not sent, so
the stack's workers never see these inquiries; the script calls process() itself, as the push
would. With --gemini it also records the exact prompts the Gemini backend would send (the model
client is replaced by a recorder, so nothing is called) and estimates tokens at 4 characters each.

Usage: uv run python scripts/measure_ops.py [--gemini]
"""

import argparse
import json
import os
import statistics
import sys
import time
import uuid
from email import message_from_bytes, policy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("FIRESTORE_EMULATOR_HOST", "127.0.0.1:8086")

from google.cloud.firestore_v1 import base_batch, document, query  # noqa: E402

from leadpulse.config import Settings  # noqa: E402
from leadpulse.models import Inquiry  # noqa: E402
from leadpulse.workflow import Workflow  # noqa: E402

PERSONAS = ROOT / "samples/personas"
counts = {"reads": 0, "writes": 0, "queries": 0}


def count(name, original, per_result=False):
    def wrapper(*args, **kwargs):
        result = original(*args, **kwargs)
        if per_result:  # a query is billed one read per document returned, at least one
            rows = list(result)
            counts["queries"] += 1
            counts["reads"] += max(1, len(rows))
            return iter(rows)
        counts[name] += 1
        return result

    return wrapper


document.DocumentReference.get = count("reads", document.DocumentReference.get)
query.Query.stream = count("reads", query.Query.stream, per_result=True)
for method in ("set", "update", "create", "delete"):
    setattr(
        base_batch.BaseBatch,
        method,
        count("writes", getattr(base_batch.BaseBatch, method)),
    )

prompts: list[dict] = []


class Recorder:
    """Stands in for google.genai.Client: keeps the prompt, returns an empty JSON answer."""

    def __init__(self, **_):
        self.models = SimpleNamespace(generate_content=self.generate)

    def generate(self, model, contents, config):
        prompts.append({"system": config.system_instruction, "contents": contents})
        return SimpleNamespace(text="{}")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def persona_inquiries() -> list[Inquiry]:
    expected = json.loads((PERSONAS / "expected.json").read_text())["personas"]
    out = []
    for p in expected:
        mail = message_from_bytes((PERSONAS / p["file"]).read_bytes(), policy=policy.default)
        body = mail.get_body(preferencelist=("plain",))
        out.append(
            Inquiry(
                property_id=p["property"],
                source_id=f"measure-{uuid.uuid4().hex[:12]}",
                message=body.get_content() if body else "",  # pyright: ignore[reportAttributeAccessIssue]
                reply_to=p["reply_to"],
            )
        )
    return out


def snapshot() -> dict:
    return dict(counts)


def delta(before: dict) -> dict:
    return {k: counts[k] - before[k] for k in counts}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gemini", action="store_true", help="record Gemini prompts (no calls)")
    args = parser.parse_args()
    cfg = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        profile="gcp",
        google_cloud_project="leadpulse-local",
        llm_backend="gemini" if args.gemini else "fake",
        gemini_model="gemini-3.1-flash-lite" if args.gemini else "",
        delivery_mode="capture",
        cache_mode="memory",
    )
    if args.gemini:
        import google.genai

        google.genai.Client = Recorder  # type: ignore[misc]
    flow = Workflow(cfg)
    publisher = Mock()
    published: list[int] = []
    publisher.topic_path.return_value = "projects/leadpulse-local/topics/leadpulse-tasks"
    publisher.publish.side_effect = lambda topic, data: published.append(len(data)) or Mock()
    vars(flow)["publisher"] = publisher

    inquiries = persona_inquiries()
    flow.book.index(inquiries[0].property_id)  # warm one index, as a running worker would be
    api_ops, worker_ops, cpu, wall = [], [], [], []
    for req in inquiries:
        before = snapshot()
        row, _ = flow.accept_new(req)
        flow.try_dispatch(row)
        api_ops.append(delta(before))
        before = snapshot()
        t, c = time.perf_counter(), time.process_time()
        flow.process(row["id"])
        wall.append(time.perf_counter() - t)
        cpu.append(time.process_time() - c)
        worker_ops.append(delta(before))

    before = snapshot()
    flow.sweep()
    flow.store.beat("sweep")
    sweep = delta(before)

    def mean(rows, key):
        return statistics.mean(r[key] for r in rows)

    n = len(inquiries)
    result = {
        "inquiries": n,
        "api": {k: mean(api_ops, k) for k in counts},
        "worker": {k: mean(worker_ops, k) for k in counts},
        "publishes_per_inquiry": len(published) / n,
        "publish_bytes": statistics.mean(published),
        "worker_wall_ms": {
            "mean": statistics.mean(wall) * 1000,
            "max": max(wall) * 1000,
        },
        "worker_cpu_ms_mean": statistics.mean(cpu) * 1000,
        "sweep_with_nothing_pending": sweep,
    }
    if args.gemini:
        chars = [len(p["system"]) + len(p["contents"]) for p in prompts]
        result["gemini"] = {
            "calls_per_inquiry": len(prompts) / n,
            "prompt_chars_mean": statistics.mean(chars),
            "input_tokens_per_inquiry_est": sum(chars) / 4 / n,
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

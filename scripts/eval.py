"""Score retrieval, field extraction and escalation on the labeled eval/questions.jsonl.

Runs the deterministic backend only (no model calls) against the packets in src/leadpulse/packets.
Prints the numbers and writes docs/evidence/eval.md. Usage: make eval

Metrics
- Recall@5: for each question with an expected clause, is one of them in the top 5 retrieved
  clauses of the whole message? A clause id is "<document slug>#<section number> <title>", e.g.
  "lease#14 Pets", stable across packet rebuilds.
- Citation accuracy: of the questions the system answered that have an expected clause, the share
  whose first citation is an expected clause.
- Field accuracy: name, budget and move-in date compared exactly with the labels, over the fields
  the label gives a value for, and over all three fields of every question (absent ones must
  come back empty).
- Escalation: a question counts as escalated when the analysis sends anything to the manager.
  Precision and recall are for the "should escalate" class.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from leadpulse.answering import analyze  # noqa: E402
from leadpulse.config import Settings  # noqa: E402
from leadpulse.models import Inquiry  # noqa: E402
from leadpulse.retrieval import Handbook  # noqa: E402

QUESTIONS = ROOT / "eval/questions.jsonl"
REPORT = ROOT / "docs/evidence/eval.md"
K = 5
FIELDS = ("name", "budget", "move_in")


def clause_id(hit: dict) -> str:
    number = hit.get("section_number") or ""
    return f"{hit['document_slug']}#{number + ' ' if number else ''}{hit['section']}"


def load(path: Path = QUESTIONS) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def ratio(hit: int, total: int) -> float | None:
    return hit / total if total else None


def evaluate(rows: list[dict], book: Handbook | None = None) -> dict:
    cfg = Settings(_env_file=None, llm_backend="fake", cache_mode="off")  # pyright: ignore[reportCallIssue]
    book = book or Handbook(cfg)
    known = {
        prop: {clause_id(c) for c in _chunks(book, prop)} for prop in {r["property"] for r in rows}
    }
    details = []
    for n, row in enumerate(rows):
        unknown = [c for c in row["expected_clauses"] if c not in known[row["property"]]]
        if unknown:
            raise ValueError(f"question {n + 1}: no clause {unknown} in {row['property']}")
        hits = book.search(row["property"], row["question"], K)
        prop, message = row["property"], row["question"]
        result = analyze(
            Inquiry(property_id=prop, source_id=f"eval-{n}", message=message), cfg, book
        )
        cited = [clause_id(_by_chunk(book, prop, a["chunk_id"])) for a in result["answers"]]
        details.append(
            {
                "row": row,
                "retrieved": [clause_id(h) for h in hits],
                "cited": cited,
                "fields": result["fields"],
                "escalated": bool(result["review"]),
            }
        )
    return {"details": details, **score(details)}


def _chunks(book: Handbook, prop: str) -> list[dict]:
    return [
        {"document_slug": c.document_slug, "section_number": c.section_number, "section": c.section}
        for c in book.chunks(prop)  # pyright: ignore[reportArgumentType]
    ]


def _by_chunk(book: Handbook, prop: str, chunk_id: str) -> dict:
    chunk = next(c for c in book.chunks(prop) if c.chunk_id == chunk_id)  # pyright: ignore[reportArgumentType]
    return {
        "document_slug": chunk.document_slug,
        "section_number": chunk.section_number,
        "section": chunk.section,
    }


def score(details: list[dict]) -> dict:
    retrieval = [d for d in details if d["row"]["expected_clauses"]]
    found = [d for d in retrieval if set(d["retrieved"]) & set(d["row"]["expected_clauses"])]
    answered = [d for d in retrieval if d["cited"]]
    correct = [d for d in answered if d["cited"][0] in d["row"]["expected_clauses"]]

    present = present_ok = every = every_ok = 0
    for d in details:
        for field in FIELDS:
            want, got = d["row"]["expected_fields"].get(field), d["fields"].get(field)
            every += 1
            every_ok += want == got
            if want is not None:
                present += 1
                present_ok += want == got

    tp = sum(d["escalated"] and d["row"]["should_escalate"] for d in details)
    fp = sum(d["escalated"] and not d["row"]["should_escalate"] for d in details)
    fn = sum(not d["escalated"] and d["row"]["should_escalate"] for d in details)
    return {
        "questions": len(details),
        "recall_at_5": ratio(len(found), len(retrieval)),
        "recall_counts": (len(found), len(retrieval)),
        "citation_accuracy": ratio(len(correct), len(answered)),
        "citation_counts": (len(correct), len(answered)),
        "field_accuracy": ratio(present_ok, present),
        "field_counts": (present_ok, present),
        "field_accuracy_all": ratio(every_ok, every),
        "field_all_counts": (every_ok, every),
        "escalation_precision": ratio(tp, tp + fp),
        "escalation_recall": ratio(tp, tp + fn),
        "escalation_counts": {"tp": tp, "fp": fp, "fn": fn},
    }


def pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def report(result: dict) -> str:
    def frac(key: str) -> str:
        hit, total = result[key]
        return f"{hit}/{total}"

    esc = result["escalation_counts"]
    metrics = [
        (
            f"Recall@{K} (expected clause in the top {K})",
            result["recall_at_5"],
            frac("recall_counts"),
        ),
        (
            "Citation accuracy (answered with an expected clause)",
            result["citation_accuracy"],
            frac("citation_counts"),
        ),
        ("Field accuracy (labeled fields)", result["field_accuracy"], frac("field_counts")),
        (
            "Field accuracy (all fields, absent must be empty)",
            result["field_accuracy_all"],
            frac("field_all_counts"),
        ),
        (
            "Escalation precision",
            result["escalation_precision"],
            f"{esc['tp']}/{esc['tp'] + esc['fp']}",
        ),
        ("Escalation recall", result["escalation_recall"], f"{esc['tp']}/{esc['tp'] + esc['fn']}"),
    ]
    metrics = [(label, pct(value), count) for label, value, count in metrics]
    lines = [
        "# Retrieval and escalation evaluation",
        "",
        f"Generated by `make eval` on {date.today().isoformat()} from "
        f"[eval/questions.jsonl](../../eval/questions.jsonl) ({result['questions']} labeled "
        "questions over the three filled-lease property packets). Deterministic backend: BM25 "
        "retrieval, regex field extraction and the rule-based escalation checks. No model calls.",
        "",
        "| Metric | Value | Count |",
        "|---|---|---|",
        *(f"| {label} | {value} | {count} |" for label, value, count in metrics),
        "",
        "A clause id is `<document>#<section> <title>`. Twelve questions come from the persona "
        "emails in `samples/personas/expected.json`; the rest were written for this set and were "
        "not changed after the first run.",
        "",
        "## Misses",
        "",
        "| # | Property | Question | Expected | Retrieved (top 5) / cited | Escalated (expected) |",
        "|---|---|---|---|---|---|",
    ]
    for n, d in enumerate(result["details"], 1):
        row = d["row"]
        expected = row["expected_clauses"]
        miss_recall = expected and not set(d["retrieved"]) & set(expected)
        miss_cite = expected and d["cited"] and d["cited"][0] not in expected
        miss_esc = d["escalated"] != row["should_escalate"]
        miss_field = any(row["expected_fields"].get(f) != d["fields"].get(f) for f in FIELDS)
        if not (miss_recall or miss_cite or miss_esc or miss_field):
            continue
        question = row["question"].replace("\n", " ").replace("|", "\\|")
        got = "; ".join(d["retrieved"]) + (f" / cited {d['cited'][0]}" if d["cited"] else "")
        if miss_field:
            got += f" / fields {json.dumps(d['fields'])}"
        lines.append(
            f"| {n} | {row['property']} | {question} | {'; '.join(expected) or '—'} | {got} "
            f"| {d['escalated']} ({row['should_escalate']}) |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--out", type=Path, default=REPORT)
    args = parser.parse_args()
    result = evaluate(load(args.questions))
    print(f"questions            {result['questions']}")
    print(f"Recall@{K}             {pct(result['recall_at_5'])}  {result['recall_counts']}")
    print(f"citation accuracy    {pct(result['citation_accuracy'])}  {result['citation_counts']}")
    print(f"field accuracy       {pct(result['field_accuracy'])}  {result['field_counts']}")
    print(f"  all fields         {pct(result['field_accuracy_all'])}  {result['field_all_counts']}")
    print(f"escalation precision {pct(result['escalation_precision'])}")
    print(f"escalation recall    {pct(result['escalation_recall'])}  {result['escalation_counts']}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report(result))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

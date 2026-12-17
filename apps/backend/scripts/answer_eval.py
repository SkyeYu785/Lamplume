"""Run answer-level evaluation (LLM judge) over an evaluation dataset.

Usage::

    python scripts/answer_eval.py --dataset "财务报告 · 82 题"
    python scripts/answer_eval.py --dataset "财务报告 · 82 题" --limit 10
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lamplume import db  # noqa: E402
from lamplume.services.answer_eval import evaluate_dataset  # noqa: E402
from lamplume.services.llm import LLMUnavailable  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="dataset id or name")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    args = parser.parse_args()

    db.init_db()
    dataset = db.query_one(
        "SELECT * FROM eval_datasets WHERE id = ? OR name = ?", (args.dataset, args.dataset)
    )
    if dataset is None:
        print("dataset not found:", args.dataset)
        return

    try:
        report = evaluate_dataset(dataset["id"], limit=args.limit)
    except LLMUnavailable as exc:
        print("LLM unavailable:", exc)
        return

    print(f"dataset: {report['dataset']} ({report['cases']} cases)")
    print(
        f"answerable={report['answerable_cases']} no_answer={report['no_answer_cases']} "
        f"refused_answerable={report['refused_answerable']}"
    )
    print(
        "| correctness | faithfulness | citation | refusal | p50 | p95 |"
    )
    print("|---|---|---|---|---|---|")
    print(
        "| {c:.1%} | {f:.1%} | {ci:.1%} | {r:.1%} | {p50:.0f} ms | {p95:.0f} ms |".format(
            c=report["answer_correctness"],
            f=report["faithfulness"],
            ci=report["citation_rate"],
            r=report["refusal_accuracy"],
            p50=report["latency_p50"],
            p95=report["latency_p95"],
        )
    )

    failures = [item for item in report["results"] if not item["correct"]]
    print(f"\nfailed / incorrect ({len(failures)}):")
    for item in failures[:10]:
        print(f"  Q: {item['question']}")
        print(f"     answer: {item['answer'][:120]}")
        print(f"     expected: {item['expected'][:120]} | reason: {item['reason']}")

    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("report written to", args.report)


if __name__ == "__main__":
    main()

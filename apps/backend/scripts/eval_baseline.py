"""Run the P0 baseline matrix and print a comparison table.

Usage::

    python scripts/eval_baseline.py --dataset 第13章自动评测集
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lamplume import db  # noqa: E402
from lamplume.services import evaluation  # noqa: E402

CONFIGS = [
    ("vector", {"mode": "vector", "rerank": False}),
    ("keyword", {"mode": "keyword", "rerank": False}),
    ("hybrid", {"mode": "hybrid", "rerank": False}),
    ("hybrid+rerank", {"mode": "hybrid", "rerank": True, "compare_rerank": True}),
    (
        "hybrid+rerank (no filter)",
        {
            "mode": "hybrid",
            "rerank": True,
            "relative_cutoff": 0,
            "min_score": 0,
        },
    ),
]


def run(dataset_id: str, kb_id: str, config: dict) -> dict:
    run_id = uuid.uuid4().hex
    payload = {"top_k": 5, "eval_depth": 20, **config}
    db.execute(
        "INSERT INTO eval_runs (id, dataset_id, kb_id, status, config, metrics, created_at)"
        " VALUES (?, ?, ?, 'pending', ?, '{}', ?)",
        (run_id, dataset_id, kb_id, json.dumps(payload), db.now()),
    )
    evaluation.execute_run(run_id)
    row = db.query_one("SELECT * FROM eval_runs WHERE id = ?", (run_id,))
    return {
        "id": run_id,
        "status": row["status"],
        "error": row.get("error"),
        "metrics": db.loads(row["metrics"], {}),
    }


def pct(value) -> str:
    return f"{value * 100:.1f}%" if isinstance(value, (int, float)) else "—"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="dataset id or name")
    args = parser.parse_args()

    db.init_db()
    dataset = db.query_one(
        "SELECT * FROM eval_datasets WHERE id = ? OR name = ?", (args.dataset, args.dataset)
    )
    if dataset is None:
        print("dataset not found:", args.dataset)
        return

    print(f"dataset: {dataset['name']} ({dataset['id']})")
    print(
        "| config | hit | recall | mrr | ndcg | cand | R@1 | R@10 | lift | no-ans | p95 |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")

    failures = 0
    for name, config in CONFIGS:
        result = run(dataset["id"], dataset["kb_id"], config)
        metrics = result["metrics"]
        if result["status"] != "done":
            failures += 1
            print(f"| {name} | FAILED: {result['error']} |||||||||")
            continue
        print(
            "| {name} | {hit} | {recall} | {mrr} | {ndcg} | {cand} | {r1} | {r10} | {lift} | {noans} | {p95} ms |".format(
                name=name,
                hit=pct(metrics.get("hit_rate")),
                recall=pct(metrics.get("recall")),
                mrr=f"{metrics.get('mrr', 0):.3f}",
                ndcg=f"{metrics.get('ndcg', 0):.3f}",
                cand=pct(metrics.get("candidate_hit_rate")),
                r1=pct(metrics.get("recall@1")),
                r10=pct(metrics.get("recall@10")),
                lift=(
                    f"{metrics['rerank_lift']:+.3f}"
                    if "rerank_lift" in metrics
                    else "—"
                ),
                noans=(
                    pct(metrics.get("no_answer_accuracy"))
                    if "no_answer_accuracy" in metrics
                    else "—"
                ),
                p95=round(metrics.get("latency_p95", 0)),
            )
        )

    print(f"\ndone, failures={failures}")


if __name__ == "__main__":
    main()

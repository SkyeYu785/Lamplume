"""Answer-level evaluation with an LLM judge.

Retrieval metrics say whether the right chunk was found; these metrics say
whether the generated answer is correct, grounded in the retrieved context and
properly cited.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

from .. import db
from .answer import answer_question
from .llm import LLMClient, get_llm

logger = logging.getLogger(__name__)


class RunCancelled(Exception):
    """Raised inside a running job when the user cancels it."""


JUDGE_SYSTEM = "你是严格的 RAG 答案评审员。只输出 JSON，不要解释。"

JUDGE_TEMPLATE = """【问题】
{question}

【标准答案】
{expected}

【模型回答】
{answer}

【参考资料】
{sources}

请判断：
- correct：模型回答与标准答案在关键事实、数值、结论上是否一致（1=一致，0=不一致/缺失/冲突）
- faithful：模型回答中的每个事实是否都能在参考资料中找到依据（1=全部有依据，0=存在编造或外部知识）
- cited：模型回答是否给出了 [n] 引用，且编号能在参考资料中找到（1=是，0=否）

只输出 JSON：
{{"correct":1,"faithful":1,"cited":1,"reason":"不超过30字"}}"""


def parse_judgement(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            return {
                "correct": 1 if int(data.get("correct", 0)) else 0,
                "faithful": 1 if int(data.get("faithful", 0)) else 0,
                "cited": 1 if int(data.get("cited", 0)) else 0,
                "reason": str(data.get("reason", ""))[:120],
            }
        except (ValueError, TypeError):
            pass
    return {"correct": 0, "faithful": 0, "cited": 0, "reason": "无法解析评审输出"}


def judge(
    llm: LLMClient, question: str, expected: str, answer: str, sources: list[dict]
) -> dict[str, Any]:
    source_text = "\n\n".join(
        f"[{item['index']}] {item.get('doc_name', '')}\n{item.get('text', '')[:800]}"
        for item in sources[:5]
    )
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM},
        {
            "role": "user",
            "content": JUDGE_TEMPLATE.format(
                question=question,
                expected=expected or "（未提供标准答案）",
                answer=answer,
                sources=source_text or "（无）",
            ),
        },
    ]
    return parse_judgement(llm.chat(messages, temperature=0.0, max_tokens=200))


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    import numpy as np

    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def _judge_result(client: LLMClient, case: dict, result: dict) -> dict[str, Any]:
    if result["refused"]:
        return {
            "correct": 0,
            "faithful": 0,
            "cited": 0,
            "reason": "模型拒答",
        }
    return judge(
        client,
        case["question"],
        case.get("expected_answer") or "",
        result["answer"],
        result.get("sources", []),
    )


def evaluate_dataset(
    dataset_id: str,
    *,
    limit: int | None = None,
    top_k: int = 5,
    mode: str = "hybrid",
    rerank: bool = True,
    compare_rerank: bool = False,
    llm: LLMClient | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    dataset = db.query_one("SELECT * FROM eval_datasets WHERE id = ?", (dataset_id,))
    if dataset is None:
        raise ValueError("dataset not found")
    client = llm or get_llm()

    cases = db.query_all(
        "SELECT * FROM eval_cases WHERE dataset_id = ? ORDER BY created_at, rowid",
        (dataset_id,),
    )
    if limit:
        cases = cases[:limit]

    answerable: list[dict] = []
    no_answer: list[dict] = []
    latencies: list[float] = []
    no_rerank_latencies: list[float] = []
    total = len(cases)

    for index, case in enumerate(cases, start=1):
        if should_cancel and should_cancel():
            raise RunCancelled()
        expect_no_answer = bool(case.get("expect_no_answer"))
        started = time.perf_counter()
        result = answer_question(
            dataset["kb_id"],
            case["question"],
            top_k=top_k,
            mode=mode,
            llm=client,
            use_rerank=rerank,
        )
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        latencies.append(latency_ms)

        baseline_result: dict[str, Any] | None = None
        baseline_latency_ms: float | None = None
        if compare_rerank:
            baseline_started = time.perf_counter()
            baseline_result = answer_question(
                dataset["kb_id"],
                case["question"],
                top_k=top_k,
                mode=mode,
                llm=client,
                use_rerank=False,
            )
            baseline_latency_ms = round((time.perf_counter() - baseline_started) * 1000, 2)
            no_rerank_latencies.append(baseline_latency_ms)

        if expect_no_answer:
            refusal_item = {
                "case_id": case["id"],
                "question": case["question"],
                "refused": bool(result["refused"]),
                "refusal_correct": 1 if result["refused"] else 0,
                "answer": result["answer"][:200],
                "latency_ms": latency_ms,
            }
            if baseline_result is not None:
                refusal_item["refused_no_rerank"] = bool(baseline_result["refused"])
                refusal_item["refusal_correct_no_rerank"] = (
                    1 if baseline_result["refused"] else 0
                )
                refusal_item["latency_ms_no_rerank"] = baseline_latency_ms
            no_answer.append(refusal_item)
        else:
            judgement = _judge_result(client, case, result)
            answer_item = {
                "case_id": case["id"],
                "question": case["question"],
                "answer": result["answer"][:300],
                "expected": (case.get("expected_answer") or "")[:200],
                "citations": [cite["index"] for cite in result["citations"]],
                "refused": bool(result["refused"]),
                "latency_ms": latency_ms,
                **judgement,
            }
            if baseline_result is not None:
                baseline_judgement = _judge_result(client, case, baseline_result)
                answer_item["correct_no_rerank"] = baseline_judgement["correct"]
                answer_item["faithful_no_rerank"] = baseline_judgement["faithful"]
                answer_item["cited_no_rerank"] = baseline_judgement["cited"]
                answer_item["refused_no_rerank"] = bool(baseline_result["refused"])
                answer_item["reason_no_rerank"] = baseline_judgement["reason"]
                answer_item["latency_ms_no_rerank"] = baseline_latency_ms
            answerable.append(answer_item)
        if on_progress:
            on_progress(index, total)

    def mean(items: list[dict], key: str) -> float:
        if not items:
            return 0.0
        return round(sum(item[key] for item in items) / len(items), 4)

    report = {
        "dataset": dataset["name"],
        "dataset_id": dataset_id,
        "cases": len(cases),
        "answerable_cases": len(answerable),
        "no_answer_cases": len(no_answer),
        "answer_correctness": mean(answerable, "correct"),
        "faithfulness": mean(answerable, "faithful"),
        "citation_rate": mean(answerable, "cited"),
        "refused_answerable": sum(1 for item in answerable if item["reason"] == "模型拒答"),
        "refusal_accuracy": mean(no_answer, "refusal_correct"),
        "latency_p50": round(_percentile(latencies, 50), 2),
        "latency_p95": round(_percentile(latencies, 95), 2),
        "rerank": 1.0 if rerank else 0.0,
        "results": answerable,
        "refusals": no_answer,
    }
    if compare_rerank:
        if answerable:
            report["answer_correctness_no_rerank"] = mean(answerable, "correct_no_rerank")
            report["faithfulness_no_rerank"] = mean(answerable, "faithful_no_rerank")
            report["citation_rate_no_rerank"] = mean(answerable, "cited_no_rerank")
            report["rerank_lift"] = round(
                sum(item["correct"] - item["correct_no_rerank"] for item in answerable)
                / len(answerable),
                4,
            )
        if no_answer:
            report["refusal_accuracy_no_rerank"] = mean(
                no_answer, "refusal_correct_no_rerank"
            )
            report["refusal_rerank_lift"] = round(
                sum(
                    item["refusal_correct"] - item["refusal_correct_no_rerank"]
                    for item in no_answer
                )
                / len(no_answer),
                4,
            )
        if no_rerank_latencies:
            report["latency_p50_no_rerank"] = round(
                _percentile(no_rerank_latencies, 50), 2
            )
            report["latency_p95_no_rerank"] = round(
                _percentile(no_rerank_latencies, 95), 2
            )
    return report


_ANSWER_METRIC_KEYS = (
    "cases",
    "answerable_cases",
    "no_answer_cases",
    "answer_correctness",
    "faithfulness",
    "citation_rate",
    "refused_answerable",
    "refusal_accuracy",
    "latency_p50",
    "latency_p95",
    "rerank",
)

_ANSWER_COMPARE_METRIC_KEYS = (
    "answer_correctness_no_rerank",
    "faithfulness_no_rerank",
    "citation_rate_no_rerank",
    "rerank_lift",
    "refusal_accuracy_no_rerank",
    "refusal_rerank_lift",
    "latency_p50_no_rerank",
    "latency_p95_no_rerank",
)


def recover_interrupted_runs() -> int:
    """Mark answer evaluation runs interrupted by a restart as failed (retryable)."""
    return db.execute(
        "UPDATE answer_eval_runs SET status = 'failed', error = ?, finished_at = ?"
        " WHERE status IN ('pending', 'running')",
        ("服务重启中断，可重试", db.now()),
    )


def _should_cancel(run_id: str) -> bool:
    row = db.query_one("SELECT status FROM answer_eval_runs WHERE id = ?", (run_id,))
    return row is None or row["status"] == "cancelled"


def execute_answer_run(run_id: str) -> None:
    """Run an answer-level evaluation job in the background."""
    run = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
    if run is None:
        return
    claimed = db.execute(
        "UPDATE answer_eval_runs SET status = 'running', error = NULL, done_count = 0"
        " WHERE id = ? AND status = 'pending'",
        (run_id,),
    )
    if not claimed:
        # Already cancelled (or picked up) before the job started.
        return
    try:
        dataset = db.query_one("SELECT * FROM eval_datasets WHERE id = ?", (run["dataset_id"],))
        if dataset is None:
            raise RuntimeError("评测集不存在")
        count_row = db.query_one(
            "SELECT COUNT(*) AS n FROM eval_cases WHERE dataset_id = ?", (dataset["id"],)
        )
        if not count_row or int(count_row["n"]) == 0:
            raise RuntimeError("评测集中还没有用例")

        config = db.loads(run.get("config"), {})
        raw_limit = config.get("limit")
        limit = int(raw_limit) if raw_limit else None
        top_k = int(config.get("top_k", 5))
        mode = str(config.get("mode", "hybrid"))
        rerank = bool(config.get("rerank", True))
        compare_rerank = bool(config.get("compare_rerank", False))
        available = int(count_row["n"])
        total_count = min(available, limit) if limit else available
        db.execute(
            "UPDATE answer_eval_runs SET total_count = ?, done_count = 0 WHERE id = ?",
            (total_count, run_id),
        )

        def on_progress(done: int, total: int) -> None:
            db.execute(
                "UPDATE answer_eval_runs SET done_count = ?, total_count = ? WHERE id = ?",
                (done, total, run_id),
            )

        report = evaluate_dataset(
            dataset["id"],
            limit=limit,
            top_k=top_k,
            mode=mode,
            rerank=rerank,
            compare_rerank=compare_rerank,
            on_progress=on_progress,
            should_cancel=lambda: _should_cancel(run_id),
        )
        metrics = {key: float(report.get(key, 0.0) or 0.0) for key in _ANSWER_METRIC_KEYS}
        if compare_rerank:
            for key in _ANSWER_COMPARE_METRIC_KEYS:
                if key in report:
                    metrics[key] = float(report.get(key) or 0.0)
        results = report.get("results", [])
        refusals = report.get("refusals", [])
        cases = int(report.get("cases", 0))
        with db.transaction() as conn:
            updated = conn.execute(
                "UPDATE answer_eval_runs SET status = 'done', metrics = ?, results = ?,"
                " refusals = ?, case_count = ?, total_count = ?, done_count = ?,"
                " error = NULL, finished_at = ? WHERE id = ? AND status = 'running'",
                (
                    json.dumps(metrics),
                    json.dumps(results, ensure_ascii=False),
                    json.dumps(refusals, ensure_ascii=False),
                    cases,
                    cases,
                    cases,
                    db.now(),
                    run_id,
                ),
            )
            if updated.rowcount == 0:
                logger.info("answer eval run %s was cancelled before completion", run_id)
                return
        logger.info("answer eval run %s finished: %s", run_id, metrics)
    except RunCancelled:
        logger.info("answer eval run %s cancelled", run_id)
        db.execute(
            "UPDATE answer_eval_runs SET finished_at = COALESCE(finished_at, ?)"
            " WHERE id = ? AND status = 'cancelled'",
            (db.now(), run_id),
        )
    except Exception as exc:  # noqa: BLE001 - reported through the run record
        logger.warning("answer eval run %s failed: %s", run_id, exc)
        db.execute(
            "UPDATE answer_eval_runs SET status = 'failed', error = ?, finished_at = ?"
            " WHERE id = ? AND status = 'running'",
            (str(exc)[:1000], db.now(), run_id),
        )

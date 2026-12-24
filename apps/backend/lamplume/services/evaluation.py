"""Retrieval evaluation.

A case is a question plus ground truth in either of two forms:

* ``reference_doc_ids`` – the documents that contain the answer (doc level).
* ``keywords``           – strings that must appear in the retrieved context
                           (answer level, useful when a document is long).

A retrieved chunk counts as relevant when it belongs to a reference document or
contains one of the keywords. Metrics are then computed on the top-k ranking.
"""

from __future__ import annotations

import json
import logging
import math
import uuid

import numpy as np

from .. import db
from . import retrieval
from .text import snippet

logger = logging.getLogger(__name__)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def _bootstrap_ci(values: list[float], samples: int = 1000) -> float:
    """Half-width of the 95% bootstrap confidence interval for the mean."""
    if len(values) < 3:
        return 0.0
    array = np.asarray(values, dtype=np.float64)
    rng = np.random.default_rng(42)
    means = np.array(
        [rng.choice(array, size=array.size, replace=True).mean() for _ in range(samples)]
    )
    low, high = np.percentile(means, [2.5, 97.5])
    return float((high - low) / 2)


def _relevance(
    hits: list[dict],
    references: set[str],
    reference_chunks: set[str],
    keywords: list[str],
) -> tuple[list[bool], list[float], int, list[str]]:
    lowercase = [kw.strip().lower() for kw in keywords if kw and kw.strip()]

    # ``flags`` marks every chunk that touches the ground truth (used for hit/MRR
    # and for highlighting in the UI). ``gains`` counts each annotated unit only
    # once, otherwise a single keyword repeated in many chunks would push nDCG
    # above 1.
    flags: list[bool] = []
    gains: list[float] = []
    covered: set[tuple[str, str]] = set()

    for hit in hits:
        if reference_chunks:
            units: set[tuple[str, str]] = (
                {("chunk", hit["chunk_id"])} if hit["chunk_id"] in reference_chunks else set()
            )
        else:
            text = (hit["text"] + "\n" + (hit.get("context") or "")).lower()
            units = set()
            if hit["doc_id"] in references:
                units.add(("doc", hit["doc_id"]))
            for keyword in lowercase:
                if keyword in text:
                    units.add(("keyword", keyword))

        flags.append(bool(units))
        gains.append(1.0 if units - covered else 0.0)
        covered |= units

    if reference_chunks:
        gold = len(reference_chunks)
    elif references:
        gold = len(references)
    else:
        gold = len(lowercase)
    return flags, gains, gold, lowercase


def _metrics_at(
    hits: list[dict],
    flags: list[bool],
    gains: list[float],
    references: set[str],
    reference_chunks: set[str],
    keywords: list[str],
    gold: int,
    k: int,
) -> dict:
    subset_hits = hits[:k]
    subset_flags = flags[:k]
    subset_gains = gains[:k]

    if reference_chunks:
        retrieved = {hit["chunk_id"] for hit in subset_hits}
        recall = len(retrieved & reference_chunks) / max(gold, 1)
    elif references:
        retrieved = {hit["doc_id"] for hit in subset_hits}
        recall = len(retrieved & references) / max(gold, 1)
    else:
        joined = "\n".join(
            hit["text"] + "\n" + (hit.get("context") or "") for hit in subset_hits
        ).lower()
        recall = sum(1 for kw in keywords if kw in joined) / max(gold, 1)

    hit_at_k = 1.0 if any(subset_flags) else 0.0

    mrr = 0.0
    for position, relevant in enumerate(subset_flags, start=1):
        if relevant:
            mrr = 1.0 / position
            break

    dcg = sum(
        1.0 / math.log2(position + 1) for position, gain in enumerate(subset_gains, start=1) if gain
    )
    ideal = min(gold, k)
    idcg = sum(1.0 / math.log2(position + 1) for position in range(1, ideal + 1))
    ndcg = min(dcg / idcg, 1.0) if idcg else 0.0

    return {"hit": hit_at_k, "recall": recall, "mrr": mrr, "ndcg": ndcg}


def _candidate_relevant(
    candidate: dict, references: set[str], reference_chunks: set[str], keywords: list[str]
) -> bool:
    if reference_chunks:
        return candidate["chunk_id"] in reference_chunks
    if candidate["doc_id"] in references:
        return True
    text = candidate["text"].lower()
    return any(kw in text for kw in keywords)


def _case_metrics(
    hits: list[dict],
    references: set[str],
    reference_chunks: set[str],
    keywords: list[str],
    k: int,
) -> tuple[dict, list[bool]]:
    """Backwards-compatible helper used by unit tests and plugins."""
    flags, gains, gold, lowercase = _relevance(hits, references, reference_chunks, keywords)
    metrics = _metrics_at(
        hits, flags, gains, references, reference_chunks, lowercase, gold, k
    )
    return metrics, flags


def recover_interrupted_runs() -> int:
    """Mark retrieval evaluation runs interrupted by a restart as failed (retryable)."""
    return db.execute(
        "UPDATE eval_runs SET status = 'failed', error = ?, finished_at = ?"
        " WHERE status IN ('pending', 'running')",
        ("服务重启中断，可重试", db.now()),
    )


def _is_cancelled(run_id: str) -> bool:
    row = db.query_one("SELECT status FROM eval_runs WHERE id = ?", (run_id,))
    return row is None or row["status"] == "cancelled"


def _mark_cancelled(run_id: str) -> None:
    db.execute(
        "UPDATE eval_runs SET finished_at = COALESCE(finished_at, ?)"
        " WHERE id = ? AND status = 'cancelled'",
        (db.now(), run_id),
    )


def execute_run(run_id: str) -> None:
    """Run an evaluation job. Meant to be executed in a background thread."""
    run = db.query_one("SELECT * FROM eval_runs WHERE id = ?", (run_id,))
    if run is None:
        return
    claimed = db.execute(
        "UPDATE eval_runs SET status = 'running', error = NULL, done_count = 0"
        " WHERE id = ? AND status = 'pending'",
        (run_id,),
    )
    if not claimed:
        # Already cancelled (or picked up) before the job started.
        return

    dataset = db.query_one("SELECT * FROM eval_datasets WHERE id = ?", (run["dataset_id"],))

    try:
        if dataset is None:
            raise RuntimeError("评测集不存在")

        cases = db.query_all(
            "SELECT * FROM eval_cases WHERE dataset_id = ? ORDER BY created_at, rowid",
            (dataset["id"],),
        )
        if not cases:
            raise RuntimeError("评测集中还没有用例")
        db.execute(
            "UPDATE eval_runs SET total_count = ?, done_count = 0 WHERE id = ?",
            (len(cases), run_id),
        )

        config = db.loads(run["config"], {})
        top_k = int(config.get("top_k", 5))
        mode = str(config.get("mode", "hybrid"))
        eval_depth = max(top_k, int(config.get("eval_depth", 20)))
        use_rerank = bool(config.get("rerank", True))
        compare_rerank = bool(config.get("compare_rerank", False))
        min_score = config.get("min_score")
        relative_cutoff = config.get("relative_cutoff")
        kb_id = dataset["kb_id"]

        index = retrieval.get_index(kb_id)
        if index.size == 0:
            raise RuntimeError("知识库还没有可检索的分块，请先上传文档")

        valid_chunk_ids = {
            row["id"]
            for row in db.query_all(
                "SELECT id FROM chunks WHERE kb_id = ? AND level = 'child' AND excluded = 0",
                (kb_id,),
            )
        }

        rows: list[tuple] = []
        scored: list[dict] = []
        latencies: list[float] = []
        refusals: list[float] = []
        skipped = 0
        chunk_labeled = 0
        doc_labeled = 0
        keyword_labeled = 0
        stale_chunk_refs = 0
        done_count = 0

        def tick() -> None:
            nonlocal done_count
            done_count += 1
            db.execute(
                "UPDATE eval_runs SET done_count = ? WHERE id = ?",
                (done_count, run_id),
            )

        for case in cases:
            if _is_cancelled(run_id):
                logger.info("eval run %s cancelled", run_id)
                _mark_cancelled(run_id)
                return
            references = set(db.loads(case["reference_docs"], []))
            reference_chunks = set(db.loads(case.get("reference_chunks"), []))
            keywords = db.loads(case["keywords"], [])
            expect_no_answer = bool(case.get("expect_no_answer"))
            if reference_chunks:
                stale_chunk_refs += len(reference_chunks - valid_chunk_ids)

            if not expect_no_answer and not references and not reference_chunks and not keywords:
                skipped += 1
                tick()
                continue

            if expect_no_answer:
                hits, _, latency_ms, _ = retrieval.retrieve(
                    kb_id,
                    case["question"],
                    top_k=eval_depth,
                    mode=mode,
                    index=index,
                    use_rerank=use_rerank,
                    min_score=min_score,
                    relative_cutoff=relative_cutoff,
                )
                refusal = 1.0 if not hits else 0.0
                refusals.append(refusal)
                latencies.append(latency_ms)

                serialised_hits = [
                    {
                        "chunk_id": hit["chunk_id"],
                        "doc_id": hit["doc_id"],
                        "doc_name": hit["doc_name"],
                        "page": hit["page"],
                        "ordinal": hit["ordinal"],
                        "tokens": hit.get("tokens", 0),
                        "score": round(hit["score"], 6),
                        "relevant": False,
                        "preview": snippet(hit["text"], 280),
                    }
                    for hit in hits
                ]

                metrics = {"refusal": refusal}
                scored.append(metrics)
                rows.append(
                    (
                        uuid.uuid4().hex,
                        run_id,
                        case["id"],
                        case["question"],
                        json.dumps(metrics),
                        json.dumps(serialised_hits, ensure_ascii=False),
                        latency_ms,
                    )
                )
                tick()
                continue

            chunk_labeled += 1 if reference_chunks else 0
            doc_labeled += 1 if references else 0
            keyword_labeled += 1 if keywords else 0

            hits, _, latency_ms, stats = retrieval.retrieve(
                kb_id,
                case["question"],
                top_k=eval_depth,
                mode=mode,
                index=index,
                use_rerank=use_rerank,
                min_score=min_score,
                relative_cutoff=relative_cutoff,
            )
            flags, gains, gold, lowercase = _relevance(
                hits, references, reference_chunks, keywords
            )
            metrics = _metrics_at(
                hits, flags, gains, references, reference_chunks, lowercase, gold, top_k
            )
            for cutoff in (1, 3, 5, 10, 20):
                metrics[f"recall@{cutoff}"] = _metrics_at(
                    hits, flags, gains, references, reference_chunks, lowercase, gold, cutoff
                )["recall"]
            metrics["candidate_hit"] = (
                1.0
                if any(
                    _candidate_relevant(candidate, references, reference_chunks, lowercase)
                    for candidate in stats.get("candidates", [])
                )
                else 0.0
            )

            if compare_rerank:
                no_hits, _, _, _ = retrieval.retrieve(
                    kb_id,
                    case["question"],
                    top_k=eval_depth,
                    mode=mode,
                    index=index,
                    use_rerank=False,
                    min_score=min_score,
                    relative_cutoff=relative_cutoff,
                )
                no_flags, no_gains, no_gold, no_keywords = _relevance(
                    no_hits, references, reference_chunks, keywords
                )
                metrics["mrr_no_rerank"] = _metrics_at(
                    no_hits,
                    no_flags,
                    no_gains,
                    references,
                    reference_chunks,
                    no_keywords,
                    no_gold,
                    top_k,
                )["mrr"]

            latencies.append(latency_ms)

            serialised_hits = []
            for hit, relevant in zip(hits, flags):
                serialised_hits.append(
                    {
                        "chunk_id": hit["chunk_id"],
                        "doc_id": hit["doc_id"],
                        "doc_name": hit["doc_name"],
                        "page": hit["page"],
                        "ordinal": hit["ordinal"],
                        "tokens": hit.get("tokens", 0),
                        "score": round(hit["score"], 6),
                        "relevant": bool(relevant),
                        "preview": snippet(hit["text"], 280),
                    }
                )

            scored.append(metrics)
            rows.append(
                (
                    uuid.uuid4().hex,
                    run_id,
                    case["id"],
                    case["question"],
                    json.dumps({key: round(value, 6) for key, value in metrics.items()}),
                    json.dumps(serialised_hits, ensure_ascii=False),
                    latency_ms,
                )
            )
            tick()

        if _is_cancelled(run_id):
            logger.info("eval run %s cancelled", run_id)
            _mark_cancelled(run_id)
            return

        retrieval_scored = [item for item in scored if "hit" in item]
        if not retrieval_scored and not refusals:
            raise RuntimeError("所有用例都缺少标注（reference_doc_ids / keywords），无法评测")

        keys = ("hit", "recall", "mrr", "ndcg", "candidate_hit")
        if retrieval_scored:
            aggregate = {
                key: float(np.mean([item[key] for item in retrieval_scored])) for key in keys
            }
            recall_keys = [f"recall@{cutoff}" for cutoff in (1, 3, 5, 10, 20)]
            recall_means = {
                key: round(float(np.mean([item[key] for item in retrieval_scored])), 4)
                for key in recall_keys
            }
            intervals = {
                "hit_rate_ci95": round(_bootstrap_ci([item["hit"] for item in retrieval_scored]), 4),
                "recall_ci95": round(_bootstrap_ci([item["recall"] for item in retrieval_scored]), 4),
                "mrr_ci95": round(_bootstrap_ci([item["mrr"] for item in retrieval_scored]), 4),
                "ndcg_ci95": round(_bootstrap_ci([item["ndcg"] for item in retrieval_scored]), 4),
            }
        else:
            aggregate = {key: 0.0 for key in keys}
            recall_means = {}
            intervals = {}

        metrics_payload = {
            "k": float(top_k),
            "cases": float(len(scored)),
            "retrieval_cases": float(len(retrieval_scored)),
            "no_answer_cases": float(len(refusals)),
            "skipped": float(skipped),
            "chunk_labeled": float(chunk_labeled),
            "doc_labeled": float(doc_labeled),
            "keyword_labeled": float(keyword_labeled),
            "stale_chunk_refs": float(stale_chunk_refs),
            "hit_rate": round(aggregate["hit"], 4),
            "recall": round(aggregate["recall"], 4),
            "mrr": round(aggregate["mrr"], 4),
            "ndcg": round(aggregate["ndcg"], 4),
            "candidate_hit_rate": round(aggregate["candidate_hit"], 4),
            "latency_p50": round(_percentile(latencies, 50), 2),
            "latency_p95": round(_percentile(latencies, 95), 2),
            "eval_depth": float(eval_depth),
            "rerank": 1.0 if use_rerank else 0.0,
            **recall_means,
            **intervals,
        }

        if refusals:
            metrics_payload["no_answer_accuracy"] = round(float(np.mean(refusals)), 4)

        if compare_rerank:
            lifts = [
                item["mrr"] - item["mrr_no_rerank"]
                for item in scored
                if "mrr_no_rerank" in item
            ]
            if lifts:
                metrics_payload["rerank_lift"] = round(float(np.mean(lifts)), 4)

        with db.transaction() as conn:
            finished = conn.execute(
                "UPDATE eval_runs SET status = 'done', metrics = ?, done_count = ?,"
                " total_count = ?, finished_at = ? WHERE id = ? AND status = 'running'",
                (json.dumps(metrics_payload), len(cases), len(cases), db.now(), run_id),
            )
            if finished.rowcount == 0:
                logger.info("eval run %s was cancelled before completion", run_id)
                return
            conn.execute("DELETE FROM eval_results WHERE run_id = ?", (run_id,))
            conn.executemany(
                """
                INSERT INTO eval_results (id, run_id, case_id, question, metrics, hits, latency_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        logger.info("eval run %s finished: %s", run_id, metrics_payload)

    except Exception as exc:  # noqa: BLE001 - reported through the run record
        logger.warning("eval run %s failed: %s", run_id, exc)
        db.execute(
            "UPDATE eval_runs SET status = 'failed', error = ?, finished_at = ?"
            " WHERE id = ? AND status = 'running'",
            (str(exc)[:1000], db.now(), run_id),
        )

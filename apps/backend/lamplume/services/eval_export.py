"""Export evaluation runs and comparisons as JSON, CSV or Markdown."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

RETRIEVAL_METRICS: list[tuple[str, str, str]] = [
    ("hit_rate", "Hit", "pct"),
    ("recall", "Recall", "pct"),
    ("mrr", "MRR", "num"),
    ("ndcg", "nDCG", "num"),
    ("latency_p50", "P50 延迟", "ms"),
    ("latency_p95", "P95 延迟", "ms"),
    ("candidate_hit_rate", "候选召回", "pct"),
    ("rerank_lift", "Rerank 增益", "num"),
    ("no_answer_accuracy", "拒答准确率", "pct"),
    ("recall@1", "Recall@1", "pct"),
    ("recall@3", "Recall@3", "pct"),
    ("recall@5", "Recall@5", "pct"),
    ("recall@10", "Recall@10", "pct"),
    ("recall@20", "Recall@20", "pct"),
    ("cases", "有效用例", "num"),
    ("retrieval_cases", "检索用例", "num"),
    ("no_answer_cases", "无答案用例", "num"),
    ("skipped", "跳过用例", "num"),
    ("stale_chunk_refs", "失效引用", "num"),
]

ANSWER_METRICS: list[tuple[str, str, str]] = [
    ("answer_correctness", "答案正确率", "pct"),
    ("answer_correctness_no_rerank", "答案正确率（无 Rerank）", "pct"),
    ("rerank_lift", "Rerank 增益", "pct"),
    ("faithfulness", "忠实度", "pct"),
    ("faithfulness_no_rerank", "忠实度（无 Rerank）", "pct"),
    ("citation_rate", "引用率", "pct"),
    ("citation_rate_no_rerank", "引用率（无 Rerank）", "pct"),
    ("refusal_accuracy", "拒答准确率", "pct"),
    ("refusal_accuracy_no_rerank", "拒答准确率（无 Rerank）", "pct"),
    ("refused_answerable", "可答案用例误拒", "num"),
    ("latency_p50", "P50 延迟", "ms"),
    ("latency_p95", "P95 延迟", "ms"),
    ("latency_p50_no_rerank", "P50 延迟（无 Rerank）", "ms"),
    ("latency_p95_no_rerank", "P95 延迟（无 Rerank）", "ms"),
    ("cases", "用例数", "num"),
    ("answerable_cases", "可答案用例", "num"),
    ("no_answer_cases", "无答案用例", "num"),
]

RETRIEVAL_COMPARE_METRICS: list[tuple[str, str, str, bool]] = [
    ("hit_rate", "Hit", "pct", False),
    ("recall", "Recall", "pct", False),
    ("mrr", "MRR", "num", False),
    ("ndcg", "nDCG", "num", False),
    ("latency_p95", "P95 延迟", "ms", True),
    ("candidate_hit_rate", "候选召回", "pct", False),
    ("rerank_lift", "Rerank 增益", "num", False),
    ("no_answer_accuracy", "拒答准确率", "pct", False),
]

ANSWER_COMPARE_METRICS: list[tuple[str, str, str, bool]] = [
    ("answer_correctness", "答案正确率", "pct", False),
    ("answer_correctness_no_rerank", "答案正确率（无 Rerank）", "pct", False),
    ("rerank_lift", "Rerank 增益", "pct", False),
    ("faithfulness", "忠实度", "pct", False),
    ("faithfulness_no_rerank", "忠实度（无 Rerank）", "pct", False),
    ("citation_rate", "引用率", "pct", False),
    ("citation_rate_no_rerank", "引用率（无 Rerank）", "pct", False),
    ("refusal_accuracy", "拒答准确率", "pct", False),
    ("refusal_accuracy_no_rerank", "拒答准确率（无 Rerank）", "pct", False),
    ("refused_answerable", "可答案用例误拒", "num", True),
    ("latency_p95", "P95 延迟", "ms", True),
    ("latency_p95_no_rerank", "P95 延迟（无 Rerank）", "ms", True),
]


def _fmt_metric(value: Any, kind: str) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    if kind == "pct":
        return f"{value * 100:.1f}%"
    if kind == "ms":
        return f"{value:.0f} ms"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _fmt_delta(value: Any, kind: str) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    epsilon = 0.5 if kind == "ms" else 0.0005
    if abs(value) < epsilon:
        if kind == "pct":
            return "0.0pp"
        if kind == "ms":
            return "0 ms"
        return "0.000"
    sign = "+" if value > 0 else "−"
    if kind == "pct":
        return f"{sign}{abs(value) * 100:.1f}pp"
    if kind == "ms":
        return f"{sign}{abs(value):.0f} ms"
    return f"{sign}{abs(value):.3f}"


def _md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _csv_text(rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([_csv_value(value) for value in row])
    return buffer.getvalue()


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _single_line(value: Any) -> str:
    return " ".join(str(value).splitlines())


def _meta_lines(payload: dict[str, Any], dataset_name: str) -> list[str]:
    config = payload.get("config") or {}
    config_bits = [f"mode={config.get('mode', 'hybrid')}", f"top_k={config.get('top_k', 5)}"]
    if "rerank" in config:
        config_bits.append(f"rerank={'开' if config.get('rerank') else '关'}")
    if config.get("compare_rerank"):
        config_bits.append("compare_rerank=开")
    if config.get("limit") is not None:
        config_bits.append(f"limit={config.get('limit')}")
    tags = payload.get("tags") or []
    note = _single_line(payload.get("note") or "")
    lines = [
        f"- 评测集：{dataset_name or payload.get('dataset_id', '')}",
        f"- 运行 ID：{payload.get('id', '')}",
        f"- 状态：{payload.get('status', '')}",
        f"- 创建时间：{payload.get('created_at', '')}",
        f"- 完成时间：{payload.get('finished_at') or '—'}",
        f"- 配置：{' · '.join(config_bits)}",
    ]
    if tags:
        lines.append(f"- 标签：{', '.join(_single_line(tag) for tag in tags)}")
    if note:
        lines.append(f"- 备注：{note}")
    error = payload.get("error")
    if error:
        lines.append(f"- 错误：{_single_line(error)}")
    return lines


def _metric_rows(metrics: dict[str, Any], defs: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for key, label, kind in defs:
        if key in metrics and metrics[key] is not None:
            rows.append((key, label, _fmt_metric(metrics[key], kind)))
            seen.add(key)
    for key, value in metrics.items():
        if key not in seen and isinstance(value, (int, float)):
            rows.append((key, key, _fmt_metric(value, "num")))
    return rows


def _hit_summary(hits: list[dict[str, Any]], limit: int = 8) -> str:
    parts: list[str] = []
    for index, hit in enumerate(hits[:limit], start=1):
        mark = "相关" if hit.get("relevant") else "不相关"
        preview = " ".join(str(hit.get("preview") or "").split())[:120]
        score = hit.get("score")
        score_text = f"{score:.4f}" if isinstance(score, (int, float)) else ""
        parts.append(
            f"#{index} {hit.get('doc_name', '')} p{hit.get('page') or '-'} "
            f"chunk#{hit.get('ordinal', '')} [{mark}] {score_text} {preview}"
        )
    return " ; ".join(parts)


# --------------------------------------------------------------------------- #
# retrieval runs
# --------------------------------------------------------------------------- #
def _retrieval_result_rows(results: list[dict[str, Any]], scope: str, payload: dict[str, Any], dataset_name: str) -> list[list[Any]]:
    result_columns = [
        "case_id",
        "question",
        "hit",
        "recall",
        "mrr",
        "ndcg",
        "candidate_hit",
        "recall@1",
        "recall@3",
        "recall@5",
        "recall@10",
        "recall@20",
        "latency_ms",
        "hits",
    ]
    rows: list[list[Any]] = []
    meta_columns: list[str] = []
    meta_values: list[Any] = []
    if scope == "report":
        config = payload.get("config") or {}
        meta_columns = [
            "run_id",
            "dataset",
            "status",
            "created_at",
            "finished_at",
            "mode",
            "top_k",
            "rerank",
            "tags",
            "note",
        ]
        meta_values = [
            payload.get("id", ""),
            dataset_name,
            payload.get("status", ""),
            payload.get("created_at", ""),
            payload.get("finished_at") or "",
            config.get("mode", "hybrid"),
            config.get("top_k", 5),
            config.get("rerank", True),
            ", ".join(str(tag) for tag in payload.get("tags") or []),
            payload.get("note") or "",
        ]
    rows.append([*meta_columns, *result_columns])
    if not results and scope == "report":
        rows.append([*meta_values, *["" for _ in result_columns]])
        return rows
    for item in results:
        metrics = item.get("metrics") or {}
        row: list[Any] = [
            *(meta_values if scope == "report" else []),
            item.get("case_id", ""),
            item.get("question", ""),
        ]
        for key in result_columns[2:-1]:
            if key == "latency_ms":
                row.append(item.get("latency_ms", ""))
            else:
                row.append(metrics.get(key, ""))
        row.append(_hit_summary(item.get("hits") or []))
        rows.append(row)
    return rows


def format_retrieval_export(
    payload: dict[str, Any],
    dataset_name: str,
    fmt: str,
    scope: str = "report",
) -> str:
    fmt = "md" if fmt == "markdown" else fmt
    results = payload.get("results") or []
    metrics = payload.get("metrics") or {}

    if fmt == "json":
        if scope == "results":
            return _json_text(
                {
                    "kind": "retrieval-results",
                    "run_id": payload.get("id", ""),
                    "dataset": dataset_name,
                    "results": results,
                }
            )
        return _json_text({**payload, "kind": "retrieval-report", "dataset": dataset_name})

    if fmt == "csv":
        rows = _retrieval_result_rows(results, scope, payload, dataset_name)
        return _csv_text(rows)

    title_suffix = f" · {dataset_name}" if dataset_name else ""
    lines: list[str] = []
    if scope == "report":
        lines.extend([f"# 检索评测报告{title_suffix}", ""])
        lines.extend(_meta_lines(payload, dataset_name))
        lines.extend(["", "## 汇总指标", "", "| 指标 | 值 |", "|---|---|"])
        for _, label, value in _metric_rows(metrics, RETRIEVAL_METRICS):
            lines.append(f"| {_md_cell(label)} | {_md_cell(value)} |")
        lines.extend(["", "## 逐条结果", ""])
    else:
        lines.extend([f"# 检索逐条结果{title_suffix}", ""])
    lines.extend(
        [
            "| # | 问题 | Hit | Recall | MRR | nDCG | 延迟 (ms) | Top 命中 |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for index, item in enumerate(results, start=1):
        item_metrics = item.get("metrics") or {}
        lines.append(
            "| "
            + " | ".join(
                [
                    str(index),
                    _md_cell(item.get("question", "")),
                    _md_cell(_fmt_metric(item_metrics.get("hit"), "num")),
                    _md_cell(_fmt_metric(item_metrics.get("recall"), "pct")),
                    _md_cell(_fmt_metric(item_metrics.get("mrr"), "num")),
                    _md_cell(_fmt_metric(item_metrics.get("ndcg"), "num")),
                    _md_cell(f"{round(float(item.get('latency_ms') or 0), 1)}"),
                    _md_cell(_hit_summary(item.get("hits") or [], limit=4)),
                ]
            )
            + " |"
        )
    if not results:
        lines.append("| — | 没有逐条结果 | — | — | — | — | — | — |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# answer runs
# --------------------------------------------------------------------------- #
def _answer_result_rows(results: list[dict[str, Any]], refusals: list[dict[str, Any]], scope: str, payload: dict[str, Any], dataset_name: str) -> list[list[Any]]:
    result_columns = [
        "type",
        "case_id",
        "question",
        "correct",
        "faithful",
        "cited",
        "refused",
        "refusal_correct",
        "latency_ms",
        "expected",
        "answer",
        "citations",
        "reason",
    ]
    rows: list[list[Any]] = []
    meta_columns: list[str] = []
    meta_values: list[Any] = []
    if scope == "report":
        config = payload.get("config") or {}
        meta_columns = [
            "run_id",
            "dataset",
            "status",
            "created_at",
            "finished_at",
            "mode",
            "top_k",
            "rerank",
            "compare_rerank",
            "tags",
            "note",
        ]
        meta_values = [
            payload.get("id", ""),
            dataset_name,
            payload.get("status", ""),
            payload.get("created_at", ""),
            payload.get("finished_at") or "",
            config.get("mode", "hybrid"),
            config.get("top_k", 5),
            config.get("rerank", True),
            config.get("compare_rerank", False),
            ", ".join(str(tag) for tag in payload.get("tags") or []),
            payload.get("note") or "",
        ]
    rows.append([*meta_columns, *result_columns])
    for item in results:
        citations = " ".join(f"[{value}]" for value in item.get("citations") or [])
        rows.append(
            [
                *(meta_values if scope == "report" else []),
                "answer",
                item.get("case_id", ""),
                item.get("question", ""),
                item.get("correct", ""),
                item.get("faithful", ""),
                item.get("cited", ""),
                item.get("refused", ""),
                "",
                item.get("latency_ms", ""),
                item.get("expected", ""),
                item.get("answer", ""),
                citations,
                item.get("reason", ""),
            ]
        )
    for item in refusals:
        rows.append(
            [
                *(meta_values if scope == "report" else []),
                "refusal",
                item.get("case_id", ""),
                item.get("question", ""),
                "",
                "",
                "",
                item.get("refused", ""),
                item.get("refusal_correct", ""),
                item.get("latency_ms", ""),
                "",
                item.get("answer", ""),
                "",
                "",
            ]
        )
    if not results and not refusals and scope == "report":
        rows.append([*meta_values, *["" for _ in result_columns]])
    return rows


def format_answer_export(
    payload: dict[str, Any],
    dataset_name: str,
    fmt: str,
    scope: str = "report",
) -> str:
    fmt = "md" if fmt == "markdown" else fmt
    results = payload.get("results") or []
    refusals = payload.get("refusals") or []
    metrics = payload.get("metrics") or {}

    if fmt == "json":
        if scope == "results":
            return _json_text(
                {
                    "kind": "answer-results",
                    "run_id": payload.get("id", ""),
                    "dataset": dataset_name,
                    "results": results,
                    "refusals": refusals,
                }
            )
        return _json_text({**payload, "kind": "answer-report", "dataset": dataset_name})

    if fmt == "csv":
        return _csv_text(_answer_result_rows(results, refusals, scope, payload, dataset_name))

    title_suffix = f" · {dataset_name}" if dataset_name else ""
    lines: list[str] = []
    if scope == "report":
        lines.extend([f"# 答案评测报告{title_suffix}", ""])
        lines.extend(_meta_lines(payload, dataset_name))
        lines.extend(["", "## 汇总指标", "", "| 指标 | 值 |", "|---|---|"])
        for _, label, value in _metric_rows(metrics, ANSWER_METRICS):
            lines.append(f"| {_md_cell(label)} | {_md_cell(value)} |")
        lines.extend(["", "## 逐条答案结果", ""])
    else:
        lines.extend([f"# 答案逐条结果{title_suffix}", ""])
    lines.extend(
        [
            "| # | 问题 | 正确 | 忠实 | 引用 | 拒答 | 延迟 (ms) | 理由 | 模型回答 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for index, item in enumerate(results, start=1):
        lines.append(
            "| "
            + " | ".join(
                [
                    str(index),
                    _md_cell(item.get("question", "")),
                    "✓" if int(item.get("correct") or 0) >= 1 else "✗",
                    "✓" if int(item.get("faithful") or 0) >= 1 else "✗",
                    "✓" if int(item.get("cited") or 0) >= 1 else "✗",
                    "是" if item.get("refused") else "否",
                    _md_cell(round(float(item.get("latency_ms") or 0), 1)),
                    _md_cell(item.get("reason", "")),
                    _md_cell(item.get("answer", "")),
                ]
            )
            + " |"
        )
    if not results:
        lines.append("| — | 没有可答案用例 | — | — | — | — | — | — | — |")
    lines.extend(["", "## 无答案用例", "", "| # | 问题 | 拒答正确 | 已拒答 | 延迟 (ms) | 回答 |", "|---|---|---|---|---|---|"])
    for index, item in enumerate(refusals, start=1):
        lines.append(
            "| "
            + " | ".join(
                [
                    str(index),
                    _md_cell(item.get("question", "")),
                    "✓" if int(item.get("refusal_correct") or 0) >= 1 else "✗",
                    "是" if item.get("refused") else "否",
                    _md_cell(round(float(item.get("latency_ms") or 0), 1)),
                    _md_cell(item.get("answer", "")),
                ]
            )
            + " |"
        )
    if not refusals:
        lines.append("| — | 没有无答案用例 | — | — | — | — |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# comparisons
# --------------------------------------------------------------------------- #
def _compare_metric_rows(
    defs: list[tuple[str, str, str, bool]],
    a_metrics: dict[str, Any],
    b_metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key, label, kind, lower_better in defs:
        a_value = a_metrics.get(key)
        b_value = b_metrics.get(key)
        if not isinstance(a_value, (int, float)) and not isinstance(b_value, (int, float)):
            continue
        delta = (
            float(b_value) - float(a_value)
            if isinstance(a_value, (int, float)) and isinstance(b_value, (int, float))
            else None
        )
        rows.append(
            {
                "key": key,
                "label": label,
                "kind": kind,
                "lower_better": lower_better,
                "a": a_value,
                "b": b_value,
                "delta": delta,
            }
        )
    return rows


def _retrieval_compare_cases(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    map_a = {item.get("case_id"): item for item in a.get("results") or []}
    map_b = {item.get("case_id"): item for item in b.get("results") or []}
    case_ids = list(dict.fromkeys([*map_a.keys(), *map_b.keys()]))
    entries: list[dict[str, Any]] = []
    for case_id in case_ids:
        ra = map_a.get(case_id)
        rb = map_b.get(case_id)
        metrics_a = (ra or {}).get("metrics") or {}
        metrics_b = (rb or {}).get("metrics") or {}
        relevant_a = sorted(
            hit.get("chunk_id", "")
            for hit in (ra or {}).get("hits") or []
            if hit.get("relevant")
        )
        relevant_b = sorted(
            hit.get("chunk_id", "")
            for hit in (rb or {}).get("hits") or []
            if hit.get("relevant")
        )
        hit_a = metrics_a.get("hit") if ra else None
        hit_b = metrics_b.get("hit") if rb else None
        mrr_a = metrics_a.get("mrr") if ra else None
        mrr_b = metrics_b.get("mrr") if rb else None
        ndcg_a = metrics_a.get("ndcg") if ra else None
        ndcg_b = metrics_b.get("ndcg") if rb else None
        changed = (
            ra is None
            or rb is None
            or hit_a != hit_b
            or abs(float(mrr_a or 0) - float(mrr_b or 0)) > 0.0005
            or abs(float(ndcg_a or 0) - float(ndcg_b or 0)) > 0.0005
            or relevant_a != relevant_b
        )
        entries.append(
            {
                "case_id": case_id,
                "question": (ra or rb or {}).get("question", ""),
                "changed": changed,
                "a": {
                    "hit": hit_a,
                    "recall": metrics_a.get("recall") if ra else None,
                    "mrr": mrr_a,
                    "ndcg": ndcg_a,
                    "latency_ms": (ra or {}).get("latency_ms"),
                    "relevant_chunks": relevant_a,
                },
                "b": {
                    "hit": hit_b,
                    "recall": metrics_b.get("recall") if rb else None,
                    "mrr": mrr_b,
                    "ndcg": ndcg_b,
                    "latency_ms": (rb or {}).get("latency_ms"),
                    "relevant_chunks": relevant_b,
                },
            }
        )
    return entries


def _answer_case_key(item: dict[str, Any]) -> str:
    case_id = str(item.get("case_id") or "").strip()
    return f"case:{case_id}" if case_id else f"question:{item.get('question', '')}"


def _answer_case_map(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for item in run.get("results") or []:
        mapping[_answer_case_key(item)] = {
            "kind": "answer",
            "question": item.get("question", ""),
            "correct": item.get("correct"),
            "faithful": item.get("faithful"),
            "cited": item.get("cited"),
            "refused": item.get("refused"),
            "latency_ms": item.get("latency_ms"),
        }
    for item in run.get("refusals") or []:
        mapping[_answer_case_key(item)] = {
            "kind": "refusal",
            "question": item.get("question", ""),
            "refused": item.get("refused"),
            "refusal_correct": item.get("refusal_correct"),
            "latency_ms": item.get("latency_ms"),
        }
    return mapping


def _answer_compare_cases(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    map_a = _answer_case_map(a)
    map_b = _answer_case_map(b)
    keys = list(dict.fromkeys([*map_a.keys(), *map_b.keys()]))
    entries: list[dict[str, Any]] = []
    for key in keys:
        case_a = map_a.get(key)
        case_b = map_b.get(key)
        changed = (
            case_a is None
            or case_b is None
            or case_a.get("correct") != case_b.get("correct")
            or case_a.get("faithful") != case_b.get("faithful")
            or case_a.get("cited") != case_b.get("cited")
            or case_a.get("refusal_correct") != case_b.get("refusal_correct")
            or case_a.get("refused") != case_b.get("refused")
        )
        entries.append(
            {
                "key": key,
                "question": (case_a or case_b or {}).get("question", ""),
                "changed": changed,
                "a": case_a,
                "b": case_b,
            }
        )
    return entries


def _answer_case_summary(case: dict[str, Any] | None) -> str:
    if not case:
        return "缺失"
    if case.get("kind") == "refusal":
        return "拒答{} · {}".format(
            "正确" if int(case.get("refusal_correct") or 0) >= 1 else "错误",
            "已拒答" if case.get("refused") else "误答",
        )
    return "{} · 忠实 {} · 引用 {} · 拒答 {}".format(
        "正确" if int(case.get("correct") or 0) >= 1 else "不正确",
        int(case.get("faithful") or 0),
        int(case.get("cited") or 0),
        "是" if case.get("refused") else "否",
    )


def format_compare_export(
    kind: str,
    a: dict[str, Any],
    b: dict[str, Any],
    a_dataset: str,
    b_dataset: str,
    fmt: str,
) -> str:
    fmt = "md" if fmt == "markdown" else fmt
    if kind == "answer":
        defs = ANSWER_COMPARE_METRICS
        cases = _answer_compare_cases(a, b)
    else:
        defs = RETRIEVAL_COMPARE_METRICS
        cases = _retrieval_compare_cases(a, b)
    metric_rows = _compare_metric_rows(defs, a.get("metrics") or {}, b.get("metrics") or {})

    if fmt == "json":
        return _json_text(
            {
                "kind": f"{kind}-compare",
                "a": {**a, "dataset": a_dataset},
                "b": {**b, "dataset": b_dataset},
                "metric_deltas": metric_rows,
                "cases": cases,
            }
        )

    if fmt == "csv":
        if kind == "answer":
            rows: list[list[Any]] = [
                [
                    "key",
                    "question",
                    "changed",
                    "a_correct",
                    "a_faithful",
                    "a_cited",
                    "a_refused",
                    "a_refusal_correct",
                    "a_latency_ms",
                    "b_correct",
                    "b_faithful",
                    "b_cited",
                    "b_refused",
                    "b_refusal_correct",
                    "b_latency_ms",
                ]
            ]
            for entry in cases:
                ca = entry.get("a") or {}
                cb = entry.get("b") or {}
                rows.append(
                    [
                        entry["key"],
                        entry["question"],
                        entry["changed"],
                        ca.get("correct", ""),
                        ca.get("faithful", ""),
                        ca.get("cited", ""),
                        ca.get("refused", ""),
                        ca.get("refusal_correct", ""),
                        ca.get("latency_ms", ""),
                        cb.get("correct", ""),
                        cb.get("faithful", ""),
                        cb.get("cited", ""),
                        cb.get("refused", ""),
                        cb.get("refusal_correct", ""),
                        cb.get("latency_ms", ""),
                    ]
                )
            return _csv_text(rows)
        rows = [
            [
                "case_id",
                "question",
                "changed",
                "a_hit",
                "a_recall",
                "a_mrr",
                "a_ndcg",
                "a_latency_ms",
                "a_relevant_chunks",
                "b_hit",
                "b_recall",
                "b_mrr",
                "b_ndcg",
                "b_latency_ms",
                "b_relevant_chunks",
            ]
        ]
        for entry in cases:
            ca = entry.get("a") or {}
            cb = entry.get("b") or {}
            rows.append(
                [
                    entry["case_id"],
                    entry["question"],
                    entry["changed"],
                    ca.get("hit", ""),
                    ca.get("recall", ""),
                    ca.get("mrr", ""),
                    ca.get("ndcg", ""),
                    ca.get("latency_ms", ""),
                    " ".join(ca.get("relevant_chunks") or []),
                    cb.get("hit", ""),
                    cb.get("recall", ""),
                    cb.get("mrr", ""),
                    cb.get("ndcg", ""),
                    cb.get("latency_ms", ""),
                    " ".join(cb.get("relevant_chunks") or []),
                ]
            )
        return _csv_text(rows)

    title = "答案评测对比报告" if kind == "answer" else "检索评测对比报告"
    lines = [
        f"# {title}",
        "",
        f"- 运行 A：{a.get('id', '')} · {a_dataset} · {a.get('created_at', '')}",
        f"- 运行 B：{b.get('id', '')} · {b_dataset} · {b.get('created_at', '')}",
        "",
        "## 指标对比",
        "",
        "| 指标 | 运行 A | 运行 B | Δ（B − A） |",
        "|---|---|---|---|",
    ]
    for row in metric_rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    _md_cell(row["label"]),
                    _md_cell(_fmt_metric(row["a"], row["kind"])),
                    _md_cell(_fmt_metric(row["b"], row["kind"])),
                    _md_cell(_fmt_delta(row["delta"], row["kind"])),
                ]
            )
            + " |"
        )
    lines.extend(["", "## 逐条差异", ""])
    if kind == "answer":
        lines.extend(["| # | 问题 | 变化 | 运行 A | 运行 B |", "|---|---|---|---|---|"])
        for index, entry in enumerate(cases, start=1):
            lines.append(
                "| "
                + " | ".join(
                    [
                        str(index),
                        _md_cell(entry["question"]),
                        "是" if entry["changed"] else "否",
                        _md_cell(_answer_case_summary(entry.get("a"))),
                        _md_cell(_answer_case_summary(entry.get("b"))),
                    ]
                )
                + " |"
            )
        if not cases:
            lines.append("| — | 两次运行都没有逐条结果 | — | — | — |")
    else:
        lines.extend(
            [
                "| # | 问题 | 变化 | A Hit | B Hit | A MRR | B MRR | A nDCG | B nDCG | A 延迟 (ms) | B 延迟 (ms) |",
                "|---|---|---|---|---|---|---|---|---|---|---|",
            ]
        )
        for index, entry in enumerate(cases, start=1):
            ca = entry.get("a") or {}
            cb = entry.get("b") or {}
            lines.append(
                "| "
                + " | ".join(
                    [
                        str(index),
                        _md_cell(entry["question"]),
                        "是" if entry["changed"] else "否",
                        _md_cell(_fmt_metric(ca.get("hit"), "num")),
                        _md_cell(_fmt_metric(cb.get("hit"), "num")),
                        _md_cell(_fmt_metric(ca.get("mrr"), "num")),
                        _md_cell(_fmt_metric(cb.get("mrr"), "num")),
                        _md_cell(_fmt_metric(ca.get("ndcg"), "num")),
                        _md_cell(_fmt_metric(cb.get("ndcg"), "num")),
                        _md_cell(round(float(ca["latency_ms"]), 1) if ca.get("latency_ms") is not None else None),
                        _md_cell(round(float(cb["latency_ms"]), 1) if cb.get("latency_ms") is not None else None),
                    ]
                )
                + " |"
            )
        if not cases:
            lines.append("| — | 两次运行都没有逐条结果 | — | — | — | — | — | — | — | — | — |")
    return "\n".join(lines) + "\n"

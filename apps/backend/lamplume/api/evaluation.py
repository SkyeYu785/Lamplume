"""Evaluation datasets, cases and runs."""

from __future__ import annotations

import json
import uuid
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import Response

from .. import db
from ..config import get_settings
from ..models import (
    AnswerRunCreate,
    AnswerRunOut,
    CaseCreate,
    CaseOut,
    CaseUpdate,
    DatasetCreate,
    DatasetOut,
    RunCreate,
    RunOut,
    RunUpdate,
)
from ..services import answer_eval, eval_export, evaluation
from .serializers import case_payload, dataset_payload, get_kb_or_404

router = APIRouter(prefix="/eval", tags=["evaluation"])

_DATASET_SQL = """
SELECT ds.*, (SELECT COUNT(*) FROM eval_cases c WHERE c.dataset_id = ds.id) AS case_count
FROM eval_datasets ds
"""

_RUN_SQL = """
SELECT r.*, (SELECT COUNT(*) FROM eval_results er WHERE er.run_id = r.id) AS case_count
FROM eval_runs r
"""


def _get_dataset(dataset_id: str) -> dict:
    row = db.query_one(_DATASET_SQL + " WHERE ds.id = ?", (dataset_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="评测集不存在")
    return row


def _progress(done_count: int, total_count: int) -> float:
    if total_count <= 0:
        return 0.0
    return round(min(max(done_count / total_count, 0.0), 1.0), 4)


def _run_payload(row: dict, include_results: bool = False) -> dict:
    total_count = int(row.get("total_count") or 0)
    done_count = int(row.get("done_count") or 0)
    payload = {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "kb_id": row["kb_id"],
        "status": row["status"],
        "config": db.loads(row["config"], {}),
        "metrics": db.loads(row["metrics"], {}),
        "tags": db.loads(row.get("tags"), []),
        "note": row.get("note") or "",
        "error": row.get("error"),
        "created_at": row["created_at"],
        "finished_at": row.get("finished_at"),
        "case_count": row.get("case_count", 0),
        "total_count": total_count,
        "done_count": done_count,
        "progress": _progress(done_count, total_count),
        "results": None,
    }
    if include_results:
        results = db.query_all(
            "SELECT * FROM eval_results WHERE run_id = ? ORDER BY rowid", (row["id"],)
        )
        payload["results"] = [
            {
                "case_id": item["case_id"],
                "question": item["question"],
                "metrics": db.loads(item["metrics"], {}),
                "latency_ms": round(item["latency_ms"], 2),
                "hits": db.loads(item["hits"], []),
            }
            for item in results
        ]
    return payload


def _answer_run_payload(row: dict, include_results: bool = False) -> dict:
    total_count = int(row.get("total_count") or 0)
    done_count = int(row.get("done_count") or 0)
    payload = {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "kb_id": row["kb_id"],
        "status": row["status"],
        "config": db.loads(row["config"], {}),
        "metrics": db.loads(row["metrics"], {}),
        "tags": db.loads(row.get("tags"), []),
        "note": row.get("note") or "",
        "error": row.get("error"),
        "created_at": row["created_at"],
        "finished_at": row.get("finished_at"),
        "case_count": row.get("case_count", 0),
        "total_count": total_count,
        "done_count": done_count,
        "progress": _progress(done_count, total_count),
        "results": None,
        "refusals": None,
    }
    if include_results:
        payload["results"] = db.loads(row.get("results"), [])
        payload["refusals"] = db.loads(row.get("refusals"), [])
    return payload


# --------------------------------------------------------------------------- #
# datasets
# --------------------------------------------------------------------------- #
@router.get("/datasets", response_model=list[DatasetOut])
def list_datasets(kb_id: str | None = Query(default=None)) -> list[dict]:
    if kb_id:
        rows = db.query_all(_DATASET_SQL + " WHERE ds.kb_id = ? ORDER BY ds.created_at DESC", (kb_id,))
    else:
        rows = db.query_all(_DATASET_SQL + " ORDER BY ds.created_at DESC")
    return [dataset_payload(row) for row in rows]


@router.post("/datasets", response_model=DatasetOut, status_code=201)
def create_dataset(payload: DatasetCreate) -> dict:
    get_kb_or_404(payload.kb_id)
    dataset_id = uuid.uuid4().hex
    timestamp = db.now()
    db.execute(
        "INSERT INTO eval_datasets (id, kb_id, name, description, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (dataset_id, payload.kb_id, payload.name.strip(), payload.description.strip(), timestamp, timestamp),
    )
    return dataset_payload(_get_dataset(dataset_id))


@router.delete("/datasets/{dataset_id}", status_code=204)
def delete_dataset(dataset_id: str) -> None:
    row = _get_dataset(dataset_id)
    if row.get("document_id"):
        db.execute(
            "UPDATE documents SET eval_status = '', eval_error = NULL WHERE id = ?",
            (row["document_id"],),
        )
    db.execute("DELETE FROM eval_datasets WHERE id = ?", (dataset_id,))


# --------------------------------------------------------------------------- #
# cases
# --------------------------------------------------------------------------- #
@router.get("/datasets/{dataset_id}/cases", response_model=list[CaseOut])
def list_cases(dataset_id: str) -> list[dict]:
    _get_dataset(dataset_id)
    rows = db.query_all(
        "SELECT * FROM eval_cases WHERE dataset_id = ? ORDER BY created_at, rowid", (dataset_id,)
    )
    return [case_payload(row) for row in rows]


def _clean_keywords(values: list[str]) -> list[str]:
    return list(dict.fromkeys(k.strip() for k in values if k.strip()))


def _validate_case_labels(
    dataset: dict,
    *,
    reference_doc_ids: list[str],
    reference_chunk_ids: list[str],
    keywords: list[str],
    expect_no_answer: bool,
) -> tuple[list[str], list[str], list[str]]:
    cleaned_keywords = _clean_keywords(keywords)
    if (
        not expect_no_answer
        and not reference_doc_ids
        and not reference_chunk_ids
        and not cleaned_keywords
    ):
        raise HTTPException(status_code=400, detail="请至少提供参考文档、参考分块或关键词标注")

    valid_docs = {
        row["id"] for row in db.query_all("SELECT id FROM documents WHERE kb_id = ?", (dataset["kb_id"],))
    }
    unknown_docs = [doc_id for doc_id in reference_doc_ids if doc_id not in valid_docs]
    if unknown_docs:
        raise HTTPException(status_code=400, detail="参考文档不属于该知识库")

    valid_chunks = {
        row["id"]
        for row in db.query_all(
            "SELECT id FROM chunks WHERE kb_id = ? AND level = 'child'", (dataset["kb_id"],)
        )
    }
    unknown_chunks = [chunk_id for chunk_id in reference_chunk_ids if chunk_id not in valid_chunks]
    if unknown_chunks:
        raise HTTPException(status_code=400, detail="参考分块不属于该知识库")

    return (
        sorted(set(reference_doc_ids)),
        sorted(set(reference_chunk_ids)),
        cleaned_keywords,
    )


@router.post("/datasets/{dataset_id}/cases", response_model=CaseOut, status_code=201)
def create_case(dataset_id: str, payload: CaseCreate) -> dict:
    dataset = _get_dataset(dataset_id)
    doc_ids, chunk_ids, keywords = _validate_case_labels(
        dataset,
        reference_doc_ids=payload.reference_doc_ids,
        reference_chunk_ids=payload.reference_chunk_ids,
        keywords=payload.keywords,
        expect_no_answer=payload.expect_no_answer,
    )

    case_id = uuid.uuid4().hex
    db.execute(
        "INSERT INTO eval_cases"
        " (id, dataset_id, question, reference_docs, reference_chunks, keywords,"
        "  expect_no_answer, expected_answer, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            case_id,
            dataset_id,
            payload.question.strip(),
            json.dumps(doc_ids),
            json.dumps(chunk_ids),
            json.dumps(keywords, ensure_ascii=False),
            1 if payload.expect_no_answer else 0,
            payload.expected_answer.strip(),
            db.now(),
        ),
    )
    db.execute("UPDATE eval_datasets SET updated_at = ? WHERE id = ?", (db.now(), dataset_id))
    row = db.query_one("SELECT * FROM eval_cases WHERE id = ?", (case_id,))
    return case_payload(row)


@router.patch("/cases/{case_id}", response_model=CaseOut)
def update_case(case_id: str, payload: CaseUpdate) -> dict:
    row = db.query_one("SELECT * FROM eval_cases WHERE id = ?", (case_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="用例不存在")
    dataset = _get_dataset(row["dataset_id"])

    question = row["question"] if payload.question is None else payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    reference_doc_ids = (
        db.loads(row["reference_docs"], [])
        if payload.reference_doc_ids is None
        else payload.reference_doc_ids
    )
    reference_chunk_ids = (
        db.loads(row.get("reference_chunks"), [])
        if payload.reference_chunk_ids is None
        else payload.reference_chunk_ids
    )
    raw_keywords = (
        db.loads(row["keywords"], []) if payload.keywords is None else payload.keywords
    )
    expect_no_answer = (
        bool(row.get("expect_no_answer"))
        if payload.expect_no_answer is None
        else payload.expect_no_answer
    )
    expected_answer = (
        row.get("expected_answer") or ""
        if payload.expected_answer is None
        else payload.expected_answer.strip()
    )
    doc_ids, chunk_ids, keywords = _validate_case_labels(
        dataset,
        reference_doc_ids=reference_doc_ids,
        reference_chunk_ids=reference_chunk_ids,
        keywords=raw_keywords,
        expect_no_answer=expect_no_answer,
    )

    db.execute(
        "UPDATE eval_cases SET question = ?, reference_docs = ?, reference_chunks = ?,"
        " keywords = ?, expect_no_answer = ?, expected_answer = ? WHERE id = ?",
        (
            question,
            json.dumps(doc_ids),
            json.dumps(chunk_ids),
            json.dumps(keywords, ensure_ascii=False),
            1 if expect_no_answer else 0,
            expected_answer,
            case_id,
        ),
    )
    db.execute("UPDATE eval_datasets SET updated_at = ? WHERE id = ?", (db.now(), row["dataset_id"]))
    updated = db.query_one("SELECT * FROM eval_cases WHERE id = ?", (case_id,))
    return case_payload(updated)


@router.delete("/cases/{case_id}", status_code=204)
def delete_case(case_id: str) -> None:
    row = db.query_one("SELECT dataset_id FROM eval_cases WHERE id = ?", (case_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="用例不存在")
    db.execute("DELETE FROM eval_cases WHERE id = ?", (case_id,))
    db.execute("UPDATE eval_datasets SET updated_at = ? WHERE id = ?", (db.now(), row["dataset_id"]))


# --------------------------------------------------------------------------- #
# runs
# --------------------------------------------------------------------------- #
@router.post("/datasets/{dataset_id}/runs", response_model=RunOut, status_code=202)
def create_run(dataset_id: str, payload: RunCreate, background: BackgroundTasks) -> dict:
    dataset = _get_dataset(dataset_id)
    run_id = uuid.uuid4().hex
    count_row = db.query_one(
        "SELECT COUNT(*) AS n FROM eval_cases WHERE dataset_id = ?", (dataset_id,)
    )
    total_count = int(count_row["n"]) if count_row else 0
    db.execute(
        "INSERT INTO eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, total_count, done_count, created_at)"
        " VALUES (?, ?, ?, 'pending', ?, '{}', ?, 0, ?)",
        (
            run_id,
            dataset_id,
            dataset["kb_id"],
            json.dumps(
                {
                    "top_k": payload.top_k,
                    "mode": payload.mode,
                    "rerank": payload.rerank,
                    "compare_rerank": payload.compare_rerank,
                    "eval_depth": payload.eval_depth,
                    "min_score": payload.min_score,
                    "relative_cutoff": payload.relative_cutoff,
                }
            ),
            total_count,
            db.now(),
        ),
    )
    background.add_task(evaluation.execute_run, run_id)
    return _run_payload(db.query_one(_RUN_SQL + " WHERE r.id = ?", (run_id,)))


@router.get("/runs", response_model=list[RunOut])
def list_runs(dataset_id: str | None = Query(default=None)) -> list[dict]:
    if dataset_id:
        rows = db.query_all(
            _RUN_SQL + " WHERE r.dataset_id = ? ORDER BY r.created_at DESC, r.rowid DESC", (dataset_id,)
        )
    else:
        rows = db.query_all(_RUN_SQL + " ORDER BY r.created_at DESC, r.rowid DESC")
    return [_run_payload(row) for row in rows]


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str) -> dict:
    row = db.query_one(_RUN_SQL + " WHERE r.id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="评测记录不存在")
    return _run_payload(row, include_results=True)


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str) -> dict:
    changed = db.execute(
        "UPDATE eval_runs SET status = 'cancelled', finished_at = ?"
        " WHERE id = ? AND status IN ('pending', 'running')",
        (db.now(), run_id),
    )
    if not changed:
        row = db.query_one("SELECT status FROM eval_runs WHERE id = ?", (run_id,))
        if row is None:
            raise HTTPException(status_code=404, detail="评测记录不存在")
        if row["status"] != "cancelled":
            raise HTTPException(status_code=409, detail="评测已结束，无法取消")
    return _run_payload(
        db.query_one(_RUN_SQL + " WHERE r.id = ?", (run_id,)), include_results=True
    )


@router.delete("/runs/{run_id}", status_code=204)
def delete_run(run_id: str) -> None:
    row = db.query_one("SELECT status FROM eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="评测记录不存在")
    if row["status"] in ("pending", "running"):
        raise HTTPException(status_code=409, detail="评测仍在运行，请先取消")
    db.execute("DELETE FROM eval_runs WHERE id = ?", (run_id,))


def _normalize_tags(values: list[str]) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for raw in values:
        tag = str(raw or "").strip()[:40]
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) >= 20:
            break
    return tags


@router.patch("/runs/{run_id}", response_model=RunOut)
def update_run(run_id: str, payload: RunUpdate) -> dict:
    row = db.query_one("SELECT * FROM eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="评测记录不存在")
    tags = db.loads(row.get("tags"), []) if payload.tags is None else _normalize_tags(payload.tags)
    note = (row.get("note") or "") if payload.note is None else payload.note.strip()
    db.execute(
        "UPDATE eval_runs SET tags = ?, note = ? WHERE id = ?",
        (json.dumps(tags, ensure_ascii=False), note, run_id),
    )
    return _run_payload(db.query_one(_RUN_SQL + " WHERE r.id = ?", (run_id,)), include_results=True)


def _dataset_name(dataset_id: str) -> str:
    row = db.query_one("SELECT name FROM eval_datasets WHERE id = ?", (dataset_id,))
    return row["name"] if row else ""


def _export_response(content: str, fmt: str, filename_base: str) -> Response:
    ext = "md" if fmt == "markdown" else fmt
    media_types = {
        "md": "text/markdown; charset=utf-8",
        "json": "application/json; charset=utf-8",
        "csv": "text/csv; charset=utf-8",
    }
    ascii_name = f"{filename_base}.{ext}"
    utf8_name = quote(ascii_name)
    headers = {
        "Content-Disposition": (
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"
        )
    }
    return Response(content=content, media_type=media_types[ext], headers=headers)


@router.get("/runs/{run_id}/export")
def export_run(
    run_id: str,
    fmt: str = Query(default="md", alias="format", pattern="^(md|markdown|json|csv)$"),
    scope: str = Query(default="report", pattern="^(report|results)$"),
) -> Response:
    row = db.query_one("SELECT * FROM eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="评测记录不存在")
    payload = _run_payload(row, include_results=True)
    content = eval_export.format_retrieval_export(
        payload, _dataset_name(row["dataset_id"]), fmt, scope
    )
    return _export_response(content, fmt, f"retrieval-eval-{run_id[:8]}-{scope}")


@router.get("/compare/export")
def export_compare(
    a: str = Query(...),
    b: str = Query(...),
    kind: str = Query(default="retrieval", pattern="^(retrieval|answer)$"),
    fmt: str = Query(default="md", alias="format", pattern="^(md|markdown|json|csv)$"),
) -> Response:
    if kind == "answer":
        row_a = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (a,))
        row_b = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (b,))
        if row_a is None or row_b is None:
            raise HTTPException(status_code=404, detail="答案评测记录不存在")
        payload_a = _answer_run_payload(row_a, include_results=True)
        payload_b = _answer_run_payload(row_b, include_results=True)
    else:
        row_a = db.query_one(_RUN_SQL + " WHERE r.id = ?", (a,))
        row_b = db.query_one(_RUN_SQL + " WHERE r.id = ?", (b,))
        if row_a is None or row_b is None:
            raise HTTPException(status_code=404, detail="评测记录不存在")
        payload_a = _run_payload(row_a, include_results=True)
        payload_b = _run_payload(row_b, include_results=True)
    content = eval_export.format_compare_export(
        kind,
        payload_a,
        payload_b,
        _dataset_name(payload_a["dataset_id"]),
        _dataset_name(payload_b["dataset_id"]),
        fmt,
    )
    return _export_response(content, fmt, f"{kind}-compare-{a[:6]}-{b[:6]}")


# --------------------------------------------------------------------------- #
# answer-level evaluation runs (LLM judge, stateless with respect to chat)
# --------------------------------------------------------------------------- #
@router.post("/datasets/{dataset_id}/answer-runs", response_model=AnswerRunOut, status_code=202)
def create_answer_run(
    dataset_id: str, payload: AnswerRunCreate, background: BackgroundTasks
) -> dict:
    dataset = _get_dataset(dataset_id)
    if not get_settings().llm_base_url:
        raise HTTPException(status_code=400, detail="未配置 LLM，无法进行答案评测")
    run_id = uuid.uuid4().hex
    config = {"limit": payload.limit, "top_k": payload.top_k, "mode": payload.mode}
    # Keep older records/config shape stable when the new flags are omitted,
    # while persisting them whenever a client opts into rerank configuration.
    if {"rerank", "compare_rerank"} & payload.model_fields_set:
        config["rerank"] = payload.rerank
        config["compare_rerank"] = payload.compare_rerank
    count_row = db.query_one(
        "SELECT COUNT(*) AS n FROM eval_cases WHERE dataset_id = ?", (dataset_id,)
    )
    available = int(count_row["n"]) if count_row else 0
    total_count = min(available, payload.limit) if payload.limit else available
    db.execute(
        "INSERT INTO answer_eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, results, refusals, case_count,"
        "  total_count, done_count, created_at)"
        " VALUES (?, ?, ?, 'pending', ?, '{}', '[]', '[]', 0, ?, 0, ?)",
        (run_id, dataset_id, dataset["kb_id"], json.dumps(config), total_count, db.now()),
    )
    background.add_task(answer_eval.execute_answer_run, run_id)
    return _answer_run_payload(
        db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
    )


@router.get("/answer-runs", response_model=list[AnswerRunOut])
def list_answer_runs(dataset_id: str | None = Query(default=None)) -> list[dict]:
    if dataset_id:
        rows = db.query_all(
            "SELECT * FROM answer_eval_runs WHERE dataset_id = ?"
            " ORDER BY created_at DESC, rowid DESC",
            (dataset_id,),
        )
    else:
        rows = db.query_all(
            "SELECT * FROM answer_eval_runs ORDER BY created_at DESC, rowid DESC"
        )
    return [_answer_run_payload(row) for row in rows]


@router.get("/answer-runs/{run_id}", response_model=AnswerRunOut)
def get_answer_run(run_id: str) -> dict:
    row = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="答案评测记录不存在")
    return _answer_run_payload(row, include_results=True)


@router.post("/answer-runs/{run_id}/cancel", response_model=AnswerRunOut)
def cancel_answer_run(run_id: str) -> dict:
    changed = db.execute(
        "UPDATE answer_eval_runs SET status = 'cancelled', finished_at = ?"
        " WHERE id = ? AND status IN ('pending', 'running')",
        (db.now(), run_id),
    )
    if not changed:
        row = db.query_one("SELECT status FROM answer_eval_runs WHERE id = ?", (run_id,))
        if row is None:
            raise HTTPException(status_code=404, detail="答案评测记录不存在")
        if row["status"] != "cancelled":
            raise HTTPException(status_code=409, detail="评测已结束，无法取消")
    return _answer_run_payload(
        db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,)),
        include_results=True,
    )


@router.delete("/answer-runs/{run_id}", status_code=204)
def delete_answer_run(run_id: str) -> None:
    row = db.query_one("SELECT status FROM answer_eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="答案评测记录不存在")
    if row["status"] in ("pending", "running"):
        raise HTTPException(status_code=409, detail="评测仍在运行，请先取消")
    db.execute("DELETE FROM answer_eval_runs WHERE id = ?", (run_id,))


@router.patch("/answer-runs/{run_id}", response_model=AnswerRunOut)
def update_answer_run(run_id: str, payload: RunUpdate) -> dict:
    row = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="答案评测记录不存在")
    tags = db.loads(row.get("tags"), []) if payload.tags is None else _normalize_tags(payload.tags)
    note = (row.get("note") or "") if payload.note is None else payload.note.strip()
    db.execute(
        "UPDATE answer_eval_runs SET tags = ?, note = ? WHERE id = ?",
        (json.dumps(tags, ensure_ascii=False), note, run_id),
    )
    return _answer_run_payload(
        db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,)),
        include_results=True,
    )


@router.get("/answer-runs/{run_id}/export")
def export_answer_run(
    run_id: str,
    fmt: str = Query(default="md", alias="format", pattern="^(md|markdown|json|csv)$"),
    scope: str = Query(default="report", pattern="^(report|results)$"),
) -> Response:
    row = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="答案评测记录不存在")
    payload = _answer_run_payload(row, include_results=True)
    content = eval_export.format_answer_export(
        payload, _dataset_name(row["dataset_id"]), fmt, scope
    )
    return _export_response(content, fmt, f"answer-eval-{run_id[:8]}-{scope}")

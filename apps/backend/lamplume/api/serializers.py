"""Small helpers shared by the API routers."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from .. import db
from ..services.parser_core import PARSER_VERSION


def get_kb_or_404(kb_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return row


def kb_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row.get("description") or "",
        "embedding_provider": row.get("embedding_provider") or "",
        "embedding_model": row.get("embedding_model") or "",
        "embedding_dim": int(row.get("embedding_dim") or 0),
        "embedding_sig": row.get("embedding_sig") or "",
        "document_count": row.get("document_count", 0),
        "chunk_count": row.get("chunk_count", 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def document_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kb_id": row["kb_id"],
        "name": row["name"],
        "ext": row["ext"],
        "size": row["size"],
        "status": row["status"],
        "error": row.get("error"),
        "chunk_count": row["chunk_count"],
        "char_count": row["char_count"],
        "quality": db.loads(row.get("quality"), {}),
        "eval_status": row.get("eval_status") or "",
        "eval_error": row.get("eval_error"),
        "parser_version": row.get("parser_version") or "",
        "parser_outdated": bool(
            row.get("status") in ("ready", "indexed")
            and (row.get("parser_version") or "") != PARSER_VERSION
        ),
        "progress": int(row.get("progress") or 0),
        "stage": row.get("stage") or "",
        "source_id": row.get("source_id") or "",
        "source_path": row.get("source_path") or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def dataset_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kb_id": row["kb_id"],
        "document_id": row.get("document_id"),
        "name": row["name"],
        "description": row.get("description") or "",
        "case_count": row.get("case_count", 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def case_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "question": row["question"],
        "reference_doc_ids": db.loads(row["reference_docs"], []),
        "reference_chunk_ids": db.loads(row.get("reference_chunks"), []),
        "keywords": db.loads(row["keywords"], []),
        "expect_no_answer": bool(row.get("expect_no_answer")),
        "expected_answer": row.get("expected_answer") or "",
        "created_at": row["created_at"],
    }


def conversation_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kb_id": row["kb_id"],
        "title": row.get("title") or "",
        "message_count": int(row.get("message_count") or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def message_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "seq": int(row["seq"]),
        "role": row["role"],
        "content": row["content"],
        "meta": db.loads(row.get("meta"), {}),
        "created_at": row["created_at"],
    }

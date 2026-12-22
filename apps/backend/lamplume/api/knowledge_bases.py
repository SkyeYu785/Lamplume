"""Knowledge base CRUD."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .. import db
from ..models import (
    KnowledgeBaseCreate,
    KnowledgeBaseImportResponse,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
)
from ..services import embedding, ingestion, kb_transfer, retrieval
from ..services.vector_store import get_vector_store
from .serializers import get_kb_or_404, kb_summary

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])

_SUMMARY_SQL = """
SELECT kb.*,
       (SELECT COUNT(*) FROM documents d WHERE d.kb_id = kb.id) AS document_count,
       (SELECT COUNT(*) FROM chunks c WHERE c.kb_id = kb.id AND c.level = 'child') AS chunk_count
FROM knowledge_bases kb
"""


@router.get("", response_model=list[KnowledgeBaseOut])
def list_knowledge_bases() -> list[dict]:
    rows = db.query_all(_SUMMARY_SQL + " ORDER BY kb.created_at DESC")
    return [kb_summary(row) for row in rows]


@router.post("", response_model=KnowledgeBaseOut, status_code=201)
def create_knowledge_base(payload: KnowledgeBaseCreate) -> dict:
    kb_id = uuid.uuid4().hex
    timestamp = db.now()
    try:
        db.execute(
            "INSERT INTO knowledge_bases (id, name, description, version, created_at, updated_at)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            (kb_id, payload.name.strip(), payload.description.strip(), timestamp, timestamp),
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="同名知识库已存在") from exc
    return kb_summary(get_kb_or_404(kb_id) | {"document_count": 0, "chunk_count": 0})


@router.post("/import", response_model=KnowledgeBaseImportResponse, status_code=201)
async def import_knowledge_base(
    background: BackgroundTasks,
    file: UploadFile = File(...),
) -> dict:
    data = await file.read()
    try:
        result = kb_transfer.import_kb_archive(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for doc_id in result.pop("pending_ids", []):
        background.add_task(ingestion.process_document, doc_id)
    kb_row = result["kb"] | {"document_count": 0, "chunk_count": 0}
    return {
        "kb": kb_summary(kb_row),
        "documents": result["documents"],
        "conversations": result["conversations"],
    }


@router.get("/{kb_id}/export")
def export_knowledge_base(kb_id: str):
    get_kb_or_404(kb_id)
    try:
        archive_path = kb_transfer.export_kb_archive(kb_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="知识库不存在") from exc
    filename = f"lamplume-kb-{kb_id[:8]}.zip"
    return FileResponse(
        path=str(archive_path),
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )


@router.get("/{kb_id}", response_model=KnowledgeBaseOut)
def get_knowledge_base(kb_id: str) -> dict:
    row = db.query_one(_SUMMARY_SQL + " WHERE kb.id = ?", (kb_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return kb_summary(row)


@router.patch("/{kb_id}", response_model=KnowledgeBaseOut)
def update_knowledge_base(kb_id: str, payload: KnowledgeBaseUpdate) -> dict:
    get_kb_or_404(kb_id)
    updates: list[str] = []
    params: list[str] = []
    if payload.name is not None:
        updates.append("name = ?")
        params.append(payload.name.strip())
    if payload.description is not None:
        updates.append("description = ?")
        params.append(payload.description.strip())
    if updates:
        updates.append("updated_at = ?")
        params.append(db.now())
        params.append(kb_id)
        try:
            db.execute(f"UPDATE knowledge_bases SET {', '.join(updates)} WHERE id = ?", params)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="同名知识库已存在") from exc
    return get_knowledge_base(kb_id)


@router.post("/{kb_id}/rebuild-vectors", status_code=202)
@router.post("/{kb_id}/reindex-vectors", status_code=202, include_in_schema=False)
def rebuild_knowledge_base_vectors(kb_id: str, background: BackgroundTasks) -> dict:
    kb = get_kb_or_404(kb_id)
    stored_sig = kb.get("embedding_sig") or ""
    if stored_sig:
        try:
            embedder = embedding.get_embedder()
        except Exception as exc:  # noqa: BLE001 - surfaced as a configuration error
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not stored_sig.startswith(f"{embedder.name}:{embedder.model}:"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"该知识库建索引时使用的 embedding 配置为 {stored_sig}，当前配置为 "
                    f"{embedder.name}:{embedder.model}，两者不一致，无法重建向量索引。"
                    "请恢复原 embedding 配置，或新建知识库后重新上传文档。"
                ),
            )
    background.add_task(ingestion.rebuild_kb_vectors, kb_id)
    return {"status": "queued", "kb_id": kb_id}


@router.delete("/{kb_id}", status_code=204)
def delete_knowledge_base(kb_id: str) -> None:
    get_kb_or_404(kb_id)
    paths = [row["path"] for row in db.query_all("SELECT path FROM documents WHERE kb_id = ?", (kb_id,))]
    try:
        get_vector_store().delete(kb_id)
    except Exception:  # noqa: BLE001 - best effort; kb rows are the source of truth
        pass
    db.execute("DELETE FROM knowledge_bases WHERE id = ?", (kb_id,))
    retrieval.invalidate(kb_id)
    for raw in paths:
        try:
            Path(raw).unlink(missing_ok=True)
        except OSError:
            pass

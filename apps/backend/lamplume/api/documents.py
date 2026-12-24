"""Document upload / listing / chunk inspection."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from .. import db
from ..config import get_settings
from ..models import (
    ChunkDetail,
    ChunkOptionPage,
    ChunkPage,
    ChunkUpdate,
    DocumentOut,
    UploadResponse,
)
from ..services import eval_generation, ingestion, retrieval
from ..services.embedding import get_embedder
from ..services.parsing import SUPPORTED_EXTENSIONS, detect_extension_from_bytes
from ..services.tokens import count_tokens
from ..services.vector_store import VectorRecord, get_vector_store
from .serializers import document_payload, get_kb_or_404

router = APIRouter(tags=["documents"])

MAX_FILES_PER_REQUEST = 20


def _sanitize(name: str) -> str:
    cleaned = Path(name).name.replace("\x00", "").strip()
    return cleaned or "untitled"


@router.get("/knowledge-bases/{kb_id}/documents", response_model=list[DocumentOut])
def list_documents(kb_id: str) -> list[dict]:
    get_kb_or_404(kb_id)
    rows = db.query_all(
        "SELECT * FROM documents WHERE kb_id = ? ORDER BY created_at DESC", (kb_id,)
    )
    return [document_payload(row) for row in rows]


@router.post("/knowledge-bases/{kb_id}/documents", response_model=UploadResponse, status_code=202)
async def upload_documents(
    kb_id: str,
    background: BackgroundTasks,
    files: list[UploadFile] = File(...),
) -> dict:
    get_kb_or_404(kb_id)
    settings = get_settings()
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"单次最多上传 {MAX_FILES_PER_REQUEST} 个文件")

    accept: list[dict] = []
    rejected: list[dict[str, str]] = []

    for upload in files:
        name = _sanitize(upload.filename or "untitled")

        data = await upload.read()
        if not data:
            rejected.append({"name": name, "reason": "文件为空"})
            continue
        if len(data) > settings.max_upload_mb * 1024 * 1024:
            rejected.append({"name": name, "reason": f"超过大小限制（{settings.max_upload_mb}MB）"})
            continue

        # Sniff the real format from the bytes: a PDF renamed to .txt or a file
        # without an extension should still reach the right parser.
        ext = detect_extension_from_bytes(name, data)
        if ext not in SUPPORTED_EXTENSIONS:
            rejected.append({"name": name, "reason": f"不支持的文件类型 {ext or '（无法识别）'}"})
            continue

        digest = hashlib.sha256(data).hexdigest()
        duplicate = db.query_one(
            "SELECT id, name FROM documents"
            " WHERE kb_id = ? AND content_hash = ? AND status != 'failed' LIMIT 1",
            (kb_id, digest),
        )
        if duplicate is not None:
            rejected.append(
                {
                    "name": name,
                    "reason": f"内容重复：与已有文档「{duplicate['name']}」相同",
                }
            )
            continue

        doc_id = uuid.uuid4().hex
        path = settings.upload_dir / f"{doc_id}{ext}"
        path.write_bytes(data)

        timestamp = db.now()
        db.execute(
            """
            INSERT INTO documents
                (id, kb_id, name, path, ext, size, status, error, chunk_count, char_count,
                 content_hash, progress, stage, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, 0, 0, ?, 0, '排队中', ?, ?)
            """,
            (doc_id, kb_id, name, str(path), ext, len(data), digest, timestamp, timestamp),
        )
        background.add_task(ingestion.process_document, doc_id)
        accept.append(document_payload(db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))))

    return {"accepted": accept, "rejected": rejected}


@router.get("/documents/{doc_id}", response_model=DocumentOut)
def get_document(doc_id: str) -> dict:
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return document_payload(row)


@router.get("/documents/{doc_id}/file")
def get_document_file(doc_id: str) -> FileResponse:
    row = db.query_one("SELECT name, path FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    path = Path(row["path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="原文件不存在，可能已被移动或删除")
    media_type = mimetypes.guess_type(row["name"])[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        filename=row["name"],
        content_disposition_type="inline",
    )


@router.post("/documents/{doc_id}/reindex", response_model=DocumentOut, status_code=202)
def reindex_document(doc_id: str, background: BackgroundTasks) -> dict:
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    db.execute(
        "UPDATE documents SET status = 'pending', error = NULL, progress = 0,"
        " stage = '排队中', updated_at = ? WHERE id = ?",
        (db.now(), doc_id),
    )
    background.add_task(ingestion.process_document, doc_id)
    return document_payload(db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,)))


@router.post("/documents/{doc_id}/eval-dataset", status_code=202)
def regenerate_eval_dataset(doc_id: str, background: BackgroundTasks) -> dict:
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    if row["status"] != "ready":
        raise HTTPException(status_code=400, detail="文档还没有解析完成")
    if not get_settings().llm_base_url:
        raise HTTPException(status_code=400, detail="未配置 LLM，无法生成评测集")
    background.add_task(eval_generation.generate_for_document, doc_id, force=True)
    return {"status": "queued"}


@router.post("/documents/{doc_id}/cancel")
def cancel_document(doc_id: str) -> dict:
    if db.query_one("SELECT id FROM documents WHERE id = ?", (doc_id,)) is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    if not ingestion.cancel_document(doc_id):
        raise HTTPException(status_code=409, detail="文档当前不在处理中，无法取消")
    return {"status": "cancelled", "doc_id": doc_id}


@router.delete("/documents/{doc_id}", status_code=204)
def delete_document(doc_id: str) -> None:
    if not ingestion.delete_document(doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")


@router.get("/knowledge-bases/{kb_id}/chunks", response_model=ChunkOptionPage)
def list_kb_chunks(
    kb_id: str,
    doc_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict:
    """List searchable child chunks in a knowledge base for case labeling."""
    get_kb_or_404(kb_id)
    clauses = ["c.kb_id = ?", "c.level = 'child'", "c.excluded = 0"]
    params: list[object] = [kb_id]
    if doc_id:
        clauses.append("c.doc_id = ?")
        params.append(doc_id)
    query = (q or "").strip()
    if query:
        clauses.append("(c.text LIKE ? OR d.name LIKE ?)")
        like = f"%{query}%"
        params.extend([like, like])
    where = " AND ".join(clauses)
    total_row = db.query_one(
        "SELECT COUNT(*) AS n FROM chunks c JOIN documents d ON d.id = c.doc_id WHERE " + where,
        params,
    )
    rows = db.query_all(
        "SELECT c.id, c.doc_id, d.name AS doc_name, c.ordinal, c.text, c.page,"
        " c.token_count AS tokens"
        " FROM chunks c JOIN documents d ON d.id = c.doc_id"
        " WHERE " + where + " ORDER BY d.name, c.doc_id, c.ordinal LIMIT ? OFFSET ?",
        [*params, limit, offset],
    )
    return {"total": int(total_row["n"]) if total_row else 0, "items": rows}


@router.get("/documents/{doc_id}/chunks", response_model=ChunkPage)
def list_chunks(
    doc_id: str,
    q: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=200),
) -> dict:
    if db.query_one("SELECT id FROM documents WHERE id = ?", (doc_id,)) is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    where = "doc_id = ? AND level = 'child'"
    params: list[object] = [doc_id]
    query = (q or "").strip()
    if query:
        where += " AND text LIKE ?"
        params.append(f"%{query}%")
    total = db.query_one(f"SELECT COUNT(*) AS n FROM chunks WHERE {where}", params)["n"]
    rows = db.query_all(
        "SELECT id, doc_id, ordinal, text, page, token_count AS tokens, level,"
        " excluded, meta, start_offset, end_offset FROM chunks"
        f" WHERE {where} ORDER BY ordinal LIMIT ? OFFSET ?",
        [*params, limit, offset],
    )
    items = [{**row, "meta": db.loads(row.get("meta"), {})} for row in rows]
    return {"total": total, "items": items}


def _chunk_detail(chunk_id: str) -> dict:
    row = db.query_one(
        "SELECT c.*, d.name AS doc_name FROM chunks c"
        " JOIN documents d ON d.id = c.doc_id WHERE c.id = ?",
        (chunk_id,),
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "chunk_not_found", "message": "分块不存在"},
        )
    context = None
    if row.get("parent_id"):
        parent = db.query_one(
            "SELECT text FROM chunks WHERE id = ?", (row["parent_id"],)
        )
        if parent is not None:
            context = parent["text"]
    return {
        "id": row["id"],
        "kb_id": row["kb_id"],
        "doc_id": row["doc_id"],
        "doc_name": row.get("doc_name") or "",
        "ordinal": int(row["ordinal"]),
        "text": row["text"],
        "page": row.get("page"),
        "tokens": int(row.get("token_count") or 0),
        "level": row.get("level") or "child",
        "excluded": bool(row.get("excluded")),
        "parent_id": row.get("parent_id"),
        "context": context,
        "meta": db.loads(row.get("meta"), {}),
        "start_offset": row.get("start_offset"),
        "end_offset": row.get("end_offset"),
    }


@router.get("/chunks/{chunk_id}", response_model=ChunkDetail)
def get_chunk(chunk_id: str) -> dict:
    return _chunk_detail(chunk_id)


@router.patch("/chunks/{chunk_id}", response_model=ChunkDetail)
def update_chunk(chunk_id: str, body: ChunkUpdate) -> dict:
    row = db.query_one("SELECT * FROM chunks WHERE id = ?", (chunk_id,))
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "chunk_not_found", "message": "分块不存在"},
        )

    new_text = row["text"]
    if body.text is not None:
        candidate = body.text.strip()
        if not candidate:
            raise HTTPException(status_code=400, detail="分块内容不能为空")
        new_text = candidate
    text_changed = new_text != row["text"]

    was_excluded = bool(row.get("excluded"))
    new_excluded = was_excluded if body.excluded is None else bool(body.excluded)
    excluded_changed = new_excluded != was_excluded

    if not text_changed and not excluded_changed:
        return _chunk_detail(chunk_id)

    kb_id = row["kb_id"]
    is_child = (row.get("level") or "child") == "child"
    dim = int(row.get("dim") or 0)
    signature = row.get("embedding_sig") or ""

    if is_child:
        need_embed = not new_excluded and (
            text_changed or (excluded_changed and was_excluded)
        )
        if new_excluded:
            try:
                get_vector_store(dim or None).delete_ids([chunk_id])
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=500, detail=f"更新向量索引失败：{exc}") from exc
        elif need_embed:
            try:
                embedder = get_embedder()
                signature = embedder.signature
                ingestion.assert_embedding_compatible(kb_id, signature)
                vector = embedder.embed_query(new_text)
                dim = int(vector.shape[0]) if getattr(vector, "ndim", 1) else 0
                if dim <= 0:
                    raise RuntimeError("embedding 返回了空向量")
                store = get_vector_store(dim)
                store.upsert(
                    [
                        VectorRecord(
                            id=chunk_id,
                            text=new_text,
                            embedding=vector,
                            metadata={
                                "kb_id": kb_id,
                                "doc_id": row["doc_id"],
                                "parent_id": row.get("parent_id") or "",
                                "page": row.get("page") or 0,
                                "ordinal": int(row["ordinal"]),
                            },
                        )
                    ]
                )
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=400, detail=f"重新向量化失败：{exc}"
                ) from exc

    with db.transaction() as conn:
        conn.execute(
            "UPDATE chunks SET text = ?, token_count = ?, excluded = ?,"
            " dim = ?, embedding_sig = ? WHERE id = ?",
            (
                new_text,
                count_tokens(new_text),
                1 if new_excluded else 0,
                dim,
                signature,
                chunk_id,
            ),
        )
        conn.execute(
            "UPDATE documents SET updated_at = ? WHERE id = ?",
            (db.now(), row["doc_id"]),
        )
    db.bump_kb_version(kb_id)
    retrieval.invalidate(kb_id)
    return _chunk_detail(chunk_id)

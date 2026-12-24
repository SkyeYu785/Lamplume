"""Document ingestion pipeline: parse -> chunk (parent/child) -> embed -> store.

Document lifecycle:

    pending -> processing -> indexed -> ready
                         \\-> failed
                         \\-> cancelled

``indexed`` means the chunks and embedding metadata are safely stored in
SQLite.  The vector store is then synchronised; only after that succeeds does
the document become ``ready``.  If the vector write fails the document stays
``indexed`` (with an error message) and is retried on the next startup or via
the knowledge-base rebuild endpoint.  Retrieval only considers ``ready``
documents.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from pathlib import Path
from typing import Callable

import numpy as np

from .. import db
from ..config import get_settings
from . import eval_generation, retrieval
from .chunking import Chunk, chunk_sections
from .embedding import get_embedder, signature_parts
from .parser_core import PARSER_VERSION
from .parsing import ParseError, parse_file
from .tokens import count_tokens
from .vector_store import VectorRecord, get_vector_store

logger = logging.getLogger(__name__)


def _mismatch_message(stored: str, current: str) -> str:
    return (
        f"该知识库已使用 {stored} 建立索引，与当前模型 {current} 不一致。"
        "请恢复原 embedding 配置，或新建知识库后重新上传文档。"
    )


def _stored_kb_signature(kb_id: str) -> str:
    kb = db.query_one(
        "SELECT embedding_sig FROM knowledge_bases WHERE id = ?",
        (kb_id,),
    )
    return str(kb["embedding_sig"]) if kb and kb["embedding_sig"] else ""


def assert_embedding_compatible(kb_id: str, signature: str) -> str:
    """Validate ``signature`` against the knowledge base metadata.

    Returns the stored signature (empty when the KB has no vectors yet).
    """
    stored = _stored_kb_signature(kb_id)
    if stored and stored != signature:
        raise RuntimeError(_mismatch_message(stored, signature))
    return stored


def _kb_embedding_columns(signature: str) -> tuple[str, str, int, str]:
    parts = signature_parts(signature)
    if parts is not None:
        provider, model, dim = parts
        return provider, model, dim, signature
    return "", signature, 0, signature


def _set_progress(doc_id: str, progress: int, stage: str) -> None:
    try:
        db.execute(
            "UPDATE documents SET progress = ?, stage = ?, updated_at = ? WHERE id = ?",
            (max(0, min(100, int(progress))), stage, db.now(), doc_id),
        )
    except Exception:  # noqa: BLE001 - progress updates must never break ingestion
        logger.debug("could not update progress for %s", doc_id, exc_info=True)


def _embed_with_progress(
    embedder,
    texts: list[str],
    on_progress: Callable[[int, int], None] | None = None,
) -> np.ndarray:
    """Call embedder.embed_documents, tolerating third-party providers without progress."""
    if on_progress is None:
        return embedder.embed_documents(texts)
    try:
        return embedder.embed_documents(texts, on_progress=on_progress)
    except TypeError:
        matrix = embedder.embed_documents(texts)
        on_progress(len(texts), len(texts))
        return matrix


_CANCEL_EVENTS: dict[str, threading.Event] = {}


def cancel_document(doc_id: str) -> bool:
    row = db.query_one("SELECT status FROM documents WHERE id = ?", (doc_id,))
    if row is None:
        return False
    if row["status"] not in {"pending", "processing"}:
        return False
    event = _CANCEL_EVENTS.get(doc_id)
    if event is not None:
        event.set()
    updated = db.execute(
        "UPDATE documents SET status = 'cancelled', error = NULL, progress = 0,"
        " stage = '', updated_at = ? WHERE id = ? AND status IN ('pending', 'processing')",
        (db.now(), doc_id),
    )
    return bool(updated)


def process_document(doc_id: str) -> None:
    """Parse, chunk and embed one document. Safe to call from a worker thread."""
    document = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if document is None or document["status"] == "cancelled":
        return

    kb_id = document["kb_id"]
    settings = get_settings()
    cancel_event = threading.Event()
    _CANCEL_EVENTS[doc_id] = cancel_event

    def check_cancelled() -> None:
        if cancel_event.is_set():
            raise ParseError("已取消处理")
    updated = db.execute(
        "UPDATE documents SET status = 'processing', error = NULL, progress = 0,"
        " stage = '解析中', updated_at = ? WHERE id = ? AND status != 'cancelled'",
        (db.now(), doc_id),
    )
    if not updated:
        _CANCEL_EVENTS.pop(doc_id, None)
        return

    try:
        path = Path(document["path"])
        if not path.exists():
            raise ParseError("文件不存在，可能已被删除")

        parsed = parse_file(path, document["ext"])
        check_cancelled()
        _set_progress(doc_id, 8, "分块中")
        chunks = chunk_sections(
            parsed.sections,
            child_tokens=settings.child_tokens,
            parent_tokens=settings.parent_tokens,
            overlap_tokens=settings.overlap_tokens,
            table_child_tokens=settings.table_child_tokens,
            table_overlap_tokens=settings.table_overlap_tokens,
            code_child_tokens=settings.code_child_tokens,
            code_overlap_tokens=settings.code_overlap_tokens,
            subtitle_child_tokens=settings.subtitle_child_tokens,
            subtitle_overlap_tokens=settings.subtitle_overlap_tokens,
        )
        parents = [chunk for chunk in chunks if chunk.level == "parent"]
        children = [chunk for chunk in chunks if chunk.level == "child"]
        if not parents or not children:
            raise ParseError("没有生成任何文本分块，请检查文件内容")

        embedder = get_embedder()
        _set_progress(doc_id, 15, "向量化中")

        def on_embed_progress(done: int, total: int) -> None:
            check_cancelled()
            ratio = (done / total) if total else 1.0
            _set_progress(doc_id, 15 + int(ratio * 70), "向量化中")

        # Embed first so an OpenAI-compatible endpoint's real dimension is
        # discovered and normalised before we touch SQLite.
        matrix = _embed_with_progress(
            embedder, [chunk.text for chunk in children], on_embed_progress
        )
        if len(matrix) != len(children):
            raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
        vector_dim = int(matrix.shape[1]) if matrix.ndim == 2 and len(matrix) else 0
        if vector_dim <= 0:
            raise RuntimeError("embedding 返回了空向量")
        signature = embedder.signature
        assert_embedding_compatible(kb_id, signature)
        provider, model, dim, signature = _kb_embedding_columns(signature)

        store = get_vector_store(vector_dim)

        # parents first: children reference them through parent_id
        parent_ids = {chunk.key: uuid.uuid4().hex for chunk in parents if chunk.key}
        parent_rows = [
            _chunk_row(parent_ids[chunk.key], kb_id, doc_id, ordinal, chunk, signature="")
            for ordinal, chunk in enumerate(parents)
        ]
        child_rows = []
        vector_records: list[VectorRecord] = []
        for ordinal, chunk in enumerate(children):
            chunk_id = uuid.uuid4().hex
            parent_id = parent_ids.get(chunk.parent_key or "")
            child_rows.append(
                _chunk_row(
                    chunk_id,
                    kb_id,
                    doc_id,
                    ordinal,
                    chunk,
                    signature=signature,
                    parent_id=parent_id,
                    dim=vector_dim,
                )
            )
            vector_records.append(
                VectorRecord(
                    id=chunk_id,
                    text=chunk.text,
                    embedding=matrix[ordinal],
                    metadata={
                        "kb_id": kb_id,
                        "doc_id": doc_id,
                        "parent_id": parent_id or "",
                        "page": chunk.page or 0,
                        "ordinal": ordinal,
                    },
                )
            )

        check_cancelled()
        quality = _quality_report(parsed, children)
        _set_progress(doc_id, 90, "写入索引")

        with db.transaction() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.executemany(
                """
                INSERT INTO chunks
                    (id, kb_id, doc_id, ordinal, level, parent_id, text, page, token_count,
                     start_offset, end_offset, dim, meta, embedding_sig)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                parent_rows + child_rows,
            )
            conn.execute(
                """
                UPDATE knowledge_bases
                SET embedding_provider = ?, embedding_model = ?, embedding_dim = ?,
                    embedding_sig = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (provider, model, dim, signature, db.now(), kb_id),
            )
            conn.execute(
                """
                UPDATE documents
                SET status = 'indexed', error = NULL, chunk_count = ?, char_count = ?,
                    quality = ?, parser_version = ?, progress = 92, stage = '写入向量索引',
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    len(children),
                    sum(len(chunk.text) for chunk in children),
                    json.dumps(quality, ensure_ascii=False),
                    PARSER_VERSION,
                    db.now(),
                    doc_id,
                ),
            )

        retrieval.invalidate(kb_id)

        try:
            store.delete(kb_id, doc_id)
            store.upsert(vector_records)
        except Exception as exc:  # noqa: BLE001 - keep indexed state for retry
            logger.warning("vector index write failed for %s: %s", document["name"], exc)
            db.execute(
                "UPDATE documents SET status = 'indexed', error = ?, progress = 0,"
                " stage = '', updated_at = ? WHERE id = ?",
                (f"向量索引写入失败：{exc}"[:1000], db.now(), doc_id),
            )
            return

        db.execute(
            "UPDATE documents SET status = 'ready', error = NULL, progress = 100,"
            " stage = '', updated_at = ? WHERE id = ?",
            (db.now(), doc_id),
        )
        logger.info(
            "indexed %s: %d parents, %d children (vectors: %s)",
            document["name"],
            len(parents),
            len(children),
            store.name,
        )

        # The document is ready; a failed eval generation must not mark it failed.
        try:
            eval_generation.generate_for_document(doc_id)
        except Exception:  # noqa: BLE001 - surfaced through documents.eval_error
            logger.warning("eval generation failed for %s", document["name"], exc_info=True)

    except Exception as exc:  # noqa: BLE001 - surfaced to the UI through documents.error
        if cancel_event.is_set():
            logger.info("cancelled indexing %s", document["name"])
            db.execute(
                "UPDATE documents SET status = 'cancelled', error = NULL, progress = 0,"
                " stage = '', updated_at = ? WHERE id = ?",
                (db.now(), doc_id),
            )
        else:
            logger.warning("failed to index %s: %s", document["name"], exc)
            db.execute(
                "UPDATE documents SET status = 'failed', error = ?, progress = 0,"
                " stage = '', updated_at = ? WHERE id = ?",
                (str(exc)[:1000], db.now(), doc_id),
            )
    finally:
        _CANCEL_EVENTS.pop(doc_id, None)


def _chunk_row(
    chunk_id: str,
    kb_id: str,
    doc_id: str,
    ordinal: int,
    chunk: Chunk,
    signature: str,
    parent_id: str | None = None,
    dim: int | None = None,
) -> tuple:
    # Vectors live in Chroma; SQLite only keeps text and metadata.
    return (
        chunk_id,
        kb_id,
        doc_id,
        ordinal,
        chunk.level,
        parent_id,
        chunk.text,
        chunk.page,
        count_tokens(chunk.text),
        chunk.start_offset,
        chunk.end_offset,
        int(dim or 0),
        json.dumps(chunk.meta, ensure_ascii=False),
        signature,
    )


def _child_rows(doc_id: str) -> list[dict]:
    return db.query_all(
        "SELECT id, kb_id, doc_id, ordinal, text, page, parent_id, excluded,"
        " dim, embedding_sig"
        " FROM chunks WHERE doc_id = ? AND level = 'child' ORDER BY ordinal",
        (doc_id,),
    )


def _records_for_rows(rows: list[dict], matrix: np.ndarray) -> list[VectorRecord]:
    return [
        VectorRecord(
            id=row["id"],
            text=row["text"],
            embedding=matrix[index],
            metadata={
                "kb_id": row["kb_id"],
                "doc_id": row["doc_id"],
                "parent_id": row["parent_id"] or "",
                "page": row["page"] or 0,
                "ordinal": int(row["ordinal"]),
            },
        )
        for index, row in enumerate(rows)
    ]


def sync_document_vectors(doc_id: str, *, mark_ready: bool = True) -> int:
    """Embed one document's child chunks and write them into Chroma."""
    document = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if document is None:
        return 0
    kb_id = document["kb_id"]
    rows = _child_rows(doc_id)
    if not rows:
        raise RuntimeError("文档没有可索引的子分块")

    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    kb_sig = str(kb["embedding_sig"]) if kb and kb["embedding_sig"] else ""

    embedder = get_embedder()
    matrix = _embed_with_progress(embedder, [row["text"] for row in rows])
    if len(matrix) != len(rows):
        raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
    dim = int(matrix.shape[1])
    signature = embedder.signature
    if kb_sig and kb_sig != signature:
        raise RuntimeError(_mismatch_message(kb_sig, signature))

    store = get_vector_store(dim)
    records = _records_for_rows(rows, matrix)
    store.delete(kb_id, doc_id)
    store.upsert(records)

    provider, model, sig_dim, _ = _kb_embedding_columns(signature)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE knowledge_bases SET embedding_provider = ?, embedding_model = ?,"
            " embedding_dim = ?, embedding_sig = ?"
            " WHERE id = ? AND (embedding_sig = '' OR embedding_dim = 0"
            " OR embedding_provider = '' OR embedding_model = '')",
            (provider, model, int(sig_dim or dim), signature, kb_id),
        )
        conn.execute(
            "UPDATE chunks SET dim = ?, embedding_sig = ?"
            " WHERE doc_id = ? AND level = 'child'",
            (dim, signature, doc_id),
        )
        if mark_ready:
            conn.execute(
                "UPDATE documents SET status = 'ready', error = NULL, progress = 100,"
                " stage = '', updated_at = ? WHERE id = ?",
                (db.now(), doc_id),
            )
    retrieval.invalidate(kb_id)
    return len(records)


def reconcile_vectors_on_startup() -> dict[str, int]:
    """Repair vector-store drift after a restart.

    Writes vectors for ``indexed`` documents and documents whose Chroma vector
    count differs from SQLite.
    """
    summary = {"synced": 0, "failed": 0}
    store = get_vector_store()
    documents = db.query_all(
        """
        SELECT d.id, d.kb_id, d.status, COUNT(c.id) AS child_count
        FROM documents d
        LEFT JOIN chunks c ON c.doc_id = d.id AND c.level = 'child'
        WHERE d.status IN ('ready', 'indexed')
        GROUP BY d.id, d.kb_id, d.status
        ORDER BY d.created_at
        """
    )
    counts = store.doc_counts()
    for document in documents:
        doc_id = document["id"]
        expected = int(document["child_count"] or 0)
        actual = int(counts.get(doc_id, 0))
        if expected <= 0:
            if document["status"] == "indexed":
                db.execute(
                    "UPDATE documents SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
                    ("没有可索引的子分块", db.now(), doc_id),
                )
                summary["failed"] += 1
            continue
        if document["status"] != "indexed" and actual == expected:
            continue
        try:
            sync_document_vectors(doc_id, mark_ready=True)
            summary["synced"] += 1
        except Exception as exc:  # noqa: BLE001 - leave the doc non-ready for a later retry
            logger.warning("startup vector sync failed for %s: %s", doc_id, exc)
            message = f"向量索引待补写：{exc}"[:1000]
            if document["status"] == "ready":
                db.execute(
                    "UPDATE documents SET status = 'indexed', error = ?, updated_at = ? WHERE id = ?",
                    (message, db.now(), doc_id),
                )
            else:
                db.execute(
                    "UPDATE documents SET error = ?, updated_at = ? WHERE id = ?",
                    (message, db.now(), doc_id),
                )
            summary["failed"] += 1

    return summary


def recover_interrupted_documents() -> list[str]:
    """Return documents left pending/processing by a crash and reset them."""
    rows = db.query_all(
        "SELECT id FROM documents WHERE status IN ('pending', 'processing')"
        " ORDER BY created_at"
    )
    doc_ids = [str(row["id"]) for row in rows]
    if doc_ids:
        db.execute(
            "UPDATE documents SET status = 'pending', error = NULL, progress = 0,"
            " stage = '等待处理', updated_at = ?"
            " WHERE status IN ('pending', 'processing')",
            (db.now(),),
        )
    return doc_ids


def start_background_processing(doc_ids: list[str]) -> threading.Thread | None:
    """Process a list of document ids sequentially on a daemon thread."""
    if not doc_ids:
        return None

    def _run() -> None:
        for doc_id in doc_ids:
            try:
                process_document(doc_id)
            except Exception:  # noqa: BLE001 - keep the remaining queue alive
                logger.warning("background processing failed for %s", doc_id, exc_info=True)

    thread = threading.Thread(target=_run, name="lamplume-recovery", daemon=True)
    thread.start()
    return thread


def recover_interrupted_vector_rebuilds() -> int:
    """Mark vector rebuild jobs interrupted by a restart as failed (retryable)."""
    timestamp = db.now()
    return db.execute(
        "UPDATE vector_rebuild_jobs SET status = 'failed', error = ?, finished_at = ?,"
        " updated_at = ? WHERE status IN ('queued', 'running')",
        ("服务重启中断，可重试", timestamp, timestamp),
    )


def create_vector_rebuild_job(kb_id: str) -> dict:
    """Create a queued rebuild job row and return it."""
    job_id = uuid.uuid4().hex
    timestamp = db.now()
    total = db.query_one(
        "SELECT COUNT(*) AS n FROM documents WHERE kb_id = ? AND status = 'ready'",
        (kb_id,),
    )
    db.execute(
        "INSERT INTO vector_rebuild_jobs"
        " (id, kb_id, status, total_count, done_count, failed_count, errors, error,"
        "  started_at, finished_at, created_at, updated_at)"
        " VALUES (?, ?, 'queued', ?, 0, 0, '[]', NULL, NULL, NULL, ?, ?)",
        (job_id, kb_id, int(total["n"]) if total else 0, timestamp, timestamp),
    )
    row = db.query_one("SELECT * FROM vector_rebuild_jobs WHERE id = ?", (job_id,))
    assert row is not None
    return row


def active_vector_rebuild_job(kb_id: str) -> dict | None:
    return db.query_one(
        "SELECT * FROM vector_rebuild_jobs WHERE kb_id = ? AND status IN ('queued', 'running')"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (kb_id,),
    )


def latest_vector_rebuild_job(kb_id: str) -> dict | None:
    return db.query_one(
        "SELECT * FROM vector_rebuild_jobs WHERE kb_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (kb_id,),
    )


def rebuild_kb_vectors(kb_id: str, job_id: str | None = None) -> dict[str, object]:
    """Re-embed and rewrite all vectors for one knowledge base from SQLite text."""
    if job_id:
        timestamp = db.now()
        db.execute(
            "UPDATE vector_rebuild_jobs SET status = 'running', done_count = 0,"
            " failed_count = 0, errors = '[]', error = NULL, started_at = ?,"
            " updated_at = ? WHERE id = ?",
            (timestamp, timestamp, job_id),
        )

    synced_docs = 0
    total_chunks = 0
    failed = 0
    processed = 0
    errors: list[str] = []
    try:
        kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
        if kb is None:
            raise KeyError(kb_id)
        embedder = get_embedder()
        signature = embedder.signature
        signature_dim = int(embedder.dim)
        provider, model, _, _ = _kb_embedding_columns(signature)

        documents = db.query_all(
            "SELECT id, name FROM documents WHERE kb_id = ? AND status = 'ready' ORDER BY created_at",
            (kb_id,),
        )
        if job_id:
            db.execute(
                "UPDATE vector_rebuild_jobs SET total_count = ?, updated_at = ? WHERE id = ?",
                (len(documents), db.now(), job_id),
            )

        store = get_vector_store(signature_dim)
        store.delete(kb_id)

        for document in documents:
            doc_id = document["id"]
            try:
                rows = _child_rows(doc_id)
                if rows:
                    matrix = embedder.embed_documents([row["text"] for row in rows])
                    if len(matrix) != len(rows):
                        raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
                    dim = int(matrix.shape[1])
                    if dim != signature_dim:
                        raise RuntimeError(
                            f"embedding 维度不一致：知识库重建期望 {signature_dim}，本次为 {dim}"
                        )
                    records = _records_for_rows(rows, matrix)
                    store.delete(kb_id, doc_id)
                    store.upsert(records)
                    with db.transaction() as conn:
                        conn.execute(
                            "UPDATE chunks SET dim = ?, embedding_sig = ? WHERE doc_id = ? AND level = 'child'",
                            (dim, signature, doc_id),
                        )
                        conn.execute(
                            "UPDATE documents SET status = 'ready', error = NULL, updated_at = ? WHERE id = ?",
                            (db.now(), doc_id),
                        )
                    synced_docs += 1
                    total_chunks += len(rows)
            except Exception as exc:  # noqa: BLE001 - keep the doc non-ready for a retry
                logger.warning("vector rebuild failed for %s: %s", doc_id, exc)
                failed += 1
                message = f"{document.get('name') or doc_id}：{exc}"[:1000]
                errors.append(message)
                db.execute(
                    "UPDATE documents SET status = 'indexed', error = ?, updated_at = ? WHERE id = ?",
                    (f"向量重建失败：{exc}"[:1000], db.now(), doc_id),
                )
            finally:
                processed += 1
                if job_id:
                    db.execute(
                        "UPDATE vector_rebuild_jobs SET done_count = ?, failed_count = ?,"
                        " errors = ?, updated_at = ? WHERE id = ?",
                        (
                            processed,
                            failed,
                            json.dumps(errors, ensure_ascii=False),
                            db.now(),
                            job_id,
                        ),
                    )

        # Switching embedding models is allowed here: update the KB signature so
        # ready chunks (and later reparses of failed docs) use the new model.
        db.execute(
            "UPDATE knowledge_bases SET embedding_provider = ?, embedding_model = ?,"
            " embedding_dim = ?, embedding_sig = ?, version = version + 1, updated_at = ?"
            " WHERE id = ?",
            (provider, model, signature_dim, signature, db.now(), kb_id),
        )
        retrieval.invalidate(kb_id)
        if job_id:
            timestamp = db.now()
            db.execute(
                "UPDATE vector_rebuild_jobs SET status = 'done', done_count = ?,"
                " failed_count = ?, errors = ?, error = NULL, finished_at = ?, updated_at = ?"
                " WHERE id = ?",
                (
                    processed,
                    failed,
                    json.dumps(errors, ensure_ascii=False),
                    timestamp,
                    timestamp,
                    job_id,
                ),
            )
    except Exception as exc:  # noqa: BLE001 - fatal rebuild error surfaced on the job
        if job_id:
            timestamp = db.now()
            db.execute(
                "UPDATE vector_rebuild_jobs SET status = 'failed', error = ?,"
                " finished_at = ?, updated_at = ? WHERE id = ?",
                (str(exc)[:1000], timestamp, timestamp, job_id),
            )
        raise
    return {
        "kb_id": kb_id,
        "documents": synced_docs,
        "chunks": total_chunks,
        "failed": failed,
        "errors": errors,
    }


def _quality_report(parsed, children) -> dict:
    text = "\n".join(section.text for section in parsed.sections if section.text)
    bad_chars = sum(1 for char in text if char == "\ufffd")
    empty_pages = int(parsed.meta.get("empty_pages") or 0)
    ocr_pages = int(parsed.meta.get("ocr_pages") or 0)
    ocr_images = int(parsed.meta.get("ocr_images") or 0)
    images_without_ocr = int(parsed.meta.get("images_without_ocr") or 0)
    ocr_engine = str(parsed.meta.get("ocr_engine") or "")
    tables = [section.table for section in parsed.sections if section.table is not None]

    warnings: list[str] = []
    if str(parsed.meta.get("engine") or "") == "pypdf":
        warnings.append("PDF 使用 pypdf 回退解析，表格与复杂版式未识别，分片质量可能下降")
    if empty_pages:
        suffix = "" if ocr_engine else "（安装 OCR 依赖可自动识别扫描页）"
        warnings.append(f"{empty_pages} 页没有提取到文本，可能是扫描件{suffix}")
    if ocr_pages:
        engine = f"（{ocr_engine}）" if ocr_engine else ""
        warnings.append(f"{ocr_pages} 页通过 OCR 识别{engine}")
    if ocr_images:
        engine = f"（{ocr_engine}）" if ocr_engine else ""
        warnings.append(f"{ocr_images} 张嵌入图片通过 OCR 识别{engine}")
    if images_without_ocr:
        suffix = (
            "（已达到 OCR 上限）"
            if ocr_engine
            else "（启用 OCR 后可识别图片中的文字）"
        )
        warnings.append(f"{images_without_ocr} 张嵌入图片未识别文字{suffix}")
    if bad_chars:
        warnings.append(f"{bad_chars} 个字符无法识别")
    if parsed.meta.get("truncated"):
        limit = parsed.meta.get("row_limit") or ""
        sheets = parsed.meta.get("truncated_sheets") or []
        scope = f"工作表 {'、'.join(str(item) for item in sheets)} 的" if sheets else "表格"
        warnings.append(f"{scope}数据超过 {limit} 行上限，后续内容已截断")

    return {
        "engine": parsed.meta.get("engine", "unknown"),
        "format": parsed.meta.get("format") or parsed.meta.get("engine", "unknown"),
        "pages": parsed.meta.get("pages"),
        "tables": len(tables),
        "table_rows": sum(len(table.rows) for table in tables),
        "empty_pages": empty_pages,
        "bad_chars": bad_chars,
        "ocr_pages": ocr_pages,
        "ocr_images": ocr_images,
        "ocr_engine": ocr_engine,
        "boilerplate_lines": int(parsed.meta.get("boilerplate_lines") or 0),
        "table_continuations": int(parsed.meta.get("table_continuations") or 0),
        "sheets": parsed.meta.get("sheets"),
        "chapters": parsed.meta.get("chapters"),
        "title": parsed.meta.get("title") or "",
        "blocks": len(parsed.blocks),
        "chunks": len(children),
        "tokens": sum(count_tokens(chunk.text) for chunk in children),
        "truncated": bool(parsed.meta.get("truncated")),
        "parser_version": PARSER_VERSION,
        "warnings": warnings,
    }


def delete_document(doc_id: str) -> bool:
    document = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if document is None:
        return False

    path = Path(document["path"])
    try:
        path.unlink(missing_ok=True)
    except OSError:  # pragma: no cover - best effort cleanup
        logger.warning("could not remove %s", path)

    db.execute("DELETE FROM eval_datasets WHERE document_id = ?", (doc_id,))
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    db.bump_kb_version(document["kb_id"])
    retrieval.invalidate(document["kb_id"])
    try:
        get_vector_store().delete(document["kb_id"], doc_id)
    except Exception as exc:  # noqa: BLE001 - orphan vectors are ignored by retrieval
        logger.warning("could not delete vectors for %s: %s", doc_id, exc)
    return True

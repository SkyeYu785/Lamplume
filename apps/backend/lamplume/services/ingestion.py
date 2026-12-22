"""Document ingestion pipeline: parse -> chunk (parent/child) -> embed -> store.

Document lifecycle:

    pending -> processing -> indexed -> ready
                         \\-> failed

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
import uuid
from pathlib import Path

import numpy as np

from .. import db
from ..config import get_settings
from . import eval_generation, retrieval
from .chunking import Chunk, chunk_sections
from .embedding import get_embedder, signature_parts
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
    if kb and kb["embedding_sig"]:
        return str(kb["embedding_sig"])
    row = db.query_one(
        "SELECT embedding_sig FROM chunks"
        " WHERE kb_id = ? AND level = 'child' AND embedding_sig != '' LIMIT 1",
        (kb_id,),
    )
    return str(row["embedding_sig"]) if row else ""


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


def backfill_kb_embedding_metadata() -> int:
    """Populate KB-level embedding metadata for databases created pre-Phase 1."""
    rows = db.query_all(
        "SELECT id FROM knowledge_bases"
        " WHERE embedding_sig = '' OR embedding_dim = 0 OR embedding_provider = ''"
    )
    updated = 0
    for kb in rows:
        chunk = db.query_one(
            "SELECT embedding_sig, dim FROM chunks"
            " WHERE kb_id = ? AND level = 'child' AND embedding_sig != ''"
            " ORDER BY ordinal LIMIT 1",
            (kb["id"],),
        )
        if chunk is None:
            continue
        signature = str(chunk["embedding_sig"])
        parts = signature_parts(signature)
        dim = int(chunk["dim"] or 0) or (parts[2] if parts else 0)
        provider, model = (parts[0], parts[1]) if parts else ("", signature)
        db.execute(
            "UPDATE knowledge_bases SET embedding_provider = ?, embedding_model = ?,"
            " embedding_dim = ?, embedding_sig = ? WHERE id = ?",
            (provider, model, dim, signature, kb["id"]),
        )
        updated += 1
    return updated


def process_document(doc_id: str) -> None:
    """Parse, chunk and embed one document. Safe to call from a worker thread."""
    document = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if document is None:
        return

    kb_id = document["kb_id"]
    settings = get_settings()
    db.execute(
        "UPDATE documents SET status = 'processing', error = NULL, updated_at = ? WHERE id = ?",
        (db.now(), doc_id),
    )

    try:
        path = Path(document["path"])
        if not path.exists():
            raise ParseError("文件不存在，可能已被删除")

        parsed = parse_file(path, document["ext"])
        chunks = chunk_sections(
            parsed.sections,
            child_tokens=settings.child_tokens,
            parent_tokens=settings.parent_tokens,
            overlap_tokens=settings.overlap_tokens,
        )
        parents = [chunk for chunk in chunks if chunk.level == "parent"]
        children = [chunk for chunk in chunks if chunk.level == "child"]
        if not parents or not children:
            raise ParseError("没有生成任何文本分块，请检查文件内容")

        embedder = get_embedder()
        # Embed first so an OpenAI-compatible endpoint's real dimension is
        # discovered and normalised before we touch SQLite.
        matrix = embedder.embed_documents([chunk.text for chunk in children])
        if len(matrix) != len(children):
            raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
        vector_dim = int(matrix.shape[1]) if matrix.ndim == 2 and len(matrix) else 0
        if vector_dim <= 0:
            raise RuntimeError("embedding 返回了空向量")
        signature = embedder.signature
        assert_embedding_compatible(kb_id, signature)
        provider, model, dim, signature = _kb_embedding_columns(signature)

        store = get_vector_store()
        # Chroma owns the vectors.  Keep SQLite free of duplicate float32 BLOBs
        # so a desktop install does not store every vector twice.
        keep_sqlite_embedding = store.name == "memory"

        # parents first: children reference them through parent_id
        parent_ids = {chunk.key: uuid.uuid4().hex for chunk in parents if chunk.key}
        parent_rows = [
            _chunk_row(parent_ids[chunk.key], kb_id, doc_id, ordinal, chunk, embedding=None, signature="")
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
                    embedding=matrix[ordinal] if keep_sqlite_embedding else None,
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

        quality = _quality_report(parsed, children)

        with db.transaction() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.executemany(
                """
                INSERT INTO chunks
                    (id, kb_id, doc_id, ordinal, level, parent_id, text, page, token_count,
                     start_offset, end_offset, embedding, dim, meta, embedding_sig)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    quality = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    len(children),
                    sum(len(chunk.text) for chunk in children),
                    json.dumps(quality, ensure_ascii=False),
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
                "UPDATE documents SET status = 'indexed', error = ?, updated_at = ? WHERE id = ?",
                (f"向量索引写入失败：{exc}"[:1000], db.now(), doc_id),
            )
            return

        db.execute(
            "UPDATE documents SET status = 'ready', error = NULL, updated_at = ? WHERE id = ?",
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
        logger.warning("failed to index %s: %s", document["name"], exc)
        db.execute(
            "UPDATE documents SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
            (str(exc)[:1000], db.now(), doc_id),
        )


def _chunk_row(
    chunk_id: str,
    kb_id: str,
    doc_id: str,
    ordinal: int,
    chunk: Chunk,
    embedding: np.ndarray | None,
    signature: str,
    parent_id: str | None = None,
    dim: int | None = None,
) -> tuple:
    vector = None if embedding is None else np.asarray(embedding, dtype=np.float32)
    actual_dim = int(vector.shape[0]) if vector is not None else int(dim or 0)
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
        None if vector is None else vector.tobytes(),
        actual_dim,
        json.dumps(chunk.meta, ensure_ascii=False),
        signature,
    )


def _child_rows(doc_id: str) -> list[dict]:
    return db.query_all(
        "SELECT id, kb_id, doc_id, ordinal, text, page, parent_id, excluded,"
        " embedding, dim, embedding_sig"
        " FROM chunks WHERE doc_id = ? AND level = 'child' ORDER BY ordinal",
        (doc_id,),
    )


def _matrix_from_blobs(rows: list[dict]) -> np.ndarray | None:
    vectors: list[np.ndarray] = []
    dim = 0
    for row in rows:
        blob = row.get("embedding")
        if blob is None:
            return None
        vector = np.frombuffer(blob, dtype=np.float32)
        if vector.size == 0:
            return None
        if dim == 0:
            dim = int(vector.size)
        elif vector.size != dim:
            return None
        vectors.append(vector)
    if not vectors:
        return None
    return np.vstack(vectors).astype(np.float32)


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


def sync_document_vectors(
    doc_id: str,
    *,
    use_stored_embeddings: bool = True,
    mark_ready: bool = True,
) -> int:
    """Write one document's child vectors into the active vector store.

    When legacy embeddings are present in SQLite (and ``use_stored_embeddings``
    is true) they are migrated without calling the embedding API again.
    """
    document = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if document is None:
        return 0
    kb_id = document["kb_id"]
    rows = _child_rows(doc_id)
    if not rows:
        raise RuntimeError("文档没有可索引的子分块")

    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    kb_sig = str(kb["embedding_sig"]) if kb and kb["embedding_sig"] else ""
    row_sigs = {str(row["embedding_sig"]) for row in rows if row["embedding_sig"]}
    stored_sig = kb_sig or (sorted(row_sigs)[0] if row_sigs else "")

    matrix = _matrix_from_blobs(rows) if use_stored_embeddings else None
    if matrix is not None:
        dim = int(matrix.shape[1])
        signature = stored_sig
        if not signature:
            embedder = get_embedder()
            signature = embedder.signature
            dim = int(matrix.shape[1])
            if parsed := signature_parts(signature):
                if parsed[2] != dim:
                    raise RuntimeError("SQLite 中旧向量的维度与当前 embedding 配置不一致")
        if kb_sig and kb_sig != signature:
            raise RuntimeError(_mismatch_message(kb_sig, signature))
    else:
        embedder = get_embedder()
        matrix = embedder.embed_documents([row["text"] for row in rows])
        if len(matrix) != len(rows):
            raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
        dim = int(matrix.shape[1])
        signature = embedder.signature
        if stored_sig and stored_sig != signature:
            raise RuntimeError(_mismatch_message(stored_sig, signature))

    store = get_vector_store()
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
            " WHERE doc_id = ? AND level = 'child' AND (dim = 0 OR embedding_sig = '')",
            (dim, signature, doc_id),
        )
        if mark_ready:
            conn.execute(
                "UPDATE documents SET status = 'ready', error = NULL, updated_at = ? WHERE id = ?",
                (db.now(), doc_id),
            )
    retrieval.invalidate(kb_id)
    return len(records)


def reconcile_vectors_on_startup() -> dict[str, int]:
    """Repair vector-store drift after a restart.

    * Backfills KB embedding metadata for pre-Phase-1 databases.
    * In Chroma mode, writes vectors for ``indexed`` documents and documents
      whose Chroma vector count differs from SQLite.
    * Clears legacy ``chunks.embedding`` BLOBs in Chroma mode (they are
      migrated to Chroma first when possible).
    """
    summary = {"backfilled_kb": backfill_kb_embedding_metadata(), "synced": 0, "failed": 0, "cleared_blobs": 0}
    store = get_vector_store()
    if store.name != "chroma":
        if store.name == "memory":
            # Vectors live in SQLite in memory mode; finish a document that
            # crashed after the SQLite commit but before the ready update.
            indexed = db.query_all("SELECT id FROM documents WHERE status = 'indexed'")
            changed = False
            for document in indexed:
                rows = _child_rows(document["id"])
                if rows and all(row.get("embedding") is not None for row in rows):
                    db.execute(
                        "UPDATE documents SET status = 'ready', error = NULL, updated_at = ? WHERE id = ?",
                        (db.now(), document["id"]),
                    )
                    summary["synced"] += 1
                    changed = True
            if changed:
                retrieval.invalidate()
        return summary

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
            sync_document_vectors(doc_id, use_stored_embeddings=True, mark_ready=True)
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

    # Chroma owns all vectors now; never keep a duplicate copy in SQLite.
    summary["cleared_blobs"] = int(
        db.execute("UPDATE chunks SET embedding = NULL WHERE embedding IS NOT NULL")
    )
    return summary


def rebuild_kb_vectors(kb_id: str) -> dict[str, object]:
    """Re-embed and rewrite all vectors for one knowledge base from SQLite text."""
    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    if kb is None:
        raise KeyError(kb_id)
    backfill_kb_embedding_metadata()
    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    kb_sig = str(kb["embedding_sig"]) if kb and kb["embedding_sig"] else ""

    embedder = get_embedder()
    if kb_sig and not kb_sig.startswith(f"{embedder.name}:{embedder.model}:"):
        raise retrieval.IndexMismatch(_mismatch_message(kb_sig, f"{embedder.name}:{embedder.model}:*"))

    store = get_vector_store()
    documents = db.query_all(
        "SELECT id FROM documents WHERE kb_id = ? AND status = 'ready' ORDER BY created_at",
        (kb_id,),
    )

    if store.name == "memory" and not documents:
        # Nothing to re-embed, but drop any stale cache entries.
        retrieval.invalidate(kb_id)
        return {"kb_id": kb_id, "documents": 0, "chunks": 0, "failed": 0}
    if store.name == "chroma":
        store.delete(kb_id)

    synced_docs = 0
    total_chunks = 0
    failed = 0
    for document in documents:
        doc_id = document["id"]
        rows = _child_rows(doc_id)
        if not rows:
            continue
        try:
            matrix = embedder.embed_documents([row["text"] for row in rows])
            if len(matrix) != len(rows):
                raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
            dim = int(matrix.shape[1])
            signature = embedder.signature
            if kb_sig and kb_sig != signature:
                raise retrieval.IndexMismatch(_mismatch_message(kb_sig, signature))
            if not kb_sig:
                provider, model, sig_dim, _ = _kb_embedding_columns(signature)
                db.execute(
                    "UPDATE knowledge_bases SET embedding_provider = ?, embedding_model = ?,"
                    " embedding_dim = ?, embedding_sig = ? WHERE id = ?",
                    (provider, model, int(sig_dim or dim), signature, kb_id),
                )
                kb_sig = signature

            if store.name == "memory":
                updates = [
                    (
                        np.asarray(matrix[index], dtype=np.float32).tobytes(),
                        dim,
                        signature,
                        row["id"],
                    )
                    for index, row in enumerate(rows)
                ]
                with db.transaction() as conn:
                    conn.executemany(
                        "UPDATE chunks SET embedding = ?, dim = ?, embedding_sig = ? WHERE id = ?",
                        updates,
                    )
                    conn.execute(
                        "UPDATE documents SET status = 'ready', error = NULL, updated_at = ? WHERE id = ?",
                        (db.now(), doc_id),
                    )
            else:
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
            db.execute(
                "UPDATE documents SET status = 'indexed', error = ?, updated_at = ? WHERE id = ?",
                (f"向量重建失败：{exc}"[:1000], db.now(), doc_id),
            )

    db.bump_kb_version(kb_id)
    retrieval.invalidate(kb_id)
    return {"kb_id": kb_id, "documents": synced_docs, "chunks": total_chunks, "failed": failed}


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

"""Document ingestion pipeline: parse -> chunk (parent/child) -> embed -> store."""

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
from .embedding import get_embedder
from .parsing import ParseError, parse_file
from .tokens import count_tokens
from .vector_store import VectorRecord, get_vector_store

logger = logging.getLogger(__name__)


def assert_embedding_compatible(kb_id: str, signature: str) -> None:
    row = db.query_one(
        "SELECT embedding_sig FROM chunks WHERE kb_id = ? AND level = 'child' LIMIT 1", (kb_id,)
    )
    if row and row["embedding_sig"] and row["embedding_sig"] != signature:
        raise RuntimeError(
            f"该知识库已使用 {row['embedding_sig']} 建立索引，与当前模型 {signature} 不一致。"
            "请新建知识库后重新上传文档。"
        )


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
        assert_embedding_compatible(kb_id, embedder.signature)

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
        matrix = embedder.embed_documents([chunk.text for chunk in children])
        if len(matrix) != len(children):
            raise RuntimeError("embedding 返回的向量数量与分块数量不一致")
        vector_dim = int(matrix.shape[1]) if len(matrix) else 0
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
                    signature=embedder.signature,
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
                UPDATE documents
                SET status = 'ready', error = NULL, chunk_count = ?, char_count = ?,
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
            conn.execute(
                "UPDATE knowledge_bases SET version = version + 1, updated_at = ? WHERE id = ?",
                (db.now(), kb_id),
            )

        retrieval.invalidate(kb_id)
        store.delete(kb_id, doc_id)
        store.upsert(vector_records)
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
            logger.warning("eval dataset generation failed for %s", document["name"], exc_info=True)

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


def _quality_report(parsed, children) -> dict:
    text = "\n".join(section.text for section in parsed.sections if section.text)
    bad_chars = sum(1 for char in text if char == "\ufffd")
    empty_pages = int(parsed.meta.get("empty_pages") or 0)
    tables = [section.table for section in parsed.sections if section.table is not None]

    warnings: list[str] = []
    if empty_pages:
        warnings.append(f"{empty_pages} 页没有提取到文本")
    if bad_chars:
        warnings.append(f"{bad_chars} 个字符无法识别")

    return {
        "engine": parsed.meta.get("engine", "unknown"),
        "pages": parsed.meta.get("pages"),
        "tables": len(tables),
        "table_rows": sum(len(table.rows) for table in tables),
        "empty_pages": empty_pages,
        "bad_chars": bad_chars,
        "boilerplate_lines": int(parsed.meta.get("boilerplate_lines") or 0),
        "table_continuations": int(parsed.meta.get("table_continuations") or 0),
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

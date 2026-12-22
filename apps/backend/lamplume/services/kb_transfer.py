"""Portable knowledge-base export / import (zip archive)."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import tempfile
import uuid
import zipfile
from pathlib import Path

from .. import db
from ..config import get_settings

logger = logging.getLogger(__name__)

EXPORT_VERSION = 1
MAX_IMPORT_ENTRIES = 5000
MAX_IMPORT_UNCOMPRESSED = 2 * 1024 * 1024 * 1024


def export_kb_archive(kb_id: str) -> Path:
    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    if kb is None:
        raise KeyError(kb_id)

    documents = db.query_all(
        "SELECT * FROM documents WHERE kb_id = ? ORDER BY created_at", (kb_id,)
    )
    conversations = db.query_all(
        "SELECT * FROM conversations WHERE kb_id = ? ORDER BY created_at", (kb_id,)
    )
    conversation_payloads = []
    for conversation in conversations:
        messages = db.query_all(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq",
            (conversation["id"],),
        )
        conversation_payloads.append(
            {
                "id": conversation["id"],
                "title": conversation.get("title") or "",
                "created_at": conversation["created_at"],
                "updated_at": conversation["updated_at"],
                "messages": [
                    {
                        "id": message["id"],
                        "seq": int(message["seq"]),
                        "role": message["role"],
                        "content": message["content"],
                        "meta": db.loads(message.get("meta"), {}),
                        "created_at": message["created_at"],
                    }
                    for message in messages
                ],
            }
        )

    manifest = {
        "version": EXPORT_VERSION,
        "exported_at": db.now(),
        "kb": {
            "name": kb["name"],
            "description": kb.get("description") or "",
            "embedding_provider": kb.get("embedding_provider") or "",
            "embedding_model": kb.get("embedding_model") or "",
        },
        "documents": [
            {
                "id": doc["id"],
                "name": doc["name"],
                "ext": doc["ext"],
                "size": int(doc["size"] or 0),
                "content_hash": doc.get("content_hash") or "",
                "source_path": doc.get("source_path") or "",
                "created_at": doc["created_at"],
                "updated_at": doc["updated_at"],
            }
            for doc in documents
        ],
        "conversations": conversation_payloads,
    }

    handle = tempfile.NamedTemporaryFile(
        prefix="lamplume-export-", suffix=".zip", delete=False
    )
    handle.close()
    target = Path(handle.name)
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
            )
            for doc in documents:
                path = Path(doc["path"])
                if path.exists():
                    archive.write(path, arcname=f"files/{doc['id']}{doc['ext']}")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def _unique_kb_name(base: str) -> str:
    name = (base or "导入的知识库").strip()[:80] or "导入的知识库"
    candidate = name
    counter = 1
    while db.query_one("SELECT id FROM knowledge_bases WHERE name = ?", (candidate,)):
        counter += 1
        suffix = "（导入）" if counter == 2 else f"（导入 {counter - 1}）"
        candidate = f"{name[: 80 - len(suffix)]}{suffix}"
    return candidate


def import_kb_archive(data: bytes) -> dict:
    if not data:
        raise ValueError("导入文件为空")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的知识库导出压缩包") from exc

    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_IMPORT_ENTRIES:
            raise ValueError("压缩包内文件数量过多")
        total_size = sum(item.file_size for item in entries)
        if total_size > MAX_IMPORT_UNCOMPRESSED:
            raise ValueError("压缩包解压后体积过大")
        for item in entries:
            if item.filename.startswith("/") or ".." in Path(item.filename).parts:
                raise ValueError("压缩包包含非法路径")
        try:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError("压缩包缺少有效的 manifest.json") from exc
        if int(manifest.get("version") or 0) != EXPORT_VERSION:
            raise ValueError("不支持的导出文件版本")

        settings = get_settings()
        max_file_bytes = settings.max_upload_mb * 1024 * 1024
        kb_meta = manifest.get("kb") or {}
        kb_id = uuid.uuid4().hex
        timestamp = db.now()
        db.execute(
            "INSERT INTO knowledge_bases (id, name, description, version, created_at, updated_at)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            (
                kb_id,
                _unique_kb_name(str(kb_meta.get("name") or "")),
                str(kb_meta.get("description") or "")[:500],
                timestamp,
                timestamp,
            ),
        )

        pending_ids: list[str] = []
        document_count = 0
        for item in manifest.get("documents") or []:
            ext = str(item.get("ext") or "").lower()
            if not ext.startswith(".") or len(ext) > 12:
                continue
            member = f"files/{item.get('id')}{ext}"
            try:
                info = archive.getinfo(member)
            except KeyError:
                continue
            if info.file_size > max_file_bytes:
                logger.warning("skip oversized imported file %s", member)
                continue
            data_bytes = archive.read(member)
            doc_id = uuid.uuid4().hex
            target = settings.upload_dir / f"{doc_id}{ext}"
            target.write_bytes(data_bytes)
            digest = hashlib.sha256(data_bytes).hexdigest()
            source_path = str(item.get("source_path") or "")
            if not source_path.startswith(("http://", "https://")):
                source_path = ""
            db.execute(
                """
                INSERT INTO documents
                    (id, kb_id, name, path, ext, size, status, error, chunk_count, char_count,
                     content_hash, progress, stage, source_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, 0, 0, ?, 0, '排队中', ?, ?, ?)
                """,
                (
                    doc_id,
                    kb_id,
                    str(item.get("name") or doc_id)[:500],
                    str(target),
                    ext,
                    len(data_bytes),
                    digest,
                    source_path,
                    str(item.get("created_at") or timestamp),
                    timestamp,
                ),
            )
            pending_ids.append(doc_id)
            document_count += 1

        conversation_count = 0
        for conversation in manifest.get("conversations") or []:
            conversation_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO conversations (id, kb_id, title, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    conversation_id,
                    kb_id,
                    str(conversation.get("title") or "")[:200],
                    str(conversation.get("created_at") or timestamp),
                    str(conversation.get("updated_at") or timestamp),
                ),
            )
            conversation_count += 1
            for message in conversation.get("messages") or []:
                db.execute(
                    "INSERT INTO messages (id, conversation_id, seq, role, content, meta, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex,
                        conversation_id,
                        int(message.get("seq") or 0),
                        str(message.get("role") or "user"),
                        str(message.get("content") or ""),
                        json.dumps(message.get("meta") or {}, ensure_ascii=False),
                        str(message.get("created_at") or timestamp),
                    ),
                )

    kb = db.query_one("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,))
    assert kb is not None
    return {
        "kb": kb,
        "documents": document_count,
        "conversations": conversation_count,
        "pending_ids": pending_ids,
    }

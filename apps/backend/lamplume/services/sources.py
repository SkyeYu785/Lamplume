"""External knowledge sources: watched local folders and web pages."""

from __future__ import annotations

import hashlib
import html
import logging
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse

from .. import db
from ..config import get_settings
from . import ingestion
from .parsing import SUPPORTED_EXTENSIONS, detect_extension_from_bytes

logger = logging.getLogger(__name__)

_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def source_payload(row: dict, document_count: int | None = None) -> dict:
    if document_count is None:
        document_count = int(row.get("document_count") or 0)
    return {
        "id": row["id"],
        "kb_id": row["kb_id"],
        "path": row["path"],
        "name": row.get("name") or "",
        "enabled": bool(row.get("enabled", 1)),
        "document_count": document_count,
        "last_scan_at": row.get("last_scan_at"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _source_row(source_id: str) -> dict | None:
    return db.query_one(
        """
        SELECT s.*, (
            SELECT COUNT(*) FROM documents d WHERE d.source_id = s.id
        ) AS document_count
        FROM folder_sources s WHERE s.id = ?
        """,
        (source_id,),
    )


def list_folder_sources(kb_id: str) -> list[dict]:
    rows = db.query_all(
        """
        SELECT s.*, (
            SELECT COUNT(*) FROM documents d WHERE d.source_id = s.id
        ) AS document_count
        FROM folder_sources s WHERE s.kb_id = ? ORDER BY s.created_at
        """,
        (kb_id,),
    )
    return [source_payload(row) for row in rows]


def create_folder_source(kb_id: str, path: str, name: str = "") -> dict:
    raw = Path(path).expanduser()
    try:
        resolved = raw.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"文件夹不存在或无法访问：{path}") from exc
    if not resolved.is_dir():
        raise ValueError(f"不是文件夹：{path}")

    normalized = str(resolved)
    existing = db.query_one(
        "SELECT * FROM folder_sources WHERE kb_id = ? AND path = ?",
        (kb_id, normalized),
    )
    if existing is not None:
        raise ValueError("该文件夹已添加为同步来源")

    source_id = uuid.uuid4().hex
    timestamp = db.now()
    db.execute(
        """
        INSERT INTO folder_sources
            (id, kb_id, path, name, enabled, last_scan_at, created_at, updated_at)
        VALUES (?, ?, ?, ?, 1, NULL, ?, ?)
        """,
        (
            source_id,
            kb_id,
            normalized,
            (name or resolved.name or normalized)[:120],
            timestamp,
            timestamp,
        ),
    )
    row = _source_row(source_id)
    assert row is not None
    return source_payload(row)


def delete_folder_source(source_id: str, remove_documents: bool = True) -> bool:
    source = db.query_one("SELECT * FROM folder_sources WHERE id = ?", (source_id,))
    if source is None:
        return False
    if remove_documents:
        docs = db.query_all("SELECT id FROM documents WHERE source_id = ?", (source_id,))
        for doc in docs:
            ingestion.delete_document(doc["id"])
    db.execute("DELETE FROM folder_sources WHERE id = ?", (source_id,))
    return True


def _is_hidden_relative(relative: Path) -> bool:
    return any(part.startswith(".") for part in relative.parts)


def sync_folder_source(source_id: str) -> dict:
    source = db.query_one("SELECT * FROM folder_sources WHERE id = ?", (source_id,))
    if source is None:
        raise KeyError(source_id)
    root = Path(source["path"])
    if not root.is_dir():
        raise ValueError(f"文件夹不存在或无法访问：{source['path']}")

    kb_id = source["kb_id"]
    settings = get_settings()
    max_bytes = settings.max_upload_mb * 1024 * 1024

    existing_docs = db.query_all(
        "SELECT * FROM documents WHERE source_id = ?", (source_id,)
    )
    by_path = {str(doc.get("source_path") or ""): doc for doc in existing_docs}
    hash_index = {
        str(row["content_hash"]): row
        for row in db.query_all(
            "SELECT id, name, content_hash, source_id FROM documents"
            " WHERE kb_id = ? AND content_hash != '' AND status != 'failed'",
            (kb_id,),
        )
    }

    summary = {
        "added": 0,
        "updated": 0,
        "removed": 0,
        "skipped": 0,
        "errors": [],
        "pending_ids": [],
    }
    seen: set[str] = set()

    candidates: list[tuple[Path, Path]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if _is_hidden_relative(relative):
            continue
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        candidates.append((path, relative))

    for path, relative in candidates:
        rel = relative.as_posix()
        seen.add(rel)
        try:
            if path.stat().st_size > max_bytes:
                summary["skipped"] += 1
                summary["errors"].append(f"{rel}: 超过大小限制（{settings.max_upload_mb}MB）")
                continue
            data = path.read_bytes()
            if not data:
                summary["skipped"] += 1
                continue
            ext = detect_extension_from_bytes(path.name, data)
            if ext not in SUPPORTED_EXTENSIONS:
                summary["skipped"] += 1
                summary["errors"].append(f"{rel}: 不支持的文件类型")
                continue
            digest = hashlib.sha256(data).hexdigest()
            existing = by_path.get(rel)
            if existing is not None:
                status = existing.get("status")
                healthy = status == "ready" or (
                    status in {"pending", "processing", "indexed"}
                    and not existing.get("error")
                )
                if (
                    existing.get("content_hash") == digest
                    and existing.get("ext") == ext
                    and healthy
                ):
                    summary["skipped"] += 1
                    continue
                doc_id = existing["id"]
                target = settings.upload_dir / f"{doc_id}{ext}"
                if Path(existing["path"]) != target:
                    Path(existing["path"]).unlink(missing_ok=True)
                target.write_bytes(data)
                db.execute(
                    """
                    UPDATE documents
                    SET name = ?, path = ?, ext = ?, size = ?, content_hash = ?,
                        status = 'pending', error = NULL, chunk_count = 0, char_count = 0,
                        parser_version = '', progress = 0, stage = '排队中', updated_at = ?
                    WHERE id = ?
                    """,
                    (rel, str(target), ext, len(data), digest, db.now(), doc_id),
                )
                old_hash = str(existing.get("content_hash") or "")
                if old_hash:
                    hash_index.pop(old_hash, None)
                hash_index[digest] = existing
                summary["updated"] += 1
                summary["pending_ids"].append(doc_id)
                continue

            other = hash_index.get(digest)
            if other is not None and str(other.get("source_id") or "") != source_id:
                summary["skipped"] += 1
                continue

            doc_id = uuid.uuid4().hex
            target = settings.upload_dir / f"{doc_id}{ext}"
            target.write_bytes(data)
            timestamp = db.now()
            db.execute(
                """
                INSERT INTO documents
                    (id, kb_id, name, path, ext, size, status, error, chunk_count, char_count,
                     content_hash, progress, stage, source_id, source_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, 0, 0, ?, 0, '排队中', ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    kb_id,
                    rel,
                    str(target),
                    ext,
                    len(data),
                    digest,
                    source_id,
                    rel,
                    timestamp,
                    timestamp,
                ),
            )
            hash_index[digest] = {"id": doc_id, "name": rel, "content_hash": digest}
            summary["added"] += 1
            summary["pending_ids"].append(doc_id)
        except OSError as exc:
            summary["errors"].append(f"{rel}: {exc}")

    for rel, doc in by_path.items():
        if rel and rel not in seen:
            if ingestion.delete_document(doc["id"]):
                summary["removed"] += 1

    timestamp = db.now()
    db.execute(
        "UPDATE folder_sources SET last_scan_at = ?, updated_at = ? WHERE id = ?",
        (timestamp, timestamp, source_id),
    )
    row = _source_row(source_id)
    summary["source"] = source_payload(row) if row is not None else None
    return summary


def import_url(kb_id: str, url: str, name: str = "") -> dict:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("请输入有效的 http/https 网页地址")

    import httpx

    settings = get_settings()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": "Lamplume/1.0"},
        ) as client:
            response = client.get(parsed.geturl())
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ValueError(f"网页抓取失败：{exc}") from exc

    data = response.content or b""
    if not data:
        raise ValueError("网页内容为空")
    if len(data) > max_bytes:
        raise ValueError(f"网页内容超过大小限制（{settings.max_upload_mb}MB）")

    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    filename = Path(parsed.path).name or "webpage"
    ext = detect_extension_from_bytes(filename, data)
    if ext not in SUPPORTED_EXTENSIONS:
        fallback = {
            "text/html": ".html",
            "application/xhtml+xml": ".html",
            "application/pdf": ".pdf",
            "text/plain": ".txt",
            "application/json": ".json",
        }.get(content_type)
        ext = fallback or ""
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"无法识别网页内容类型（{content_type or '未知'}）")

    title = ""
    if ext in {".html", ".htm"}:
        match = _TITLE_RE.search(data)
        if match:
            title = html.unescape(
                match.group(1).decode("utf-8", errors="ignore")
            )
            title = " ".join(title.split())[:120]

    display_name = (
        name.strip()
        or title
        or filename
        or parsed.netloc
    )[:200]
    digest = hashlib.sha256(data).hexdigest()
    duplicate = db.query_one(
        "SELECT id, name FROM documents"
        " WHERE kb_id = ? AND content_hash = ? AND status != 'failed' LIMIT 1",
        (kb_id, digest),
    )
    if duplicate is not None:
        raise ValueError(f"内容重复：与已有文档「{duplicate['name']}」相同")

    doc_id = uuid.uuid4().hex
    target = settings.upload_dir / f"{doc_id}{ext}"
    target.write_bytes(data)
    timestamp = db.now()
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
            display_name,
            str(target),
            ext,
            len(data),
            digest,
            parsed.geturl(),
            timestamp,
            timestamp,
        ),
    )
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    assert row is not None
    return row


def sync_all_folder_sources() -> list[str]:
    pending: list[str] = []
    rows = db.query_all("SELECT id FROM folder_sources WHERE enabled = 1 ORDER BY created_at")
    for row in rows:
        try:
            summary = sync_folder_source(row["id"])
            pending.extend(summary.pop("pending_ids", []))
        except Exception:  # noqa: BLE001 - one broken folder must not block others
            logger.warning("folder source sync failed for %s", row["id"], exc_info=True)
    return pending


def start_startup_folder_sync() -> threading.Thread:
    def _run() -> None:
        try:
            pending = sync_all_folder_sources()
            for doc_id in pending:
                try:
                    ingestion.process_document(doc_id)
                except Exception:  # noqa: BLE001
                    logger.warning("folder document processing failed for %s", doc_id, exc_info=True)
        except Exception:  # noqa: BLE001
            logger.warning("startup folder sync failed", exc_info=True)

    thread = threading.Thread(target=_run, name="lamplume-folder-sync", daemon=True)
    thread.start()
    return thread

"""External knowledge sources: watched local folders and web pages."""

from __future__ import annotations

import hashlib
import html
import io
import json
import ipaddress
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Mapping
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from .. import db
from ..config import get_settings
from . import ingestion
from .parser_core import decode_html_bytes, decode_text
from .parsing import SUPPORTED_EXTENSIONS, detect_extension_from_bytes

logger = logging.getLogger(__name__)

_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_MAX_REDIRECTS = 5

SYNC_TRIGGERS = {"manual", "startup", "scheduled", "watch"}
AUTOMATIC_SYNC_TRIGGERS = {"startup", "scheduled", "watch"}

# One sync (scan + document processing) at a time keeps CPU/embedding load
# predictable; an RLock lets a job hold it across scan and processing.
_SYNC_EXECUTION_LOCK = threading.RLock()
# Serializes "check active job + insert new job" across manual and scheduled triggers.
_JOB_CREATE_LOCK = threading.Lock()

# Automatic sync refuses to delete a large fraction of a source in one pass;
# this protects against partially mounted drives or interrupted directory scans.
_AUTO_DELETE_MIN_COUNT = 5
_AUTO_DELETE_RATIO = 0.2


def _is_public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_host_addresses(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析主机名：{host}") from exc
    return [str(info[4][0]) for info in infos]


def _validate_public_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("请输入有效的 http/https 网页地址")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("请输入有效的 http/https 网页地址")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("请输入有效的 http/https 网页地址") from exc
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        addresses = _resolve_host_addresses(host, port)
    if not addresses:
        raise ValueError(f"无法解析主机名：{host}")
    for address in addresses:
        if not _is_public_ip(address):
            raise ValueError("出于安全考虑，不允许访问本机、内网或保留地址")
    return parsed.geturl()


def _download_limited(
    client,
    url: str,
    max_bytes: int,
    *,
    label: str = "网页内容",
) -> tuple[bytes, Mapping[str, str], str]:
    """Download with SSRF validation, redirect checks and a streaming size cap."""
    current = _validate_public_url(url)
    limit_mb = max(1, max_bytes // (1024 * 1024))
    for _ in range(_MAX_REDIRECTS + 1):
        with client.stream("GET", current) as response:
            status = getattr(response, "status_code", 200)
            headers = response.headers or {}
            if status in {301, 302, 303, 307, 308}:
                location = headers.get("location")
                if not location:
                    raise ValueError("网页重定向缺少目标地址")
                current = _validate_public_url(urljoin(current, location))
                continue
            response.raise_for_status()
            content_length = headers.get("content-length")
            if content_length:
                try:
                    declared = int(content_length)
                except (TypeError, ValueError):
                    declared = 0
                if declared > max_bytes:
                    raise ValueError(f"{label}超过大小限制（{limit_mb}MB）")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"{label}超过大小限制（{limit_mb}MB）")
                chunks.append(chunk)
            return b"".join(chunks), headers, current
    raise ValueError("网页重定向次数过多")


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
        "next_scan_at": None,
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


_MAX_DIRECTORY_ENTRIES = 500


def _directory_roots() -> list[dict[str, str]]:
    if sys.platform == "win32":
        try:
            import ctypes

            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        except (AttributeError, OSError):
            bitmask = 0
        roots: list[dict[str, str]] = []
        if bitmask:
            for index in range(26):
                if bitmask & (1 << index):
                    drive = f"{chr(ord('A') + index)}:\\"
                    roots.append({"name": drive, "path": drive})
        if roots:
            return roots
    return [{"name": os.sep, "path": os.sep}]


def list_directories(path: str = "") -> dict:
    """List sub-directories of ``path`` on the host running the service.

    An empty ``path`` starts from the user's home directory.  Only directory
    names are returned; hidden entries (dot-prefixed) and unreadable ones are
    skipped.
    """
    raw = (path or "").strip()
    if raw:
        try:
            current = Path(raw).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"文件夹不存在或无法访问：{raw}") from exc
        if not current.is_dir():
            raise ValueError(f"不是文件夹：{raw}")
    else:
        current = Path.home().resolve()

    directories: list[dict[str, str]] = []
    try:
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                directories.append({"name": entry.name, "path": str(current / entry.name)})
    except OSError as exc:
        raise ValueError(f"无法读取文件夹：{current}") from exc
    directories.sort(key=lambda item: item["name"].lower())
    truncated = len(directories) > _MAX_DIRECTORY_ENTRIES
    parent_path = current.parent
    return {
        "path": str(current),
        "parent": None if parent_path == current else str(parent_path),
        "home": str(Path.home()),
        "roots": _directory_roots(),
        "directories": directories[:_MAX_DIRECTORY_ENTRIES],
        "truncated": truncated,
    }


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


def recover_interrupted_sync_jobs() -> int:
    """Mark folder sync jobs interrupted by a restart as failed (retryable)."""
    timestamp = db.now()
    return db.execute(
        "UPDATE folder_sync_jobs SET status = 'failed', error = ?, finished_at = ?,"
        " updated_at = ? WHERE status IN ('queued', 'running')",
        ("服务重启中断，可重试", timestamp, timestamp),
    )


def active_folder_sync_job(source_id: str) -> dict | None:
    return db.query_one(
        "SELECT * FROM folder_sync_jobs WHERE source_id = ?"
        " AND status IN ('queued', 'running')"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (source_id,),
    )


def latest_folder_sync_job(source_id: str) -> dict | None:
    return db.query_one(
        "SELECT * FROM folder_sync_jobs WHERE source_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (source_id,),
    )


def create_folder_sync_job(source_id: str, *, trigger: str = "manual") -> dict:
    if trigger not in SYNC_TRIGGERS:
        trigger = "manual"
    source = db.query_one("SELECT * FROM folder_sources WHERE id = ?", (source_id,))
    if source is None:
        raise KeyError(source_id)
    job_id = uuid.uuid4().hex
    timestamp = db.now()
    db.execute(
        """
        INSERT INTO folder_sync_jobs
            (id, source_id, kb_id, status, trigger, progress, processed, total,
             added, updated, removed, skipped, errors, error, cancel_requested,
             started_at, finished_at, created_at, updated_at)
        VALUES (?, ?, ?, 'queued', ?, 0, 0, 0, 0, 0, 0, 0, '[]', NULL, 0, NULL, NULL, ?, ?)
        """,
        (job_id, source_id, source["kb_id"], trigger, timestamp, timestamp),
    )
    row = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job_id,))
    assert row is not None
    return row


def begin_folder_sync_job(source_id: str, *, trigger: str = "manual") -> dict | None:
    """Atomically create a sync job unless the source already has an active one."""
    with _JOB_CREATE_LOCK:
        if active_folder_sync_job(source_id) is not None:
            return None
        return create_folder_sync_job(source_id, trigger=trigger)


def cancel_folder_sync_job(source_id: str) -> dict | None:
    job = active_folder_sync_job(source_id)
    if job is None:
        return None
    timestamp = db.now()
    db.execute(
        "UPDATE folder_sync_jobs SET cancel_requested = 1, updated_at = ? WHERE id = ?",
        (timestamp, job["id"]),
    )
    # A job that has not started yet can be cancelled immediately.
    db.execute(
        "UPDATE folder_sync_jobs SET status = 'cancelled', finished_at = ?, updated_at = ?"
        " WHERE id = ? AND status = 'queued'",
        (timestamp, timestamp, job["id"]),
    )
    return db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job["id"],))


def _sync_job_cancel_requested(job_id: str) -> bool:
    row = db.query_one(
        "SELECT status, cancel_requested FROM folder_sync_jobs WHERE id = ?", (job_id,)
    )
    if row is None:
        return True
    return bool(row["cancel_requested"]) or row["status"] == "cancelled"


def update_folder_source(
    source_id: str, *, name: str | None = None, enabled: bool | None = None
) -> dict | None:
    existing = db.query_one("SELECT * FROM folder_sources WHERE id = ?", (source_id,))
    if existing is None:
        return None
    updates: list[str] = []
    params: list[object] = []
    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("名称不能为空")
        updates.append("name = ?")
        params.append(cleaned[:120])
    if enabled is not None:
        updates.append("enabled = ?")
        params.append(1 if enabled else 0)
    if updates:
        updates.append("updated_at = ?")
        params.append(db.now())
        params.append(source_id)
        db.execute(
            f"UPDATE folder_sources SET {', '.join(updates)} WHERE id = ?", params
        )
    row = _source_row(source_id)
    return source_payload(row) if row is not None else None


def _finish_sync_job(
    job_id: str | None,
    status: str,
    *,
    processed: int,
    total: int,
    summary: dict,
    error: str | None = None,
) -> None:
    if not job_id:
        return
    timestamp = db.now()
    progress = 100 if status == "done" else (
        int(processed * 100 / total) if total > 0 else 0
    )
    db.execute(
        "UPDATE folder_sync_jobs SET status = ?, stage = '', progress = ?, processed = ?,"
        " total = ?, added = ?, updated = ?, removed = ?, skipped = ?, errors = ?,"
        " error = ?, finished_at = ?, updated_at = ? WHERE id = ?",
        (
            status,
            progress,
            processed,
            total,
            summary["added"],
            summary["updated"],
            summary["removed"],
            summary["skipped"],
            json.dumps(summary["errors"], ensure_ascii=False),
            error,
            timestamp,
            timestamp,
            job_id,
        ),
    )


def sync_folder_source(source_id: str, *, job_id: str | None = None) -> dict:
    with _SYNC_EXECUTION_LOCK:
        return _sync_folder_source_impl(source_id, job_id=job_id)


def _sync_folder_source_impl(source_id: str, *, job_id: str | None = None) -> dict:
    source = db.query_one("SELECT * FROM folder_sources WHERE id = ?", (source_id,))
    if source is None:
        raise KeyError(source_id)
    root = Path(source["path"])
    if not root.is_dir():
        raise ValueError(f"文件夹不存在或无法访问：{source['path']}")
    trigger = "manual"
    if job_id:
        job_row = db.query_one(
            "SELECT trigger FROM folder_sync_jobs WHERE id = ?", (job_id,)
        )
        trigger = str((job_row or {}).get("trigger") or "manual")

    summary: dict = {
        "added": 0,
        "updated": 0,
        "removed": 0,
        "skipped": 0,
        "errors": [],
        "pending_ids": [],
        "total": 0,
        "cancelled": False,
    }
    if job_id:
        timestamp = db.now()
        claimed = db.execute(
            "UPDATE folder_sync_jobs SET status = 'running', stage = 'scanning',"
            " started_at = ?, updated_at = ?"
            " WHERE id = ? AND status = 'queued'",
            (timestamp, timestamp, job_id),
        )
        if not claimed:
            summary["cancelled"] = True
            row = _source_row(source_id)
            summary["source"] = source_payload(row) if row is not None else None
            return summary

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
            " WHERE kb_id = ? AND content_hash != '' AND status NOT IN ('failed', 'cancelled')",
            (kb_id,),
        )
    }
    seen: set[str] = set()

    def cancelled() -> bool:
        return bool(job_id and _sync_job_cancel_requested(job_id))

    candidates: list[tuple[Path, Path]] = []
    scan_complete = True
    try:
        for path in root.rglob("*"):
            if cancelled():
                summary["cancelled"] = True
                break
            try:
                if not path.is_file() or path.is_symlink():
                    continue
                relative = path.relative_to(root)
                if _is_hidden_relative(relative):
                    continue
                if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                candidates.append((path, relative))
            except OSError as exc:
                scan_complete = False
                summary["errors"].append(f"{path.name}: {exc}")
    except OSError as exc:
        scan_complete = False
        summary["errors"].append(str(exc))

    candidates.sort(key=lambda item: item[1].as_posix())
    summary["total"] = len(candidates)
    if job_id:
        db.execute(
            "UPDATE folder_sync_jobs SET total = ?, progress = 0, processed = 0,"
            " updated_at = ? WHERE id = ?",
            (len(candidates), db.now(), job_id),
        )

    processed = 0
    if not summary["cancelled"]:
        for index, (path, relative) in enumerate(candidates, start=1):
            if cancelled():
                summary["cancelled"] = True
                break
            processed = index
            rel = relative.as_posix()
            seen.add(rel)
            try:
                stat = path.stat()
                if stat.st_size > max_bytes:
                    summary["skipped"] += 1
                    summary["errors"].append(f"{rel}: 超过大小限制（{settings.max_upload_mb}MB）")
                    continue
                mtime_ns = int(stat.st_mtime_ns)
                existing = by_path.get(rel)
                if existing is not None:
                    status = existing.get("status")
                    healthy = status == "ready" or (
                        status in {"pending", "processing", "indexed"}
                        and not existing.get("error")
                    )
                    same_meta = (
                        int(existing.get("source_mtime_ns") or 0) == mtime_ns
                        and int(existing.get("size") or 0) == stat.st_size
                    )
                    # Fast path for periodic scans: unchanged mtime+size avoids
                    # reading and hashing the whole file.
                    if same_meta and healthy:
                        summary["skipped"] += 1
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
                        db.execute(
                            "UPDATE documents SET source_mtime_ns = ?, size = ? WHERE id = ?",
                            (mtime_ns, stat.st_size, existing["id"]),
                        )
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
                            source_mtime_ns = ?, status = 'pending', error = NULL,
                            chunk_count = 0, char_count = 0, parser_version = '',
                            progress = 0, stage = '排队中', updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            rel,
                            str(target),
                            ext,
                            len(data),
                            digest,
                            mtime_ns,
                            db.now(),
                            doc_id,
                        ),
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
                         content_hash, source_mtime_ns, progress, stage, source_id, source_path,
                         created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, 0, 0, ?, ?, 0, '排队中', ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        kb_id,
                        rel,
                        str(target),
                        ext,
                        len(data),
                        digest,
                        mtime_ns,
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
                scan_complete = False
                summary["errors"].append(f"{rel}: {exc}")
            finally:
                if job_id:
                    total = len(candidates)
                    progress = int(index * 100 / total) if total else 100
                    db.execute(
                        "UPDATE folder_sync_jobs SET processed = ?, progress = ?, added = ?,"
                        " updated = ?, removed = ?, skipped = ?, errors = ?, updated_at = ?"
                        " WHERE id = ?",
                        (
                            index,
                            progress,
                            summary["added"],
                            summary["updated"],
                            summary["removed"],
                            summary["skipped"],
                            json.dumps(summary["errors"], ensure_ascii=False),
                            db.now(),
                            job_id,
                        ),
                    )

    if not summary["cancelled"]:
        missing = [
            (rel, doc)
            for rel, doc in by_path.items()
            if rel and rel not in seen
        ]
        if missing:
            skip_delete_reason = ""
            if not scan_complete:
                skip_delete_reason = "文件夹扫描不完整，已跳过删除可能已移除的文档"
            elif (
                trigger in AUTOMATIC_SYNC_TRIGGERS
                and len(missing) > _AUTO_DELETE_MIN_COUNT
                and len(missing) > len(by_path) * _AUTO_DELETE_RATIO
            ):
                skip_delete_reason = (
                    f"检测到 {len(missing)} 篇文档可能已删除，已跳过自动删除以防误删，"
                    "请手动同步确认"
                )
            if skip_delete_reason:
                summary["errors"].append(skip_delete_reason)
            else:
                for _rel, doc in missing:
                    if ingestion.delete_document(doc["id"]):
                        summary["removed"] += 1

        timestamp = db.now()
        db.execute(
            "UPDATE folder_sources SET last_scan_at = ?, updated_at = ? WHERE id = ?",
            (timestamp, timestamp, source_id),
        )
        summary["deferred"] = bool(job_id and summary["pending_ids"])
        if job_id and summary["pending_ids"]:
            # Keep the job running while documents are parsed and embedded.
            db.execute(
                "UPDATE folder_sync_jobs SET stage = 'processing', processing_total = ?,"
                " processing_done = 0, progress = 0, processed = ?, added = ?, updated = ?,"
                " removed = ?, skipped = ?, errors = ?, updated_at = ? WHERE id = ?",
                (
                    len(summary["pending_ids"]),
                    processed,
                    summary["added"],
                    summary["updated"],
                    summary["removed"],
                    summary["skipped"],
                    json.dumps(summary["errors"], ensure_ascii=False),
                    timestamp,
                    job_id,
                ),
            )
        else:
            _finish_sync_job(
                job_id,
                "done",
                processed=processed,
                total=len(candidates),
                summary=summary,
            )
    else:
        _finish_sync_job(
            job_id,
            "cancelled",
            processed=processed,
            total=len(candidates),
            summary=summary,
            error="用户取消同步",
        )

    row = _source_row(source_id)
    summary["source"] = source_payload(row) if row is not None else None
    summary["scan_complete"] = scan_complete
    return summary


def run_folder_sync_job(source_id: str, job_id: str) -> None:
    """Background runner for an asynchronous folder sync job.

    The job stays ``running`` until the scan has finished and every newly
    created/updated document has been parsed and embedded.
    """
    try:
        with _SYNC_EXECUTION_LOCK:
            try:
                summary = _sync_folder_source_impl(source_id, job_id=job_id)
            except Exception as exc:  # noqa: BLE001 - surfaced on the job record
                logger.warning("folder sync job %s failed: %s", job_id, exc)
                timestamp = db.now()
                db.execute(
                    "UPDATE folder_sync_jobs SET status = 'failed', stage = '', error = ?,"
                    " finished_at = ?, updated_at = ?"
                    " WHERE id = ? AND status IN ('queued', 'running')",
                    (str(exc)[:1000], timestamp, timestamp, job_id),
                )
                return
            if summary.get("cancelled"):
                return
            pending_ids = list(summary.get("pending_ids", []))
            total = int(summary.get("total") or 0)
            if pending_ids and job_id:
                total_processing = len(pending_ids)
                done = 0
                for index, doc_id in enumerate(pending_ids):
                    if _sync_job_cancel_requested(job_id):
                        # The scan already created/updated these documents; mark
                        # unprocessed ones cancelled so the next sync retries them.
                        timestamp = db.now()
                        for remaining_id in pending_ids[index:]:
                            db.execute(
                                "UPDATE documents SET status = 'cancelled', error = NULL,"
                                " progress = 0, stage = '', updated_at = ?"
                                " WHERE id = ? AND status IN ('pending', 'processing')",
                                (timestamp, remaining_id),
                            )
                        _finish_sync_job(
                            job_id,
                            "cancelled",
                            processed=total,
                            total=total,
                            summary=summary,
                            error="用户取消同步",
                        )
                        return
                    try:
                        ingestion.process_document(doc_id)
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "folder document processing failed for %s", doc_id, exc_info=True
                        )
                    done += 1
                    progress = int(done * 100 / total_processing) if total_processing else 100
                    db.execute(
                        "UPDATE folder_sync_jobs SET processing_done = ?, progress = ?,"
                        " updated_at = ? WHERE id = ?",
                        (done, progress, db.now(), job_id),
                    )
            if job_id and summary.get("deferred"):
                _finish_sync_job(
                    job_id,
                    "done",
                    processed=total,
                    total=total,
                    summary=summary,
                )
    finally:
        try:
            from . import folder_sync_scheduler

            folder_sync_scheduler.notify()
        except Exception:  # noqa: BLE001
            pass


_MAX_OCR_IMAGES = 6
_MAX_OCR_IMAGE_BYTES = 8 * 1024 * 1024
_MIN_OCR_IMAGE_WIDTH = 120
_MIN_OCR_IMAGE_HEIGHT = 40


class _ImageTagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[tuple[str, dict[str, str | None]]] = []
        self._skip_tag: str | None = None
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skip_tag is not None:
            if tag == self._skip_tag:
                self._skip_depth += 1
            return
        if tag in {"nav", "footer", "aside"}:
            self._skip_tag = tag
            self._skip_depth = 1
            return
        if tag != "img":
            return
        values = dict(attrs)
        alt = (values.get("alt") or "").strip()
        src = (values.get("src") or "").strip()
        if not alt or not src or src.startswith("data:"):
            return
        if str(values.get("aria-hidden") or "").strip().lower() == "true":
            return
        if "data-lamplume-ocr" in values:
            return
        raw = self.get_starttag_text()
        if raw:
            self.images.append((raw, values))

    def handle_endtag(self, tag: str) -> None:
        if self._skip_tag is None or tag.lower() != self._skip_tag:
            return
        self._skip_depth -= 1
        if self._skip_depth <= 0:
            self._skip_tag = None
            self._skip_depth = 0


def _enrich_html_with_ocr(data: bytes, base_url: str, settings) -> bytes:
    """OCR text-bearing content images and attach their text to the saved HTML."""
    from PIL import Image

    from .ocr import ocr_available, ocr_image

    if settings.ocr_mode == "off" or not ocr_available():
        return data
    text = decode_text(data)
    collector = _ImageTagCollector()
    try:
        collector.feed(text)
        collector.close()
    except Exception:  # noqa: BLE001 - malformed HTML should not block import
        return data
    if not collector.images:
        return data

    replacements: list[tuple[str, str]] = []
    seen: set[str] = set()
    with httpx.Client(
        follow_redirects=False,
        timeout=10.0,
        headers={"User-Agent": "Lamplume/1.0"},
    ) as client:
        for raw, values in collector.images:
            if len(replacements) >= _MAX_OCR_IMAGES:
                break
            src = (values.get("src") or "").strip()
            image_url = urljoin(base_url, src)
            if image_url in seen:
                continue
            seen.add(image_url)
            try:
                content, headers, _ = _download_limited(
                    client, image_url, _MAX_OCR_IMAGE_BYTES, label="图片"
                )
                content_type = (headers.get("content-type") or "").lower()
            except Exception as exc:  # noqa: BLE001 - best-effort image enrichment
                logger.info("skip OCR for %s: %s", image_url, exc)
                continue
            if not content:
                continue
            if content_type and not content_type.startswith("image/"):
                continue
            try:
                with Image.open(io.BytesIO(content)) as image:
                    width, height = image.size
                    if width < _MIN_OCR_IMAGE_WIDTH or height < _MIN_OCR_IMAGE_HEIGHT:
                        continue
                    ocr_text = ocr_image(image, lang=settings.ocr_lang)
            except Exception as exc:  # noqa: BLE001 - skip unreadable images
                logger.info("OCR failed for %s: %s", image_url, exc)
                continue
            if not ocr_text:
                continue
            ocr_text = re.sub(r"[，,]\s*$", "。", ocr_text)
            ocr_length = len(re.sub(r"[\W_]+", "", ocr_text))
            alt_length = len(re.sub(r"[\W_]+", "", values.get("alt") or ""))
            if ocr_length < max(16, int(alt_length * 1.5)):
                continue
            escaped = html.escape(ocr_text, quote=True).replace("\n", "&#10;")
            stripped = raw.strip()
            if stripped.endswith("/>"):
                new_tag = f'{stripped[:-2].rstrip()} data-lamplume-ocr="{escaped}" />'
            elif stripped.endswith(">"):
                new_tag = f'{stripped[:-1].rstrip()} data-lamplume-ocr="{escaped}">'
            else:
                continue
            replacements.append((raw, new_tag))
    if not replacements:
        return data
    enriched = text
    for raw, new_tag in replacements:
        enriched = enriched.replace(raw, new_tag, 1)
    return enriched.encode("utf-8")


_MIN_STATIC_HTML_CHARS = 80


def _find_headless_browser() -> str | None:
    for name in (
        "msedge",
        "microsoft-edge",
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
    ):
        path = shutil.which(name)
        if path:
            return path
    roots = (
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("LOCALAPPDATA"),
    )
    relative_paths = (
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Google", "Chrome", "Application", "chrome.exe"),
    )
    for root in roots:
        if not root:
            continue
        for relative in relative_paths:
            candidate = os.path.join(root, *relative)
            if os.path.isfile(candidate):
                return candidate
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def _render_with_headless_browser(url: str, timeout: float = 30.0) -> bytes | None:
    browser = _find_headless_browser()
    if not browser:
        return None
    try:
        _validate_public_url(url)
    except ValueError:
        return None
    with tempfile.TemporaryDirectory(prefix="lamplume-render-") as profile:
        command = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
        ]
        if (
            sys.platform.startswith("linux")
            and hasattr(os, "geteuid")
            and os.geteuid() == 0
        ):
            command.append("--no-sandbox")
        command.extend(
            [
                f"--user-data-dir={profile}",
                "--virtual-time-budget=5000",
                "--dump-dom",
                url,
            ]
        )
        try:
            result = subprocess.run(command, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.info("headless render failed for %s: %s", url, exc)
            return None
    if result.returncode != 0:
        logger.info("headless render exited %s for %s", result.returncode, url)
        return None
    output = result.stdout or b""
    return output if output.strip() else None


def _static_html_text_length(data: bytes) -> int:
    from .html_doc import parse_html_text

    try:
        parsed = parse_html_text(decode_html_bytes(data))
    except Exception:  # noqa: BLE001 - only used as a fallback heuristic
        return 0
    chars = 0
    for section in parsed.sections:
        if section.table is not None:
            chars += len(section.table.title)
            chars += sum(len(cell) for row in section.table.rows for cell in row)
        else:
            chars += len(re.sub(r"\s+", "", section.text or ""))
    return chars


def import_url(kb_id: str, url: str, name: str = "") -> dict:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("请输入有效的 http/https 网页地址")

    settings = get_settings()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    try:
        with httpx.Client(
            follow_redirects=False,
            timeout=20.0,
            headers={"User-Agent": "Lamplume/1.0"},
        ) as client:
            data, headers, final_url = _download_limited(client, url, max_bytes)
    except httpx.HTTPError as exc:
        raise ValueError(f"网页抓取失败：{exc}") from exc

    if not data:
        raise ValueError("网页内容为空")

    content_type = (headers.get("content-type") or "").split(";")[0].strip().lower()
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

    if ext in {".html", ".htm"}:
        if b"<script" in data.lower() and _static_html_text_length(data) < _MIN_STATIC_HTML_CHARS:
            rendered = _render_with_headless_browser(final_url)
            if rendered and _static_html_text_length(rendered) > _MIN_STATIC_HTML_CHARS:
                data = rendered
        try:
            data = _enrich_html_with_ocr(data, final_url, settings)
        except Exception as exc:  # noqa: BLE001 - OCR is best effort
            logger.info("URL image OCR enrichment failed: %s", exc)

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
        " WHERE kb_id = ? AND content_hash = ?"
        " AND status NOT IN ('failed', 'cancelled') LIMIT 1",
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

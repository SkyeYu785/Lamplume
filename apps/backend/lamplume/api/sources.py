"""Folder sync sources and web URL import."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException

from .. import db
from ..config import get_settings
from ..models import (
    DirectoryListing,
    DocumentOut,
    FolderAutoSyncInfo,
    FolderSourceCreate,
    FolderSourceOut,
    FolderSourceUpdate,
    FolderSyncJob,
    FolderSyncResponse,
    UrlImportRequest,
)
from ..services import folder_sync_scheduler, ingestion, sources
from .serializers import document_payload, get_kb_or_404

router = APIRouter(tags=["sources"])


def _process_pending(background: BackgroundTasks, pending_ids: list[str]) -> None:
    for doc_id in pending_ids:
        background.add_task(ingestion.process_document, doc_id)


def _decorate_source(source: dict | None) -> dict | None:
    if source is None:
        return None
    if source.get("enabled"):
        source["next_scan_at"] = folder_sync_scheduler.next_scan_at(str(source["id"]))
    return source


@router.get("/fs/directories", response_model=DirectoryListing)
def browse_directories(path: str = "") -> dict:
    try:
        return sources.list_directories(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/sources/auto-sync", response_model=FolderAutoSyncInfo)
def auto_sync_info() -> dict:
    settings = get_settings()
    return {
        "enabled": settings.folder_sync_auto_enabled,
        "interval_minutes": settings.folder_sync_interval_minutes,
    }


@router.get(
    "/knowledge-bases/{kb_id}/sources",
    response_model=list[FolderSourceOut],
)
def list_sources(kb_id: str) -> list[dict]:
    get_kb_or_404(kb_id)
    return [_decorate_source(item) for item in sources.list_folder_sources(kb_id)]


@router.post(
    "/knowledge-bases/{kb_id}/sources",
    response_model=FolderSourceOut,
    status_code=201,
)
def create_source(
    kb_id: str,
    payload: FolderSourceCreate,
    background: BackgroundTasks,
) -> dict:
    get_kb_or_404(kb_id)
    try:
        source = sources.create_folder_source(kb_id, payload.path, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        summary = sources.sync_folder_source(source["id"])
        _process_pending(background, summary.pop("pending_ids", []))
        source = summary.get("source") or source
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    folder_sync_scheduler.notify()
    return _decorate_source(source)


def _sync_job_payload(row: dict | None, source_id: str) -> dict:
    if row is None:
        return {
            "source_id": source_id,
            "kb_id": "",
            "status": "idle",
            "trigger": "",
            "stage": "",
            "progress": 0,
            "processed": 0,
            "total": 0,
            "processing_total": 0,
            "processing_done": 0,
            "added": 0,
            "updated": 0,
            "removed": 0,
            "skipped": 0,
            "errors": [],
            "error": None,
            "cancel_requested": False,
            "started_at": None,
            "finished_at": None,
            "updated_at": None,
        }
    return {
        "source_id": row["source_id"],
        "kb_id": row.get("kb_id") or "",
        "status": row["status"],
        "trigger": row.get("trigger") or "manual",
        "stage": row.get("stage") or "",
        "progress": int(row.get("progress") or 0),
        "processed": int(row.get("processed") or 0),
        "total": int(row.get("total") or 0),
        "processing_total": int(row.get("processing_total") or 0),
        "processing_done": int(row.get("processing_done") or 0),
        "added": int(row.get("added") or 0),
        "updated": int(row.get("updated") or 0),
        "removed": int(row.get("removed") or 0),
        "skipped": int(row.get("skipped") or 0),
        "errors": db.loads(row.get("errors"), []),
        "error": row.get("error"),
        "cancel_requested": bool(row.get("cancel_requested")),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "updated_at": row.get("updated_at"),
    }


@router.get("/sources/{source_id}/sync", response_model=FolderSyncJob)
@router.get("/sources/{source_id}/sync/status", response_model=FolderSyncJob, include_in_schema=False)
def get_sync_job(source_id: str) -> dict:
    if db.query_one("SELECT id FROM folder_sources WHERE id = ?", (source_id,)) is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    return _sync_job_payload(sources.latest_folder_sync_job(source_id), source_id)


@router.post("/sources/{source_id}/sync-jobs", response_model=FolderSyncJob, status_code=202)
def start_sync_job(source_id: str, background: BackgroundTasks) -> dict:
    if db.query_one("SELECT id FROM folder_sources WHERE id = ?", (source_id,)) is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    job = sources.begin_folder_sync_job(source_id, trigger="manual")
    if job is None:
        raise HTTPException(status_code=409, detail="该文件夹正在同步中，请等待完成或取消")
    background.add_task(sources.run_folder_sync_job, source_id, job["id"])
    return _sync_job_payload(job, source_id)


@router.post("/sources/{source_id}/sync/cancel", response_model=FolderSyncJob)
def cancel_sync_job(source_id: str) -> dict:
    if db.query_one("SELECT id FROM folder_sources WHERE id = ?", (source_id,)) is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    job = sources.cancel_folder_sync_job(source_id)
    if job is None:
        latest = sources.latest_folder_sync_job(source_id)
        if latest is not None and latest["status"] == "cancelled":
            return _sync_job_payload(latest, source_id)
        raise HTTPException(status_code=409, detail="当前没有正在进行的同步任务")
    return _sync_job_payload(job, source_id)


@router.patch("/sources/{source_id}", response_model=FolderSourceOut)
def update_source(source_id: str, payload: FolderSourceUpdate) -> dict:
    try:
        updated = sources.update_folder_source(
            source_id, name=payload.name, enabled=payload.enabled
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    folder_sync_scheduler.notify()
    return _decorate_source(updated)


@router.post("/sources/{source_id}/sync", response_model=FolderSyncResponse)
def sync_source(source_id: str, background: BackgroundTasks) -> dict:
    if db.query_one("SELECT id FROM folder_sources WHERE id = ?", (source_id,)) is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    try:
        summary = sources.sync_folder_source(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _process_pending(background, summary.pop("pending_ids", []))
    summary["source"] = _decorate_source(summary.get("source"))
    return summary


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: str) -> None:
    if not sources.delete_folder_source(source_id):
        raise HTTPException(status_code=404, detail="同步来源不存在")
    folder_sync_scheduler.notify()


@router.post(
    "/knowledge-bases/{kb_id}/import-url",
    response_model=DocumentOut,
    status_code=202,
)
def import_url(
    kb_id: str,
    payload: UrlImportRequest,
    background: BackgroundTasks,
) -> dict:
    get_kb_or_404(kb_id)
    try:
        row = sources.import_url(kb_id, payload.url, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    background.add_task(ingestion.process_document, row["id"])
    return document_payload(row)

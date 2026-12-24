"""Folder sync sources and web URL import."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException

from .. import db
from ..models import (
    DirectoryListing,
    DocumentOut,
    FolderSourceCreate,
    FolderSourceOut,
    FolderSyncResponse,
    UrlImportRequest,
)
from ..services import ingestion, sources
from .serializers import document_payload, get_kb_or_404

router = APIRouter(tags=["sources"])


def _process_pending(background: BackgroundTasks, pending_ids: list[str]) -> None:
    for doc_id in pending_ids:
        background.add_task(ingestion.process_document, doc_id)


@router.get("/fs/directories", response_model=DirectoryListing)
def browse_directories(path: str = "") -> dict:
    try:
        return sources.list_directories(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    "/knowledge-bases/{kb_id}/sources",
    response_model=list[FolderSourceOut],
)
def list_sources(kb_id: str) -> list[dict]:
    get_kb_or_404(kb_id)
    return sources.list_folder_sources(kb_id)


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
    return source


@router.post("/sources/{source_id}/sync", response_model=FolderSyncResponse)
def sync_source(source_id: str, background: BackgroundTasks) -> dict:
    if db.query_one("SELECT id FROM folder_sources WHERE id = ?", (source_id,)) is None:
        raise HTTPException(status_code=404, detail="同步来源不存在")
    try:
        summary = sources.sync_folder_source(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _process_pending(background, summary.pop("pending_ids", []))
    return summary


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: str) -> None:
    if not sources.delete_folder_source(source_id):
        raise HTTPException(status_code=404, detail="同步来源不存在")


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

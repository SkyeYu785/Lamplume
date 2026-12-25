"""FastAPI application: JSON API under ``/v1`` and the web UI at ``/``."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, db
from .api import answer as answer_api
from .api import (
    conversations,
    documents,
    evaluation,
    knowledge_bases,
    retrieval,
    sources,
    system,
)
from .config import get_settings
from .services import (
    answer_eval,
    embedding,
    eval_generation,
    evaluation as evaluation_service,
    folder_sync_scheduler,
    ingestion,
    llm,
    rerank,
    sources as sources_service,
)
from .services import vector_store as vector_store_service
from .services.ocr import ocr_status
from .services.parser_core import PARSER_VERSION
from .services.parsing import format_catalog

logger = logging.getLogger(__name__)
settings = get_settings()

API_DESCRIPTION = """
**灯翎 Lamplume** 是一个最小可用的自托管 RAG 后端。

* 文档入库：上传 → 解析 → 分块 → 向量化（支持 PDF / DOCX / XLSX / PPTX / CSV / Markdown / TXT / HTML / EML / EPUB / RTF / OpenDocument / JSON / Notebook / 字幕 / 图片 OCR）
* 检索：向量 + BM25 混合检索，RRF 融合，返回可引用的分块
* 评测：用标注好的问答集评估检索质量（hit rate / recall / MRR / nDCG）
"""


@asynccontextmanager
async def lifespan(_: FastAPI):
    # V1 refuses to start without an OpenAI-compatible embedding provider.
    embedding.require_embedding_configured()
    db.init_db()
    try:
        summary = ingestion.reconcile_vectors_on_startup()
        if summary["synced"] or summary["failed"]:
            logger.info("startup reconciliation: %s", summary)
    except Exception:  # noqa: BLE001 - /health/ready reports a broken vector store
        logger.warning("startup vector reconciliation failed", exc_info=True)
    interrupted: list[str] = []
    try:
        interrupted = ingestion.recover_interrupted_documents()
    except Exception:  # noqa: BLE001 - never block startup on recovery
        logger.warning("startup document recovery failed", exc_info=True)
    try:
        generations = eval_generation.recover_interrupted_generations()
        if generations:
            logger.info("marked %d interrupted eval generation(s) as failed", generations)
    except Exception:  # noqa: BLE001 - never block startup on recovery
        logger.warning("startup eval generation recovery failed", exc_info=True)
    try:
        retrieval_runs = evaluation_service.recover_interrupted_runs()
        answer_runs = answer_eval.recover_interrupted_runs()
        if retrieval_runs or answer_runs:
            logger.info(
                "marked %d retrieval and %d answer eval run(s) as interrupted",
                retrieval_runs,
                answer_runs,
            )
    except Exception:  # noqa: BLE001 - never block startup on recovery
        logger.warning("startup evaluation run recovery failed", exc_info=True)
    try:
        rebuilds = ingestion.recover_interrupted_vector_rebuilds()
        if rebuilds:
            logger.info("marked %d interrupted vector rebuild job(s)", rebuilds)
    except Exception:  # noqa: BLE001 - never block startup on recovery
        logger.warning("startup vector rebuild recovery failed", exc_info=True)
    try:
        sync_jobs = sources_service.recover_interrupted_sync_jobs()
        if sync_jobs:
            logger.info("marked %d interrupted folder sync job(s)", sync_jobs)
    except Exception:  # noqa: BLE001 - never block startup on recovery
        logger.warning("startup folder sync recovery failed", exc_info=True)
    if interrupted:
        logger.info("resuming %d interrupted document(s)", len(interrupted))
        ingestion.start_background_processing(interrupted)
    try:
        folder_sync_scheduler.start()
    except Exception:  # noqa: BLE001 - never block startup on folder sync
        logger.warning("startup folder sync failed", exc_info=True)
    try:
        yield
    finally:
        try:
            folder_sync_scheduler.stop()
        except Exception:  # noqa: BLE001
            logger.warning("folder sync scheduler shutdown failed", exc_info=True)


app = FastAPI(
    title="灯翎 Lamplume",
    version=settings.version,
    description=API_DESCRIPTION,
    lifespan=lifespan,
)

@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    if auth.requires_api_key(request.method, request.url.path) and not auth.is_authorized(request):
        return JSONResponse(
            status_code=401,
            content={"detail": "未授权：缺少或无效的 API Key"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/v1/health", tags=["system"])
def health() -> dict:
    provider = embedding.configured_provider()
    return {
        "status": "ok",
        "version": settings.version,
        "embedding": {
            "provider": provider,
            "model": settings.embedding_model if provider != "hash" else f"hashing-{settings.embedding_dim}",
        },
        "chunking": {
            "unit": "tokens",
            "child_tokens": settings.child_tokens,
            "parent_tokens": settings.parent_tokens,
            "overlap_tokens": settings.overlap_tokens,
            "table_child_tokens": settings.table_child_tokens,
            "table_overlap_tokens": settings.table_overlap_tokens,
            "code_child_tokens": settings.code_child_tokens,
            "code_overlap_tokens": settings.code_overlap_tokens,
            "subtitle_child_tokens": settings.subtitle_child_tokens,
            "subtitle_overlap_tokens": settings.subtitle_overlap_tokens,
        },
        "rerank": rerank.rerank_info(),
        "vector_store": vector_store_service.vector_store_info(),
        "llm": llm.llm_info(),
        "retrieval": {
            "min_score": settings.min_score,
            "relative_cutoff": settings.relative_cutoff,
            "max_per_doc": settings.max_per_doc,
            "dedupe_parent": settings.dedupe_parent,
        },
        "max_upload_mb": settings.max_upload_mb,
        "parser_version": PARSER_VERSION,
        "formats": format_catalog(),
        "ocr": ocr_status(),
    }


@app.get("/health/live", tags=["system"])
def health_live() -> dict:
    """Liveness: the process is up.  Used by the Tauri launcher."""
    return {"status": "ok"}


@app.get("/health/ready", tags=["system"])
def health_ready():
    """Readiness: DB and embedding configuration are usable."""
    checks: dict[str, bool] = {}
    try:
        db.query_one("SELECT 1 AS ok")
        checks["database"] = True
    except Exception:  # noqa: BLE001 - reported as not ready
        checks["database"] = False

    provider = embedding.configured_provider()
    checks["embedding"] = embedding.embedding_configured()
    try:
        vector_store_service.vector_store_info()
        checks["vector_store"] = True
    except Exception:  # noqa: BLE001 - reported as not ready
        checks["vector_store"] = False

    ready = all(checks.values())
    payload = {
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "embedding_provider": provider,
        "vector_store": get_settings().vector_store,
    }
    return payload if ready else JSONResponse(status_code=503, content=payload)


@app.get("/health", include_in_schema=False)
def health_alias() -> dict:
    """Plain /health for proxies and container probes."""
    return health()


@app.get("/v1/config", tags=["system"])
def public_config() -> dict:
    """Capabilities for the optional web console; never includes secrets."""
    settings = get_settings()
    provider = embedding.configured_provider()
    return {
        "version": settings.version,
        "web": {
            "kb_console": settings.enable_kb_console,
            "eval_console": settings.enable_eval_console,
        },
        "answer": bool(settings.llm_base_url),
        "embedding": {
            "provider": provider,
            "model": settings.embedding_model if provider != "hash" else f"hashing-{settings.embedding_dim}",
            "configured": embedding.embedding_configured(),
        },
        "rerank": {
            "provider": settings.rerank_provider,
            "configured": settings.rerank_provider not in {"", "none"},
        },
        "llm": {
            "configured": bool(settings.llm_base_url),
            "model": settings.llm_model,
        },
        "vector_store": settings.vector_store,
    }


@app.get("/v1/models", include_in_schema=False)
def models_alias() -> dict:
    """Minimal OpenAI-compatible model list for probes and clients."""
    model = settings.llm_model
    return {
        "object": "list",
        "data": [{"id": model, "object": "model", "owned_by": "lamplume"}],
    }


for router in (
    knowledge_bases.router,
    documents.router,
    sources.router,
    retrieval.router,
    answer_api.router,
    conversations.router,
    evaluation.router,
    system.router,
):
    app.include_router(router, prefix="/v1")
app.include_router(auth.router)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    components = schema.setdefault("components", {})
    components.setdefault("securitySchemes", {})["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "API Key",
    }
    schema["security"] = [{"BearerAuth": []}]
    for public_path in auth.PUBLIC_PATHS:
        for operation in schema.get("paths", {}).get(public_path, {}).values():
            if isinstance(operation, dict):
                operation["security"] = []
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi


class NoCacheStaticFiles(StaticFiles):
    """Revalidate HTML/JS/CSS so UI fixes are picked up without a hard refresh."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


class SPAStaticFiles(NoCacheStaticFiles):
    """Serve a built SPA and fall back to index.html for client-side routes."""

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            response = await super().get_response("index.html", scope)
            response.headers.setdefault("Cache-Control", "no-cache")
            return response


WEB_DIST = settings.web_dist
EVAL_WEB_DIST = settings.eval_web_dist
if settings.enable_eval_console and (EVAL_WEB_DIST / "index.html").is_file():
    app.mount("/eval", SPAStaticFiles(directory=EVAL_WEB_DIST, html=True), name="eval-web")
if settings.enable_kb_console and (WEB_DIST / "index.html").is_file():
    app.mount("/", SPAStaticFiles(directory=WEB_DIST, html=True), name="web")

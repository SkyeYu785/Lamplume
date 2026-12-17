"""Connectivity checks used by the desktop configuration page.

These endpoints only exercise the currently configured providers.  They never
return API keys, and they are meant for the local desktop sidecar (the service
itself is expected to bind to 127.0.0.1).
"""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException

from ..config import get_settings
from ..services.embedding import configured_provider, get_embedder
from ..services.llm import LLMUnavailable, get_llm
from ..services.rerank import get_reranker, reranker_status

router = APIRouter(prefix="/system", tags=["system"])


@router.post("/test-embedding")
def test_embedding() -> dict:
    started = time.perf_counter()
    try:
        embedder = get_embedder()
        vector = embedder.embed_documents(["open-rag embedding connectivity test"])[0]
    except Exception as exc:  # noqa: BLE001 - reported to the desktop UI
        raise HTTPException(status_code=503, detail=f"embedding 不可用：{exc}") from exc
    return {
        "ok": True,
        "provider": embedder.name,
        "model": embedder.model,
        "dim": int(vector.shape[0]),
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


@router.post("/test-rerank")
def test_rerank() -> dict:
    settings = get_settings()
    if settings.rerank_provider in {"", "none"}:
        raise HTTPException(status_code=400, detail="未配置 rerank")

    started = time.perf_counter()
    try:
        reranker = get_reranker()
        usable, warning = reranker_status(reranker)
        scores = reranker.rerank(
            "open-rag rerank connectivity test",
            ["open-rag rerank connectivity test", "unrelated text"],
        )
    except Exception as exc:  # noqa: BLE001 - reported to the desktop UI
        raise HTTPException(status_code=503, detail=f"rerank 不可用：{exc}") from exc
    return {
        "ok": usable,
        "provider": reranker.name,
        "model": reranker.model,
        "usable": usable,
        "warning": warning,
        "scores": [round(float(score), 6) for score in scores],
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


@router.post("/test-llm")
def test_llm() -> dict:
    settings = get_settings()
    if not settings.llm_base_url:
        raise HTTPException(status_code=400, detail="未配置 LLM")

    started = time.perf_counter()
    try:
        content = get_llm().chat(
            [
                {"role": "system", "content": "Reply with the single word: ok"},
                {"role": "user", "content": "ping"},
            ],
            max_tokens=16,
            temperature=0.0,
        )
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "ok": True,
        "model": settings.llm_model,
        "reply": content[:200],
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


@router.get("/providers")
def providers() -> dict:
    settings = get_settings()
    return {
        "embedding": {
            "provider": configured_provider(),
            "model": settings.embedding_model,
        },
        "rerank": {
            "provider": settings.rerank_provider,
            "model": settings.rerank_model,
        },
        "llm": {
            "configured": bool(settings.llm_base_url),
            "model": settings.llm_model,
        },
        "vector_store": settings.vector_store,
    }

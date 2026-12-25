"""Configuration is read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

VERSION = "0.1.0"


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = _str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    upload_dir: Path
    embedding_provider: str
    embedding_model: str
    embedding_base_url: str
    embedding_api_key: str
    embedding_dim: int
    child_tokens: int
    parent_tokens: int
    overlap_tokens: int
    table_child_tokens: int
    table_overlap_tokens: int
    code_child_tokens: int
    code_overlap_tokens: int
    subtitle_child_tokens: int
    subtitle_overlap_tokens: int
    max_upload_mb: int
    # reranker
    rerank_provider: str
    rerank_model: str
    rerank_base_url: str
    rerank_path: str
    rerank_api_key: str
    rerank_timeout: float
    rerank_candidates: int
    # retrieval filtering
    min_score: float
    relative_cutoff: float
    max_per_doc: int
    dedupe_parent: bool
    pdf_engine: str
    strip_boilerplate: bool
    pdf_table_fallback: bool
    ocr_mode: str
    ocr_lang: str
    ocr_resolution: int
    ocr_max_pages: int
    vector_store: str
    chroma_path: Path
    chroma_url: str
    chroma_collection: str
    chroma_search_ef: int
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    llm_timeout: float
    llm_max_tokens: int
    llm_temperature: float
    eval_auto_generate: bool
    eval_cases_per_doc: int
    # folder auto-sync scheduler
    folder_sync_auto_enabled: bool
    folder_sync_interval_minutes: int
    # desktop / optional web consoles
    web_dist: Path
    eval_web_dist: Path
    enable_kb_console: bool
    enable_eval_console: bool
    cors_origins: tuple[str, ...]
    version: str = VERSION

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)


def _resolve_dist(env_name: str, default: Path) -> Path:
    raw = _str(env_name)
    if not raw:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def _resolve_web_dists() -> tuple[Path, Path]:
    """Directories of the two built React consoles (KB/QA and evaluation)."""
    repo_root = Path(__file__).resolve().parents[3]
    apps_root = repo_root / "apps"
    return (
        _resolve_dist("LAMPLUME_WEB_DIST", apps_root / "web-kb" / "dist"),
        _resolve_dist("LAMPLUME_EVAL_WEB_DIST", apps_root / "web-eval" / "dist"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    data_dir = Path(_str("LAMPLUME_DATA_DIR", "data")).expanduser()
    if not data_dir.is_absolute():
        data_dir = (Path.cwd() / data_dir).resolve()

    origins = tuple(o.strip() for o in _str("LAMPLUME_CORS_ORIGINS", "*").split(",") if o.strip())
    web_dist, eval_web_dist = _resolve_web_dists()

    # LAMPLUME_CHUNK_SIZE is the pre-v0.2 name and is kept as an alias.
    child_tokens = max(48, _int("LAMPLUME_CHILD_TOKENS", _int("LAMPLUME_CHUNK_SIZE", 320)))
    parent_tokens = max(child_tokens * 2, _int("LAMPLUME_PARENT_TOKENS", 1400))
    overlap_tokens = max(0, min(_int("LAMPLUME_CHUNK_OVERLAP", 48), child_tokens // 3))

    def _typed_child(name: str, fallback: int) -> int:
        return max(48, _int(name, fallback))

    def _typed_overlap(name: str, fallback: int, child: int) -> int:
        return max(0, min(_int(name, fallback), child // 3))

    table_child_tokens = _typed_child("LAMPLUME_TABLE_CHILD_TOKENS", child_tokens)
    table_overlap_tokens = _typed_overlap("LAMPLUME_TABLE_OVERLAP_TOKENS", 0, table_child_tokens)
    code_child_tokens = _typed_child("LAMPLUME_CODE_CHILD_TOKENS", child_tokens)
    code_overlap_tokens = _typed_overlap("LAMPLUME_CODE_OVERLAP_TOKENS", 0, code_child_tokens)
    subtitle_child_tokens = _typed_child("LAMPLUME_SUBTITLE_CHILD_TOKENS", child_tokens)
    subtitle_overlap_tokens = _typed_overlap(
        "LAMPLUME_SUBTITLE_OVERLAP_TOKENS", overlap_tokens, subtitle_child_tokens
    )

    settings = Settings(
        data_dir=data_dir,
        db_path=data_dir / "lamplume.db",
        upload_dir=data_dir / "uploads",
        embedding_provider=_str("LAMPLUME_EMBEDDING_PROVIDER", "openai").lower(),
        embedding_model=_str("LAMPLUME_EMBEDDING_MODEL", ""),
        embedding_base_url=_str("LAMPLUME_EMBEDDING_BASE_URL", "").rstrip("/"),
        embedding_api_key=_str("LAMPLUME_EMBEDDING_API_KEY"),
        # Only the explicit hash provider uses a fixed dimension; OpenAI
        # compatible endpoints are probed and the real dimension is persisted
        # on each knowledge base.
        embedding_dim=_int("LAMPLUME_EMBEDDING_DIM", 512),
        child_tokens=child_tokens,
        parent_tokens=parent_tokens,
        overlap_tokens=overlap_tokens,
        table_child_tokens=table_child_tokens,
        table_overlap_tokens=table_overlap_tokens,
        code_child_tokens=code_child_tokens,
        code_overlap_tokens=code_overlap_tokens,
        subtitle_child_tokens=subtitle_child_tokens,
        subtitle_overlap_tokens=subtitle_overlap_tokens,
        max_upload_mb=max(1, _int("LAMPLUME_MAX_UPLOAD_MB", 50)),
        rerank_provider=_str("LAMPLUME_RERANK_PROVIDER", "none").lower(),
        rerank_model=_str("LAMPLUME_RERANK_MODEL", "BAAI/bge-reranker-v2-m3"),
        rerank_base_url=_str("LAMPLUME_RERANK_BASE_URL", "http://127.0.0.1:8082/v1").rstrip("/"),
        rerank_path=_str("LAMPLUME_RERANK_PATH", "/rerank"),
        rerank_api_key=_str("LAMPLUME_RERANK_API_KEY"),
        rerank_timeout=_float("LAMPLUME_RERANK_TIMEOUT", 30.0),
        rerank_candidates=max(1, _int("LAMPLUME_RERANK_CANDIDATES", 30)),
        min_score=_float("LAMPLUME_MIN_SCORE", 0.01),
        relative_cutoff=min(1.0, max(0.0, _float("LAMPLUME_RELATIVE_CUTOFF", 0.0))),
        max_per_doc=max(0, _int("LAMPLUME_MAX_PER_DOC", 0)),
        dedupe_parent=_bool("LAMPLUME_DEDUPE_PARENT", True),
        pdf_engine=_str("LAMPLUME_PDF_ENGINE", "auto").lower(),
        strip_boilerplate=_bool("LAMPLUME_STRIP_BOILERPLATE", True),
        pdf_table_fallback=_bool("LAMPLUME_PDF_TABLE_FALLBACK", True),
        ocr_mode=_str("LAMPLUME_OCR_MODE", "auto").lower(),
        ocr_lang=_str("LAMPLUME_OCR_LANG", "chi_sim+eng"),
        ocr_resolution=max(72, min(_int("LAMPLUME_OCR_RESOLUTION", 300), 400)),
        ocr_max_pages=max(0, _int("LAMPLUME_OCR_MAX_PAGES", 50)),
        vector_store=_str("LAMPLUME_VECTOR_STORE", "chroma").lower(),
        chroma_path=data_dir / _str("LAMPLUME_CHROMA_PATH", "chroma"),
        chroma_url=_str("LAMPLUME_CHROMA_URL"),
        chroma_collection=_str("LAMPLUME_CHROMA_COLLECTION", "lamplume_chunks"),
        chroma_search_ef=max(10, _int("LAMPLUME_CHROMA_SEARCH_EF", 100)),
        llm_base_url=_str("LAMPLUME_LLM_BASE_URL"),
        llm_model=_str("LAMPLUME_LLM_MODEL", "local-model"),
        llm_api_key=_str("LAMPLUME_LLM_API_KEY"),
        llm_timeout=_float("LAMPLUME_LLM_TIMEOUT", 120.0),
        llm_max_tokens=max(64, _int("LAMPLUME_LLM_MAX_TOKENS", 512)),
        llm_temperature=min(1.5, max(0.0, _float("LAMPLUME_LLM_TEMPERATURE", 0.2))),
        eval_auto_generate=_bool("LAMPLUME_EVAL_AUTO_GENERATE", True),
        eval_cases_per_doc=max(0, _int("LAMPLUME_EVAL_CASES_PER_DOC", 20)),
        folder_sync_auto_enabled=_bool("LAMPLUME_FOLDER_SYNC_AUTO", True),
        folder_sync_interval_minutes=max(
            1, min(_int("LAMPLUME_FOLDER_SYNC_INTERVAL_MINUTES", 15), 1440)
        ),
        web_dist=web_dist,
        eval_web_dist=eval_web_dist,
        enable_kb_console=_bool("LAMPLUME_ENABLE_KB_CONSOLE", True),
        enable_eval_console=_bool("LAMPLUME_ENABLE_EVAL_CONSOLE", True),
        cors_origins=origins or ("*",),
    )
    settings.ensure_dirs()
    return settings

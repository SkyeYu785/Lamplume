"""Pydantic models shared by the HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

RetrievalMode = Literal["hybrid", "vector", "keyword"]
DocStatus = Literal["pending", "processing", "indexed", "ready", "failed", "cancelled"]


# --------------------------------------------------------------------------- #
# knowledge bases
# --------------------------------------------------------------------------- #
class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)


class KnowledgeBaseOut(BaseModel):
    id: str
    name: str
    description: str = ""
    embedding_provider: str = ""
    embedding_model: str = ""
    embedding_dim: int = 0
    embedding_sig: str = ""
    document_count: int = 0
    chunk_count: int = 0
    created_at: str
    updated_at: str


# --------------------------------------------------------------------------- #
# documents & chunks
# --------------------------------------------------------------------------- #
class DocumentOut(BaseModel):
    id: str
    kb_id: str
    name: str
    ext: str = ""
    size: int = 0
    status: DocStatus = "pending"
    error: str | None = None
    chunk_count: int = 0
    char_count: int = 0
    quality: dict[str, Any] = Field(default_factory=dict)
    eval_status: str = ""
    eval_error: str | None = None
    parser_version: str = ""
    parser_outdated: bool = False
    progress: int = 0
    stage: str = ""
    source_id: str = ""
    source_path: str = ""
    created_at: str
    updated_at: str


class DocumentFacets(BaseModel):
    total: int = 0
    ready: int = 0
    busy: int = 0
    failed: int = 0
    cancelled: int = 0
    outdated: int = 0
    total_size: int = 0
    exts: list[str] = Field(default_factory=list)


class DocumentPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[DocumentOut] = Field(default_factory=list)
    facets: DocumentFacets


class DocumentStatusPatch(BaseModel):
    id: str
    status: DocStatus = "pending"
    error: str | None = None
    chunk_count: int = 0
    progress: int = 0
    stage: str = ""
    parser_version: str = ""
    parser_outdated: bool = False
    updated_at: str


class DocumentStatusSnapshot(BaseModel):
    items: list[DocumentStatusPatch] = Field(default_factory=list)
    facets: DocumentFacets


class ChunkOut(BaseModel):
    id: str
    doc_id: str
    ordinal: int
    text: str
    page: int | None = None
    tokens: int = 0
    level: str = "child"
    excluded: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)
    start_offset: int | None = None
    end_offset: int | None = None


class ChunkPage(BaseModel):
    total: int
    items: list[ChunkOut]


class ChunkOption(BaseModel):
    id: str
    doc_id: str
    doc_name: str = ""
    ordinal: int
    text: str
    page: int | None = None
    tokens: int = 0


class ChunkOptionPage(BaseModel):
    total: int
    items: list[ChunkOption] = Field(default_factory=list)


class ChunkUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=20000)
    excluded: bool | None = None


class ChunkDetail(ChunkOut):
    kb_id: str
    doc_name: str = ""
    parent_id: str | None = None
    context: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class FolderSourceCreate(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    name: str = Field(default="", max_length=120)


class FolderSourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None


class FolderSourceOut(BaseModel):
    id: str
    kb_id: str
    path: str
    name: str = ""
    enabled: bool = True
    document_count: int = 0
    last_scan_at: str | None = None
    next_scan_at: str | None = None
    created_at: str
    updated_at: str


class FolderAutoSyncInfo(BaseModel):
    enabled: bool = True
    interval_minutes: int = 15


class DirectoryEntry(BaseModel):
    name: str
    path: str


class DirectoryListing(BaseModel):
    path: str
    parent: str | None = None
    home: str
    roots: list[DirectoryEntry] = Field(default_factory=list)
    directories: list[DirectoryEntry] = Field(default_factory=list)
    truncated: bool = False


class FolderSyncResponse(BaseModel):
    source: FolderSourceOut
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)
    total: int = 0
    cancelled: bool = False


class FolderSyncJob(BaseModel):
    source_id: str
    kb_id: str = ""
    status: Literal["idle", "queued", "running", "done", "failed", "cancelled"] = "idle"
    trigger: str = ""
    stage: str = ""
    progress: int = 0
    processed: int = 0
    total: int = 0
    processing_total: int = 0
    processing_done: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)
    error: str | None = None
    cancel_requested: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None


class VectorRebuildJob(BaseModel):
    id: str = ""
    kb_id: str
    status: Literal["idle", "queued", "running", "done", "failed"] = "idle"
    progress: float = 0.0
    total_count: int = 0
    done_count: int = 0
    failed_count: int = 0
    errors: list[str] = Field(default_factory=list)
    error: str | None = None
    active: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None


class UrlImportRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2000)
    name: str = Field(default="", max_length=200)


class KnowledgeBaseImportResponse(BaseModel):
    kb: KnowledgeBaseOut
    documents: int = 0
    conversations: int = 0


class UploadResponse(BaseModel):
    accepted: list[DocumentOut]
    rejected: list[dict[str, str]] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# retrieval
# --------------------------------------------------------------------------- #
class RetrieveRequest(BaseModel):
    kb_id: str
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=6, ge=1, le=50)
    mode: RetrievalMode = "hybrid"
    include_context: bool = True
    # filtering overrides; null means "use the server defaults"
    min_score: float | None = Field(default=None, ge=0)
    relative_cutoff: float | None = Field(default=None, ge=0, le=1)
    max_per_doc: int | None = Field(default=None, ge=0, le=50)
    dedupe_parent: bool | None = None


class RetrievalHit(BaseModel):
    chunk_id: str
    doc_id: str
    doc_name: str
    ordinal: int
    text: str
    page: int | None = None
    context: str | None = None
    parent_id: str | None = None
    tokens: int = 0
    meta: dict[str, Any] = Field(default_factory=dict)
    start_offset: int | None = None
    end_offset: int | None = None
    score: float
    relevance: float = 0.0
    scores: dict[str, float] = Field(default_factory=dict)
    snippet: str = ""
    highlights: list[list[int]] = Field(default_factory=list)


class RetrieveResponse(BaseModel):
    query: str
    mode: RetrievalMode
    kb_id: str
    total_chunks: int
    latency_ms: float
    recalled: int = 0
    returned: int = 0
    dropped: int = 0
    rerank_applied: bool = False
    rerank_warning: str | None = None
    filter_score: str = ""
    hits: list[RetrievalHit]


class SearchRequest(BaseModel):
    kb_id: str
    query: str = Field(min_length=1, max_length=4000)
    mode: RetrievalMode = "hybrid"
    limit: int = Field(default=20, ge=1, le=50)


class SearchResponse(BaseModel):
    query: str
    mode: RetrievalMode
    kb_id: str
    total_chunks: int
    latency_ms: float
    hits: list[RetrievalHit]


# --------------------------------------------------------------------------- #
# evaluation
# --------------------------------------------------------------------------- #
class DatasetCreate(BaseModel):
    kb_id: str
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)


class DatasetOut(BaseModel):
    id: str
    kb_id: str
    document_id: str | None = None
    name: str
    description: str = ""
    case_count: int = 0
    created_at: str
    updated_at: str


class CaseCreate(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    reference_doc_ids: list[str] = Field(default_factory=list)
    reference_chunk_ids: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    expect_no_answer: bool = False
    expected_answer: str = Field(default="", max_length=2000)


class CaseUpdate(BaseModel):
    question: str | None = Field(default=None, min_length=1, max_length=2000)
    reference_doc_ids: list[str] | None = None
    reference_chunk_ids: list[str] | None = None
    keywords: list[str] | None = None
    expect_no_answer: bool | None = None
    expected_answer: str | None = Field(default=None, max_length=2000)


class CaseOut(BaseModel):
    id: str
    dataset_id: str
    question: str
    reference_doc_ids: list[str] = Field(default_factory=list)
    reference_chunk_ids: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    expect_no_answer: bool = False
    expected_answer: str = ""
    created_at: str


class RunCreate(BaseModel):
    top_k: int = Field(default=5, ge=1, le=50)
    mode: RetrievalMode = "hybrid"
    rerank: bool = True
    compare_rerank: bool = False
    eval_depth: int = Field(default=20, ge=1, le=50)
    min_score: float | None = Field(default=None, ge=0)
    relative_cutoff: float | None = Field(default=None, ge=0, le=1)


class CaseResult(BaseModel):
    case_id: str
    question: str
    metrics: dict[str, float]
    latency_ms: float
    hits: list[dict[str, Any]] = Field(default_factory=list)


class RunUpdate(BaseModel):
    tags: list[str] | None = None
    note: str | None = Field(default=None, max_length=2000)


class RunOut(BaseModel):
    id: str
    dataset_id: str
    kb_id: str
    status: Literal["pending", "running", "done", "failed", "cancelled"]
    config: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    note: str = ""
    error: str | None = None
    created_at: str
    finished_at: str | None = None
    case_count: int = 0
    total_count: int = 0
    done_count: int = 0
    progress: float = 0.0
    results: list[CaseResult] | None = None


class AnswerRunCreate(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=200)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: RetrievalMode = "hybrid"
    rerank: bool = True
    compare_rerank: bool = False


class AnswerRunOut(BaseModel):
    id: str
    dataset_id: str
    kb_id: str
    status: Literal["pending", "running", "done", "failed", "cancelled"]
    config: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    note: str = ""
    error: str | None = None
    created_at: str
    finished_at: str | None = None
    case_count: int = 0
    total_count: int = 0
    done_count: int = 0
    progress: float = 0.0
    results: list[dict[str, Any]] | None = None
    refusals: list[dict[str, Any]] | None = None


# --------------------------------------------------------------------------- #
# answer generation (retrieval + LLM)
# --------------------------------------------------------------------------- #
class AnswerRequest(BaseModel):
    kb_id: str
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: RetrievalMode = "hybrid"
    min_score: float | None = Field(default=None, ge=0)
    relative_cutoff: float | None = Field(default=None, ge=0, le=1)


class AnswerCitation(BaseModel):
    index: int
    chunk_id: str
    doc_id: str
    doc_name: str
    page: int | None = None
    score: float
    preview: str
    meta: dict[str, Any] = Field(default_factory=dict)


class AnswerResponse(BaseModel):
    query: str
    query_used: str = ""
    answer: str
    refused: bool = False
    grounded: bool = False
    retried: bool = False
    citations: list[AnswerCitation] = Field(default_factory=list)
    model: str | None = None
    total_chunks: int = 0
    retrieve_latency_ms: float = 0
    llm_latency_ms: float = 0
    latency_ms: float = 0


# --------------------------------------------------------------------------- #
# conversations (persistent multi-turn QA)
# --------------------------------------------------------------------------- #
class ConversationCreate(BaseModel):
    kb_id: str
    title: str = Field(default="", max_length=200)


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ConversationOut(BaseModel):
    id: str
    kb_id: str
    title: str = ""
    message_count: int = 0
    created_at: str
    updated_at: str


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    seq: int
    role: Literal["user", "assistant"]
    content: str
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ConversationDetail(ConversationOut):
    messages: list[MessageOut] = Field(default_factory=list)


class MessageCreate(BaseModel):
    content: str | None = Field(default=None, max_length=4000)
    query: str | None = Field(default=None, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: RetrievalMode = "hybrid"
    min_score: float | None = Field(default=None, ge=0)
    relative_cutoff: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _require_content(self) -> "MessageCreate":
        value = (self.content if self.content is not None else self.query) or ""
        value = value.strip()
        if not value:
            raise ValueError("消息内容不能为空")
        self.content = value
        return self

    @property
    def text(self) -> str:
        return self.content or ""


class SendMessageResponse(BaseModel):
    conversation: ConversationOut
    user_message: MessageOut
    assistant_message: MessageOut

"""SQLite persistence layer.

SQLite remains the source of truth for documents, chunks and metadata. Vectors
live in Chroma.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Sequence

from .config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_bases (
    id                 TEXT PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,
    description        TEXT NOT NULL DEFAULT '',
    embedding_provider TEXT NOT NULL DEFAULT '',
    embedding_model    TEXT NOT NULL DEFAULT '',
    embedding_dim      INTEGER NOT NULL DEFAULT 0,
    embedding_sig      TEXT NOT NULL DEFAULT '',
    version            INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id            TEXT PRIMARY KEY,
    kb_id         TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    path          TEXT NOT NULL,
    ext           TEXT NOT NULL DEFAULT '',
    size          INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'pending',
    error         TEXT,
    chunk_count   INTEGER NOT NULL DEFAULT 0,
    char_count    INTEGER NOT NULL DEFAULT 0,
    quality       TEXT NOT NULL DEFAULT '{}',
    eval_status   TEXT NOT NULL DEFAULT '',
    eval_error    TEXT,
    content_hash  TEXT NOT NULL DEFAULT '',
    parser_version TEXT NOT NULL DEFAULT '',
    progress      INTEGER NOT NULL DEFAULT 0,
    stage         TEXT NOT NULL DEFAULT '',
    source_id     TEXT NOT NULL DEFAULT '',
    source_path   TEXT NOT NULL DEFAULT '',
    source_mtime_ns INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_kb ON documents(kb_id, created_at DESC);

CREATE TABLE IF NOT EXISTS folder_sources (
    id           TEXT PRIMARY KEY,
    kb_id        TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    path         TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    enabled      INTEGER NOT NULL DEFAULT 1,
    last_scan_at TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE(kb_id, path)
);

CREATE TABLE IF NOT EXISTS folder_sync_jobs (
    id               TEXT PRIMARY KEY,
    source_id        TEXT NOT NULL REFERENCES folder_sources(id) ON DELETE CASCADE,
    kb_id            TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'queued',
    trigger          TEXT NOT NULL DEFAULT 'manual',
    stage            TEXT NOT NULL DEFAULT '',
    progress         INTEGER NOT NULL DEFAULT 0,
    processed        INTEGER NOT NULL DEFAULT 0,
    total            INTEGER NOT NULL DEFAULT 0,
    processing_total INTEGER NOT NULL DEFAULT 0,
    processing_done  INTEGER NOT NULL DEFAULT 0,
    added            INTEGER NOT NULL DEFAULT 0,
    updated          INTEGER NOT NULL DEFAULT 0,
    removed          INTEGER NOT NULL DEFAULT 0,
    skipped          INTEGER NOT NULL DEFAULT 0,
    errors           TEXT NOT NULL DEFAULT '[]',
    error            TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    started_at       TEXT,
    finished_at      TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_folder_sync_jobs_source
    ON folder_sync_jobs(source_id, created_at DESC);

CREATE TABLE IF NOT EXISTS chunks (
    id            TEXT PRIMARY KEY,
    kb_id         TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    doc_id        TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal       INTEGER NOT NULL,
    level         TEXT NOT NULL DEFAULT 'child',
    parent_id     TEXT,
    text          TEXT NOT NULL,
    page          INTEGER,
    token_count   INTEGER NOT NULL DEFAULT 0,
    start_offset  INTEGER,
    end_offset    INTEGER,
    excluded      INTEGER NOT NULL DEFAULT 0,
    dim           INTEGER NOT NULL DEFAULT 0,
    meta          TEXT NOT NULL DEFAULT '{}',
    embedding_sig TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS vector_rebuild_jobs (
    id           TEXT PRIMARY KEY,
    kb_id        TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    status       TEXT NOT NULL DEFAULT 'queued',
    total_count  INTEGER NOT NULL DEFAULT 0,
    done_count   INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    errors       TEXT NOT NULL DEFAULT '[]',
    error        TEXT,
    started_at   TEXT,
    finished_at  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vector_rebuild_jobs_kb
    ON vector_rebuild_jobs(kb_id, created_at DESC);

CREATE TABLE IF NOT EXISTS eval_datasets (
    id            TEXT PRIMARY KEY,
    kb_id         TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id   TEXT REFERENCES documents(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_datasets_kb ON eval_datasets(kb_id);

CREATE TABLE IF NOT EXISTS eval_cases (
    id              TEXT PRIMARY KEY,
    dataset_id      TEXT NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    question        TEXT NOT NULL,
    reference_docs  TEXT NOT NULL DEFAULT '[]',
    reference_chunks TEXT NOT NULL DEFAULT '[]',
    keywords        TEXT NOT NULL DEFAULT '[]',
    expect_no_answer INTEGER NOT NULL DEFAULT 0,
    expected_answer TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_dataset ON eval_cases(dataset_id);

CREATE TABLE IF NOT EXISTS eval_runs (
    id            TEXT PRIMARY KEY,
    dataset_id    TEXT NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    kb_id         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',
    config        TEXT NOT NULL DEFAULT '{}',
    metrics       TEXT NOT NULL DEFAULT '{}',
    tags          TEXT NOT NULL DEFAULT '[]',
    note          TEXT NOT NULL DEFAULT '',
    error         TEXT,
    total_count   INTEGER NOT NULL DEFAULT 0,
    done_count    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_dataset ON eval_runs(dataset_id, created_at DESC);

CREATE TABLE IF NOT EXISTS answer_eval_runs (
    id            TEXT PRIMARY KEY,
    dataset_id    TEXT NOT NULL REFERENCES eval_datasets(id) ON DELETE CASCADE,
    kb_id         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',
    config        TEXT NOT NULL DEFAULT '{}',
    metrics       TEXT NOT NULL DEFAULT '{}',
    results       TEXT NOT NULL DEFAULT '[]',
    refusals      TEXT NOT NULL DEFAULT '[]',
    tags          TEXT NOT NULL DEFAULT '[]',
    note          TEXT NOT NULL DEFAULT '',
    case_count    INTEGER NOT NULL DEFAULT 0,
    total_count   INTEGER NOT NULL DEFAULT 0,
    done_count    INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    created_at    TEXT NOT NULL,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_answer_runs_dataset ON answer_eval_runs(dataset_id, created_at DESC);

CREATE TABLE IF NOT EXISTS eval_results (
    id            TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    case_id       TEXT NOT NULL,
    question      TEXT NOT NULL,
    metrics       TEXT NOT NULL DEFAULT '{}',
    hits          TEXT NOT NULL DEFAULT '[]',
    latency_ms    REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_results_run ON eval_results(run_id);

CREATE TABLE IF NOT EXISTS conversations (
    id            TEXT PRIMARY KEY,
    kb_id         TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    title         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_kb ON conversations(kb_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    meta            TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    UNIQUE(conversation_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, seq);
"""

_local = threading.local()

# Columns added after v0.1 so existing databases keep working without a rebuild.
_COLUMN_MIGRATIONS: dict[str, dict[str, str]] = {
    "chunks": {
        "level": "TEXT NOT NULL DEFAULT 'child'",
        "parent_id": "TEXT",
        "token_count": "INTEGER NOT NULL DEFAULT 0",
        "start_offset": "INTEGER",
        "end_offset": "INTEGER",
        "excluded": "INTEGER NOT NULL DEFAULT 0",
    },
    "eval_cases": {
        "reference_chunks": "TEXT NOT NULL DEFAULT '[]'",
        "expect_no_answer": "INTEGER NOT NULL DEFAULT 0",
        "expected_answer": "TEXT NOT NULL DEFAULT ''",
    },
    "eval_datasets": {
        "document_id": "TEXT REFERENCES documents(id) ON DELETE CASCADE",
    },
    "eval_runs": {
        "total_count": "INTEGER NOT NULL DEFAULT 0",
        "done_count": "INTEGER NOT NULL DEFAULT 0",
    },
    "answer_eval_runs": {
        "total_count": "INTEGER NOT NULL DEFAULT 0",
        "done_count": "INTEGER NOT NULL DEFAULT 0",
    },
    "documents": {
        "quality": "TEXT NOT NULL DEFAULT '{}'",
        "eval_status": "TEXT NOT NULL DEFAULT ''",
        "eval_error": "TEXT",
        "content_hash": "TEXT NOT NULL DEFAULT ''",
        "parser_version": "TEXT NOT NULL DEFAULT ''",
        "progress": "INTEGER NOT NULL DEFAULT 0",
        "stage": "TEXT NOT NULL DEFAULT ''",
        "source_id": "TEXT NOT NULL DEFAULT ''",
        "source_path": "TEXT NOT NULL DEFAULT ''",
        "source_mtime_ns": "INTEGER NOT NULL DEFAULT 0",
    },
    "folder_sync_jobs": {
        "trigger": "TEXT NOT NULL DEFAULT 'manual'",
        "stage": "TEXT NOT NULL DEFAULT ''",
        "processing_total": "INTEGER NOT NULL DEFAULT 0",
        "processing_done": "INTEGER NOT NULL DEFAULT 0",
    },
    "knowledge_bases": {
        "embedding_provider": "TEXT NOT NULL DEFAULT ''",
        "embedding_model": "TEXT NOT NULL DEFAULT ''",
        "embedding_dim": "INTEGER NOT NULL DEFAULT 0",
        "embedding_sig": "TEXT NOT NULL DEFAULT ''",
    },
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _COLUMN_MIGRATIONS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    # indexes are created after the columns above exist (old databases may lack them)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_kb ON chunks(kb_id, level)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, level, ordinal)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_parent ON chunks(parent_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(kb_id, content_hash)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_documents_source"
        " ON documents(source_id, source_path)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folder_sources_kb ON folder_sources(kb_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_folder_sync_jobs_source"
        " ON folder_sync_jobs(source_id, created_at DESC)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_datasets_document"
        " ON eval_datasets(document_id) WHERE document_id IS NOT NULL"
    )


def get_conn() -> sqlite3.Connection:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is None:
        settings = get_settings()
        conn = sqlite3.connect(settings.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    return conn


def init_db() -> None:
    conn = get_conn()
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


def close_conn() -> None:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


def query_all(sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    rows = get_conn().execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def query_one(sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
    row = get_conn().execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def execute(sql: str, params: Sequence[Any] = ()) -> int:
    conn = get_conn()
    cur = conn.execute(sql, params)
    conn.commit()
    return cur.rowcount


def execute_many(sql: str, rows: Sequence[Sequence[Any]]) -> None:
    conn = get_conn()
    conn.executemany(sql, rows)
    conn.commit()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def bump_kb_version(kb_id: str) -> None:
    execute(
        "UPDATE knowledge_bases SET version = version + 1, updated_at = ? WHERE id = ?",
        (now(), kb_id),
    )

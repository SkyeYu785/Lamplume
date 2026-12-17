"""Pluggable vector storage.

Two implementations ship with the project:

* ``memory`` - embeddings are loaded from SQLite into a numpy matrix per
  knowledge base (default; zero extra dependencies, same behaviour as before).
* ``chroma`` - ChromaDB persistent client or HTTP server. Vectors are
  upserted/deleted incrementally per document, so a document change no longer
  forces a full vector rebuild.

Only child chunks are indexed. Parent text stays in SQLite and is joined back
at retrieval time.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

import numpy as np

from .. import db
from ..config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class VectorRecord:
    id: str
    text: str
    embedding: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)


class VectorStore:
    name = "base"

    def upsert(self, records: list[VectorRecord]) -> None:  # pragma: no cover
        raise NotImplementedError

    def delete(self, kb_id: str, doc_id: str | None = None) -> None:  # pragma: no cover
        raise NotImplementedError

    def query(self, kb_id: str, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        raise NotImplementedError

    def invalidate(self, kb_id: str | None = None) -> None:
        """Drop any in-process cache (no-op for external stores)."""

    def doc_counts(self) -> dict[str, int]:
        """Number of stored vectors per document id (used for reconciliation)."""
        return {}


class MemoryVectorStore(VectorStore):
    name = "memory"

    def __init__(self) -> None:
        self._cache: dict[str, tuple[int, list[str], np.ndarray]] = {}
        self._lock = threading.Lock()

    def invalidate(self, kb_id: str | None = None) -> None:
        with self._lock:
            if kb_id is None:
                self._cache.clear()
            else:
                self._cache.pop(kb_id, None)

    def upsert(self, records: list[VectorRecord]) -> None:
        for kb_id in {record.metadata.get("kb_id") for record in records}:
            if kb_id:
                self.invalidate(str(kb_id))

    def delete(self, kb_id: str, doc_id: str | None = None) -> None:
        self.invalidate(kb_id)

    def _load(self, kb_id: str) -> tuple[list[str], np.ndarray]:
        kb = db.query_one("SELECT version FROM knowledge_bases WHERE id = ?", (kb_id,))
        if kb is None:
            return [], np.zeros((0, 0), dtype=np.float32)

        with self._lock:
            cached = self._cache.get(kb_id)
            if cached is not None and cached[0] == int(kb["version"]):
                return cached[1], cached[2]

        rows = db.query_all(
            "SELECT id, embedding, dim FROM chunks"
            " WHERE kb_id = ? AND level = 'child' AND excluded = 0 AND embedding IS NOT NULL",
            (kb_id,),
        )
        if not rows:
            index = ([], np.zeros((0, 0), dtype=np.float32))
        else:
            dim = int(rows[0]["dim"])
            matrix = np.zeros((len(rows), dim), dtype=np.float32)
            ids: list[str] = []
            for position, row in enumerate(rows):
                vector = np.frombuffer(row["embedding"], dtype=np.float32)
                if vector.size == dim:
                    matrix[position] = vector
                    ids.append(row["id"])
            matrix = matrix[: len(ids)]
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            matrix /= norms
            index = (ids, matrix)

        with self._lock:
            self._cache[kb_id] = (int(kb["version"]), index[0], index[1])
        return index

    def query(self, kb_id: str, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        ids, matrix = self._load(kb_id)
        if not ids or limit <= 0:
            return []

        query = np.asarray(vector, dtype=np.float32)
        if query.size != matrix.shape[1]:
            raise RuntimeError("查询向量维度与索引维度不一致，请检查 embedding 模型配置")
        norm = float(np.linalg.norm(query))
        if norm:
            query = query / norm

        scores = matrix @ query
        limit = min(limit, len(ids))
        candidates = np.argpartition(-scores, limit - 1)[:limit]
        ordered = candidates[np.argsort(-scores[candidates])]
        return [(ids[int(i)], float(scores[int(i)])) for i in ordered]


class ChromaVectorStore(VectorStore):
    name = "chroma"

    def __init__(self, path: str, url: str, collection: str, search_ef: int = 100) -> None:
        try:
            import chromadb
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "LAMPLUME_VECTOR_STORE=chroma 需要安装 chromadb：pip install 'lamplume[chroma]'"
            ) from exc

        if url:
            parsed = urlparse(url)
            self._client = chromadb.HttpClient(
                host=parsed.hostname or "127.0.0.1",
                port=parsed.port or (443 if parsed.scheme == "https" else 8000),
                ssl=parsed.scheme == "https",
            )
            self.location = url
        else:
            from chromadb.config import Settings as ChromaSettings

            self._client = chromadb.PersistentClient(
                path=path,
                settings=ChromaSettings(anonymized_telemetry=False),
            )
            self.location = path

        self.collection_name = collection
        self._collection = self._client.get_or_create_collection(
            name=collection,
            metadata={
                "hnsw:space": "cosine",
                "hnsw:search_ef": search_ef,
                "hnsw:construction_ef": max(200, search_ef * 2),
            },
        )

    def upsert(self, records: list[VectorRecord]) -> None:
        if not records:
            return
        batch = 256
        for start in range(0, len(records), batch):
            chunk = records[start : start + batch]
            # SQLite remains the source of truth for chunk text; do not store a
            # second copy of it in Chroma.  Retrieval joins by chunk id.
            self._collection.upsert(
                ids=[record.id for record in chunk],
                embeddings=[np.asarray(record.embedding, dtype=np.float32).tolist() for record in chunk],
                metadatas=[record.metadata for record in chunk],
            )

    def delete(self, kb_id: str, doc_id: str | None = None) -> None:
        where: dict[str, Any] = {"kb_id": kb_id}
        if doc_id:
            where = {"$and": [{"kb_id": kb_id}, {"doc_id": doc_id}]}
        self._collection.delete(where=where)

    def query(self, kb_id: str, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        if limit <= 0:
            return []
        try:
            result = self._collection.query(
                query_embeddings=[np.asarray(vector, dtype=np.float32).tolist()],
                n_results=limit,
                where={"kb_id": kb_id},
                include=["distances"],
            )
        except Exception as exc:  # noqa: BLE001 - empty collection / version quirks
            logger.warning("chroma query failed: %s", exc)
            return []

        ids = (result.get("ids") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        # cosine space: distance = 1 - similarity
        return [
            (str(chunk_id), float(1.0 - distance))
            for chunk_id, distance in zip(ids, distances)
        ]

    def count(self, kb_id: str | None = None) -> int:
        try:
            if kb_id:
                return len(self._collection.get(where={"kb_id": kb_id}, include=[]).get("ids", []))
            return int(self._collection.count())
        except Exception:  # noqa: BLE001
            return 0

    def doc_counts(self) -> dict[str, int]:
        try:
            result = self._collection.get(include=["metadatas"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("chroma metadata scan failed: %s", exc)
            return {}
        counts: dict[str, int] = {}
        for metadata in result.get("metadatas") or []:
            if not isinstance(metadata, dict):
                continue
            doc_id = str(metadata.get("doc_id") or "")
            if doc_id:
                counts[doc_id] = counts.get(doc_id, 0) + 1
        return counts


@lru_cache(maxsize=1)
def get_vector_store() -> VectorStore:
    settings = get_settings()
    if settings.vector_store == "chroma":
        return ChromaVectorStore(
            path=str(settings.chroma_path),
            url=settings.chroma_url,
            collection=settings.chroma_collection,
            search_ef=settings.chroma_search_ef,
        )
    if settings.vector_store in {"", "memory", "none"}:
        return MemoryVectorStore()
    raise RuntimeError(f"unknown vector store: {settings.vector_store}")


def vector_store_info() -> dict[str, Any]:
    settings = get_settings()
    info: dict[str, Any] = {
        "provider": settings.vector_store or "memory",
        "collection": settings.chroma_collection if settings.vector_store == "chroma" else None,
    }
    store = get_vector_store()
    if isinstance(store, ChromaVectorStore):
        info["location"] = store.location
        info["count"] = store.count()
    return info


def invalidate(kb_id: str | None = None) -> None:
    get_vector_store().invalidate(kb_id)

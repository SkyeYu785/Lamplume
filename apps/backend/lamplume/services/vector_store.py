"""Chroma-backed vector storage.

Only child chunks are indexed. Parent text stays in SQLite and is joined back
at retrieval time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

import numpy as np

from ..config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class VectorRecord:
    id: str
    text: str
    embedding: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)


class ChromaVectorStore:
    name = "chroma"

    def __init__(
        self,
        path: str,
        url: str,
        collection: str,
        search_ef: int = 100,
        dimension: int | None = None,
    ) -> None:
        try:
            import chromadb
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "缺少 chromadb 依赖：请执行 pip install -e \"./apps/backend\""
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

        self.collection_name = self._resolve_collection_name(collection, dimension)
        metadata: dict[str, Any] = {
            "hnsw:space": "cosine",
            "hnsw:search_ef": search_ef,
            "hnsw:construction_ef": max(200, search_ef * 2),
        }
        if dimension:
            metadata["embedding_dim"] = int(dimension)
        self._collection = self._client.get_or_create_collection(
            name=self.collection_name,
            metadata=metadata,
        )
        if dimension and self.collection_name == collection:
            try:
                existing_meta = dict(self._collection.metadata or {})
                if existing_meta.get("embedding_dim") != int(dimension):
                    existing_meta["embedding_dim"] = int(dimension)
                    self._collection.modify(metadata=existing_meta)
            except Exception:  # noqa: BLE001 - metadata backfill is best effort
                pass

    def _collection_dimension(self, existing: Any) -> int | None:
        metadata = getattr(existing, "metadata", None) or {}
        raw = metadata.get("embedding_dim") if isinstance(metadata, dict) else None
        try:
            if raw is not None and int(raw) > 0:
                return int(raw)
        except (TypeError, ValueError):
            pass
        try:
            sample = existing.get(limit=1, include=["embeddings"])
            embeddings = sample.get("embeddings")
            if embeddings is not None and len(embeddings):
                return len(embeddings[0])
        except Exception:  # noqa: BLE001 - empty or older Chroma collection
            pass
        return None

    def _resolve_collection_name(self, base: str, dimension: int | None) -> str:
        """Keep one collection per embedding dimension so models can be switched safely."""
        if dimension is None:
            return base
        try:
            existing = self._client.get_collection(base)
        except Exception:  # noqa: BLE001 - collection does not exist yet
            return base
        existing_dim = self._collection_dimension(existing)
        if existing_dim is not None:
            return base if existing_dim == int(dimension) else f"{base}_{int(dimension)}"
        try:
            if existing.count() == 0:
                # Legacy empty collection without dimension metadata: safe to recreate.
                self._client.delete_collection(base)
                return base
        except Exception:  # noqa: BLE001 - fall through to an isolated collection
            pass
        return f"{base}_{int(dimension)}"

    def invalidate(self, kb_id: str | None = None) -> None:
        """Chroma has no in-process cache to drop."""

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

    def delete_ids(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        self._collection.delete(ids=chunk_ids)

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
        except Exception as exc:  # noqa: BLE001
            logger.warning("chroma count failed: %s", exc)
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


def _current_embedding_dimension() -> int | None:
    try:
        from .embedding import get_embedder

        return int(get_embedder().dim)
    except Exception:  # noqa: BLE001 - health/delete may run without a live endpoint
        return None


@lru_cache(maxsize=8)
def get_vector_store(dimension: int | None = None) -> ChromaVectorStore:
    settings = get_settings()
    configured = (settings.vector_store or "chroma").lower()
    if configured not in {"", "chroma"}:
        raise RuntimeError(
            f"不支持的向量存储模式：{configured}；memory 模式已移除，"
            "请使用 LAMPLUME_VECTOR_STORE=chroma"
        )
    resolved_dim = dimension if dimension and dimension > 0 else _current_embedding_dimension()
    return ChromaVectorStore(
        path=str(settings.chroma_path),
        url=settings.chroma_url,
        collection=settings.chroma_collection,
        search_ef=settings.chroma_search_ef,
        dimension=resolved_dim,
    )


def vector_store_info() -> dict[str, Any]:
    settings = get_settings()
    store = get_vector_store()
    return {
        "provider": "chroma",
        "collection": store.collection_name,
        "location": store.location,
        "count": store.count(),
    }


def invalidate(kb_id: str | None = None) -> None:
    get_vector_store().invalidate(kb_id)

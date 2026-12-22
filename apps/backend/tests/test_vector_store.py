from __future__ import annotations

import numpy as np
import pytest
from conftest import SAMPLE, upload

from lamplume import db
from lamplume.config import get_settings
from lamplume.services import retrieval
from lamplume.services.embedding import get_embedder
from lamplume.services.vector_store import (
    ChromaVectorStore,
    VectorRecord,
    get_vector_store,
)


def test_chroma_store_is_the_default(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    store = get_vector_store()

    assert isinstance(store, ChromaVectorStore)
    vector = get_embedder().embed_query("最大工作压力")
    hits = store.query(kb["id"], vector, 3)
    assert hits
    assert all(isinstance(chunk_id, str) for chunk_id, _ in hits)


def test_memory_mode_is_rejected(client, kb, monkeypatch):
    monkeypatch.setenv("LAMPLUME_VECTOR_STORE", "memory")
    get_settings.cache_clear()
    get_vector_store.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="memory 模式已移除"):
            get_vector_store()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        get_vector_store.cache_clear()


def test_chroma_store_roundtrip_and_delete(tmp_path):
    store = ChromaVectorStore(
        path=str(tmp_path / "chroma"), url="", collection="lamplume_test"
    )
    records = [
        VectorRecord(
            id="c1",
            text="机械密封的安全库存是 12 套",
            embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
            metadata={"kb_id": "kb1", "doc_id": "d1", "parent_id": "p1", "page": 1, "ordinal": 0},
        ),
        VectorRecord(
            id="c2",
            text="每天工作 8 小时",
            embedding=np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
            metadata={"kb_id": "kb1", "doc_id": "d1", "parent_id": "p1", "page": 1, "ordinal": 1},
        ),
        VectorRecord(
            id="c3",
            text="另一个知识库的文档",
            embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
            metadata={"kb_id": "kb2", "doc_id": "d2", "parent_id": "", "page": 1, "ordinal": 0},
        ),
    ]
    store.upsert(records)

    hits = store.query("kb1", np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), 3)
    assert [chunk_id for chunk_id, _ in hits] == ["c1", "c2"]
    assert hits[0][1] > hits[1][1]

    # SQLite owns the text; Chroma must not store a second copy.
    stored = store._collection.get(ids=["c1", "c2", "c3"], include=["documents"])
    assert stored["documents"] == [None, None, None]

    store.delete("kb1", "d1")
    assert store.query("kb1", np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), 3) == []
    assert store._collection.get(ids=["c1", "c2"])["ids"] == []


def test_vectors_live_in_chroma_not_sqlite(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"

    columns = {
        row["name"] for row in db.query_all("PRAGMA table_info(chunks)")
    }
    assert "embedding" not in columns
    rows = db.query_all(
        "SELECT dim, embedding_sig FROM chunks"
        " WHERE doc_id = ? AND level = 'child'",
        (doc_id,),
    )
    assert rows
    assert all(row["dim"] == 256 for row in rows)
    assert all(row["embedding_sig"] == "hash:hashing-256:256" for row in rows)

    store = get_vector_store()
    stored = store._collection.get(where={"doc_id": doc_id}, include=["documents"])
    assert stored["ids"]
    assert all(document is None for document in stored["documents"])

    hits = client.post(
        "/v1/retrieve",
        json={"kb_id": kb["id"], "query": "E-201 最大工作压力", "top_k": 3},
    ).json()["hits"]
    assert hits
    assert any("0.8MPa" in hit["text"] for hit in hits)
    assert retrieval.get_index(kb["id"]).size == len(rows)

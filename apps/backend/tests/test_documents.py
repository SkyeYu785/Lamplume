from __future__ import annotations

import json

from conftest import SAMPLE, upload
from lamplume import db
from lamplume.services import ingestion
from lamplume.services.parser_core import PARSER_VERSION


def test_health(client):
    response = client.get("/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["embedding"]["provider"] == "hash"


def test_probe_aliases(client):
    assert client.get("/health").json()["status"] == "ok"

    models = client.get("/v1/models").json()
    assert models["object"] == "list"
    assert models["data"][0]["object"] == "model"


def test_liveness_readiness_and_public_config(client):
    assert client.get("/health/live").json() == {"status": "ok"}

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "checks": {"database": True, "embedding": True, "vector_store": True},
        "embedding_provider": "hash",
        "vector_store": "chroma",
    }

    config = client.get("/v1/config").json()
    assert config["web"] == {"kb_console": True, "eval_console": True}
    assert config["embedding"]["provider"] == "hash"
    assert config["answer"] is False
    assert config["llm"]["configured"] is False
    assert config["rerank"]["configured"] is False
    assert config["vector_store"] == "chroma"
    assert "api_key" not in json.dumps(config)


def test_provider_connectivity_checks(client):
    embedding = client.post("/v1/system/test-embedding")
    assert embedding.status_code == 200
    assert embedding.json()["dim"] == 256
    assert embedding.json()["provider"] == "hash"

    assert client.post("/v1/system/test-rerank").status_code == 400
    assert client.post("/v1/system/test-llm").status_code == 400


def test_web_console_mount_and_docs(client):
    assert client.get("/").status_code == 200
    # Client-side route falls back to index.html; /docs must never be swallowed.
    assert client.get("/eval").status_code == 200
    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "text/html" in docs.headers["content-type"]


def test_knowledge_base_crud(client, kb):
    listing = client.get("/v1/knowledge-bases").json()
    assert [item["name"] for item in listing] == ["设备手册"]

    duplicate = client.post("/v1/knowledge-bases", json={"name": "设备手册"})
    assert duplicate.status_code == 409

    patched = client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"description": "泵类"})
    assert patched.status_code == 200
    assert patched.json()["description"] == "泵类"

    assert client.delete(f"/v1/knowledge-bases/{kb['id']}").status_code == 204
    assert client.get(f"/v1/knowledge-bases/{kb['id']}").status_code == 404


def test_upload_parse_and_retrieve(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    assert result["rejected"] == []

    documents = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(documents) == 1
    assert documents[0]["status"] == "ready", documents[0]
    assert documents[0]["chunk_count"] > 0

    chunks = client.get(f"/v1/documents/{documents[0]['id']}/chunks").json()
    assert chunks["total"] == documents[0]["chunk_count"]
    assert all(item["level"] == "child" for item in chunks["items"])
    assert all(item["tokens"] > 0 for item in chunks["items"])
    assert any("0.8MPa" in item["text"] for item in chunks["items"])

    matched = client.get(
        f"/v1/documents/{documents[0]['id']}/chunks", params={"q": "0.8MPa"}
    ).json()
    assert matched["total"] >= 1
    assert all("0.8MPa" in item["text"] for item in matched["items"])
    missing = client.get(
        f"/v1/documents/{documents[0]['id']}/chunks", params={"q": "不存在的关键词"}
    ).json()
    assert missing == {"total": 0, "items": []}

    response = client.post(
        "/v1/retrieve",
        json={"kb_id": kb["id"], "query": "E-201 最大工作压力是多少", "top_k": 3},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["hits"], payload
    assert payload["total_chunks"] >= 1
    assert any("0.8MPa" in hit["text"] for hit in payload["hits"])
    assert payload["hits"][0]["doc_name"] == "E-201.md"

    top = payload["hits"][0]
    assert top["tokens"] > 0
    assert top["parent_id"]
    assert top["context"]
    assert len(top["context"]) >= len(top["text"])
    assert top["meta"]["heading"].startswith("E-201 离心泵")


def test_retrieve_can_skip_parent_context(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    payload = client.post(
        "/v1/retrieve",
        json={"kb_id": kb["id"], "query": "机械密封", "include_context": False},
    ).json()

    assert payload["hits"]
    assert all(hit["context"] is None for hit in payload["hits"])


def test_retrieval_modes(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    for mode in ("hybrid", "vector", "keyword"):
        response = client.post(
            "/v1/retrieve",
            json={"kb_id": kb["id"], "query": "机械密封更换", "top_k": 3, "mode": mode},
        )
        assert response.status_code == 200, response.text
        assert response.json()["hits"], mode


def test_retrieve_unknown_kb(client):
    response = client.post("/v1/retrieve", json={"kb_id": "nope", "query": "x"})
    assert response.status_code == 404


def test_unsupported_file_is_rejected(client, kb):
    result = upload(client, kb["id"], "virus.exe", "MZ")
    assert result["accepted"] == []
    assert result["rejected"][0]["name"] == "virus.exe"


def test_delete_document_removes_chunks(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]

    assert client.delete(f"/v1/documents/{doc_id}").status_code == 204
    assert client.get(f"/v1/documents/{doc_id}").status_code == 404
    assert client.get(f"/v1/documents/{doc_id}/chunks").status_code == 404

    hits = client.post("/v1/retrieve", json={"kb_id": kb["id"], "query": "压力"}).json()["hits"]
    assert hits == []


def _insert_doc(
    kb_id: str,
    doc_id: str,
    name: str,
    *,
    status: str = "ready",
    ext: str = ".md",
    size: int = 100,
    error: str | None = None,
    parser_version: str = PARSER_VERSION,
    source_id: str = "",
    source_path: str = "",
    updated_at: str = "2026-01-01T00:00:00",
) -> None:
    db.execute(
        """
        INSERT INTO documents
            (id, kb_id, name, path, ext, size, status, error, chunk_count, char_count,
             quality, content_hash, parser_version, progress, stage, source_id, source_path,
             created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '{}', '', ?, 0, '', ?, ?, ?, ?)
        """,
        (
            doc_id,
            kb_id,
            name,
            f"/tmp/{doc_id}{ext}",
            ext,
            size,
            status,
            error,
            parser_version,
            source_id,
            source_path,
            updated_at,
            updated_at,
        ),
    )


def test_document_page_filters_sorts_and_reports_facets(client, kb):
    for index in range(25):
        status = "ready"
        error = None
        if index in (20, 21):
            status = "failed"
            error = "解析失败"
        elif index == 22:
            status = "cancelled"
        elif index == 23:
            status = "processing"
        elif index == 24:
            status = "pending"
        _insert_doc(
            kb["id"],
            f"doc-{index:02d}",
            f"doc-{index:02d}.md",
            status=status,
            ext=".md" if index % 2 == 0 else ".txt",
            size=index * 10,
            error=error,
            parser_version="legacy" if index == 0 else PARSER_VERSION,
            source_id="source-1" if index == 23 else "",
            source_path="https://example.com/a" if index == 24 else "",
            updated_at=f"2026-01-{index + 1:02d}T00:00:00",
        )

    first = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"page": 1, "page_size": 10},
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["total"] == 25
    assert payload["page"] == 1
    assert len(payload["items"]) == 10
    assert payload["items"][0]["id"] == "doc-24"
    facets = payload["facets"]
    assert facets["total"] == 25
    assert facets["ready"] == 20
    assert facets["busy"] == 2
    assert facets["failed"] == 2
    assert facets["cancelled"] == 1
    assert facets["outdated"] == 1
    assert facets["total_size"] == sum(index * 10 for index in range(25))
    assert facets["exts"] == [".md", ".txt"]

    clamped = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"page": 99, "page_size": 10},
    ).json()
    assert clamped["page"] == 3
    assert len(clamped["items"]) == 5

    failed = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"status": "failed"},
    ).json()
    assert failed["total"] == 2
    assert {item["id"] for item in failed["items"]} == {"doc-20", "doc-21"}

    cancelled = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"status": "cancelled"},
    ).json()
    assert [item["id"] for item in cancelled["items"]] == ["doc-22"]

    busy = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"status": "busy"},
    ).json()
    assert {item["id"] for item in busy["items"]} == {"doc-23", "doc-24"}

    searched = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"q": "DOC-2"},
    ).json()
    assert searched["total"] == 5

    by_ext = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"ext": ".txt", "page_size": 50},
    ).json()
    assert by_ext["total"] == 12
    assert all(item["ext"] == ".txt" for item in by_ext["items"])

    folder = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"source": "folder"},
    ).json()
    assert [item["id"] for item in folder["items"]] == ["doc-23"]
    web = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"source": "web"},
    ).json()
    assert [item["id"] for item in web["items"]] == ["doc-24"]
    upload_only = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"source": "upload", "page_size": 50},
    ).json()
    assert upload_only["total"] == 23

    by_name = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"sort": "name_asc", "page_size": 5},
    ).json()
    assert [item["id"] for item in by_name["items"]] == [
        "doc-00",
        "doc-01",
        "doc-02",
        "doc-03",
        "doc-04",
    ]

    ids = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/ids",
        params={"status": "cancelled"},
    ).json()
    assert ids == {"ids": ["doc-22"]}


def test_document_status_snapshot_is_lightweight(client, kb):
    _insert_doc(kb["id"], "busy-1", "busy.pdf", status="processing", size=2048)
    _insert_doc(kb["id"], "ready-1", "ready.md", status="ready")
    db.execute(
        "UPDATE documents SET progress = 45, stage = '向量化中', chunk_count = 7 WHERE id = ?",
        ("busy-1",),
    )

    response = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/status",
        params=[("ids", "busy-1"), ("ids", "ready-1"), ("ids", "missing")],
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert {item["id"] for item in payload["items"]} == {"busy-1", "ready-1"}
    busy = next(item for item in payload["items"] if item["id"] == "busy-1")
    assert busy["status"] == "processing"
    assert busy["progress"] == 45
    assert busy["stage"] == "向量化中"
    assert busy["chunk_count"] == 7
    assert "quality" not in busy
    assert "name" not in busy
    assert payload["facets"]["busy"] == 1
    assert payload["facets"]["ready"] == 1


def test_cancel_document_uses_cancelled_status(client, kb):
    _insert_doc(kb["id"], "cancel-1", "cancel.txt", status="processing", ext=".txt")

    response = client.post("/v1/documents/cancel-1/cancel")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "cancelled", "doc_id": "cancel-1"}
    row = db.query_one("SELECT status, error FROM documents WHERE id = ?", ("cancel-1",))
    assert row["status"] == "cancelled"
    assert row["error"] is None

    # A late worker start must not overwrite the cancelled state.
    ingestion.process_document("cancel-1")
    row = db.query_one("SELECT status, error FROM documents WHERE id = ?", ("cancel-1",))
    assert row["status"] == "cancelled"
    assert row["error"] is None

    page = client.get(
        f"/v1/knowledge-bases/{kb['id']}/documents/page",
        params={"status": "cancelled"},
    ).json()
    assert [item["id"] for item in page["items"]] == ["cancel-1"]
    assert page["facets"]["cancelled"] == 1
    assert page["facets"]["failed"] == 0

    assert client.post("/v1/documents/cancel-1/cancel").status_code == 409


def test_reindex_outdated_documents_queues_only_outdated(client, kb, monkeypatch):
    _insert_doc(kb["id"], "old-1", "old.md", status="ready", parser_version="legacy")
    _insert_doc(kb["id"], "new-1", "new.md", status="ready")
    _insert_doc(kb["id"], "failed-1", "failed.md", status="failed", parser_version="legacy")
    monkeypatch.setattr(ingestion, "process_document", lambda doc_id: None)

    response = client.post(f"/v1/knowledge-bases/{kb['id']}/documents/reindex-outdated")
    assert response.status_code == 200, response.text
    assert response.json() == {"queued": 1}
    row = db.query_one("SELECT status, error FROM documents WHERE id = ?", ("old-1",))
    assert row["status"] == "pending"
    assert row["error"] is None
    assert (
        db.query_one("SELECT status FROM documents WHERE id = ?", ("failed-1",))["status"]
        == "failed"
    )

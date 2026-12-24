"""Phase 1: embedding contract, ingestion state machine, Chroma recovery,
KB vector rebuild and persistent multi-turn conversations.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from conftest import SAMPLE, ROOT, upload

from lamplume import db
from lamplume.api.conversations import ClosingStreamingResponse
from lamplume.config import get_settings
from lamplume.models import MessageCreate
from lamplume.services import conversation as conversation_service
from lamplume.services import embedding as embedding_service
from lamplume.services import ingestion, retrieval
from lamplume.services.embedding import OpenAIEmbedder, get_embedder
from lamplume.services.llm import LLMUnavailable
from lamplume.services.parsing import parse_file
from lamplume.services.vector_store import (
    ChromaVectorStore,
    get_vector_store,
)


def _clear_caches() -> None:
    get_settings.cache_clear()
    get_embedder.cache_clear()
    get_vector_store.cache_clear()
    retrieval._cache.clear()


@contextmanager
def env_vars(**values: str | None):
    old = {key: os.environ.get(key) for key in values}
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    _clear_caches()
    try:
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _clear_caches()


def test_embedding_config_requires_openai_endpoint(client):
    with env_vars(
        LAMPLUME_EMBEDDING_PROVIDER="openai",
        LAMPLUME_EMBEDDING_BASE_URL="",
        LAMPLUME_EMBEDDING_MODEL="",
    ):
        status = embedding_service.embedding_config_status()
        assert status["provider"] == "openai"
        assert status["configured"] is False
        assert "未配置 embedding" in str(status["error"])

        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["checks"]["embedding"] is False
        assert client.get("/v1/config").json()["embedding"]["configured"] is False
        with pytest.raises(RuntimeError, match="未配置 embedding"):
            embedding_service.require_embedding_configured()

    # Legacy "auto" resolves to the only supported V1 provider.
    with env_vars(
        LAMPLUME_EMBEDDING_PROVIDER="auto",
        LAMPLUME_EMBEDDING_BASE_URL="",
        LAMPLUME_EMBEDDING_MODEL="",
    ):
        status = embedding_service.embedding_config_status()
        assert status["provider"] == "openai"
        assert status["configured"] is False

    # sentence-transformers is not a V1 desktop provider.
    with env_vars(
        LAMPLUME_EMBEDDING_PROVIDER="sentence-transformers",
        LAMPLUME_EMBEDDING_BASE_URL="http://localhost/v1",
        LAMPLUME_EMBEDDING_MODEL="bge",
    ):
        assert embedding_service.embedding_config_status()["configured"] is False

    with env_vars(
        LAMPLUME_EMBEDDING_PROVIDER="openai",
        LAMPLUME_EMBEDDING_BASE_URL="http://127.0.0.1:9999/v1",
        LAMPLUME_EMBEDDING_MODEL="demo-model",
    ):
        status = embedding_service.embedding_config_status()
        assert status["provider"] == "openai"
        assert status["configured"] is True


def test_cli_refuses_to_start_without_embedding(tmp_path: Path):
    env = os.environ.copy()
    env.update(
        {
            "LAMPLUME_DATA_DIR": str(tmp_path / "data"),
            "LAMPLUME_EMBEDDING_PROVIDER": "openai",
            "LAMPLUME_EMBEDDING_BASE_URL": "",
            "LAMPLUME_EMBEDDING_MODEL": "",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "lamplume", "--port", "0"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "未配置 embedding" in (result.stdout + result.stderr)


def test_openai_embedder_discovers_dimension(monkeypatch):
    calls: list[dict] = []

    class FakeResponse:
        def __init__(self, batch: list[str]) -> None:
            self.batch = batch

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "data": [
                    {"index": index, "embedding": [1.0, 2.0, 3.0]}
                    for index in range(len(self.batch))
                ]
            }

    class FakeClient:
        def __init__(self, timeout=None) -> None:
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            calls.append({"url": url, "headers": headers, "json": json})
            return FakeResponse(json["input"])

    monkeypatch.setattr("httpx.Client", FakeClient)
    embedder = OpenAIEmbedder("demo-model", "http://example.test/v1", "secret")
    matrix = embedder.embed_documents(["hello", "world"])

    assert matrix.shape == (2, 3)
    assert embedder.dim == 3
    assert embedder.signature == "openai:demo-model:3"
    assert len(calls) == 1
    assert calls[0]["url"] == "http://example.test/v1/embeddings"
    assert calls[0]["headers"]["Authorization"] == "Bearer secret"
    # Subsequent calls use the cached dimension.
    assert embedder.dim == 3
    assert len(calls) == 1
    assert np.allclose(np.linalg.norm(matrix, axis=1), [1.0, 1.0])


def test_kb_embedding_metadata_and_mismatch(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"

    kb_payload = client.get(f"/v1/knowledge-bases/{kb['id']}").json()
    assert kb_payload["embedding_provider"] == "hash"
    assert kb_payload["embedding_model"] == "hashing-256"
    assert kb_payload["embedding_dim"] == 256
    assert kb_payload["embedding_sig"] == "hash:hashing-256:256"

    with env_vars(LAMPLUME_EMBEDDING_DIM="128"):
        second = upload(
            client,
            kb["id"],
            "E-202.md",
            SAMPLE + "\n\n补充：备用密封件编号 M-77。",
        )
        second_id = second["accepted"][0]["id"]
        document = client.get(f"/v1/documents/{second_id}").json()
        assert document["status"] == "failed"
        assert "不一致" in (document["error"] or "")

        kb_after = client.get(f"/v1/knowledge-bases/{kb['id']}").json()
        assert kb_after["embedding_sig"] == "hash:hashing-256:256"
        assert kb_after["embedding_dim"] == 256

        response = client.post(
            "/v1/retrieve",
            json={"kb_id": kb["id"], "query": "最大工作压力"},
        )
        assert response.status_code == 409
        assert "不一致" in response.json()["detail"]

        # Rebuilding vectors is allowed to switch the KB to the current model.
        rebuild = client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors")
        assert rebuild.status_code == 202
        kb_migrated = client.get(f"/v1/knowledge-bases/{kb['id']}").json()
        assert kb_migrated["embedding_sig"] == "hash:hashing-128:128"
        assert kb_migrated["embedding_dim"] == 128
        assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"

        response = client.post(
            "/v1/retrieve",
            json={"kb_id": kb["id"], "query": "最大工作压力"},
        )
        assert response.status_code == 200
        assert response.json()["hits"]

        # New uploads now use the migrated model.
        third = upload(client, kb["id"], "E-203.md", SAMPLE + "\n\n补充：迁移后的新文档。")
        assert client.get(f"/v1/documents/{third['accepted'][0]['id']}").json()["status"] == "ready"

        # The previously failed upload can be retried after the migration.
        retry = client.post(f"/v1/documents/{second_id}/reindex")
        assert retry.status_code in {200, 202}
        assert client.get(f"/v1/documents/{second_id}").json()["status"] == "ready"

    # Once the old model is restored, the KB index now belongs to the new model.
    assert client.post(
        "/v1/retrieve", json={"kb_id": kb["id"], "query": "最大工作压力"}
    ).status_code == 409


class FailingChromaLikeStore:
    name = "chroma"

    def __init__(self) -> None:
        self.fail = True
        self.status_at_upsert: str | None = None
        self.records = []

    def invalidate(self, kb_id: str | None = None) -> None:
        return None

    def delete(self, kb_id: str, doc_id: str | None = None) -> None:
        if doc_id is None:
            self.records = [r for r in self.records if r.metadata.get("kb_id") != kb_id]
        else:
            self.records = [
                r
                for r in self.records
                if not (
                    r.metadata.get("kb_id") == kb_id
                    and r.metadata.get("doc_id") == doc_id
                )
            ]

    def upsert(self, records) -> None:
        if self.fail:
            if records:
                self.status_at_upsert = db.query_one(
                    "SELECT status FROM documents WHERE id = ?",
                    (records[0].metadata["doc_id"],),
                )["status"]
            raise RuntimeError("chroma write boom")
        self.records.extend(records)

    def query(self, kb_id: str, vector, limit: int) -> list[tuple[str, float]]:
        rows = [r for r in self.records if r.metadata.get("kb_id") == kb_id]
        if not rows or limit <= 0:
            return []
        query = np.asarray(vector, dtype=np.float32)
        scored = []
        for record in rows:
            candidate = np.asarray(record.embedding, dtype=np.float32)
            denominator = float(np.linalg.norm(query) * np.linalg.norm(candidate)) or 1.0
            scored.append((record.id, float(np.dot(query, candidate) / denominator)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]

    def doc_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self.records:
            doc_id = str(record.metadata.get("doc_id") or "")
            counts[doc_id] = counts.get(doc_id, 0) + 1
        return counts


def test_chroma_write_failure_keeps_document_indexed_and_startup_backfills(client, kb, monkeypatch):
    fake = FailingChromaLikeStore()
    monkeypatch.setattr("lamplume.services.ingestion.get_vector_store", lambda *_: fake)
    monkeypatch.setattr("lamplume.services.retrieval.get_vector_store", lambda *_: fake)

    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    document = client.get(f"/v1/documents/{doc_id}").json()
    assert document["status"] == "indexed"
    assert "向量索引写入失败" in (document["error"] or "")
    assert fake.status_at_upsert == "indexed"

    rows = db.query_all(
        "SELECT id FROM chunks WHERE doc_id = ? AND level = 'child'", (doc_id,)
    )
    assert rows

    # indexed documents are not retrieved.
    hits = client.post(
        "/v1/retrieve", json={"kb_id": kb["id"], "query": "最大工作压力"}
    ).json()["hits"]
    assert hits == []

    fake.fail = False
    summary = ingestion.reconcile_vectors_on_startup()
    assert summary["synced"] == 1
    assert summary["failed"] == 0
    assert len(fake.records) == document["chunk_count"]

    repaired = client.get(f"/v1/documents/{doc_id}").json()
    assert repaired["status"] == "ready"
    assert repaired["error"] is None
    hits = client.post(
        "/v1/retrieve", json={"kb_id": kb["id"], "query": "最大工作压力"}
    ).json()["hits"]
    assert hits
    assert any("0.8MPa" in hit["text"] for hit in hits)


def test_chroma_startup_repairs_missing_vectors(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"
    chunk_count = client.get(f"/v1/documents/{doc_id}").json()["chunk_count"]

    # Simulate a missing Chroma index (SQLite text is the source of truth).
    store = get_vector_store()
    assert isinstance(store, ChromaVectorStore)
    store.delete(kb["id"], doc_id)
    assert store.count(kb["id"]) == 0
    db.execute(
        "UPDATE documents SET status = 'indexed', error = NULL WHERE id = ?", (doc_id,)
    )

    summary = ingestion.reconcile_vectors_on_startup()
    assert summary["synced"] == 1
    assert summary["failed"] == 0
    assert store.count(kb["id"]) == chunk_count
    assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"

    hits = client.post(
        "/v1/retrieve", json={"kb_id": kb["id"], "query": "最大工作压力", "top_k": 3}
    ).json()["hits"]
    assert hits
    assert any("0.8MPa" in hit["text"] for hit in hits)


def test_rebuild_kb_vectors_endpoint_restores_chroma(client, kb, tmp_path):
    with env_vars(
        LAMPLUME_VECTOR_STORE="chroma",
        LAMPLUME_CHROMA_PATH=str(tmp_path / "chroma"),
    ):
        result = upload(client, kb["id"], "E-201.md", SAMPLE)
        doc_id = result["accepted"][0]["id"]
        chunk_count = client.get(f"/v1/documents/{doc_id}").json()["chunk_count"]
        store = get_vector_store()
        assert isinstance(store, ChromaVectorStore)
        assert store.count(kb["id"]) == chunk_count

        store.delete(kb["id"])
        assert store.count(kb["id"]) == 0

        response = client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors")
        assert response.status_code == 202
        assert response.json()["status"] == "queued"
        assert store.count(kb["id"]) == chunk_count
        assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"

        hits = client.post(
            "/v1/retrieve", json={"kb_id": kb["id"], "query": "机械密封", "top_k": 3}
        ).json()["hits"]
        assert hits


def test_per_type_chunk_settings_are_read_from_env():
    with env_vars(
        LAMPLUME_TABLE_CHILD_TOKENS="160",
        LAMPLUME_TABLE_OVERLAP_TOKENS="12",
        LAMPLUME_CODE_CHILD_TOKENS="240",
        LAMPLUME_CODE_OVERLAP_TOKENS="24",
        LAMPLUME_SUBTITLE_CHILD_TOKENS="200",
        LAMPLUME_SUBTITLE_OVERLAP_TOKENS="16",
    ):
        settings = get_settings()
        assert settings.table_child_tokens == 160
        assert settings.table_overlap_tokens == 12
        assert settings.code_child_tokens == 240
        assert settings.code_overlap_tokens == 24
        assert settings.subtitle_child_tokens == 200
        assert settings.subtitle_overlap_tokens == 16


def test_pdf_pypdf_fallback_marks_headings_and_warns(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "manual.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("Helvetica", 16)
    pdf.drawString(72, 760, "Pump Manual")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(
        72,
        730,
        "This is a long paragraph describing the pump maintenance procedure in detail.",
    )
    pdf.showPage()
    pdf.save()

    with env_vars(LAMPLUME_PDF_ENGINE="pypdf"):
        parsed = parse_file(path)
        assert parsed.meta["engine"] == "pypdf"
        text = "\n".join(section.text for section in parsed.sections if section.text)
        assert "# Pump Manual" in text
        quality = ingestion._quality_report(parsed, [])
        assert any("pypdf" in warning for warning in quality["warnings"])


def test_rebuild_kb_vectors_keeps_vectors_in_chroma(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    chunk_count = client.get(f"/v1/documents/{doc_id}").json()["chunk_count"]
    assert client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors").status_code == 202
    assert client.get(f"/v1/documents/{doc_id}").json()["status"] == "ready"
    assert get_vector_store().count(kb["id"]) == chunk_count
    hits = client.post(
        "/v1/retrieve", json={"kb_id": kb["id"], "query": "机械密封", "top_k": 3}
    ).json()["hits"]
    assert hits


def test_rebuild_vectors_job_status_conflict_and_failure(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)

    idle = client.get(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors").json()
    assert idle["status"] == "idle"
    assert idle["active"] is False

    started = client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors")
    assert started.status_code == 202
    assert started.json()["status"] == "queued"
    job_id = started.json()["id"]

    status = client.get(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors").json()
    assert status["id"] == job_id
    assert status["status"] == "done", status
    assert status["active"] is False
    assert status["progress"] == 1.0
    assert status["total_count"] == 1
    assert status["done_count"] == 1
    assert status["failed_count"] == 0
    assert status["errors"] == []
    assert status["finished_at"]
    assert client.get(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors/status").json()["id"] == job_id

    # One active job per knowledge base; a recovered/settled job can be retried.
    blocked = ingestion.create_vector_rebuild_job(kb["id"])
    conflict = client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors")
    assert conflict.status_code == 409
    db.execute(
        "UPDATE vector_rebuild_jobs SET status = 'running' WHERE id = ?", (blocked["id"],)
    )
    assert ingestion.recover_interrupted_vector_rebuilds() >= 1
    recovered = db.query_one("SELECT * FROM vector_rebuild_jobs WHERE id = ?", (blocked["id"],))
    assert recovered["status"] == "failed"
    assert "重启" in recovered["error"]

    # Failed documents are reported in the job payload and progress completes.
    fake = FailingChromaLikeStore()
    monkeypatch.setattr("lamplume.services.ingestion.get_vector_store", lambda *_: fake)
    retried = client.post(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors")
    assert retried.status_code == 202
    failed_job = client.get(f"/v1/knowledge-bases/{kb['id']}/rebuild-vectors").json()
    assert failed_job["status"] == "done", failed_job
    assert failed_job["done_count"] == 1
    assert failed_job["failed_count"] == 1
    assert failed_job["progress"] == 1.0
    assert failed_job["errors"]
    assert "chroma write boom" in failed_job["errors"][0]
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert docs[0]["status"] == "indexed"
    assert "向量重建失败" in (docs[0]["error"] or "")


class ConversationLLM:
    model = "fake-llm"

    def __init__(self, rewrite: str | None = None, fail_rewrite: bool = False) -> None:
        self.rewrite = rewrite
        self.fail_rewrite = fail_rewrite
        self.rewrite_calls = 0
        self.answer_calls = 0
        self.answer_prompts: list[list[dict]] = []

    def chat(self, messages, **kwargs) -> str:
        if "检索查询改写助手" in messages[0]["content"]:
            self.rewrite_calls += 1
            if self.fail_rewrite:
                raise RuntimeError("rewrite failed")
            return self.rewrite or ""
        self.answer_calls += 1
        self.answer_prompts.append(messages)
        return "E-201 的最大工作压力是 0.8MPa [1]。"


def _install_llm(monkeypatch, fake: ConversationLLM) -> None:
    monkeypatch.setattr("lamplume.services.conversation.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)


def test_conversations_multiturn_rewrite_persistence_and_stateless_answer(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    fake = ConversationLLM(rewrite="E-201 离心泵的技术参数是什么？")
    _install_llm(monkeypatch, fake)

    created = client.post("/v1/conversations", json={"kb_id": kb["id"]})
    assert created.status_code == 201
    conversation = created.json()
    conv_id = conversation["id"]
    assert conversation["title"] == ""
    assert conversation["message_count"] == 0

    first = client.post(
        f"/v1/conversations/{conv_id}/messages",
        json={"content": "E-201 最大工作压力是多少？"},
    )
    assert first.status_code == 200, first.text
    first_payload = first.json()
    assert fake.rewrite_calls == 0
    assert fake.answer_calls == 1
    assert first_payload["user_message"]["seq"] == 1
    assert first_payload["user_message"]["role"] == "user"
    assert first_payload["assistant_message"]["seq"] == 2
    assert first_payload["assistant_message"]["role"] == "assistant"
    assert "0.8MPa" in first_payload["assistant_message"]["content"]
    first_meta = first_payload["assistant_message"]["meta"]
    assert first_meta["query_used"] == "E-201 最大工作压力是多少？"
    assert first_meta["rewritten"] is False
    assert first_meta["refused"] is False
    assert first_meta["citations"]
    assert first_payload["conversation"]["title"] == "E-201 最大工作压力是多少？"
    assert first_payload["conversation"]["message_count"] == 2

    followup = client.post(
        f"/v1/conversations/{conv_id}/messages",
        json={"content": "它适用什么介质温度？"},
    )
    assert followup.status_code == 200, followup.text
    followup_payload = followup.json()
    assert fake.rewrite_calls == 1
    assert fake.answer_calls == 2
    second_meta = followup_payload["assistant_message"]["meta"]
    assert second_meta["query_used"] == "E-201 离心泵的技术参数是什么？"
    assert second_meta["rewritten"] is True
    assert followup_payload["assistant_message"]["seq"] == 4
    # History is included as context in the answer prompt, while sources stay
    # the retrieval evidence.
    answer_prompt = fake.answer_prompts[-1][1]["content"]
    assert "【对话历史】" in answer_prompt
    assert "它适用什么介质温度？" in answer_prompt
    assert "【资料】" in answer_prompt

    detail = client.get(f"/v1/conversations/{conv_id}").json()
    assert [message["seq"] for message in detail["messages"]] == [1, 2, 3, 4]
    assert [message["role"] for message in detail["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert detail["messages"][1]["meta"]["query_used"] == "E-201 最大工作压力是多少？"
    assert detail["messages"][3]["meta"]["query_used"] == "E-201 离心泵的技术参数是什么？"

    listing = client.get("/v1/conversations", params={"kb_id": kb["id"]}).json()
    assert [item["id"] for item in listing] == [conv_id]
    assert listing[0]["message_count"] == 4

    patched = client.patch(f"/v1/conversations/{conv_id}", json={"title": "泵参数问答"})
    assert patched.status_code == 200
    assert patched.json()["title"] == "泵参数问答"

    # POST /v1/answer remains stateless and does not create messages.
    stateless = client.post(
        "/v1/answer", json={"kb_id": kb["id"], "query": "最大工作压力"}
    ).json()
    assert stateless["query_used"] == "最大工作压力"
    assert len(client.get(f"/v1/conversations/{conv_id}/messages").json()) == 4

    assert client.delete(f"/v1/conversations/{conv_id}").status_code == 204
    assert client.get(f"/v1/conversations/{conv_id}").status_code == 404
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", (conv_id,)
    )["n"] == 0


def test_conversation_rewrite_failure_falls_back_to_original_question(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    fake = ConversationLLM(fail_rewrite=True)
    _install_llm(monkeypatch, fake)
    conv_id = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()["id"]

    assert client.post(
        f"/v1/conversations/{conv_id}/messages", json={"content": "最大工作压力"}
    ).status_code == 200
    followup = client.post(
        f"/v1/conversations/{conv_id}/messages", json={"content": "那介质温度呢？"}
    )
    assert followup.status_code == 200
    meta = followup.json()["assistant_message"]["meta"]
    assert meta["query_used"] == "那介质温度呢？"
    assert meta["rewritten"] is False
    assert fake.rewrite_calls == 1
    assert fake.answer_calls == 2


def test_conversation_llm_failure_persists_nothing_and_kb_cascade(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    conv_id = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()["id"]

    def unavailable():
        raise LLMUnavailable("LLM 不可用")

    monkeypatch.setattr("lamplume.services.answer.get_llm", unavailable)
    response = client.post(
        f"/v1/conversations/{conv_id}/messages", json={"content": "最大工作压力"}
    )
    assert response.status_code == 503
    assert client.get(f"/v1/conversations/{conv_id}/messages").json() == []

    # Creating a conversation, then deleting the KB cascades to conversations.
    other = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()["id"]
    assert other
    assert client.delete(f"/v1/knowledge-bases/{kb['id']}").status_code == 204
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM conversations WHERE kb_id = ?", (kb["id"],)
    )["n"] == 0
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", (other,)
    )["n"] == 0


class StreamConversationLLM:
    model = "fake-stream-llm"

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.stream_calls = 0

    async def async_chat_stream(self, messages, **kwargs):
        self.stream_calls += 1
        midpoint = max(1, len(self.answer) // 2)
        yield self.answer[:midpoint]
        yield self.answer[midpoint:]


def _sse_events(response) -> list[dict]:
    events: list[dict] = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def test_conversation_regenerate_replaces_last_answer(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    fake = StreamConversationLLM("E-201 的最大工作压力是 0.8MPa [1]。")
    monkeypatch.setattr("lamplume.services.conversation.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    conv_id = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()["id"]
    empty = client.post(f"/v1/conversations/{conv_id}/regenerate/stream")
    assert empty.status_code == 400
    missing = client.post("/v1/conversations/missing/regenerate/stream")
    assert missing.status_code == 404

    first = client.post(
        f"/v1/conversations/{conv_id}/messages/stream",
        json={"content": "E-201 最大工作压力是多少？"},
    )
    assert first.status_code == 200, first.text
    first_final = _sse_events(first)[-1]
    assert first_final["type"] == "final"
    first_assistant = first_final["assistant_message"]
    first_user = first_final["user_message"]
    assert "0.8MPa" in first_assistant["content"]
    assert first_assistant["meta"]["citations"]
    assert len(client.get(f"/v1/conversations/{conv_id}").json()["messages"]) == 2

    fake.answer = "重新生成：E-201 的最大工作压力为 0.8MPa [1]。"
    again = client.post(f"/v1/conversations/{conv_id}/regenerate/stream")
    assert again.status_code == 200, again.text
    events = _sse_events(again)
    assert any(event.get("type") == "delta" for event in events)
    regenerated = events[-1]
    assert regenerated["type"] == "final"
    assert regenerated["assistant_message"]["id"] == first_assistant["id"]
    assert regenerated["assistant_message"]["seq"] == first_assistant["seq"]
    assert regenerated["assistant_message"]["content"].startswith("重新生成：")
    assert regenerated["assistant_message"]["meta"]["citations"]
    assert regenerated["user_message"]["id"] == first_user["id"]
    assert regenerated["conversation"]["message_count"] == 2
    assert fake.stream_calls == 2

    detail = client.get(f"/v1/conversations/{conv_id}").json()
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"].startswith("重新生成：")


def test_stream_disconnect_closes_upstream_llm_and_discards_partial_turn(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    closed = False

    class SlowStreamLLM:
        model = "fake-slow-llm"

        async def async_chat_stream(self, messages, **kwargs):
            nonlocal closed
            try:
                yield "部分回答"
                await asyncio.sleep(30)
                yield "不会被发送"
            finally:
                closed = True

    fake = SlowStreamLLM()
    monkeypatch.setattr("lamplume.services.conversation.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)
    conv_id = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()["id"]

    async def consume_until_delta():
        stream = conversation_service.send_message_stream(
            conv_id, MessageCreate(content="最大工作压力")
        )
        deltas = []
        try:
            async for event in stream:
                if event["type"] == "delta":
                    deltas.append(event["text"])
                    break
        finally:
            await stream.aclose()
        await asyncio.sleep(0)
        return deltas

    assert asyncio.run(consume_until_delta()) == ["部分回答"]
    assert closed is True
    assert client.get(f"/v1/conversations/{conv_id}/messages").json() == []


def test_closing_streaming_response_closes_generator_on_client_disconnect():
    closed = False

    async def events():
        nonlocal closed
        try:
            yield b"data: 1\n\n"
            await asyncio.sleep(30)
            yield b"data: 2\n\n"
        finally:
            closed = True

    async def run():
        response = ClosingStreamingResponse(events(), media_type="text/event-stream")
        sent: list[dict] = []

        async def receive():
            while not any(
                item.get("body") == b"data: 1\n\n" for item in sent
            ):
                await asyncio.sleep(0.01)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        await response({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)

    asyncio.run(run())
    assert closed is True

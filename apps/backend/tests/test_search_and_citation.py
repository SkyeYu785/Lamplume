"""Tests for the lean personal search, citation source and exact matching flows."""

from __future__ import annotations

from conftest import SAMPLE, upload

from lamplume.services.answer import _is_refusal
from lamplume.services.retrieval import select_relevant_hits


def test_search_returns_highlighted_snippet(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)

    response = client.post(
        "/v1/search",
        json={"kb_id": kb["id"], "query": "E-201 压力", "mode": "hybrid", "limit": 10},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["hits"]
    top = payload["hits"][0]
    assert top["doc_name"] == "E-201.md"
    assert top["snippet"]
    assert top["highlights"]
    highlighted = "".join(top["snippet"][start:end] for start, end in top["highlights"])
    assert "E-201" in highlighted or "压力" in highlighted


def test_search_filters_out_unrelated_chunks(client, kb):
    upload(
        client,
        kb["id"],
        "resume.md",
        "姓名：余忠业\n\n五年以上软件开发经验，熟悉 TypeScript、React 与 Node.js。",
    )
    upload(
        client,
        kb["id"],
        "project.md",
        "参与嘉立创 EDA 专业版前端开发，负责组件库建设、性能优化与桌面端集成。",
    )

    payload = client.post(
        "/v1/search",
        json={"kb_id": kb["id"], "query": "余忠业", "mode": "hybrid", "limit": 20},
    ).json()
    assert payload["hits"]
    assert all("余忠业" in hit["text"] for hit in payload["hits"])
    assert all(hit["doc_name"] == "resume.md" for hit in payload["hits"])

    natural = client.post(
        "/v1/search",
        json={"kb_id": kb["id"], "query": "EDA 专业版负责什么", "mode": "hybrid", "limit": 20},
    ).json()
    assert natural["hits"]
    assert all("EDA" in hit["text"] or "组件库" in hit["text"] for hit in natural["hits"])
    assert all(hit["doc_name"] == "project.md" for hit in natural["hits"])


def test_search_exact_number_and_code_rank_first(client, kb):
    content = """# 设备清单

型号 E-201 离心泵，金额 12,500 元，日期 2025-12-01。

## 其他说明

日常维护包括检查润滑油和冷却水，确保运行稳定。
"""
    upload(client, kb["id"], "exact.md", content)

    for query, expected in (("E-201", "E-201"), ("12,500", "12,500"), ("2025-12-01", "2025-12-01")):
        payload = client.post(
            "/v1/search",
            json={"kb_id": kb["id"], "query": query, "mode": "hybrid", "limit": 5},
        ).json()
        assert payload["hits"], query
        assert expected in payload["hits"][0]["text"], query


def test_table_chunks_expose_row_metadata(client, kb):
    upload(
        client,
        kb["id"],
        "data.csv",
        "编号,名称,金额\nE-201,离心泵,12500\nE-202,阀门,3200\n",
    )
    doc_id = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()[0]["id"]
    page = client.get(f"/v1/documents/{doc_id}/chunks?limit=50").json()
    table_items = [item for item in page["items"] if item["meta"].get("table")]
    assert table_items
    assert any(item["meta"].get("row_start") for item in table_items)


def test_document_file_endpoint_returns_original(client, kb):
    doc_id = upload(client, kb["id"], "E-201.md", SAMPLE)["accepted"][0]["id"]

    response = client.get(f"/v1/documents/{doc_id}/file")
    assert response.status_code == 200
    assert "E-201" in response.text
    assert "inline" in response.headers.get("content-disposition", "")

    missing = client.get("/v1/documents/missing/file")
    assert missing.status_code == 404


def test_refusal_markers_cover_aggregation_guard():
    assert _is_refusal("资料中没有直接给出总计，无法精确统计。") is True


def test_answer_relevance_filter_drops_weak_tail_hits():
    hits = [
        {
            "chunk_id": "a",
            "text": "姓名：余忠业，五年以上软件开发经验。",
            "scores": {"vector": 0.8, "keyword": 0.5, "exact": 0},
        },
        {
            "chunk_id": "b",
            "text": "参与嘉立创 EDA 专业版前端开发。",
            "scores": {"vector": 0.2, "keyword": 0.0, "exact": 0},
        },
    ]
    selected = select_relevant_hits(hits, "我是谁？", "hybrid")
    assert [hit["chunk_id"] for hit in selected] == ["a"]

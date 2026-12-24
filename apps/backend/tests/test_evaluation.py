from __future__ import annotations

from conftest import SAMPLE, upload

from lamplume.services.evaluation import _case_metrics, _candidate_relevant, _metrics_at, _relevance


def _dataset(client, kb_id: str) -> dict:
    response = client.post(
        "/v1/eval/datasets", json={"kb_id": kb_id, "name": "运维问答", "description": "回归集"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _case(client, dataset_id: str, payload: dict) -> dict:
    response = client.post(f"/v1/eval/datasets/{dataset_id}/cases", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_full_evaluation_flow(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])
    case = _case(client, dataset["id"], {"question": "最大工作压力是多少", "keywords": ["0.8MPa"]})

    assert case["keywords"] == ["0.8MPa"]
    assert client.get(f"/v1/eval/datasets/{dataset['id']}/cases").json()[0]["id"] == case["id"]

    run = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3, "mode": "hybrid"})
    assert run.status_code == 202, run.text

    detail = client.get(f"/v1/eval/runs/{run.json()['id']}").json()
    assert detail["status"] == "done", detail
    assert detail["metrics"]["hit_rate"] == 1.0
    assert detail["metrics"]["recall"] == 1.0
    assert detail["metrics"]["mrr"] > 0
    assert len(detail["results"]) == 1
    assert detail["results"][0]["hits"]


def test_case_requires_labels(client, kb):
    dataset = _dataset(client, kb["id"])
    response = client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases", json={"question": "没有标注的问题"}
    )
    assert response.status_code == 400


def test_case_rejects_foreign_document(client, kb):
    dataset = _dataset(client, kb["id"])
    response = client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "问题", "reference_doc_ids": ["unknown-doc"]},
    )
    assert response.status_code == 400


def test_run_on_empty_dataset_fails(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])
    run = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3})
    detail = client.get(f"/v1/eval/runs/{run.json()['id']}").json()
    assert detail["status"] == "failed"
    assert "用例" in detail["error"]


def test_ndcg_is_bounded_when_a_keyword_repeats():
    hits = [{"doc_id": f"doc-{index}", "text": "最大工作压力 0.8MPa"} for index in range(5)]
    metrics, flags = _case_metrics(hits, set(), set(), ["0.8MPa"], k=5)

    assert metrics["hit"] == 1.0
    assert metrics["ndcg"] <= 1.0
    assert all(flags)


def test_ndcg_uses_each_reference_document_once():
    hits = [
        {"doc_id": "a", "text": "x"},
        {"doc_id": "a", "text": "x"},
        {"doc_id": "b", "text": "y"},
    ]
    metrics, _ = _case_metrics(hits, {"a", "b"}, set(), [], k=3)

    assert metrics["recall"] == 1.0
    assert metrics["mrr"] == 1.0
    # 相关文档出现在第 1、3 位，低于理想排序（第 1、2 位）
    assert round(metrics["ndcg"], 3) == 0.92


def test_chunk_level_labels_are_strict():
    hits = [
        {"chunk_id": "c1", "doc_id": "d1", "text": "无关"},
        {"chunk_id": "c2", "doc_id": "d1", "text": "答案在这里"},
    ]
    metrics, flags = _case_metrics(hits, {"d1"}, {"c2"}, [], k=2)

    assert flags == [False, True]
    assert metrics["mrr"] == 0.5
    assert metrics["recall"] == 1.0


def test_recall_curve_and_candidate_relevance():
    hits = [
        {"chunk_id": "c1", "doc_id": "d1", "text": "无关内容"},
        {"chunk_id": "c2", "doc_id": "d1", "text": "营业收入 8.62亿元"},
    ]
    flags, gains, gold, keywords = _relevance(hits, set(), set(), ["8.62亿元"])

    assert flags == [False, True]
    assert gold == 1
    assert _metrics_at(hits, flags, gains, set(), set(), keywords, gold, 1)["recall"] == 0.0
    assert _metrics_at(hits, flags, gains, set(), set(), keywords, gold, 2)["recall"] == 1.0

    candidate = {"chunk_id": "c2", "doc_id": "d1", "text": "营业收入 8.62亿元"}
    assert _candidate_relevant(candidate, set(), set(), keywords)


def test_chunk_level_labels_are_strict_in_a_run(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    items = client.get(f"/v1/documents/{doc_id}/chunks").json()["items"]
    target = next(item for item in items if "0.8MPa" in item["text"])

    dataset = _dataset(client, kb["id"])
    case = client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "E-201 最大工作压力是多少", "reference_chunk_ids": [target["id"]]},
    )
    assert case.status_code == 201, case.text
    assert case.json()["reference_chunk_ids"] == [target["id"]]

    run = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 5}).json()
    detail = client.get(f"/v1/eval/runs/{run['id']}").json()

    assert detail["status"] == "done", detail
    assert detail["metrics"]["chunk_labeled"] == 1.0
    assert detail["metrics"]["doc_labeled"] == 0.0
    assert detail["metrics"]["hit_rate"] == 1.0
    assert detail["results"][0]["hits"][0]["chunk_id"] == target["id"]


def test_unknown_chunk_id_is_rejected(client, kb):
    dataset = _dataset(client, kb["id"])
    response = client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "问题", "reference_chunk_ids": ["unknown-chunk"]},
    )
    assert response.status_code == 400


def test_no_answer_case_without_labels(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])

    response = client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "公司 CEO 是谁？", "expect_no_answer": True},
    )
    assert response.status_code == 201, response.text
    assert response.json()["expect_no_answer"] is True

    run = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 5}).json()
    detail = client.get(f"/v1/eval/runs/{run['id']}").json()

    assert detail["status"] == "done", detail
    assert detail["metrics"]["no_answer_cases"] == 1.0
    assert detail["metrics"]["no_answer_accuracy"] == 0.0  # retrieval still returns hits
    assert detail["metrics"]["retrieval_cases"] == 0.0


def test_dataset_cascade_delete(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])
    _case(client, dataset["id"], {"question": "压力", "keywords": ["0.8MPa"]})
    run = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3}).json()

    assert client.delete(f"/v1/eval/datasets/{dataset['id']}").status_code == 204
    assert client.get(f"/v1/eval/runs/{run['id']}").status_code == 404


def test_kb_chunk_options_and_case_update(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    options = client.get(f"/v1/knowledge-bases/{kb['id']}/chunks", params={"q": "0.8MPa"})
    assert options.status_code == 200, options.text
    page = options.json()
    assert page["total"] >= 1
    target = page["items"][0]
    assert target["doc_id"] == doc_id
    assert target["doc_name"] == "E-201.md"
    assert "0.8MPa" in target["text"]

    dataset = _dataset(client, kb["id"])
    case = _case(client, dataset["id"], {"question": "原始问题", "keywords": ["0.8MPa"]})

    updated = client.patch(
        f"/v1/eval/cases/{case['id']}",
        json={
            "question": "E-201 最大工作压力是多少",
            "reference_chunk_ids": [target["id"]],
            "reference_doc_ids": [doc_id],
            "expected_answer": "0.8MPa",
        },
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()
    assert payload["id"] == case["id"]
    assert payload["question"] == "E-201 最大工作压力是多少"
    assert payload["reference_chunk_ids"] == [target["id"]]
    assert payload["reference_doc_ids"] == [doc_id]
    assert payload["keywords"] == ["0.8MPa"]
    assert payload["expected_answer"] == "0.8MPa"

    # Partial update keeps untouched fields; empty labels are rejected.
    cleared = client.patch(
        f"/v1/eval/cases/{case['id']}",
        json={"reference_chunk_ids": [], "reference_doc_ids": [], "keywords": []},
    )
    assert cleared.status_code == 400
    assert client.patch("/v1/eval/cases/missing", json={"question": "x"}).status_code == 404


def test_run_metadata_update(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])
    _case(client, dataset["id"], {"question": "最大工作压力是多少", "keywords": ["0.8MPa"]})

    first = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3}).json()

    patched = client.patch(
        f"/v1/eval/runs/{first['id']}",
        json={"tags": ["基线", "baseline", "基线", "  "], "note": "调整 top_k 之前"},
    )
    assert patched.status_code == 200, patched.text
    payload = patched.json()
    assert payload["tags"] == ["基线", "baseline"]
    assert payload["note"] == "调整 top_k 之前"

    listing = client.get("/v1/eval/runs", params={"dataset_id": dataset["id"]}).json()
    listed = next(item for item in listing if item["id"] == first["id"])
    assert listed["tags"] == ["基线", "baseline"]
    assert listed["note"] == "调整 top_k 之前"
    assert client.patch("/v1/eval/runs/missing", json={"tags": []}).status_code == 404


def test_run_exports(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = _dataset(client, kb["id"])
    _case(client, dataset["id"], {"question": "最大工作压力是多少", "keywords": ["0.8MPa"]})

    first = client.post(f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3}).json()
    second = client.post(
        f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3, "rerank": False}
    ).json()
    client.patch(
        f"/v1/eval/runs/{first['id']}",
        json={"tags": ["基线", "baseline"], "note": "调整 top_k 之前"},
    )

    report_md = client.get(f"/v1/eval/runs/{first['id']}/export", params={"format": "md"})
    assert report_md.status_code == 200, report_md.text
    assert report_md.headers["content-type"].startswith("text/markdown")
    assert "attachment" in report_md.headers["content-disposition"]
    assert "# 检索评测报告" in report_md.text
    assert "基线" in report_md.text
    assert "调整 top_k 之前" in report_md.text
    assert "逐条结果" in report_md.text

    report_json = client.get(f"/v1/eval/runs/{first['id']}/export", params={"format": "json"})
    assert report_json.status_code == 200
    report_data = report_json.json()
    assert report_data["kind"] == "retrieval-report"
    assert report_data["dataset"] == "运维问答"
    assert report_data["tags"] == ["基线", "baseline"]
    assert len(report_data["results"]) == 1

    results_csv = client.get(
        f"/v1/eval/runs/{first['id']}/export",
        params={"format": "csv", "scope": "results"},
    )
    assert results_csv.status_code == 200, results_csv.text
    assert results_csv.headers["content-type"].startswith("text/csv")
    lines = results_csv.text.strip().splitlines()
    assert lines[0].startswith("case_id,question,hit,recall")
    assert "最大工作压力是多少" in lines[1]

    results_json = client.get(
        f"/v1/eval/runs/{first['id']}/export",
        params={"format": "json", "scope": "results"},
    ).json()
    assert results_json["kind"] == "retrieval-results"
    assert len(results_json["results"]) == 1

    compare_md = client.get(
        "/v1/eval/compare/export",
        params={"a": first["id"], "b": second["id"], "kind": "retrieval", "format": "md"},
    )
    assert compare_md.status_code == 200, compare_md.text
    assert "# 检索评测对比报告" in compare_md.text
    assert "指标对比" in compare_md.text
    assert "逐条差异" in compare_md.text

    compare_csv = client.get(
        "/v1/eval/compare/export",
        params={"a": first["id"], "b": second["id"], "kind": "retrieval", "format": "csv"},
    )
    assert compare_csv.status_code == 200, compare_csv.text
    assert compare_csv.text.startswith("case_id,question,changed")

    assert client.get(f"/v1/eval/runs/{first['id']}/export", params={"format": "xlsx"}).status_code == 422
    assert client.get("/v1/eval/runs/missing/export").status_code == 404

from __future__ import annotations

import json

from conftest import SAMPLE, upload

from lamplume.services import eval_generation


def _is_judge(messages) -> bool:
    return "质量审核员" in messages[0]["content"]


class FakeLLM:
    """Generate one short QA per chunk and approve every candidate."""

    def __init__(self) -> None:
        self.calls = 0
        self.judge_calls = 0

    def chat(self, messages, **kwargs):
        payload = json.loads(messages[-1]["content"])
        if _is_judge(messages):
            self.judge_calls += 1
            verdicts = [
                {"id": item["id"], "pass": True, "reason": "事实一致"} for item in payload
            ]
            return json.dumps(verdicts, ensure_ascii=False)

        self.calls += 1
        items = []
        for item in payload:
            snippet = " ".join(item["text"].split())[:16]
            items.append(
                {"id": item["id"], "question": f"{snippet}指的是什么？", "answer": snippet}
            )
        return json.dumps(items, ensure_ascii=False)


class BatchFailingLLM(FakeLLM):
    """Reject every multi-chunk generation request so the per-chunk fallback runs."""

    def chat(self, messages, **kwargs):
        if not _is_judge(messages):
            payload = json.loads(messages[-1]["content"])
            if len(payload) > 1:
                self.calls += 1
                return "抱歉，无法生成。"
        return super().chat(messages, **kwargs)


class HalfJudgeLLM(FakeLLM):
    """Approve every other candidate so the quality filter has something to drop."""

    def __init__(self) -> None:
        super().__init__()
        self.judged = 0

    def chat(self, messages, **kwargs):
        if not _is_judge(messages):
            return super().chat(messages, **kwargs)
        payload = json.loads(messages[-1]["content"])
        self.judge_calls += 1
        verdicts = []
        for item in payload:
            passed = self.judged % 2 == 0
            self.judged += 1
            verdicts.append(
                {"id": item["id"], "pass": passed, "reason": "ok" if passed else "不通过"}
            )
        return json.dumps(verdicts, ensure_ascii=False)


def test_auto_dataset_is_generated_for_a_document(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]

    dataset_id = eval_generation.generate_for_document(doc_id, llm=FakeLLM(), force=True)
    assert dataset_id

    datasets = client.get("/v1/eval/datasets").json()
    assert len(datasets) == 1
    dataset = datasets[0]
    assert dataset["document_id"] == doc_id
    assert dataset["name"].endswith("· 自动评测集")

    cases = client.get(f"/v1/eval/datasets/{dataset_id}/cases").json()
    assert cases
    chunk_ids = {item["id"] for item in client.get(f"/v1/documents/{doc_id}/chunks").json()["items"]}
    for case in cases:
        assert case["question"]
        assert case["expected_answer"]
        assert case["reference_chunk_ids"] and set(case["reference_chunk_ids"]) <= chunk_ids

    run = client.post(f"/v1/eval/datasets/{dataset_id}/runs", json={"top_k": 5}).json()
    detail = client.get(f"/v1/eval/runs/{run['id']}").json()
    assert detail["status"] == "done", detail
    assert detail["metrics"]["chunk_labeled"] == len(cases)
    assert detail["metrics"]["stale_chunk_refs"] == 0
    assert detail["metrics"]["hit_rate"] > 0


def test_regeneration_replaces_the_previous_dataset(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]

    first = eval_generation.generate_for_document(doc_id, llm=FakeLLM(), force=True)
    second = eval_generation.generate_for_document(doc_id, llm=FakeLLM(), force=True)

    assert first and second and first != second
    datasets = client.get("/v1/eval/datasets").json()
    assert len(datasets) == 1
    assert datasets[0]["id"] == second


def test_missing_chunks_fall_back_to_single_chunk_requests(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]

    dataset_id = eval_generation.generate_for_document(
        doc_id, llm=BatchFailingLLM(), force=True
    )
    assert dataset_id

    usable = eval_generation._load_chunks(doc_id)
    sampled = eval_generation._pick_chunks(
        usable, eval_generation.get_settings().eval_cases_per_doc
    )
    cases = client.get(f"/v1/eval/datasets/{dataset_id}/cases").json()
    assert len(cases) == len(sampled)

    dataset = client.get("/v1/eval/datasets").json()[0]
    assert "未生成" not in dataset["description"]


def test_quality_judge_drops_low_quality_cases(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]

    dataset_id = eval_generation.generate_for_document(
        doc_id, llm=HalfJudgeLLM(), force=True
    )
    assert dataset_id

    usable = eval_generation._load_chunks(doc_id)
    sampled = eval_generation._pick_chunks(
        usable, eval_generation.get_settings().eval_cases_per_doc
    )
    cases = client.get(f"/v1/eval/datasets/{dataset_id}/cases").json()
    assert 0 < len(cases) < len(sampled)

    dataset = client.get("/v1/eval/datasets").json()[0]
    assert "未通过质量校验" in dataset["description"]
    assert "不补足条数" in dataset["description"]


def test_deleting_the_document_removes_its_dataset(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    assert eval_generation.generate_for_document(doc_id, llm=FakeLLM(), force=True)

    assert client.delete(f"/v1/documents/{doc_id}").status_code == 204
    assert client.get("/v1/eval/datasets").json() == []


def test_parse_cases_drops_unknown_ids_and_empty_rows():
    raw = """```json
    [
      {"id": "c1", "question": "最大工作压力是多少？", "answer": "0.8MPa"},
      {"id": "missing", "question": "不存在", "answer": "x"},
      {"id": "c2", "question": "", "answer": "x"}
    ]
    ```"""
    cases = eval_generation._parse_cases(raw, {"c1", "c2"})
    assert cases == [{"chunk_id": "c1", "question": "最大工作压力是多少？", "answer": "0.8MPa"}]


def test_parse_cases_accepts_ndjson_and_sloppy_keys():
    raw = (
        '[{"id": "c1", "question": "参数一是什么？", "answer": "答案一"}]\n'
        '[{"id": "c2", "question": "参数二是什么？", "answer": "答案二"}]\n'
        '{"id:": "c3", "question": "参数三是什么？", "answer": "答案三"}'
    )
    cases = eval_generation._parse_cases(raw, {"c1", "c2", "c3"})
    assert [case["chunk_id"] for case in cases] == ["c1", "c2", "c3"]


def test_parse_response_keeps_explicit_skips_out_of_cases():
    raw = (
        '[{"id": "c1", "skip": true}, '
        '{"id": "c2", "question": "参数二是什么？", "answer": "答案二"}]'
    )
    cases, skipped = eval_generation._parse_response(raw, {"c1", "c2"})
    assert skipped == {"c1"}
    assert [case["chunk_id"] for case in cases] == ["c2"]


def test_parse_verdicts_accepts_bool_and_string_values():
    raw = '[{"id": "c1", "pass": true}, {"id": "c2", "pass": "false"}, {"id": "c3", "pass": "通过"}]'
    verdicts = eval_generation._parse_verdicts(raw, {"c1", "c2", "c3"})
    assert verdicts == {"c1": True, "c2": False, "c3": True}


def test_regenerate_endpoint_needs_an_llm(client, kb):
    result = upload(client, kb["id"], "E-201.md", SAMPLE)
    doc_id = result["accepted"][0]["id"]
    response = client.post(f"/v1/documents/{doc_id}/eval-dataset")
    assert response.status_code == 400
    assert "LLM" in response.json()["detail"]

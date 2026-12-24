"""Phase 3: answer-level evaluation (LLM judge) runs and API."""

from __future__ import annotations

import os
from contextlib import contextmanager

from conftest import SAMPLE, upload

from lamplume import db
from lamplume.config import get_settings
from lamplume.services.answer_eval import evaluate_dataset
from lamplume.services.llm import LLMUnavailable


class FakeJudge:
    model = "fake-judge"

    def __init__(self) -> None:
        self.judge_calls = 0

    def chat(self, messages, **kwargs) -> str:
        system = messages[0]["content"]
        if system.startswith("你是严格的"):
            self.judge_calls += 1
            return '{"correct":1,"faithful":1,"cited":1,"reason":"数值一致"}'
        question = messages[-1]["content"]
        if "CEO" in question:
            return "根据现有资料无法回答。"
        return "E-201 的最大工作压力为 0.8MPa [1]。"


@contextmanager
def llm_configured():
    old_base = os.environ.get("LAMPLUME_LLM_BASE_URL")
    old_model = os.environ.get("LAMPLUME_LLM_MODEL")
    os.environ["LAMPLUME_LLM_BASE_URL"] = "http://fake-llm.local/v1"
    os.environ["LAMPLUME_LLM_MODEL"] = "fake-llm"
    get_settings.cache_clear()
    try:
        yield
    finally:
        if old_base is None:
            os.environ.pop("LAMPLUME_LLM_BASE_URL", None)
        else:
            os.environ["LAMPLUME_LLM_BASE_URL"] = old_base
        if old_model is None:
            os.environ.pop("LAMPLUME_LLM_MODEL", None)
        else:
            os.environ["LAMPLUME_LLM_MODEL"] = old_model
        get_settings.cache_clear()


def _dataset_with_cases(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = client.post(
        "/v1/eval/datasets", json={"kb_id": kb["id"], "name": "答案评测"}
    ).json()
    client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={
            "question": "E-201 最大工作压力是多少？",
            "expected_answer": "0.8MPa",
            "keywords": ["0.8MPa"],
        },
    )
    client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "公司 CEO 是谁？", "expect_no_answer": True},
    )
    return dataset


def test_answer_eval_api_flow(client, kb, monkeypatch):
    dataset = _dataset_with_cases(client, kb)
    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    with llm_configured():
        created = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs",
            json={"limit": None, "top_k": 5, "mode": "hybrid"},
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["id"]
        assert created.json()["status"] in {"pending", "done"}

        detail = client.get(f"/v1/eval/answer-runs/{run_id}")
        assert detail.status_code == 200
        payload = detail.json()
        assert payload["status"] == "done", payload
        assert payload["case_count"] == 2
        assert payload["config"] == {"limit": None, "top_k": 5, "mode": "hybrid"}
        metrics = payload["metrics"]
        assert metrics["cases"] == 2
        assert metrics["answerable_cases"] == 1
        assert metrics["no_answer_cases"] == 1
        assert metrics["answer_correctness"] == 1.0
        assert metrics["faithfulness"] == 1.0
        assert metrics["citation_rate"] == 1.0
        assert metrics["refusal_accuracy"] == 1.0
        assert metrics["refused_answerable"] == 0
        assert metrics["latency_p50"] >= 0
        assert metrics["latency_p95"] >= 0

        case_ids = {
            item["question"]: item["id"]
            for item in client.get(f"/v1/eval/datasets/{dataset['id']}/cases").json()
        }
        results = payload["results"]
        assert len(results) == 1
        result = results[0]
        assert result["case_id"] == case_ids[result["question"]]
        assert result["question"] == "E-201 最大工作压力是多少？"
        assert result["expected"] == "0.8MPa"
        assert "0.8MPa" in result["answer"]
        assert result["correct"] == 1
        assert result["faithful"] == 1
        assert result["cited"] == 1
        assert result["reason"] == "数值一致"
        assert result["citations"] == [1]
        assert result["latency_ms"] >= 0
        assert result["refused"] is False

        refusals = payload["refusals"]
        assert len(refusals) == 1
        assert refusals[0]["case_id"] == case_ids[refusals[0]["question"]]
        assert refusals[0]["question"] == "公司 CEO 是谁？"
        assert refusals[0]["refused"] is True
        assert refusals[0]["refusal_correct"] == 1
        assert refusals[0]["latency_ms"] >= 0

        listing = client.get(
            "/v1/eval/answer-runs", params={"dataset_id": dataset["id"]}
        ).json()
        assert len(listing) == 1
        assert listing[0]["id"] == run_id
        assert listing[0]["results"] is None
        assert listing[0]["refusals"] is None
        assert listing[0]["metrics"]["answer_correctness"] == 1.0
        assert fake.judge_calls == 1


def test_answer_eval_requires_llm(client, kb):
    dataset = _dataset_with_cases(client, kb)
    response = client.post(f"/v1/eval/datasets/{dataset['id']}/answer-runs", json={})
    assert response.status_code == 400
    assert "LLM" in response.json()["detail"]


def test_answer_eval_empty_dataset_fails(client, kb, monkeypatch):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = client.post(
        "/v1/eval/datasets", json={"kb_id": kb["id"], "name": "空评测集"}
    ).json()
    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    with llm_configured():
        run = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs",
            json={"limit": 10, "top_k": 3, "mode": "keyword"},
        ).json()
        detail = client.get(f"/v1/eval/answer-runs/{run['id']}").json()
        assert detail["status"] == "failed"
        assert "用例" in detail["error"]
        assert detail["config"] == {"limit": 10, "top_k": 3, "mode": "keyword"}


def test_answer_eval_records_llm_failure(client, kb, monkeypatch):
    dataset = _dataset_with_cases(client, kb)

    def unavailable():
        raise LLMUnavailable("LLM 不可用")

    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", unavailable)

    with llm_configured():
        run = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs", json={}
        ).json()
        detail = client.get(f"/v1/eval/answer-runs/{run['id']}").json()
        assert detail["status"] == "failed"
        assert "LLM" in detail["error"]


def test_answer_eval_cascade_delete_and_limit(client, kb, monkeypatch):
    dataset = _dataset_with_cases(client, kb)
    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    report = evaluate_dataset(dataset["id"], limit=1, top_k=3, mode="keyword", llm=fake)
    assert report["cases"] == 1
    assert report["answerable_cases"] == 1
    assert report["no_answer_cases"] == 0
    assert report["results"][0]["latency_ms"] >= 0
    assert report["results"][0]["refused"] is False

    with llm_configured():
        run = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs", json={"limit": 1}
        ).json()
        assert client.get(f"/v1/eval/answer-runs/{run['id']}").json()["case_count"] == 1
        assert client.delete(f"/v1/eval/datasets/{dataset['id']}").status_code == 204
        assert client.get(f"/v1/eval/answer-runs/{run['id']}").status_code == 404
        assert db.query_one("SELECT COUNT(*) AS n FROM answer_eval_runs")["n"] == 0


def test_answer_run_metadata_update(client, kb, monkeypatch):
    dataset = _dataset_with_cases(client, kb)
    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    with llm_configured():
        created = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs",
            json={"limit": None, "top_k": 5, "mode": "hybrid"},
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["id"]

        patched = client.patch(
            f"/v1/eval/answer-runs/{run_id}",
            json={"tags": ["答案基线"], "note": "首轮答案评测"},
        )
        assert patched.status_code == 200, patched.text
        payload = patched.json()
        assert payload["tags"] == ["答案基线"]
        assert payload["note"] == "首轮答案评测"
        assert payload["results"] is not None

        listing = client.get(
            "/v1/eval/answer-runs", params={"dataset_id": dataset["id"]}
        ).json()
        assert listing[0]["tags"] == ["答案基线"]
        assert listing[0]["note"] == "首轮答案评测"
        assert listing[0]["results"] is None
        assert client.patch("/v1/eval/answer-runs/missing", json={"tags": []}).status_code == 404


def test_answer_run_exports(client, kb, monkeypatch):
    dataset = _dataset_with_cases(client, kb)
    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)

    with llm_configured():
        created = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs",
            json={"limit": None, "top_k": 5, "mode": "hybrid"},
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["id"]
        client.patch(
            f"/v1/eval/answer-runs/{run_id}",
            json={"tags": ["答案基线"], "note": "首轮答案评测"},
        )

        report_md = client.get(
            f"/v1/eval/answer-runs/{run_id}/export", params={"format": "md"}
        )
        assert report_md.status_code == 200, report_md.text
        assert "# 答案评测报告" in report_md.text
        assert "答案基线" in report_md.text
        assert "首轮答案评测" in report_md.text
        assert "逐条答案结果" in report_md.text

        report_json = client.get(
            f"/v1/eval/answer-runs/{run_id}/export", params={"format": "json"}
        ).json()
        assert report_json["kind"] == "answer-report"
        assert report_json["dataset"] == "答案评测"
        assert len(report_json["results"]) == 1
        assert len(report_json["refusals"]) == 1

        results_csv = client.get(
            f"/v1/eval/answer-runs/{run_id}/export",
            params={"format": "csv", "scope": "results"},
        )
        assert results_csv.status_code == 200, results_csv.text
        lines = results_csv.text.strip().splitlines()
        assert lines[0].startswith("type,case_id,question,correct")
        assert any(line.startswith("answer,") for line in lines[1:])
        assert any(line.startswith("refusal,") for line in lines[1:])

        compare_md = client.get(
            "/v1/eval/compare/export",
            params={"a": run_id, "b": run_id, "kind": "answer", "format": "md"},
        )
        assert compare_md.status_code == 200, compare_md.text
        assert "# 答案评测对比报告" in compare_md.text
        assert "指标对比" in compare_md.text

        compare_json = client.get(
            "/v1/eval/compare/export",
            params={"a": run_id, "b": run_id, "kind": "answer", "format": "json"},
        ).json()
        assert compare_json["kind"] == "answer-compare"
        assert compare_json["metric_deltas"]

        assert client.get("/v1/eval/answer-runs/missing/export").status_code == 404

"""Progress, cancellation and deletion for evaluation runs."""

from __future__ import annotations

import os
from contextlib import contextmanager

from conftest import SAMPLE, upload

from lamplume import db
from lamplume.config import get_settings
from lamplume.services import answer_eval, evaluation


class FakeJudge:
    model = "fake-judge"

    def __init__(self) -> None:
        self.judge_calls = 0

    def chat(self, messages, **kwargs) -> str:
        system = messages[0]["content"]
        if system.startswith("你是严格的"):
            self.judge_calls += 1
            return '{"correct":1,"faithful":1,"cited":1,"reason":"数值一致"}'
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


def _dataset(client, kb, cases: int = 1) -> dict:
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = client.post(
        "/v1/eval/datasets", json={"kb_id": kb["id"], "name": "控制测试"}
    ).json()
    for index in range(cases):
        response = client.post(
            f"/v1/eval/datasets/{dataset['id']}/cases",
            json={
                "question": f"E-201 最大工作压力是多少？{index}",
                "expected_answer": "0.8MPa",
                "keywords": ["0.8MPa"],
            },
        )
        assert response.status_code == 201, response.text
    return dataset


def test_runs_expose_progress_fields(client, kb, monkeypatch):
    dataset = _dataset(client, kb)
    created = client.post(
        f"/v1/eval/datasets/{dataset['id']}/runs", json={"top_k": 3}
    ).json()
    detail = client.get(f"/v1/eval/runs/{created['id']}").json()
    assert detail["status"] == "done"
    assert detail["total_count"] == 1
    assert detail["done_count"] == 1
    assert detail["progress"] == 1.0

    fake = FakeJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    monkeypatch.setattr("lamplume.services.answer.get_llm", lambda: fake)
    with llm_configured():
        answer = client.post(
            f"/v1/eval/datasets/{dataset['id']}/answer-runs", json={}
        ).json()
        answer_detail = client.get(f"/v1/eval/answer-runs/{answer['id']}").json()
    assert answer_detail["status"] == "done"
    assert answer_detail["total_count"] == 1
    assert answer_detail["done_count"] == 1
    assert answer_detail["progress"] == 1.0


def test_cancel_and_delete_run_endpoints(client, kb):
    dataset = _dataset(client, kb)
    timestamp = db.now()
    db.execute(
        "INSERT INTO eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, created_at, total_count, done_count)"
        " VALUES ('run-live', ?, ?, 'running', '{}', '{}', ?, 5, 2)",
        (dataset["id"], kb["id"], timestamp),
    )
    db.execute(
        "INSERT INTO answer_eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, results, refusals,"
        "  case_count, total_count, done_count, created_at)"
        " VALUES ('answer-live', ?, ?, 'running', '{}', '{}', '[]', '[]', 0, 5, 2, ?)",
        (dataset["id"], kb["id"], timestamp),
    )

    running = client.get("/v1/eval/runs/run-live").json()
    assert running["progress"] == 0.4
    answer_running = client.get("/v1/eval/answer-runs/answer-live").json()
    assert answer_running["progress"] == 0.4

    assert client.delete("/v1/eval/runs/run-live").status_code == 409
    assert client.delete("/v1/eval/answer-runs/answer-live").status_code == 409

    cancelled = client.post("/v1/eval/runs/run-live/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["finished_at"]
    answer_cancelled = client.post("/v1/eval/answer-runs/answer-live/cancel")
    assert answer_cancelled.status_code == 200
    assert answer_cancelled.json()["status"] == "cancelled"

    # A worker that starts after cancellation must not overwrite the state.
    evaluation.execute_run("run-live")
    answer_eval.execute_answer_run("answer-live")
    assert db.query_one("SELECT status FROM eval_runs WHERE id = 'run-live'")["status"] == "cancelled"
    assert (
        db.query_one("SELECT status FROM answer_eval_runs WHERE id = 'answer-live'")["status"]
        == "cancelled"
    )

    assert client.post("/v1/eval/runs/run-live/cancel").status_code == 200
    assert client.delete("/v1/eval/runs/run-live").status_code == 204
    assert client.get("/v1/eval/runs/run-live").status_code == 404
    assert client.delete("/v1/eval/answer-runs/answer-live").status_code == 204
    assert client.get("/v1/eval/answer-runs/answer-live").status_code == 404

    db.execute(
        "INSERT INTO eval_runs (id, dataset_id, kb_id, status, created_at)"
        " VALUES ('run-done', ?, ?, 'done', ?)",
        (dataset["id"], kb["id"], timestamp),
    )
    assert client.post("/v1/eval/runs/run-done/cancel").status_code == 409
    assert client.delete("/v1/eval/runs/run-done").status_code == 204


def test_retrieval_run_stops_when_cancelled(client, kb, monkeypatch):
    dataset = _dataset(client, kb, cases=2)
    timestamp = db.now()
    db.execute(
        "INSERT INTO eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, created_at)"
        " VALUES ('run-cancel', ?, ?, 'pending', ?, '{}', ?)",
        (
            dataset["id"],
            kb["id"],
            '{"top_k": 3, "mode": "hybrid", "rerank": false, "eval_depth": 5}',
            timestamp,
        ),
    )
    original = evaluation.retrieval.retrieve

    def retrieve_then_cancel(*args, **kwargs):
        result = original(*args, **kwargs)
        db.execute(
            "UPDATE eval_runs SET status = 'cancelled', finished_at = ? WHERE id = 'run-cancel'",
            (db.now(),),
        )
        return result

    monkeypatch.setattr("lamplume.services.evaluation.retrieval.retrieve", retrieve_then_cancel)
    evaluation.execute_run("run-cancel")

    row = db.query_one("SELECT * FROM eval_runs WHERE id = 'run-cancel'")
    assert row["status"] == "cancelled"
    assert row["total_count"] == 2
    assert row["done_count"] == 1
    assert row["finished_at"]
    results = db.query_all("SELECT * FROM eval_results WHERE run_id = 'run-cancel'")
    assert results == []


def test_answer_run_stops_when_cancelled(client, kb, monkeypatch):
    dataset = _dataset(client, kb, cases=2)
    timestamp = db.now()
    db.execute(
        "INSERT INTO answer_eval_runs"
        " (id, dataset_id, kb_id, status, config, metrics, results, refusals,"
        "  case_count, created_at)"
        " VALUES ('answer-cancel', ?, ?, 'pending', ?, '{}', '[]', '[]', 0, ?)",
        (
            dataset["id"],
            kb["id"],
            '{"limit": null, "top_k": 3, "mode": "hybrid"}',
            timestamp,
        ),
    )

    class CancellingJudge(FakeJudge):
        def chat(self, messages, **kwargs) -> str:
            reply = super().chat(messages, **kwargs)
            if messages[0]["content"].startswith("你是严格的"):
                db.execute(
                    "UPDATE answer_eval_runs SET status = 'cancelled', finished_at = ?"
                    " WHERE id = 'answer-cancel'",
                    (db.now(),),
                )
            return reply

    fake = CancellingJudge()
    monkeypatch.setattr("lamplume.services.answer_eval.get_llm", lambda: fake)
    answer_eval.execute_answer_run("answer-cancel")

    row = db.query_one("SELECT * FROM answer_eval_runs WHERE id = 'answer-cancel'")
    assert row["status"] == "cancelled"
    assert row["total_count"] == 2
    assert row["done_count"] == 1
    assert row["finished_at"]
    assert fake.judge_calls == 1

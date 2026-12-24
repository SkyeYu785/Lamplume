from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import SAMPLE, upload

from lamplume import db
from lamplume.main import app
from lamplume.services import answer_eval, eval_generation, evaluation

INTERRUPTED = "服务重启中断，可重试"


def test_recover_interrupted_eval_generations(client, kb):
    doc_id = upload(client, kb["id"], "E-201.md", SAMPLE)["accepted"][0]["id"]

    for status in ("pending", "generating"):
        db.execute(
            "UPDATE documents SET eval_status = ?, eval_error = NULL WHERE id = ?",
            (status, doc_id),
        )
        assert eval_generation.recover_interrupted_generations() == 1
        row = db.query_one("SELECT eval_status, eval_error FROM documents WHERE id = ?", (doc_id,))
        assert row["eval_status"] == "failed"
        assert row["eval_error"] == INTERRUPTED

    db.execute(
        "UPDATE documents SET eval_status = 'ready', eval_error = NULL WHERE id = ?", (doc_id,)
    )
    assert eval_generation.recover_interrupted_generations() == 0
    assert db.query_one("SELECT eval_status FROM documents WHERE id = ?", (doc_id,))[
        "eval_status"
    ] == "ready"


def test_recover_interrupted_evaluation_runs(client, kb):
    dataset = client.post(
        "/v1/eval/datasets", json={"kb_id": kb["id"], "name": "中断恢复"}
    ).json()
    timestamp = db.now()
    for status in ("pending", "running", "done", "failed"):
        db.execute(
            "INSERT INTO eval_runs (id, dataset_id, kb_id, status, config, metrics, error, created_at)"
            " VALUES (?, ?, ?, ?, '{}', '{}', ?, ?)",
            (f"run-{status}", dataset["id"], kb["id"], status, "old", timestamp),
        )
        db.execute(
            "INSERT INTO answer_eval_runs"
            " (id, dataset_id, kb_id, status, config, metrics, results, refusals,"
            "  case_count, error, created_at)"
            " VALUES (?, ?, ?, ?, '{}', '{}', '[]', '[]', 0, ?, ?)",
            (f"answer-{status}", dataset["id"], kb["id"], status, "old", timestamp),
        )

    assert evaluation.recover_interrupted_runs() == 2
    assert answer_eval.recover_interrupted_runs() == 2

    for run_id in ("run-pending", "run-running"):
        row = db.query_one("SELECT * FROM eval_runs WHERE id = ?", (run_id,))
        assert row["status"] == "failed"
        assert row["error"] == INTERRUPTED
        assert row["finished_at"]
    for run_id in ("answer-pending", "answer-running"):
        row = db.query_one("SELECT * FROM answer_eval_runs WHERE id = ?", (run_id,))
        assert row["status"] == "failed"
        assert row["error"] == INTERRUPTED
        assert row["finished_at"]
    assert db.query_one("SELECT status FROM eval_runs WHERE id = 'run-done'")["status"] == "done"
    assert db.query_one("SELECT status FROM eval_runs WHERE id = 'run-failed'")["status"] == "failed"
    assert (
        db.query_one("SELECT status FROM answer_eval_runs WHERE id = 'answer-done'")["status"]
        == "done"
    )
    assert (
        db.query_one("SELECT error FROM answer_eval_runs WHERE id = 'answer-failed'")["error"]
        == "old"
    )
    assert evaluation.recover_interrupted_runs() == 0
    assert answer_eval.recover_interrupted_runs() == 0


def test_startup_marks_interrupted_eval_work_as_failed():
    timestamp = db.now()
    db.execute(
        "INSERT INTO knowledge_bases (id, name, created_at, updated_at) VALUES ('kb-1', '库', ?, ?)",
        (timestamp, timestamp),
    )
    for doc_id, eval_status in (("doc-pending", "pending"), ("doc-generating", "generating")):
        db.execute(
            "INSERT INTO documents"
            " (id, kb_id, name, path, status, eval_status, created_at, updated_at)"
            " VALUES (?, 'kb-1', ?, ?, 'ready', ?, ?, ?)",
            (doc_id, f"{doc_id}.md", f"{doc_id}.md", eval_status, timestamp, timestamp),
        )
    db.execute(
        "INSERT INTO eval_datasets (id, kb_id, name, created_at, updated_at)"
        " VALUES ('ds-1', 'kb-1', '评测集', ?, ?)",
        (timestamp, timestamp),
    )
    db.execute(
        "INSERT INTO eval_runs (id, dataset_id, kb_id, status, created_at)"
        " VALUES ('run-1', 'ds-1', 'kb-1', 'running', ?)",
        (timestamp,),
    )
    db.execute(
        "INSERT INTO answer_eval_runs (id, dataset_id, kb_id, status, created_at)"
        " VALUES ('answer-1', 'ds-1', 'kb-1', 'pending', ?)",
        (timestamp,),
    )

    with TestClient(app):
        pass

    docs = db.query_all("SELECT id, eval_status, eval_error FROM documents ORDER BY id")
    assert all(row["eval_status"] == "failed" for row in docs)
    assert all(row["eval_error"] == INTERRUPTED for row in docs)
    run = db.query_one("SELECT status, error, finished_at FROM eval_runs WHERE id = 'run-1'")
    assert run["status"] == "failed"
    assert run["error"] == INTERRUPTED
    assert run["finished_at"]
    answer_run = db.query_one(
        "SELECT status, error, finished_at FROM answer_eval_runs WHERE id = 'answer-1'"
    )
    assert answer_run["status"] == "failed"
    assert answer_run["error"] == INTERRUPTED
    assert answer_run["finished_at"]

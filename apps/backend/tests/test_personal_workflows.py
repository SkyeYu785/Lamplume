"""Tests for ingestion hardening, chunk curation and personal KB sources."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np
import pytest

from lamplume import db
from lamplume.services import folder_sync_scheduler
from lamplume.services import ingestion, parsing
from lamplume.services import sources as sources_service
from lamplume.services.embedding import OpenAIEmbedder
from lamplume.services.parser_core import PARSER_VERSION, parse_file

from conftest import SAMPLE, upload


def test_duplicate_upload_is_rejected(client, kb):
    first = upload(client, kb["id"], "E-201.md", SAMPLE)
    assert first["accepted"]
    second = upload(client, kb["id"], "E-201-copy.md", SAMPLE)
    assert not second["accepted"]
    assert "重复" in second["rejected"][0]["reason"]

    other_kb = client.post("/v1/knowledge-bases", json={"name": "另一个库"}).json()
    assert upload(client, other_kb["id"], "E-201.md", SAMPLE)["accepted"]


def test_parser_version_and_outdated_flag(client, kb):
    doc_id = upload(client, kb["id"], "E-201.md", SAMPLE)["accepted"][0]["id"]
    document = client.get(f"/v1/documents/{doc_id}").json()
    assert document["parser_version"] == PARSER_VERSION
    assert document["parser_outdated"] is False
    assert document["progress"] == 100

    db.execute(
        "UPDATE documents SET parser_version = '2020.01.01' WHERE id = ?", (doc_id,)
    )
    outdated = client.get(f"/v1/documents/{doc_id}").json()
    assert outdated["parser_outdated"] is True


def test_table_truncation_is_reported(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(parsing, "MAX_TABLE_ROWS", 3)
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("name,value\na,1\nb,2\nc,3\nd,4\n", encoding="utf-8")
    parsed = parse_file(csv_path, ".csv")
    assert parsed.meta["truncated"] is True
    quality = ingestion._quality_report(parsed, [])
    assert any("截断" in warning for warning in quality["warnings"])

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "数据"
    sheet.append(["name", "value"])
    for index in range(5):
        sheet.append([f"row{index}", index])
    xlsx_path = tmp_path / "data.xlsx"
    workbook.save(xlsx_path)
    parsed_xlsx = parse_file(xlsx_path, ".xlsx")
    assert parsed_xlsx.meta["truncated"] is True
    assert parsed_xlsx.meta["truncated_sheets"] == ["数据"]
    quality_xlsx = ingestion._quality_report(parsed_xlsx, [])
    assert any("截断" in warning for warning in quality_xlsx["warnings"])


def test_chunk_detail_edit_and_exclude(client, kb):
    doc_id = upload(client, kb["id"], "E-201.md", SAMPLE)["accepted"][0]["id"]
    page = client.get(f"/v1/documents/{doc_id}/chunks?limit=50").json()
    assert page["total"] >= 1
    chunk = page["items"][0]

    detail = client.get(f"/v1/chunks/{chunk['id']}").json()
    assert detail["doc_name"] == "E-201.md"
    assert detail["context"]
    assert detail["excluded"] is False

    edited = client.patch(
        f"/v1/chunks/{chunk['id']}",
        json={"text": "自定义分块内容：机械密封维护周期为 3000 小时。"},
    )
    assert edited.status_code == 200, edited.text
    assert "3000 小时" in edited.json()["text"]

    excluded = client.patch(f"/v1/chunks/{chunk['id']}", json={"excluded": True})
    assert excluded.status_code == 200
    assert excluded.json()["excluded"] is True
    listed = client.get(f"/v1/documents/{doc_id}/chunks?limit=50").json()
    assert listed["items"][0]["excluded"] is True

    hit_ids = {
        hit["chunk_id"]
        for hit in client.post(
            "/v1/retrieve",
            json={"kb_id": kb["id"], "query": "机械密封维护周期", "top_k": 10},
        ).json()["hits"]
    }
    assert chunk["id"] not in hit_ids

    restored = client.patch(f"/v1/chunks/{chunk['id']}", json={"excluded": False})
    assert restored.status_code == 200
    assert restored.json()["excluded"] is False


def test_missing_chunk_returns_structured_error_code(client):
    fetched = client.get("/v1/chunks/missing-chunk")
    assert fetched.status_code == 404
    assert fetched.json()["detail"] == {
        "code": "chunk_not_found",
        "message": "分块不存在",
    }

    patched = client.patch("/v1/chunks/missing-chunk", json={"excluded": True})
    assert patched.status_code == 404
    assert patched.json()["detail"]["code"] == "chunk_not_found"


def test_recover_interrupted_documents(client, kb):
    doc_id = upload(client, kb["id"], "E-201.md", SAMPLE)["accepted"][0]["id"]
    db.execute(
        "UPDATE documents SET status = 'processing', progress = 42 WHERE id = ?",
        (doc_id,),
    )
    recovered = ingestion.recover_interrupted_documents()
    assert doc_id in recovered
    row = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    assert row["status"] == "pending"
    assert row["progress"] == 0
    ingestion.process_document(doc_id)
    assert db.query_one("SELECT status FROM documents WHERE id = ?", (doc_id,))["status"] == "ready"


def test_openai_embedder_retries_and_reports_progress(monkeypatch):
    attempts: list[int] = []

    class FakeResponse:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def raise_for_status(self) -> None:
            if self.fail:
                request = httpx.Request("POST", "http://example.test/v1/embeddings")
                response = httpx.Response(500, request=request)
                raise httpx.HTTPStatusError("server error", request=request, response=response)

        def json(self) -> dict:
            return {"data": [{"index": 0, "embedding": [1.0, 0.0]}]}

    class FakeClient:
        def __init__(self, timeout=None) -> None:
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            attempts.append(1)
            return FakeResponse(fail=len(attempts) == 1)

    monkeypatch.setattr("httpx.Client", FakeClient)
    monkeypatch.setattr("lamplume.services.embedding.time.sleep", lambda _: None)
    progress: list[tuple[int, int]] = []
    embedder = OpenAIEmbedder("demo", "http://example.test/v1", "")
    matrix = embedder.embed_documents(["hello"], on_progress=lambda done, total: progress.append((done, total)))
    assert len(attempts) == 2
    assert matrix.shape == (1, 2)
    assert progress == [(1, 1)]


def test_openai_embedder_splits_inputs_rejected_as_too_large(monkeypatch):
    received: list[list[str]] = []

    class FakeResponse:
        def __init__(self, batch: list[str], rejected: bool) -> None:
            self.batch = batch
            self.rejected = rejected

        def raise_for_status(self) -> None:
            if self.rejected:
                request = httpx.Request("POST", "http://example.test/v1/embeddings")
                response = httpx.Response(
                    500,
                    request=request,
                    json={
                        "error": {
                            "code": 500,
                            "message": "input (516 tokens) is too large to process. "
                            "increase the physical batch size (current batch size: 512)",
                        }
                    },
                )
                raise httpx.HTTPStatusError("server error", request=request, response=response)

        def json(self) -> dict:
            return {
                "data": [
                    {"index": index, "embedding": [1.0, 0.0]}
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
            batch = json["input"]
            received.append(batch)
            return FakeResponse(batch, rejected=any(len(text) > 10 for text in batch))

    monkeypatch.setattr("httpx.Client", FakeClient)
    embedder = OpenAIEmbedder("demo", "http://example.test/v1", "")
    matrix = embedder.embed_documents(["short", "x" * 30, "ok"])

    assert matrix.shape == (3, 2)
    assert np.allclose(np.linalg.norm(matrix, axis=1), [1.0, 1.0, 1.0])
    # The rejected batch is split until every request is accepted.
    assert any(len(batch) == 1 and len(batch[0]) <= 10 for batch in received)


def test_folder_source_sync_add_update_remove(client, kb, tmp_path: Path):
    folder = tmp_path / "notes"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "a.md").write_text("# 会议记录\n\n下周一讨论预算。", encoding="utf-8")
    (folder / ".hidden.md").write_text("hidden", encoding="utf-8")

    created = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources",
        json={"path": str(folder)},
    )
    assert created.status_code == 201, created.text
    source = created.json()
    assert source["document_count"] == 1

    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 1
    assert docs[0]["name"] == "sub/a.md"
    assert docs[0]["status"] == "ready"
    assert docs[0]["source_id"] == source["id"]

    (folder / "sub" / "a.md").write_text("# 会议记录\n\n下周一讨论预算，新增采购计划。", encoding="utf-8")
    synced = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert synced["updated"] == 1
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 1
    chunks = client.get(f"/v1/documents/{docs[0]['id']}/chunks?limit=50").json()
    assert any("新增采购计划" in item["text"] for item in chunks["items"])

    # Renaming a file keeps the content (not treated as a duplicate).
    (folder / "sub" / "a.md").rename(folder / "sub" / "b.md")
    synced = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert synced["added"] == 1
    assert synced["removed"] == 1
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 1
    assert docs[0]["name"] == "sub/b.md"

    (folder / "sub" / "b.md").unlink()
    synced = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert synced["removed"] == 1
    assert client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json() == []
    assert client.get(f"/v1/knowledge-bases/{kb['id']}/sources").json()[0]["document_count"] == 0


def test_folder_sync_job_progress_cancel_and_enabled_patch(client, kb, tmp_path: Path):
    folder = tmp_path / "job-notes"
    folder.mkdir()
    (folder / "a.md").write_text("# 会议记录\n\n下周一讨论预算。", encoding="utf-8")

    created = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources",
        json={"path": str(folder)},
    )
    assert created.status_code == 201, created.text
    source = created.json()
    assert source["enabled"] is True

    # Idle before any job has been created for this source.
    idle = client.get(f"/v1/sources/{source['id']}/sync").json()
    assert idle["status"] == "idle"

    (folder / "a.md").write_text("# 会议记录\n\n下周一讨论预算，新增采购计划。", encoding="utf-8")
    started = client.post(f"/v1/sources/{source['id']}/sync-jobs")
    assert started.status_code == 202, started.text
    assert started.json()["status"] in {"queued", "running", "done"}

    status = client.get(f"/v1/sources/{source['id']}/sync").json()
    assert status["status"] == "done", status
    assert status["progress"] == 100
    assert status["total"] == 1
    assert status["processed"] == 1
    assert status["updated"] == 1
    assert status["errors"] == []
    assert client.get(f"/v1/sources/{source['id']}/sync/status").json()["status"] == "done"
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 1
    chunks = client.get(f"/v1/documents/{docs[0]['id']}/chunks?limit=50").json()
    assert any("新增采购计划" in item["text"] for item in chunks["items"])

    # Disabled sources are skipped by the startup/scheduled sync sweep.
    disabled = client.patch(f"/v1/sources/{source['id']}", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False
    # Partial PATCH keeps the existing name.
    assert disabled.json()["name"] == source["name"]
    (folder / "b.md").write_text("# 新文档\n\n停用期间新增的内容。", encoding="utf-8")
    assert sources_service.sync_all_folder_sources() == []
    assert len(client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()) == 1

    enabled = client.patch(f"/v1/sources/{source['id']}", json={"enabled": True})
    assert enabled.json()["enabled"] is True
    restarted = client.post(f"/v1/sources/{source['id']}/sync-jobs")
    assert restarted.status_code == 202
    final = client.get(f"/v1/sources/{source['id']}/sync").json()
    assert final["status"] == "done"
    assert final["added"] == 1
    assert len(client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()) == 2

    # An active job blocks a second sync request and can be cancelled.
    queued = sources_service.create_folder_sync_job(source["id"])
    conflict = client.post(f"/v1/sources/{source['id']}/sync-jobs")
    assert conflict.status_code == 409
    cancelled = client.post(f"/v1/sources/{source['id']}/sync/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["source_id"] == source["id"]
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["cancel_requested"] is True
    assert db.query_one("SELECT status FROM folder_sync_jobs WHERE id = ?", (queued["id"],))[
        "status"
    ] == "cancelled"
    assert client.patch("/v1/sources/missing", json={"enabled": False}).status_code == 404


def test_recover_interrupted_sync_jobs(client, kb, tmp_path: Path):
    folder = tmp_path / "recover-notes"
    folder.mkdir()
    (folder / "a.md").write_text("hello", encoding="utf-8")
    source = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources", json={"path": str(folder)}
    ).json()
    job = sources_service.create_folder_sync_job(source["id"])
    db.execute("UPDATE folder_sync_jobs SET status = 'running' WHERE id = ?", (job["id"],))
    assert sources_service.recover_interrupted_sync_jobs() >= 1
    recovered = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job["id"],))
    assert recovered["status"] == "failed"
    assert "重启" in recovered["error"]


def test_browse_directories_lists_subfolders(client, tmp_path: Path):
    folder = tmp_path / "library"
    (folder / "beta").mkdir(parents=True)
    (folder / "Alpha").mkdir()
    (folder / ".hidden").mkdir()
    (folder / "note.md").write_text("hello", encoding="utf-8")

    default = client.get("/v1/fs/directories")
    assert default.status_code == 200, default.text
    default_data = default.json()
    assert default_data["path"] == str(Path.home().resolve())
    assert default_data["home"] == str(Path.home())
    assert default_data["roots"]

    listed = client.get("/v1/fs/directories", params={"path": str(folder)})
    assert listed.status_code == 200, listed.text
    data = listed.json()
    assert data["path"] == str(folder.resolve())
    assert data["parent"] == str(folder.resolve().parent)
    assert [item["name"] for item in data["directories"]] == ["Alpha", "beta"]
    assert data["directories"][0]["path"] == str(folder.resolve() / "Alpha")
    assert data["truncated"] is False

    missing = client.get("/v1/fs/directories", params={"path": str(tmp_path / "missing")})
    assert missing.status_code == 400
    not_dir = client.get("/v1/fs/directories", params={"path": str(folder / "note.md")})
    assert not_dir.status_code == 400


def test_url_import_creates_document(client, kb, monkeypatch):
    html = "<html><head><title>网页标题</title></head><body><nav>导航</nav><main><h1>正文</h1><p>网页里的重要信息是蓝色。</p></main></body></html>"

    class FakeResponse:
        status_code = 200
        content = html.encode("utf-8")
        headers = {"content-type": "text/html; charset=utf-8"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self):
            yield self.content

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return FakeResponse()

    monkeypatch.setattr("httpx.Client", FakeClient)
    monkeypatch.setattr(
        "lamplume.services.sources._resolve_host_addresses",
        lambda host, port: ["93.184.216.34"],
    )
    response = client.post(
        f"/v1/knowledge-bases/{kb['id']}/import-url",
        json={"url": "https://example.com/article"},
    )
    assert response.status_code == 202, response.text
    doc_id = response.json()["id"]
    document = client.get(f"/v1/documents/{doc_id}").json()
    assert document["status"] == "ready"
    assert document["name"] == "网页标题"
    chunks = client.get(f"/v1/documents/{doc_id}/chunks?limit=50").json()
    text = "\n".join(item["text"] for item in chunks["items"])
    assert "蓝色" in text
    assert "导航" not in text

    invalid = client.post(
        f"/v1/knowledge-bases/{kb['id']}/import-url",
        json={"url": "file:///etc/passwd"},
    )
    assert invalid.status_code == 400

    private = client.post(
        f"/v1/knowledge-bases/{kb['id']}/import-url",
        json={"url": "http://127.0.0.1:8080/secret"},
    )
    assert private.status_code == 400
    assert "不允许访问" in private.json()["detail"]


def test_auto_sync_info_and_metadata_fast_path(client, kb, tmp_path, monkeypatch):
    folder = tmp_path / "fast-sync"
    folder.mkdir()
    path = folder / "note.md"
    path.write_text("# 笔记\n\n下周一讨论预算。", encoding="utf-8")
    source = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources", json={"path": str(folder)}
    ).json()

    info = client.get("/v1/sources/auto-sync").json()
    assert info == {"enabled": True, "interval_minutes": 15}

    calls = {"count": 0}
    real_sha256 = sources_service.hashlib.sha256

    class HashProxy:
        def sha256(self, data=b""):
            calls["count"] += 1
            return real_sha256(data)

    monkeypatch.setattr(sources_service, "hashlib", HashProxy())
    unchanged = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert unchanged["skipped"] == 1
    assert unchanged["updated"] == 0
    assert calls["count"] == 0

    path.write_text("# 笔记\n\n下周一讨论采购。", encoding="utf-8")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    changed = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert changed["updated"] == 1
    assert calls["count"] >= 1


def test_folder_sync_scheduler_startup_interval_and_backoff(client, kb, tmp_path):
    folder = tmp_path / "scheduled"
    folder.mkdir()
    source = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources", json={"path": str(folder)}
    ).json()
    source_id = source["id"]
    (folder / "a.md").write_text("# 计划\n\n第一版内容。", encoding="utf-8")

    scheduler = folder_sync_scheduler.FolderSyncScheduler(
        interval_seconds=60, startup_ids={source_id}
    )
    job_id = scheduler.run_due_once(now=time.time())
    assert job_id
    job = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job_id,))
    assert job["trigger"] == "startup"
    assert job["status"] == "done"
    assert job["stage"] == ""
    assert job["added"] == 1
    assert job["processing_total"] == 1
    assert job["processing_done"] == job["processing_total"]
    next_iso = scheduler.next_scan_at(source_id)
    assert next_iso is not None
    assert datetime.fromisoformat(next_iso).timestamp() >= time.time() + 50

    (folder / "b.md").write_text("# 新增\n\n定时扫描发现的文档。", encoding="utf-8")
    job_id = scheduler.run_due_once(now=time.time() + 61)
    assert job_id
    job = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job_id,))
    assert job["trigger"] == "scheduled"
    assert job["status"] == "done"
    assert job["added"] == 1

    sources_service.update_folder_source(source_id, enabled=False)
    assert scheduler.run_due_once(now=time.time() + 1000) is None

    sources_service.update_folder_source(source_id, enabled=True)
    folder.rename(tmp_path / "scheduled-moved")
    failed_id = scheduler.run_due_once(now=time.time() + 2000)
    assert failed_id
    failed = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (failed_id,))
    assert failed["trigger"] == "scheduled"
    assert failed["status"] == "failed"
    assert "文件夹不存在" in failed["error"]
    after_first_failure = datetime.fromisoformat(
        scheduler.next_scan_at(source_id) or ""
    ).timestamp()
    assert after_first_failure >= time.time() + 50

    # Second consecutive failure backs off to five minutes.
    assert scheduler.run_due_once(now=time.time() + 61) is not None
    after_second_failure = datetime.fromisoformat(
        scheduler.next_scan_at(source_id) or ""
    ).timestamp()
    assert after_second_failure >= time.time() + 250


def test_folder_sync_scheduler_reschedules_after_manual_scan(client, kb, tmp_path):
    folder = tmp_path / "manual-reschedule"
    folder.mkdir()
    source = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources", json={"path": str(folder)}
    ).json()
    source_id = source["id"]
    (folder / "a.md").write_text("# 初始\n\n启动扫描内容。", encoding="utf-8")
    scheduler = folder_sync_scheduler.FolderSyncScheduler(
        interval_seconds=60, startup_ids={source_id}
    )
    assert scheduler.run_due_once(now=time.time()) is not None
    first_next = datetime.fromisoformat(
        scheduler.next_scan_at(source_id) or ""
    ).timestamp()

    manual_last_scan = first_next - 50
    db.execute(
        "UPDATE folder_sources SET last_scan_at = ? WHERE id = ?",
        (
            datetime.fromtimestamp(manual_last_scan, timezone.utc).isoformat(timespec="seconds"),
            source_id,
        ),
    )
    # The scheduler notices the newer manual scan and does not fire at the old due time.
    assert scheduler.run_due_once(now=first_next + 5) is None
    (folder / "b.md").write_text("# 后续\n\n新的定时扫描内容。", encoding="utf-8")
    job_id = scheduler.run_due_once(now=first_next + 11)
    assert job_id
    job = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job_id,))
    assert job["trigger"] == "scheduled"
    assert job["added"] == 1


def test_auto_sync_skips_mass_delete_and_manual_sync_confirms(client, kb, tmp_path):
    folder = tmp_path / "mass-delete"
    folder.mkdir()
    for index in range(8):
        (folder / f"doc-{index}.md").write_text(
            f"# 文档 {index}\n\n唯一内容编号 {index}。", encoding="utf-8"
        )
    source = client.post(
        f"/v1/knowledge-bases/{kb['id']}/sources", json={"path": str(folder)}
    ).json()
    assert source["document_count"] == 8
    for index in range(7):
        (folder / f"doc-{index}.md").unlink()

    scheduler = folder_sync_scheduler.FolderSyncScheduler(
        interval_seconds=60, startup_ids={source["id"]}
    )
    job_id = scheduler.run_due_once(now=time.time())
    assert job_id
    job = db.query_one("SELECT * FROM folder_sync_jobs WHERE id = ?", (job_id,))
    assert job["status"] == "done"
    assert job["removed"] == 0
    errors = json.loads(job["errors"])
    assert any("跳过自动删除" in message for message in errors)
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 8

    manual = client.post(f"/v1/sources/{source['id']}/sync").json()
    assert manual["removed"] == 7
    docs = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    assert len(docs) == 1


def test_download_limited_blocks_oversized_responses(monkeypatch):
    class FakeResponse:
        def __init__(self, *, content_length: str | None = None) -> None:
            self.status_code = 200
            self.headers = {"content-type": "image/png"}
            if content_length is not None:
                self.headers["content-length"] = content_length

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self):
            yield b"1234567890"

    class FakeClient:
        def __init__(self, response):
            self.response = response

        def stream(self, method, url):
            return self.response

    with pytest.raises(ValueError, match="不允许访问"):
        sources_service._validate_public_url("http://127.0.0.1:8080/secret")

    monkeypatch.setattr(sources_service, "_validate_public_url", lambda url: url)

    with pytest.raises(ValueError, match="超过大小限制"):
        sources_service._download_limited(
            FakeClient(FakeResponse(content_length="100")), "https://example.com/a", 5
        )

    with pytest.raises(ValueError, match="超过大小限制"):
        sources_service._download_limited(
            FakeClient(FakeResponse()), "https://example.com/a", 5
        )


def test_knowledge_base_export_and_import(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    conversation = client.post("/v1/conversations", json={"kb_id": kb["id"]}).json()
    db.execute(
        "INSERT INTO messages (id, conversation_id, seq, role, content, meta, created_at)"
        " VALUES (?, ?, 1, 'user', '测试消息', '{}', ?)",
        ("msg-1", conversation["id"], db.now()),
    )

    exported = client.get(f"/v1/knowledge-bases/{kb['id']}/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("application/zip")

    imported = client.post(
        "/v1/knowledge-bases/import",
        files={"file": ("kb.zip", exported.content, "application/zip")},
    )
    assert imported.status_code == 201, imported.text
    payload = imported.json()
    assert payload["kb"]["id"] != kb["id"]
    assert "导入" in payload["kb"]["name"]
    assert payload["documents"] == 1
    assert payload["conversations"] == 1

    new_kb_id = payload["kb"]["id"]
    docs = client.get(f"/v1/knowledge-bases/{new_kb_id}/documents").json()
    assert len(docs) == 1
    assert docs[0]["status"] == "ready"
    conversations = client.get("/v1/conversations", params={"kb_id": new_kb_id}).json()
    assert len(conversations) == 1
    detail = client.get(f"/v1/conversations/{conversations[0]['id']}").json()
    assert detail["messages"][0]["content"] == "测试消息"

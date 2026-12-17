"""Phase 0 end-to-end smoke test.

Assumes the mock model API and Lamplume are already running:

    python scripts/mock_embedding_server.py --port 18081
    LAMPLUME_VECTOR_STORE=chroma ... python -m lamplume --port 17800 --data-dir <dir>

Then:

    python scripts/phase0_smoke.py --base-url http://127.0.0.1:17800 --data-dir <dir>
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

import httpx

SAMPLE = """# E-201 离心泵手册

## 技术参数

型号 E-201，额定流量 120 m³/h，最大工作压力 0.8MPa，电机功率 45kW。

## 维护说明

每运行 2000 小时需要更换机械密封，并检查联轴器的同轴度。
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:17800")
    parser.add_argument("--data-dir", required=True)
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    data_dir = Path(args.data_dir)
    stamp = str(int(time.time()))

    with httpx.Client(base_url=base, timeout=60.0) as client:
        live = client.get("/health/live")
        live.raise_for_status()
        ready = client.get("/health/ready")
        ready.raise_for_status()
        print("health:", ready.json())

        kb = client.post(
            "/v1/knowledge-bases",
            json={"name": f"phase0-{stamp}", "description": "phase0 smoke"},
        )
        kb.raise_for_status()
        kb_id = kb.json()["id"]

        upload = client.post(
            f"/v1/knowledge-bases/{kb_id}/documents",
            files=[("files", ("E-201.md", SAMPLE.encode("utf-8"), "text/markdown"))],
        )
        upload.raise_for_status()
        doc = upload.json()["accepted"][0]
        doc_id = doc["id"]

        deadline = time.time() + 60
        status = doc["status"]
        last = None
        while time.time() < deadline:
            current = client.get(f"/v1/documents/{doc_id}").json()
            status = current["status"]
            last = current
            if status in {"ready", "failed"}:
                break
            time.sleep(0.3)
        if status != "ready":
            print("document failed:", last, file=sys.stderr)
            return 1
        print("document ready:", {k: last[k] for k in ("id", "status", "chunk_count", "quality")})

        result = client.post(
            "/v1/retrieve",
            json={"kb_id": kb_id, "query": "E-201 最大工作压力", "top_k": 3, "mode": "hybrid"},
        )
        result.raise_for_status()
        payload = result.json()
        hits = payload["hits"]
        if not hits:
            print("retrieve returned no hits", file=sys.stderr)
            return 1
        print(
            "retrieve:",
            {
                "total_chunks": payload["total_chunks"],
                "returned": payload["returned"],
                "rerank_applied": payload["rerank_applied"],
                "top_score": hits[0]["score"],
                "top_doc": hits[0]["doc_name"],
                "top_text": hits[0]["text"][:80],
            },
        )

    db_path = data_dir / "lamplume.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT embedding IS NOT NULL AS has_blob, dim, embedding_sig"
        " FROM chunks WHERE doc_id = ? AND level = 'child'",
        (doc_id,),
    ).fetchall()
    conn.close()
    blobs = sum(1 for row in rows if row["has_blob"])
    dims = sorted({row["dim"] for row in rows})
    sigs = sorted({row["embedding_sig"] for row in rows})
    print("sqlite chunks:", {"count": len(rows), "with_embedding_blob": blobs, "dims": dims, "sigs": sigs})
    if not rows or blobs != 0 or dims != [512]:
        print("SQLite vector storage check failed", file=sys.stderr)
        return 1

    try:
        import chromadb

        client = chromadb.PersistentClient(path=str(data_dir / "chroma"))
        collection = client.get_collection("lamplume_chunks")
        stored = collection.get(where={"doc_id": doc_id}, include=["documents", "metadatas"])
        count = len(stored.get("ids") or [])
        docs = stored.get("documents")
        has_docs = bool(docs and any(docs))
        print("chroma:", {"count_for_doc": count, "stores_documents_text": has_docs, "metadata": (stored.get("metadatas") or [None])[0]})
        if count <= 0:
            print("Chroma has no vectors", file=sys.stderr)
            return 1
        if has_docs:
            print("Chroma unexpectedly stored document text", file=sys.stderr)
            return 1
    except Exception as exc:  # noqa: BLE001
        print("Chroma inspection failed:", exc, file=sys.stderr)
        return 1

    print("PHASE0_SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

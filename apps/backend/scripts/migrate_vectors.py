"""Backfill the vector store from the chunks already stored in SQLite.

Usage::

    pip install "lamplume[chroma]"
    # 环境变量: LAMPLUME_VECTOR_STORE=chroma
    python scripts/migrate_vectors.py
    python scripts/migrate_vectors.py --kb <kb_id> --reset
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from lamplume import db  # noqa: E402
from lamplume.config import get_settings  # noqa: E402
from lamplume.services.vector_store import (  # noqa: E402
    ChromaVectorStore,
    VectorRecord,
    get_vector_store,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", help="only migrate one knowledge base id")
    parser.add_argument("--reset", action="store_true", help="delete the KB vectors first")
    parser.add_argument("--batch", type=int, default=256)
    args = parser.parse_args()

    settings = get_settings()
    if settings.vector_store != "chroma":
        print("LAMPLUME_VECTOR_STORE 不是 chroma，当前配置为:", settings.vector_store)
        return

    store = get_vector_store()
    if not isinstance(store, ChromaVectorStore):
        print("未启用 Chroma 向量库")
        return

    db.init_db()
    kb_ids = [args.kb] if args.kb else [
        row["id"] for row in db.query_all("SELECT id FROM knowledge_bases")
    ]

    total = 0
    for kb_id in kb_ids:
        if args.reset:
            store.delete(kb_id)

        rows = db.query_all(
            """
            SELECT c.id, c.text, c.embedding, c.parent_id, c.page, c.ordinal,
                   c.doc_id, c.kb_id
            FROM chunks c
            JOIN documents d ON d.id = c.doc_id
            WHERE c.kb_id = ? AND c.level = 'child' AND d.status = 'ready'
                  AND c.embedding IS NOT NULL
            """,
            (kb_id,),
        )
        for start in range(0, len(rows), args.batch):
            batch = rows[start : start + args.batch]
            records = [
                VectorRecord(
                    id=row["id"],
                    text=row["text"],
                    embedding=np.frombuffer(row["embedding"], dtype=np.float32),
                    metadata={
                        "kb_id": row["kb_id"],
                        "doc_id": row["doc_id"],
                        "parent_id": row["parent_id"] or "",
                        "page": row["page"] or 0,
                        "ordinal": row["ordinal"],
                    },
                )
                for row in batch
            ]
            store.upsert(records)
        total += len(rows)
        print(f"{kb_id}: {len(rows)} chunks")

    print(f"done: {total} chunks -> {store.location} ({store.collection_name})")
    print("health count:", store.count())


if __name__ == "__main__":
    main()

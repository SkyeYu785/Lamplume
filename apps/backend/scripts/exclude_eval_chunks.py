"""Mark chapter-13 style test-case tables as excluded from retrieval.

The evaluation corpus often ships its own test cases inside the same document
(the "RAG 测试用例集" chapter). Those chunks answer questions verbatim and
poison retrieval metrics, so they must not be searchable.

Usage::

    python scripts/exclude_eval_chunks.py --dry-run
    python scripts/exclude_eval_chunks.py
    python scripts/exclude_eval_chunks.py --restore
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lamplume import db  # noqa: E402

PATTERN = "text LIKE '%测试问题%' AND text LIKE '%期望答案要点%'"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", help="knowledge base id (default: all)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore", action="store_true", help="un-exclude matching chunks")
    args = parser.parse_args()

    db.init_db()
    where = PATTERN
    params: list[str] = []
    if args.kb:
        where = "kb_id = ? AND " + where
        params.append(args.kb)

    rows = db.query_all(f"SELECT id, kb_id, level, text FROM chunks WHERE {where}", params)
    print(f"matched {len(rows)} chunks")
    for row in rows[:5]:
        print(f"  {row['level']} {row['text'][:80]!r}")

    if args.dry_run or not rows:
        return

    value = 0 if args.restore else 1
    db.execute(f"UPDATE chunks SET excluded = ? WHERE {where}", [value, *params])
    print(f"set excluded={value} on {len(rows)} chunks")


if __name__ == "__main__":
    main()

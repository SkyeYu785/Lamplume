"""Generate a per-document evaluation dataset with an LLM.

Each document gets its own dataset ("<doc> · 自动评测集") right after ingestion,
so a run stays small and a regression points at one document. Cases are built
from the document's current child chunks, which keeps their reference chunk ids
in sync with the index even when the document is re-parsed.

Quality beats quantity: the generator may skip chunks that cannot yield a
standalone question, and every candidate answer then goes through a second LLM
review. Only approved pairs are written, so a document can end up with fewer
than the configured maximum instead of padded, low-value cases.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from .. import db
from ..config import get_settings
from .llm import LLMClient, LLMUnavailable, get_llm

logger = logging.getLogger(__name__)

BATCH_SIZE = 5
BATCH_MAX_TOKENS = 2048
SINGLE_MAX_TOKENS = 512
BATCH_ATTEMPTS = 2
SINGLE_ATTEMPTS = 2
JUDGE_BATCH_SIZE = 5
JUDGE_MAX_TOKENS = 1536
JUDGE_ATTEMPTS = 2
MIN_CHUNK_CHARS = 40
MAX_CHUNK_CHARS = 1200
MAX_QUESTION_CHARS = 50
MAX_ANSWER_CHARS = 80
# Chunks that contain evaluation tables describe questions, not the answer.
SKIP_MARKERS = ("测试问题", "期望答案要点")
_GENERATION_LOCK = threading.Lock()

SYSTEM_PROMPT = """你是检索评测数据生成器。输入是一个 JSON 数组，每项是一段文档分块（id + text）。
请为每个分块尝试生成 1 条评测用例：一个能仅凭该分块回答的具体问题，以及一个简短答案。

要求：
1. 问题必须自包含，不能出现“本文”“该文档”“上述”等依赖上下文的指代。
2. 问题 8~30 字，答案 2~40 字；答案只保留核心事实（数字、单位、名称、日期），不要解释。
3. 只问分块里明确出现的事实，不要编造，不要出是非题或主观题。
4. 表格分块可以针对某一行提问，但问题和答案要能对上。
5. 若分块没有可独立成问的事实（目录、页眉页脚、纯标题、残缺表格），输出 {"id":"分块 id","skip":true}，不要硬凑。
6. 每个输入分块都要在数组中占一项：可出题的给 question/answer，不可出题的给 skip。
7. 只输出 JSON 数组，不要 Markdown 代码块或任何解释：
[{"id":"分块 id","question":"...","answer":"..."},{"id":"分块 id","skip":true}]"""

JUDGE_PROMPT = """你是检索评测数据的质量审核员。输入是候选问答及其来源分块。
逐条判断是否适合作为检索评测用例，以下四条必须全部满足：
1. 问题自包含、具体，不依赖上下文，不是是非题、主观题或“这段讲了什么”；
2. 答案能由来源分块直接支持，数字、名称、日期与原文一致，没有编造或推断；
3. 问题与答案对应，答案简洁（不超过 40 字），不是空话、套话或残缺短语；
4. 这条问答有明确检索价值，问的是一个可检索的事实。
任意一条不满足就判 pass=false。不要因为问题措辞普通而拒绝。
只输出 JSON 数组，每项 {"id":"分块 id","pass":true/false,"reason":"不超过 20 字"}，不要输出任何解释。"""


def _clean(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip("\"'`")
    return text[:limit]


_DECODER = json.JSONDecoder()


def _iter_json_values(text: str):
    """Yield every JSON value in ``text``, tolerating concatenated arrays/objects.

    Small models often emit one array per line (NDJSON) instead of a single
    array, which ``json.loads`` rejects as "extra data".
    """
    index = 0
    while index < len(text):
        starts = [pos for pos in (text.find("{", index), text.find("[", index)) if pos >= 0]
        if not starts:
            return
        start = min(starts)
        try:
            value, end = _DECODER.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        yield value
        index = end


def _field(item: dict, *names: str) -> str:
    """Read a field by name, tolerating keys such as ``"id:"`` or ``chunkId``."""
    wanted = {re.sub(r"[^a-z0-9]", "", name.lower()) for name in names}
    for key, value in item.items():
        if re.sub(r"[^a-z0-9]", "", str(key).lower()) in wanted:
            return str(value or "").strip()
    return ""


def _is_true(value: str) -> bool:
    return value.strip().lower() in {
        "true",
        "1",
        "yes",
        "y",
        "pass",
        "ok",
        "good",
        "high",
        "通过",
        "合格",
        "是",
    }


def _response_items(raw: str) -> list[dict]:
    items: list[dict] = []
    for value in _iter_json_values(raw.strip()):
        if isinstance(value, list):
            items.extend(item for item in value if isinstance(item, dict))
        elif isinstance(value, dict):
            nested = next(
                (
                    value[key]
                    for key in ("cases", "data", "items", "results")
                    if isinstance(value.get(key), list)
                ),
                None,
            )
            if nested is None:
                items.append(value)
            else:
                items.extend(item for item in nested if isinstance(item, dict))
    return items


def _parse_response(
    raw: str, allowed_ids: set[str]
) -> tuple[list[dict[str, str]], set[str]]:
    """Parse cases and explicit ``skip`` markers, dropping unknown/invalid rows."""
    cases: list[dict[str, str]] = []
    skipped: set[str] = set()
    for item in _response_items(raw):
        chunk_id = _field(item, "id", "chunk_id")
        if chunk_id not in allowed_ids:
            continue
        if _is_true(_field(item, "skip")):
            skipped.add(chunk_id)
            continue
        question = _clean(_field(item, "question", "q"), MAX_QUESTION_CHARS)
        answer = _clean(_field(item, "answer", "a"), MAX_ANSWER_CHARS)
        if len(question) < 4 or not answer:
            continue
        cases.append({"chunk_id": chunk_id, "question": question, "answer": answer})
    return cases, skipped


def _parse_cases(raw: str, allowed_ids: set[str]) -> list[dict[str, str]]:
    """Backwards-compatible helper used by unit tests."""
    return _parse_response(raw, allowed_ids)[0]


def _parse_verdicts(raw: str, allowed_ids: set[str]) -> dict[str, bool]:
    verdicts: dict[str, bool] = {}
    for item in _response_items(raw):
        chunk_id = _field(item, "id", "chunk_id")
        if chunk_id not in allowed_ids:
            continue
        value = _field(item, "pass", "ok", "valid")
        if value:
            verdicts[chunk_id] = _is_true(value)
    return verdicts


def _pick_chunks(chunks: list[dict], limit: int) -> list[dict]:
    """Evenly sample the document so long PDFs still cost a bounded number of calls."""
    if limit <= 0 or len(chunks) <= limit:
        return chunks
    step = len(chunks) / limit
    return [chunks[int(index * step)] for index in range(limit)]


def _load_chunks(doc_id: str) -> list[dict]:
    rows = db.query_all(
        "SELECT id, ordinal, text FROM chunks"
        " WHERE doc_id = ? AND level = 'child' AND excluded = 0 ORDER BY ordinal",
        (doc_id,),
    )
    usable = []
    for row in rows:
        text = (row["text"] or "").strip()
        if len(text) < MIN_CHUNK_CHARS:
            continue
        if any(marker in text for marker in SKIP_MARKERS):
            continue
        usable.append({**row, "text": text})
    return usable


def _dataset_name(doc: dict) -> str:
    stem = Path(doc["name"]).stem or doc["name"]
    return f"{stem[:60]} · 自动评测集"


def _set_status(doc_id: str, status: str, error: str | None = None) -> None:
    db.execute(
        "UPDATE documents SET eval_status = ?, eval_error = ? WHERE id = ?",
        (status, (error or "")[:500] or None, doc_id),
    )


def recover_interrupted_generations() -> int:
    """Mark dataset generations interrupted by a restart as failed (retryable)."""
    return db.execute(
        "UPDATE documents SET eval_status = 'failed', eval_error = ?, updated_at = ?"
        " WHERE eval_status IN ('pending', 'generating')",
        ("服务重启中断，可重试", db.now()),
    )


def _delete_auto_dataset(doc_id: str) -> None:
    db.execute("DELETE FROM eval_datasets WHERE document_id = ?", (doc_id,))


def _save_dataset(
    doc: dict,
    cases: list[dict[str, str]],
    chunk_total: int,
    sampled_total: int,
    stats: dict[str, int],
) -> str:
    settings = get_settings()
    dataset_id = uuid.uuid4().hex
    timestamp = db.now()
    description = (
        f"文档上传后由 {settings.llm_model} 自动生成："
        f"从 {chunk_total} 个分块中抽取 {sampled_total} 个，"
        f"生成 {stats['candidates']} 条候选，质量校验后保留 {len(cases)} 条"
    )
    if sampled_total < chunk_total:
        description += "（均匀抽样）"
    if stats["skipped"]:
        description += f"；{stats['skipped']} 个分块没有可提问内容"
    if stats["rejected"]:
        description += f"；{stats['rejected']} 条未通过质量校验"
    if len(cases) < sampled_total:
        description += "；不满足质量的问答已丢弃，不补足条数"
    description += "。"

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO eval_datasets"
            " (id, kb_id, document_id, name, description, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                doc["kb_id"],
                doc["id"],
                _dataset_name(doc),
                description,
                timestamp,
                timestamp,
            ),
        )
        conn.executemany(
            "INSERT INTO eval_cases"
            " (id, dataset_id, question, reference_docs, reference_chunks, keywords,"
            "  expect_no_answer, expected_answer, created_at)"
            " VALUES (?, ?, ?, ?, ?, '[]', 0, ?, ?)",
            [
                (
                    uuid.uuid4().hex,
                    dataset_id,
                    case["question"],
                    json.dumps([doc["id"]]),
                    json.dumps([case["chunk_id"]]),
                    case["answer"],
                    timestamp,
                )
                for case in cases
            ],
        )
    return dataset_id


def _ask(
    client: LLMClient, chunks: list[dict], max_tokens: int
) -> tuple[list[dict[str, str]], set[str]]:
    payload = [
        {"id": chunk["id"], "text": chunk["text"][:MAX_CHUNK_CHARS]} for chunk in chunks
    ]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    raw = client.chat(messages, max_tokens=max_tokens, temperature=0.1)
    return _parse_response(raw, {chunk["id"] for chunk in chunks})


def _verify_cases(
    client: LLMClient, cases: list[dict[str, str]], sources: dict[str, str]
) -> set[str]:
    """Return the ids the judge approved. Unjudged candidates are discarded."""
    approved: set[str] = set()
    for offset in range(0, len(cases), JUDGE_BATCH_SIZE):
        pending = {case["chunk_id"]: case for case in cases[offset : offset + JUDGE_BATCH_SIZE]}
        for _ in range(JUDGE_ATTEMPTS):
            payload = [
                {
                    "id": chunk_id,
                    "question": case["question"],
                    "answer": case["answer"],
                    "source": sources.get(chunk_id, "")[:MAX_CHUNK_CHARS],
                }
                for chunk_id, case in pending.items()
            ]
            messages = [
                {"role": "system", "content": JUDGE_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ]
            try:
                raw = client.chat(messages, max_tokens=JUDGE_MAX_TOKENS, temperature=0)
            except LLMUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - retry the whole verdict batch
                logger.warning("eval quality judge failed: %s", exc)
                continue

            verdicts = _parse_verdicts(raw, set(pending))
            for chunk_id, passed in verdicts.items():
                if passed:
                    approved.add(chunk_id)
                pending.pop(chunk_id, None)
            if not pending:
                break
    return approved


def _generate_cases(
    client: LLMClient, chunks: list[dict]
) -> tuple[list[dict[str, str]], dict[str, int], list[str]]:
    candidates: dict[str, dict[str, str]] = {}
    skipped: set[str] = set()
    errors: list[str] = []
    sources = {chunk["id"]: chunk["text"] for chunk in chunks}

    def collect(parsed_cases: list[dict[str, str]], parsed_skips: set[str]) -> None:
        for case in parsed_cases:
            candidates.setdefault(case["chunk_id"], case)
        skipped.update(parsed_skips)

    def accounted_for(chunk: dict) -> bool:
        return chunk["id"] in candidates or chunk["id"] in skipped

    def stats() -> dict[str, int]:
        return {
            "sampled": len(chunks),
            "candidates": len(candidates),
            "skipped": len(skipped),
            "rejected": len(candidates),
        }

    def endpoint_down(exc: LLMUnavailable):
        errors.append(str(exc))
        return [], stats(), errors

    # Pass 1: batches. A retry is cheap and recovers most malformed replies.
    for offset in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[offset : offset + BATCH_SIZE]
        for _ in range(BATCH_ATTEMPTS):
            try:
                parsed_cases, parsed_skips = _ask(client, batch, BATCH_MAX_TOKENS)
            except LLMUnavailable as exc:
                return endpoint_down(exc)
            except Exception as exc:  # noqa: BLE001 - one bad batch must not lose the document
                logger.warning("eval generation batch failed: %s", exc)
                errors.append(str(exc))
                continue
            collect(parsed_cases, parsed_skips)
            if all(accounted_for(chunk) for chunk in batch):
                break

    # Pass 2: retry only chunks the model never answered (parse failure, not a
    # deliberate skip), so a bad batch does not lose otherwise usable content.
    for chunk in chunks:
        if accounted_for(chunk):
            continue
        for _ in range(SINGLE_ATTEMPTS):
            try:
                parsed_cases, parsed_skips = _ask(client, [chunk], SINGLE_MAX_TOKENS)
            except LLMUnavailable as exc:
                return endpoint_down(exc)
            except Exception as exc:  # noqa: BLE001 - retry the next attempt
                logger.warning("eval generation single-chunk call failed: %s", exc)
                errors.append(str(exc))
                continue
            collect(parsed_cases, parsed_skips)
            if accounted_for(chunk):
                break

    result = stats()
    if not candidates:
        return [], result, errors

    # Pass 3: a separate review call decides whether each pair is worth keeping.
    try:
        approved = _verify_cases(client, list(candidates.values()), sources)
    except LLMUnavailable as exc:
        return endpoint_down(exc)

    kept: list[dict[str, str]] = []
    seen_questions: set[str] = set()
    for chunk in chunks:
        case = candidates.get(chunk["id"])
        if case is None or case["chunk_id"] not in approved:
            continue
        key = case["question"].strip().lower()
        if key in seen_questions:
            continue
        seen_questions.add(key)
        kept.append(case)

    result["rejected"] = len(candidates) - len(kept)
    return kept, result, errors


def generate_for_document(
    doc_id: str, llm: LLMClient | None = None, force: bool = False
) -> str | None:
    """Create (or replace) the auto dataset for one document. Returns the dataset id."""
    doc = db.query_one("SELECT * FROM documents WHERE id = ?", (doc_id,))
    if doc is None:
        return None

    settings = get_settings()
    if not force and not settings.eval_auto_generate:
        _set_status(doc_id, "")
        return None
    if llm is None and not settings.llm_base_url:
        _set_status(doc_id, "disabled", "未配置 LAMPLUME_LLM_BASE_URL")
        return None
    if doc["status"] != "ready":
        _set_status(doc_id, "failed", "文档还没有解析完成")
        return None

    with _GENERATION_LOCK:
        # A regenerated document always gets fresh ids, so the old dataset is stale.
        _delete_auto_dataset(doc_id)
        _set_status(doc_id, "generating")

        chunks = _load_chunks(doc_id)
        if not chunks:
            _set_status(doc_id, "failed", "没有可用于生成评测集的分块")
            return None

        sampled = _pick_chunks(chunks, settings.eval_cases_per_doc)
        try:
            client = llm or get_llm()
        except LLMUnavailable as exc:
            _set_status(doc_id, "failed", str(exc))
            return None

        cases, stats, errors = _generate_cases(client, sampled)
        if not cases:
            reason = errors[0] if errors else "没有通过质量校验的问答"
            _set_status(doc_id, "failed", reason)
            logger.warning("eval generation for %s produced no cases: %s", doc_id, reason)
            return None

        dataset_id = _save_dataset(doc, cases, len(chunks), len(sampled), stats)
        _set_status(doc_id, "ready")
        logger.info(
            "generated eval dataset %s for %s: %d/%d kept from %d candidates (%d chunks)",
            dataset_id,
            doc["name"],
            len(cases),
            len(sampled),
            stats["candidates"],
            len(chunks),
        )
        return dataset_id

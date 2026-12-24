"""Persistent multi-turn conversations and query rewriting.

Rules for V1:

* Conversation history is context only; retrieval evidence always comes from
  the knowledge base, never from earlier assistant answers.
* When history exists, the retrieval query is rewritten by the LLM into a
  standalone question.  If rewriting fails (or returns nothing usable) the
  original question is used as-is.
* ``query_used`` is stored on the assistant message's ``meta`` together with
  citations, refusal markers and latency numbers.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

from .. import db
from ..models import MessageCreate
from .answer import answer_question, answer_question_stream, clean_history
from .llm import get_llm

logger = logging.getLogger(__name__)

REWRITE_SYSTEM_PROMPT = """你是检索查询改写助手。请根据对话历史，把用户当前问题改写为一个不依赖上下文、适合在知识库中检索的独立查询。
要求：
1. 只输出改写后的查询语句本身，不要解释，不要回答问题。
2. 保留专有名词、型号和数字；用当前问题中的指代替换为历史中对应的具体对象。
3. 历史只用于消解指代，不要加入当前问题没有涉及的新主题。
4. 如果当前问题本身已经完整独立，原样返回当前问题。"""

_REWRITE_PREFIX_RE = re.compile(
    r"^(?:独立查询|改写后的查询|改写查询|检索查询|改写结果|查询|问题)\s*[:：]\s*",
    re.IGNORECASE,
)
_REWRITE_MAX_CHARS = 500


def _clean_rewrite(raw: str, fallback: str) -> str:
    line = ""
    for candidate in (raw or "").splitlines():
        stripped = candidate.strip()
        if stripped:
            line = stripped
            break
    if not line:
        return fallback
    line = _REWRITE_PREFIX_RE.sub("", line).strip()
    line = line.strip(" \t\r\n\"'“”‘’`[]【】")
    if not line:
        return fallback
    if len(line) > _REWRITE_MAX_CHARS:
        line = line[:_REWRITE_MAX_CHARS].strip()
    return line or fallback


def _rewrite_messages(question: str, history: list[dict[str, Any]]) -> list[dict[str, str]] | None:
    lines: list[str] = []
    for item in clean_history(history)[-6:]:
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if len(content) > 400:
            content = content[:400] + "…"
        label = "用户" if item.get("role") == "user" else "助手"
        lines.append(f"{label}：{content}")
    history_text = "\n".join(lines)
    if not history_text:
        return None
    return [
        {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"对话历史：\n{history_text}\n\n"
                f"当前问题：{question}\n\n"
                "独立检索查询："
            ),
        },
    ]


def rewrite_query(question: str, history: list[dict[str, Any]], llm: Any | None = None) -> str:
    """Rewrite a follow-up question into a standalone retrieval query."""
    if not history:
        return question
    messages = _rewrite_messages(question, history)
    if messages is None:
        return question

    try:
        client = llm or get_llm()
        raw = client.chat(messages, max_tokens=160, temperature=0.0)
        return _clean_rewrite(str(raw), question)
    except Exception as exc:  # noqa: BLE001 - fallback to the original question
        logger.warning("query rewrite failed, falling back to original question: %s", exc)
        return question


async def rewrite_query_async(
    question: str, history: list[dict[str, Any]], llm: Any | None = None
) -> str:
    """Async variant used by the streaming endpoint."""
    if not history:
        return question
    messages = _rewrite_messages(question, history)
    if messages is None:
        return question

    try:
        client = llm or get_llm()
        raw = await client.async_chat(messages, max_tokens=160, temperature=0.0)
        return _clean_rewrite(str(raw), question)
    except Exception as exc:  # noqa: BLE001 - fallback to the original question
        logger.warning("query rewrite failed, falling back to original question: %s", exc)
        return question


def create_conversation(kb_id: str, title: str = "") -> dict[str, Any]:
    conversation_id = uuid.uuid4().hex
    timestamp = db.now()
    db.execute(
        "INSERT INTO conversations (id, kb_id, title, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (conversation_id, kb_id, title.strip()[:200], timestamp, timestamp),
    )
    return get_conversation(conversation_id)


def get_conversation(conversation_id: str) -> dict[str, Any] | None:
    return db.query_one(
        """
        SELECT c.*,
               (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
        FROM conversations c
        WHERE c.id = ?
        """,
        (conversation_id,),
    )


def list_conversations(kb_id: str | None = None) -> list[dict[str, Any]]:
    sql = """
        SELECT c.*,
               (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
        FROM conversations c
    """
    if kb_id:
        return db.query_all(sql + " WHERE c.kb_id = ? ORDER BY c.updated_at DESC", (kb_id,))
    return db.query_all(sql + " ORDER BY c.updated_at DESC")


def update_conversation(conversation_id: str, title: str) -> dict[str, Any] | None:
    db.execute(
        "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
        (title.strip()[:200], db.now(), conversation_id),
    )
    return get_conversation(conversation_id)


def delete_conversation(conversation_id: str) -> bool:
    return db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)) > 0


def list_messages(conversation_id: str) -> list[dict[str, Any]]:
    return db.query_all(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq ASC",
        (conversation_id,),
    )


def _assistant_meta(content: str, query_used: str, result: dict[str, Any]) -> dict[str, Any]:
    nearby = [
        {
            "index": item.get("index"),
            "chunk_id": item.get("chunk_id", ""),
            "doc_id": item.get("doc_id", ""),
            "doc_name": item.get("doc_name", ""),
            "page": item.get("page"),
            "meta": item.get("meta") or {},
            "preview": item.get("preview", ""),
        }
        for item in result.get("sources", [])
        if isinstance(item, dict) and item.get("chunk_id")
    ]
    return {
        "query_used": query_used,
        "rewritten": query_used != content,
        "citations": result.get("citations", []),
        "sources": nearby if result.get("refused") else [],
        "refused": bool(result.get("refused")),
        "grounded": bool(result.get("grounded")),
        "retried": bool(result.get("retried")),
        "model": result.get("model"),
        "total_chunks": result.get("total_chunks", 0),
        "retrieve_latency_ms": result.get("retrieve_latency_ms", 0),
        "llm_latency_ms": result.get("llm_latency_ms", 0),
        "latency_ms": result.get("latency_ms", 0),
    }


def _persist_turn(
    conversation: dict[str, Any],
    content: str,
    query_used: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    conversation_id = conversation["id"]
    meta = _assistant_meta(content, query_used, result)
    timestamp = db.now()
    user_id = uuid.uuid4().hex
    assistant_id = uuid.uuid4().hex
    title = conversation["title"] or " ".join(content.split())[:60]

    with db.transaction() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS last_seq FROM messages WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        next_seq = int(row["last_seq"] if row is not None else 0) + 1
        conn.execute(
            "INSERT INTO messages (id, conversation_id, seq, role, content, meta, created_at)"
            " VALUES (?, ?, ?, 'user', ?, ?, ?)",
            (
                user_id,
                conversation_id,
                next_seq,
                content,
                json.dumps({"query_used": query_used}, ensure_ascii=False),
                timestamp,
            ),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, seq, role, content, meta, created_at)"
            " VALUES (?, ?, ?, 'assistant', ?, ?, ?)",
            (
                assistant_id,
                conversation_id,
                next_seq + 1,
                str(result.get("answer") or ""),
                json.dumps(meta, ensure_ascii=False),
                timestamp,
            ),
        )
        conn.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (title, timestamp, conversation_id),
        )

    return {
        "conversation": get_conversation(conversation_id),
        "user_message": db.query_one("SELECT * FROM messages WHERE id = ?", (user_id,)),
        "assistant_message": db.query_one("SELECT * FROM messages WHERE id = ?", (assistant_id,)),
    }


def _last_regenerable_turn(
    messages: list[dict[str, Any]],
) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    """Find the latest assistant answer and the user question it answers."""
    for assistant_index in range(len(messages) - 1, -1, -1):
        if messages[assistant_index]["role"] != "assistant":
            continue
        for user_index in range(assistant_index - 1, -1, -1):
            if messages[user_index]["role"] == "user":
                return user_index, messages[user_index], messages[assistant_index]
        return None
    return None


def can_regenerate(conversation_id: str) -> bool:
    if get_conversation(conversation_id) is None:
        return False
    return _last_regenerable_turn(list_messages(conversation_id)) is not None


def _replace_assistant_answer(
    conversation_id: str,
    user_message: dict[str, Any],
    assistant_message: dict[str, Any],
    query_used: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    timestamp = db.now()
    meta = _assistant_meta(str(user_message["content"] or ""), query_used, result)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE messages SET meta = ? WHERE id = ?",
            (json.dumps({"query_used": query_used}, ensure_ascii=False), user_message["id"]),
        )
        conn.execute(
            "UPDATE messages SET content = ?, meta = ?, created_at = ? WHERE id = ?",
            (
                str(result.get("answer") or ""),
                json.dumps(meta, ensure_ascii=False),
                timestamp,
                assistant_message["id"],
            ),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (timestamp, conversation_id),
        )

    return {
        "conversation": get_conversation(conversation_id),
        "user_message": db.query_one("SELECT * FROM messages WHERE id = ?", (user_message["id"],)),
        "assistant_message": db.query_one(
            "SELECT * FROM messages WHERE id = ?", (assistant_message["id"],)
        ),
    }


async def regenerate_last_stream(conversation_id: str) -> AsyncIterator[dict[str, Any]]:
    """Re-answer the latest user question and replace its assistant message in place."""
    conversation = get_conversation(conversation_id)
    if conversation is None:
        return
    messages = list_messages(conversation_id)
    found = _last_regenerable_turn(messages)
    if found is None:
        return
    user_index, user_message, assistant_message = found
    history = messages[:user_index]
    content = str(user_message["content"] or "")
    payload = MessageCreate(content=content)
    query_used = content
    if history:
        yield {"type": "status", "stage": "rewriting"}
        query_used = await rewrite_query_async(content, history)

    final_result: dict[str, Any] | None = None
    async with aclosing(
        answer_question_stream(
            conversation["kb_id"],
            content,
            top_k=payload.top_k,
            mode=payload.mode,
            min_score=payload.min_score,
            relative_cutoff=payload.relative_cutoff,
            retrieval_query=query_used,
            history=history,
        )
    ) as events:
        async for event in events:
            if event.get("type") == "final":
                final_result = event.get("result")
            else:
                yield event

    if final_result is None:
        raise RuntimeError("答案生成未返回结果")
    saved = _replace_assistant_answer(
        conversation_id, user_message, assistant_message, query_used, final_result
    )
    yield {"type": "final", "result": final_result, **saved}


def send_message(conversation_id: str, payload: MessageCreate) -> dict[str, Any] | None:
    conversation = get_conversation(conversation_id)
    if conversation is None:
        return None

    content = payload.text
    history = list_messages(conversation_id)
    query_used = rewrite_query(content, history) if history else content

    result = answer_question(
        conversation["kb_id"],
        content,
        top_k=payload.top_k,
        mode=payload.mode,
        min_score=payload.min_score,
        relative_cutoff=payload.relative_cutoff,
        retrieval_query=query_used,
        history=history,
    )
    return _persist_turn(conversation, content, query_used, result)


async def send_message_stream(
    conversation_id: str, payload: MessageCreate
) -> AsyncIterator[dict[str, Any]]:
    conversation = get_conversation(conversation_id)
    if conversation is None:
        return

    content = payload.text
    history = list_messages(conversation_id)
    query_used = content
    if history:
        yield {"type": "status", "stage": "rewriting"}
        query_used = await rewrite_query_async(content, history)

    final_result: dict[str, Any] | None = None
    async with aclosing(
        answer_question_stream(
            conversation["kb_id"],
            content,
            top_k=payload.top_k,
            mode=payload.mode,
            min_score=payload.min_score,
            relative_cutoff=payload.relative_cutoff,
            retrieval_query=query_used,
            history=history,
        )
    ) as events:
        async for event in events:
            if event.get("type") == "final":
                final_result = event.get("result")
            else:
                yield event

    if final_result is None:
        raise RuntimeError("答案生成未返回结果")
    saved = _persist_turn(conversation, content, query_used, final_result)
    yield {"type": "final", "result": final_result, **saved}

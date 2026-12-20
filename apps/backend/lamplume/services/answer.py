"""RAG answer generation: retrieve -> prompt with citations -> LLM."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from . import retrieval
from .llm import LLMClient, get_llm
from .text import normalize, snippet

CITATION_RE = re.compile(r"\[(\d{1,2})\]")
REFUSAL_MARKERS = (
    "无法回答",
    "资料不足",
    "没有找到",
    "未提供",
    "无法确定",
    "没有相关信息",
    "无法从资料",
)

SYSTEM_PROMPT = """你是企业知识库问答助手。只能依据用户提供的【资料】回答，禁止使用资料之外的知识。
规则：
1. 每个结论后必须标注来源编号，例如 [1]；可同时引用多个来源 [1][2]。
2. 资料不足以回答时，只输出：根据现有资料无法回答。
3. 数字、日期、金额、条款必须与资料完全一致，不得推测或改写。
4. 用中文回答，先给结论，再给依据，保持简洁。
5. 资料可能有多条，请逐条检查后再回答，不要只看第一条；表格按“列名：值”阅读。
6. 只要资料中出现了与问题对应的数值或条款，即使表述略有差异，也应直接回答并引用，不要拒答。
7. 【对话历史】只用于理解当前问题里的指代，不能作为回答证据；证据只能来自【资料】，引用编号必须对应【资料】中的来源。"""

REFUSAL_ANSWER = "根据现有资料无法回答。"

RETRY_INSTRUCTION = """
请先在资料中找到与问题所指指标名称对应的那一行（例如问毛利率就找“毛利率”行，问现金流就找“经营活动现金流净额”行，问订阅服务就找“订阅服务”行），不要引用其他指标的行。
然后逐字引用该行作为证据，再给出答案。
格式：
证据：<原文行>
答案：<回答>[n]
证据必须逐字来自资料，不得计算、换算或推断；表格请逐行引用，不要合并表头与数据行。
如果资料中确实没有该指标，只输出：根据现有资料无法回答。"""

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CITATION_STRIP_RE = re.compile(r"\[\d+\]")
_COMPACT_RE = re.compile(r"[\s，。；：:、（）()\[\]【】<>《》\-—•|]")


def _compact(text: str) -> str:
    return _COMPACT_RE.sub("", text)


def _numbers(text: str) -> set[str]:
    text = _CITATION_STRIP_RE.sub("", text)
    return {match.replace(",", "") for match in _NUMBER_RE.findall(text)}


def _extract_answer(text: str) -> str:
    match = re.search(r"答案[:：]\s*(.+)", text, re.S)
    return match.group(1).strip() if match else text.strip()


def _extract_evidence(text: str) -> str:
    match = re.search(r"证据[:：]\s*(.+?)(?:\n\s*答案[:：]|$)", text, re.S)
    return match.group(1).strip().strip("<>《》") if match else ""


_QUERY_STOP_RE = re.compile(
    r"请问|请|是多少|多少|是什么|什么|如何|怎么样|怎么|为什么|哪家|哪个|哪些|哪里|在哪|是谁|"
    r"公司|集团|的|呢|吗|[0-9]|[年月日]"
)


def _query_key(query: str) -> str:
    """Strip question scaffolding and numbers, leaving the subject phrase."""
    return _QUERY_STOP_RE.sub("", query).strip(" ，。？?！!：:")


def _subject_matches(query: str, evidence: str) -> bool:
    """Reject evidence whose subject differs from what the question asks.

    This is what stops "员工总人数" from being answered with the R&D headcount
    just because both contain a person count.
    """
    key = _query_key(query)
    if not key:
        return True
    compact_evidence = _compact(evidence)
    if key in compact_evidence:
        return True
    if ("占比" in query or "比例" in query) and re.search(r"\d+(?:\.\d+)?\s*[%％]", evidence):
        return True
    grams = _bigrams(key)
    if not grams:
        return True
    evidence_grams = _bigrams(evidence)
    return len(grams & evidence_grams) / len(grams) >= 0.6


def _retry_is_grounded(candidate: str, evidence: str, sources: str, query: str) -> bool:
    if not evidence or not _evidence_supported(evidence, sources):
        return False
    if not _subject_matches(query, evidence):
        return False
    allowed = _numbers(evidence) | _numbers(query)
    return _numbers(candidate) <= allowed


def _bigrams(text: str) -> set[str]:
    chars = "".join(ch for ch in _compact(text) if ch.isalnum())
    if len(chars) <= 1:
        return {chars} if chars else set()
    return {chars[i : i + 2] for i in range(len(chars) - 1)}


def _evidence_supported(evidence: str, sources: str) -> bool:
    """Accept verbatim quotes, but tolerate table rows the model re-flowed.

    Small models often rewrite ``指标 | 2024年度 | 2023年度`` as
    ``[表格 1] 指标：毛利率；2024年度：…``. Requiring a byte-exact substring
    throws those away, so fall back to checking each fragment's label and
    all of its numbers against the sources.
    """
    compact_evidence = _compact(evidence)
    compact_sources = _compact(sources)
    if compact_evidence and compact_evidence in compact_sources:
        return True
    if not _numbers(evidence) <= _numbers(sources):
        return False

    source_bigrams = _bigrams(sources)
    for fragment in re.split(r"[；;，,。\n]+", evidence):
        label = re.split(r"\d", re.sub(r"表格\s*\d*", "", fragment))[0]
        label = _compact(label.replace("指标", ""))
        if not label:
            continue
        if label in compact_sources:
            continue
        grams = _bigrams(label)
        if grams and len(grams & source_bigrams) / len(grams) >= 0.6:
            continue
        return False
    return True


def _format_table_text(text: str) -> str:
    """Render packed table rows as readable bullet lines for the LLM."""
    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") or " | " in line:
            lines.append(line)
            continue
        if line.count(":") + line.count("：") >= 2:
            lines.append("- " + line.replace(": ", "：").replace(":", "："))
        else:
            lines.append(line)
    return "\n".join(lines)


def _source_block(index: int, hit: dict[str, Any], limit: int = 1200) -> str:
    text = hit.get("context") or hit["text"]
    text = normalize(text)
    if hit.get("meta", {}).get("table"):
        text = _format_table_text(text)
    if len(text) > limit:
        text = text[:limit] + "…"
    header = f"[{index}] 《{hit['doc_name']}》"
    if hit.get("page"):
        header += f" 第 {hit['page']} 页"
    if hit.get("meta", {}).get("heading"):
        header += f" · {hit['meta']['heading']}"
    return f"{header}\n{text}"


def _citations(answer: str, hits: list[dict]) -> list[dict]:
    indices = sorted({int(match) for match in CITATION_RE.findall(answer)})
    citations = []
    for position in indices:
        if not (1 <= position <= len(hits)):
            continue
        hit = hits[position - 1]
        citations.append(
            {
                "index": position,
                "chunk_id": hit["chunk_id"],
                "doc_id": hit["doc_id"],
                "doc_name": hit["doc_name"],
                "page": hit["page"],
                "score": round(float(hit["score"]), 6),
                "preview": snippet(hit["text"], 200),
            }
        )
    return citations


def _format_history(history: list[dict[str, Any]] | None, limit: int = 6) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for item in history[-limit:]:
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if len(content) > 500:
            content = content[:500] + "…"
        label = "用户" if role == "user" else "助手"
        lines.append(f"{label}：{content}")
    return "\n".join(lines)


def _user_prompt(query: str, sources: str, history: list[dict[str, Any]] | None) -> str:
    history_block = _format_history(history)
    parts: list[str] = []
    if history_block:
        parts.append(f"【对话历史】（仅用于理解指代，不作为回答证据）\n{history_block}")
    parts.append(f"【资料】\n{sources}")
    parts.append(f"【问题】\n{query}")
    return "\n\n".join(parts)


def answer_question(
    kb_id: str,
    query: str,
    *,
    top_k: int = 5,
    mode: str = "hybrid",
    min_score: float | None = None,
    relative_cutoff: float | None = None,
    llm: LLMClient | None = None,
    retrieval_query: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    query_used = (retrieval_query or query).strip() or query

    hits, total_chunks, retrieve_ms, _ = retrieval.retrieve(
        kb_id,
        query_used,
        top_k=top_k,
        mode=mode,
        include_context=True,
        min_score=min_score,
        relative_cutoff=relative_cutoff,
    )

    if not hits:
        return {
            "query": query,
            "query_used": query_used,
            "answer": REFUSAL_ANSWER,
            "refused": True,
            "grounded": False,
            "retried": False,
            "citations": [],
            "sources": [],
            "model": None,
            "total_chunks": total_chunks,
            "retrieve_latency_ms": round(retrieve_ms, 2),
            "llm_latency_ms": 0.0,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    client = llm or get_llm()
    sources = "\n\n".join(_source_block(index, hit) for index, hit in enumerate(hits, start=1))
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(query, sources, history)},
    ]

    llm_started = time.perf_counter()
    answer = client.chat(messages, temperature=0.0)
    llm_ms = (time.perf_counter() - llm_started) * 1000

    refused = any(marker in answer for marker in REFUSAL_MARKERS)
    retried = False

    if refused:
        # 7B models often miss a value that is present but densely formatted;
        # a second pass that forces verbatim evidence fixes most false refusals.
        retry_started = time.perf_counter()
        retry = client.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": _user_prompt(query, sources, history) + "\n" + RETRY_INSTRUCTION,
                },
            ],
            temperature=0.0,
        )
        llm_ms += (time.perf_counter() - retry_started) * 1000
        candidate = _extract_answer(retry)
        evidence = _extract_evidence(retry)
        if (
            not any(marker in candidate for marker in REFUSAL_MARKERS)
            and _retry_is_grounded(candidate, evidence, sources, query)
        ):
            answer = candidate
            refused = False
            retried = True

    citations = _citations(answer, hits)

    return {
        "query": query,
        "query_used": query_used,
        "answer": answer,
        "refused": refused,
        "grounded": bool(citations) and not refused,
        "retried": retried,
        "citations": citations,
        "sources": [
            {
                "index": index,
                "chunk_id": hit["chunk_id"],
                "doc_name": hit["doc_name"],
                "text": normalize(hit.get("context") or hit["text"])[:1200],
            }
            for index, hit in enumerate(hits, start=1)
        ],
        "model": client.model,
        "total_chunks": total_chunks,
        "retrieve_latency_ms": round(retrieve_ms, 2),
        "llm_latency_ms": round(llm_ms, 2),
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


async def answer_question_stream(
    kb_id: str,
    query: str,
    *,
    top_k: int = 5,
    mode: str = "hybrid",
    min_score: float | None = None,
    relative_cutoff: float | None = None,
    llm: LLMClient | None = None,
    retrieval_query: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Stream answer deltas, then emit a final event with the persisted metadata."""
    started = time.perf_counter()
    query_used = (retrieval_query or query).strip() or query
    yield {"type": "status", "stage": "retrieving", "query_used": query_used}

    hits, total_chunks, retrieve_ms, _ = retrieval.retrieve(
        kb_id,
        query_used,
        top_k=top_k,
        mode=mode,
        include_context=True,
        min_score=min_score,
        relative_cutoff=relative_cutoff,
    )

    if not hits:
        yield {
            "type": "final",
            "result": {
                "query": query,
                "query_used": query_used,
                "answer": REFUSAL_ANSWER,
                "refused": True,
                "grounded": False,
                "retried": False,
                "citations": [],
                "sources": [],
                "model": None,
                "total_chunks": total_chunks,
                "retrieve_latency_ms": round(retrieve_ms, 2),
                "llm_latency_ms": 0.0,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        }
        return

    client = llm or get_llm()
    sources = "\n\n".join(_source_block(index, hit) for index, hit in enumerate(hits, start=1))
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(query, sources, history)},
    ]
    yield {"type": "status", "stage": "generating", "sources": len(hits)}

    llm_started = time.perf_counter()
    answer_parts: list[str] = []
    async for piece in client.async_chat_stream(messages, temperature=0.0):
        answer_parts.append(piece)
        yield {"type": "delta", "text": piece}
    answer = "".join(answer_parts).strip()
    llm_ms = (time.perf_counter() - llm_started) * 1000

    refused = any(marker in answer for marker in REFUSAL_MARKERS)
    retried = False
    if refused:
        retry_started = time.perf_counter()
        yield {"type": "status", "stage": "retrying"}
        yield {"type": "reset"}
        retry_parts: list[str] = []
        retry_messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": _user_prompt(query, sources, history) + "\n" + RETRY_INSTRUCTION,
            },
        ]
        async for piece in client.async_chat_stream(retry_messages, temperature=0.0):
            retry_parts.append(piece)
            yield {"type": "delta", "text": piece}
        llm_ms += (time.perf_counter() - retry_started) * 1000
        retry = "".join(retry_parts).strip()
        candidate = _extract_answer(retry)
        evidence = _extract_evidence(retry)
        if (
            not any(marker in candidate for marker in REFUSAL_MARKERS)
            and _retry_is_grounded(candidate, evidence, sources, query)
        ):
            answer = candidate
            refused = False
            retried = True

    citations = _citations(answer, hits)
    yield {
        "type": "final",
        "result": {
            "query": query,
            "query_used": query_used,
            "answer": answer,
            "refused": refused,
            "grounded": bool(citations) and not refused,
            "retried": retried,
            "citations": citations,
            "sources": [
                {
                    "index": index,
                    "chunk_id": hit["chunk_id"],
                    "doc_name": hit["doc_name"],
                    "text": normalize(hit.get("context") or hit["text"])[:1200],
                }
                for index, hit in enumerate(hits, start=1)
            ],
            "model": client.model,
            "total_chunks": total_chunks,
            "retrieve_latency_ms": round(retrieve_ms, 2),
            "llm_latency_ms": round(llm_ms, 2),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        },
    }

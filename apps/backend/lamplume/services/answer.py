"""RAG answer generation: retrieve -> prompt with citations -> LLM."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

from . import retrieval
from .llm import LLMClient, get_llm
from .text import normalize, snippet

CITATION_RE = re.compile(r"\[(\d{1,2})\]")
REFUSAL_MARKERS = (
    "无法回答",
    "资料不足",
    "无法确定",
    "没有相关信息",
    "无法从资料",
    "无法精确",
    "无法统计",
    "无法汇总",
    "无法计算",
)
_MATERIAL_REFUSAL_RE = re.compile(
    r"(资料|文档|原文|知识库|材料|表格|内容|上下文)[^。！？!?\n]{0,12}"
    r"(没有找到|未找到|找不到|无法找到|未提供|未出现|未提及|未提到|"
    r"没有提及|没有提到|未包含|不包含|没有直接给出|未给出)"
)

SYSTEM_PROMPT = """你是个人知识库助手。只能依据用户提供的【资料】回答，禁止使用资料之外的知识。
规则：
1. 每个结论后必须标注来源编号，例如 [1]；可同时引用多个来源 [1][2]。
2. 资料不足以回答时，只输出：根据现有资料无法回答。
3. 数字、日期、金额、条款必须与资料完全一致，不得推测或改写。
4. 用中文回答，先给结论，再给依据，保持简洁。只回答用户问题直接涉及的内容，不要主动罗列资料中的全部信息（如联系方式、全部工作经历、全部教育经历）；普通问题控制在 2–4 句，除非用户明确要求详细总结或列清单。
5. 资料可能有多条，先检查与问题最相关的证据再回答；不要逐条复述无关资料；表格按“列名：值”阅读。
6. 只要资料中出现了与问题对应的数值或条款，即使表述略有差异，也应直接回答并引用，不要拒答。
7. 如果问题要求总计、合计、平均、占比、求和或统计，而资料中没有现成结果，不要自行跨行计算；请说明资料不足，并提示查看完整表格。
8. 【对话历史】只用于理解当前问题里的指代，不能作为回答证据；证据只能来自【资料】，引用编号必须对应【资料】中的来源。"""

REFUSAL_ANSWER = "根据现有资料无法回答。"

RETRY_INSTRUCTION = """
请重新仔细阅读【资料】，找到与问题直接相关的原文句子或表格行，不要引用与问题无关的其他条目。
先逐字摘录该处原文作为证据，再依据证据给出简洁答案。
格式：
证据：<逐字摘自资料的原文>
答案：<回答>[n]
要求：
1. 证据必须逐字来自资料，不得计算、换算或推断；表格请按“列名：值”逐行引用，不要合并表头与数据行。
2. 只要资料中有能回答问题的信息（包括定义、说明、数值），就直接回答并标注来源编号，不要拒答。
3. 如果资料中确实找不到能回答问题的内容，只输出：根据现有资料无法回答。"""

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


_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?\n]+")
_AFFIRMATIVE_EVIDENCE_RE = re.compile(
    r"(资料|原文|文档|表格)(中|里)?(提到|显示|表明|写明|记载|指出|给出)"
)
_CONTRAST_RE = re.compile(r"但|不过|然而")


def _is_refusal_clause(clause: str) -> bool:
    return any(marker in clause for marker in REFUSAL_MARKERS) or bool(
        _MATERIAL_REFUSAL_RE.search(clause)
    )


def _has_evidence_signal(clause: str) -> bool:
    stripped = _CITATION_STRIP_RE.sub("", clause)
    if _AFFIRMATIVE_EVIDENCE_RE.search(stripped):
        return True
    return bool(_CONTRAST_RE.search(stripped) and re.search(r"\d", stripped))


def _is_substantive_clause(clause: str) -> bool:
    if _has_evidence_signal(clause):
        return True
    stripped = _CITATION_STRIP_RE.sub("", clause)
    if not _COMPACT_RE.sub("", stripped):
        return False
    return bool(CITATION_RE.search(clause) or re.search(r"\d", stripped))


def _is_refusal(answer: str) -> bool:
    """Only treat an answer as refused when no substantive content remains."""
    text = (answer or "").strip()
    if not text or not _is_refusal_clause(text):
        return False
    for clause in _SENTENCE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause:
            continue
        if _is_refusal_clause(clause):
            if _has_evidence_signal(clause):
                return False
            continue
        if _is_substantive_clause(clause):
            return False
    return True


_QUERY_NORMALIZE_RE = re.compile(r"有多少人|多少人|有几个人|几个人")
_HEADCOUNT_RE = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:人|名|位)")
_QUERY_STOP_RE = re.compile(
    r"请问|请|是多少|有多少|多少|是什么|什么时候|什么|何时|有几|几号|几月|几天|几个|几|"
    r"如何|怎么样|怎么|为什么|哪家|哪个|哪些|哪里|在哪|是谁|是否|有没有|"
    r"公司|集团|的|呢|吗|[0-9]|[年月日]"
)


def _query_key(query: str) -> str:
    """Strip question scaffolding and numbers, leaving the subject phrase."""
    normalized = _QUERY_NORMALIZE_RE.sub("人数", query)
    return _QUERY_STOP_RE.sub("", normalized).strip(" ，。？?！!：:")


def _subject_matches(query: str, evidence: str) -> bool:
    """Reject evidence whose subject differs from what the question asks.

    This is what stops "员工总人数" from being answered with the R&D headcount
    just because both contain a person count.
    """
    key = _query_key(query)
    if not key:
        return True
    if key == "人数" and _HEADCOUNT_RE.search(evidence):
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


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _window_around(context: str, child: str, limit: int) -> str:
    """Pick a context window that always contains the matched child chunk."""
    if not context:
        return _clip(child, limit)
    if len(context) <= limit:
        return context
    anchor = child.strip()
    if not anchor:
        return _clip(context, limit)
    position = context.find(anchor)
    if position < 0:
        probe = anchor[: min(len(anchor), 80)]
        position = context.find(probe) if probe else -1
    if position < 0:
        return _clip(anchor, limit)
    if len(anchor) >= limit:
        return _clip(anchor, limit)
    remaining = limit - len(anchor)
    lead = min(position, remaining // 4)
    start = position - lead
    end = start + limit
    if end > len(context):
        end = len(context)
        start = max(0, end - limit)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(context) else ""
    return f"{prefix}{context[start:end]}{suffix}"


def _source_text(hit: dict[str, Any], limit: int = 1200) -> str:
    child = normalize(hit["text"])
    context = normalize(hit.get("context") or "")
    if hit.get("meta", {}).get("table"):
        child = _format_table_text(child)
        context = _format_table_text(context) if context else ""
    return _window_around(context, child, limit)


def _time_label(meta: dict[str, Any]) -> str:
    start = meta.get("start_time")
    end = meta.get("end_time")
    if start and end:
        return f"{start}–{end}"
    return str(start or "")


def _source_block(index: int, hit: dict[str, Any], limit: int = 1200) -> str:
    text = _source_text(hit, limit)
    meta = hit.get("meta") or {}
    header = f"[{index}] 《{hit['doc_name']}》"
    if hit.get("page"):
        header += f" 第 {hit['page']} 页"
    time_label = _time_label(meta)
    if time_label:
        header += f" · {time_label}"
    if meta.get("heading"):
        header += f" · {meta['heading']}"
    return f"{header}\n{text}"


def _citations(answer: str, hits: list[dict]) -> list[dict]:
    indices = sorted({int(match) for match in CITATION_RE.findall(answer)})
    citations = []
    for position in indices:
        if not (1 <= position <= len(hits)):
            continue
        hit = hits[position - 1]
        meta = hit.get("meta") or {}
        citation = {
            "index": position,
            "chunk_id": hit["chunk_id"],
            "doc_id": hit["doc_id"],
            "doc_name": hit["doc_name"],
            "page": hit["page"],
            "score": round(float(hit["score"]), 6),
            "preview": snippet(hit["text"], 200),
            "meta": meta,
        }
        if meta.get("start_time"):
            citation["start_time"] = meta["start_time"]
            citation["end_time"] = meta.get("end_time")
        citations.append(citation)
    return citations


def _refused_assistant(item: dict[str, Any]) -> bool:
    if item.get("role") != "assistant":
        return False
    meta = item.get("meta")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta) if meta else {}
        except ValueError:
            meta = {}
    return bool(isinstance(meta, dict) and meta.get("refused"))


def clean_history(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Drop refused assistant turns (and their questions) from conversation history."""
    cleaned: list[dict[str, Any]] = []
    for item in history or []:
        role = item.get("role")
        if not str(item.get("content") or "").strip():
            continue
        if _refused_assistant(item):
            if cleaned and cleaned[-1].get("role") == "user":
                cleaned.pop()
            continue
        cleaned.append(item)
    return cleaned


def _format_history(history: list[dict[str, Any]] | None, limit: int = 6) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for item in clean_history(history)[-limit:]:
        role = item.get("role")
        content = str(item.get("content") or "").strip()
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
    use_rerank: bool | None = None,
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
        use_rerank=use_rerank,
    )
    hits = retrieval.select_relevant_hits(hits, query_used, mode)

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

    refused = _is_refusal(answer)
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
        if not _is_refusal(candidate) and _retry_is_grounded(candidate, evidence, sources, query):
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
                "doc_id": hit["doc_id"],
                "doc_name": hit["doc_name"],
                "page": hit["page"],
                "meta": hit.get("meta") or {},
                "preview": snippet(hit["text"], 160),
                "text": _source_text(hit),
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
    use_rerank: bool | None = None,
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
        use_rerank=use_rerank,
    )
    hits = retrieval.select_relevant_hits(hits, query_used, mode)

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
    async with aclosing(client.async_chat_stream(messages, temperature=0.0)) as stream:
        async for piece in stream:
            answer_parts.append(piece)
            yield {"type": "delta", "text": piece}
    answer = "".join(answer_parts).strip()
    llm_ms = (time.perf_counter() - llm_started) * 1000

    refused = _is_refusal(answer)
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
        async with aclosing(
            client.async_chat_stream(retry_messages, temperature=0.0)
        ) as stream:
            async for piece in stream:
                retry_parts.append(piece)
                yield {"type": "delta", "text": piece}
        llm_ms += (time.perf_counter() - retry_started) * 1000
        retry = "".join(retry_parts).strip()
        candidate = _extract_answer(retry)
        evidence = _extract_evidence(retry)
        if not _is_refusal(candidate) and _retry_is_grounded(candidate, evidence, sources, query):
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
                    "doc_id": hit["doc_id"],
                    "doc_name": hit["doc_name"],
                    "page": hit["page"],
                    "meta": hit.get("meta") or {},
                    "preview": snippet(hit["text"], 160),
                    "text": _source_text(hit),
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

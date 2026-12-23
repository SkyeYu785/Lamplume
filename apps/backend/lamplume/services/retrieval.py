"""Hybrid retrieval over child chunks, with parent blocks as context.

Children are indexed (dense + BM25, fused with Reciprocal Rank Fusion); the API
returns the matched child plus its parent block, which is what a generator
should actually read (small-to-big retrieval).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass

import numpy as np

from .. import db
from ..config import get_settings
from .bm25 import BM25Index
from .embedding import get_embedder
from .rerank import get_reranker, reranker_status, validate_scores
from .vector_store import get_vector_store

logger = logging.getLogger(__name__)

RRF_K = 60

_QUOTED_RE = re.compile(r'"([^"]{1,80})"|“([^”]{1,80})”|「([^」]{1,80})」')
_EXACT_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/,%+-]*")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]{1,}")


def normalize_query(query: str) -> str:
    """Normalize full-width characters and whitespace before retrieval."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", query)).strip()


def _normalize_match(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    return re.sub(r"[\s,，]", "", text)


def _exact_terms(query: str) -> list[str]:
    """Extract numbers, codes, dates and quoted phrases that deserve exact matching."""
    norm = unicodedata.normalize("NFKC", query)
    raw_terms: list[str] = []
    for match in _QUOTED_RE.finditer(norm):
        term = next((group for group in match.groups() if group), "").strip()
        if term:
            raw_terms.append(term)
    for match in _EXACT_TOKEN_RE.finditer(norm):
        token = match.group(0).strip("._/,-")
        if len(token) < 2:
            continue
        if not re.search(r"\d", token) and not any(ch in token for ch in "-_/"):
            continue
        raw_terms.append(token)
    seen: set[str] = set()
    terms: list[str] = []
    for term in raw_terms:
        key = _normalize_match(term)
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def _highlight_terms(query: str) -> list[str]:
    norm = unicodedata.normalize("NFKC", query)
    terms = list(_exact_terms(norm))
    for match in _CJK_RUN_RE.finditer(norm):
        run = match.group(0)
        if len(run) <= 4:
            terms.append(run)
        else:
            terms.extend(run[index : index + 2] for index in range(len(run) - 1))
    for match in _WORD_RE.finditer(norm):
        terms.append(match.group(0))
    seen: set[str] = set()
    unique: list[str] = []
    for term in sorted((item.lower() for item in terms if item), key=len, reverse=True):
        if term not in seen:
            seen.add(term)
            unique.append(term)
    return unique


_QUESTION_RE = re.compile(
    r"[?？]|怎么|如何|为什么|什么|哪些|哪个|是否|多少|多久|何时|吗|呢|请|帮我|总结|对比|分析|解释"
)
_PLAIN_TERM_RE = re.compile(r"^[A-Za-z0-9._/,\-+% ]+$")


def _looks_like_keyword_query(query: str) -> bool:
    text = normalize_query(query)
    if not text:
        return False
    if len(text) <= 12 and not _QUESTION_RE.search(text):
        return True
    return bool(_PLAIN_TERM_RE.fullmatch(text)) and len(text) <= 24


def select_relevant_hits(hits: list[dict], query: str, mode: str) -> list[dict]:
    """Drop weak tail results so search and answer only use relevant chunks."""
    if not hits:
        return []
    if not any(hit.get("scores") for hit in hits):
        return hits

    def scores(hit: dict) -> dict:
        return hit.get("scores") or {}

    exact_hits = [hit for hit in hits if float(scores(hit).get("exact", 0)) > 0]
    if exact_hits:
        return exact_hits

    keyword_hits = [hit for hit in hits if float(scores(hit).get("keyword", 0)) > 0]
    if _looks_like_keyword_query(query) and keyword_hits:
        query_norm = _normalize_match(query)
        if query_norm:
            full_matches = [
                hit
                for hit in keyword_hits
                if query_norm in _normalize_match(hit["text"])
            ]
            if full_matches:
                return full_matches
        return keyword_hits

    if mode == "keyword":
        return keyword_hits

    vectors = [float(scores(hit).get("vector", 0)) for hit in hits]
    top_vector = max(vectors) if vectors else 0.0
    vector_kept = (
        [
            hit
            for hit in hits
            if float(scores(hit).get("vector", 0)) >= top_vector * 0.75
        ]
        if top_vector > 0.05
        else []
    )
    if mode == "vector":
        return vector_kept

    keep_ids = {hit["chunk_id"] for hit in vector_kept}
    if keyword_hits:
        top_keyword = max(float(scores(hit).get("keyword", 0)) for hit in keyword_hits)
        keep_ids.update(
            hit["chunk_id"]
            for hit in keyword_hits
            if float(scores(hit).get("keyword", 0)) >= top_keyword * 0.35
        )
    return [hit for hit in hits if hit["chunk_id"] in keep_ids]


def search_snippet(text: str, query: str, max_len: int = 180) -> tuple[str, list[list[int]]]:
    """Build a short highlighted snippet around the first query match."""
    source = text or ""
    if len(source) <= max_len:
        snippet = source
        offset = 0
    else:
        lower = source.lower()
        first = None
        for term in _highlight_terms(query):
            position = lower.find(term)
            if position >= 0 and (first is None or position < first):
                first = position
        offset = 0 if first is None else max(0, first - max_len // 3)
        if offset + max_len > len(source):
            offset = max(0, len(source) - max_len)
        snippet = source[offset : offset + max_len]
    ranges: list[list[int]] = []
    for term in _highlight_terms(query):
        if not term:
            continue
        for match in re.finditer(re.escape(term), snippet, re.IGNORECASE):
            ranges.append([match.start(), match.end()])
    ranges.sort()
    merged: list[list[int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    prefix = "…" if offset > 0 else ""
    suffix = "…" if offset + max_len < len(source) else ""
    if prefix or suffix:
        shift = len(prefix)
        snippet = prefix + snippet + suffix
        merged = [[start + shift, end + shift] for start, end in merged]
    return snippet, merged


class IndexMismatch(RuntimeError):
    """Raised when stored vectors were produced by a different embedder."""


@dataclass
class KBIndex:
    version: int
    size: int
    dim: int
    chunk_ids: list[str]
    texts: list[str]
    doc_ids: list[str]
    doc_names: list[str]
    ordinals: list[int]
    pages: list[int | None]
    tokens: list[int]
    starts: list[int | None]
    ends: list[int | None]
    metas: list[dict]
    parent_ids: list[str | None]
    parent_texts: list[str | None]
    bm25: BM25Index
    id_index: dict[str, int]


_cache: dict[str, KBIndex] = {}
_cache_lock = threading.Lock()


def invalidate(kb_id: str | None = None) -> None:
    with _cache_lock:
        if kb_id is None:
            _cache.clear()
        else:
            _cache.pop(kb_id, None)
    get_vector_store().invalidate(kb_id)


def _build(kb_id: str, version: int) -> KBIndex:
    rows = db.query_all(
        """
        SELECT c.id, c.doc_id, c.ordinal, c.text, c.page, c.token_count,
               c.start_offset, c.end_offset, c.meta, c.parent_id,
               c.dim, c.embedding_sig,
               d.name AS doc_name, p.text AS parent_text
        FROM chunks c
        JOIN documents d ON d.id = c.doc_id
        LEFT JOIN chunks p ON p.id = c.parent_id
        WHERE c.kb_id = ? AND c.level = 'child' AND c.excluded = 0 AND d.status = 'ready'
        ORDER BY c.doc_id, c.ordinal
        """,
        (kb_id,),
    )

    if not rows:
        return KBIndex(
            version=version,
            size=0,
            dim=0,
            chunk_ids=[],
            texts=[],
            doc_ids=[],
            doc_names=[],
            ordinals=[],
            pages=[],
            tokens=[],
            starts=[],
            ends=[],
            metas=[],
            parent_ids=[],
            parent_texts=[],
            bm25=BM25Index([]),
            id_index={},
        )

    kb = db.query_one(
        "SELECT embedding_provider, embedding_model, embedding_dim, embedding_sig"
        " FROM knowledge_bases WHERE id = ?",
        (kb_id,),
    )
    embedder = get_embedder()
    current_prefix = f"{embedder.name}:{embedder.model}:"
    stored = {row["embedding_sig"] for row in rows if row["embedding_sig"]}
    if kb and kb.get("embedding_sig"):
        stored.add(str(kb["embedding_sig"]))
    if stored:
        mismatched = sorted(sig for sig in stored if not sig.startswith(current_prefix))
        if mismatched:
            raise IndexMismatch(
                f"知识库索引由 {mismatched[0]} 生成，当前 embedding 配置为 {current_prefix}*，"
                "两者不一致。请恢复原 embedding 配置，或新建知识库重新导入文档。"
            )

    dim = int((kb or {}).get("embedding_dim") or 0)
    if dim <= 0:
        for sig in stored:
            raw_dim = sig.rsplit(":", 1)[-1]
            if raw_dim.isdigit():
                dim = int(raw_dim)
                break
    if dim <= 0:
        dim = int(rows[0]["dim"]) or embedder.dim
    texts = [row["text"] for row in rows]
    chunk_ids = [row["id"] for row in rows]
    metas = []
    for row in rows:
        try:
            metas.append(json.loads(row["meta"]) if row["meta"] else {})
        except (TypeError, ValueError):
            metas.append({})

    return KBIndex(
        version=version,
        size=len(rows),
        dim=dim,
        chunk_ids=chunk_ids,
        texts=texts,
        doc_ids=[row["doc_id"] for row in rows],
        doc_names=[row["doc_name"] for row in rows],
        ordinals=[int(row["ordinal"]) for row in rows],
        pages=[row["page"] for row in rows],
        tokens=[int(row["token_count"] or 0) for row in rows],
        starts=[row["start_offset"] for row in rows],
        ends=[row["end_offset"] for row in rows],
        metas=metas,
        parent_ids=[row["parent_id"] for row in rows],
        parent_texts=[row["parent_text"] for row in rows],
        bm25=BM25Index(texts),
        id_index={chunk_id: position for position, chunk_id in enumerate(chunk_ids)},
    )


def get_index(kb_id: str) -> KBIndex:
    kb = db.query_one("SELECT version FROM knowledge_bases WHERE id = ?", (kb_id,))
    if kb is None:
        raise KeyError(kb_id)
    with _cache_lock:
        cached = _cache.get(kb_id)
        if cached is not None and cached.version == kb["version"]:
            return cached
    index = _build(kb_id, int(kb["version"]))
    with _cache_lock:
        _cache[kb_id] = index
    return index


def _top_indices(scores: np.ndarray, limit: int) -> list[tuple[int, float]]:
    if scores.size == 0 or limit <= 0:
        return []
    limit = min(limit, scores.size)
    candidates = np.argpartition(-scores, limit - 1)[:limit]
    ordered = candidates[np.argsort(-scores[candidates])]
    return [(int(i), float(scores[i])) for i in ordered if scores[i] > 0]


@dataclass
class Filters:
    min_score: float
    relative_cutoff: float
    max_per_doc: int
    dedupe_parent: bool


def _resolve_filters(
    min_score: float | None,
    relative_cutoff: float | None,
    max_per_doc: int | None,
    dedupe_parent: bool | None,
) -> Filters:
    settings = get_settings()
    return Filters(
        min_score=settings.min_score if min_score is None else max(0.0, min_score),
        relative_cutoff=(
            settings.relative_cutoff
            if relative_cutoff is None
            else min(1.0, max(0.0, relative_cutoff))
        ),
        max_per_doc=settings.max_per_doc if max_per_doc is None else max(0, max_per_doc),
        dedupe_parent=settings.dedupe_parent if dedupe_parent is None else dedupe_parent,
    )


def _apply_filters(hits: list[dict], top_k: int, filters: Filters, score_key: str) -> tuple[list[dict], int]:
    """Drop irrelevant tail, de-duplicate parents/documents, then truncate.

    Returns the kept hits and how many were rejected by the filters (hits cut
    off by ``top_k`` are truncation, not rejection).
    """
    if not hits:
        return [], 0

    top_score = max((hit["scores"].get(score_key, 0.0) for hit in hits), default=0.0)
    cutoff = top_score * filters.relative_cutoff if top_score > 0 else 0.0

    kept: list[dict] = []
    dropped = 0
    parent_seen: set[str] = set()
    per_doc: dict[str, int] = {}

    for hit in hits:
        if len(kept) >= top_k:
            break

        score = hit["scores"].get(score_key, 0.0)
        if filters.min_score and score < filters.min_score:
            dropped += 1
            continue
        if filters.relative_cutoff and cutoff and score < cutoff:
            dropped += 1
            continue

        parent_id = hit.get("parent_id")
        if filters.dedupe_parent and parent_id:
            if parent_id in parent_seen:
                dropped += 1
                continue
            parent_seen.add(parent_id)

        doc_id = hit["doc_id"]
        if filters.max_per_doc and per_doc.get(doc_id, 0) >= filters.max_per_doc:
            dropped += 1
            continue
        per_doc[doc_id] = per_doc.get(doc_id, 0) + 1

        kept.append(hit)

    return kept, dropped


def retrieve(
    kb_id: str,
    query: str,
    top_k: int = 6,
    mode: str = "hybrid",
    *,
    index: KBIndex | None = None,
    include_context: bool = True,
    min_score: float | None = None,
    relative_cutoff: float | None = None,
    max_per_doc: int | None = None,
    dedupe_parent: bool | None = None,
    use_rerank: bool | None = None,
) -> tuple[list[dict], int, float, dict]:
    """Return ``(hits, total_child_chunks, latency_ms, stats)``.

    ``use_rerank=False`` skips the reranker entirely (used by evaluation to
    measure the rerank lift).
    """
    started = time.perf_counter()
    index = index if index is not None else get_index(kb_id)
    if index.size == 0:
        return [], 0, (time.perf_counter() - started) * 1000, {
            "recalled": 0,
            "returned": 0,
            "dropped": 0,
            "rerank_applied": False,
            "rerank_warning": None,
            "filter_score": "",
            "candidates": [],
        }

    normalized_query = normalize_query(query)
    exact_terms = _exact_terms(normalized_query)
    exact_norms = [_normalize_match(term) for term in exact_terms]
    exact_counts: dict[int, int] = {}
    if exact_norms:
        for position, text in enumerate(index.texts):
            haystack = _normalize_match(text)
            matched = sum(1 for term in exact_norms if term in haystack)
            if matched:
                exact_counts[position] = matched

    query_vector = get_embedder().embed_query(normalized_query)
    query_vector = np.asarray(query_vector, dtype=np.float32)
    norm = float(np.linalg.norm(query_vector))
    if norm:
        query_vector = query_vector / norm
    if query_vector.size != index.dim:
        raise IndexMismatch("查询向量维度与索引维度不一致，请检查 embedding 模型配置")

    filters = _resolve_filters(min_score, relative_cutoff, max_per_doc, dedupe_parent)

    reranker = None
    rerank_warning: str | None = None
    if use_rerank is not False:
        try:
            candidate = get_reranker()
        except Exception as exc:  # noqa: BLE001 - a broken rerank config must not break search
            candidate = None
            rerank_warning = f"reranker 配置错误：{exc}"
            logger.warning("reranker unavailable, falling back to hybrid ranking: %s", exc)

        if candidate is not None:
            usable, warning = reranker_status(candidate)
            if usable:
                reranker = candidate
            else:
                rerank_warning = warning
                logger.warning("reranker self-test failed, falling back to hybrid ranking: %s", warning)

    recall_limit = max(top_k, get_settings().rerank_candidates) if reranker else max(top_k * 4, 40)
    recall_limit = min(recall_limit, index.size)

    vector_hits = get_vector_store(int(query_vector.shape[0])).query(
        kb_id, query_vector, recall_limit
    )
    vector_scores = {chunk_id: score for chunk_id, score in vector_hits}
    vector_ranked = [
        (index.id_index[chunk_id], score)
        for chunk_id, score in vector_hits
        if chunk_id in index.id_index
    ]

    keyword_scores = index.bm25.scores(normalized_query).copy()
    for position, count in exact_counts.items():
        keyword_scores[position] += 0.02 * count + 0.001
    keyword_ranked = _top_indices(keyword_scores, recall_limit)

    if mode == "vector":
        fused = {i: score for i, score in vector_ranked}
        for position, count in exact_counts.items():
            fused[position] = fused.get(position, 0.0) + 0.02 * count + 0.001
        candidates = sorted(fused.items(), key=lambda item: item[1], reverse=True)[:recall_limit]
    elif mode == "keyword":
        candidates = keyword_ranked[:recall_limit]
        fused = {i: score for i, score in candidates}
    else:
        scores: dict[int, float] = {}
        for rank, (i, _) in enumerate(vector_ranked):
            scores[i] = scores.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, (i, _) in enumerate(keyword_ranked):
            scores[i] = scores.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        for position, count in exact_counts.items():
            scores[position] = scores.get(position, 0.0) + 0.02 * count + 0.001
        candidates = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:recall_limit]
        fused = dict(candidates)

    hits: list[dict] = []
    for i, score in candidates:
        chunk_id = index.chunk_ids[i]
        hits.append(
            {
                "chunk_id": chunk_id,
                "doc_id": index.doc_ids[i],
                "doc_name": index.doc_names[i],
                "ordinal": index.ordinals[i],
                "text": index.texts[i],
                "page": index.pages[i],
                "parent_id": index.parent_ids[i],
                "context": index.parent_texts[i] if include_context else None,
                "tokens": index.tokens[i],
                "meta": index.metas[i],
                "start_offset": index.starts[i],
                "end_offset": index.ends[i],
                "score": float(fused.get(i, score)),
                "scores": {
                    "vector": float(vector_scores.get(chunk_id, 0.0)),
                    "keyword": float(keyword_scores[i]),
                    "fused": float(fused.get(i, score)),
                    "exact": float(exact_counts.get(i, 0)),
                },
            }
        )

    rerank_applied = False
    candidates_snapshot = [
        {"chunk_id": hit["chunk_id"], "doc_id": hit["doc_id"], "text": hit["text"]}
        for hit in hits
    ]
    if reranker is not None and hits:
        try:
            rerank_scores = reranker.rerank(query, [hit["text"] for hit in hits])
            validate_scores(rerank_scores)
            for hit, rerank_score in zip(hits, rerank_scores):
                exact = float(hit["scores"].get("exact", 0.0))
                hit["scores"]["rerank"] = float(rerank_score) + 0.05 * exact
            hits.sort(key=lambda hit: hit["scores"].get("rerank", -1e9), reverse=True)
            rerank_applied = True
        except Exception as exc:  # noqa: BLE001 - degrade to hybrid ranking
            rerank_warning = str(exc)
            logger.warning("rerank failed, keeping hybrid order: %s", exc)

    if rerank_applied:
        score_key = "rerank"
    elif mode == "keyword":
        score_key = "keyword"
    elif exact_norms:
        score_key = "fused"
    else:
        score_key = "vector"

    recalled = len(hits)
    selected, dropped = _apply_filters(hits, top_k, filters, score_key)
    for rank, hit in enumerate(selected, start=1):
        hit["rank"] = rank
        hit["relevance"] = hit["scores"].get(score_key, 0.0)

    stats = {
        "recalled": recalled,
        "returned": len(selected),
        "dropped": dropped,
        "rerank_applied": rerank_applied,
        "rerank_warning": rerank_warning,
        "filter_score": score_key,
        "candidates": candidates_snapshot,
    }
    return selected, index.size, (time.perf_counter() - started) * 1000, stats

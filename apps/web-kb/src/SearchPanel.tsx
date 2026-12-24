import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { api } from '@shared/api';
import type { KnowledgeBase, RetrievalHit, RetrievalMode, SearchResponse } from '@shared/types';
import { EmptyState } from '@shared/ui';

const MODES: Array<{ value: RetrievalMode; label: string; description: string }> = [
  {
    value: 'hybrid',
    label: '智能',
    description: '综合关键词与语义检索，兼顾精确匹配和同义理解（推荐）',
  },
  {
    value: 'keyword',
    label: '关键词',
    description: '按字面关键词匹配，适合型号、编号、日期等精确查找',
  },
  {
    value: 'vector',
    label: '语义',
    description: '按语义相似度检索，适合用自然语言描述问题',
  },
];

function Highlighted({ text, highlights }: { text: string; highlights: number[][] }) {
  const ranges = (highlights || [])
    .map(([start, end]) => [Math.max(0, start), Math.min(text.length, end)] as [number, number])
    .filter(([start, end]) => end > start)
    .sort((a, b) => a[0] - b[0]);
  const parts: ReactNode[] = [];
  let cursor = 0;
  ranges.forEach(([start, end], index) => {
    if (start > cursor) parts.push(text.slice(cursor, start));
    parts.push(
      <mark key={`${start}-${end}-${index}`} className="search-mark">
        {text.slice(start, end)}
      </mark>,
    );
    cursor = Math.max(cursor, end);
  });
  if (cursor < text.length) parts.push(text.slice(cursor));
  return <>{parts.length ? parts : text}</>;
}

export default function SearchPanel({
  kb,
  hasDocuments,
  active = true,
  onOpenHit,
}: {
  kb: KnowledgeBase;
  hasDocuments: boolean;
  active?: boolean;
  onOpenHit: (hit: RetrievalHit) => void;
}) {
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<RetrievalMode>('hybrid');
  const [hits, setHits] = useState<RetrievalHit[]>([]);
  const [loading, setLoading] = useState(false);
  const [searched, setSearched] = useState(false);
  const [latency, setLatency] = useState(0);
  const [error, setError] = useState('');
  const lastAttempt = useRef<{ query: string; mode: RetrievalMode } | null>(null);

  useEffect(() => {
    setQuery('');
    setHits([]);
    setSearched(false);
    setLatency(0);
    setError('');
    lastAttempt.current = null;
  }, [kb.id]);

  const runSearch = async (event?: FormEvent, retry?: { query: string; mode: RetrievalMode }) => {
    event?.preventDefault();
    const value = (retry?.query ?? query).trim();
    const searchMode = retry?.mode ?? mode;
    if (!value || loading || !hasDocuments) return;
    lastAttempt.current = { query: value, mode: searchMode };
    setLoading(true);
    setError('');
    try {
      const result = await api<SearchResponse>('/search', {
        method: 'POST',
        json: { kb_id: kb.id, query: value, mode: searchMode, limit: 20 },
      });
      setHits(result.hits);
      setSearched(true);
      setLatency(result.latency_ms);
    } catch (err) {
      setHits([]);
      setSearched(false);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="card section search-panel">
      <div className="section-head">
        <h3>搜索知识库</h3>
        <span className="muted">支持关键词、编号、日期和语义检索，点击结果查看来源分块</span>
      </div>
      <form className="doc-toolbar search-toolbar" onSubmit={(event) => void runSearch(event)}>
        <input
          type="search"
          className="doc-search search-input"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="输入关键词、编号、日期或问题…"
          aria-label="搜索知识库内容"
          disabled={!hasDocuments || loading}
          autoFocus={active}
        />
        <div className="search-modes" role="group" aria-label="检索模式">
          {MODES.map((item) => (
            <button
              key={item.value}
              type="button"
              className={`btn sm ${mode === item.value ? 'primary' : ''}`}
              aria-pressed={mode === item.value}
              title={item.description}
              disabled={loading}
              onClick={() => setMode(item.value)}
            >
              {item.label}
            </button>
          ))}
        </div>
        <button
          type="submit"
          className="btn primary"
          disabled={!query.trim() || loading || !hasDocuments}
        >
          {loading ? '搜索中…' : '搜索'}
        </button>
      </form>

      {!hasDocuments ? (
        <EmptyState
          icon="⌕"
          title="知识库还没有文档"
          text="先到文档管理上传文档并等待解析完成，再回来搜索。"
        />
      ) : !searched && !loading && !error ? (
        <EmptyState
          icon="⌕"
          title="搜索你的资料"
          text="输入条款、型号、编号、日期或一句问题，结果会显示命中片段和来源位置。"
        />
      ) : null}

      {error && !loading ? (
        <div className="search-error" role="alert">
          <span>搜索失败：{error}</span>
          <button
            type="button"
            className="btn sm"
            disabled={loading}
            onClick={() => void runSearch(undefined, lastAttempt.current ?? undefined)}
          >
            重试
          </button>
        </div>
      ) : null}

      {searched && !loading ? (
        <div className="search-summary muted">
          {hits.length ? `找到 ${hits.length} 条相关分块` : '没有找到相关分块'}
          {hits.length ? ` · 用时 ${Math.round(latency)} ms` : ''}
        </div>
      ) : null}

      <div
        className="search-body"
        aria-busy={loading}
        style={{ opacity: loading && hits.length ? 0.55 : 1 }}
      >
        {hits.map((hit, index) => {
          const meta = hit.meta || {};
          const rowStart = typeof meta.row_start === 'number' ? meta.row_start : null;
          const rowEnd = typeof meta.row_end === 'number' ? meta.row_end : null;
          return (
            <div className="hit search-hit" key={hit.chunk_id}>
              <div className="hit-head">
                <span className="hit-rank">#{index + 1}</span>
                <button
                  type="button"
                  className="link-btn search-doc-link"
                  disabled={loading}
                  onClick={() => {
                    if (!loading) onOpenHit(hit);
                  }}
                >
                  {hit.doc_name}
                </button>
                {hit.page ? <span className="pill">第 {hit.page} 页</span> : null}
                {meta.table ? <span className="pill">{String(meta.table)}</span> : null}
                {rowStart ? (
                  <span className="pill">
                    第 {rowStart}
                    {rowEnd && rowEnd !== rowStart ? `–${rowEnd}` : ''} 行
                  </span>
                ) : null}
                {meta.heading ? <span className="faint">{String(meta.heading)}</span> : null}
                <span className="hit-score">{hit.score.toFixed(3)}</span>
              </div>
              <button
                type="button"
                className="hit-text search-hit-text"
                disabled={loading}
                onClick={() => {
                  if (!loading) onOpenHit(hit);
                }}
              >
                <Highlighted text={hit.snippet || hit.text} highlights={hit.highlights || []} />
              </button>
            </div>
          );
        })}
      </div>
    </section>
  );
}

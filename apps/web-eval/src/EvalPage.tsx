import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { api, apiDownload } from '@shared/api';
import Markdown from '@shared/Markdown';
import DocumentPanel from './DocumentPanel';
import MetricCard from './MetricCard';
import OverviewPanel from './OverviewPanel';
import RunConfig from './RunConfig';
import {
  AnswerRunCompare,
  CompareBanner,
  ComparePickerModal,
  RunCompare,
  type CompareItem,
} from './ComparePanel';
import type {
  AnswerRun,
  AnswerRunRefusal,
  AnswerRunResult,
  ChunkDetail,
  ChunkOption,
  ChunkOptionPage,
  Config,
  Dataset,
  DocumentOut,
  EvalCase,
  EvalResult,
  EvalRun,
  Health,
  KnowledgeBase,
  RetrievalMode,
} from '@shared/types';
import {
  EmptyState,
  Modal,
  Select,
  StatusPill,
  ciSub,
  fmtNum,
  fmtPct,
  fmtTime,
  useConfirm,
  useToast,
} from '@shared/ui';

type EvalTab = 'overview' | 'docs' | 'datasets' | 'retrieval' | 'answer';

const EVAL_TABS: EvalTab[] = ['overview', 'docs', 'datasets', 'retrieval', 'answer'];

const POLL_BASE_MS = 1000;
const POLL_MAX_MS = 15000;

function isRunActive(status: string): boolean {
  return status === 'pending' || status === 'running';
}

const STATUS_FILTER_OPTIONS = [
  { value: 'all', label: '全部状态' },
  { value: 'pending', label: '排队中' },
  { value: 'running', label: '运行中' },
  { value: 'done', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
];

type RunLike = EvalRun | AnswerRun;

function runDuration(start: string | null | undefined, end: string | null | undefined): string {
  if (!start || !end) return '';
  const started = new Date(start).getTime();
  const finished = new Date(end).getTime();
  if (Number.isNaN(started) || Number.isNaN(finished) || finished < started) return '';
  const seconds = Math.round((finished - started) / 100) / 10;
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return rest ? `${minutes}m ${rest}s` : `${minutes}m`;
}

function matchesRunFilter(run: RunLike, statusFilter: string, query: string): boolean {
  if (statusFilter !== 'all' && run.status !== statusFilter) return false;
  const trimmed = query.trim().toLowerCase();
  if (!trimmed) return true;
  const haystack = [
    run.id,
    run.config?.mode ?? '',
    String(run.config?.top_k ?? ''),
    ...(run.tags || []),
    run.note || '',
  ]
    .join('\n')
    .toLowerCase();
  return haystack.includes(trimmed);
}

function runListMeta(run: RunLike, kind: 'retrieval' | 'answer'): string {
  const metrics = run.metrics || {};
  const total = run.total_count || run.case_count || 0;
  if (isRunActive(run.status)) {
    return total > 0
      ? `进行中 ${Math.min(run.done_count ?? 0, total)} / ${total} 条`
      : '正在准备用例…';
  }
  const sampleCount = run.case_count || run.total_count || 0;
  const parts = [`样本 ${sampleCount} 条`];
  if (kind === 'retrieval' || kind === 'answer') {
    parts.push(
      run.config && (run.config as { rerank?: boolean }).rerank === false
        ? 'Rerank 关'
        : 'Rerank 开',
    );
  }
  if (typeof metrics.latency_p95 === 'number') {
    parts.push(`P95 ${Math.round(metrics.latency_p95)} ms`);
  }
  const duration = runDuration(run.created_at, run.finished_at);
  if (duration) parts.push(`耗时 ${duration}`);
  return parts.join(' · ');
}

function useRunPolling<T extends { id: string; status: string }>(
  run: T | null,
  pathPrefix: string,
  onUpdate: (run: T) => void,
  onFailureStreak: (message: string) => void,
) {
  const runId = run?.id ?? null;
  const active = !!run && isRunActive(run.status);
  const [failures, setFailures] = useState(0);
  const [error, setError] = useState('');
  const [retryToken, setRetryToken] = useState(0);
  const streakRef = useRef({ runId: '', count: 0 });
  const updateRef = useRef(onUpdate);
  updateRef.current = onUpdate;
  const failureRef = useRef(onFailureStreak);
  failureRef.current = onFailureStreak;
  const pathRef = useRef(pathPrefix);
  pathRef.current = pathPrefix;
  const immediateRef = useRef(false);

  useEffect(() => {
    if (streakRef.current.runId !== (runId ?? '')) {
      streakRef.current = { runId: runId ?? '', count: 0 };
      setFailures(0);
      setError('');
    }
  }, [runId]);

  useEffect(() => {
    if (!runId || !active) return;
    let disposed = false;
    let timer: number | undefined;

    const schedule = (delay: number) => {
      timer = window.setTimeout(() => void poll(), delay);
    };

    const poll = async () => {
      try {
        const next = await api<T>(`${pathRef.current}/${runId}`);
        if (disposed) return;
        streakRef.current.count = 0;
        setFailures(0);
        setError('');
        updateRef.current(next);
        if (isRunActive(next.status)) schedule(POLL_BASE_MS);
      } catch (err) {
        if (disposed) return;
        const count = streakRef.current.count + 1;
        streakRef.current.count = count;
        const message = err instanceof Error ? err.message : String(err);
        setFailures(count);
        setError(message);
        // Only notify once per outage; later failures stay in the inline banner.
        if (count === 1) failureRef.current(message);
        schedule(Math.min(POLL_BASE_MS * 2 ** Math.min(count, 4), POLL_MAX_MS));
      }
    };

    const delay = immediateRef.current ? 0 : POLL_BASE_MS;
    immediateRef.current = false;
    schedule(delay);
    return () => {
      disposed = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [runId, active, retryToken]);

  const retryNow = useCallback(() => {
    immediateRef.current = true;
    setRetryToken((value) => value + 1);
  }, []);

  return {
    failures,
    error: active ? error : '',
    retryNow,
  };
}

function RunProgress({
  run,
  activity,
  onCancel,
  cancelling,
  pollError,
  pollFailures,
  onRetry,
}: {
  run: EvalRun | AnswerRun;
  activity: string;
  onCancel: () => void;
  cancelling: boolean;
  pollError: string;
  pollFailures: number;
  onRetry: () => void;
}) {
  const total = run.total_count || run.case_count || 0;
  const done = total > 0 ? Math.min(run.done_count ?? 0, total) : (run.done_count ?? 0);
  const ratio = total > 0 ? Math.min(1, Math.max(0, run.progress || done / total)) : 0;
  const pct = Math.round(ratio * 100);
  return (
    <div className="card section">
      <div className="run-card-head">
        <div className="row">
          <StatusPill status={run.status} />
          <span className="muted">{run.status === 'pending' ? '排队中…' : activity}</span>
        </div>
        <button type="button" className="btn sm" disabled={cancelling} onClick={onCancel}>
          {cancelling ? '取消中…' : '取消评测'}
        </button>
      </div>
      <div
        className="run-progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
      >
        <div className="run-progress-bar" style={{ width: `${pct}%` }} />
      </div>
      <div className="run-progress-meta muted">
        {total > 0 ? `已完成 ${done} / ${total} 条（${pct}%）` : '正在准备用例…'}
      </div>
      {pollError ? (
        <div className="notice run-poll-error">
          <span>
            进度同步失败（连续 {pollFailures} 次），正在自动重试：{pollError}
          </span>
          <button type="button" className="link-btn" onClick={onRetry}>
            立即重试
          </button>
        </div>
      ) : null}
    </div>
  );
}

type HashState = { tab?: EvalTab; kb?: string; ds?: string; run?: string };

function readHash(): HashState {
  if (typeof window === 'undefined') return {};
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''));
  const rawTab = params.get('tab') ?? undefined;
  return {
    tab: rawTab && (EVAL_TABS as string[]).includes(rawTab) ? (rawTab as EvalTab) : undefined,
    kb: params.get('kb') ?? undefined,
    ds: params.get('ds') ?? undefined,
    run: params.get('run') ?? undefined,
  };
}

function writeHash(state: HashState): void {
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams();
  if (state.tab) params.set('tab', state.tab);
  if (state.kb) params.set('kb', state.kb);
  if (state.ds) params.set('ds', state.ds);
  if (state.run) params.set('run', state.run);
  const next = `#${params.toString()}`;
  if (window.location.hash !== next) {
    window.history.replaceState(null, '', next);
  }
}

function ProjectFormModal({
  onClose,
  onSaved,
}: {
  onClose: () => void;
  onSaved: (kb: KnowledgeBase) => void;
}) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast('请输入评测项目名称', 'warn');
      return;
    }
    setSaving(true);
    try {
      const saved = await api<KnowledgeBase>('/knowledge-bases', {
        method: 'POST',
        json: { name: trimmed, description: description.trim() },
      });
      onSaved(saved);
      onClose();
      toast('评测项目已创建', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="新建评测项目"
      onClose={onClose}
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '创建中…' : '创建'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="project-name">名称</label>
        <input
          id="project-name"
          type="text"
          placeholder="例如：设备手册评测"
          maxLength={80}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save();
          }}
          autoFocus
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="project-desc">描述（可选）</label>
        <input
          id="project-desc"
          type="text"
          placeholder="这个评测项目用来评估哪些文档"
          maxLength={500}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        每个评测项目对应一个知识库；创建后直接在项目内上传文档，解析完成会自动根据分块生成评测集。
      </p>
    </Modal>
  );
}

function DatasetFormModal({
  kb,
  onClose,
  onSaved,
}: {
  kb: KnowledgeBase;
  onClose: () => void;
  onSaved: (dataset: Dataset) => void;
}) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast('请输入评测集名称', 'warn');
      return;
    }
    setSaving(true);
    try {
      const dataset = await api<Dataset>('/eval/datasets', {
        method: 'POST',
        json: { name: trimmed, kb_id: kb.id, description: description.trim() },
      });
      onSaved(dataset);
      onClose();
      toast('评测集已创建', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="新建手工评测集"
      onClose={onClose}
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '创建中…' : '创建'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="ds-name">名称</label>
        <input
          id="ds-name"
          type="text"
          placeholder="例如：设备手册 · 运维问答集"
          maxLength={80}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save();
          }}
          autoFocus
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="ds-desc">描述（可选）</label>
        <input
          id="ds-desc"
          type="text"
          placeholder="这批问题来自哪里"
          maxLength={500}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        关联项目：{kb.name}
      </p>
    </Modal>
  );
}

function CaseFormModal({
  dataset,
  initial,
  onClose,
  onSaved,
}: {
  dataset: Dataset;
  initial?: EvalCase | null;
  onClose: () => void;
  onSaved: (saved: EvalCase) => void;
}) {
  const toast = useToast();
  const editing = !!initial;
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [docsLoading, setDocsLoading] = useState(true);
  const [chunks, setChunks] = useState<ChunkOption[]>([]);
  const [chunkTotal, setChunkTotal] = useState(0);
  const [chunksLoading, setChunksLoading] = useState(true);
  const [chunkQuery, setChunkQuery] = useState('');
  const [chunkDetails, setChunkDetails] = useState<Record<string, ChunkOption>>({});
  const [question, setQuestion] = useState(initial?.question ?? '');
  const [expectNoAnswer, setExpectNoAnswer] = useState(initial?.expect_no_answer ?? false);
  const [keywords, setKeywords] = useState((initial?.keywords ?? []).join(', '));
  const [selectedChunkIds, setSelectedChunkIds] = useState<string[]>(
    initial?.reference_chunk_ids ?? [],
  );
  const [expectedAnswer, setExpectedAnswer] = useState(initial?.expected_answer ?? '');
  const [referenceDocs, setReferenceDocs] = useState<string[]>(
    initial?.reference_doc_ids ?? [],
  );
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api<DocumentOut[]>(`/knowledge-bases/${dataset.kb_id}/documents`)
      .then((items) => {
        if (!cancelled) setDocs(items.filter((doc) => doc.status === 'ready'));
      })
      .catch(() => {
        // the checkbox list simply stays empty
      })
      .finally(() => {
        if (!cancelled) setDocsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [dataset.kb_id]);

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(
      () => {
        setChunksLoading(true);
        const params = new URLSearchParams({ limit: '200' });
        const query = chunkQuery.trim();
        if (query) params.set('q', query);
        api<ChunkOptionPage>(`/knowledge-bases/${dataset.kb_id}/chunks?${params.toString()}`)
          .then((page) => {
            if (cancelled) return;
            setChunks(page.items);
            setChunkTotal(page.total);
          })
          .catch(() => {
            if (!cancelled) {
              setChunks([]);
              setChunkTotal(0);
            }
          })
          .finally(() => {
            if (!cancelled) setChunksLoading(false);
          });
      },
      chunkQuery.trim() ? 250 : 0,
    );
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [dataset.kb_id, chunkQuery]);

  useEffect(() => {
    const ids = initial?.reference_chunk_ids ?? [];
    if (!ids.length) return;
    let cancelled = false;
    Promise.all(
      ids.map((id) =>
        api<ChunkDetail>(`/chunks/${id}`)
          .then(
            (detail): ChunkOption => ({
              id: detail.id,
              doc_id: detail.doc_id,
              doc_name: detail.doc_name,
              ordinal: detail.ordinal,
              text: detail.text,
              page: detail.page,
              tokens: detail.tokens,
            }),
          )
          .catch(() => null),
      ),
    ).then((items) => {
      if (cancelled) return;
      const map: Record<string, ChunkOption> = {};
      for (const item of items) {
        if (item) map[item.id] = item;
      }
      setChunkDetails(map);
    });
    return () => {
      cancelled = true;
    };
  }, [initial]);

  const chunkMap = useMemo(() => {
    const map: Record<string, ChunkOption> = { ...chunkDetails };
    for (const item of chunks) map[item.id] = item;
    return map;
  }, [chunks, chunkDetails]);

  const toggleDoc = (docId: string) => {
    setReferenceDocs((current) =>
      current.includes(docId) ? current.filter((item) => item !== docId) : [...current, docId],
    );
  };

  const toggleChunk = (chunkId: string) => {
    setSelectedChunkIds((current) =>
      current.includes(chunkId)
        ? current.filter((item) => item !== chunkId)
        : [...current, chunkId],
    );
  };

  const save = async () => {
    const trimmedQuestion = question.trim();
    const keywordList = keywords
      .split(/[,，;；]/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!trimmedQuestion) {
      toast('请输入问题', 'warn');
      return;
    }
    if (!expectNoAnswer && !keywordList.length && !referenceDocs.length && !selectedChunkIds.length) {
      toast('请至少填写关键词、参考分块或选择参考文档', 'warn');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        question: trimmedQuestion,
        keywords: keywordList,
        reference_doc_ids: referenceDocs,
        reference_chunk_ids: selectedChunkIds,
        expect_no_answer: expectNoAnswer,
        expected_answer: expectedAnswer.trim(),
      };
      const saved = await api<EvalCase>(
        editing ? `/eval/cases/${initial!.id}` : `/eval/datasets/${dataset.id}/cases`,
        {
          method: editing ? 'PATCH' : 'POST',
          json: payload,
        },
      );
      onSaved(saved);
      onClose();
      toast(editing ? '用例已更新' : '用例已添加', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={editing ? '编辑评测用例' : '添加评测用例'}
      onClose={onClose}
      width={660}
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="case-q">问题</label>
        <textarea
          id="case-q"
          placeholder="例如：E-201 设备的最大工作压力是多少？"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          autoFocus
        />
      </div>
      <label className="check-inline" style={{ marginBottom: 12 }}>
        <input
          type="checkbox"
          checked={expectNoAnswer}
          onChange={(event) => setExpectNoAnswer(event.target.checked)}
        />
        <span>无答案（知识库中不存在，应返回 0 条）</span>
      </label>
      <div className="field">
        <label htmlFor="case-kw">关键词（可选，用逗号分隔）</label>
        <input
          id="case-kw"
          type="text"
          placeholder="0.8MPa, 工作压力"
          value={keywords}
          onChange={(event) => setKeywords(event.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="case-answer">标准答案（可选，用于答案评测）</label>
        <input
          id="case-answer"
          type="text"
          placeholder="例如：8.62亿元，同比增长20.6%"
          maxLength={2000}
          value={expectedAnswer}
          onChange={(event) => setExpectedAnswer(event.target.value)}
        />
      </div>
      <div className="field">
        <label>参考文档（可选，可多选）</label>
        {docsLoading ? (
          <p className="faint" style={{ fontSize: 12.5 }}>
            加载文档…
          </p>
        ) : docs.length ? (
          <div className="check-list">
            {docs.map((doc) => (
              <label key={doc.id}>
                <input
                  type="checkbox"
                  checked={referenceDocs.includes(doc.id)}
                  onChange={() => toggleDoc(doc.id)}
                />
                <span>{doc.name}</span>
              </label>
            ))}
          </div>
        ) : (
          <p className="faint" style={{ fontSize: 12.5 }}>
            该知识库还没有已就绪的文档
          </p>
        )}
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <label htmlFor="case-chunk-search">参考分块（可选，直接勾选）</label>
          <span className="faint" style={{ fontSize: 12 }}>
            已选 {selectedChunkIds.length} 个
          </span>
        </div>
        {selectedChunkIds.length ? (
          <div className="selected-chunks">
            {selectedChunkIds.map((id) => {
              const info = chunkMap[id];
              return (
                <span className="selected-chunk-chip" key={id} title={info?.text ?? id}>
                  <span>{info ? `${info.doc_name} · #${info.ordinal + 1}` : id}</span>
                  <button
                    type="button"
                    aria-label="移除分块"
                    onClick={() => toggleChunk(id)}
                  >
                    ×
                  </button>
                </span>
              );
            })}
          </div>
        ) : null}
        <input
          id="case-chunk-search"
          type="search"
          value={chunkQuery}
          onChange={(event) => setChunkQuery(event.target.value)}
          placeholder="搜索分块内容或文档名"
        />
        {chunksLoading ? (
          <p className="faint" style={{ fontSize: 12.5 }}>
            加载分块…
          </p>
        ) : chunks.length ? (
          <div className="check-list chunk-picker">
            {chunks.map((item) => (
              <label key={item.id} className="chunk-option">
                <input
                  type="checkbox"
                  checked={selectedChunkIds.includes(item.id)}
                  onChange={() => toggleChunk(item.id)}
                />
                <span className="chunk-option-copy">
                  <span className="chunk-option-meta">
                    {item.doc_name} · #{item.ordinal + 1}
                    {item.page ? ` · 第 ${item.page} 页` : ''} · {item.tokens || item.text.length} tokens
                  </span>
                  <span className="chunk-option-text">
                    {item.text.length > 160 ? `${item.text.slice(0, 160)}…` : item.text}
                  </span>
                </span>
              </label>
            ))}
          </div>
        ) : (
          <p className="faint" style={{ fontSize: 12.5 }}>
            {chunkQuery.trim() ? '没有匹配的分块' : '该知识库还没有可用分块'}
          </p>
        )}
        {chunkTotal > chunks.length ? (
          <p className="faint" style={{ fontSize: 11.5 }}>
            仅显示前 {chunks.length} / {chunkTotal} 个分块，可输入关键词缩小范围。
          </p>
        ) : null}
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        普通用例至少填写关键词 / 参考分块 / 参考文档之一；勾选「无答案」时不需要标注。
      </p>
    </Modal>
  );
}

async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // fall through to the selection-based fallback (non-secure contexts / denied permission)
    }
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '-1000px';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  area.setSelectionRange(0, text.length);
  const ok = document.execCommand('copy');
  document.body.removeChild(area);
  if (!ok) throw new Error('复制失败');
}

function CopyButton({
  text,
  label = '复制',
  title,
  successMessage = '已复制',
  disabled,
}: {
  text: string;
  label?: string;
  title?: string;
  successMessage?: string;
  disabled?: boolean;
}) {
  const toast = useToast();
  const copy = async () => {
    try {
      await copyText(text);
      toast(successMessage, 'ok');
    } catch {
      toast('复制失败，请手动选择文本复制', 'err');
    }
  };
  return (
    <button
      type="button"
      className="link-btn case-copy"
      title={title ?? label}
      disabled={disabled}
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        void copy();
      }}
    >
      {label}
    </button>
  );
}

function formatRetrievalResult(item: EvalResult): string {
  const metrics = item.metrics || {};
  const hit = (metrics.hit ?? 0) >= 1;
  const lines = [
    `问题：${item.question}`,
    `Hit ${hit ? 1 : 0} · Recall ${fmtPct(metrics.recall)} · MRR ${fmtNum(metrics.mrr, 2)} · nDCG ${fmtNum(metrics.ndcg, 2)} · ${Math.round(item.latency_ms)} ms`,
  ];
  const hits = item.hits || [];
  if (hits.length) {
    lines.push('检索结果：');
    hits.forEach((hitItem, index) => {
      const meta = [
        `#${index + 1}`,
        hitItem.doc_name,
        hitItem.page ? `第 ${hitItem.page} 页` : '',
        `chunk ${hitItem.ordinal}`,
        `score ${Number(hitItem.score).toFixed(4)}`,
        hitItem.relevant ? '相关' : '不相关',
      ]
        .filter(Boolean)
        .join(' · ');
      lines.push(meta);
      if (hitItem.preview) lines.push(hitItem.preview);
    });
  } else {
    lines.push('检索结果：无');
  }
  return lines.join('\n');
}

function formatAnswerResult(item: AnswerRunResult): string {
  const correct = Number(item.correct) >= 1;
  const faithful = Number(item.faithful) >= 1;
  const cited = Number(item.cited) >= 1;
  const lines = [
    `问题：${item.question}`,
    `判定：${correct ? '正确' : '不正确'} · 忠实 ${faithful ? 1 : 0} · 引用 ${cited ? 1 : 0}${item.refused ? ' · 拒答' : ''} · ${Math.round(item.latency_ms ?? 0)} ms`,
    ...(typeof item.correct_no_rerank === 'number'
      ? [
          `无 Rerank：${Number(item.correct_no_rerank) >= 1 ? '正确' : '不正确'}${item.reason_no_rerank ? `（${item.reason_no_rerank}）` : ''}`,
        ]
      : []),
    `标准答案：${item.expected || '（未提供）'}`,
    `模型回答：\n${item.answer || '（空）'}`,
    `引用：${item.citations?.length ? item.citations.map((value) => `[${value}]`).join(' ') : '—'}`,
    `评审：${item.reason || '—'}`,
  ];
  return lines.join('\n');
}

function formatRefusalResult(item: AnswerRunRefusal): string {
  const ok = Number(item.refusal_correct) >= 1;
  const lines = [
    `问题：${item.question}`,
    `判定：${ok ? '拒答正确' : '未拒答'} · ${item.refused ? '已拒答' : '误答'} · ${Math.round(item.latency_ms ?? 0)} ms`,
    `模型回答：\n${item.answer || '（空）'}`,
  ];
  return lines.join('\n');
}

function CaseResult({
  item,
  open,
  onToggle,
}: {
  item: EvalResult;
  open: boolean;
  onToggle: (open: boolean) => void;
}) {
  const metrics = item.metrics || {};
  const hit = (metrics.hit ?? 0) >= 1;
  const hits = item.hits || [];
  return (
    <details
      className="case-result"
      open={open}
      onToggle={(event) => onToggle(event.currentTarget.open)}
    >
      <summary>
        <span className="case-q">{item.question}</span>
        <span className="case-metrics">
          <span className={`mini-metric ${hit ? 'good' : 'bad'}`}>Hit {hit ? '1' : '0'}</span>
          <span className="mini-metric">R {fmtPct(metrics.recall)}</span>
          <span className="mini-metric">MRR {fmtNum(metrics.mrr, 2)}</span>
          <span className="mini-metric">nDCG {fmtNum(metrics.ndcg, 2)}</span>
          <span className="mini-metric">{Math.round(item.latency_ms)} ms</span>
        </span>
        <CopyButton
          text={formatRetrievalResult(item)}
          title="复制该条检索结果"
          successMessage="已复制该条检索结果"
        />
      </summary>
      <div className="case-hits">
        {hits.length ? (
          hits.map((hitItem, index) => (
            <div
              key={`${hitItem.chunk_id}-${index}`}
              className={`case-hit ${hitItem.relevant ? 'relevant' : ''}`}
            >
              <div className="meta">
                <span>#{index + 1}</span>
                <span>{hitItem.doc_name}</span>
                {hitItem.page ? <span>第 {hitItem.page} 页</span> : null}
                <span>chunk {hitItem.ordinal}</span>
                {hitItem.tokens ? <span>{hitItem.tokens} tokens</span> : null}
                <span>score {Number(hitItem.score).toFixed(4)}</span>
                <span>{hitItem.relevant ? '相关' : '不相关'}</span>
              </div>
              <div>{hitItem.preview}</div>
            </div>
          ))
        ) : (
          <p className="faint">没有检索结果</p>
        )}
      </div>
    </details>
  );
}

function RunMetaDisplay({ run }: { run: RunLike }) {
  const tags = run.tags || [];
  const note = run.note || '';
  if (!tags.length && !note) return null;
  return (
    <span className="run-meta-display">
      {tags.map((tag) => (
        <span key={tag} className="pill">
          {tag}
        </span>
      ))}
      {note ? (
        <span className="run-note-display" title={note}>
          备注：{note}
        </span>
      ) : null}
    </span>
  );
}

function RunMetaModal({
  kind,
  run,
  onClose,
  onSaved,
}: {
  kind: 'retrieval' | 'answer';
  run: RunLike;
  onClose: () => void;
  onSaved: (updated: EvalRun | AnswerRun) => void;
}) {
  const toast = useToast();
  const [tags, setTags] = useState((run.tags || []).join(', '));
  const [note, setNote] = useState(run.note || '');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const tagList = tags
      .split(/[,，;；\n]/)
      .map((item) => item.trim())
      .filter(Boolean);
    setSaving(true);
    try {
      const updated = await api<EvalRun | AnswerRun>(
        kind === 'retrieval' ? `/eval/runs/${run.id}` : `/eval/answer-runs/${run.id}`,
        { method: 'PATCH', json: { tags: tagList, note: note.trim() } },
      );
      onSaved(updated);
      onClose();
      toast('评测记录已更新', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="编辑标签与备注"
      onClose={onClose}
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={saving}
            onClick={() => void save()}
          >
            {saving ? '保存中…' : '保存'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="run-tags">标签（可选，用逗号分隔）</label>
        <input
          id="run-tags"
          type="text"
          placeholder="例如：baseline, 回归, 线上"
          value={tags}
          onChange={(event) => setTags(event.target.value)}
          autoFocus
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="run-note">备注（可选）</label>
        <textarea
          id="run-note"
          placeholder="记录这次运行的参数调整、数据变化或结论"
          maxLength={2000}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
      </div>
    </Modal>
  );
}

type ExportFormat = 'md' | 'json' | 'csv';

function ExportMenu({
  endpoints,
}: {
  endpoints: { label: string; path: string; filename: string }[];
}) {
  const toast = useToast();
  const [format, setFormat] = useState<ExportFormat>('md');
  const [busy, setBusy] = useState('');

  const download = async (endpoint: { label: string; path: string; filename: string }) => {
    setBusy(endpoint.label);
    try {
      const separator = endpoint.path.includes('?') ? '&' : '?';
      const { blob, filename } = await apiDownload(
        `${endpoint.path}${separator}format=${format}`,
      );
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      const name = filename || `${endpoint.filename}.${format}`;
      anchor.href = url;
      anchor.download = name;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`已导出 ${name}`, 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setBusy('');
    }
  };

  return (
    <div className="export-menu">
      <Select
        value={format}
        onChange={(value) => setFormat(value as ExportFormat)}
        options={[
          { value: 'md', label: 'Markdown' },
          { value: 'json', label: 'JSON' },
          { value: 'csv', label: 'CSV' },
        ]}
        title="导出格式"
      />
      {endpoints.map((endpoint) => (
        <button
          key={endpoint.label}
          type="button"
          className="btn sm"
          disabled={!!busy}
          onClick={() => void download(endpoint)}
        >
          {busy === endpoint.label ? '导出中…' : endpoint.label}
        </button>
      ))}
    </div>
  );
}

function RunDetail({
  run,
  pollError,
  pollFailures,
  onRetry,
  onCancel,
  cancelling,
  onDelete,
  deleting,
  onEditMeta,
}: {
  run: EvalRun | null;
  pollError: string;
  pollFailures: number;
  onRetry: () => void;
  onCancel: () => void;
  cancelling: boolean;
  onDelete: () => void;
  deleting: boolean;
  onEditMeta: () => void;
}) {
  const [onlyMiss, setOnlyMiss] = useState(false);
  const [openCases, setOpenCases] = useState<Set<string>>(() => new Set());
  const runId = run?.id ?? null;

  useEffect(() => {
    setOnlyMiss(false);
    setOpenCases(new Set());
  }, [runId]);

  const toggleCase = (key: string, open: boolean) => {
    setOpenCases((current) => {
      if (open === current.has(key)) return current;
      const next = new Set(current);
      if (open) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  if (!run) {
    return (
      <div className="card section">
        <p className="faint" style={{ fontSize: 12.5 }}>
          运行一次评测，或在左侧选择历史记录查看详情。
        </p>
      </div>
    );
  }
  if (isRunActive(run.status)) {
    return (
      <RunProgress
        run={run}
        activity={`正在对 ${run.total_count || run.case_count || '…'} 条用例执行检索`}
        onCancel={onCancel}
        cancelling={cancelling}
        pollError={pollError}
        pollFailures={pollFailures}
        onRetry={onRetry}
      />
    );
  }
  if (run.status === 'cancelled') {
    return (
      <div className="card section">
        <div className="run-card-head">
          <div className="row">
            <StatusPill status="cancelled" />
            <span className="muted">评测已取消</span>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/runs/${run.id}/export`,
                  filename: `retrieval-eval-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="btn sm" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="btn sm" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <p className="faint" style={{ marginTop: 8, fontSize: 12.5 }}>
          已处理 {run.done_count ?? 0} / {run.total_count || run.case_count || 0} 条用例，未生成完整指标。
        </p>
      </div>
    );
  }
  if (run.status === 'failed') {
    return (
      <div className="card section">
        <div className="run-card-head">
          <div className="row">
            <StatusPill status="failed" />
            <span className="muted">评测失败</span>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/runs/${run.id}/export`,
                  filename: `retrieval-eval-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="btn sm" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="btn sm" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <p className="err-text" style={{ marginTop: 8, fontSize: 12.5 }}>
          {run.error || '未知错误'}
        </p>
      </div>
    );
  }

  const metrics = run.metrics || {};
  const k = Number(metrics.k) || Number(run.config?.top_k) || 5;
  const results = run.results || [];
  const labels: string[] = [];
  if (metrics.chunk_labeled) labels.push(`分块级 ${metrics.chunk_labeled}`);
  if (metrics.doc_labeled) labels.push(`文档级 ${metrics.doc_labeled}`);
  if (metrics.keyword_labeled) labels.push(`关键词 ${metrics.keyword_labeled}`);
  const labelNote = labels.length ? ` · 标注：${labels.join(' / ')}` : '';
  const labelWarning =
    !metrics.chunk_labeled && metrics.doc_labeled ? (
      <div className="notice">
        当前用例只有文档级标注：同一文档里的所有分块都会被算作相关，指标偏乐观。建议补充「参考分块」或「关键词」。
      </div>
    ) : null;
  const staleNotice =
    Number(metrics.stale_chunk_refs) > 0 ? (
      <div className="notice">
        有 {metrics.stale_chunk_refs} 个参考分块已失效（重新解析文档会更换分块 ID）。请重新解析该文档以重建自动评测集，或重新标注用例。
      </div>
    ) : null;
  const missCount = results.filter((item) => (item.metrics?.hit ?? 0) < 1).length;
  const visibleResults = onlyMiss
    ? results.filter((item) => (item.metrics?.hit ?? 0) < 1)
    : results;
  const resultKey = (item: EvalResult, index: number) => item.case_id || `result-${index}`;
  const visibleKeys = visibleResults.map((item, index) => resultKey(item, index));

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <h3>评测结果</h3>
          <div className="row" style={{ gap: 10, flexWrap: 'wrap' }}>
            <span className="muted">
              {run.config?.mode ?? 'hybrid'} · Top {k} · {metrics.cases ?? 0} 条有效用例{labelNote}
            </span>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/runs/${run.id}/export`,
                  filename: `retrieval-eval-${run.id.slice(0, 8)}`,
                },
                {
                  label: '导出逐条',
                  path: `/eval/runs/${run.id}/export?scope=results`,
                  filename: `retrieval-results-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="link-btn" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="link-btn danger" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <div className="metric-grid">
          <MetricCard
            label={`Hit@${k}`}
            value={fmtPct(metrics.hit_rate)}
            sub={ciSub(metrics.hit_rate_ci95, '至少命中一个相关分块')}
          />
          <MetricCard
            label={`Recall@${k}`}
            value={fmtPct(metrics.recall)}
            sub={ciSub(metrics.recall_ci95, '相关文档/分块/关键词被召回比例')}
          />
          <MetricCard
            label="MRR"
            value={fmtNum(metrics.mrr)}
            sub={ciSub(metrics.mrr_ci95, '首个相关结果的平均排名')}
          />
          <MetricCard
            label={`nDCG@${k}`}
            value={fmtNum(metrics.ndcg)}
            sub={ciSub(metrics.ndcg_ci95, '排序质量')}
          />
          <MetricCard
            label="P95 延迟"
            value={`${Math.round(metrics.latency_p95 ?? 0)} ms`}
            sub={`P50 ${Math.round(metrics.latency_p50 ?? 0)} ms`}
          />
          {typeof metrics['recall@1'] === 'number' ? (
            <MetricCard label="Recall@1" value={fmtPct(metrics['recall@1'])} sub="Top1 覆盖率" />
          ) : null}
          {typeof metrics['recall@10'] === 'number' ? (
            <MetricCard label="Recall@10" value={fmtPct(metrics['recall@10'])} sub="Top10 覆盖率" />
          ) : null}
          {typeof metrics.candidate_hit_rate === 'number' ? (
            <MetricCard
              label="候选召回"
              value={fmtPct(metrics.candidate_hit_rate)}
              sub="rerank 前是否召回"
            />
          ) : null}
          {typeof metrics.rerank_lift === 'number' ? (
            <MetricCard
              label="Rerank 增益"
              value={`${metrics.rerank_lift >= 0 ? '+' : ''}${metrics.rerank_lift.toFixed(3)}`}
              sub="MRR 相对无 rerank"
            />
          ) : null}
          {typeof metrics.no_answer_accuracy === 'number' ? (
            <MetricCard
              label="拒答准确率"
              value={fmtPct(metrics.no_answer_accuracy)}
              sub={`${metrics.no_answer_cases ?? 0} 条无答案用例`}
            />
          ) : null}
        </div>
        {labelWarning}
        {staleNotice}
      </div>

      <div className="card section">
        <div className="section-head">
          <h3>逐条结果</h3>
          <span className="muted">点击用例展开检索到的分块</span>
        </div>
        {results.length ? (
          <div className="result-toolbar">
            <label className="check-inline">
              <input
                type="checkbox"
                checked={onlyMiss}
                onChange={(event) => setOnlyMiss(event.target.checked)}
              />
              <span>只看未命中（{missCount}）</span>
            </label>
            <span className="faint result-count">
              {visibleResults.length === results.length
                ? `${results.length} 条`
                : `${visibleResults.length} / ${results.length} 条`}
            </span>
            <span className="result-toolbar-actions">
              <button
                type="button"
                className="link-btn"
                disabled={!visibleResults.length}
                onClick={() => setOpenCases(new Set(visibleKeys))}
              >
                展开全部
              </button>
              <button
                type="button"
                className="link-btn"
                disabled={!openCases.size}
                onClick={() => setOpenCases(new Set())}
              >
                折叠全部
              </button>
              <CopyButton
                text={visibleResults.map(formatRetrievalResult).join('\n\n')}
                label="复制全部"
                title="复制当前筛选下的全部检索结果"
                successMessage="已复制全部检索结果"
                disabled={!visibleResults.length}
              />
            </span>
          </div>
        ) : null}
        <div className="search-body" style={{ marginTop: 0, gap: 8 }}>
          {results.length ? (
            visibleResults.length ? (
              visibleResults.map((item, index) => {
                const key = resultKey(item, index);
                return (
                  <CaseResult
                    key={key}
                    item={item}
                    open={openCases.has(key)}
                    onToggle={(open) => toggleCase(key, open)}
                  />
                );
              })
            ) : (
              <p className="faint">当前筛选没有匹配的结果</p>
            )
          ) : (
            <p className="faint">没有结果</p>
          )}
        </div>
      </div>
    </>
  );
}

function AnswerRunDetail({
  run,
  pollError,
  pollFailures,
  onRetry,
  onCancel,
  cancelling,
  onDelete,
  deleting,
  onEditMeta,
}: {
  run: AnswerRun | null;
  pollError: string;
  pollFailures: number;
  onRetry: () => void;
  onCancel: () => void;
  cancelling: boolean;
  onDelete: () => void;
  deleting: boolean;
  onEditMeta: () => void;
}) {
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [openCases, setOpenCases] = useState<Set<string>>(() => new Set());
  const runId = run?.id ?? null;

  useEffect(() => {
    setOnlyIssues(false);
    setOpenCases(new Set());
  }, [runId]);

  const toggleCase = (key: string, open: boolean) => {
    setOpenCases((current) => {
      if (open === current.has(key)) return current;
      const next = new Set(current);
      if (open) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  if (!run) {
    return (
      <div className="card section">
        <p className="faint" style={{ fontSize: 12.5 }}>
          运行一次答案评测，或在左侧选择历史记录查看详情。
        </p>
      </div>
    );
  }
  if (isRunActive(run.status)) {
    const total = run.total_count || run.case_count || run.config?.limit || '…';
    return (
      <RunProgress
        run={run}
        activity={`正在对 ${total} 条用例执行回答与 LLM 评审`}
        onCancel={onCancel}
        cancelling={cancelling}
        pollError={pollError}
        pollFailures={pollFailures}
        onRetry={onRetry}
      />
    );
  }
  if (run.status === 'cancelled') {
    return (
      <div className="card section">
        <div className="run-card-head">
          <div className="row">
            <StatusPill status="cancelled" />
            <span className="muted">答案评测已取消</span>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/answer-runs/${run.id}/export`,
                  filename: `answer-eval-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="btn sm" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="btn sm" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <p className="faint" style={{ marginTop: 8, fontSize: 12.5 }}>
          已处理 {run.done_count ?? 0} / {run.total_count || run.config?.limit || 0} 条用例，未生成完整指标。
        </p>
      </div>
    );
  }
  if (run.status === 'failed') {
    return (
      <div className="card section">
        <div className="run-card-head">
          <div className="row">
            <StatusPill status="failed" />
            <span className="muted">答案评测失败</span>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/answer-runs/${run.id}/export`,
                  filename: `answer-eval-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="btn sm" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="btn sm" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <p className="err-text" style={{ marginTop: 8, fontSize: 12.5 }}>
          {run.error || '未知错误'}
        </p>
      </div>
    );
  }

  const metrics = run.metrics || {};
  const answerableCount = Number(metrics.answerable_cases ?? 0);
  const noAnswerCount = Number(metrics.no_answer_cases ?? 0);
  const results = (run.results || []) as AnswerRunResult[];
  const refusals = (run.refusals || []) as AnswerRunRefusal[];
  const rerankOn = run.config?.rerank !== false;
  const scope = `${run.config?.mode ?? 'hybrid'} · Top ${run.config?.top_k ?? 5} · ${
    rerankOn ? 'Rerank 开' : 'Rerank 关'
  } · ${metrics.cases ?? 0} 条用例${run.config?.limit ? `（前 ${run.config.limit} 条）` : ''}`;
  const answerItems = results.map((item, index) => ({
    item,
    key: item.case_id || `answer-${index}`,
  }));
  const refusalItems = refusals.map((item, index) => ({
    item,
    key: item.case_id || `refusal-${index}`,
  }));
  const answerHasIssue = (item: AnswerRunResult) =>
    Number(item.correct) < 1 ||
    Number(item.faithful) < 1 ||
    Number(item.cited) < 1 ||
    !!item.refused;
  const refusalHasIssue = (item: AnswerRunRefusal) => Number(item.refusal_correct) < 1;
  const issueCount =
    results.filter(answerHasIssue).length + refusals.filter(refusalHasIssue).length;
  const visibleAnswerItems = onlyIssues
    ? answerItems.filter(({ item }) => answerHasIssue(item))
    : answerItems;
  const visibleRefusalItems = onlyIssues
    ? refusalItems.filter(({ item }) => refusalHasIssue(item))
    : refusalItems;
  const visibleKeys = [...visibleAnswerItems, ...visibleRefusalItems].map(({ key }) => key);
  const totalResultCount = results.length + refusals.length;
  const visibleResultCount = visibleAnswerItems.length + visibleRefusalItems.length;

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <h3>答案评测结果</h3>
          <div className="row" style={{ gap: 10, flexWrap: 'wrap' }}>
            <span className="muted">{scope}</span>
            <ExportMenu
              endpoints={[
                {
                  label: '导出报告',
                  path: `/eval/answer-runs/${run.id}/export`,
                  filename: `answer-eval-${run.id.slice(0, 8)}`,
                },
                {
                  label: '导出逐条',
                  path: `/eval/answer-runs/${run.id}/export?scope=results`,
                  filename: `answer-results-${run.id.slice(0, 8)}`,
                },
              ]}
            />
            <button type="button" className="link-btn" onClick={onEditMeta}>
              标签/备注
            </button>
            <button type="button" className="link-btn danger" disabled={deleting} onClick={onDelete}>
              {deleting ? '删除中…' : '删除记录'}
            </button>
          </div>
        </div>
        <RunMetaDisplay run={run} />
        <div className="metric-grid">
          <MetricCard
            label="答案正确率"
            value={answerableCount > 0 ? fmtPct(metrics.answer_correctness) : '—'}
            sub={`${answerableCount} 条可答案用例`}
          />
          <MetricCard
            label="忠实度"
            value={answerableCount > 0 ? fmtPct(metrics.faithfulness) : '—'}
            sub="回答事实可在资料中找到"
          />
          <MetricCard
            label="引用率"
            value={answerableCount > 0 ? fmtPct(metrics.citation_rate) : '—'}
            sub="给出有效引用编号"
          />
          <MetricCard
            label="拒答准确率"
            value={noAnswerCount > 0 ? fmtPct(metrics.refusal_accuracy) : '—'}
            sub={`${noAnswerCount} 条无答案用例`}
          />
          <MetricCard
            label="可答案用例误拒"
            value={String(metrics.refused_answerable ?? 0)}
            sub="模型拒答的可答案用例"
          />
          <MetricCard
            label="P95 延迟"
            value={`${Math.round(metrics.latency_p95 ?? 0)} ms`}
            sub={`P50 ${Math.round(metrics.latency_p50 ?? 0)} ms`}
          />
          {typeof metrics.rerank_lift === 'number' ? (
            <MetricCard
              label="Rerank 增益"
              value={`${metrics.rerank_lift >= 0 ? '+' : ''}${(metrics.rerank_lift * 100).toFixed(1)}pp`}
              sub={
                typeof metrics.answer_correctness_no_rerank === 'number'
                  ? `答案正确率相对无 rerank（无 rerank ${fmtPct(metrics.answer_correctness_no_rerank)}）`
                  : '答案正确率相对无 rerank'
              }
            />
          ) : null}
        </div>
        {answerableCount > 0 && Number(metrics.faithfulness) < 1 ? (
          <div className="notice">部分回答存在未被资料支持的事实或引用问题，建议检查逐条结果。</div>
        ) : null}
      </div>

      <div className="card section">
        <div className="section-head">
          <h3>逐条答案结果</h3>
          <span className="muted">点击用例展开标准答案、模型回答与评审理由</span>
        </div>
        {totalResultCount ? (
          <div className="result-toolbar">
            <label className="check-inline">
              <input
                type="checkbox"
                checked={onlyIssues}
                onChange={(event) => setOnlyIssues(event.target.checked)}
              />
              <span>只看错误/拒答（{issueCount}）</span>
            </label>
            <span className="faint result-count">
              {visibleResultCount === totalResultCount
                ? `${totalResultCount} 条`
                : `${visibleResultCount} / ${totalResultCount} 条`}
            </span>
            <span className="result-toolbar-actions">
              <button
                type="button"
                className="link-btn"
                disabled={!visibleKeys.length}
                onClick={() => setOpenCases(new Set(visibleKeys))}
              >
                展开全部
              </button>
              <button
                type="button"
                className="link-btn"
                disabled={!openCases.size}
                onClick={() => setOpenCases(new Set())}
              >
                折叠全部
              </button>
              <CopyButton
                text={[
                  ...visibleAnswerItems.map(({ item }) => formatAnswerResult(item)),
                  ...visibleRefusalItems.map(({ item }) => formatRefusalResult(item)),
                ].join('\n\n')}
                label="复制全部"
                title="复制当前筛选下的全部答案结果"
                successMessage="已复制全部答案结果"
                disabled={!visibleResultCount}
              />
            </span>
          </div>
        ) : null}
        <div className="search-body" style={{ marginTop: 0, gap: 8 }}>
          {visibleAnswerItems.map(({ item, key }) => {
            const correct = Number(item.correct) >= 1;
            const faithful = Number(item.faithful) >= 1;
            const cited = Number(item.cited) >= 1;
            return (
              <details
                className="case-result"
                key={key}
                open={openCases.has(key)}
                onToggle={(event) => toggleCase(key, event.currentTarget.open)}
              >
                <summary>
                  <span className="case-q">{item.question}</span>
                  <span className="case-metrics">
                    <span className={`mini-metric ${correct ? 'good' : 'bad'}`}>
                      {correct ? '正确' : '不正确'}
                    </span>
                    <span className={`mini-metric ${faithful ? 'good' : 'bad'}`}>
                      忠实 {faithful ? '1' : '0'}
                    </span>
                    <span className={`mini-metric ${cited ? 'good' : 'bad'}`}>
                      引用 {cited ? '1' : '0'}
                    </span>
                    {typeof item.correct_no_rerank === 'number' ? (
                      <span
                        className={`mini-metric ${Number(item.correct_no_rerank) >= 1 ? 'good' : 'bad'}`}
                      >
                        无Rerank {Number(item.correct_no_rerank) >= 1 ? '正确' : '不正确'}
                      </span>
                    ) : null}
                    {item.refused ? <span className="mini-metric bad">拒答</span> : null}
                    <span className="mini-metric">{Math.round(item.latency_ms ?? 0)} ms</span>
                  </span>
                  <CopyButton
                    text={formatAnswerResult(item)}
                    title="复制该条答案结果"
                    successMessage="已复制该条答案结果"
                  />
                </summary>
                <div className="case-hits">
                  <div className="case-hit">
                    <div className="meta">
                      <span>标准答案</span>
                    </div>
                    <div>{item.expected || '（未提供）'}</div>
                  </div>
                  <div className={`case-hit ${correct ? 'relevant' : ''}`}>
                    <div className="meta">
                      <span>模型回答</span>
                      <span>
                        引用{' '}
                        {item.citations?.length
                          ? item.citations.map((value) => `[${value}]`).join(' ')
                          : '—'}
                      </span>
                      <span>评审：{item.reason || '—'}</span>
                    </div>
                    <Markdown text={item.answer || '（空）'} />
                  </div>
                </div>
              </details>
            );
          })}
          {visibleRefusalItems.map(({ item, key }) => {
            const ok = Number(item.refusal_correct) >= 1;
            return (
              <details
                className="case-result"
                key={key}
                open={openCases.has(key)}
                onToggle={(event) => toggleCase(key, event.currentTarget.open)}
              >
                <summary>
                  <span className="case-q">{item.question}</span>
                  <span className="case-metrics">
                    <span className={`mini-metric ${ok ? 'good' : 'bad'}`}>
                      {ok ? '拒答正确' : '未拒答'}
                    </span>
                    <span className={`mini-metric ${item.refused ? 'good' : 'bad'}`}>
                      {item.refused ? '已拒答' : '误答'}
                    </span>
                    <span className="mini-metric">{Math.round(item.latency_ms ?? 0)} ms</span>
                  </span>
                  <CopyButton
                    text={formatRefusalResult(item)}
                    title="复制该条拒答结果"
                    successMessage="已复制该条拒答结果"
                  />
                </summary>
                <div className="case-hits">
                  <div className={`case-hit ${ok ? 'relevant' : ''}`}>
                    <div className="meta">
                      <span>无答案用例</span>
                    </div>
                    <Markdown text={item.answer || '（空）'} />
                  </div>
                </div>
              </details>
            );
          })}
          {!totalResultCount ? (
            <p className="faint">没有可答案用例</p>
          ) : !visibleResultCount ? (
            <p className="faint">当前筛选没有匹配的结果</p>
          ) : null}
        </div>
      </div>
    </>
  );
}

export default function EvalPage({ config, health }: { config: Config; health: Health | null }) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [kbId, setKbId] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [datasetId, setDatasetId] = useState<string | null>(null);
  const [cases, setCases] = useState<EvalCase[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [selectedRun, setSelectedRun] = useState<EvalRun | null>(null);
  const [answerRuns, setAnswerRuns] = useState<AnswerRun[]>([]);
  const [selectedAnswerRun, setSelectedAnswerRun] = useState<AnswerRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [datasetLoading, setDatasetLoading] = useState(false);
  const [projectModal, setProjectModal] = useState(false);
  const [datasetModal, setDatasetModal] = useState(false);
  const [caseModal, setCaseModal] = useState(false);
  const [editingCase, setEditingCase] = useState<EvalCase | null>(null);
  const [metaModal, setMetaModal] = useState<{ kind: 'retrieval' | 'answer'; run: RunLike } | null>(
    null,
  );
  const [runQuery, setRunQuery] = useState('');
  const [runStatus, setRunStatus] = useState('all');
  const [answerRunQuery, setAnswerRunQuery] = useState('');
  const [answerRunStatus, setAnswerRunStatus] = useState('all');
  const [runTopK, setRunTopK] = useState('5');
  const [runMode, setRunMode] = useState<RetrievalMode>('hybrid');
  const [runRerank, setRunRerank] = useState(true);
  const [runCompareRerank, setRunCompareRerank] = useState(false);
  const [startingRun, setStartingRun] = useState(false);
  const [answerTopK, setAnswerTopK] = useState('5');
  const [answerMode, setAnswerMode] = useState<RetrievalMode>('hybrid');
  const [answerRerank, setAnswerRerank] = useState(true);
  const [answerCompareRerank, setAnswerCompareRerank] = useState(false);
  const [answerLimit, setAnswerLimit] = useState('');
  const [startingAnswerRun, setStartingAnswerRun] = useState(false);
  const hashRef = useRef<HashState>(readHash());
  const [tab, setTab] = useState<EvalTab>(() => hashRef.current.tab ?? 'overview');
  const [caseQuery, setCaseQuery] = useState('');
  const [caseFilter, setCaseFilter] = useState('all');
  const [comparePicker, setComparePicker] = useState<'retrieval' | 'answer' | null>(null);
  const [retrievalCompare, setRetrievalCompare] = useState<[EvalRun, EvalRun] | null>(null);
  const [answerCompare, setAnswerCompare] = useState<[AnswerRun, AnswerRun] | null>(null);
  const [compareLoading, setCompareLoading] = useState(false);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const retrievalDetailRef = useRef<HTMLDivElement>(null);
  const answerDetailRef = useRef<HTMLDivElement>(null);

  const retrievalPoll = useRunPolling<EvalRun>(
    selectedRun,
    '/eval/runs',
    (run) => {
      setSelectedRun((current) => (current?.id === run.id ? run : current));
      setRuns((current) =>
        current.map((item) => (item.id === run.id ? { ...item, ...run, results: null } : item)),
      );
    },
    (message) => toast(`进度同步失败，正在自动重试：${message}`, 'warn'),
  );

  const answerPoll = useRunPolling<AnswerRun>(
    selectedAnswerRun,
    '/eval/answer-runs',
    (run) => {
      setSelectedAnswerRun((current) => (current?.id === run.id ? run : current));
      setAnswerRuns((current) =>
        current.map((item) =>
          item.id === run.id ? { ...item, ...run, results: null, refusals: null } : item,
        ),
      );
    },
    (message) => toast(`进度同步失败，正在自动重试：${message}`, 'warn'),
  );

  // The selected run is polled by useRunPolling above; other runs in the
  // history lists still need their status/progress refreshed while active, so
  // poll the lightweight list endpoints (they omit per-case results).
  const hasActiveRuns = runs.some((run) => isRunActive(run.status));
  const hasActiveAnswerRuns = answerRuns.some((run) => isRunActive(run.status));

  useEffect(() => {
    if (!datasetId || (!hasActiveRuns && !hasActiveAnswerRuns)) return;
    let disposed = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const [nextRuns, nextAnswerRuns] = await Promise.all([
          hasActiveRuns
            ? api<EvalRun[]>(`/eval/runs?dataset_id=${encodeURIComponent(datasetId)}`)
            : Promise.resolve(null),
          hasActiveAnswerRuns
            ? api<AnswerRun[]>(`/eval/answer-runs?dataset_id=${encodeURIComponent(datasetId)}`)
            : Promise.resolve(null),
        ]);
        if (disposed) return;
        if (nextRuns) setRuns(nextRuns);
        if (nextAnswerRuns) setAnswerRuns(nextAnswerRuns);
      } catch {
        // transient polling error: retry on the next tick
      }
      if (!disposed) timer = window.setTimeout(() => void poll(), 1200);
    };
    timer = window.setTimeout(() => void poll(), 800);
    return () => {
      disposed = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [datasetId, hasActiveRuns, hasActiveAnswerRuns]);

  const revealDetail = (ref: typeof retrievalDetailRef) => {
    window.requestAnimationFrame(() => {
      const el = ref.current;
      if (!el) return;
      const top = el.getBoundingClientRect().top;
      // On wide screens the detail sits beside the controls and is already in
      // view; only scroll when stacked/mobile or scrolled away.
      if (top < 0 || top > window.innerHeight - 140) {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      el.focus({ preventScroll: true });
    });
  };

  const refreshKbs = useCallback(async (): Promise<KnowledgeBase[]> => {
    try {
      const items = await api<KnowledgeBase[]>('/knowledge-bases');
      setKbs(items);
      return items;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return [];
    }
  }, [toast]);

  const refreshDatasets = useCallback(async (): Promise<Dataset[]> => {
    try {
      const items = await api<Dataset[]>('/eval/datasets');
      setDatasets(items);
      return items;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return [];
    }
  }, [toast]);

  const handleDocsChanged = useCallback(() => {
    void refreshDatasets();
    void refreshKbs();
  }, [refreshDatasets, refreshKbs]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api<KnowledgeBase[]>('/knowledge-bases'), api<Dataset[]>('/eval/datasets')])
      .then(([kbItems, datasetItems]) => {
        if (cancelled) return;
        setKbs(kbItems);
        setDatasets(datasetItems);
        setKbId((current) => {
          if (current && kbItems.some((item) => item.id === current)) return current;
          const preferred = hashRef.current.kb;
          if (preferred && kbItems.some((item) => item.id === preferred)) return preferred;
          return kbItems[0]?.id ?? null;
        });
        setLoading(false);
      })
      .catch((error: Error) => {
        if (cancelled) return;
        setLoadError(error.message);
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const kb = kbs.find((item) => item.id === kbId) ?? null;
  const projectDatasets = datasets.filter((item) => item.kb_id === kbId);
  const dataset =
    projectDatasets.find((item) => item.id === datasetId) ?? projectDatasets[0] ?? null;

  useEffect(() => {
    if (!kbId) {
      setDatasetId(null);
      return;
    }
    setDatasetId((current) => {
      const items = datasets.filter((item) => item.kb_id === kbId);
      if (current && items.some((item) => item.id === current)) return current;
      const preferred = hashRef.current.ds;
      if (preferred && items.some((item) => item.id === preferred)) return preferred;
      return items[0]?.id ?? null;
    });
  }, [kbId, datasets]);

  useEffect(() => {
    setCases([]);
    setRuns([]);
    setSelectedRun(null);
    setAnswerRuns([]);
    setSelectedAnswerRun(null);
    setCaseQuery('');
    setCaseFilter('all');
    setRunQuery('');
    setRunStatus('all');
    setAnswerRunQuery('');
    setAnswerRunStatus('all');
    setEditingCase(null);
    setMetaModal(null);
    setRetrievalCompare(null);
    setAnswerCompare(null);
    if (!datasetId) return;
    let cancelled = false;
    setDatasetLoading(true);
    Promise.all([
      api<EvalCase[]>(`/eval/datasets/${datasetId}/cases`),
      api<EvalRun[]>(`/eval/runs?dataset_id=${encodeURIComponent(datasetId)}`),
      api<AnswerRun[]>(`/eval/answer-runs?dataset_id=${encodeURIComponent(datasetId)}`),
    ])
      .then(([caseItems, runItems, answerRunItems]) => {
        if (cancelled) return;
        setCases(caseItems);
        setRuns(runItems);
        setAnswerRuns(answerRunItems);
        const preferredRun = hashRef.current.run;
        const retrievalTarget =
          runItems.find((item) => item.id === preferredRun) ?? runItems[0] ?? null;
        const answerTarget =
          answerRunItems.find((item) => item.id === preferredRun) ?? answerRunItems[0] ?? null;
        if (retrievalTarget) {
          api<EvalRun>(`/eval/runs/${retrievalTarget.id}`)
            .then((run) => {
              if (!cancelled) setSelectedRun(run);
            })
            .catch((error: Error) => {
              if (cancelled) return;
              // Keep the list summary visible so the detail pane is not blank,
              // but make the failed detail request explicit to the user.
              setSelectedRun(retrievalTarget);
              toast(`加载检索评测详情失败：${error.message}`, 'err');
            });
        }
        if (answerTarget) {
          api<AnswerRun>(`/eval/answer-runs/${answerTarget.id}`)
            .then((run) => {
              if (!cancelled) setSelectedAnswerRun(run);
            })
            .catch((error: Error) => {
              if (cancelled) return;
              setSelectedAnswerRun(answerTarget);
              toast(`加载答案评测详情失败：${error.message}`, 'err');
            });
        }
      })
      .catch((error: Error) => {
        if (!cancelled) toast(error.message, 'err');
      })
      .finally(() => {
        if (!cancelled) setDatasetLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, toast]);

  const cancelRun = async (kind: 'retrieval' | 'answer', runId: string) => {
    setCancellingId(runId);
    try {
      if (kind === 'retrieval') {
        const updated = await api<EvalRun>(`/eval/runs/${runId}/cancel`, { method: 'POST' });
        setRuns((current) =>
          current.map((item) =>
            item.id === runId ? { ...item, ...updated, results: null } : item,
          ),
        );
        setSelectedRun((current) => (current?.id === runId ? updated : current));
      } else {
        const updated = await api<AnswerRun>(`/eval/answer-runs/${runId}/cancel`, {
          method: 'POST',
        });
        setAnswerRuns((current) =>
          current.map((item) =>
            item.id === runId ? { ...item, ...updated, results: null, refusals: null } : item,
          ),
        );
        setSelectedAnswerRun((current) => (current?.id === runId ? updated : current));
      }
      toast('已取消评测', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setCancellingId(null);
    }
  };

  const deleteRun = async (kind: 'retrieval' | 'answer', runId: string) => {
    const ok = await confirm({
      title: '删除评测记录',
      message: '确定删除这条评测记录吗？删除后无法恢复。',
    });
    if (!ok) return;
    setDeletingId(runId);
    try {
      if (kind === 'retrieval') {
        await api(`/eval/runs/${runId}`, { method: 'DELETE' });
        setRuns((current) => current.filter((item) => item.id !== runId));
        setSelectedRun((current) => (current?.id === runId ? null : current));
        setRetrievalCompare((current) =>
          current && (current[0].id === runId || current[1].id === runId) ? null : current,
        );
      } else {
        await api(`/eval/answer-runs/${runId}`, { method: 'DELETE' });
        setAnswerRuns((current) => current.filter((item) => item.id !== runId));
        setSelectedAnswerRun((current) => (current?.id === runId ? null : current));
        setAnswerCompare((current) =>
          current && (current[0].id === runId || current[1].id === runId) ? null : current,
        );
      }
      toast('评测记录已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setDeletingId(null);
    }
  };

  const openRun = async (runId: string) => {
    try {
      const run = await api<EvalRun>(`/eval/runs/${runId}`);
      setRetrievalCompare(null);
      setSelectedRun(run);
      revealDetail(retrievalDetailRef);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openAnswerRun = async (runId: string) => {
    try {
      const run = await api<AnswerRun>(`/eval/answer-runs/${runId}`);
      setAnswerCompare(null);
      setSelectedAnswerRun(run);
      revealDetail(answerDetailRef);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  // Keep tab / project / dataset / selected run in the URL so a refresh (or a
  // shared link) lands on the same place.
  useEffect(() => {
    const activeRun = tab === 'answer' ? selectedAnswerRun : selectedRun;
    writeHash({
      tab,
      kb: kbId ?? undefined,
      ds: datasetId ?? undefined,
      run: tab === 'retrieval' || tab === 'answer' ? activeRun?.id : undefined,
    });
  }, [tab, kbId, datasetId, selectedRun, selectedAnswerRun]);

  useEffect(() => {
    const applyHash = () => {
      const state = readHash();
      hashRef.current = state;
      if (state.tab) setTab(state.tab);
      if (state.kb) setKbId(state.kb);
      if (state.ds) setDatasetId(state.ds);
      if (state.run) {
        if (state.tab === 'answer') {
          api<AnswerRun>(`/eval/answer-runs/${state.run}`)
            .then(setSelectedAnswerRun)
            .catch((error: Error) => toast(error.message, 'err'));
        } else {
          api<EvalRun>(`/eval/runs/${state.run}`)
            .then(setSelectedRun)
            .catch((error: Error) => toast(error.message, 'err'));
        }
      }
    };
    window.addEventListener('hashchange', applyHash);
    return () => window.removeEventListener('hashchange', applyHash);
  }, [toast]);

  const openDatasetModal = () => {
    if (!kb) {
      toast('请先创建或选择评测项目', 'warn');
      return;
    }
    setDatasetModal(true);
  };

  const deleteDataset = async () => {
    if (!dataset) return;
    const ok = await confirm({
      title: '删除评测集',
      message: `确定删除「${dataset.name}」及其全部用例和评测记录吗？`,
    });
    if (!ok) return;
    try {
      await api(`/eval/datasets/${dataset.id}`, { method: 'DELETE' });
      const remaining = datasets.filter((item) => item.id !== dataset.id);
      setDatasets(remaining);
      const nextForProject = remaining.filter((item) => item.kb_id === dataset.kb_id);
      setDatasetId(nextForProject[0]?.id ?? null);
      setSelectedRun(null);
      setSelectedAnswerRun(null);
      toast('评测集已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteCase = async (item: EvalCase) => {
    const ok = await confirm({
      title: '删除用例',
      message: `确定删除用例「${item.question}」吗？`,
    });
    if (!ok) return;
    try {
      await api(`/eval/cases/${item.id}`, { method: 'DELETE' });
      setCases((current) => current.filter((row) => row.id !== item.id));
      void refreshDatasets();
      toast('用例已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const startRun = async (event: FormEvent) => {
    event.preventDefault();
    if (!datasetId || !cases.length) return;
    setStartingRun(true);
    try {
      const run = await api<EvalRun>(`/eval/datasets/${datasetId}/runs`, {
        method: 'POST',
        json: {
          top_k: Number(runTopK),
          mode: runMode,
          rerank: runRerank,
          compare_rerank: runCompareRerank,
        },
      });
      setRuns((current) => [run, ...current.filter((item) => item.id !== run.id)]);
      setRetrievalCompare(null);
      setSelectedRun(run);
      revealDetail(retrievalDetailRef);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setStartingRun(false);
    }
  };

  const startAnswerRun = async (event: FormEvent) => {
    event.preventDefault();
    if (!datasetId || !cases.length || !config.answer) return;
    const rawLimit = answerLimit.trim();
    const parsedLimit = rawLimit ? Number(rawLimit) : null;
    if (parsedLimit !== null && (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 200)) {
      toast('最大用例数需为 1–200 的整数，留空表示全部', 'warn');
      return;
    }
    setStartingAnswerRun(true);
    try {
      const run = await api<AnswerRun>(`/eval/datasets/${datasetId}/answer-runs`, {
        method: 'POST',
        json: {
          limit: parsedLimit,
          top_k: Number(answerTopK),
          mode: answerMode,
          rerank: answerRerank,
          compare_rerank: answerCompareRerank,
        },
      });
      setAnswerRuns((current) => [run, ...current.filter((item) => item.id !== run.id)]);
      setAnswerCompare(null);
      setSelectedAnswerRun(run);
      revealDetail(answerDetailRef);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setStartingAnswerRun(false);
    }
  };

  const comparableRuns = runs.filter((run) => run.status === 'done');
  const comparableAnswerRuns = answerRuns.filter((run) => run.status === 'done');

  const runCompareItems: CompareItem[] = comparableRuns.map((run) => {
    const metrics = run.metrics || {};
    return {
      id: run.id,
      title: `${fmtTime(run.created_at)} · ${run.config?.mode ?? 'hybrid'} · Top ${run.config?.top_k ?? 5}`,
      meta: `${runListMeta(run, 'retrieval')}${run.config?.compare_rerank ? ' · 对比 Rerank' : ''}`,
      score: typeof metrics.hit_rate === 'number' ? `Hit ${fmtPct(metrics.hit_rate)}` : undefined,
      status: run.status,
    };
  });

  const answerCompareItems: CompareItem[] = comparableAnswerRuns.map((run) => {
    const metrics = run.metrics || {};
    const answerable = Number(metrics.answerable_cases ?? 0);
    return {
      id: run.id,
      title: `${fmtTime(run.created_at)} · ${run.config?.mode ?? 'hybrid'} · Top ${run.config?.top_k ?? 5}`,
      meta: `${runListMeta(run, 'answer')}${run.config?.limit ? ` · 前 ${run.config.limit} 条` : ''}${run.config?.compare_rerank ? ' · 对比 Rerank' : ''}`,
      score:
        typeof metrics.answer_correctness === 'number' && answerable > 0
          ? `正确率 ${fmtPct(metrics.answer_correctness)}`
          : undefined,
      status: run.status,
    };
  });

  const startCompare = async (kind: 'retrieval' | 'answer', ids: string[]) => {
    if (ids.length !== 2 || compareLoading) return;
    setCompareLoading(true);
    try {
      if (kind === 'retrieval') {
        const [a, b] = await Promise.all(ids.map((id) => api<EvalRun>(`/eval/runs/${id}`)));
        setRetrievalCompare([a, b]);
      } else {
        const [a, b] = await Promise.all(
          ids.map((id) => api<AnswerRun>(`/eval/answer-runs/${id}`)),
        );
        setAnswerCompare([a, b]);
      }
      setComparePicker(null);
      revealDetail(kind === 'retrieval' ? retrievalDetailRef : answerDetailRef);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setCompareLoading(false);
    }
  };

  const visibleCases = useMemo(() => {
    const query = caseQuery.trim().toLowerCase();
    return cases.filter((item) => {
      if (query) {
        const haystack = `${item.question}\n${item.expected_answer}\n${item.keywords.join(' ')}`
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      const hasChunks = item.reference_chunk_ids.length > 0;
      const hasDocs = item.reference_doc_ids.length > 0;
      switch (caseFilter) {
        case 'chunks':
          return hasChunks;
        case 'docs':
          return !hasChunks && hasDocs;
        case 'keywords':
          return item.keywords.length > 0;
        case 'noanswer':
          return item.expect_no_answer;
        case 'unlabeled':
          return !item.expect_no_answer && !hasChunks && !hasDocs && !item.keywords.length;
        default:
          return true;
      }
    });
  }, [cases, caseQuery, caseFilter]);

  const visibleRuns = useMemo(
    () => runs.filter((run) => matchesRunFilter(run, runStatus, runQuery)),
    [runs, runStatus, runQuery],
  );
  const visibleAnswerRuns = useMemo(
    () => answerRuns.filter((run) => matchesRunFilter(run, answerRunStatus, answerRunQuery)),
    [answerRuns, answerRunStatus, answerRunQuery],
  );

  const datasetPicker = projectDatasets.length ? (
    <div className="eval-context">
      <span>评测集</span>
      <Select
        value={dataset?.id ?? ''}
        onChange={setDatasetId}
        options={projectDatasets.map((item) => ({
          value: item.id,
          label: `${item.name} · ${item.case_count} 条用例`,
        }))}
        title="切换当前评测集"
      />
    </div>
  ) : null;

  const datasetRequired = (
    <div className="card">
      <EmptyState
        icon="◎"
        title="还没有可用的评测集"
        text="先在「评测集」中创建或等待文档自动生成评测集，再回到这里运行评测。"
        action={
          <button type="button" className="btn primary" onClick={() => setTab('datasets')}>
            前往评测集
          </button>
        }
      />
    </div>
  );

  if (loading) {
    return (
      <div className="card">
        <EmptyState icon="◎" title="加载中…" text="正在读取评测项目" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="card">
        <EmptyState icon="!" title="无法加载评测数据" text={loadError} />
      </div>
    );
  }

  return (
    <>
      <div className="layout">
        <aside className="card sidebar">
          <div className="sidebar-head">
            <h2>评测项目</h2>
            <button
              type="button"
              className="icon-btn"
              title="新建评测项目"
              onClick={() => setProjectModal(true)}
            >
              +
            </button>
          </div>
          <ul className="item-list">
            {!kbs.length ? (
              <li style={{ padding: '18px 12px' }} className="faint">
                还没有评测项目
              </li>
            ) : (
              kbs.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    className={`item ${item.id === kbId ? 'active' : ''}`}
                    onClick={() => {
                      if (item.id !== kbId) setKbId(item.id);
                    }}
                  >
                    <span className="item-icon">◎</span>
                    <span className="item-main">
                      <span className="item-name">{item.name}</span>
                      <span className="item-meta">
                        {item.document_count} 文档 · {item.chunk_count} 分块
                      </span>
                    </span>
                  </button>
                </li>
              ))
            )}
          </ul>
          <div className="sidebar-foot">
            共 {kbs.length} 个评测项目 · 每个项目对应一个知识库
          </div>
        </aside>

        <section className="content">
          {!kb ? (
            <div className="card">
              <EmptyState
                icon="◎"
                title="还没有评测项目"
                text="评测项目对应一个知识库：上传文档后自动解析、分片、向量入库，并根据分块生成评测集。"
                action={
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => setProjectModal(true)}
                  >
                    新建评测项目
                  </button>
                }
              />
            </div>
          ) : (
            <>
              <div className="page-head">
                <div>
                  <h1>{kb.name}</h1>
                  <p className="sub">
                    {kb.description || '暂无描述'} · {kb.document_count} 文档 · {kb.chunk_count} 分块
                    {kb.embedding_sig ? (
                      <span title={`embedding 签名：${kb.embedding_sig}`}>
                        {' '}
                        · {kb.embedding_provider}/{kb.embedding_model} · {kb.embedding_dim} 维
                      </span>
                    ) : (
                      <span> · 尚未建立索引</span>
                    )}
                  </p>
                </div>
              </div>

              <div className="project-tabs">
                <div className="kb-tabs" role="tablist" aria-label="评测中心功能">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'overview'}
                    className={tab === 'overview' ? 'active' : ''}
                    onClick={() => setTab('overview')}
                  >
                    概览
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'docs'}
                    className={tab === 'docs' ? 'active' : ''}
                    onClick={() => setTab('docs')}
                  >
                    文档
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'datasets'}
                    className={tab === 'datasets' ? 'active' : ''}
                    onClick={() => setTab('datasets')}
                  >
                    评测集
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'retrieval'}
                    className={tab === 'retrieval' ? 'active' : ''}
                    onClick={() => setTab('retrieval')}
                  >
                    检索评测
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'answer'}
                    className={tab === 'answer' ? 'active' : ''}
                    onClick={() => setTab('answer')}
                  >
                    答案评测
                  </button>
                </div>
                {tab === 'retrieval' || tab === 'answer' ? datasetPicker : null}
              </div>

              {tab === 'overview' ? (
                <OverviewPanel
                  kb={kb}
                  datasets={projectDatasets}
                  dataset={dataset}
                  cases={cases}
                  runs={runs}
                  answerRuns={answerRuns}
                  hasLlm={config.answer}
                  onNavigate={setTab}
                  onOpenRun={(runId) => {
                    setTab('retrieval');
                    void openRun(runId);
                  }}
                  onOpenAnswerRun={(runId) => {
                    setTab('answer');
                    void openAnswerRun(runId);
                  }}
                />
              ) : null}

              <div className="tab-panel" hidden={tab !== 'docs'}>
                <DocumentPanel
                  key={kb.id}
                  kb={kb}
                  config={config}
                  health={health}
                  onChanged={handleDocsChanged}
                />
              </div>

              {tab === 'datasets' ? (
                <div className="card section">
                  <div className="section-head">
                    <div>
                      <h3>评测集</h3>
                      <span className="muted">
                        文档解析完成后自动根据分块生成，也可手工补充评测集与用例
                      </span>
                    </div>
                    <button type="button" className="btn sm" onClick={openDatasetModal}>
                      + 新建手工评测集
                    </button>
                  </div>

                  {!projectDatasets.length ? (
                    <div className="dataset-empty">
                      <span>
                        {config.answer
                          ? '还没有评测集。上传文档并等待解析完成，系统会自动根据分块生成评测集。'
                          : '还没有评测集。当前未配置 LLM，可在上传文档后手工新建评测集与用例。'}
                      </span>
                      <button type="button" className="btn sm" onClick={openDatasetModal}>
                        新建手工评测集
                      </button>
                    </div>
                  ) : (
                    <div className="dataset-workbench">
                      <div className="dataset-list">
                        {projectDatasets.map((item) => (
                          <button
                            type="button"
                            key={item.id}
                            className={`dataset-item ${item.id === datasetId ? 'active' : ''}`}
                            onClick={() => setDatasetId(item.id)}
                          >
                            <span className="dataset-item-name" title={item.name}>
                              {item.name}
                            </span>
                            <span className="dataset-item-meta">
                              {item.case_count} 条用例 · {item.document_id ? '自动生成' : '手工'}
                            </span>
                          </button>
                        ))}
                      </div>

                      {dataset ? (
                        <div className="dataset-detail">
                          <div className="dataset-detail-head">
                            <div>
                              <h4>{dataset.name}</h4>
                              <p>
                                {dataset.description || '暂无描述'} · {cases.length} 条用例
                                {dataset.document_id ? ' · 自动生成' : ' · 手工'}
                              </p>
                            </div>
                            <div className="dataset-actions">
                              <button
                                type="button"
                                className="btn sm"
                                onClick={() => {
                                  setEditingCase(null);
                                  setCaseModal(true);
                                }}
                              >
                                + 添加用例
                              </button>
                              <button
                                type="button"
                                className="btn sm danger"
                                onClick={() => void deleteDataset()}
                              >
                                删除评测集
                              </button>
                            </div>
                          </div>

                          <div className="case-filters">
                            <input
                              type="search"
                              value={caseQuery}
                              onChange={(event) => setCaseQuery(event.target.value)}
                              placeholder="搜索问题、参考答案或关键词"
                              aria-label="搜索用例"
                            />
                            <Select
                              value={caseFilter}
                              onChange={setCaseFilter}
                              options={[
                                { value: 'all', label: '全部用例' },
                                { value: 'chunks', label: '有参考分块' },
                                { value: 'docs', label: '仅文档标注' },
                                { value: 'keywords', label: '有关键词' },
                                { value: 'noanswer', label: '无答案用例' },
                                { value: 'unlabeled', label: '未标注' },
                              ]}
                              title="按标注类型筛选"
                            />
                            <span className="faint case-count">
                              {visibleCases.length === cases.length
                                ? `${cases.length} 条`
                                : `${visibleCases.length} / ${cases.length} 条`}
                            </span>
                          </div>

                          <div className="table-wrap">
                            <table className="table">
                              <thead>
                                <tr>
                                  <th>问题</th>
                                  <th>标注</th>
                                  <th />
                                </tr>
                              </thead>
                              <tbody>
                                {datasetLoading ? (
                                  <tr>
                                    <td
                                      colSpan={3}
                                      className="muted"
                                      style={{ padding: 22, textAlign: 'center' }}
                                    >
                                      加载中…
                                    </td>
                                  </tr>
                                ) : !cases.length ? (
                                  <tr>
                                    <td
                                      colSpan={3}
                                      className="muted"
                                      style={{ padding: 22, textAlign: 'center' }}
                                    >
                                      还没有用例。一条好的用例 = 一个真实问题 + 答案所在的文档或关键词。
                                    </td>
                                  </tr>
                                ) : !visibleCases.length ? (
                                  <tr>
                                    <td
                                      colSpan={3}
                                      className="muted"
                                      style={{ padding: 22, textAlign: 'center' }}
                                    >
                                      没有匹配的用例。
                                      <button
                                        type="button"
                                        className="link-btn"
                                        style={{ marginLeft: 8 }}
                                        onClick={() => {
                                          setCaseQuery('');
                                          setCaseFilter('all');
                                        }}
                                      >
                                        清除筛选
                                      </button>
                                    </td>
                                  </tr>
                                ) : (
                                  visibleCases.map((item) => {
                                    const hasChunks = (item.reference_chunk_ids || []).length > 0;
                                    return (
                                      <tr key={item.id}>
                                        <td style={{ maxWidth: 520 }}>
                                          {item.question}
                                          {item.expected_answer ? (
                                            <div className="doc-quality" title="参考答案">
                                              {item.expected_answer}
                                            </div>
                                          ) : null}
                                        </td>
                                        <td>
                                          <div className="row" style={{ gap: 6 }}>
                                            {item.expect_no_answer ? (
                                              <span className="pill warn">无答案</span>
                                            ) : null}
                                            {hasChunks ? (
                                              <span className="pill ok">
                                                {item.reference_chunk_ids.length} 个参考分块
                                              </span>
                                            ) : null}
                                            {item.reference_doc_ids.length ? (
                                              <span className={`pill ${hasChunks ? '' : 'warn'}`}>
                                                {item.reference_doc_ids.length} 个参考文档
                                              </span>
                                            ) : null}
                                            {item.keywords.length ? (
                                              <span className="pill" title={item.keywords.join('、')}>
                                                {item.keywords.length} 个关键词
                                              </span>
                                            ) : null}
                                            {!item.expect_no_answer &&
                                            !hasChunks &&
                                            !item.reference_doc_ids.length &&
                                            !item.keywords.length ? (
                                              <span className="faint">—</span>
                                            ) : null}
                                          </div>
                                        </td>
                                        <td className="row-actions">
                                          <div
                                            className="row"
                                            style={{ gap: 10, justifyContent: 'flex-end' }}
                                          >
                                            <button
                                              type="button"
                                              className="link-btn"
                                              onClick={() => {
                                                setEditingCase(item);
                                                setCaseModal(true);
                                              }}
                                            >
                                              编辑
                                            </button>
                                            <button
                                              type="button"
                                              className="link-btn danger"
                                              onClick={() => void deleteCase(item)}
                                            >
                                              删除
                                            </button>
                                          </div>
                                        </td>
                                      </tr>
                                    );
                                  })
                                )}
                              </tbody>
                            </table>
                          </div>
                        </div>
                      ) : null}
                    </div>
                  )}
                </div>
              ) : null}

              {tab === 'retrieval' ? (
                !dataset ? (
                  datasetRequired
                ) : (
                  <div className="eval-workbench">
                    <div className="card section eval-side">
                      <div className="section-head">
                        <div>
                          <h3>检索评测</h3>
                          <span className="muted">Hit / Recall / MRR / nDCG</span>
                        </div>
                      </div>
                      <form className="inline-form run-form" onSubmit={startRun}>
                        <RunConfig
                          topK={runTopK}
                          onTopK={setRunTopK}
                          mode={runMode}
                          onMode={setRunMode}
                          rerank={runRerank}
                          onRerank={setRunRerank}
                          compareRerank={runCompareRerank}
                          onCompareRerank={setRunCompareRerank}
                        />
                        <div className="run-actions">
                          {!cases.length ? (
                            <span className="faint" style={{ fontSize: 12 }}>
                              先添加至少一条用例
                            </span>
                          ) : null}
                          <button
                            type="submit"
                            className="btn primary"
                            disabled={!cases.length || startingRun}
                          >
                            {startingRun ? '创建中…' : '开始评测'}
                          </button>
                        </div>
                      </form>
                      <div className="divider" />
                      <div className="section-subhead">
                        <span>历史记录</span>
                        <span className="row" style={{ gap: 8 }}>
                          <span className="faint">
                            {visibleRuns.length === runs.length
                              ? `${runs.length} 次`
                              : `${visibleRuns.length} / ${runs.length} 次`}
                          </span>
                          {comparableRuns.length >= 2 ? (
                            <button
                              type="button"
                              className="link-btn"
                              disabled={compareLoading}
                              onClick={() => setComparePicker('retrieval')}
                            >
                              对比
                            </button>
                          ) : null}
                        </span>
                      </div>
                      <div className="history-filters">
                        <input
                          type="search"
                          value={runQuery}
                          onChange={(event) => setRunQuery(event.target.value)}
                          placeholder="搜索标签、备注或运行 ID"
                          aria-label="搜索检索评测记录"
                        />
                        <Select
                          value={runStatus}
                          onChange={setRunStatus}
                          options={STATUS_FILTER_OPTIONS}
                          title="按状态筛选"
                        />
                      </div>
                      <div className="run-list">
                        {!runs.length ? (
                          <p className="faint" style={{ fontSize: 12.5 }}>
                            还没有评测记录
                          </p>
                        ) : !visibleRuns.length ? (
                          <p className="faint" style={{ fontSize: 12.5 }}>
                            没有匹配的记录。
                            <button
                              type="button"
                              className="link-btn"
                              style={{ marginLeft: 8 }}
                              onClick={() => {
                                setRunQuery('');
                                setRunStatus('all');
                              }}
                            >
                              清除筛选
                            </button>
                          </p>
                        ) : (
                          visibleRuns.map((run) => {
                            const metrics = run.metrics || {};
                            const score =
                              typeof metrics.hit_rate === 'number'
                                ? `Hit ${fmtPct(metrics.hit_rate)}`
                                : '';
                            return (
                              <button
                                type="button"
                                key={run.id}
                                className={`run-item ${selectedRun?.id === run.id ? 'active' : ''}`}
                                onClick={() => void openRun(run.id)}
                              >
                                <span className="run-main">
                                  <span className="run-title">
                                    {fmtTime(run.created_at)} · {run.config?.mode ?? 'hybrid'} · Top{' '}
                                    {run.config?.top_k ?? 5}
                                  </span>
                                  <span className="run-sub">{runListMeta(run, 'retrieval')}</span>
                                  <RunMetaDisplay run={run} />
                                </span>
                                {score ? <span className="run-score">{score}</span> : null}
                                <StatusPill status={run.status} />
                              </button>
                            );
                          })
                        )}
                      </div>
                    </div>

                    <div className="eval-detail" ref={retrievalDetailRef} tabIndex={-1}>
                      {retrievalCompare ? (
                        <>
                          <CompareBanner
                            text={`正在对比两次检索评测：${fmtTime(retrievalCompare[0].created_at)} 与 ${fmtTime(retrievalCompare[1].created_at)}`}
                            onExit={() => setRetrievalCompare(null)}
                          >
                            <ExportMenu
                              endpoints={[
                                {
                                  label: '导出对比',
                                  path: `/eval/compare/export?a=${encodeURIComponent(retrievalCompare[0].id)}&b=${encodeURIComponent(retrievalCompare[1].id)}&kind=retrieval`,
                                  filename: `retrieval-compare-${retrievalCompare[0].id.slice(0, 6)}-${retrievalCompare[1].id.slice(0, 6)}`,
                                },
                              ]}
                            />
                          </CompareBanner>
                          <RunCompare a={retrievalCompare[0]} b={retrievalCompare[1]} />
                        </>
                      ) : (
                        <RunDetail
                          run={selectedRun}
                          pollError={retrievalPoll.error}
                          pollFailures={retrievalPoll.failures}
                          onRetry={retrievalPoll.retryNow}
                          onCancel={() => {
                            if (selectedRun) void cancelRun('retrieval', selectedRun.id);
                          }}
                          cancelling={!!selectedRun && cancellingId === selectedRun.id}
                          onDelete={() => {
                            if (selectedRun) void deleteRun('retrieval', selectedRun.id);
                          }}
                          deleting={!!selectedRun && deletingId === selectedRun.id}
                          onEditMeta={() => {
                            if (selectedRun) {
                              setMetaModal({ kind: 'retrieval', run: selectedRun });
                            }
                          }}
                        />
                      )}
                    </div>
                  </div>
                )
              ) : null}

              {tab === 'answer' ? (
                !dataset ? (
                  datasetRequired
                ) : (
                  <div className="eval-workbench">
                    <div className="card section eval-side">
                      <div className="section-head">
                        <div>
                          <h3>答案评测</h3>
                          <span className="muted">正确率 / 忠实度 / 引用 / 拒答</span>
                        </div>
                      </div>
                      {!config.answer ? (
                        <div className="notice">
                          当前服务未配置 LLM，无法发起答案评测；仍可查看历史记录。
                        </div>
                      ) : null}
                      <form className="inline-form run-form" onSubmit={startAnswerRun}>
                        <RunConfig
                          limit={answerLimit}
                          onLimit={setAnswerLimit}
                          topK={answerTopK}
                          onTopK={setAnswerTopK}
                          mode={answerMode}
                          onMode={setAnswerMode}
                          rerank={answerRerank}
                          onRerank={setAnswerRerank}
                          compareRerank={answerCompareRerank}
                          onCompareRerank={setAnswerCompareRerank}
                          rerankHint="本次答案评测是否使用 rerank"
                          compareRerankHint="额外用不启用 rerank 的方式回答同一批用例，对比答案正确率差异"
                          compareRerankSub="额外计算答案正确率增益"
                        />
                        <div className="run-actions">
                          {!config.answer ? (
                            <span className="faint" style={{ fontSize: 12 }}>
                              未配置 LLM
                            </span>
                          ) : !cases.length ? (
                            <span className="faint" style={{ fontSize: 12 }}>
                              先添加至少一条用例
                            </span>
                          ) : null}
                          <button
                            type="submit"
                            className="btn primary"
                            disabled={!config.answer || !cases.length || startingAnswerRun}
                          >
                            {startingAnswerRun ? '创建中…' : '运行答案评测'}
                          </button>
                        </div>
                      </form>
                      <div className="divider" />
                      <div className="section-subhead">
                        <span>历史记录</span>
                        <span className="row" style={{ gap: 8 }}>
                          <span className="faint">
                            {visibleAnswerRuns.length === answerRuns.length
                              ? `${answerRuns.length} 次`
                              : `${visibleAnswerRuns.length} / ${answerRuns.length} 次`}
                          </span>
                          {comparableAnswerRuns.length >= 2 ? (
                            <button
                              type="button"
                              className="link-btn"
                              disabled={compareLoading}
                              onClick={() => setComparePicker('answer')}
                            >
                              对比
                            </button>
                          ) : null}
                        </span>
                      </div>
                      <div className="history-filters">
                        <input
                          type="search"
                          value={answerRunQuery}
                          onChange={(event) => setAnswerRunQuery(event.target.value)}
                          placeholder="搜索标签、备注或运行 ID"
                          aria-label="搜索答案评测记录"
                        />
                        <Select
                          value={answerRunStatus}
                          onChange={setAnswerRunStatus}
                          options={STATUS_FILTER_OPTIONS}
                          title="按状态筛选"
                        />
                      </div>
                      <div className="run-list">
                        {!answerRuns.length ? (
                          <p className="faint" style={{ fontSize: 12.5 }}>
                            还没有答案评测记录
                          </p>
                        ) : !visibleAnswerRuns.length ? (
                          <p className="faint" style={{ fontSize: 12.5 }}>
                            没有匹配的记录。
                            <button
                              type="button"
                              className="link-btn"
                              style={{ marginLeft: 8 }}
                              onClick={() => {
                                setAnswerRunQuery('');
                                setAnswerRunStatus('all');
                              }}
                            >
                              清除筛选
                            </button>
                          </p>
                        ) : (
                          visibleAnswerRuns.map((run) => {
                            const metrics = run.metrics || {};
                            const answerable = Number(metrics.answerable_cases ?? 0);
                            const score =
                              typeof metrics.answer_correctness === 'number' && answerable > 0
                                ? `正确率 ${fmtPct(metrics.answer_correctness)}`
                                : '';
                            return (
                              <button
                                type="button"
                                key={run.id}
                                className={`run-item ${selectedAnswerRun?.id === run.id ? 'active' : ''}`}
                                onClick={() => void openAnswerRun(run.id)}
                              >
                                <span className="run-main">
                                  <span className="run-title">
                                    {fmtTime(run.created_at)} · {run.config?.mode ?? 'hybrid'} · Top{' '}
                                    {run.config?.top_k ?? 5}
                                    {run.config?.limit ? ` · 前 ${run.config.limit} 条` : ''}
                                  </span>
                                  <span className="run-sub">{runListMeta(run, 'answer')}</span>
                                  <RunMetaDisplay run={run} />
                                </span>
                                {score ? <span className="run-score">{score}</span> : null}
                                <StatusPill status={run.status} />
                              </button>
                            );
                          })
                        )}
                      </div>
                    </div>

                    <div className="eval-detail" ref={answerDetailRef} tabIndex={-1}>
                      {answerCompare ? (
                        <>
                          <CompareBanner
                            text={`正在对比两次答案评测：${fmtTime(answerCompare[0].created_at)} 与 ${fmtTime(answerCompare[1].created_at)}`}
                            onExit={() => setAnswerCompare(null)}
                          >
                            <ExportMenu
                              endpoints={[
                                {
                                  label: '导出对比',
                                  path: `/eval/compare/export?a=${encodeURIComponent(answerCompare[0].id)}&b=${encodeURIComponent(answerCompare[1].id)}&kind=answer`,
                                  filename: `answer-compare-${answerCompare[0].id.slice(0, 6)}-${answerCompare[1].id.slice(0, 6)}`,
                                },
                              ]}
                            />
                          </CompareBanner>
                          <AnswerRunCompare a={answerCompare[0]} b={answerCompare[1]} />
                        </>
                      ) : (
                        <AnswerRunDetail
                          run={selectedAnswerRun}
                          pollError={answerPoll.error}
                          pollFailures={answerPoll.failures}
                          onRetry={answerPoll.retryNow}
                          onCancel={() => {
                            if (selectedAnswerRun) {
                              void cancelRun('answer', selectedAnswerRun.id);
                            }
                          }}
                          cancelling={
                            !!selectedAnswerRun && cancellingId === selectedAnswerRun.id
                          }
                          onDelete={() => {
                            if (selectedAnswerRun) {
                              void deleteRun('answer', selectedAnswerRun.id);
                            }
                          }}
                          deleting={!!selectedAnswerRun && deletingId === selectedAnswerRun.id}
                          onEditMeta={() => {
                            if (selectedAnswerRun) {
                              setMetaModal({ kind: 'answer', run: selectedAnswerRun });
                            }
                          }}
                        />
                      )}
                    </div>
                  </div>
                )
              ) : null}
            </>
          )}
        </section>
      </div>

      {projectModal ? (
        <ProjectFormModal
          onClose={() => setProjectModal(false)}
          onSaved={(saved) => {
            setKbs((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
            setKbId(saved.id);
          }}
        />
      ) : null}
      {datasetModal && kb ? (
        <DatasetFormModal
          kb={kb}
          onClose={() => setDatasetModal(false)}
          onSaved={(saved) => {
            setDatasets((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
            setDatasetId(saved.id);
            void refreshDatasets();
          }}
        />
      ) : null}
      {caseModal && dataset ? (
        <CaseFormModal
          dataset={dataset}
          initial={editingCase}
          onClose={() => {
            setCaseModal(false);
            setEditingCase(null);
          }}
          onSaved={(saved) => {
            setCases((current) =>
              current.some((item) => item.id === saved.id)
                ? current.map((item) => (item.id === saved.id ? saved : item))
                : [...current, saved],
            );
            void refreshDatasets();
          }}
        />
      ) : null}
      {metaModal ? (
        <RunMetaModal
          kind={metaModal.kind}
          run={metaModal.run}
          onClose={() => setMetaModal(null)}
          onSaved={(updated) => {
            if (metaModal.kind === 'retrieval') {
              const next = updated as EvalRun;
              setRuns((current) =>
                current.map((item) =>
                  item.id === next.id ? { ...item, ...next, results: null } : item,
                ),
              );
              setSelectedRun((current) => (current?.id === next.id ? next : current));
              setRetrievalCompare((current) =>
                current
                  ? [
                      current[0].id === next.id ? next : current[0],
                      current[1].id === next.id ? next : current[1],
                    ]
                  : current,
              );
            } else {
              const next = updated as AnswerRun;
              setAnswerRuns((current) =>
                current.map((item) =>
                  item.id === next.id
                    ? { ...item, ...next, results: null, refusals: null }
                    : item,
                ),
              );
              setSelectedAnswerRun((current) => (current?.id === next.id ? next : current));
              setAnswerCompare((current) =>
                current
                  ? [
                      current[0].id === next.id ? next : current[0],
                      current[1].id === next.id ? next : current[1],
                    ]
                  : current,
              );
            }
          }}
        />
      ) : null}
      {comparePicker ? (
        <ComparePickerModal
          title={comparePicker === 'retrieval' ? '对比检索评测' : '对比答案评测'}
          hint={
            comparePicker === 'retrieval'
              ? '选择两次检索评测，对比指标与逐条命中差异。'
              : '选择两次答案评测，对比指标与逐条判定差异。'
          }
          items={comparePicker === 'retrieval' ? runCompareItems : answerCompareItems}
          busy={compareLoading}
          onClose={() => setComparePicker(null)}
          onConfirm={(ids) => {
            if (comparePicker) void startCompare(comparePicker, ids);
          }}
        />
      ) : null}
      {dialog}
    </>
  );
}

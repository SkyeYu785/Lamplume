import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { api } from '@shared/api';
import ChatPanel from './ChatPanel';
import type {
  ChunkPage,
  Citation,
  Config,
  DocumentOut,
  Health,
  KnowledgeBase,
  RetrievalMode,
  RetrieveResponse,
} from '@shared/types';
import {
  EmptyState,
  Modal,
  Select,
  StatusPill,
  fmtBytes,
  fmtTime,
  useConfirm,
  useToast,
} from '@shared/ui';

const SUPPORTED = '.pdf,.docx,.xlsx,.pptx,.csv,.md,.markdown,.txt,.html,.htm,.eml';

type DocStatusFilter = 'all' | 'ready' | 'busy' | 'failed';
type KbSort = 'updated' | 'name' | 'docs';

// ``indexed`` means parsing succeeded but vector sync is still pending (`error`
// is set when that sync failed and needs a retry).
function isDocBusy(doc: DocumentOut): boolean {
  return (
    doc.status === 'pending' ||
    doc.status === 'processing' ||
    (doc.status === 'indexed' && !doc.error)
  );
}

function isDocFailed(doc: DocumentOut): boolean {
  return doc.status === 'failed' || (doc.status === 'indexed' && Boolean(doc.error));
}

type KbTab = 'docs' | 'search' | 'chat';

const KB_TABS: KbTab[] = ['docs', 'search', 'chat'];

type KbHashState = { tab?: KbTab; kb?: string; conv?: string };

function readHash(): KbHashState {
  if (typeof window === 'undefined') return {};
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''));
  const rawTab = params.get('tab') ?? undefined;
  return {
    tab: rawTab && (KB_TABS as string[]).includes(rawTab) ? (rawTab as KbTab) : undefined,
    kb: params.get('kb') ?? undefined,
    conv: params.get('conv') ?? undefined,
  };
}

function writeHash(state: KbHashState): void {
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams();
  if (state.tab) params.set('tab', state.tab);
  if (state.kb) params.set('kb', state.kb);
  if (state.conv) params.set('conv', state.conv);
  const next = `#${params.toString()}`;
  if (window.location.hash !== next) {
    window.history.replaceState(null, '', next);
  }
}

type KbFormState = { mode: 'create' } | { mode: 'edit'; kb: KnowledgeBase };

function KbFormModal({
  state,
  onClose,
  onSaved,
}: {
  state: KbFormState;
  onClose: () => void;
  onSaved: (kb: KnowledgeBase, created: boolean) => void;
}) {
  const toast = useToast();
  const editing = state.mode === 'edit' ? state.kb : null;
  const [name, setName] = useState(editing?.name ?? '');
  const [description, setDescription] = useState(editing?.description ?? '');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast('请输入知识库名称', 'warn');
      return;
    }
    setSaving(true);
    try {
      const saved = editing
        ? await api<KnowledgeBase>(`/knowledge-bases/${editing.id}`, {
            method: 'PATCH',
            json: { name: trimmed, description: description.trim() },
          })
        : await api<KnowledgeBase>('/knowledge-bases', {
            method: 'POST',
            json: { name: trimmed, description: description.trim() },
          });
      onSaved(saved, !editing);
      toast(editing ? '知识库已更新' : '知识库已创建', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={editing ? '编辑知识库' : '新建知识库'}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : editing ? '保存' : '创建'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="kb-name">名称</label>
        <input
          id="kb-name"
          type="text"
          placeholder="例如：设备手册"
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
        <label htmlFor="kb-desc">描述（可选）</label>
        <input
          id="kb-desc"
          type="text"
          placeholder="这个知识库放什么内容"
          maxLength={500}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
    </Modal>
  );
}

function ChunkPreviewModal({
  doc,
  offset,
  page,
  loading,
  focusId,
  onClose,
  onPage,
}: {
  doc: DocumentOut;
  offset: number;
  page: ChunkPage | null;
  loading: boolean;
  focusId: string | null;
  onClose: () => void;
  onPage: (offset: number) => void;
}) {
  const total = page?.total ?? 0;
  const hasPager = total > 20;
  const pageCount = Math.max(1, Math.ceil(total / 20));
  const currentPage = Math.floor(offset / 20) + 1;
  const [jump, setJump] = useState(String(currentPage));
  const focusRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setJump(String(currentPage));
  }, [currentPage, doc.id]);

  useEffect(() => {
    if (loading || !focusId) return;
    focusRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [loading, focusId, page]);

  const submitJump = (event: FormEvent) => {
    event.preventDefault();
    const parsed = Number(jump);
    if (!Number.isFinite(parsed) || parsed < 1) {
      setJump(String(currentPage));
      return;
    }
    const target = Math.min(pageCount, Math.max(1, Math.floor(parsed)));
    if ((target - 1) * 20 !== offset) onPage((target - 1) * 20);
    setJump(String(target));
  };

  return (
    <Modal
      title={`分块预览 · ${doc.name}`}
      onClose={onClose}
      width={760}
      footer={
        hasPager ? (
          <>
            <span className="muted pager-info">
              {loading
                ? '加载中…'
                : `${total ? offset + 1 : 0}–${Math.min(offset + 20, total)} / ${total}`}
            </span>
            <div className="pager-controls">
              <form className="pager-jump" onSubmit={submitJump}>
                <span className="muted">第</span>
                <input
                  type="number"
                  min={1}
                  max={pageCount}
                  value={jump}
                  onChange={(event) => setJump(event.target.value)}
                  aria-label="跳转页码"
                  disabled={loading}
                />
                <span className="muted">/ {pageCount} 页</span>
                <button type="submit" className="btn sm" disabled={loading}>
                  跳转
                </button>
              </form>
              <button
                type="button"
                className="btn"
                disabled={offset === 0 || loading}
                onClick={() => onPage(Math.max(0, offset - 20))}
              >
                上一页
              </button>
              <button
                type="button"
                className="btn"
                disabled={offset + 20 >= total || loading}
                onClick={() => onPage(offset + 20)}
              >
                下一页
              </button>
            </div>
          </>
        ) : undefined
      }
    >
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 10 }}>
        <span className="muted">
          {loading && !page ? '正在加载分块…' : `共 ${total} 个分块`}
        </span>
        <span className="mono faint">
          {loading ? '加载中…' : `${total ? offset + 1 : 0}–${Math.min(offset + 20, total)} / ${total}`}
        </span>
      </div>
      <div
        className="search-body"
        style={{ marginTop: 0, gap: 8, opacity: loading && page ? 0.55 : 1 }}
        aria-busy={loading}
      >
        {loading && !page ? <p className="faint">加载分块…</p> : null}
        {page?.items.map((item) => (
          <div
            className={`hit ${item.id === focusId ? 'hit-focus' : ''}`}
            key={item.id}
            ref={item.id === focusId ? focusRef : undefined}
          >
            <div className="hit-head">
              <span className="hit-rank">#{item.ordinal + 1}</span>
              {item.page ? <span className="pill">第 {item.page} 页</span> : null}
              <span className="hit-score">{item.tokens || item.text.length} tokens</span>
            </div>
            <div className="hit-text">{item.text}</div>
          </div>
        ))}
        {!loading && page && !page.items.length ? <p className="faint">没有分块</p> : null}
      </div>
    </Modal>
  );
}

function renderMetaLine(doc: DocumentOut): string {
  const bits: string[] = [];
  const quality = doc.quality || {};
  if (quality.engine) bits.push(quality.engine);
  if (quality.pages) bits.push(`${quality.pages} 页`);
  if (quality.tables) bits.push(`${quality.tables} 表`);
  if (typeof quality.empty_pages === 'number') {
    bits.push(quality.empty_pages ? `空页 ${quality.empty_pages}` : '无空页');
  }
  return bits.length ? `解析：${bits.join(' · ')}` : '';
}

export default function KnowledgePage({ config, health }: { config: Config; health: Health | null }) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [kbId, setKbId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [docsLoading, setDocsLoading] = useState(false);
  const [initialHash] = useState(readHash);
  const [tab, setTab] = useState<KbTab>(() => initialHash.tab ?? 'docs');
  const [convId, setConvId] = useState<string | null>(() => initialHash.conv ?? null);
  const [chatMounted, setChatMounted] = useState(() => initialHash.tab === 'chat');
  const [actionsOpen, setActionsOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [kbModal, setKbModal] = useState<KbFormState | null>(null);
  const [chunkModal, setChunkModal] = useState<{
    doc: DocumentOut;
    offset: number;
    page: ChunkPage | null;
    loading: boolean;
    focusId: string | null;
  } | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchMode, setSearchMode] = useState<RetrievalMode>('hybrid');
  const [searchTopK, setSearchTopK] = useState('5');
  const [searchResult, setSearchResult] = useState<RetrieveResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const [docQuery, setDocQuery] = useState('');
  const [docStatus, setDocStatus] = useState<DocStatusFilter>('all');
  const [selectedDocIds, setSelectedDocIds] = useState<Set<string>>(() => new Set());
  const [batchBusy, setBatchBusy] = useState(false);
  const [rebuilding, setRebuilding] = useState(false);
  const [kbQuery, setKbQuery] = useState('');
  const [kbSort, setKbSort] = useState<KbSort>('updated');
  const fileInputRef = useRef<HTMLInputElement>(null);
  const actionsRef = useRef<HTMLDivElement>(null);
  const rebuildTimerRef = useRef<number | null>(null);
  const kbIdRef = useRef<string | null>(kbId);
  kbIdRef.current = kbId;

  const stopRebuildPolling = useCallback(() => {
    if (rebuildTimerRef.current !== null) {
      window.clearTimeout(rebuildTimerRef.current);
      rebuildTimerRef.current = null;
    }
    setRebuilding(false);
  }, []);

  useEffect(
    () => () => {
      if (rebuildTimerRef.current !== null) {
        window.clearTimeout(rebuildTimerRef.current);
        rebuildTimerRef.current = null;
      }
    },
    [],
  );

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

  useEffect(() => {
    let cancelled = false;
    api<KnowledgeBase[]>('/knowledge-bases')
      .then((items) => {
        if (cancelled) return;
        setKbs(items);
        setKbId((current) => {
          if (current && items.some((item) => item.id === current)) return current;
          const preferred = initialHash.kb;
          if (preferred && items.some((item) => item.id === preferred)) return preferred;
          return items[0]?.id ?? null;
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

  const loadDocs = useCallback(async (): Promise<DocumentOut[] | null> => {
    if (!kbId) return null;
    try {
      const items = await api<DocumentOut[]>(`/knowledge-bases/${kbId}/documents`);
      setDocs(items);
      return items;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return null;
    }
  }, [kbId, toast]);

  useEffect(() => {
    setDocs([]);
    setSearchResult(null);
    setSearchQuery('');
    setSearching(false);
    setDocQuery('');
    setDocStatus('all');
    setSelectedDocIds(new Set());
    setBatchBusy(false);
    stopRebuildPolling();
    setChunkModal(null);
    if (!kbId) return;
    let cancelled = false;
    setDocsLoading(true);
    api<DocumentOut[]>(`/knowledge-bases/${kbId}/documents`)
      .then((items) => {
        if (!cancelled) setDocs(items);
      })
      .catch((error: Error) => {
        if (!cancelled) toast(error.message, 'err');
      })
      .finally(() => {
        if (!cancelled) setDocsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [kbId, stopRebuildPolling, toast]);

  useEffect(() => {
    setSelectedDocIds((current) => {
      if (!current.size) return current;
      const existing = new Set(docs.map((doc) => doc.id));
      let changed = false;
      const next = new Set<string>();
      current.forEach((id) => {
        if (existing.has(id)) next.add(id);
        else changed = true;
      });
      return changed ? next : current;
    });
  }, [docs]);

  const hasBusyDocs = useMemo(() => docs.some(isDocBusy), [docs]);

  useEffect(() => {
    if (!hasBusyDocs || !kbId) return;
    const timer = window.setInterval(async () => {
      try {
        const items = await api<DocumentOut[]>(`/knowledge-bases/${kbId}/documents`);
        setDocs(items);
        if (!items.some(isDocBusy)) void refreshKbs();
      } catch {
        // transient polling error: keep the document list as-is
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [hasBusyDocs, kbId, refreshKbs]);

  const kb = kbs.find((item) => item.id === kbId) ?? null;
  const kbHasDocs = kb ? docs.length > 0 || kb.document_count > 0 : false;
  const busyDocsCount = useMemo(() => docs.filter(isDocBusy).length, [docs]);
  const readyDocsCount = docs.filter((doc) => doc.status === 'ready').length;
  const failedDocsCount = docs.filter(isDocFailed).length;

  const filteredDocs = useMemo(() => {
    const query = docQuery.trim().toLowerCase();
    return docs.filter((doc) => {
      if (docStatus === 'ready' && doc.status !== 'ready') return false;
      if (docStatus === 'failed' && !isDocFailed(doc)) return false;
      if (docStatus === 'busy' && !isDocBusy(doc)) return false;
      if (!query) return true;
      return (
        doc.name.toLowerCase().includes(query) ||
        (doc.error || '').toLowerCase().includes(query)
      );
    });
  }, [docs, docQuery, docStatus]);

  const filteredKbs = useMemo(() => {
    const query = kbQuery.trim().toLowerCase();
    const items = kbs.filter(
      (item) =>
        !query ||
        item.name.toLowerCase().includes(query) ||
        (item.description || '').toLowerCase().includes(query),
    );
    const sorted = [...items];
    if (kbSort === 'name') {
      sorted.sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'));
    } else if (kbSort === 'docs') {
      sorted.sort(
        (a, b) =>
          b.document_count - a.document_count || a.name.localeCompare(b.name, 'zh-Hans-CN'),
      );
    } else {
      sorted.sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''));
    }
    return sorted;
  }, [kbs, kbQuery, kbSort]);

  const filterActive = Boolean(docQuery.trim()) || docStatus !== 'all';
  const allVisibleSelected =
    filteredDocs.length > 0 && filteredDocs.every((doc) => selectedDocIds.has(doc.id));
  const someVisibleSelected = filteredDocs.some((doc) => selectedDocIds.has(doc.id));

  useEffect(() => {
    if (tab === 'chat') setChatMounted(true);
  }, [tab]);

  useEffect(() => {
    writeHash({ tab, kb: kbId ?? undefined, conv: convId ?? undefined });
  }, [tab, kbId, convId]);

  useEffect(() => {
    const applyHash = () => {
      const state = readHash();
      if (state.tab) setTab(state.tab);
      if (state.kb) setKbId(state.kb);
      setConvId(state.conv ?? null);
    };
    window.addEventListener('hashchange', applyHash);
    return () => window.removeEventListener('hashchange', applyHash);
  }, []);

  useEffect(() => {
    if (!actionsOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      if (actionsRef.current && !actionsRef.current.contains(event.target as Node)) {
        setActionsOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setActionsOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [actionsOpen]);

  const uploadFiles = async (files: FileList | File[] | null) => {
    if (!kb) return;
    const list = [...(files || [])];
    if (!list.length) return;
    const form = new FormData();
    list.forEach((file) => form.append('files', file));
    setUploading(true);
    try {
      const result = await api<{
        accepted: DocumentOut[];
        rejected: { name: string; reason: string }[];
      }>(`/knowledge-bases/${kb.id}/documents`, { method: 'POST', form });
      if (result.rejected?.length) {
        const reasons = result.rejected.map((item) => `${item.name}（${item.reason}）`).join('；');
        toast(`已跳过 ${result.rejected.length} 个文件：${reasons}`, 'warn');
      }
      if (result.accepted?.length) {
        toast(`已接收 ${result.accepted.length} 个文件，正在后台解析`, 'ok');
      }
      await loadDocs();
      await refreshKbs();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setUploading(false);
    }
  };

  const openChunks = async (doc: DocumentOut, offset: number, focusId: string | null = null) => {
    setChunkModal({ doc, offset, page: null, loading: true, focusId });
    try {
      const page = await api<ChunkPage>(`/documents/${doc.id}/chunks?offset=${offset}&limit=20`);
      setChunkModal((current) =>
        current && current.doc.id === doc.id ? { ...current, page, loading: false } : current,
      );
    } catch (error) {
      setChunkModal(null);
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openCitation = async (citation: Citation) => {
    const doc = docs.find((item) => item.id === citation.doc_id);
    if (!doc) {
      toast('引用对应的文档已不存在，可能已被删除', 'warn');
      return;
    }
    try {
      let ordinal: number | null = null;
      let offset = 0;
      for (;;) {
        const page = await api<ChunkPage>(
          `/documents/${doc.id}/chunks?offset=${offset}&limit=200`,
        );
        const found = page.items.find((item) => item.id === citation.chunk_id);
        if (found) {
          ordinal = found.ordinal;
          break;
        }
        offset += page.items.length;
        if (!page.items.length || offset >= page.total) break;
      }
      if (ordinal === null) {
        toast('没有找到引用对应的分块，文档可能已重新解析', 'warn');
        void openChunks(doc, 0);
        return;
      }
      const pageOffset = Math.floor(ordinal / 20) * 20;
      void openChunks(doc, pageOffset, citation.chunk_id);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const toggleDocSelection = (id: string) => {
    setSelectedDocIds((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleAllVisible = () => {
    setSelectedDocIds((current) => {
      const next = new Set(current);
      const ids = filteredDocs.map((doc) => doc.id);
      if (ids.every((id) => current.has(id))) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  };

  const clearDocFilters = () => {
    setDocQuery('');
    setDocStatus('all');
  };

  const batchReindex = async () => {
    if (!selectedDocIds.size || batchBusy) return;
    const ids = [...selectedDocIds];
    const ok = await confirm({
      title: '批量重新解析',
      message: `确定重新解析选中的 ${ids.length} 个文档吗？会重新解析、分块并写入向量索引。`,
      confirmText: '开始重解析',
      danger: false,
    });
    if (!ok) return;
    setBatchBusy(true);
    try {
      const results = await Promise.allSettled(
        ids.map((id) => api(`/documents/${id}/reindex`, { method: 'POST' })),
      );
      const failed = results.filter((result) => result.status === 'rejected').length;
      if (failed) toast(`${ids.length - failed} 个已开始重解析，${failed} 个提交失败`, 'warn');
      else toast(`已开始重新解析 ${ids.length} 个文档`, 'ok');
      await loadDocs();
      await refreshKbs();
    } finally {
      setBatchBusy(false);
    }
  };

  const batchDelete = async () => {
    if (!selectedDocIds.size || batchBusy) return;
    const ids = [...selectedDocIds];
    const names = docs.filter((doc) => selectedDocIds.has(doc.id)).map((doc) => doc.name);
    const ok = await confirm({
      title: '批量删除文档',
      message: `确定删除选中的 ${ids.length} 个文档及其全部分块与向量数据吗？${
        names.length
          ? `（${names.slice(0, 3).join('、')}${names.length > 3 ? ' 等' : ''}）`
          : ''
      }`,
    });
    if (!ok) return;
    setBatchBusy(true);
    try {
      const results = await Promise.allSettled(
        ids.map((id) => api(`/documents/${id}`, { method: 'DELETE' })),
      );
      const removed = new Set(ids.filter((_, index) => results[index].status === 'fulfilled'));
      const failed = ids.length - removed.size;
      setSelectedDocIds((current) => new Set([...current].filter((id) => !removed.has(id))));
      await loadDocs();
      await refreshKbs();
      if (failed) toast(`已删除 ${removed.size} 个文档，${failed} 个删除失败`, 'err');
      else toast(`已删除 ${removed.size} 个文档`, 'ok');
    } finally {
      setBatchBusy(false);
    }
  };

  const reindexDocument = async (doc: DocumentOut) => {
    const ok = await confirm({
      title: '重新解析文档',
      message: `确定重新解析「${doc.name}」吗？会重新解析文档、重新分块并写入向量索引。`,
      confirmText: '开始重解析',
      danger: false,
    });
    if (!ok) return;
    try {
      await api(`/documents/${doc.id}/reindex`, { method: 'POST' });
      toast('已开始重新解析，完成后分块会更新', 'ok');
      await loadDocs();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteDocument = async (doc: DocumentOut) => {
    const ok = await confirm({
      title: '删除文档',
      message: `确定删除「${doc.name}」及其全部分块与向量数据吗？`,
    });
    if (!ok) return;
    try {
      await api(`/documents/${doc.id}`, { method: 'DELETE' });
      await loadDocs();
      await refreshKbs();
      toast('文档已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteKb = async () => {
    if (!kb) return;
    const ok = await confirm({
      title: '删除知识库',
      message: `确定删除「${kb.name}」吗？其中的文档、分块和会话都会被删除，且无法恢复。`,
    });
    if (!ok) return;
    try {
      await api(`/knowledge-bases/${kb.id}`, { method: 'DELETE' });
      const items = await refreshKbs();
      setKbId(items[0]?.id ?? null);
      setConvId(null);
      toast('知识库已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const rebuildVectors = async () => {
    if (!kb || rebuilding) return;
    const ok = await confirm({
      title: '重建知识库向量',
      message: `确定使用当前 embedding 模型（${kb.embedding_model || config.embedding.model}）重建「${kb.name}」的全部向量吗？`,
      confirmText: '开始重建',
      danger: false,
    });
    if (!ok) return;
    const targetKbId = kb.id;
    const beforeSig = kb.embedding_sig || '';
    const beforeDocs = new Map(
      docs.map((doc) => [doc.id, `${doc.status}|${doc.error || ''}|${doc.updated_at}`]),
    );
    const hadDocs = docs.length > 0;
    try {
      await api(`/knowledge-bases/${targetKbId}/rebuild-vectors`, { method: 'POST' });
      toast('已开始重建向量，正在等待索引更新…');
      stopRebuildPolling();
      setRebuilding(true);
      let attempts = 0;
      const maxAttempts = 12;
      const poll = async () => {
        rebuildTimerRef.current = null;
        attempts += 1;
        if (kbIdRef.current !== targetKbId) {
          stopRebuildPolling();
          return;
        }
        let done = false;
        try {
          const [items, list] = await Promise.all([
            api<DocumentOut[]>(`/knowledge-bases/${targetKbId}/documents`),
            api<KnowledgeBase[]>('/knowledge-bases'),
          ]);
          if (kbIdRef.current !== targetKbId) {
            stopRebuildPolling();
            return;
          }
          setDocs(items);
          setKbs(list);
          const nextKb = list.find((item) => item.id === targetKbId);
          const nextSig = nextKb?.embedding_sig || '';
          const failedDocs = items.filter(isDocFailed);
          const changed =
            items.some(
              (doc) =>
                beforeDocs.get(doc.id) !== `${doc.status}|${doc.error || ''}|${doc.updated_at}`,
            ) || items.length !== beforeDocs.size;
          done = Boolean(
            (nextSig && nextSig !== beforeSig) ||
              changed ||
              (!hadDocs && attempts >= 2) ||
              (hadDocs && nextSig === beforeSig && attempts >= maxAttempts && !changed),
          );
          if (done) {
            stopRebuildPolling();
            if (failedDocs.length) {
              toast(
                `向量重建结束，${failedDocs.length} 个文档失败：${
                  failedDocs[0].error || '未知错误'
                }`,
                'warn',
              );
            } else if (changed || nextSig !== beforeSig) {
              toast('向量重建完成，索引已刷新', 'ok');
            } else {
              toast('已触发向量重建，列表稍后会自动刷新');
            }
            return;
          }
        } catch {
          // transient polling error: retry until the attempt budget is exhausted
        }
        if (attempts >= maxAttempts) {
          stopRebuildPolling();
          toast('向量重建仍在进行，列表稍后会自动刷新');
          return;
        }
        rebuildTimerRef.current = window.setTimeout(() => void poll(), 1200);
      };
      rebuildTimerRef.current = window.setTimeout(() => void poll(), 1200);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const submitSearch = async (event: FormEvent) => {
    event.preventDefault();
    if (!kbHasDocs) {
      toast('请先上传并解析文档后再检索', 'warn');
      return;
    }
    const query = searchQuery.trim();
    if (!query || !kbId) return;
    setSearching(true);
    try {
      const result = await api<RetrieveResponse>('/retrieve', {
        method: 'POST',
        json: { kb_id: kbId, query, top_k: Number(searchTopK), mode: searchMode },
      });
      setSearchResult(result);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSearching(false);
    }
  };

  if (loading) {
    return (
      <div className="card">
        <EmptyState icon="✦" title="加载中…" text="正在读取知识库列表" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="card">
        <EmptyState icon="!" title="无法连接后端" text={`${loadError}。请确认服务已启动。`} />
      </div>
    );
  }

  return (
    <>
      <div className="layout">
        <aside className="card sidebar">
          <div className="sidebar-head">
            <h2>知识库</h2>
            <button
              type="button"
              className="icon-btn"
              title="新建知识库"
              onClick={() => setKbModal({ mode: 'create' })}
            >
              +
            </button>
          </div>
          <div className="sidebar-tools">
            <input
              type="search"
              value={kbQuery}
              onChange={(event) => setKbQuery(event.target.value)}
              placeholder="搜索知识库…"
              aria-label="搜索知识库"
            />
            <Select
              className="sidebar-sort"
              value={kbSort}
              onChange={(value) => setKbSort(value as KbSort)}
              options={[
                { value: 'updated', label: '按最近更新排序' },
                { value: 'name', label: '按名称排序' },
                { value: 'docs', label: '按文档数排序' },
              ]}
              label="知识库排序"
              title="排序方式"
            />
          </div>
          <ul className="item-list scroll-area">
            {!kbs.length ? (
              <li style={{ padding: '18px 12px' }} className="faint">
                还没有知识库
              </li>
            ) : !filteredKbs.length ? (
              <li className="sidebar-empty">
                <span className="faint">没有匹配的知识库</span>
                <button type="button" className="link-btn" onClick={() => setKbQuery('')}>
                  清除搜索
                </button>
              </li>
            ) : (
              filteredKbs.map((item) => {
                const itemBusy = item.id === kbId && busyDocsCount > 0;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      className={`item ${item.id === kbId ? 'active' : ''}`}
                      onClick={() => {
                        if (item.id !== kbId) {
                          setKbId(item.id);
                          setConvId(null);
                        }
                      }}
                    >
                      <span className="item-icon">▤</span>
                      <span className="item-main">
                        <span className="item-name">{item.name}</span>
                        <span className="item-meta">
                          {itemBusy ? (
                            <span className="item-busy">处理中 {busyDocsCount} · </span>
                          ) : null}
                          {item.document_count} 文档 · {item.chunk_count} 分块
                        </span>
                      </span>
                      {itemBusy ? <span className="busy-dot" aria-label="有文档处理中" /> : null}
                    </button>
                  </li>
                );
              })
            )}
          </ul>
          <div className="sidebar-foot">
            {kbQuery.trim() ? `筛选后 ${filteredKbs.length} / ${kbs.length} 个知识库` : `共 ${kbs.length} 个知识库`}
            {busyDocsCount > 0 ? ` · 当前库 ${busyDocsCount} 个处理中` : ''}
          </div>
        </aside>

        <section className="content">
          {!kb ? (
            <div className="card">
              <EmptyState
                icon="▤"
                title="还没有知识库"
                text="创建一个知识库，上传文档后即可通过检索和多轮问答使用本地 RAG 引擎。"
                action={
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => setKbModal({ mode: 'create' })}
                  >
                    新建知识库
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
                <div className="actions">
                  {busyDocsCount > 0 ? (
                    <span className="pill info" title="当前知识库有文档正在解析或索引">
                      处理中 {busyDocsCount}
                    </span>
                  ) : null}
                  {rebuilding ? (
                    <span className="pill info" title="正在后台重建知识库向量">
                      向量重建中…
                    </span>
                  ) : null}
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setKbModal({ mode: 'edit', kb })}
                  >
                    编辑
                  </button>
                  <div className="more-wrap" ref={actionsRef}>
                    <button
                      type="button"
                      className="btn"
                      aria-haspopup="menu"
                      aria-expanded={actionsOpen}
                      onClick={() => setActionsOpen((open) => !open)}
                    >
                      更多 ▾
                    </button>
                    {actionsOpen ? (
                      <div className="more-menu" role="menu">
                        <button
                          type="button"
                          role="menuitem"
                          className="more-item"
                          disabled={rebuilding}
                          onClick={() => {
                            setActionsOpen(false);
                            void rebuildVectors();
                          }}
                        >
                          {rebuilding
                            ? '正在重建向量…'
                            : kb.embedding_sig
                              ? '重建向量'
                              : '建立索引'}
                        </button>
                        <div className="more-sep" />
                        <button
                          type="button"
                          role="menuitem"
                          className="more-item danger"
                          onClick={() => {
                            setActionsOpen(false);
                            void deleteKb();
                          }}
                        >
                          删除知识库
                        </button>
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>

              <div className="kb-tabs" role="tablist" aria-label="知识库功能">
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === 'docs'}
                  className={tab === 'docs' ? 'active' : ''}
                  onClick={() => setTab('docs')}
                >
                  文档管理
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === 'search'}
                  className={tab === 'search' ? 'active' : ''}
                  onClick={() => setTab('search')}
                >
                  检索测试
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === 'chat'}
                  className={tab === 'chat' ? 'active' : ''}
                  onClick={() => setTab('chat')}
                >
                  多轮问答
                </button>
              </div>

              {tab === 'docs' ? (
                <>
                  <div
                    className={`dropzone compact ${dragging ? 'dragover' : ''}`}
                    role="button"
                    tabIndex={0}
                    aria-label="上传文档"
                    onClick={() => fileInputRef.current?.click()}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        fileInputRef.current?.click();
                      }
                    }}
                    onDragEnter={(event) => {
                      event.preventDefault();
                      setDragging(true);
                    }}
                    onDragOver={(event) => {
                      event.preventDefault();
                      setDragging(true);
                    }}
                    onDragLeave={(event) => {
                      event.preventDefault();
                      setDragging(false);
                    }}
                    onDrop={(event) => {
                      event.preventDefault();
                      setDragging(false);
                      void uploadFiles(event.dataTransfer.files);
                    }}
                  >
                    <input
                      ref={fileInputRef}
                      type="file"
                      multiple
                      hidden
                      accept={SUPPORTED}
                      onChange={(event) => {
                        const files = event.target.files ? [...event.target.files] : [];
                        event.target.value = '';
                        void uploadFiles(files);
                      }}
                    />
                    <div className="dz-icon">⇪</div>
                    <div className="dz-copy">
                      <div className="dz-title">
                        {uploading ? '正在上传…' : '拖拽文档到此处，或点击选择'}
                      </div>
                      <div className="dz-hint">
                        支持 PDF / DOCX / XLSX / PPTX / CSV / MD / TXT / HTML / EML · 单文件 ≤{' '}
                        {health?.max_upload_mb ?? 50}MB
                      </div>
                    </div>
                    <span className="btn sm dz-action">{uploading ? '上传中…' : '选择文件'}</span>
                  </div>

                  <div className="card section">
                    <div className="section-head">
                      <h3>文档</h3>
                      <span className="muted">
                        {docsLoading
                          ? '加载中…'
                          : `${docs.length} 个文档${
                              busyDocsCount > 0
                                ? ` · ${busyDocsCount} 个处理中`
                                : ` · ${readyDocsCount} 个已就绪`
                            }${failedDocsCount ? ` · ${failedDocsCount} 个失败` : ''}`}
                      </span>
                    </div>
                    <div className="doc-toolbar">
                      <input
                        type="search"
                        className="doc-search"
                        value={docQuery}
                        onChange={(event) => setDocQuery(event.target.value)}
                        placeholder="搜索文件名或错误信息…"
                        aria-label="搜索文档"
                      />
                      <Select
                        value={docStatus}
                        onChange={(value) => setDocStatus(value as DocStatusFilter)}
                        options={[
                          { value: 'all', label: `全部状态 (${docs.length})` },
                          { value: 'ready', label: `已就绪 (${readyDocsCount})` },
                          { value: 'busy', label: `处理中 (${busyDocsCount})` },
                          { value: 'failed', label: `失败 (${failedDocsCount})` },
                        ]}
                        title="按状态筛选文档"
                      />
                      {filterActive ? (
                        <>
                          <span className="muted doc-filter-count">
                            筛选后 {filteredDocs.length} / {docs.length}
                          </span>
                          <button type="button" className="link-btn" onClick={clearDocFilters}>
                            清除筛选
                          </button>
                        </>
                      ) : null}
                    </div>
                    {selectedDocIds.size > 0 ? (
                      <div className="doc-batch">
                        <span className="muted">已选 {selectedDocIds.size} 项</span>
                        <button
                          type="button"
                          className="btn sm"
                          disabled={batchBusy || rebuilding}
                          onClick={() => void batchReindex()}
                        >
                          批量重解析
                        </button>
                        <button
                          type="button"
                          className="btn sm danger"
                          disabled={batchBusy || rebuilding}
                          onClick={() => void batchDelete()}
                        >
                          {batchBusy ? '处理中…' : '批量删除'}
                        </button>
                        <button
                          type="button"
                          className="link-btn"
                          disabled={batchBusy}
                          onClick={() => setSelectedDocIds(new Set())}
                        >
                          取消选择
                        </button>
                      </div>
                    ) : null}
                    {failedDocsCount > 0 && docStatus !== 'failed' ? (
                      <div className="doc-alert" role="status">
                        <span>
                          {failedDocsCount} 个文档处理失败，请查看错误信息后重新解析。
                        </span>
                        <button
                          type="button"
                          className="link-btn"
                          onClick={() => setDocStatus('failed')}
                        >
                          只看失败
                        </button>
                      </div>
                    ) : null}
                    <div className="table-wrap">
                      <table className="table doc-table">
                        <thead>
                          <tr>
                            <th className="check-col">
                              <input
                                type="checkbox"
                                aria-label="选择全部筛选结果"
                                checked={allVisibleSelected}
                                ref={(element) => {
                                  if (element) {
                                    element.indeterminate =
                                      someVisibleSelected && !allVisibleSelected;
                                  }
                                }}
                                onChange={toggleAllVisible}
                                disabled={!filteredDocs.length || batchBusy || rebuilding}
                              />
                            </th>
                            <th>文件名</th>
                            <th>状态</th>
                            <th>分块</th>
                            <th>大小</th>
                            <th>更新时间</th>
                            <th />
                          </tr>
                        </thead>
                        <tbody>
                          {!docs.length ? (
                            <tr>
                              <td
                                colSpan={7}
                                className="muted"
                                style={{ padding: 22, textAlign: 'center' }}
                              >
                                {docsLoading ? '加载中…' : '还没有文档，先上传一个试试'}
                              </td>
                            </tr>
                          ) : !filteredDocs.length ? (
                            <tr>
                              <td
                                colSpan={7}
                                className="muted"
                                style={{ padding: 22, textAlign: 'center' }}
                              >
                                没有匹配的文档 ·{' '}
                                <button
                                  type="button"
                                  className="link-btn"
                                  onClick={clearDocFilters}
                                >
                                  清除筛选条件
                                </button>
                              </td>
                            </tr>
                          ) : (
                            filteredDocs.map((doc) => {
                              const ext = (doc.ext || '').replace('.', '').toUpperCase() || 'FILE';
                              const qualityLine = renderMetaLine(doc);
                              const warnings = Array.isArray(doc.quality?.warnings)
                                ? doc.quality.warnings
                                : [];
                              const selected = selectedDocIds.has(doc.id);
                              return (
                                <tr
                                  key={doc.id}
                                  className={[
                                    isDocFailed(doc) ? 'failed' : '',
                                    selected ? 'selected' : '',
                                  ]
                                    .filter(Boolean)
                                    .join(' ')}
                                >
                                  <td className="check-col">
                                    <input
                                      type="checkbox"
                                      aria-label={`选择 ${doc.name}`}
                                      checked={selected}
                                      disabled={batchBusy || rebuilding}
                                      onChange={() => toggleDocSelection(doc.id)}
                                    />
                                  </td>
                                  <td>
                                    <div className="doc-name">
                                      <span className="file-ext">{ext}</span>
                                      <div style={{ minWidth: 0 }}>
                                        <div className="name">{doc.name}</div>
                                        {qualityLine ? (
                                          <div className="doc-quality">{qualityLine}</div>
                                        ) : null}
                                        {warnings.length ? (
                                          <div className="warn-text">{warnings.join('；')}</div>
                                        ) : null}
                                        {doc.error ? <div className="err-text">{doc.error}</div> : null}
                                      </div>
                                    </div>
                                  </td>
                                  <td>
                                    <StatusPill status={doc.status} />
                                  </td>
                                  <td className="num">{doc.chunk_count}</td>
                                  <td className="num">{fmtBytes(doc.size)}</td>
                                  <td className="muted">{fmtTime(doc.updated_at)}</td>
                                  <td className="row-actions">
                                    <button
                                      type="button"
                                      className="link-btn"
                                      disabled={doc.status !== 'ready'}
                                      onClick={() => void openChunks(doc, 0)}
                                    >
                                      分块
                                    </button>
                                    <button
                                      type="button"
                                      className="link-btn"
                                      disabled={isDocBusy(doc) || batchBusy}
                                      onClick={() => void reindexDocument(doc)}
                                    >
                                      重解析
                                    </button>
                                    <button
                                      type="button"
                                      className="link-btn danger"
                                      disabled={batchBusy}
                                      onClick={() => void deleteDocument(doc)}
                                    >
                                      删除
                                    </button>
                                  </td>
                                </tr>
                              );
                            })
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              ) : null}

              {tab === 'search' ? (
                <div className="card section">
                  <div className="section-head">
                    <h3>检索测试</h3>
                    <span className="muted">直接调用 /v1/retrieve，不依赖 LLM</span>
                  </div>
                  {!kbHasDocs ? (
                    <div className="kb-guide">
                      <span>当前知识库还没有可检索的文档，请先上传并等待解析完成。</span>
                      <button
                        type="button"
                        className="btn sm primary"
                        onClick={() => setTab('docs')}
                      >
                        去上传文档
                      </button>
                    </div>
                  ) : null}
                  <form className="inline-form" onSubmit={submitSearch}>
                    <div className="grow field" style={{ margin: 0 }}>
                      <input
                        type="search"
                        value={searchQuery}
                        onChange={(event) => setSearchQuery(event.target.value)}
                        placeholder={
                          kbHasDocs
                            ? '输入问题，例如：E-201 设备的最大工作压力是多少？'
                            : '请先上传文档'
                        }
                        autoComplete="off"
                        disabled={!kbHasDocs}
                      />
                    </div>
                    <Select
                      value={searchMode}
                      onChange={(value) => setSearchMode(value as RetrievalMode)}
                      options={[
                        { value: 'hybrid', label: '混合检索' },
                        { value: 'vector', label: '向量检索' },
                        { value: 'keyword', label: '关键词检索' },
                      ]}
                      title="检索模式"
                      disabled={!kbHasDocs}
                    />
                    <Select
                      value={searchTopK}
                      onChange={setSearchTopK}
                      options={[
                        { value: '3', label: 'Top 3' },
                        { value: '5', label: 'Top 5' },
                        { value: '10', label: 'Top 10' },
                      ]}
                      title="返回条数"
                      disabled={!kbHasDocs}
                    />
                    <button
                      type="submit"
                      className="btn primary"
                      disabled={searching || !kbHasDocs}
                    >
                      {searching ? '检索中…' : '检索'}
                    </button>
                  </form>

                  <div className="search-body">
                    {!kbHasDocs ? (
                      <p className="faint">上传文档并等待解析完成后，可在这里测试检索效果。</p>
                    ) : null}
                    {kbHasDocs && searching ? <p className="faint">检索中…</p> : null}
                    {kbHasDocs && !searching && !searchResult ? (
                      <p className="faint">输入问题测试当前知识库的检索效果。</p>
                    ) : null}
                    {kbHasDocs && searchResult && !searchResult.hits.length && !searching ? (
                      <p className="faint">
                        没有检索到相关内容
                        {searchResult.dropped ? `（已过滤 ${searchResult.dropped} 条低分结果）` : ''}
                        ，可以换个说法，或调低 min_score。
                      </p>
                    ) : null}
                    {kbHasDocs && searchResult && searchResult.hits.length ? (
                      <>
                        <div className="row faint" style={{ fontSize: 12 }}>
                          <span>召回 {searchResult.recalled ?? searchResult.hits.length} 条</span>
                          {searchResult.dropped ? (
                            <>
                              <span>·</span>
                              <span>过滤 {searchResult.dropped} 条</span>
                            </>
                          ) : null}
                          <span>·</span>
                          <span>返回 {searchResult.returned ?? searchResult.hits.length} 条</span>
                          <span>·</span>
                          <span>知识库共 {searchResult.total_chunks} 个分块</span>
                          <span>·</span>
                          <span>{searchResult.latency_ms.toFixed(1)} ms</span>
                          {searchResult.rerank_applied ? (
                            <>
                              <span>·</span>
                              <span>已重排</span>
                            </>
                          ) : null}
                        </div>
                        {searchResult.rerank_warning ? (
                          <div className="notice">
                            rerank 未生效，已回退到混合检索：{searchResult.rerank_warning}
                          </div>
                        ) : null}
                        {searchResult.hits.map((hit, index) => {
                          const score =
                            typeof hit.scores?.rerank === 'number' ? hit.scores.rerank : hit.score;
                          return (
                            <div className="hit" key={hit.chunk_id}>
                              <div className="hit-head">
                                <span className="hit-rank">#{index + 1}</span>
                                <span className="hit-doc">{hit.doc_name}</span>
                                {hit.page ? <span className="pill">第 {hit.page} 页</span> : null}
                                {hit.tokens ? <span className="pill">{hit.tokens} tokens</span> : null}
                                <span className="hit-score">{Number(score).toFixed(3)}</span>
                              </div>
                              <div className="hit-text">{hit.text}</div>
                              {hit.context ? (
                                <details className="hit-context">
                                  <summary>父块上下文</summary>
                                  <div className="hit-text">{hit.context}</div>
                                </details>
                              ) : null}
                              <div className="hit-scores">
                                vector {(hit.scores?.vector ?? 0).toFixed(3)} · keyword{' '}
                                {(hit.scores?.keyword ?? 0).toFixed(2)}
                                {typeof hit.scores?.rerank === 'number'
                                  ? ` · rerank ${hit.scores.rerank.toFixed(3)}`
                                  : ''}{' '}
                                · {searchResult.filter_score || 'fused'} 过滤
                              </div>
                            </div>
                          );
                        })}
                      </>
                    ) : null}
                  </div>
                </div>
              ) : null}

              {chatMounted ? (
                <div className="chat-tab-panel" hidden={tab !== 'chat'}>
                  <ChatPanel
                    key={kb.id}
                    kb={kb}
                    config={config}
                    active={tab === 'chat'}
                    conversationId={convId}
                    onConversationChange={setConvId}
                    hasDocuments={kbHasDocs}
                    onGoDocs={() => setTab('docs')}
                    onOpenCitation={(citation) => void openCitation(citation)}
                  />
                </div>
              ) : null}
            </>
          )}
        </section>
      </div>

      {kbModal ? (
        <KbFormModal
          state={kbModal}
          onClose={() => setKbModal(null)}
          onSaved={(saved, created) => {
            setKbModal(null);
            if (created) {
              setKbs((current) => [saved, ...current]);
              setKbId(saved.id);
              setConvId(null);
            } else {
              setKbs((current) => current.map((item) => (item.id === saved.id ? saved : item)));
            }
            void refreshKbs();
          }}
        />
      ) : null}
      {chunkModal ? (
        <ChunkPreviewModal
          doc={chunkModal.doc}
          offset={chunkModal.offset}
          page={chunkModal.page}
          loading={chunkModal.loading}
          focusId={chunkModal.focusId}
          onClose={() => setChunkModal(null)}
          onPage={(offset) => void openChunks(chunkModal.doc, offset, chunkModal.focusId)}
        />
      ) : null}
      {dialog}
    </>
  );
}

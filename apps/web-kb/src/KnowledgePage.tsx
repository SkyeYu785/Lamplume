import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react';
import { createPortal } from 'react-dom';
import { ApiError, api, apiDownload, isAbortError } from '@shared/api';
import { UploadStatusPanel, useUploadQueue } from '@shared/upload';
import { useFileDrop } from '@shared/drop';
import ChatPanel from './ChatPanel';
import SearchPanel from './SearchPanel';
import type {
  ChunkDetail,
  ChunkPage,
  Citation,
  Config,
  DirectoryListing,
  DocumentFacets,
  DocumentOut,
  DocumentPage,
  DocumentStatusSnapshot,
  FolderAutoSyncInfo,
  FolderSource,
  FolderSyncJob,
  Health,
  KnowledgeBase,
  KnowledgeBaseImportResponse,
  RetrievalHit,
  VectorRebuildJob,
} from '@shared/types';
import {
  EmptyState,
  LinkText,
  Modal,
  Select,
  StatusPill,
  fmtBytes,
  fmtTime,
  useConfirm,
  useToast,
} from '@shared/ui';
import { Icon } from '@shared/icons';
import {
  ParseDetailsModal,
  acceptFromHealth,
  formatHint,
  qualitySummary,
} from '@shared/parse';

type DocStatusFilter = 'all' | 'ready' | 'busy' | 'failed' | 'cancelled';
type DocSourceFilter = 'all' | 'upload' | 'folder' | 'web';
type DocSort = 'updated_desc' | 'name_asc' | 'size_desc' | 'status';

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

function isDocCancellable(doc: DocumentOut): boolean {
  return doc.status === 'pending' || doc.status === 'processing';
}

function chunkDisabledReason(doc: DocumentOut): string {
  if (doc.status === 'pending' || doc.status === 'processing') {
    return '文档仍在解析中，完成后可查看分块';
  }
  if (doc.status === 'indexed') {
    return doc.error ? '向量索引同步失败，请先重新解析' : '向量索引同步中，完成后可查看分块';
  }
  if (doc.status === 'failed') return '文档解析失败，请先重新解析';
  if (doc.status === 'cancelled') return '文档已取消处理，请重新解析后再查看分块';
  return '文档尚未就绪，暂时无法查看分块';
}

const EMPTY_DOC_FACETS: DocumentFacets = {
  total: 0,
  ready: 0,
  busy: 0,
  failed: 0,
  cancelled: 0,
  outdated: 0,
  total_size: 0,
  exts: [],
};

function buildDocFilterParams(state: {
  query: string;
  status: DocStatusFilter;
  ext: string;
  source: DocSourceFilter;
}): URLSearchParams {
  const params = new URLSearchParams();
  const query = state.query.trim();
  if (query) params.set('q', query);
  if (state.status !== 'all') params.set('status', state.status);
  if (state.ext !== 'all') params.set('ext', state.ext);
  if (state.source !== 'all') params.set('source', state.source);
  return params;
}

const DOC_PAGE_SIZES = [20, 50, 100];
const BATCH_CONCURRENCY = 4;

/** Run async tasks with a small concurrency limit; returns indices that failed. */
async function runWithConcurrency<T>(
  items: T[],
  limit: number,
  task: (item: T, index: number) => Promise<void>,
): Promise<number[]> {
  const failed: number[] = [];
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const index = next;
      next += 1;
      try {
        await task(items[index], index);
      } catch {
        failed.push(index);
      }
    }
  });
  await Promise.all(workers);
  return failed;
}

function pageWindow(current: number, total: number): Array<number | 'ellipsis'> {
  if (total <= 7) return Array.from({ length: total }, (_, index) => index + 1);
  const pages: Array<number | 'ellipsis'> = [1];
  const start = Math.max(2, current - 1);
  const end = Math.min(total - 1, current + 1);
  if (start > 2) pages.push('ellipsis');
  for (let page = start; page <= end; page += 1) pages.push(page);
  if (end < total - 1) pages.push('ellipsis');
  pages.push(total);
  return pages;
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
      busy={saving}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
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
      <div className="field mb-0">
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
  query,
  page,
  loading,
  focusId,
  focusDetail,
  onClose,
  onPage,
  onSearch,
  onChunkUpdated,
}: {
  doc: DocumentOut;
  offset: number;
  query: string;
  page: ChunkPage | null;
  loading: boolean;
  focusId: string | null;
  focusDetail?: ChunkDetail | null;
  onClose: () => void;
  onPage: (offset: number) => void;
  onSearch: (query: string) => void;
  onChunkUpdated: (chunk: ChunkDetail) => void;
}) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const total = page?.total ?? 0;
  const hasPager = total > 20;
  const pageCount = Math.max(1, Math.ceil(total / 20));
  const currentPage = Math.floor(offset / 20) + 1;
  const [jump, setJump] = useState(String(currentPage));
  const [searchText, setSearchText] = useState(query);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState('');
  const [editOriginal, setEditOriginal] = useState('');
  const [savingId, setSavingId] = useState<string | null>(null);
  const focusRef = useRef<HTMLDivElement>(null);
  const [openingFile, setOpeningFile] = useState(false);
  const [showFullTable, setShowFullTable] = useState(false);
  const dirty = editingId !== null && editText !== editOriginal;
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const confirmingRef = useRef(false);

  const confirmDiscard = async (): Promise<boolean> => {
    if (!dirtyRef.current) return true;
    if (confirmingRef.current) return false;
    confirmingRef.current = true;
    try {
      return await confirm({
        title: '放弃未保存的修改？',
        message: '当前分块有尚未保存的修改，继续操作将丢弃这些修改。',
        confirmText: '放弃修改',
      });
    } finally {
      confirmingRef.current = false;
    }
  };

  const clearEdit = () => {
    setEditingId(null);
    setEditText('');
    setEditOriginal('');
  };

  const requestPage = async (nextOffset: number): Promise<boolean> => {
    if (nextOffset === offset) return true;
    if (!(await confirmDiscard())) return false;
    clearEdit();
    onPage(nextOffset);
    return true;
  };

  const requestSearch = async (value: string) => {
    const next = value.trim();
    if (next === query.trim()) {
      setSearchText(query);
      return;
    }
    if (!(await confirmDiscard())) {
      setSearchText(query);
      return;
    }
    clearEdit();
    onSearch(next);
  };

  const requestClose = async () => {
    if (!(await confirmDiscard())) return;
    clearEdit();
    onClose();
  };

  const startEdit = async (item: ChunkPage['items'][number]) => {
    if (editingId === item.id) return;
    if (!(await confirmDiscard())) return;
    setEditingId(item.id);
    setEditText(item.text);
    setEditOriginal(item.text);
  };

  const cancelEdit = async () => {
    if (!(await confirmDiscard())) return;
    clearEdit();
  };

  const openOriginalFile = async () => {
    setOpeningFile(true);
    try {
      const { blob } = await apiDownload(`/documents/${doc.id}/file`);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.target = '_blank';
      link.rel = 'noopener';
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setOpeningFile(false);
    }
  };

  const patchChunk = async (chunkId: string, payload: { text?: string; excluded?: boolean }) => {
    setSavingId(chunkId);
    try {
      const updated = await api<ChunkDetail>(`/chunks/${chunkId}`, {
        method: 'PATCH',
        json: payload,
      });
      onChunkUpdated(updated);
      return updated;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return null;
    } finally {
      setSavingId(null);
    }
  };

  const saveEdit = async (chunkId: string) => {
    const value = editText.trim();
    if (!value) {
      toast('分块内容不能为空', 'warn');
      return;
    }
    const updated = await patchChunk(chunkId, { text: value });
    if (updated) {
      clearEdit();
      toast('分块已更新并重新向量化', 'ok');
    }
  };

  const toggleExcluded = async (item: ChunkPage['items'][number]) => {
    const updated = await patchChunk(item.id, { excluded: !item.excluded });
    if (updated) {
      toast(updated.excluded ? '分块已停用，不参与检索' : '分块已启用并重新向量化', 'ok');
    }
  };

  useEffect(() => {
    setJump(String(currentPage));
    setShowFullTable(false);
  }, [currentPage, doc.id, query]);

  useEffect(() => {
    setSearchText(query);
  }, [query, doc.id]);

  useEffect(() => {
    if (loading || !focusId) return;
    focusRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [loading, focusId, page]);

  const submitJump = async (event: FormEvent) => {
    event.preventDefault();
    const parsed = Number(jump);
    if (!Number.isFinite(parsed) || parsed < 1) {
      setJump(String(currentPage));
      return;
    }
    const target = Math.min(pageCount, Math.max(1, Math.floor(parsed)));
    const ok = await requestPage((target - 1) * 20);
    setJump(ok ? String(target) : String(currentPage));
  };

  return (
    <>
      <Modal
        title={`分块预览 · ${doc.name}`}
        onClose={() => void requestClose()}
        width={760}
        busy={savingId !== null}
        footer={
          hasPager ? (
            <>
              <span className="muted pager-info">
                {loading
                  ? '加载中…'
                  : `${total ? offset + 1 : 0}–${Math.min(offset + 20, total)} / ${total}`}
              </span>
              <div className="pager-controls">
                <form className="pager-jump" onSubmit={(event) => void submitJump(event)}>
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
                  onClick={() => void requestPage(Math.max(0, offset - 20))}
                >
                  上一页
                </button>
                <button
                  type="button"
                  className="btn"
                  disabled={offset + 20 >= total || loading}
                  onClick={() => void requestPage(offset + 20)}
                >
                  下一页
                </button>
              </div>
            </>
          ) : undefined
        }
      >
        <div className="row modal-toolbar">
          <span className="muted">
            {loading && !page
              ? '正在加载分块…'
              : query.trim()
                ? `找到 ${total} 个分块`
                : `共 ${total} 个分块`}
          </span>
          <div className="row">
            <button
              type="button"
              className="btn sm"
              disabled={openingFile}
              onClick={() => void openOriginalFile()}
            >
              {openingFile ? '打开中…' : '打开原文件'}
            </button>
          </div>
        </div>
        <form
          className="doc-toolbar chunk-search"
          onSubmit={(event) => {
            event.preventDefault();
            void requestSearch(searchText);
          }}
        >
          <input
            type="search"
            className="doc-search"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            placeholder="搜索本文档分块内容…"
            aria-label="搜索分块"
            disabled={loading && !page}
          />
          {query.trim() ? (
            <button
              type="button"
              className="btn sm"
              disabled={loading}
              onClick={() => {
                setSearchText('');
                void requestSearch('');
              }}
            >
              清除
            </button>
          ) : null}
          <button
            type="submit"
            className="btn sm primary"
            disabled={loading || searchText.trim() === query.trim()}
          >
            搜索
          </button>
        </form>
        <div
          className={`search-body compact${loading && page ? ' is-loading' : ''}`}
          aria-busy={loading}
        >
          {loading && !page ? <p className="faint">加载分块…</p> : null}
        {page?.items.map((item) => {
          const editing = editingId === item.id;
          const saving = savingId === item.id;
          const itemMeta = item.meta || {};
          const rowStart = typeof itemMeta.row_start === 'number' ? itemMeta.row_start : null;
          const rowEnd = typeof itemMeta.row_end === 'number' ? itemMeta.row_end : null;
          const tableHeaders = Array.isArray(itemMeta.table_headers)
            ? itemMeta.table_headers.map((cell) => String(cell ?? ''))
            : [];
          const tableRows = Array.isArray(itemMeta.table_rows)
            ? (itemMeta.table_rows as unknown[][]).map((row) => row.map((cell) => String(cell ?? '')))
            : [];
          return (
            <div
              className={`hit ${item.id === focusId ? 'hit-focus' : ''} ${
                item.excluded ? 'hit-excluded' : ''
              }`}
              key={item.id}
              ref={item.id === focusId ? focusRef : undefined}
            >
              <div className="hit-head">
                <span className="hit-rank">#{item.ordinal + 1}</span>
                {item.page ? <span className="pill">第 {item.page} 页</span> : null}
                {itemMeta.table ? <span className="pill">{String(itemMeta.table)}</span> : null}
                {rowStart ? (
                  <span className="pill">
                    第 {rowStart}
                    {rowEnd && rowEnd !== rowStart ? `–${rowEnd}` : ''} 行
                  </span>
                ) : null}
                {item.excluded ? <span className="pill warn">已停用</span> : null}
                <span className="hit-score">{item.tokens || item.text.length} tokens</span>
                <span className="hit-actions">
                  {editing ? (
                    <>
                      <button
                        type="button"
                        className="link-btn"
                        disabled={saving}
                        onClick={() => void saveEdit(item.id)}
                      >
                        {saving ? '保存中…' : '保存'}
                      </button>
                      <button
                        type="button"
                        className="link-btn"
                        disabled={saving}
                        onClick={() => void cancelEdit()}
                      >
                        取消
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="link-btn"
                        disabled={saving}
                        onClick={() => void startEdit(item)}
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        className="link-btn"
                        disabled={saving}
                        onClick={() => void toggleExcluded(item)}
                      >
                        {item.excluded ? '启用' : '停用'}
                      </button>
                    </>
                  )}
                </span>
              </div>
              {editing ? (
                <div className="chunk-edit">
                  <textarea
                    value={editText}
                    onChange={(event) => setEditText(event.target.value)}
                    rows={Math.min(12, Math.max(4, editText.split('\n').length))}
                    maxLength={20000}
                    aria-label="编辑分块内容"
                  />
                </div>
              ) : tableHeaders.length && tableRows.length ? (
                <div className="table-wrap hit-table-wrap">
                  <table className="table hit-table">
                    <thead>
                      <tr>
                        {tableHeaders.map((cell, index) => (
                          <th key={index}>{cell || `列${index + 1}`}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {tableRows.map((row, rowIndex) => (
                        <tr key={rowIndex}>
                          {tableHeaders.map((_, cellIndex) => (
                            <td key={cellIndex}>{row[cellIndex] ?? ''}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="hit-text">
                  <LinkText text={item.text} />
                </div>
              )}
              {item.id === focusId && focusDetail?.context ? (
                <div className="hit-context">
                  <div className="row row-between">
                    <span className="faint">所在上下文</span>
                    {itemMeta.table ? (
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => setShowFullTable((value) => !value)}
                      >
                        {showFullTable ? '收起完整表格' : '查看完整表格'}
                      </button>
                    ) : null}
                  </div>
                  {showFullTable ? (
                    <pre className="hit-context-pre">{focusDetail.context}</pre>
                  ) : (
                    <div className="hit-text">
                      <LinkText text={focusDetail.context} />
                    </div>
                  )}
                </div>
              ) : null}
            </div>
          );
        })}
        {!loading && page && !page.items.length ? (
          <p className="faint">{query.trim() ? '没有匹配的分块' : '没有分块'}</p>
        ) : null}
        </div>
      </Modal>
      {dialog}
    </>
  );
}

function FolderPickerModal({
  initialPath,
  onPick,
  onClose,
}: {
  initialPath: string;
  onPick: (path: string) => void;
  onClose: () => void;
}) {
  const toast = useToast();
  const [listing, setListing] = useState<DirectoryListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const requestId = useRef(0);

  const browse = useCallback(
    async (target: string, options?: { silent?: boolean }) => {
      const id = ++requestId.current;
      setLoading(true);
      setError('');
      try {
        const query = target ? `?path=${encodeURIComponent(target)}` : '';
        const next = await api<DirectoryListing>(`/fs/directories${query}`);
        if (id !== requestId.current) return false;
        setListing(next);
        return true;
      } catch (err) {
        if (id === requestId.current) {
          const message = err instanceof Error ? err.message : String(err);
          setError(message);
          if (!options?.silent) toast(message, 'err');
        }
        return false;
      } finally {
        if (id === requestId.current) setLoading(false);
      }
    },
    [toast],
  );

  const loadInitial = useCallback(async () => {
    const start = initialPath.trim();
    if (start && (await browse(start, { silent: true }))) return;
    await browse('');
  }, [browse, initialPath]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  return (
    <Modal
      title="选择文件夹"
      onClose={onClose}
      width={620}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={!listing || loading}
            onClick={() => listing && onPick(listing.path)}
          >
            选择当前文件夹
          </button>
        </>
      }
    >
      <div className="folder-picker-bar">
        <div className="folder-picker-current mono" title={listing?.path}>
          {loading ? '加载中…' : listing?.path ?? '无法读取文件夹'}
        </div>
        <div className="folder-picker-actions">
          <button
            type="button"
            className="btn sm"
            disabled={loading || !listing}
            onClick={() => listing && void browse(listing.home)}
          >
            主目录
          </button>
          <button
            type="button"
            className="btn sm"
            disabled={loading || !listing?.parent}
            onClick={() => listing?.parent && void browse(listing.parent)}
          >
            上一级
          </button>
        </div>
      </div>
      {listing && listing.roots.length > 1 ? (
        <div className="folder-picker-roots">
          {listing.roots.map((root) => (
            <button
              key={root.path}
              type="button"
              className={`folder-chip ${listing.path === root.path ? 'is-active' : ''}`}
              disabled={loading}
              onClick={() => void browse(root.path)}
            >
              {root.name}
            </button>
          ))}
        </div>
      ) : null}
      <div className="folder-picker-list" role="listbox" aria-label="子文件夹">
        {!listing && error ? (
          <div className="folder-picker-error">
            <p className="faint">{error}</p>
            <button type="button" className="btn sm" onClick={() => void loadInitial()}>
              重试
            </button>
          </div>
        ) : !listing ? (
          <p className="faint">加载中…</p>
        ) : !listing.directories.length ? (
          <p className="faint">没有子文件夹，可直接选择当前文件夹</p>
        ) : (
          listing.directories.map((entry) => (
            <button
              key={entry.path}
              type="button"
              role="option"
              aria-selected={false}
              className="folder-picker-row"
              disabled={loading}
              title={entry.path}
              onClick={() => void browse(entry.path)}
            >
              <Icon name="folder" size={16} className="folder-picker-icon" />
              <span className="folder-picker-name">{entry.name}</span>
            </button>
          ))
        )}
        {listing?.truncated ? (
          <p className="faint">仅显示前 500 个子文件夹，可手动输入路径</p>
        ) : null}
      </div>
    </Modal>
  );
}

function isSyncJobActive(job: FolderSyncJob | null | undefined): boolean {
  return job?.status === 'queued' || job?.status === 'running';
}

function isAutoSyncTrigger(trigger: FolderSyncJob['trigger']): boolean {
  return trigger === 'startup' || trigger === 'scheduled' || trigger === 'watch';
}

function autoTriggerLabel(trigger: FolderSyncJob['trigger']): string {
  if (trigger === 'startup') return '启动';
  if (trigger === 'scheduled') return '定时';
  if (trigger === 'watch') return '监听';
  return '手动';
}

function FolderSourcesModal({
  kb,
  onClose,
  onChanged,
}: {
  kb: KnowledgeBase;
  onClose: () => void;
  onChanged: () => void;
}) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [items, setItems] = useState<FolderSource[]>([]);
  const [jobs, setJobs] = useState<Record<string, FolderSyncJob>>({});
  const [autoSync, setAutoSync] = useState<FolderAutoSyncInfo>({
    enabled: true,
    interval_minutes: 15,
  });
  const [loading, setLoading] = useState(true);
  const [path, setPath] = useState('');
  const [adding, setAdding] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const jobsRef = useRef<Record<string, FolderSyncJob>>({});

  const applyJob = useCallback((job: FolderSyncJob) => {
    jobsRef.current = { ...jobsRef.current, [job.source_id]: job };
    setJobs(jobsRef.current);
  }, []);

  const load = useCallback(async (quiet = false) => {
    try {
      const [list, autoInfo] = await Promise.all([
        api<FolderSource[]>(`/knowledge-bases/${kb.id}/sources`),
        api<FolderAutoSyncInfo>('/sources/auto-sync').catch(() => null),
      ]);
      setItems(list);
      if (autoInfo) setAutoSync(autoInfo);
      const results = await Promise.allSettled(
        list.map((source) => api<FolderSyncJob>(`/sources/${source.id}/sync`)),
      );
      const ids = new Set(list.map((source) => source.id));
      const merged: Record<string, FolderSyncJob> = {};
      for (const [sourceId, job] of Object.entries(jobsRef.current)) {
        if (ids.has(sourceId)) merged[sourceId] = job;
      }
      for (const result of results) {
        if (result.status === 'fulfilled') merged[result.value.source_id] = result.value;
      }
      jobsRef.current = merged;
      setJobs(merged);
    } catch (error) {
      if (!quiet) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    } finally {
      setLoading(false);
    }
  }, [kb.id, toast]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadRef = useRef(load);
  loadRef.current = load;
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;

  useEffect(() => {
    const timer = window.setInterval(() => {
      void loadRef.current(true);
    }, 15000);
    return () => window.clearInterval(timer);
  }, []);

  const intervalMinutes = autoSync.interval_minutes || 15;
  const autoSyncEnabled = autoSync.enabled;

  const activeKey = Object.values(jobs)
    .filter((job) => isSyncJobActive(job))
    .map((job) => job.source_id)
    .sort()
    .join(',');

  useEffect(() => {
    if (!activeKey) return;
    const sourceIds = activeKey.split(',');
    let disposed = false;
    let timer: number | undefined;
    const poll = async () => {
      const results = await Promise.allSettled(
        sourceIds.map((sourceId) => api<FolderSyncJob>(`/sources/${sourceId}/sync`)),
      );
      if (disposed) return;
      const completed: FolderSyncJob[] = [];
      for (const result of results) {
        if (result.status !== 'fulfilled') continue;
        const job = result.value;
        const before = jobsRef.current[job.source_id];
        applyJob(job);
        if (isSyncJobActive(before) && !isSyncJobActive(job)) completed.push(job);
      }
      if (completed.length) {
        for (const job of completed) {
          const auto = isAutoSyncTrigger(job.trigger);
          if (job.status === 'done') {
            const changed = job.added + job.updated + job.removed > 0;
            if (auto && !changed && job.errors.length === 0) {
              // Background scans with nothing to do stay silent.
              continue;
            }
            const summary = `新增 ${job.added}，更新 ${job.updated}，移除 ${job.removed}，跳过 ${job.skipped}`;
            const prefix = auto ? `自动同步（${autoTriggerLabel(job.trigger)}）完成` : '同步完成';
            toast(
              job.errors.length
                ? `${prefix}：${summary}；${job.errors.length} 个文件出错，可展开查看详情`
                : `${prefix}：${summary}`,
              job.errors.length ? 'warn' : 'ok',
            );
          } else if (job.status === 'failed') {
            const prefix = auto ? `自动同步（${autoTriggerLabel(job.trigger)}）失败` : '同步失败';
            toast(`${prefix}：${job.error || '未知错误'}`, 'err');
          } else if (job.status === 'cancelled') {
            toast('已取消同步', 'warn');
          }
        }
        await loadRef.current(true);
        onChangedRef.current();
      }
      if (!disposed) {
        timer = window.setTimeout(() => void poll(), 900);
      }
    };
    timer = window.setTimeout(() => void poll(), 600);
    return () => {
      disposed = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [activeKey, applyJob, toast]);

  const add = async () => {
    const value = path.trim();
    if (!value) {
      toast('请输入文件夹路径', 'warn');
      return;
    }
    setAdding(true);
    try {
      await api<FolderSource>(`/knowledge-bases/${kb.id}/sources`, {
        method: 'POST',
        json: { path: value },
      });
      setPath('');
      toast('文件夹已添加，正在同步文档', 'ok');
      await load();
      onChanged();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setAdding(false);
    }
  };

  const sync = async (source: FolderSource) => {
    try {
      const job = await api<FolderSyncJob>(`/sources/${source.id}/sync-jobs`, {
        method: 'POST',
      });
      applyJob(job);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        const latest = await api<FolderSyncJob>(`/sources/${source.id}/sync`).catch(() => null);
        if (latest) applyJob(latest);
        toast('该文件夹正在同步中，请等待完成或取消', 'warn');
      } else {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }
  };

  const cancelSync = async (source: FolderSource) => {
    setCancellingId(source.id);
    try {
      const job = await api<FolderSyncJob>(`/sources/${source.id}/sync/cancel`, {
        method: 'POST',
      });
      applyJob(job);
      if (job.status === 'cancelled') {
        toast('已取消同步', 'ok');
        await load();
        onChanged();
      } else {
        toast('正在取消同步…', 'ok');
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setCancellingId(null);
    }
  };

  const toggleEnabled = async (source: FolderSource, enabled: boolean) => {
    setTogglingId(source.id);
    try {
      const updated = await api<FolderSource>(`/sources/${source.id}`, {
        method: 'PATCH',
        json: { enabled },
      });
      setItems((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      toast(
        enabled
          ? `已启用自动同步（启动时 + 每 ${intervalMinutes} 分钟检查）`
          : '已停用自动同步',
        'ok',
      );
      window.setTimeout(() => void loadRef.current(true), 600);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setTogglingId(null);
    }
  };

  const remove = async (source: FolderSource) => {
    const ok = await confirm({
      title: '移除文件夹同步',
      message: `移除「${source.name || source.path}」会同时删除通过该文件夹同步的 ${source.document_count} 篇文档，确定吗？`,
    });
    if (!ok) return;
    try {
      await api(`/sources/${source.id}`, { method: 'DELETE' });
      toast('已移除文件夹同步', 'ok');
      await load();
      onChanged();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  return (
    <Modal
      title={`文件夹同步 · ${kb.name}`}
      onClose={onClose}
      width={720}
      busy={adding}
      footer={
        <button type="button" className="btn" disabled={adding} onClick={onClose}>
          关闭
        </button>
      }
    >
      <p className="muted modal-hint">
        添加本地文件夹后，灯翎会递归扫描支持格式的文件并增量同步；点击同步会在后台执行并显示进度，可随时取消；可展开查看全部错误详情。
        {autoSyncEnabled
          ? `勾选「自动同步」后，应用启动时会自动同步一次，运行期间每 ${intervalMinutes} 分钟自动检查（应用关闭后不会同步）。`
          : '当前服务端已关闭自动同步调度，仅手动同步生效。'}
      </p>
      <form
        className="source-add"
        onSubmit={(event) => {
          event.preventDefault();
          void add();
        }}
      >
        <input
          type="text"
          value={path}
          onChange={(event) => setPath(event.target.value)}
          placeholder="输入文件夹绝对路径，或点击右侧选择"
          aria-label="文件夹路径"
          autoFocus
        />
        <button type="button" className="btn" onClick={() => setPickerOpen(true)}>
          选择文件夹
        </button>
        <button type="submit" className="btn primary" disabled={adding}>
          {adding ? '添加中…' : '添加文件夹'}
        </button>
      </form>
      {loading ? (
        <p className="faint">加载同步来源…</p>
      ) : !items.length ? (
        <p className="faint">还没有同步文件夹</p>
      ) : (
        <div className="source-list">
          {items.map((source) => {
            const job = jobs[source.id];
            const active = isSyncJobActive(job);
            const cancelling = cancellingId === source.id || Boolean(job?.cancel_requested);
            return (
              <div
                className={`source-row${source.enabled ? '' : ' is-disabled'}`}
                key={source.id}
              >
                <div className="source-main">
                  <div className="source-name">
                    {source.name || source.path}
                    {!source.enabled ? <span className="pill">已停用</span> : null}
                  </div>
                  <div className="source-path mono">{source.path}</div>
                  <div className="source-meta muted">
                    {source.document_count} 篇文档 ·{' '}
                    {source.last_scan_at
                      ? `上次同步 ${fmtTime(source.last_scan_at)}`
                      : '尚未同步'}
                  </div>
                  {source.enabled && autoSyncEnabled && !active ? (
                    <div className="source-meta muted">
                      自动同步：每 {intervalMinutes} 分钟检查
                      {source.next_scan_at ? ` · 下次 ${fmtTime(source.next_scan_at)}` : ''}
                    </div>
                  ) : null}
                  {source.enabled && !autoSyncEnabled ? (
                    <div className="source-meta muted">
                      自动同步已由服务端停用，仅手动同步生效
                    </div>
                  ) : null}
                  {active && job ? (
                    <div
                      className="source-progress"
                      role="progressbar"
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={job.progress}
                    >
                      <div className="doc-progress-track">
                        <span style={{ width: `${Math.min(100, job.progress)}%` }} />
                      </div>
                      <span className="faint">
                        {isAutoSyncTrigger(job.trigger) ? '自动同步 · ' : ''}
                        {job.cancel_requested
                          ? '正在取消…'
                          : job.status === 'queued'
                            ? '排队等待同步…'
                            : job.stage === 'processing'
                              ? `正在处理文档 ${job.processing_done}/${job.processing_total}（${job.progress}%）`
                              : job.total > 0
                                ? `正在扫描 ${job.processed}/${job.total}（${job.progress}%）`
                                : '正在扫描文件夹…'}
                      </span>
                    </div>
                  ) : null}
                  {!active && job && job.status === 'done' ? (
                    <div className="source-meta muted">
                      {isAutoSyncTrigger(job.trigger)
                        ? `上次自动同步（${autoTriggerLabel(job.trigger)}）：`
                        : '上次同步：'}
                      新增 {job.added}，更新 {job.updated}，移除 {job.removed}，跳过{' '}
                      {job.skipped}
                    </div>
                  ) : null}
                  {!active && job && job.status === 'failed' ? (
                    <div className="err-text source-error-line">
                      同步失败：{job.error || '未知错误'}
                    </div>
                  ) : null}
                  {!active && job && job.status === 'cancelled' ? (
                    <div className="warn-text source-error-line">
                      同步已取消（已处理 {job.processed}/{job.total}）
                    </div>
                  ) : null}
                  {job && job.errors.length ? (
                    <details className="source-errors">
                      <summary>查看全部 {job.errors.length} 条同步错误</summary>
                      <ul>
                        {job.errors.map((message, index) => (
                          <li key={`${index}-${message}`}>{message}</li>
                        ))}
                      </ul>
                    </details>
                  ) : null}
                </div>
                <div className="source-row-actions">
                  <label
                    className="source-toggle"
                    title={
                      autoSyncEnabled
                        ? `启用后在应用启动时及运行期间每 ${intervalMinutes} 分钟自动同步该文件夹（应用关闭后不会同步）`
                        : '服务端已停用自动同步调度'
                    }
                  >
                    <input
                      type="checkbox"
                      checked={source.enabled}
                      disabled={togglingId === source.id}
                      onChange={(event) => void toggleEnabled(source, event.target.checked)}
                    />
                    <span>自动同步</span>
                  </label>
                  {active ? (
                    <button
                      type="button"
                      className="btn sm"
                      disabled={cancelling}
                      onClick={() => void cancelSync(source)}
                    >
                      {cancelling ? '取消中…' : '取消同步'}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn sm"
                      onClick={() => void sync(source)}
                    >
                      同步
                    </button>
                  )}
                  <button
                    type="button"
                    className="link-btn danger"
                    disabled={active}
                    onClick={() => void remove(source)}
                  >
                    移除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
      {dialog}
      {pickerOpen ? (
        <FolderPickerModal
          initialPath={path}
          onPick={(picked) => {
            setPath(picked);
            setPickerOpen(false);
          }}
          onClose={() => setPickerOpen(false)}
        />
      ) : null}
    </Modal>
  );
}

function UrlImportModal({
  kb,
  onClose,
  onDone,
}: {
  kb: KnowledgeBase;
  onClose: () => void;
  onDone: () => void;
}) {
  const toast = useToast();
  const [url, setUrl] = useState('');
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);

  const submit = async () => {
    const value = url.trim();
    if (!value) {
      toast('请输入网页地址', 'warn');
      return;
    }
    setSaving(true);
    try {
      await api<DocumentOut>(`/knowledge-bases/${kb.id}/import-url`, {
        method: 'POST',
        json: { url: value, name: name.trim() },
      });
      toast('已抓取网页，正在解析入库', 'ok');
      onDone();
      onClose();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={`导入网页 · ${kb.name}`}
      onClose={onClose}
      width={560}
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
            onClick={() => void submit()}
          >
            {saving ? '抓取中…' : '导入网页'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="url-import-url">网页地址</label>
        <input
          id="url-import-url"
          type="url"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          placeholder="https://example.com/article"
          autoFocus
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit();
          }}
        />
      </div>
      <div className="field mb-0">
        <label htmlFor="url-import-name">标题（可选）</label>
        <input
          id="url-import-name"
          type="text"
          value={name}
          maxLength={200}
          onChange={(event) => setName(event.target.value)}
          placeholder="不填写则使用网页标题"
        />
      </div>
    </Modal>
  );
}

function docWarnings(doc: DocumentOut): string[] {
  const quality = doc.quality || {};
  const items: string[] = [];
  if (doc.parser_outdated) items.push('由旧版解析器处理，建议重新解析');
  if (quality.empty_pages) items.push(`空页 ${quality.empty_pages}`);
  if (quality.bad_chars) items.push(`异常字符 ${quality.bad_chars}`);
  if (Array.isArray(quality.warnings)) items.push(...quality.warnings);
  return items;
}

type MenuAnchor = { top: number; right: number; bottom: number; left: number };

function DocRowMenu({
  doc,
  anchor,
  batchBusy,
  rebuilding,
  onClose,
  onDetails,
  onReindex,
  onDelete,
}: {
  doc: DocumentOut;
  anchor: MenuAnchor;
  batchBusy: boolean;
  rebuilding: boolean;
  onClose: (restoreFocus?: boolean) => void;
  onDetails: () => void;
  onReindex: () => void;
  onDelete: () => void;
}) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const busy = isDocBusy(doc);
  const reindexDisabled = busy || batchBusy || rebuilding;
  const deleteDisabled = batchBusy || rebuilding;

  useLayoutEffect(() => {
    const menu = menuRef.current;
    if (!menu) return;
    const rect = menu.getBoundingClientRect();
    const gap = 6;
    const margin = 8;
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const spaceBelow = viewportHeight - anchor.bottom;
    const spaceAbove = anchor.top;
    let top = anchor.bottom + gap;
    if (top + rect.height > viewportHeight - margin && spaceAbove >= rect.height + gap) {
      top = anchor.top - rect.height - gap;
    }
    top = Math.max(margin, Math.min(top, viewportHeight - rect.height - margin));
    const left = Math.max(
      margin,
      Math.min(anchor.right - rect.width, viewportWidth - rect.width - margin),
    );
    setPosition({ top, left });
  }, [anchor, reindexDisabled, deleteDisabled]);

  useEffect(() => {
    const menu = menuRef.current;
    if (!menu) return;
    const first = menu.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)');
    first?.focus({ preventScroll: true });
  }, []);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const menu = menuRef.current;
    if (!menu) return;
    const items = Array.from(
      menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
    );
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      onClose(true);
      return;
    }
    if (event.key === 'Tab') {
      event.preventDefault();
      onClose(true);
      return;
    }
    if (!items.length) return;
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      items[current < 0 ? 0 : (current + 1) % items.length]?.focus({ preventScroll: true });
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      items[current < 0 ? items.length - 1 : (current - 1 + items.length) % items.length]?.focus({
        preventScroll: true,
      });
    } else if (event.key === 'Home') {
      event.preventDefault();
      items[0]?.focus({ preventScroll: true });
    } else if (event.key === 'End') {
      event.preventDefault();
      items[items.length - 1]?.focus({ preventScroll: true });
    }
  };

  return createPortal(
    <div
      ref={menuRef}
      className="more-menu doc-row-menu"
      role="menu"
      aria-label={`文档操作：${doc.name}`}
      style={{
        position: 'fixed',
        top: position?.top ?? 0,
        left: position?.left ?? 0,
        right: 'auto',
        visibility: position ? 'visible' : 'hidden',
      }}
      onKeyDown={onKeyDown}
    >
      <button type="button" role="menuitem" className="more-item" onClick={onDetails}>
        解析详情
      </button>
      <button
        type="button"
        role="menuitem"
        className="more-item"
        disabled={reindexDisabled}
        title={
          rebuilding
            ? '向量索引重建进行中，暂不能重新解析文档'
            : busy
              ? '文档正在处理中，完成或取消后再重新解析'
              : '重新读取原文件、重新分块并重算向量；分块 ID 会变化，基于旧分块的引用将失效'
        }
        onClick={onReindex}
      >
        重新解析
      </button>
      <div className="more-sep" />
      <button
        type="button"
        role="menuitem"
        className="more-item danger"
        disabled={deleteDisabled}
        title={
          rebuilding
            ? '向量索引重建进行中，暂不能删除文档'
            : '删除文档及其分块与向量数据'
        }
        onClick={onDelete}
      >
        删除
      </button>
    </div>,
    document.body,
  );
}

export default function KnowledgePage({ config, health }: { config: Config; health: Health | null }) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [kbId, setKbId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [docFacets, setDocFacets] = useState<DocumentFacets>(EMPTY_DOC_FACETS);
  const [docTotal, setDocTotal] = useState(0);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsRefreshing, setDocsRefreshing] = useState(false);
  const [docsReadyKbId, setDocsReadyKbId] = useState<string | null>(null);
  const [cancellingIds, setCancellingIds] = useState<Set<string>>(() => new Set());
  const [initialHash] = useState(readHash);
  const [tab, setTab] = useState<KbTab>(() => initialHash.tab ?? 'docs');
  const [convId, setConvId] = useState<string | null>(() => initialHash.conv ?? null);
  const [chatMounted, setChatMounted] = useState(() => initialHash.tab === 'chat');
  const [searchMounted, setSearchMounted] = useState(() => initialHash.tab === 'search');
  const [actionsOpen, setActionsOpen] = useState(false);
  const uploadQueue = useUploadQueue();
  const uploading = uploadQueue.state.active;
  const [kbModal, setKbModal] = useState<KbFormState | null>(null);
  const [chunkModal, setChunkModal] = useState<{
    doc: DocumentOut;
    offset: number;
    query: string;
    page: ChunkPage | null;
    loading: boolean;
    focusId: string | null;
    focusDetail?: ChunkDetail | null;
  } | null>(null);
  const [detailDoc, setDetailDoc] = useState<DocumentOut | null>(null);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [urlOpen, setUrlOpen] = useState(false);
  const [importingKb, setImportingKb] = useState(false);
  const importInputRef = useRef<HTMLInputElement>(null);
  const [docQuery, setDocQuery] = useState('');
  const [debouncedDocQuery, setDebouncedDocQuery] = useState('');
  const [docStatus, setDocStatus] = useState<DocStatusFilter>('all');
  const [docExt, setDocExt] = useState('all');
  const [docSource, setDocSource] = useState<DocSourceFilter>('all');
  const [docSort, setDocSort] = useState<DocSort>('updated_desc');
  const [docPage, setDocPage] = useState(1);
  const [docPageSize, setDocPageSize] = useState(DOC_PAGE_SIZES[0]);
  const [selectedDocIds, setSelectedDocIds] = useState<Set<string>>(() => new Set());
  const [batchMode, setBatchMode] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [rebuilding, setRebuilding] = useState(false);
  const [rebuildJob, setRebuildJob] = useState<VectorRebuildJob | null>(null);
  const { dragging, dropzoneHandlers } = useFileDrop({
    disabled: rebuilding,
    onDrop: (files) => void uploadFiles(files),
    onDisabledDrop: () => toast('向量索引重建中，暂不能上传文档', 'warn'),
  });
  const [kbQuery, setKbQuery] = useState('');
  const [docMenu, setDocMenu] = useState<{
    doc: DocumentOut;
    anchor: MenuAnchor;
    trigger: HTMLButtonElement;
  } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const docTableRef = useRef<HTMLDivElement>(null);
  const actionsRef = useRef<HTMLDivElement>(null);
  const rebuildTimerRef = useRef<number | null>(null);
  const rebuildGenerationRef = useRef(0);
  const kbIdRef = useRef<string | null>(kbId);
  kbIdRef.current = kbId;
  const docsRef = useRef<DocumentOut[]>(docs);
  docsRef.current = docs;
  const facetsRef = useRef<DocumentFacets>(docFacets);
  facetsRef.current = docFacets;
  const docsRequestIdRef = useRef(0);
  const docsAbortRef = useRef<AbortController | null>(null);
  const cancellingIdsRef = useRef<Set<string>>(new Set());
  const loadDocsRef = useRef<
    ((options?: { silent?: boolean }) => Promise<DocumentPage | null>) | null
  >(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedDocQuery(docQuery.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [docQuery]);

  useEffect(
    () => () => {
      docsRequestIdRef.current += 1;
      docsAbortRef.current?.abort();
    },
    [],
  );

  const stopRebuildPolling = useCallback(() => {
    rebuildGenerationRef.current += 1;
    if (rebuildTimerRef.current !== null) {
      window.clearTimeout(rebuildTimerRef.current);
      rebuildTimerRef.current = null;
    }
    setRebuilding(false);
  }, []);

  useEffect(
    () => () => {
      rebuildGenerationRef.current += 1;
      if (rebuildTimerRef.current !== null) {
        window.clearTimeout(rebuildTimerRef.current);
        rebuildTimerRef.current = null;
      }
    },
    [],
  );

  const refreshAfterRebuild = useCallback(async (targetKbId: string) => {
    try {
      const list = await api<KnowledgeBase[]>('/knowledge-bases');
      if (kbIdRef.current !== targetKbId) return;
      setKbs(list);
      await loadDocsRef.current?.({ silent: true });
    } catch {
      // Best effort: the list can also be refreshed by the document poller.
    }
  }, []);

  const startRebuildPolling = useCallback(
    (targetKbId: string) => {
      rebuildGenerationRef.current += 1;
      const generation = rebuildGenerationRef.current;
      if (rebuildTimerRef.current !== null) {
        window.clearTimeout(rebuildTimerRef.current);
        rebuildTimerRef.current = null;
      }
      let failures = 0;
      setRebuilding(true);
      const poll = async () => {
        rebuildTimerRef.current = null;
        if (generation !== rebuildGenerationRef.current || kbIdRef.current !== targetKbId) return;
        try {
          const job = await api<VectorRebuildJob>(
            `/knowledge-bases/${targetKbId}/rebuild-vectors`,
          );
          if (generation !== rebuildGenerationRef.current || kbIdRef.current !== targetKbId) {
            return;
          }
          failures = 0;
          setRebuildJob(job);
          if (job.active) {
            setRebuilding(true);
            rebuildTimerRef.current = window.setTimeout(() => void poll(), 900);
            return;
          }
          stopRebuildPolling();
          await refreshAfterRebuild(targetKbId);
          if (kbIdRef.current !== targetKbId) return;
          if (job.status === 'done') {
            if (job.failed_count > 0 || job.errors.length) {
              toast(
                `向量索引重建完成，${
                  job.failed_count || job.errors.length
                } 个文档失败，可在文档列表查看错误详情`,
                'warn',
              );
            } else {
              toast('向量索引重建完成，索引已刷新', 'ok');
            }
          } else if (job.status === 'failed') {
            toast(`向量索引重建失败：${job.error || '未知错误'}`, 'err');
          } else {
            toast('向量索引重建结束', 'warn');
          }
        } catch (error) {
          if (generation !== rebuildGenerationRef.current || kbIdRef.current !== targetKbId) {
            return;
          }
          failures += 1;
          if (failures >= 5) {
            stopRebuildPolling();
            toast(
              `无法获取向量索引重建状态：${
                error instanceof Error ? error.message : String(error)
              }`,
              'err',
            );
            return;
          }
          rebuildTimerRef.current = window.setTimeout(
            () => void poll(),
            Math.min(1000 * failures, 4000),
          );
        }
      };
      void poll();
    },
    [refreshAfterRebuild, stopRebuildPolling, toast],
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

  const loadDocs = useCallback(
    async (options: { silent?: boolean } = {}): Promise<DocumentPage | null> => {
      if (!kbId) return null;
      const requestId = ++docsRequestIdRef.current;
      docsAbortRef.current?.abort();
      const controller = new AbortController();
      docsAbortRef.current = controller;
      const params = buildDocFilterParams({
        query: debouncedDocQuery,
        status: docStatus,
        ext: docExt,
        source: docSource,
      });
      params.set('page', String(docPage));
      params.set('page_size', String(docPageSize));
      params.set('sort', docSort);
      try {
        const response = await api<DocumentPage>(
          `/knowledge-bases/${kbId}/documents/page?${params.toString()}`,
          { signal: controller.signal },
        );
        if (requestId !== docsRequestIdRef.current) return null;
        docsRef.current = response.items;
        facetsRef.current = response.facets;
        setDocs(response.items);
        setDocTotal(response.total);
        setDocFacets(response.facets);
        if (response.page !== docPage) setDocPage(response.page);
        return response;
      } catch (error) {
        if (isAbortError(error) || requestId !== docsRequestIdRef.current) return null;
        if (!options.silent) {
          toast(error instanceof Error ? error.message : String(error), 'err');
        }
        return null;
      } finally {
        if (docsAbortRef.current === controller) docsAbortRef.current = null;
      }
    },
    [
      kbId,
      debouncedDocQuery,
      docStatus,
      docExt,
      docSource,
      docSort,
      docPage,
      docPageSize,
      toast,
    ],
  );
  loadDocsRef.current = loadDocs;

  useEffect(() => {
    setDocs([]);
    setDocFacets(EMPTY_DOC_FACETS);
    setDocTotal(0);
    setDocsReadyKbId(null);
    cancellingIdsRef.current = new Set();
    setCancellingIds(new Set());
    setDocsRefreshing(false);
    docsAbortRef.current?.abort();
    docsRequestIdRef.current += 1;
    setDocQuery('');
    setDebouncedDocQuery('');
    setDocStatus('all');
    setDocExt('all');
    setDocSource('all');
    setDocSort('updated_desc');
    setDocPage(1);
    setSelectedDocIds(new Set());
    setBatchMode(false);
    setBatchBusy(false);
    stopRebuildPolling();
    setRebuildJob(null);
    uploadQueue.cancel();
    setChunkModal(null);
    setDocMenu(null);
    setSourcesOpen(false);
    setUrlOpen(false);
    if (!kbId) return;
    let cancelled = false;
    setDocsReadyKbId(kbId);
    api<VectorRebuildJob>(`/knowledge-bases/${kbId}/rebuild-vectors`)
      .then((job) => {
        if (cancelled) return;
        setRebuildJob(job.status === 'idle' ? null : job);
        if (job.active) startRebuildPolling(kbId);
      })
      .catch(() => {
        // Non-critical: the user can still trigger a rebuild manually.
      });
    return () => {
      cancelled = true;
    };
  }, [kbId, startRebuildPolling, stopRebuildPolling, toast, uploadQueue.cancel]);

  useEffect(() => {
    if (!kbId || docsReadyKbId !== kbId) return;
    let active = true;
    setDocsLoading(true);
    void loadDocs().finally(() => {
      if (active) setDocsLoading(false);
    });
    return () => {
      active = false;
    };
  }, [
    kbId,
    docsReadyKbId,
    debouncedDocQuery,
    docStatus,
    docExt,
    docSource,
    docSort,
    docPage,
    docPageSize,
    loadDocs,
  ]);

  const hasBusyDocs = docFacets.busy > 0;

  useEffect(() => {
    if (!hasBusyDocs || !kbId) return;
    let cancelled = false;
    let timer: number | null = null;
    const controller = new AbortController();
    const schedule = (delay: number) => {
      timer = window.setTimeout(() => void tick(), delay);
    };
    const tick = async () => {
      if (cancelled) return;
      if (document.visibilityState === 'hidden') {
        schedule(1500);
        return;
      }
      const targetKbId = kbId;
      const params = new URLSearchParams();
      docsRef.current.forEach((doc) => params.append('ids', doc.id));
      const suffix = params.toString() ? `?${params.toString()}` : '';
      try {
        const snapshot = await api<DocumentStatusSnapshot>(
          `/knowledge-bases/${targetKbId}/documents/status${suffix}`,
          { signal: controller.signal },
        );
        if (cancelled || kbIdRef.current !== targetKbId) return;
        const patches = new Map(snapshot.items.map((item) => [item.id, item]));
        const currentDocs = docsRef.current;
        let statusChanged = false;
        let changed = false;
        const nextDocs = currentDocs.map((doc) => {
          const patch = patches.get(doc.id);
          if (!patch) return doc;
          if (patch.status !== doc.status || isDocFailed(doc) !== (
            patch.status === 'failed' || (patch.status === 'indexed' && Boolean(patch.error))
          )) {
            statusChanged = true;
          }
          if (
            doc.status === patch.status &&
            (doc.error ?? null) === (patch.error ?? null) &&
            doc.chunk_count === patch.chunk_count &&
            (doc.progress ?? 0) === patch.progress &&
            (doc.stage ?? '') === patch.stage &&
            (doc.parser_version ?? '') === patch.parser_version &&
            Boolean(doc.parser_outdated) === patch.parser_outdated &&
            doc.updated_at === patch.updated_at
          ) {
            return doc;
          }
          changed = true;
          return { ...doc, ...patch };
        });
        if (changed) {
          docsRef.current = nextDocs;
          setDocs(nextDocs);
        }
        const previous = facetsRef.current;
        const membershipChanged =
          previous.total !== snapshot.facets.total ||
          previous.ready !== snapshot.facets.ready ||
          previous.busy !== snapshot.facets.busy ||
          previous.failed !== snapshot.facets.failed ||
          previous.cancelled !== snapshot.facets.cancelled ||
          previous.outdated !== snapshot.facets.outdated;
        const facetsChanged =
          membershipChanged ||
          previous.total_size !== snapshot.facets.total_size ||
          previous.exts.join('\u0000') !== snapshot.facets.exts.join('\u0000');
        if (facetsChanged) {
          facetsRef.current = snapshot.facets;
          setDocFacets(snapshot.facets);
        }
        if (membershipChanged || statusChanged) {
          await loadDocsRef.current?.({ silent: true });
        }
        if (!snapshot.facets.busy) void refreshKbs();
      } catch (error) {
        if (!cancelled && !isAbortError(error)) {
          // transient polling error: keep the document list as-is
        }
      } finally {
        if (!cancelled) schedule(1500);
      }
    };
    schedule(1500);
    return () => {
      cancelled = true;
      controller.abort();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [hasBusyDocs, kbId, refreshKbs]);

  const kb = kbs.find((item) => item.id === kbId) ?? null;
  const kbHasDocs = kb ? docFacets.total > 0 || kb.document_count > 0 : false;
  const busyDocsCount = docFacets.busy;
  const readyDocsCount = docFacets.ready;
  const failedDocsCount = docFacets.failed;
  const cancelledDocsCount = docFacets.cancelled;
  const outdatedDocsCount = docFacets.outdated;
  const docExts = docFacets.exts;
  const totalDocSize = docFacets.total_size;

  const docPageCount = Math.max(1, Math.ceil(docTotal / docPageSize));
  const currentDocPage = Math.min(docPage, docPageCount);
  const docPageStart = (currentDocPage - 1) * docPageSize;
  const pagedDocs = docs;
  const hasDocPager = docTotal > docPageSize;

  useEffect(() => {
    if (docPage > docPageCount) setDocPage(docPageCount);
  }, [docPage, docPageCount]);

  const filteredKbs = useMemo(() => {
    const query = kbQuery.trim().toLowerCase();
    const sorted = [...kbs].sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''));
    if (!query) return sorted;
    return sorted.filter(
      (item) =>
        item.name.toLowerCase().includes(query) ||
        (item.description || '').toLowerCase().includes(query),
    );
  }, [kbs, kbQuery]);

  const filterActive =
    Boolean(docQuery.trim()) ||
    docStatus !== 'all' ||
    docExt !== 'all' ||
    docSource !== 'all' ||
    docSort !== 'updated_desc';
  const allVisibleSelected =
    pagedDocs.length > 0 && pagedDocs.every((doc) => selectedDocIds.has(doc.id));
  const someVisibleSelected = pagedDocs.some((doc) => selectedDocIds.has(doc.id));
  const allFilteredSelected = docTotal > 0 && selectedDocIds.size >= docTotal;

  useEffect(() => {
    if (tab === 'chat') setChatMounted(true);
    if (tab === 'search') setSearchMounted(true);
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

  useEffect(() => {
    if (!docMenu) return;
    const trigger = docMenu.trigger;
    const close = (restoreFocus = false) => {
      setDocMenu(null);
      if (restoreFocus && trigger.isConnected) {
        window.requestAnimationFrame(() => trigger.focus());
      }
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (!target?.closest?.('.doc-row-menu') && !target?.closest?.('.row-more')) {
        close();
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        close(true);
      }
    };
    const onScrollOrResize = () => close();
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', onScrollOrResize, true);
    window.addEventListener('resize', onScrollOrResize);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', onScrollOrResize, true);
      window.removeEventListener('resize', onScrollOrResize);
    };
  }, [docMenu]);

  const uploadFiles = async (files: FileList | File[] | null) => {
    if (!kb || rebuilding) return;
    const list = [...(files || [])];
    if (!list.length) return;
    const targetKbId = kb.id;
    try {
      const result = await uploadQueue.start(targetKbId, list);
      if (!result || kbIdRef.current !== targetKbId) return;
      if (result.cancelled) {
        toast(`已取消上传，已完成 ${result.accepted.length} 个文件`, 'warn');
      } else if (result.rejected.length || result.failed.length) {
        const failedCount = result.failed.reduce(
          (count, batch) => count + batch.names.length,
          0,
        );
        toast(
          `上传完成：成功 ${result.accepted.length}，跳过 ${result.rejected.length}，失败 ${failedCount}；展开上传面板查看全部原因`,
          failedCount ? 'err' : 'warn',
        );
      } else if (result.accepted.length) {
        toast(`已接收 ${result.accepted.length} 个文件，正在后台解析`, 'ok');
      }
      if (result.accepted.length || result.rejected.length) {
        await loadDocs();
        await refreshKbs();
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  useEffect(() => {
    if (!kb || tab !== 'docs') return;
    const onPaste = (event: ClipboardEvent) => {
      if (rebuilding) return;
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || target?.isContentEditable)
        return;
      const files: File[] = [];
      const items = event.clipboardData?.items;
      if (items) {
        for (const item of [...items]) {
          if (item.kind === 'file' && item.type.startsWith('image/')) {
            const file = item.getAsFile();
            if (file) {
              const ext = item.type.split('/')[1]?.split('+')[0] || 'png';
              const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
              files.push(new File([file], `剪贴板截图-${stamp}.${ext}`, { type: file.type }));
            }
          }
        }
      }
      if (!files.length) {
        const text = event.clipboardData?.getData('text/plain')?.trim();
        if (text) {
          const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
          files.push(
            new File([text], `剪贴板文本-${stamp}.txt`, { type: 'text/plain;charset=utf-8' }),
          );
        }
      }
      if (files.length) {
        event.preventDefault();
        void uploadFiles(files);
      }
    };
    document.addEventListener('paste', onPaste);
    return () => document.removeEventListener('paste', onPaste);
  }, [kb, tab, rebuilding]);

  const openChunks = async (
    doc: DocumentOut,
    offset: number,
    focusId: string | null = null,
    focusDetail: ChunkDetail | null = null,
    query = '',
  ) => {
    const normalizedQuery = query.trim();
    setChunkModal({
      doc,
      offset,
      query: normalizedQuery,
      page: null,
      loading: true,
      focusId,
      focusDetail,
    });
    try {
      const params = new URLSearchParams({ offset: String(offset), limit: '20' });
      if (normalizedQuery) params.set('q', normalizedQuery);
      const page = await api<ChunkPage>(`/documents/${doc.id}/chunks?${params.toString()}`);
      setChunkModal((current) =>
        current &&
        current.doc.id === doc.id &&
        current.offset === offset &&
        current.query === normalizedQuery
          ? { ...current, page, loading: false }
          : current,
      );
    } catch (error) {
      setChunkModal((current) => {
        if (
          !current ||
          current.doc.id !== doc.id ||
          current.offset !== offset ||
          current.query !== normalizedQuery
        ) {
          return current;
        }
        return null;
      });
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openChunkById = async (chunkId: string, docIdHint?: string) => {
    try {
      const detail = await api<ChunkDetail>(`/chunks/${chunkId}`);
      let doc =
        docs.find((item) => item.id === detail.doc_id) ||
        docs.find((item) => item.id === docIdHint);
      if (!doc) {
        try {
          doc = await api<DocumentOut>(`/documents/${detail.doc_id}`);
        } catch {
          doc = undefined;
        }
      }
      if (!doc) {
        toast('引用对应的文档已不存在，可能已被删除，请重新提问', 'warn');
        return;
      }
      const pageOffset = Math.floor(detail.ordinal / 20) * 20;
      void openChunks(doc, pageOffset, detail.id, detail);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (error instanceof ApiError && error.code === 'chunk_not_found') {
        toast('来源已更新，原引用分块已变化，请重新提问或打开文档查看最新内容', 'warn');
      } else {
        toast(message, 'err');
      }
    }
  };

  const openCitation = async (citation: Citation) => {
    await openChunkById(citation.chunk_id, citation.doc_id);
  };

  const openSearchHit = (hit: RetrievalHit) => {
    void openChunkById(hit.chunk_id, hit.doc_id);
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
      const ids = pagedDocs.map((doc) => doc.id);
      if (ids.every((id) => current.has(id))) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  };

  const selectAllFiltered = async () => {
    if (!kbId) return;
    try {
      const params = buildDocFilterParams({
        query: debouncedDocQuery,
        status: docStatus,
        ext: docExt,
        source: docSource,
      });
      params.set('sort', docSort);
      const result = await api<{ ids: string[] }>(
        `/knowledge-bases/${kbId}/documents/ids?${params.toString()}`,
      );
      setSelectedDocIds((current) => new Set([...current, ...result.ids]));
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const clearDocFilters = () => {
    setDocQuery('');
    setDebouncedDocQuery('');
    setDocStatus('all');
    setDocExt('all');
    setDocSource('all');
    setDocSort('updated_desc');
    setDocPage(1);
    setSelectedDocIds(new Set());
  };

  const refreshDocs = async () => {
    if (docsRefreshing) return;
    setDocsRefreshing(true);
    try {
      await loadDocs();
      await refreshKbs();
    } finally {
      setDocsRefreshing(false);
    }
  };

  const goToDocPage = (page: number) => {
    const target = Math.min(Math.max(1, page), docPageCount);
    if (target === currentDocPage) return;
    setDocPage(target);
    setDocMenu(null);
    docTableRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' });
  };

  const batchReindex = async () => {
    if (!selectedDocIds.size || batchBusy || rebuilding) return;
    const ids = [...selectedDocIds];
    const ok = await confirm({
      title: '批量重新解析文档',
      message: `确定重新解析选中的 ${ids.length} 个文档吗？会重新读取原文件、重新分块并重算向量；分块 ID 会变化，基于旧分块的引用将失效。`,
      confirmText: '开始重新解析',
      danger: false,
    });
    if (!ok) return;
    setBatchBusy(true);
    try {
      const failedIndexes = await runWithConcurrency(ids, BATCH_CONCURRENCY, async (id) => {
        await api(`/documents/${id}/reindex`, { method: 'POST' });
      });
      const failed = failedIndexes.length;
      if (failed) toast(`${ids.length - failed} 个已开始重新解析，${failed} 个提交失败`, 'warn');
      else toast(`已开始重新解析 ${ids.length} 个文档`, 'ok');
      await loadDocs();
      await refreshKbs();
    } finally {
      setBatchBusy(false);
    }
  };

  const reindexOutdated = async () => {
    if (!outdatedDocsCount || !kbId || batchBusy || rebuilding) return;
    const ok = await confirm({
      title: '重新解析旧版文档',
      message: `确定重新解析这 ${outdatedDocsCount} 篇由旧版解析器处理的文档吗？会重新读取原文件、重新分块并重算向量；分块 ID 会变化，基于旧分块的引用将失效。`,
      confirmText: '全部重新解析',
      danger: false,
    });
    if (!ok) return;
    setBatchBusy(true);
    try {
      const result = await api<{ queued: number }>(
        `/knowledge-bases/${kbId}/documents/reindex-outdated`,
        { method: 'POST' },
      );
      toast(`已开始重新解析 ${result.queued} 篇文档`, 'ok');
      await loadDocs();
      await refreshKbs();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setBatchBusy(false);
    }
  };

  const batchDelete = async () => {
    if (!selectedDocIds.size || batchBusy || rebuilding) return;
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
      const failedIndexes = await runWithConcurrency(ids, BATCH_CONCURRENCY, async (id) => {
        await api(`/documents/${id}`, { method: 'DELETE' });
      });
      const failedSet = new Set(failedIndexes);
      const removed = new Set(ids.filter((_, index) => !failedSet.has(index)));
      const failed = failedSet.size;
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
    if (rebuilding) {
      toast('向量索引重建进行中，暂不能重新解析文档', 'warn');
      return;
    }
    const ok = await confirm({
      title: '重新解析文档',
      message: `确定重新解析「${doc.name}」吗？会重新读取原文件、重新分块并重算向量；分块 ID 会变化，基于旧分块的引用将失效。`,
      confirmText: '开始重新解析',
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

  const cancelDocument = async (doc: DocumentOut) => {
    if (cancellingIdsRef.current.has(doc.id)) return;
    cancellingIdsRef.current.add(doc.id);
    setCancellingIds((current) => new Set(current).add(doc.id));
    try {
      await api(`/documents/${doc.id}/cancel`, { method: 'POST' });
      toast('已取消处理', 'ok');
      await loadDocs();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      cancellingIdsRef.current.delete(doc.id);
      setCancellingIds((current) => {
        const next = new Set(current);
        next.delete(doc.id);
        return next;
      });
    }
  };

  const deleteDocument = async (doc: DocumentOut) => {
    if (rebuilding) {
      toast('向量索引重建进行中，暂不能删除文档', 'warn');
      return;
    }
    const ok = await confirm({
      title: '删除文档',
      message: `确定删除「${doc.name}」及其全部分块与向量数据吗？`,
    });
    if (!ok) return;
    try {
      await api(`/documents/${doc.id}`, { method: 'DELETE' });
      setSelectedDocIds((current) => {
        if (!current.has(doc.id)) return current;
        const next = new Set(current);
        next.delete(doc.id);
        return next;
      });
      await loadDocs();
      await refreshKbs();
      toast('文档已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteKb = async () => {
    if (!kb || rebuilding || batchBusy) return;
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

  const exportKb = async () => {
    if (!kb) return;
    try {
      const { blob, filename } = await apiDownload(`/knowledge-bases/${kb.id}/export`);
      const href = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = href;
      anchor.download = filename || `${kb.name}.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      // Some browsers start reading the blob URL asynchronously; keep it alive
      // long enough for the download to begin (same as the chunk preview).
      window.setTimeout(() => URL.revokeObjectURL(href), 60_000);
      toast('已开始导出知识库', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const importKbFile = async (file: File | null | undefined) => {
    if (!file || importingKb) return;
    setImportingKb(true);
    try {
      const form = new FormData();
      form.append('file', file);
      const result = await api<KnowledgeBaseImportResponse>('/knowledge-bases/import', {
        method: 'POST',
        form,
        timeoutMs: 300_000,
      });
      toast(
        `已导入知识库「${result.kb.name}」：${result.documents} 篇文档${
          result.conversations ? `，${result.conversations} 个会话` : ''
        }`,
        'ok',
      );
      await refreshKbs();
      setKbId(result.kb.id);
      setConvId(null);
      setTab('docs');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setImportingKb(false);
    }
  };

  const rebuildVectors = async () => {
    if (!kb || rebuilding || batchBusy) return;
    if (busyDocsCount > 0) {
      toast('有文档正在处理中，请等待处理完成后再重建向量索引', 'warn');
      return;
    }
    const readyCount = docFacets.ready;
    const ok = await confirm({
      title: '重建向量索引',
      message: `将使用当前 embedding 模型（${config.embedding.model || kb.embedding_model}）为「${kb.name}」重新计算全部向量。如果与知识库原向量模型不同，重建后知识库会切换到当前模型；不会重新解析或重新分块，分块内容与引用保持不变。仅处理「已就绪」状态的文档（当前 ${readyCount} 篇），失败的文档请在重建完成后点击重新解析；重建期间检索结果可能暂时不完整。`,
      confirmText: '开始重建',
      danger: false,
    });
    if (!ok) return;
    const targetKbId = kb.id;
    try {
      const job = await api<VectorRebuildJob>(
        `/knowledge-bases/${targetKbId}/rebuild-vectors`,
        { method: 'POST' },
      );
      if (kbIdRef.current !== targetKbId) return;
      setRebuildJob(job);
      toast('已开始重建向量索引');
      startRebuildPolling(targetKbId);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openDocMenu = (event: ReactMouseEvent<HTMLButtonElement>, doc: DocumentOut) => {
    const trigger = event.currentTarget;
    if (docMenu?.doc.id === doc.id) {
      setDocMenu(null);
      return;
    }
    const rect = trigger.getBoundingClientRect();
    setDocMenu({
      doc,
      anchor: { top: rect.top, right: rect.right, bottom: rect.bottom, left: rect.left },
      trigger,
    });
  };

  if (loading) {
    return (
      <div className="card">
        <EmptyState icon="sparkle" title="加载中…" text="正在读取知识库列表" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="card">
        <EmptyState icon="alert" title="无法连接后端" text={`${loadError}。请确认服务已启动。`} />
      </div>
    );
  }

  return (
    <>
      <div className="layout">
        <aside className="card sidebar">
          <div className="sidebar-head">
            <h2>知识库</h2>
            <div className="sidebar-head-actions">
              <input
                ref={importInputRef}
                type="file"
                accept=".zip,application/zip"
                hidden
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  void importKbFile(file);
                }}
              />
              <button
                type="button"
                className="icon-btn"
                title={importingKb ? '正在导入知识库…' : '导入知识库（.zip）'}
                aria-label={importingKb ? '正在导入知识库' : '导入知识库'}
                aria-busy={importingKb}
                disabled={importingKb}
                onClick={() => importInputRef.current?.click()}
              >
                <Icon
                  name={importingKb ? 'spinner' : 'import'}
                  size={16}
                  className={importingKb ? 'spin' : undefined}
                />
              </button>
              <button
                type="button"
                className="icon-btn"
                title="新建知识库"
                aria-label="新建知识库"
                onClick={() => setKbModal({ mode: 'create' })}
              >
                <Icon name="plus" size={16} />
              </button>
            </div>
          </div>
          {kbs.length > 6 || kbQuery ? (
            <div className="sidebar-tools">
              <input
                type="search"
                value={kbQuery}
                onChange={(event) => setKbQuery(event.target.value)}
                placeholder="搜索知识库…"
                aria-label="搜索知识库"
              />
            </div>
          ) : null}
          <ul className="item-list scroll-area">
            {!kbs.length ? (
              <li className="faint list-empty">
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
              filteredKbs.map((item) => (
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
                    <span className="item-icon">
                      <Icon name="database" size={15} />
                    </span>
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
        </aside>

        <section className="content">
          {!kb ? (
            <div className="card">
              <EmptyState
                icon="database"
                title="还没有知识库"
                text="创建一个知识库，上传文档后即可基于资料提问。"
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
                    {kb.description ? `${kb.description} · ` : ''}
                    {kb.document_count} 文档 · {kb.chunk_count} 分块
                    {totalDocSize ? ` · 占用 ${fmtBytes(totalDocSize)}` : ''}
                  </p>
                </div>
                <div className="actions">
                  {busyDocsCount > 0 ? (
                    <span className="pill info" title="当前知识库有文档正在解析或索引">
                      处理中 {busyDocsCount}
                    </span>
                  ) : null}
                  {rebuilding ? (
                    <span
                      className="pill info"
                      title="正在后台重建知识库向量索引，期间检索结果可能暂时不完整"
                    >
                      向量索引重建中
                      {rebuildJob && rebuildJob.total_count > 0
                        ? ` ${rebuildJob.done_count}/${rebuildJob.total_count}`
                        : ''}
                      {rebuildJob ? ` · ${Math.round((rebuildJob.progress || 0) * 100)}%` : '…'}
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
                      更多 <Icon name="chevron-down" size={14} />
                    </button>
                    {actionsOpen ? (
                      <div className="more-menu" role="menu">
                        <button
                          type="button"
                          role="menuitem"
                          className="more-item"
                          disabled={rebuilding || batchBusy || busyDocsCount > 0}
                          title={
                            rebuilding
                              ? '向量索引重建正在进行中'
                              : busyDocsCount > 0
                                ? '有文档正在处理，请等待处理完成后再重建'
                                : '用当前 embedding 模型重新计算向量，可切换向量模型；不重新解析或重新分块，分块内容与引用保持不变'
                          }
                          onClick={() => {
                            setActionsOpen(false);
                            void rebuildVectors();
                          }}
                        >
                          {rebuilding
                            ? `正在重建向量索引${
                                rebuildJob ? ` ${Math.round((rebuildJob.progress || 0) * 100)}%` : '…'
                              }`
                            : kb.embedding_sig
                              ? '重建向量索引'
                              : '建立向量索引'}
                        </button>
                        <button
                          type="button"
                          role="menuitem"
                          className="more-item"
                          title="将知识库文档与会话打包为 zip 文件"
                          onClick={() => {
                            setActionsOpen(false);
                            void exportKb();
                          }}
                        >
                          导出知识库
                        </button>
                        <div className="more-sep" />
                        <button
                          type="button"
                          role="menuitem"
                          className="more-item danger"
                          disabled={rebuilding || batchBusy}
                          title={
                            rebuilding
                              ? '向量索引重建进行中，暂不能删除知识库'
                              : '删除知识库及其文档、分块和会话'
                          }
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
                  搜索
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
                    className={`dropzone compact ${dragging ? 'dragover' : ''}${
                      rebuilding ? ' is-disabled' : ''
                    }`}
                    role="button"
                    tabIndex={0}
                    aria-label="上传文档"
                    aria-disabled={rebuilding}
                    onClick={() => {
                      if (rebuilding) {
                        toast('向量索引重建中，暂不能上传文档', 'warn');
                        return;
                      }
                      fileInputRef.current?.click();
                    }}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        if (rebuilding) {
                          toast('向量索引重建中，暂不能上传文档', 'warn');
                          return;
                        }
                        fileInputRef.current?.click();
                      }
                    }}
                    {...dropzoneHandlers}
                  >
                    <div className="dz-icon">
                      <Icon name="upload" size={18} />
                    </div>
                    <div className="dz-copy">
                      <div className="dz-title">
                        {rebuilding
                          ? '向量索引重建中，暂不能上传文档'
                          : uploading
                            ? `正在上传 ${
                                uploadQueue.state.total
                                  ? `${uploadQueue.state.uploaded} / ${uploadQueue.state.total}`
                                  : '…'
                              }`
                            : '拖拽文档或文件夹到此处，或点击选择'}
                      </div>
                      <div className="dz-hint">
                        {formatHint(health)}
                        {health?.ocr?.available ? ' · OCR 已启用' : ''} · 单文件 ≤{' '}
                        {health?.max_upload_mb ?? 50}MB · 支持 Ctrl+V 粘贴截图/文本
                      </div>
                    </div>
                    <span className="btn sm dz-action">
                      {rebuilding ? '暂不可用' : uploading ? '上传中…' : '选择文件'}
                    </span>
                  </div>

                  <UploadStatusPanel
                    state={uploadQueue.state}
                    onCancel={uploadQueue.cancel}
                    onDismiss={uploadQueue.dismiss}
                  />

                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    hidden
                    accept={acceptFromHealth(health)}
                    onChange={(event) => {
                      const files = event.target.files ? [...event.target.files] : [];
                      event.target.value = '';
                      if (rebuilding) {
                        toast('向量索引重建中，暂不能上传文档', 'warn');
                        return;
                      }
                      void uploadFiles(files);
                    }}
                  />
                  <input
                    ref={folderInputRef}
                    type="file"
                    multiple
                    hidden
                    {...({ webkitdirectory: '' } as Record<string, string>)}
                    onChange={(event) => {
                      const files = event.target.files ? [...event.target.files] : [];
                      event.target.value = '';
                      if (rebuilding) {
                        toast('向量索引重建中，暂不能上传文档', 'warn');
                        return;
                      }
                      void uploadFiles(files);
                    }}
                  />

                  <div className="source-bar">
                    <button
                      type="button"
                      className="btn sm"
                      disabled={rebuilding}
                      title={rebuilding ? '向量索引重建中，请等待完成' : undefined}
                      onClick={() => setUrlOpen(true)}
                    >
                      ＋ 导入网页
                    </button>
                    <button
                      type="button"
                      className="btn sm"
                      disabled={rebuilding}
                      title={rebuilding ? '向量索引重建中，请等待完成' : undefined}
                      onClick={() => folderInputRef.current?.click()}
                    >
                      导入文件夹
                    </button>
                    <button
                      type="button"
                      className="btn sm"
                      disabled={rebuilding}
                      title={rebuilding ? '向量索引重建中，请等待完成' : undefined}
                      onClick={() => setSourcesOpen(true)}
                    >
                      文件夹同步
                    </button>
                    <span className="muted source-bar-hint">
                      支持整文件夹导入、增量同步，或输入网址抓取网页正文；页面内可直接粘贴截图/文本
                    </span>
                  </div>

                  <div className="card section">
                    <div className="section-head">
                      <h3>文档</h3>
                      <div className="row">
                        <button
                          type="button"
                          className="icon-btn"
                          title={docsRefreshing ? '正在刷新文档列表…' : '刷新文档列表'}
                          aria-label={docsRefreshing ? '正在刷新文档列表' : '刷新文档列表'}
                          aria-busy={docsRefreshing}
                          disabled={docsRefreshing || docsLoading}
                          onClick={() => void refreshDocs()}
                        >
                          <Icon
                            name={docsRefreshing ? 'spinner' : 'refresh'}
                            size={16}
                            className={docsRefreshing ? 'spin' : undefined}
                          />
                        </button>
                        {docsLoading ? (
                          <span className="muted">加载中…</span>
                        ) : busyDocsCount > 0 ? (
                          <span className="muted">
                            {busyDocsCount} 个处理中
                            {failedDocsCount ? ` · ${failedDocsCount} 个失败` : ''}
                          </span>
                        ) : failedDocsCount > 0 ? (
                          <span className="muted">{failedDocsCount} 个失败</span>
                        ) : null}
                        {docFacets.total > 1 || batchMode ? (
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => {
                              setBatchMode((value) => !value);
                              setSelectedDocIds(new Set());
                            }}
                          >
                            {batchMode ? '完成' : '批量管理'}
                          </button>
                        ) : null}
                      </div>
                    </div>
                    {docFacets.total > 0 || filterActive ? (
                      <div className="doc-toolbar">
                        <input
                          type="search"
                          className="doc-search"
                          value={docQuery}
                          onChange={(event) => {
                            setDocQuery(event.target.value);
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                          placeholder="搜索文件名或错误信息…"
                          aria-label="搜索文档"
                        />
                        <Select
                          value={docStatus}
                          onChange={(value) => {
                            setDocStatus(value as DocStatusFilter);
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                          options={[
                            { value: 'all', label: `全部状态 (${docFacets.total})` },
                            { value: 'ready', label: `已就绪 (${readyDocsCount})` },
                            { value: 'busy', label: `处理中 (${busyDocsCount})` },
                            { value: 'failed', label: `失败 (${failedDocsCount})` },
                            { value: 'cancelled', label: `已取消 (${cancelledDocsCount})` },
                          ]}
                          title="按状态筛选文档"
                        />
                        <Select
                          value={docExt}
                          onChange={(value) => {
                            setDocExt(value);
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                          options={[
                            { value: 'all', label: '全部类型' },
                            ...docExts.map((ext) => ({
                              value: ext,
                              label: ext.replace('.', '').toUpperCase(),
                            })),
                          ]}
                          title="按文件类型筛选"
                        />
                        <Select
                          value={docSource}
                          onChange={(value) => {
                            setDocSource(value as DocSourceFilter);
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                          options={[
                            { value: 'all', label: '全部来源' },
                            { value: 'upload', label: '本地上传' },
                            { value: 'folder', label: '文件夹同步' },
                            { value: 'web', label: '网页导入' },
                          ]}
                          title="按来源筛选"
                        />
                        <Select
                          value={docSort}
                          onChange={(value) => {
                            setDocSort(value as DocSort);
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                          options={[
                            { value: 'updated_desc', label: '最近更新' },
                            { value: 'name_asc', label: '名称 A-Z' },
                            { value: 'size_desc', label: '文件大小' },
                            { value: 'status', label: '处理状态' },
                          ]}
                          title="排序方式"
                        />
                        {filterActive ? (
                          <>
                            <span className="muted doc-filter-count">
                              筛选后 {docTotal} / {docFacets.total}
                            </span>
                            <button type="button" className="link-btn" onClick={clearDocFilters}>
                              清除筛选
                            </button>
                          </>
                        ) : null}
                      </div>
                    ) : null}
                    {batchMode ? (
                      <div className="doc-batch">
                        <span className="muted">已选 {selectedDocIds.size} 项</span>
                        <button
                          type="button"
                          className="btn sm"
                          disabled={!selectedDocIds.size || batchBusy || rebuilding}
                          title="重新读取原文件、重新分块并重算向量；分块 ID 会变化，基于旧分块的引用将失效"
                          onClick={() => void batchReindex()}
                        >
                          批量重新解析
                        </button>
                        <button
                          type="button"
                          className="btn sm danger"
                          disabled={!selectedDocIds.size || batchBusy || rebuilding}
                          onClick={() => void batchDelete()}
                        >
                          {batchBusy ? '处理中…' : '批量删除'}
                        </button>
                        {docTotal > pagedDocs.length && !allFilteredSelected ? (
                          <button
                            type="button"
                            className="link-btn"
                            disabled={batchBusy || rebuilding}
                            onClick={() => void selectAllFiltered()}
                          >
                            选择全部 {docTotal} 个筛选结果
                          </button>
                        ) : null}
                        <button
                          type="button"
                          className="link-btn"
                          disabled={batchBusy || !selectedDocIds.size}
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
                          onClick={() => {
                            setDocStatus('failed');
                            setDocPage(1);
                            setSelectedDocIds(new Set());
                          }}
                        >
                          只看失败
                        </button>
                      </div>
                    ) : null}
                    {outdatedDocsCount > 0 ? (
                      <div className="doc-alert info-alert" role="status">
                        <span>
                          {outdatedDocsCount} 个文档由旧版解析器处理，建议重新解析以应用新的解析规则。
                        </span>
                        <button
                          type="button"
                          className="link-btn"
                          disabled={batchBusy || rebuilding}
                          onClick={() => void reindexOutdated()}
                        >
                          全部重新解析
                        </button>
                      </div>
                    ) : null}
                    <div className="table-wrap doc-table-wrap" ref={docTableRef}>
                      <table className="table doc-table">
                        <thead>
                          <tr>
                            {batchMode ? (
                              <th className="check-col">
                                <input
                                  type="checkbox"
                                  aria-label={`选择本页（${pagedDocs.length} 篇）`}
                                  title="选择本页"
                                  checked={allVisibleSelected}
                                  ref={(element) => {
                                    if (element) {
                                      element.indeterminate =
                                        someVisibleSelected && !allVisibleSelected;
                                    }
                                  }}
                                  onChange={toggleAllVisible}
                                  disabled={!pagedDocs.length || batchBusy || rebuilding}
                                />
                              </th>
                            ) : null}
                            <th>文件名</th>
                            <th>状态</th>
                            <th>分块</th>
                            <th>大小</th>
                            <th>更新时间</th>
                            <th />
                          </tr>
                        </thead>
                        <tbody>
                          {!docFacets.total ? (
                            <tr>
                              <td colSpan={batchMode ? 7 : 6} className="muted table-empty">
                                {docsLoading ? '加载中…' : '还没有文档，先上传一个试试'}
                              </td>
                            </tr>
                          ) : !docTotal ? (
                            <tr>
                              <td colSpan={batchMode ? 7 : 6} className="muted table-empty">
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
                            pagedDocs.map((doc) => {
                              const ext = (doc.ext || '').replace('.', '').toUpperCase() || 'FILE';
                              const warnings = docWarnings(doc);
                              const summary = qualitySummary(doc.quality);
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
                                  {batchMode ? (
                                    <td className="check-col">
                                      <input
                                        type="checkbox"
                                        aria-label={`选择 ${doc.name}`}
                                        checked={selected}
                                        disabled={batchBusy || rebuilding}
                                        onChange={() => toggleDocSelection(doc.id)}
                                      />
                                    </td>
                                  ) : null}
                                  <td>
                                    <div className="doc-name">
                                      <span className="file-ext">{ext}</span>
                                      <div className="min-w-0">
                                        <div className="name">{doc.name}</div>
                                        {summary || doc.status === 'ready' ? (
                                          <div className="doc-quality">
                                            {summary}
                                            {summary ? ' · ' : ''}
                                            <button
                                              type="button"
                                              className="link-btn"
                                              onClick={() => setDetailDoc(doc)}
                                            >
                                              解析详情
                                            </button>
                                          </div>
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
                                    {isDocBusy(doc) && (doc.progress ?? 0) > 0 ? (
                                      <div className="doc-progress" title={doc.stage || '处理中'}>
                                        <div className="doc-progress-track">
                                          <span
                                            style={{
                                              width: `${Math.min(100, doc.progress ?? 0)}%`,
                                            }}
                                          />
                                        </div>
                                        <span className="faint">
                                          {doc.stage || '处理中'} {doc.progress}%
                                        </span>
                                      </div>
                                    ) : null}
                                  </td>
                                  <td className="num">{doc.chunk_count}</td>
                                  <td className="num">{fmtBytes(doc.size)}</td>
                                  <td className="muted">{fmtTime(doc.updated_at)}</td>
                                  <td className="row-actions">
                                    {isDocCancellable(doc) ? (
                                      <button
                                        type="button"
                                        className="link-btn"
                                        disabled={cancellingIds.has(doc.id)}
                                        aria-busy={cancellingIds.has(doc.id)}
                                        title={
                                          cancellingIds.has(doc.id)
                                            ? '正在取消处理，请稍候'
                                            : '停止处理该文档'
                                        }
                                        onClick={() => void cancelDocument(doc)}
                                      >
                                        {cancellingIds.has(doc.id) ? '取消中…' : '取消'}
                                      </button>
                                    ) : (
                                      <span
                                        className="row-action-tip"
                                        title={
                                          doc.status === 'ready'
                                            ? '查看文档分块'
                                            : chunkDisabledReason(doc)
                                        }
                                      >
                                        <button
                                          type="button"
                                          className="link-btn"
                                          disabled={doc.status !== 'ready'}
                                          title={
                                            doc.status === 'ready'
                                              ? undefined
                                              : chunkDisabledReason(doc)
                                          }
                                          onClick={() => void openChunks(doc, 0)}
                                        >
                                          分块
                                        </button>
                                      </span>
                                    )}
                                    <button
                                      type="button"
                                      className="icon-btn row-more"
                                      aria-label={`更多操作：${doc.name}`}
                                      aria-haspopup="menu"
                                      aria-expanded={docMenu?.doc.id === doc.id}
                                      title="更多操作"
                                      onClick={(event) => openDocMenu(event, doc)}
                                    >
                                      <Icon name="more" size={16} />
                                    </button>
                                  </td>
                                </tr>
                              );
                            })
                          )}
                        </tbody>
                      </table>
                    </div>
                    {hasDocPager ? (
                      <div className="doc-pager">
                        <span className="muted pager-info">
                          第 {docPageStart + 1}–
                          {Math.min(docPageStart + docPageSize, docTotal)} 篇 / 共{' '}
                          {docTotal} 篇
                        </span>
                        <div className="pager-controls">
                          <div className="doc-page-size">
                            <span className="muted">每页</span>
                            <Select
                              value={String(docPageSize)}
                              onChange={(value) => {
                                setDocPageSize(Number(value));
                                setDocPage(1);
                              }}
                              options={DOC_PAGE_SIZES.map((size) => ({
                                value: String(size),
                                label: `${size} 篇`,
                              }))}
                              title="每页显示文档数量"
                              label="每页显示"
                            />
                          </div>
                          <button
                            type="button"
                            className="btn sm"
                            disabled={currentDocPage <= 1}
                            onClick={() => goToDocPage(currentDocPage - 1)}
                          >
                            上一页
                          </button>
                          {pageWindow(currentDocPage, docPageCount).map((entry, index) =>
                            entry === 'ellipsis' ? (
                              <span
                                key={`ellipsis-${index}`}
                                className="muted doc-pager-ellipsis"
                                aria-hidden
                              >
                                …
                              </span>
                            ) : (
                              <button
                                key={entry}
                                type="button"
                                className={`btn sm doc-page-btn${
                                  entry === currentDocPage ? ' active' : ''
                                }`}
                                aria-current={entry === currentDocPage ? 'page' : undefined}
                                onClick={() => goToDocPage(entry)}
                              >
                                {entry}
                              </button>
                            ),
                          )}
                          <button
                            type="button"
                            className="btn sm"
                            disabled={currentDocPage >= docPageCount}
                            onClick={() => goToDocPage(currentDocPage + 1)}
                          >
                            下一页
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </div>
                </>
              ) : null}

              {searchMounted ? (
                <div className="search-tab-panel" hidden={tab !== 'search'}>
                  <SearchPanel
                    key={kb.id}
                    kb={kb}
                    hasDocuments={kbHasDocs}
                    active={tab === 'search'}
                    onOpenHit={openSearchHit}
                  />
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
          query={chunkModal.query}
          page={chunkModal.page}
          loading={chunkModal.loading}
          focusId={chunkModal.focusId}
          focusDetail={chunkModal.focusDetail}
          onClose={() => setChunkModal(null)}
          onPage={(offset) =>
            void openChunks(
              chunkModal.doc,
              offset,
              chunkModal.focusId,
              chunkModal.focusDetail ?? null,
              chunkModal.query,
            )
          }
          onSearch={(query) =>
            void openChunks(
              chunkModal.doc,
              0,
              chunkModal.focusId,
              chunkModal.focusDetail ?? null,
              query,
            )
          }
          onChunkUpdated={(updated) =>
            setChunkModal((current) => {
              if (!current?.page) return current;
              return {
                ...current,
                page: {
                  ...current.page,
                  items: current.page.items.map((item) =>
                    item.id === updated.id
                      ? {
                          ...item,
                          text: updated.text,
                          tokens: updated.tokens,
                          excluded: updated.excluded,
                        }
                      : item,
                  ),
                },
              };
            })
          }
        />
      ) : null}
      {detailDoc ? (
        <ParseDetailsModal doc={detailDoc} onClose={() => setDetailDoc(null)} />
      ) : null}
      {sourcesOpen && kb ? (
        <FolderSourcesModal
          kb={kb}
          onClose={() => setSourcesOpen(false)}
          onChanged={() => {
            void loadDocs();
            void refreshKbs();
          }}
        />
      ) : null}
      {urlOpen && kb ? (
        <UrlImportModal
          kb={kb}
          onClose={() => setUrlOpen(false)}
          onDone={() => {
            void loadDocs();
            void refreshKbs();
          }}
        />
      ) : null}
      {docMenu ? (
        <DocRowMenu
          doc={docMenu.doc}
          anchor={docMenu.anchor}
          batchBusy={batchBusy}
          rebuilding={rebuilding}
          onClose={(restoreFocus) => {
            const trigger = docMenu.trigger;
            setDocMenu(null);
            if (restoreFocus && trigger.isConnected) {
              window.requestAnimationFrame(() => trigger.focus());
            }
          }}
          onDetails={() => {
            const target = docMenu.doc;
            setDocMenu(null);
            setDetailDoc(target);
          }}
          onReindex={() => {
            const target = docMenu.doc;
            setDocMenu(null);
            void reindexDocument(target);
          }}
          onDelete={() => {
            const target = docMenu.doc;
            setDocMenu(null);
            void deleteDocument(target);
          }}
        />
      ) : null}
      {dialog}
    </>
  );
}

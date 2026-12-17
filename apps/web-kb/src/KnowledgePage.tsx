import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { api } from '@shared/api';
import ChatPanel from './ChatPanel';
import type {
  ChunkPage,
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
  onClose,
  onPage,
}: {
  doc: DocumentOut;
  offset: number;
  page: ChunkPage | null;
  loading: boolean;
  onClose: () => void;
  onPage: (offset: number) => void;
}) {
  const toast = useToast();
  const total = page?.total ?? 0;
  const hasPager = total > 20;

  return (
    <Modal
      title={`分块预览 · ${doc.name}`}
      onClose={onClose}
      width={760}
      footer={
        hasPager ? (
          <>
            <span className="muted" style={{ marginRight: 'auto', fontSize: 12 }}>
              {total ? offset + 1 : 0}–{Math.min(offset + 20, total)} / {total}
            </span>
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
          </>
        ) : undefined
      }
    >
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 10 }}>
        <span className="muted">共 {total} 个分块</span>
        <span className="mono faint">
          {loading ? '加载中…' : `${total ? offset + 1 : 0}–${Math.min(offset + 20, total)} / ${total}`}
        </span>
      </div>
      <div className="search-body" style={{ marginTop: 0, gap: 8 }}>
        {loading ? <p className="faint">加载分块…</p> : null}
        {page?.items.map((item) => (
          <div className="hit" key={item.id}>
            <div className="hit-head">
              <span className="hit-rank">#{item.ordinal + 1}</span>
              {item.page ? <span className="pill">第 {item.page} 页</span> : null}
              <span className="hit-score">{item.tokens || item.text.length} tokens</span>
              <button
                type="button"
                className="link-btn"
                title="复制分块 ID，用于评测标注"
                onClick={() => {
                  void navigator.clipboard
                    .writeText(item.id)
                    .then(() => toast('分块 ID 已复制', 'ok'))
                    .catch(() => toast('复制失败，请手动选中文本', 'warn'));
                }}
              >
                复制 ID
              </button>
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
  const [tab, setTab] = useState<'docs' | 'search' | 'chat'>('docs');
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [kbModal, setKbModal] = useState<KbFormState | null>(null);
  const [chunkModal, setChunkModal] = useState<{
    doc: DocumentOut;
    offset: number;
    page: ChunkPage | null;
    loading: boolean;
  } | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchMode, setSearchMode] = useState<RetrievalMode>('hybrid');
  const [searchTopK, setSearchTopK] = useState('5');
  const [searchResult, setSearchResult] = useState<RetrieveResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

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
        setKbId((current) => (current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null));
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

  const loadDocs = useCallback(async () => {
    if (!kbId) return;
    try {
      const items = await api<DocumentOut[]>(`/knowledge-bases/${kbId}/documents`);
      setDocs(items);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  }, [kbId, toast]);

  useEffect(() => {
    setDocs([]);
    setSearchResult(null);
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
  }, [kbId, toast]);

  const hasBusyDocs = useMemo(
    () =>
      docs.some(
        (doc) =>
          ['pending', 'processing'].includes(doc.status) ||
          ['pending', 'generating'].includes(doc.eval_status || ''),
      ),
    [docs],
  );

  useEffect(() => {
    if (!hasBusyDocs || !kbId) return;
    const timer = window.setInterval(async () => {
      try {
        const items = await api<DocumentOut[]>(`/knowledge-bases/${kbId}/documents`);
        setDocs(items);
        const stillBusy = items.some(
          (doc) =>
            ['pending', 'processing'].includes(doc.status) ||
            ['pending', 'generating'].includes(doc.eval_status || ''),
        );
        if (!stillBusy) void refreshKbs();
      } catch {
        // transient polling error: keep the document list as-is
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [hasBusyDocs, kbId, refreshKbs]);

  const kb = kbs.find((item) => item.id === kbId) ?? null;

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

  const openChunks = async (doc: DocumentOut, offset: number) => {
    setChunkModal({ doc, offset, page: null, loading: true });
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

  const reindexDocument = async (doc: DocumentOut) => {
    const ok = await confirm({
      title: '重新解析文档',
      message: `确定重新解析「${doc.name}」吗？会重新分块并重建该文档的自动评测集，原有分块上的标注将失效。`,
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

  const regenerateEval = async (doc: DocumentOut) => {
    const ok = await confirm({
      title: '重新生成评测集',
      message: `确定基于「${doc.name}」的当前分块生成评测集吗？需要调用 LLM，耗时取决于文档长度；已有的自动评测集会被替换。`,
      confirmText: '开始生成',
      danger: false,
    });
    if (!ok) return;
    try {
      await api(`/documents/${doc.id}/eval-dataset`, { method: 'POST' });
      toast('正在生成该文档的评测集，稍后可在「评测」页查看', 'ok');
      await loadDocs();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteDocument = async (doc: DocumentOut) => {
    const ok = await confirm({
      title: '删除文档',
      message: `确定删除「${doc.name}」及其分块和自动评测集吗？`,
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
      message: `确定删除「${kb.name}」吗？其中的文档、分块、会话和评测集都会被删除，且无法恢复。`,
    });
    if (!ok) return;
    try {
      await api(`/knowledge-bases/${kb.id}`, { method: 'DELETE' });
      const items = await refreshKbs();
      setKbId(items[0]?.id ?? null);
      toast('知识库已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const rebuildVectors = async () => {
    if (!kb) return;
    const ok = await confirm({
      title: '重建知识库向量',
      message: `确定使用当前 embedding 模型（${kb.embedding_model || config.embedding.model}）重建「${kb.name}」的全部向量吗？`,
      confirmText: '开始重建',
      danger: false,
    });
    if (!ok) return;
    try {
      await api(`/knowledge-bases/${kb.id}/rebuild-vectors`, { method: 'POST' });
      toast('已开始重建向量', 'ok');
      window.setTimeout(() => {
        void loadDocs();
        void refreshKbs();
      }, 1200);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const submitSearch = async (event: FormEvent) => {
    event.preventDefault();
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
        <EmptyState icon="◈" title="加载中…" text="正在读取知识库列表" />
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
          <ul className="item-list">
            {!kbs.length ? (
              <li style={{ padding: '18px 12px' }} className="faint">
                还没有知识库
              </li>
            ) : (
              kbs.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    className={`item ${item.id === kbId ? 'active' : ''}`}
                    onClick={() => setKbId(item.id)}
                  >
                    <span className="item-icon">▤</span>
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
          <div className="sidebar-foot">共 {kbs.length} 个知识库</div>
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
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setKbModal({ mode: 'edit', kb })}
                  >
                    编辑
                  </button>
                  <button type="button" className="btn" onClick={() => void rebuildVectors()}>
                    重建向量
                  </button>
                  <button type="button" className="btn danger" onClick={() => void deleteKb()}>
                    删除知识库
                  </button>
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
                    className={`dropzone ${dragging ? 'dragover' : ''}`}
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
                        const files = event.target.files;
                        event.target.value = '';
                        void uploadFiles(files);
                      }}
                    />
                    <div className="dz-icon">⇪</div>
                    <div className="dz-title">
                      {uploading ? '正在上传…' : '拖拽文件到此处，或点击选择'}
                    </div>
                    <div className="dz-hint">
                      支持 PDF / DOCX / XLSX / PPTX / CSV / MD / TXT / HTML / EML · 单文件 ≤{' '}
                      {health?.max_upload_mb ?? 50}MB
                    </div>
                  </div>

                  <div className="card section">
                    <div className="section-head">
                      <h3>文档</h3>
                      <span className="muted">
                        {docsLoading
                          ? '加载中…'
                          : `${docs.length} 个文档${
                              docs.some((doc) => ['pending', 'processing'].includes(doc.status))
                                ? ` · ${docs.filter((doc) => ['pending', 'processing'].includes(doc.status)).length} 个处理中`
                                : ` · ${docs.filter((doc) => doc.status === 'ready').length} 个已就绪`
                            }`}
                      </span>
                    </div>
                    <div className="table-wrap">
                      <table className="table">
                        <thead>
                          <tr>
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
                              <td colSpan={6} className="muted" style={{ padding: 22, textAlign: 'center' }}>
                                {docsLoading ? '加载中…' : '还没有文档，先上传一个试试'}
                              </td>
                            </tr>
                          ) : (
                            docs.map((doc) => {
                              const ext = (doc.ext || '').replace('.', '').toUpperCase() || 'FILE';
                              const qualityLine = renderMetaLine(doc);
                              const warnings = Array.isArray(doc.quality?.warnings)
                                ? doc.quality.warnings
                                : [];
                              const evalStatus = doc.eval_status || '';
                              return (
                                <tr key={doc.id}>
                                  <td>
                                    <div className="doc-name">
                                      <span className="file-ext">{ext}</span>
                                      <div style={{ minWidth: 0 }}>
                                        <div className="name">{doc.name}</div>
                                        {qualityLine ? (
                                          <div className="doc-quality">{qualityLine}</div>
                                        ) : null}
                                        {evalStatus === 'generating' || evalStatus === 'pending' ? (
                                          <div className="doc-quality">评测集：生成中…</div>
                                        ) : evalStatus === 'failed' ? (
                                          <div className="warn-text">
                                            评测集生成失败：{doc.eval_error || '未知错误'}
                                          </div>
                                        ) : evalStatus === 'disabled' ? (
                                          <div className="doc-quality">评测集：未启用（未配置 LLM）</div>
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
                                      disabled={doc.status !== 'ready' || !config.answer}
                                      title={!config.answer ? '未配置 LLM' : undefined}
                                      onClick={() => void regenerateEval(doc)}
                                    >
                                      评测集
                                    </button>
                                    <button
                                      type="button"
                                      className="link-btn"
                                      disabled={['processing', 'pending'].includes(doc.status)}
                                      onClick={() => void reindexDocument(doc)}
                                    >
                                      重解析
                                    </button>
                                    <button
                                      type="button"
                                      className="link-btn danger"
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
                  <form className="inline-form" onSubmit={submitSearch}>
                    <div className="grow field" style={{ margin: 0 }}>
                      <input
                        type="search"
                        value={searchQuery}
                        onChange={(event) => setSearchQuery(event.target.value)}
                        placeholder="输入问题，例如：E-201 设备的最大工作压力是多少？"
                        autoComplete="off"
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
                    />
                    <button type="submit" className="btn primary" disabled={searching}>
                      {searching ? '检索中…' : '检索'}
                    </button>
                  </form>

                  <div className="search-body">
                    {searching ? <p className="faint">检索中…</p> : null}
                    {!searching && !searchResult ? (
                      <p className="faint">输入问题测试当前知识库的检索效果。</p>
                    ) : null}
                    {searchResult && !searchResult.hits.length && !searching ? (
                      <p className="faint">
                        没有检索到相关内容
                        {searchResult.dropped ? `（已过滤 ${searchResult.dropped} 条低分结果）` : ''}
                        ，可以换个说法，或调低 min_score。
                      </p>
                    ) : null}
                    {searchResult && searchResult.hits.length ? (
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

              {tab === 'chat' ? <ChatPanel key={kb.id} kb={kb} config={config} /> : null}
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
          onClose={() => setChunkModal(null)}
          onPage={(offset) => void openChunks(chunkModal.doc, offset)}
        />
      ) : null}
      {dialog}
    </>
  );
}

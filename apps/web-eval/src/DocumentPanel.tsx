import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@shared/api';
import { UploadStatusPanel, useUploadQueue } from '@shared/upload';
import type { ChunkPage, Config, DocumentOut, Health, KnowledgeBase } from '@shared/types';
import {
  LinkText,
  Modal,
  StatusPill,
  fmtBytes,
  fmtTime,
  useConfirm,
  useToast,
} from '@shared/ui';
import {
  ParseDetailsModal,
  acceptFromHealth,
  formatHint,
  qualitySummary,
} from '@shared/parse';

type StepState = 'done' | 'active' | 'error' | 'idle';

// ``indexed`` means parsing succeeded but vector sync is still pending (`error`
// is set when that sync failed and needs a retry).
function isBusyDoc(doc: DocumentOut): boolean {
  return (
    doc.status === 'pending' ||
    doc.status === 'processing' ||
    (doc.status === 'indexed' && !doc.error)
  );
}

function parseStep(doc: DocumentOut): StepState {
  if (doc.status === 'ready') return 'done';
  if (doc.status === 'failed') return 'error';
  if (['pending', 'processing'].includes(doc.status)) return 'active';
  return 'idle';
}

function vectorStep(doc: DocumentOut): StepState {
  if (doc.status === 'ready') return 'done';
  if (doc.status === 'failed') return 'error';
  if (doc.status === 'indexed') return doc.error ? 'error' : 'active';
  return 'idle';
}

function evalStep(doc: DocumentOut): StepState {
  const status = doc.eval_status || '';
  if (status === 'ready') return 'done';
  if (status === 'failed') return 'error';
  if (['pending', 'generating'].includes(status)) return 'active';
  return 'idle';
}

function renderQuality(doc: DocumentOut): string {
  const summary = qualitySummary(doc.quality);
  return summary ? `解析：${summary}` : '';
}

function DocProgress({ doc, hasLlm }: { doc: DocumentOut; hasLlm: boolean }) {
  const evalStatus = doc.eval_status || '';
  let detail: string | null = null;
  let detailTone: 'muted' | 'warn' | 'err' = 'muted';

  if (doc.status === 'pending') {
    detail = '排队等待解析…';
  } else if (doc.status === 'processing') {
    detail = '正在解析、分片并写入向量索引…';
  } else if (doc.status === 'failed') {
    detail = doc.error || '解析或向量入库失败';
    detailTone = 'err';
  } else if (doc.status === 'indexed') {
    if (doc.error) {
      detail = doc.error;
      detailTone = 'err';
    } else {
      detail = '正在写入向量索引…';
    }
  } else if (doc.status === 'ready') {
    if (['pending', 'generating'].includes(evalStatus)) {
      detail = '正在根据分块自动生成评测集…';
    } else if (evalStatus === 'failed') {
      detail = `评测集生成失败：${doc.eval_error || '未知错误'}`;
      detailTone = 'warn';
    } else if (evalStatus === 'disabled' || (!hasLlm && !evalStatus)) {
      detail = '未配置 LLM，暂未生成评测集';
    } else if (!evalStatus) {
      detail = '等待生成评测集…';
    }
  }

  const detailClass =
    detailTone === 'err' ? 'err-text' : detailTone === 'warn' ? 'warn-text' : 'doc-quality';

  return (
    <div className="doc-progress">
      <div className="doc-steps">
        <span className={`doc-step ${parseStep(doc)}`}>解析分片</span>
        <span className={`doc-step ${vectorStep(doc)}`}>向量入库</span>
        <span className={`doc-step ${evalStep(doc)}`}>自动评测集</span>
      </div>
      {detail ? <div className={detailClass}>{detail}</div> : null}
    </div>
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
                title="复制分块 ID，用于手工用例标注"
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
            <div className="hit-text">
              <LinkText text={item.text} />
            </div>
          </div>
        ))}
        {!loading && page && !page.items.length ? <p className="faint">没有分块</p> : null}
      </div>
    </Modal>
  );
}

export default function DocumentPanel({
  kb,
  config,
  health,
  onChanged,
}: {
  kb: KnowledgeBase;
  config: Config;
  health: Health | null;
  onChanged: () => void;
}) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [docsLoading, setDocsLoading] = useState(false);
  const uploadQueue = useUploadQueue();
  const uploading = uploadQueue.state.active;
  const [dragging, setDragging] = useState(false);
  const [pollBoost, setPollBoost] = useState(0);
  const [chunkModal, setChunkModal] = useState<{
    doc: DocumentOut;
    offset: number;
    page: ChunkPage | null;
    loading: boolean;
  } | null>(null);
  const [detailDoc, setDetailDoc] = useState<DocumentOut | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const kbIdRef = useRef(kb.id);

  useEffect(() => {
    kbIdRef.current = kb.id;
    return () => {
      kbIdRef.current = '';
    };
  }, [kb.id]);

  const loadDocs = useCallback(async (): Promise<DocumentOut[]> => {
    const targetKbId = kb.id;
    try {
      const items = await api<DocumentOut[]>(`/knowledge-bases/${targetKbId}/documents`);
      if (kbIdRef.current === targetKbId) setDocs(items);
      return items;
    } catch (error) {
      if (kbIdRef.current === targetKbId) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
      return [];
    }
  }, [kb.id, toast]);

  useEffect(() => {
    let cancelled = false;
    setDocs([]);
    setChunkModal(null);
    setDocsLoading(true);
    api<DocumentOut[]>(`/knowledge-bases/${kb.id}/documents`)
      .then((items) => {
        if (cancelled) return;
        setDocs(items);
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
  }, [kb.id, toast]);

  const hasBusyDocs = useMemo(
    () =>
      docs.some(
        (doc) =>
          isBusyDoc(doc) || ['pending', 'generating'].includes(doc.eval_status || ''),
      ),
    [docs],
  );

  useEffect(() => {
    if (!pollBoost) return;
    const timer = window.setTimeout(() => setPollBoost(0), 10000);
    return () => window.clearTimeout(timer);
  }, [pollBoost]);

  useEffect(() => {
    if (!hasBusyDocs && !pollBoost) return;
    const targetKbId = kb.id;
    const timer = window.setInterval(async () => {
      try {
        const items = await api<DocumentOut[]>(`/knowledge-bases/${targetKbId}/documents`);
        if (kbIdRef.current !== targetKbId) return;
        setDocs(items);
        onChanged();
      } catch {
        // transient polling error: keep the current document list
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [hasBusyDocs, pollBoost, kb.id, onChanged]);

  const uploadFiles = async (files: FileList | File[] | null) => {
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
        toast(`已接收 ${result.accepted.length} 个文件，正在解析并生成评测集`, 'ok');
      }
      if (result.accepted.length || result.rejected.length) {
        await loadDocs();
        if (kbIdRef.current !== targetKbId) return;
        setPollBoost((value) => value + 1);
        onChanged();
      }
    } catch (error) {
      if (kbIdRef.current === targetKbId) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }
  };

  const openChunks = async (doc: DocumentOut, offset: number) => {
    const targetKbId = kb.id;
    setChunkModal({ doc, offset, page: null, loading: true });
    try {
      const page = await api<ChunkPage>(`/documents/${doc.id}/chunks?offset=${offset}&limit=20`);
      if (kbIdRef.current !== targetKbId) return;
      setChunkModal((current) =>
        current && current.doc.id === doc.id ? { ...current, page, loading: false } : current,
      );
    } catch (error) {
      if (kbIdRef.current !== targetKbId) return;
      setChunkModal(null);
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const reindexDocument = async (doc: DocumentOut) => {
    const targetKbId = kb.id;
    const ok = await confirm({
      title: '重新解析文档',
      message: `确定重新解析「${doc.name}」吗？会重新读取原文件、重新分块并重算向量，同时重建该文档的自动评测集；分块 ID 会变化，基于旧分块的引用将失效。`,
      confirmText: '开始重新解析',
      danger: false,
    });
    if (!ok || kbIdRef.current !== targetKbId) return;
    try {
      await api(`/documents/${doc.id}/reindex`, { method: 'POST' });
      if (kbIdRef.current !== targetKbId) return;
      toast('已开始重新解析，完成后分块与评测集会更新', 'ok');
      setPollBoost((value) => value + 1);
      await loadDocs();
      if (kbIdRef.current === targetKbId) onChanged();
    } catch (error) {
      if (kbIdRef.current === targetKbId) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }
  };

  const regenerateEval = async (doc: DocumentOut) => {
    const targetKbId = kb.id;
    const ok = await confirm({
      title: '重新生成评测集',
      message: `确定基于「${doc.name}」的当前分块重新生成评测集吗？需要调用 LLM，已有的自动评测集会被替换。`,
      confirmText: '开始生成',
      danger: false,
    });
    if (!ok || kbIdRef.current !== targetKbId) return;
    try {
      await api(`/documents/${doc.id}/eval-dataset`, { method: 'POST' });
      if (kbIdRef.current !== targetKbId) return;
      toast('正在重新生成评测集', 'ok');
      setPollBoost((value) => value + 1);
      await loadDocs();
      if (kbIdRef.current === targetKbId) onChanged();
    } catch (error) {
      if (kbIdRef.current === targetKbId) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }
  };

  const deleteDocument = async (doc: DocumentOut) => {
    const targetKbId = kb.id;
    const ok = await confirm({
      title: '删除文档',
      message: `确定删除「${doc.name}」及其分块、向量和自动评测集吗？`,
    });
    if (!ok || kbIdRef.current !== targetKbId) return;
    try {
      await api(`/documents/${doc.id}`, { method: 'DELETE' });
      if (kbIdRef.current !== targetKbId) return;
      await loadDocs();
      if (kbIdRef.current !== targetKbId) return;
      onChanged();
      toast('文档已删除', 'ok');
    } catch (error) {
      if (kbIdRef.current === targetKbId) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }
  };

  const processingCount = docs.filter(isBusyDoc).length;
  const readyCount = docs.filter((doc) => doc.status === 'ready').length;
  const evalReadyCount = docs.filter((doc) => doc.eval_status === 'ready').length;

  return (
    <div className="card section">
      <div className="section-head">
        <div>
          <h3>文档与评测集生成</h3>
          <span className="muted">
            上传后自动完成 解析分片 → 向量入库 → 根据分块生成评测集
          </span>
        </div>
        <span className="muted">
          {docsLoading
            ? '加载中…'
            : `${docs.length} 个文档 · ${readyCount} 个已就绪${
                processingCount ? ` · ${processingCount} 个处理中` : ''
              }${evalReadyCount ? ` · ${evalReadyCount} 个评测集已生成` : ''}`}
        </span>
      </div>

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
          accept={acceptFromHealth(health)}
          onChange={(event) => {
            const files = event.target.files ? [...event.target.files] : [];
            event.target.value = '';
            void uploadFiles(files);
          }}
        />
        <div className="dz-icon">⇪</div>
        <div className="dz-copy">
          <div className="dz-title">
            {uploading
              ? `正在上传 ${
                  uploadQueue.state.total
                    ? `${uploadQueue.state.uploaded} / ${uploadQueue.state.total}`
                    : '…'
                }`
              : '拖拽文档到此处，或点击选择'}
          </div>
          <div className="dz-hint">
            {formatHint(health)}
            {health?.ocr?.available ? ' · OCR 已启用' : ''} · 单文件 ≤{' '}
            {health?.max_upload_mb ?? 50}MB
          </div>
        </div>
        <span className="btn sm dz-action">{uploading ? '上传中…' : '选择文件'}</span>
      </div>

      <UploadStatusPanel
        state={uploadQueue.state}
        onCancel={uploadQueue.cancel}
        onDismiss={uploadQueue.dismiss}
      />

      {!config.answer ? (
        <div className="notice">
          当前服务未配置 LLM：文档仍可解析、分片和向量入库，但不会自动生成评测集，也无法运行答案评测；可先使用手工用例。
        </div>
      ) : null}

      <div className="table-wrap" style={{ marginTop: 14 }}>
        <table className="table">
          <thead>
            <tr>
              <th>文件名</th>
              <th>处理进度</th>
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
                  {docsLoading
                    ? '加载中…'
                    : '还没有文档，上传后会自动解析、分片、向量入库并根据分块生成评测集'}
                </td>
              </tr>
            ) : (
              docs.map((doc) => {
                const ext = (doc.ext || '').replace('.', '').toUpperCase() || 'FILE';
                const qualityLine = renderQuality(doc);
                const warnings = Array.isArray(doc.quality?.warnings)
                  ? doc.quality.warnings
                  : [];
                return (
                  <tr key={doc.id}>
                    <td>
                      <div className="doc-name">
                        <span className="file-ext">{ext}</span>
                        <div style={{ minWidth: 0 }}>
                          <div className="name">{doc.name}</div>
                          {qualityLine || doc.status === 'ready' ? (
                            <div className="doc-quality">
                              {qualityLine}
                              {qualityLine ? ' · ' : ''}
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
                        </div>
                      </div>
                    </td>
                    <td>
                      <DocProgress doc={doc} hasLlm={config.answer} />
                    </td>
                    <td>
                      <StatusPill status={doc.status} />
                      <div className="doc-quality">{doc.chunk_count} 个分块</div>
                    </td>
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
                        title={
                          !config.answer
                            ? '未配置 LLM'
                            : '仅基于当前分块重新生成评测集，不重新解析文档或重算向量'
                        }
                        onClick={() => void regenerateEval(doc)}
                      >
                        重建评测集
                      </button>
                      <button
                        type="button"
                        className="link-btn"
                        disabled={isBusyDoc(doc)}
                        title="重新读取原文件并重新分块，会重算向量并重建自动评测集；分块 ID 会变化"
                        onClick={() => void reindexDocument(doc)}
                      >
                        重新解析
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
      {detailDoc ? (
        <ParseDetailsModal doc={detailDoc} onClose={() => setDetailDoc(null)} />
      ) : null}
      {dialog}
    </div>
  );
}

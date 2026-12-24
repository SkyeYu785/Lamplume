import { useCallback, useEffect, useRef, useState } from 'react';
import { uploadDocuments, type UploadDocumentsResult } from './documents';

export type UploadIssue = { name: string; reason: string };

export type UploadQueueState = {
  active: boolean;
  cancelled: boolean;
  total: number;
  uploaded: number;
  accepted: number;
  rejected: number;
  failed: number;
  current: string[];
  issues: UploadIssue[];
  authRequired: boolean;
};

const EMPTY_UPLOAD_STATE: UploadQueueState = {
  active: false,
  cancelled: false,
  total: 0,
  uploaded: 0,
  accepted: 0,
  rejected: 0,
  failed: 0,
  current: [],
  issues: [],
  authRequired: false,
};

/** Shared upload queue state: total progress, cancellation, and full issue list. */
export function useUploadQueue() {
  const [state, setState] = useState<UploadQueueState>(EMPTY_UPLOAD_STATE);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      controllerRef.current?.abort();
      controllerRef.current = null;
    },
    [],
  );

  const start = useCallback(
    async (kbId: string, files: File[]): Promise<UploadDocumentsResult | null> => {
      if (!files.length) return null;
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      setState({
        ...EMPTY_UPLOAD_STATE,
        active: true,
        total: files.length,
        current: files.slice(0, 20).map((file) => file.name),
      });
      try {
        const result = await uploadDocuments(kbId, files, {
          signal: controller.signal,
          onProgress: (progress) => {
            if (controllerRef.current !== controller) return;
            setState((current) => ({
              ...current,
              active: true,
              total: progress.total,
              uploaded: progress.uploaded,
              accepted: progress.accepted,
              rejected: progress.rejected,
              failed: progress.failed,
              current: progress.current,
            }));
          },
        });
        if (controllerRef.current === controller) {
          controllerRef.current = null;
          const failedNames = result.failed.reduce(
            (count, batch) => count + batch.names.length,
            0,
          );
          const issues: UploadIssue[] = [
            ...result.rejected.map((item) => ({ name: item.name, reason: item.reason })),
            ...result.failed.flatMap((batch) =>
              batch.names.map((name) => ({ name, reason: batch.error })),
            ),
          ];
          setState({
            active: false,
            cancelled: result.cancelled,
            total: files.length,
            uploaded: result.cancelled
              ? result.accepted.length + result.rejected.length + failedNames
              : files.length,
            accepted: result.accepted.length,
            rejected: result.rejected.length,
            failed: failedNames,
            current: [],
            issues,
            authRequired: result.authRequired,
          });
        }
        return result;
      } catch (error) {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
          setState((current) => ({ ...current, active: false, current: [] }));
        }
        throw error;
      }
    },
    [],
  );

  const cancel = useCallback(() => {
    controllerRef.current?.abort();
  }, []);

  const dismiss = useCallback(() => {
    if (controllerRef.current) return;
    setState(EMPTY_UPLOAD_STATE);
  }, []);

  return { state, start, cancel, dismiss };
}

export function UploadStatusPanel({
  state,
  onCancel,
  onDismiss,
}: {
  state: UploadQueueState;
  onCancel: () => void;
  onDismiss: () => void;
}) {
  if (!state.active && !state.total) return null;
  const pct = state.total ? Math.min(100, Math.round((state.uploaded / state.total) * 100)) : 0;
  const title = state.active
    ? state.total
      ? `正在上传 ${state.uploaded} / ${state.total}`
      : '正在上传…'
    : state.cancelled
      ? `已取消上传（已完成 ${state.uploaded} / ${state.total}）`
      : state.issues.length
        ? `上传完成：成功 ${state.accepted}，跳过 ${state.rejected}，失败 ${state.failed}`
        : `上传完成：已接收 ${state.accepted} 个文件`;

  return (
    <div
      className={`upload-status${state.active ? ' active' : ''}${
        state.cancelled ? ' cancelled' : ''
      }`}
      role="status"
      aria-live="polite"
    >
      <div className="upload-status-head">
        <span className="upload-status-title">{title}</span>
        {state.active ? (
          <button type="button" className="btn sm" onClick={onCancel}>
            取消上传
          </button>
        ) : (
          <button type="button" className="link-btn" onClick={onDismiss}>
            关闭
          </button>
        )}
      </div>
      <div
        className="upload-progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
      >
        <span style={{ width: `${pct}%` }} />
      </div>
      <div className="upload-status-meta muted">
        <span>已接收 {state.accepted}</span>
        {state.rejected ? <span> · 跳过 {state.rejected}</span> : null}
        {state.failed ? <span> · 失败 {state.failed}</span> : null}
        {state.active && state.current.length ? (
          <span>
            {' '}
            · 正在上传 {state.current.slice(0, 2).join('、')}
            {state.current.length > 2 ? ` 等 ${state.current.length} 个` : ''}
          </span>
        ) : null}
      </div>
      {state.authRequired ? (
        <div className="err-text" style={{ marginTop: 6, fontSize: 12.5 }}>
          API Key 无效或已失效，请重新输入后再上传。
        </div>
      ) : null}
      {state.issues.length ? (
        <details className="upload-issues">
          <summary>查看全部 {state.issues.length} 条未上传/失败原因</summary>
          <ul>
            {state.issues.map((issue, index) => (
              <li key={`${issue.name}-${index}`}>
                <span className="upload-issue-name">{issue.name}</span>
                <span className="upload-issue-reason">{issue.reason}</span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

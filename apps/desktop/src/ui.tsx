import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';

/* ------------------------------------------------------------------ toasts */
export type ToastKind = 'notice' | 'success' | 'error';

type ToastItem = {
  id: number;
  kind: ToastKind;
  text: string;
};

type ToastApi = {
  notice: (text: string, options?: { duration?: number }) => void;
  success: (text: string, options?: { duration?: number }) => void;
  error: (text: string, options?: { duration?: number }) => void;
  clear: () => void;
};

const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error('useToast 必须在 ToastProvider 内使用');
  return api;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const seq = useRef(0);
  const timers = useRef<Map<number, number>>(new Map());

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id);
    if (timer) {
      window.clearTimeout(timer);
      timers.current.delete(id);
    }
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const clear = useCallback(() => {
    timers.current.forEach((timer) => window.clearTimeout(timer));
    timers.current.clear();
    setItems([]);
  }, []);

  const push = useCallback(
    (kind: ToastKind, text: string, options?: { duration?: number }) => {
      const id = ++seq.current;
      const duration = options?.duration ?? (kind === 'error' ? 4000 : 2600);
      setItems((current) => {
        const next = [...current, { id, kind, text }];
        return next.length > 3 ? next.slice(next.length - 3) : next;
      });
      if (duration > 0) {
        const timer = window.setTimeout(() => dismiss(id), duration);
        timers.current.set(id, timer);
      }
    },
    [dismiss],
  );

  useEffect(
    () => () => {
      timers.current.forEach((timer) => window.clearTimeout(timer));
      timers.current.clear();
    },
    [],
  );

  const api = useMemo<ToastApi>(
    () => ({
      notice: (text, options) => push('notice', text, options),
      success: (text, options) => push('success', text, options),
      error: (text, options) => push('error', text, options),
      clear,
    }),
    [push, clear],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toast-stack" aria-live="polite">
        {items.map((item) => (
          <div
            key={item.id}
            className={`toast ${item.kind}`}
            role={item.kind === 'error' ? 'alert' : 'status'}
            onClick={() => dismiss(item.id)}
          >
            {item.text}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

/* ------------------------------------------------------------------- modal */
const FOCUSABLE_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])';

function getFocusable(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => el.offsetParent !== null || el === document.activeElement,
  );
}

export function Modal({
  title,
  onClose,
  children,
  footer,
  busy = false,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  busy?: boolean;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    restoreRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = dialogRef.current;
    if (dialog && !dialog.contains(document.activeElement)) {
      const frame = window.requestAnimationFrame(() => {
        if (!dialog.contains(document.activeElement)) {
          const first = getFocusable(dialog)[0];
          (first ?? dialog).focus();
        }
      });
      return () => {
        window.cancelAnimationFrame(frame);
        const prev = restoreRef.current;
        if (prev && document.contains(prev)) prev.focus();
      };
    }
    return () => {
      const prev = restoreRef.current;
      if (prev && document.contains(prev)) prev.focus();
    };
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (!busy) onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const dialog = dialogRef.current;
      if (!dialog) return;
      const focusables = getFocusable(dialog);
      if (!focusables.length) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !dialog.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  return createPortal(
    <div className="modal-backdrop">
      <div
        className="modal"
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="modal-head">
          <h3 id={titleId}>{title}</h3>
          <button
            type="button"
            className="modal-close"
            aria-label="关闭"
            disabled={busy}
            onClick={onClose}
          >
            ×
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer ? <div className="modal-foot">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
}

/* ---------------------------------------------------------------- tooltip */
export function InfoTip({ label, children }: { label: string; children: ReactNode }) {
  const id = useId();
  return (
    <span className="tooltip-wrap">
      <button type="button" className="info-btn" aria-label={label} aria-describedby={id}>
        <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <circle cx="10" cy="10" r="7.5" stroke="currentColor" strokeWidth="1.5" />
          <path d="M10 9.2v4.3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <circle cx="10" cy="6.5" r="0.9" fill="currentColor" />
        </svg>
      </button>
      <span className="tooltip-bubble" id={id} role="tooltip">
        {children}
      </span>
    </span>
  );
}

export function ConfirmDialog({
  title,
  children,
  confirmText = '确认',
  cancelText = '取消',
  busyText = '处理中…',
  danger = false,
  busy = false,
  alternate,
  onConfirm,
  onCancel,
}: {
  title: string;
  children: ReactNode;
  confirmText?: string;
  cancelText?: string;
  busyText?: string;
  danger?: boolean;
  busy?: boolean;
  alternate?: { label: string; onClick: () => void };
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Modal
      title={title}
      busy={busy}
      onClose={onCancel}
      footer={
        <>
          <button type="button" className="ghost" disabled={busy} onClick={onCancel} autoFocus>
            {cancelText}
          </button>
          {alternate && (
            <button type="button" className="secondary" disabled={busy} onClick={alternate.onClick}>
              {alternate.label}
            </button>
          )}
          <button
            type="button"
            className={danger ? 'danger' : 'primary'}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? busyText : confirmText}
          </button>
        </>
      }
    >
      {children}
    </Modal>
  );
}

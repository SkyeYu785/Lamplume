import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';

/* ------------------------------------------------------------------ toasts */
type ToastTone = '' | 'ok' | 'err' | 'warn';
type ToastItem = { id: number; message: string; tone: ToastTone };

const ToastContext = createContext<(message: string, tone?: ToastTone) => void>(() => {});

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const seed = useRef(0);

  const push = useCallback((message: string, tone: ToastTone = '') => {
    const id = ++seed.current;
    setItems((current) => [...current, { id, message, tone }]);
    window.setTimeout(() => {
      setItems((current) => current.filter((item) => item.id !== id));
    }, 4200);
  }, []);

  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toast-root" aria-live="assertive">
        {items.map((item) => (
          <div key={item.id} className={`toast ${item.tone}`}>
            {item.message}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

/* ------------------------------------------------------------------- modal */
export function Modal({
  title,
  onClose,
  children,
  footer,
  width,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  return createPortal(
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={width ? { width: `min(${width}px, 100%)` } : undefined}
      >
        <div className="modal-head">
          <h3>{title}</h3>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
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

/* ----------------------------------------------------------------- confirm */
export type ConfirmOptions = {
  title: string;
  message: string;
  confirmText?: string;
  danger?: boolean;
};

export function useConfirm() {
  const resolver = useRef<((value: boolean) => void) | null>(null);
  const [options, setOptions] = useState<ConfirmOptions | null>(null);

  const confirm = useCallback((next: ConfirmOptions) => {
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
      setOptions(next);
    });
  }, []);

  const finish = (value: boolean) => {
    resolver.current?.(value);
    resolver.current = null;
    setOptions(null);
  };

  const dialog: ReactNode = options ? (
    <Modal
      title={options.title}
      onClose={() => finish(false)}
      footer={
        <>
          <button type="button" className="btn" onClick={() => finish(false)}>
            取消
          </button>
          <button
            type="button"
            className={`btn ${options.danger === false ? 'primary' : 'danger'}`}
            onClick={() => finish(true)}
          >
            {options.confirmText ?? '确认删除'}
          </button>
        </>
      }
    >
      <p className="muted">{options.message}</p>
    </Modal>
  ) : null;

  return { confirm, dialog };
}

/* ------------------------------------------------------------------ select */
export type SelectOption = { value: string; label: string };

export function Select({
  value,
  onChange,
  options,
  title,
  label,
  disabled,
  className,
}: {
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  title?: string;
  label?: string;
  disabled?: boolean;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const current = options.find((option) => option.value === value) ?? options[0];

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [open]);

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  return (
    <div
      className={`select ${open ? 'open' : ''} ${className ?? ''}`}
      ref={ref}
      onKeyDown={(event) => {
        if (event.key === 'Escape') setOpen(false);
      }}
    >
      <select value={value} onChange={(event) => onChange(event.target.value)} aria-hidden tabIndex={-1}>
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="select-trigger"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={label && current ? `${label}：${current.label}` : undefined}
        title={title}
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="select-value">{current?.label ?? ''}</span>
        <span className="select-chevron" aria-hidden="true" />
      </button>
      <div className="select-menu" role="listbox" hidden={!open}>
        {options.map((option) => (
          <div
            key={option.value}
            role="option"
            aria-selected={option.value === value}
            className={`select-option ${option.value === value ? 'is-active' : ''}`}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              setOpen(false);
              if (option.value !== value) onChange(option.value);
            }}
          >
            <span className="select-option-label">{option.label}</span>
            <span className="select-check" aria-hidden="true">
              ✓
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- display */
const STATUS: Record<string, [string, string]> = {
  pending: ['待处理', 'warn'],
  processing: ['解析中', 'info'],
  indexed: ['已索引（向量待同步）', 'warn'],
  ready: ['已就绪', 'ok'],
  failed: ['失败', 'err'],
  running: ['运行中', 'info'],
  done: ['已完成', 'ok'],
};

export function StatusPill({ status }: { status: string }) {
  const [label, tone] = STATUS[status] ?? [status || '未知', ''];
  return <span className={`pill ${tone}`}>{label}</span>;
}

export function EmptyState({
  icon = '◈',
  title,
  text,
  action,
}: {
  icon?: string;
  title: string;
  text: string;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon">{icon}</div>
      <h2>{title}</h2>
      <p>{text}</p>
      {action}
    </div>
  );
}

export function fmtBytes(bytes: number | null | undefined): string {
  const size = Number(bytes) || 0;
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

export function fmtPct(value: number | undefined | null): string {
  return typeof value === 'number' ? `${(value * 100).toFixed(1)}%` : '—';
}

export function fmtNum(value: number | undefined | null, digits = 3): string {
  return typeof value === 'number' ? value.toFixed(digits) : '—';
}

export function ciSub(value: number | undefined | null, base: string): string {
  return typeof value === 'number' && value > 0 ? `${base} · 95% CI ±${(value * 100).toFixed(1)}pp` : base;
}

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { setApiKey } from './api';
import { Icon, type IconName } from './icons';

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
const FOCUSABLE_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])';

const modalStack: symbol[] = [];

function isVisibleFocusable(el: HTMLElement) {
  if (el.hidden || el.closest('[hidden]') || el.getAttribute('aria-hidden') === 'true') return false;
  if (typeof el.checkVisibility === 'function') return el.checkVisibility();
  if (el.offsetParent !== null) return true;
  // jsdom has no layout, so fall back to computed styles when offsetParent is unavailable.
  const style = window.getComputedStyle(el);
  return style.display !== 'none' && style.visibility !== 'hidden';
}

function getFocusable(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(isVisibleFocusable);
}

export function Modal({
  title,
  onClose,
  children,
  footer,
  width,
  busy = false,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
  /** While busy, Escape/backdrop/close button are ignored to avoid cancelling an in-flight action. */
  busy?: boolean;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  const busyRef = useRef(busy);
  onCloseRef.current = onClose;
  busyRef.current = busy;

  useEffect(() => {
    restoreRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = dialogRef.current;
    if (dialog && !dialog.contains(document.activeElement)) {
      const first = getFocusable(dialog)[0];
      (first ?? dialog).focus();
    }
    return () => {
      const previous = restoreRef.current;
      if (previous && previous.isConnected && typeof previous.focus === 'function') {
        previous.focus();
      }
    };
  }, []);

  useEffect(() => {
    const token = Symbol('modal');
    modalStack.push(token);
    const onKey = (event: KeyboardEvent) => {
      if (modalStack[modalStack.length - 1] !== token) return;
      if (event.key === 'Escape') {
        if (!busyRef.current) onCloseRef.current();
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
    return () => {
      window.removeEventListener('keydown', onKey);
      const index = modalStack.indexOf(token);
      if (index >= 0) modalStack.splice(index, 1);
    };
  }, []);

  return createPortal(
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (!busy && event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="modal"
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-busy={busy || undefined}
        style={width ? { width: `min(${width}px, 100%)` } : undefined}
      >
        <div className="modal-head">
          <h3 id={titleId}>{title}</h3>
          <button
            type="button"
            className="icon-btn"
            onClick={() => {
              if (!busy) onClose();
            }}
            aria-label="关闭"
            disabled={busy}
          >
            <Icon name="x" size={16} />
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
              <Icon name="check" size={14} />
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ brand */
export function LogoMark({ size = 26, className }: { size?: number; className?: string }) {
  const uid = useId().replace(/:/g, '');
  const tileId = `${uid}-tile`;
  const featherId = `${uid}-feather`;
  const maskId = `${uid}-mask`;
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 64 64"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={tileId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#2A3442" />
          <stop offset="1" stopColor="#121923" />
        </linearGradient>
        <linearGradient id={featherId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#FDE8BC" />
          <stop offset="0.45" stopColor="#F3BE70" />
          <stop offset="1" stopColor="#D4822F" />
        </linearGradient>
        <mask id={maskId}>
          <rect width="64" height="64" fill="#000" />
          <path
            d="M31.5 50C24.5 44 19.5 36.5 19.5 28.5 19.5 17.5 26 9.5 37.5 6.5 39.5 13.5 44 19.5 45.5 28 46.8 37 41.5 44.5 32.5 50Z"
            fill="#fff"
          />
          <path
            d="M30.5 58C31.5 47 33.5 28 36.5 7.5"
            fill="none"
            stroke="#000"
            strokeWidth="2.8"
            strokeLinecap="round"
          />
          <path
            d="M32 42.5 25 37.5M32.8 34 24 28M33.6 26 27.5 19.5"
            fill="none"
            stroke="#000"
            strokeWidth="2.2"
            strokeLinecap="round"
          />
          <path
            d="M33.6 43 41 37M34.4 35 43 28M35.2 27 41.5 20"
            fill="none"
            stroke="#000"
            strokeWidth="2.2"
            strokeLinecap="round"
          />
        </mask>
      </defs>
      <rect x="2" y="2" width="60" height="60" rx="14" fill={`url(#${tileId})`} />
      <g mask={`url(#${maskId})`}>
        <rect width="64" height="64" fill={`url(#${featherId})`} />
      </g>
    </svg>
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
  cancelled: ['已取消', 'warn'],
};

export function StatusPill({ status }: { status: string }) {
  const [label, tone] = STATUS[status] ?? [status || '未知', ''];
  return <span className={`pill ${tone}`}>{label}</span>;
}

export function EmptyState({
  icon = 'sparkle',
  title,
  text,
  action,
}: {
  icon?: IconName;
  title: string;
  text: string;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <Icon name={icon} size={24} />
      </div>
      <h2>{title}</h2>
      <p>{text}</p>
      {action}
    </div>
  );
}

const INLINE_LINK_RE = /\[((?:\\.|[^\]\\\n])+)\]\((https?:\/\/[^)\s]+)\)/g;
const INLINE_ESCAPE_RE = /\\([\\\[\]])/g;

/** Render plain text while turning `[label](https://...)` into links. */
export function LinkText({ text }: { text: string }) {
  const nodes: ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const match of text.matchAll(INLINE_LINK_RE)) {
    const index = match.index ?? 0;
    if (index > last) nodes.push(text.slice(last, index));
    nodes.push(
      <a key={key++} href={match[2]} target="_blank" rel="noreferrer noopener">
        {match[1].replace(INLINE_ESCAPE_RE, '$1')}
      </a>,
    );
    last = index + match[0].length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return <>{nodes}</>;
}

export function ApiKeyGate({
  onSubmitted,
  error,
}: {
  onSubmitted: () => void;
  error?: string;
}) {
  const [value, setValue] = useState('');
  const [localError, setLocalError] = useState('');

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const key = value.trim();
    if (!key) {
      setLocalError('请输入 API Key');
      return;
    }
    setLocalError('');
    setApiKey(key);
    onSubmitted();
  };

  return (
    <div className="card auth-gate">
      <div className="empty">
        <div className="empty-icon">
          <Icon name="sparkle" size={24} />
        </div>
        <h2>需要 API Key</h2>
        <p>
          请输入桌面端启动页显示的 API Key。局域网访问时可在桌面端复制；本机浏览器通常会自动获取。
        </p>
        <form className="inline-form auth-gate-form" onSubmit={submit}>
          <div className="field grow">
            <input
              type="password"
              value={value}
              onChange={(event) => setValue(event.target.value)}
              placeholder="lmp_..."
              autoFocus
              spellCheck={false}
              autoComplete="off"
            />
          </div>
          <button type="submit" className="btn primary">
            确认
          </button>
        </form>
        {localError || error ? <p className="auth-gate-error">{localError || error}</p> : null}
      </div>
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

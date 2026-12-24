import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Icon, type IconName } from './icons';

export type ThemePreference = 'system' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';

const STORAGE_KEY = 'lamplume.theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';
const META_COLORS: Record<ResolvedTheme, string> = {
  light: '#F4F6F9',
  dark: '#10151C',
};

const OPTIONS: { value: ThemePreference; label: string; icon: IconName }[] = [
  { value: 'system', label: '跟随系统', icon: 'contrast' },
  { value: 'light', label: '浅色', icon: 'sun' },
  { value: 'dark', label: '深色', icon: 'moon' },
];

let currentPreference: ThemePreference | null = null;
let initialized = false;
const listeners = new Set<() => void>();

function readStoredPreference(): ThemePreference {
  if (typeof window === 'undefined') return 'system';
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw;
  } catch {
    // storage disabled: fall back to system preference
  }
  return 'system';
}

function resolvePreference(preference: ThemePreference): ResolvedTheme {
  if (preference === 'system') {
    return typeof window !== 'undefined' && window.matchMedia(DARK_QUERY).matches ? 'dark' : 'light';
  }
  return preference;
}

function applyTheme(preference: ThemePreference): ResolvedTheme {
  const resolved = resolvePreference(preference);
  if (typeof document !== 'undefined') {
    const root = document.documentElement;
    root.dataset.theme = resolved;
    root.dataset.themePref = preference;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', META_COLORS[resolved]);
  }
  return resolved;
}

function notify() {
  listeners.forEach((listener) => listener());
}

export function getThemePreference(): ThemePreference {
  if (currentPreference === null) currentPreference = readStoredPreference();
  return currentPreference;
}

export function setThemePreference(preference: ThemePreference): void {
  currentPreference = preference;
  try {
    window.localStorage.setItem(STORAGE_KEY, preference);
  } catch {
    // storage disabled: still apply for this session
  }
  applyTheme(preference);
  notify();
}

export function initTheme(): void {
  if (initialized || typeof window === 'undefined') return;
  initialized = true;
  currentPreference = readStoredPreference();
  applyTheme(currentPreference);
  const media = window.matchMedia(DARK_QUERY);
  media.addEventListener?.('change', () => {
    if ((currentPreference ?? readStoredPreference()) === 'system') {
      applyTheme('system');
    }
  });
  window.addEventListener('storage', (event) => {
    if (event.key !== STORAGE_KEY) return;
    currentPreference = readStoredPreference();
    applyTheme(currentPreference);
    notify();
  });
}

function subscribeTheme(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useThemePreference(): [ThemePreference, (preference: ThemePreference) => void] {
  const preference = useSyncExternalStore(
    subscribeTheme,
    getThemePreference,
    (): ThemePreference => 'system',
  );
  return [preference, setThemePreference];
}

export function ThemeToggle() {
  const [preference, setPreference] = useThemePreference();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const current = OPTIONS.find((option) => option.value === preference) ?? OPTIONS[0];

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <div className="theme-toggle" ref={ref}>
      <button
        type="button"
        className="icon-btn theme-trigger"
        aria-label={`外观：${current.label}`}
        aria-haspopup="menu"
        aria-expanded={open}
        title={`外观：${current.label}`}
        onClick={() => setOpen((value) => !value)}
      >
        <Icon name={current.icon} size={15} />
      </button>
      {open ? (
        <div className="theme-menu" role="menu" aria-label="外观">
          {OPTIONS.map((option) => (
            <button
              key={option.value}
              type="button"
              role="menuitemradio"
              aria-checked={option.value === preference}
              className={`theme-option ${option.value === preference ? 'is-active' : ''}`}
              onClick={() => {
                setPreference(option.value);
                setOpen(false);
              }}
            >
              <span className="theme-option-icon" aria-hidden="true">
                <Icon name={option.icon} size={15} />
              </span>
              <span>{option.label}</span>
              <span className="theme-option-check" aria-hidden="true">
                <Icon name="check" size={14} />
              </span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

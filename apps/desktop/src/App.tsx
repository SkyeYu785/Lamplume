import { ReactNode, useEffect, useId, useRef, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { open as openDialog } from '@tauri-apps/plugin-dialog';
import { ConfirmDialog, InfoTip, Modal, useToast } from './ui';

type AppConfig = {
  embedding_base_url: string;
  embedding_model: string;
  embedding_api_key: string;
  rerank_enabled: boolean;
  rerank_base_url: string;
  rerank_path: string;
  rerank_model: string;
  rerank_api_key: string;
  llm_base_url: string;
  llm_model: string;
  llm_api_key: string;
  allow_lan: boolean;
  port: number;
  data_dir: string;
};

type ServiceSnapshot = {
  state: 'stopped' | 'starting' | 'ready' | 'not_ready' | 'failed' | string;
  port: number;
  api_base: string;
  allow_lan: boolean;
  lan_base: string;
  detail: string;
  data_dir: string;
  logs: string[];
};

type Page = 'launch' | 'config' | 'logs';
type ProviderKind = 'embedding' | 'rerank' | 'llm';
type TestResult = { ok: boolean; detail: string; checked_at: number };
type ProviderReadiness = 'off' | 'unconfigured' | 'unverified' | 'verified' | 'failed';

const STATE_LABEL: Record<string, string> = {
  stopped: '已停止',
  starting: '启动中',
  ready: '运行中',
  not_ready: '未就绪',
  failed: '异常',
};

const isWindows = /Windows/i.test(navigator.userAgent);

function samePath(a: string, b: string) {
  const normalize = (value: string) => value.trim().replace(/\\/g, '/').replace(/\/+$/, '');
  const left = normalize(a);
  const right = normalize(b);
  return isWindows ? left.toLowerCase() === right.toLowerCase() : left === right;
}

type ValidatedField =
  | 'embedding_base_url'
  | 'embedding_model'
  | 'rerank_base_url'
  | 'rerank_model'
  | 'llm_base_url'
  | 'llm_model';

const VALIDATED_FIELDS: ValidatedField[] = [
  'embedding_base_url',
  'embedding_model',
  'rerank_base_url',
  'rerank_model',
  'llm_base_url',
  'llm_model',
];

function isHttpUrl(value: string) {
  return /^https?:\/\//i.test(value.trim());
}

function filterLogs(lines: string[], query: string) {
  const needle = query.trim().toLowerCase();
  if (!needle) return lines;
  return lines.filter((line) => line.toLowerCase().includes(needle));
}

function lastFailureLog(lines: string[]) {
  const entries = lines.map((line) => line.trim()).filter(Boolean);
  if (!entries.length) return '';
  // Python tracebacks/details are emitted on stderr as "[err]" lines.
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    if (/^\[err\]/i.test(entries[index])) return entries[index];
  }
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    if (/^\[error\]/i.test(entries[index])) return entries[index];
  }
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    if (/error|exception|traceback|failed|失败|错误/i.test(entries[index])) return entries[index];
  }
  return entries[entries.length - 1];
}

function maskApiKeyParts(key: string) {
  if (key.length < 8) return { prefix: '', suffix: '' };
  const prefix = /^([a-z]+_)/i.exec(key)?.[1] ?? '';
  return { prefix, suffix: key.slice(-4) };
}

function MaskedApiKey({ value }: { value: string }) {
  const { prefix, suffix } = maskApiKeyParts(value);
  return (
    <>
      {prefix}
      <span className="secret-masked-dots" aria-hidden="true">
        ••••••••
      </span>
      {suffix}
    </>
  );
}

function validateConfig(config: AppConfig): Partial<Record<ValidatedField, string>> {
  const errors: Partial<Record<ValidatedField, string>> = {};
  if (!config.embedding_base_url.trim()) {
    errors.embedding_base_url = '请填写 Base URL';
  } else if (!isHttpUrl(config.embedding_base_url)) {
    errors.embedding_base_url = '需以 http:// 或 https:// 开头';
  }
  if (!config.embedding_model.trim()) {
    errors.embedding_model = '请填写模型名';
  }
  if (config.rerank_enabled) {
    if (!config.rerank_base_url.trim()) {
      errors.rerank_base_url = '请填写 Base URL';
    } else if (!isHttpUrl(config.rerank_base_url)) {
      errors.rerank_base_url = '需以 http:// 或 https:// 开头';
    }
    if (!config.rerank_model.trim()) {
      errors.rerank_model = '请填写模型名';
    }
  }
  const llmUrl = config.llm_base_url.trim();
  if (llmUrl) {
    if (!isHttpUrl(llmUrl)) {
      errors.llm_base_url = '需以 http:// 或 https:// 开头';
    } else if (!config.llm_model.trim()) {
      errors.llm_model = '填写 Base URL 后需同时填写模型名';
    }
  } else if (config.llm_model.trim()) {
    errors.llm_model = '请先填写 LLM Base URL';
  }
  return errors;
}

const READINESS_LABEL: Record<ProviderKind, Record<ProviderReadiness, string>> = {
  embedding: {
    off: '',
    unconfigured: '未配置',
    unverified: '未验证',
    verified: '已验证',
    failed: '验证失败',
  },
  rerank: {
    off: '未启用',
    unconfigured: '未配置',
    unverified: '未验证',
    verified: '已验证',
    failed: '验证失败',
  },
  llm: {
    off: '未配置',
    unconfigured: '配置不完整',
    unverified: '未验证',
    verified: '已验证',
    failed: '验证失败',
  },
};

function providerSignature(config: AppConfig, kind: ProviderKind) {
  if (kind === 'embedding') {
    return [
      config.embedding_base_url.trim(),
      config.embedding_model.trim(),
      config.embedding_api_key.trim(),
    ].join('\u0000');
  }
  if (kind === 'rerank') {
    return [
      config.rerank_enabled ? '1' : '0',
      config.rerank_base_url.trim(),
      config.rerank_path.trim(),
      config.rerank_model.trim(),
      config.rerank_api_key.trim(),
    ].join('\u0000');
  }
  return [
    config.llm_base_url.trim(),
    config.llm_model.trim(),
    config.llm_api_key.trim(),
  ].join('\u0000');
}

function providerReadiness(
  config: AppConfig,
  verifications: Partial<Record<ProviderKind, TestResult>>,
  kind: ProviderKind,
): ProviderReadiness {
  const errors = validateConfig(config);
  if (kind === 'embedding') {
    if (errors.embedding_base_url || errors.embedding_model) return 'unconfigured';
  } else if (kind === 'rerank') {
    if (!config.rerank_enabled) return 'off';
    if (errors.rerank_base_url || errors.rerank_model) return 'unconfigured';
  } else {
    if (!config.llm_base_url.trim() && !config.llm_model.trim()) return 'off';
    if (errors.llm_base_url || errors.llm_model) return 'unconfigured';
  }
  const result = verifications[kind];
  if (!result) return 'unverified';
  return result.ok ? 'verified' : 'failed';
}

function verificationTitle(result?: TestResult) {
  if (!result) return undefined;
  const time = new Date(result.checked_at).toLocaleString();
  return result.ok ? `上次验证成功：${time}` : `验证失败（${time}）：${result.detail || '未返回错误详情'}`;
}

function chipTitle(
  kind: ProviderKind,
  result: TestResult | undefined,
  status: ProviderReadiness,
) {
  if (status === 'unverified') return '已填写配置，尚未测试连接';
  if (status === 'unconfigured') {
    return kind === 'embedding' ? 'Embedding 为启动必需项，请前往配置页补全' : '请前往配置页补全配置';
  }
  if (status === 'off') {
    if (kind === 'llm') return '未配置 LLM，问答功能禁用';
    if (kind === 'rerank') return '未启用 Rerank';
    return undefined;
  }
  return verificationTitle(result);
}

function Toggle({
  checked,
  onChange,
  children,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  children: ReactNode;
}) {
  return (
    <label className="toggle">
      <input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} />
      <span className="track" aria-hidden="true"><span className="thumb" /></span>
      <span>{children}</span>
    </label>
  );
}

function Field({
  label,
  value,
  onChange,
  placeholder,
  secret,
  readOnly,
  wide,
  disabled,
  action,
  error,
  onBlur,
}: {
  label: string;
  value: string;
  onChange?: (value: string) => void;
  placeholder?: string;
  secret?: boolean;
  readOnly?: boolean;
  wide?: boolean;
  disabled?: boolean;
  action?: ReactNode;
  error?: string;
  onBlur?: () => void;
}) {
  const id = useId();
  const errorId = `${id}-error`;
  const [revealed, setRevealed] = useState(false);
  const control = (
    <input
      id={id}
      type={secret && !revealed ? 'password' : 'text'}
      value={value}
      readOnly={readOnly}
      disabled={disabled}
      title={readOnly ? value : undefined}
      className={error ? 'invalid' : undefined}
      aria-invalid={error ? true : undefined}
      aria-describedby={error ? errorId : undefined}
      onBlur={onBlur}
      onChange={onChange ? (event) => onChange(event.target.value) : undefined}
      placeholder={placeholder}
      spellCheck={false}
    />
  );
  const body = secret ? (
    <div className="secret-field">
      {control}
      <button
        type="button"
        className="secret-toggle"
        aria-label={revealed ? '隐藏内容' : '显示内容'}
        title={revealed ? '隐藏' : '显示'}
        disabled={disabled}
        onClick={() => setRevealed((current) => !current)}
      >
        {revealed ? (
          <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path d="M3 3l14 14M8.2 8.3a2.4 2.4 0 0 0 3.4 3.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            <path d="M6.3 5.6C4.9 6.6 3.9 8 3.4 10c1.1 3 3.6 5 6.6 5 1.3 0 2.5-.4 3.5-1M9.2 5.1c.3 0 .5-.1.8-.1 3 0 5.5 2 6.6 5-.3.9-.8 1.7-1.4 2.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        ) : (
          <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path d="M3.4 10c1.1-3 3.6-5 6.6-5s5.5 2 6.6 5c-1.1 3-3.6 5-6.6 5s-5.5-2-6.6-5Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
            <circle cx="10" cy="10" r="2.2" stroke="currentColor" strokeWidth="1.5" />
          </svg>
        )}
      </button>
    </div>
  ) : (
    control
  );
  return (
    <div className={`field${wide ? ' wide' : ''}`}>
      <label htmlFor={id}>{label}</label>
      {action ? (
        <div className="field-row">
          {body}
          {action}
        </div>
      ) : (
        body
      )}
      {error && (
        <span className="field-error" id={errorId}>
          {error}
        </span>
      )}
    </div>
  );
}

function TestIndicator({ result }: { result?: TestResult }) {
  if (!result) return null;
  return (
    <span
      className={`test-indicator ${result.ok ? 'ok' : 'error'}`}
      title={verificationTitle(result)}
      role="status"
    >
      <span className="dot" aria-hidden="true" />
      {result.ok ? '连接成功' : '连接失败'}
    </span>
  );
}

function TestButton({
  kind,
  testing,
  disabled,
  onTest,
}: {
  kind: ProviderKind;
  testing: ProviderKind | '';
  disabled: boolean;
  onTest: (kind: ProviderKind) => void;
}) {
  const busy = testing === kind;
  const label = busy ? '测试中…' : '测试连接';
  return (
    <button
      type="button"
      className="test-btn"
      disabled={disabled || testing !== ''}
      onClick={() => onTest(kind)}
    >
      {busy ? (
        <svg className="spin" width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <path d="M10 3a7 7 0 1 0 7 7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
      ) : (
        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <path d="M11 2.5 4.5 11h4l-.5 6.5L14.5 9h-4l.5-6.5Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
        </svg>
      )}
      <span>{label}</span>
    </button>
  );
}

function TestFailure({ result, onCopy }: { result?: TestResult; onCopy: (detail: string) => void }) {
  if (!result || result.ok) return null;
  const detail = result.detail || '连接失败，未返回错误详情。';
  return (
    <div className="test-failure" role="alert">
      <span className="test-failure-text">{detail}</span>
      {result.detail && (
        <button type="button" className="ghost small" onClick={() => onCopy(result.detail)}>
          复制
        </button>
      )}
    </div>
  );
}

function LogoMark({ size = 36, className }: { size?: number; className?: string }) {
  const uid = useId().replace(/:/g, '');
  const tileId = `${uid}-tile`;
  const featherId = `${uid}-feather`;
  const maskId = `${uid}-mask`;
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 64 64" aria-hidden="true">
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

function WindowControls({ platform, onClose }: { platform: 'mac' | 'other'; onClose: () => void }) {
  const win = getCurrentWindow();
  const minimize = () => win.minimize();
  const close = onClose;

  if (platform === 'mac') {
    return (
      <div className="win-controls mac">
        <button type="button" className="win-dot close" aria-label="关闭" onClick={close}>
          <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
            <path d="M1.8 1.8l4.4 4.4M6.2 1.8l-4.4 4.4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
          </svg>
        </button>
        <button type="button" className="win-dot minimize" aria-label="最小化" onClick={minimize}>
          <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
            <path d="M1.5 4h5" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
          </svg>
        </button>
      </div>
    );
  }
  return (
    <div className="win-controls other">
      <button type="button" className="win-btn" aria-label="最小化" onClick={minimize}>
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2 6h8" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </button>
      <button type="button" className="win-btn close" aria-label="关闭" onClick={close}>
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </button>
    </div>
  );
}

function Titlebar({ isMac, onClose }: { isMac: boolean; onClose: () => void }) {
  return (
    <header className="titlebar" data-tauri-drag-region>
      {isMac && <WindowControls platform="mac" onClose={onClose} />}
      <div className="titlebar-brand" data-tauri-drag-region>
        <LogoMark className="logo" size={22} />
        <strong data-tauri-drag-region>灯翎 Lamplume</strong>
        <span className="sep" data-tauri-drag-region />
        <span className="sub" data-tauri-drag-region>本地 RAG 引擎</span>
      </div>
      {!isMac && (
        <div className="titlebar-right">
          <WindowControls platform="other" onClose={onClose} />
        </div>
      )}
    </header>
  );
}

const NAV_ITEMS: { id: Page; label: string; icon: ReactNode }[] = [
  {
    id: 'launch',
    label: '启动',
    icon: (
      <svg viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <path d="M7.5 4.8v10.4l8-5.2-8-5.2Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'config',
    label: '配置',
    icon: (
      <svg viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <path d="M3.5 6h13M3.5 10h13M3.5 14h13" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        <circle cx="7" cy="6" r="1.8" fill="currentColor" />
        <circle cx="13" cy="10" r="1.8" fill="currentColor" />
        <circle cx="8.5" cy="14" r="1.8" fill="currentColor" />
      </svg>
    ),
  },
  {
    id: 'logs',
    label: '服务日志',
    icon: (
      <svg viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <rect x="3" y="4" width="14" height="12" rx="2.5" stroke="currentColor" strokeWidth="1.5" />
        <path d="M6.5 8.5 8.5 10l-2 1.5M10.5 11.5h3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
  },
];

function App() {
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [status, setStatus] = useState<ServiceSnapshot | null>(null);
  const [page, setPage] = useState<Page>('launch');
  const [lanPrompt, setLanPrompt] = useState(false);
  const [dataDirPrompt, setDataDirPrompt] = useState(false);
  const [restartingService, setRestartingService] = useState(false);
  const [defaultDataDir, setDefaultDataDir] = useState('');
  const [resetDirPrompt, setResetDirPrompt] = useState(false);
  const [resettingDataDir, setResettingDataDir] = useState(false);
  const [restartPrompt, setRestartPrompt] = useState(false);
  const [stopPrompt, setStopPrompt] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [cancelArmed, setCancelArmed] = useState(false);
  const startingRef = useRef(false);
  const [apiKey, setApiKey] = useState('');
  const [apiKeyRevealed, setApiKeyRevealed] = useState(false);
  const [regenPrompt, setRegenPrompt] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [configError, setConfigError] = useState('');
  const [resettingConfig, setResettingConfig] = useState(false);
  const [configBackup, setConfigBackup] = useState<{ path: string; content: string } | null>(null);
  const [testing, setTesting] = useState<ProviderKind | ''>('');
  const [verifications, setVerifications] = useState<Partial<Record<ProviderKind, TestResult>>>({});
  const [startAnywayPrompt, setStartAnywayPrompt] = useState(false);
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [dirty, setDirty] = useState(false);
  const [providerRestartNeeded, setProviderRestartNeeded] = useState(false);
  const [followLogs, setFollowLogs] = useState(true);
  const [wrapLogs, setWrapLogs] = useState(false);
  const [closePrompt, setClosePrompt] = useState(false);
  const [closing, setClosing] = useState(false);
  const [touchedFields, setTouchedFields] = useState<Partial<Record<ValidatedField, boolean>>>({});
  const [logQuery, setLogQuery] = useState('');
  const logRef = useRef<HTMLPreElement>(null);
  const configRef = useRef<AppConfig | null>(null);
  const saveRevRef = useRef(0);
  const saveTimerRef = useRef<number | null>(null);
  const dirtyRef = useRef(false);
  const saveInFlightRef = useRef<Promise<void> | null>(null);
  const serviceActiveRef = useRef(false);
  const followRef = useRef(true);
  const isMac = /Mac/i.test(navigator.userAgent);
  const toast = useToast();
  configRef.current = config;

  const showError = (text: string) => toast.error(text);
  const showNotice = (text: string) => toast.notice(text);
  const showSuccess = (text: string) => toast.success(text);

  const markDirty = () => {
    dirtyRef.current = true;
    setDirty(true);
  };

  const runSave = async () => {
    while (dirtyRef.current) {
      const snapshot = configRef.current;
      if (!snapshot) break;
      const revision = saveRevRef.current;
      dirtyRef.current = false;
      setDirty(false);
      setSaveState('saving');
      try {
        await invoke('save_config', { config: snapshot });
        if (saveRevRef.current === revision) {
          setSaveState('saved');
          if (serviceActiveRef.current) setProviderRestartNeeded(true);
        }
      } catch (exc) {
        if (saveRevRef.current === revision) {
          dirtyRef.current = true;
          setSaveState('error');
          showError(`配置保存失败：${String(exc)}`);
          break;
        }
      }
    }
  };

  const persistConfig = (): Promise<void> => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    if (!saveInFlightRef.current) {
      saveInFlightRef.current = runSave().finally(() => {
        saveInFlightRef.current = null;
      });
    }
    return saveInFlightRef.current;
  };

  const flushConfigSave = async (): Promise<void> => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    if (saveInFlightRef.current) await saveInFlightRef.current;
    if (dirtyRef.current) await persistConfig();
  };

  useEffect(() => {
    const load = async () => {
      try {
        const next = await invoke<AppConfig>('load_config');
        let loaded: Partial<Record<ProviderKind, TestResult>> = {};
        try {
          loaded = await invoke<Partial<Record<ProviderKind, TestResult>>>('load_verifications', {
            config: next,
          });
        } catch (exc) {
          showError(`加载验证记录失败：${String(exc)}`);
        }
        setConfigError('');
        setConfig(next);
        setVerifications(loaded);
      } catch (exc) {
        const text = String(exc);
        setConfigError(text);
        showError(text);
      }
    };
    void load();
    invoke<string>('get_api_key')
      .then(setApiKey)
      .catch((exc) => showError(String(exc)));
    invoke<string>('default_data_dir')
      .then(setDefaultDataDir)
      .catch((exc) => showError(String(exc)));
    let cancelled = false;
    let consecutiveFailures = 0;
    const poll = () => {
      invoke<ServiceSnapshot>('get_status')
        .then((next) => {
          if (cancelled) return;
          consecutiveFailures = 0;
          setStatus(next);
        })
        .catch((exc) => {
          if (cancelled) return;
          consecutiveFailures += 1;
          if (consecutiveFailures === 3) {
            showError(`无法读取服务状态：${String(exc)}`);
          }
        });
    };
    poll();
    const timer = window.setInterval(poll, 700);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (!followRef.current) return;
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [status?.logs.length, logQuery, page, wrapLogs]);

  useEffect(() => {
    if (!config || !dirty) return;
    setSaveState('saving');
    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      void persistConfig();
    }, 500);
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
    };
  }, [config, dirty]);

  useEffect(() => {
    const flush = () => {
      void flushConfigSave();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') flush();
    };
    window.addEventListener('blur', flush);
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.removeEventListener('blur', flush);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, []);

  useEffect(() => {
    if (status?.state !== 'starting') {
      setCancelArmed(false);
      return;
    }
    setCancelArmed(false);
    const timer = window.setTimeout(() => setCancelArmed(true), 700);
    return () => window.clearTimeout(timer);
  }, [status?.state]);

  useEffect(() => {
    let unlisten: (() => void) | undefined;
    let disposed = false;
    getCurrentWindow()
      .onCloseRequested((event) => {
        event.preventDefault();
        void (async () => {
          await flushConfigSave();
          if (serviceActiveRef.current) {
            setClosePrompt(true);
            return;
          }
          try {
            await invoke('quit_app');
          } catch (exc) {
            showError(String(exc));
          }
        })();
      })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      })
      .catch(() => {});
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  const providerOfKey = (key: keyof AppConfig): ProviderKind | null => {
    if (key.startsWith('embedding_')) return 'embedding';
    if (key.startsWith('rerank_')) return 'rerank';
    if (key.startsWith('llm_')) return 'llm';
    return null;
  };

  const markTouched = (field: ValidatedField) => {
    setTouchedFields((current) => (current[field] ? current : { ...current, [field]: true }));
  };

  const update = <K extends keyof AppConfig>(key: K, value: AppConfig[K]) => {
    const kind = providerOfKey(key);
    if (kind) {
      setVerifications((current) => {
        if (!current[kind]) return current;
        const next = { ...current };
        delete next[kind];
        return next;
      });
      void invoke('clear_verification', { kind }).catch(() => {});
      saveRevRef.current += 1;
      markDirty();
    }
    if ((VALIDATED_FIELDS as string[]).includes(key)) markTouched(key as ValidatedField);
    const current = configRef.current;
    if (!current) return;
    const next = { ...current, [key]: value };
    configRef.current = next;
    setConfig(next);
  };

  const retrySave = () => {
    saveRevRef.current += 1;
    markDirty();
  };

  const resetConfig = async () => {
    if (resettingConfig) return;
    setResettingConfig(true);
    try {
      const next = await invoke<AppConfig>('reset_config');
      let loaded: Partial<Record<ProviderKind, TestResult>> = {};
      try {
        loaded = await invoke<Partial<Record<ProviderKind, TestResult>>>('load_verifications', {
          config: next,
        });
      } catch (exc) {
        showError(`加载验证记录失败：${String(exc)}`);
      }
      setVerifications(loaded);
      setConfigError('');
      configRef.current = next;
      setConfig(next);
      showSuccess('已恢复默认配置');
    } catch (exc) {
      showError(`恢复默认配置失败：${String(exc)}`);
    } finally {
      setResettingConfig(false);
    }
  };

  const openConfigDir = async () => {
    try {
      await invoke('open_config_dir');
    } catch (exc) {
      showError(String(exc));
    }
  };

  const viewConfigBackup = async () => {
    try {
      const backup = await invoke<{ path: string; content: string } | null>('read_config_backup');
      if (!backup) {
        showNotice('暂无可查看的配置备份');
        return;
      }
      setConfigBackup(backup);
    } catch (exc) {
      showError(String(exc));
    }
  };

  const start = async (force = false) => {
    if (!config || startingRef.current) return;
    const errors = validateConfig(config);
    const firstError = Object.values(errors)[0];
    if (firstError) {
      setPage('config');
      setTouchedFields({
        embedding_base_url: true,
        embedding_model: true,
        rerank_base_url: true,
        rerank_model: true,
        llm_base_url: true,
        llm_model: true,
      });
      showError(firstError);
      return;
    }
    if (!force && providerReadiness(config, verifications, 'embedding') === 'failed') {
      setStartAnywayPrompt(true);
      return;
    }
    startingRef.current = true;
    try {
      const snapshot = await invoke<ServiceSnapshot>('start_service', { config });
      setStatus(snapshot);
      setProviderRestartNeeded(false);
      try {
        setApiKey(await invoke<string>('get_api_key'));
      } catch {
        // Key display will refresh on next app launch.
      }
    } catch (exc) {
      showError(String(exc));
    } finally {
      startingRef.current = false;
    }
  };

  const stop = async () => {
    if (stopping) return;
    setStopping(true);
    try {
      setStatus(await invoke<ServiceSnapshot>('stop_service'));
      setStopPrompt(false);
      setProviderRestartNeeded(false);
      showNotice('服务已停止。');
    } catch (exc) {
      showError(String(exc));
    } finally {
      setStopping(false);
    }
  };

  const test = async (kind: ProviderKind) => {
    if (!config) return;
    const testedConfig = config;
    const signature = providerSignature(testedConfig, kind);
    setTesting(kind);
    let ok = false;
    let detail = '';
    try {
      const response = await invoke<{ ok?: boolean; warning?: string | null }>('test_provider', {
        config: testedConfig,
        kind,
      });
      if (response?.ok === false) {
        detail = response.warning || '服务自检未通过';
      } else {
        ok = true;
      }
    } catch (exc) {
      detail = String(exc);
    }
    const latest = configRef.current;
    if (!latest || providerSignature(latest, kind) !== signature) {
      setTesting('');
      return;
    }
    setVerifications((current) => ({ ...current, [kind]: { ok, detail, checked_at: Date.now() } }));
    try {
      const record = await invoke<TestResult>('save_verification', {
        config: testedConfig,
        kind,
        ok,
        detail,
      });
      const after = configRef.current;
      if (after && providerSignature(after, kind) === signature) {
        setVerifications((current) => ({ ...current, [kind]: record }));
      }
    } catch (exc) {
      showError(`保存验证结果失败：${String(exc)}`);
    }
    setTesting('');
  };

  const open = async (target: 'kb' | 'eval' | 'docs') => {
    try {
      await invoke('open_target', { target });
    } catch (exc) {
      showError(String(exc));
    }
  };

  const openDataDir = async () => {
    if (!config) return;
    try {
      await invoke('open_data_dir', { dataDir: config.data_dir });
    } catch (exc) {
      showError(String(exc));
    }
  };

  const applyDataDir = async (nextDir: string) => {
    if (!config) return false;
    if (!nextDir || samePath(nextDir, config.data_dir)) return true;
    const nextConfig = { ...config, data_dir: nextDir };
    configRef.current = nextConfig;
    setConfig(nextConfig);
    try {
      await invoke('save_config', { config: nextConfig });
    } catch (exc) {
      configRef.current = config;
      setConfig(config);
      showError(String(exc));
      return false;
    }
    setDataDirPrompt(
      serviceActive && Boolean(status?.data_dir) && !samePath(status?.data_dir ?? '', nextDir),
    );
    return true;
  };

  const chooseDataDir = async () => {
    if (!config) return;
    try {
      const selected = await openDialog({
        title: '选择数据目录',
        directory: true,
        multiple: false,
        defaultPath: config.data_dir || undefined,
      });
      if (typeof selected === 'string') await applyDataDir(selected);
    } catch (exc) {
      showError(String(exc));
    }
  };

  const resetDataDir = async () => {
    if (!defaultDataDir || resettingDataDir) return;
    setResettingDataDir(true);
    try {
      if (await applyDataDir(defaultDataDir)) setResetDirPrompt(false);
    } finally {
      setResettingDataDir(false);
    }
  };

  const copyApi = async () => {
    if (!status?.api_base) return;
    try {
      await navigator.clipboard.writeText(status.api_base);
      showNotice(`已复制 API 地址：${status.api_base}`);
    } catch {
      showNotice(`API 地址：${status.api_base}`);
    }
  };

  const copyLan = async () => {
    if (!status?.lan_base) return;
    try {
      await navigator.clipboard.writeText(status.lan_base);
      showNotice(`已复制局域网地址：${status.lan_base}`);
    } catch {
      showNotice(`局域网地址：${status.lan_base}`);
    }
  };

  const copyApiKey = async () => {
    if (!apiKey) return;
    try {
      await navigator.clipboard.writeText(apiKey);
      showSuccess('已复制 API Key');
    } catch {
      setApiKeyRevealed(true);
      showError('复制失败，已显示 API Key，请手动选择文本复制');
    }
  };

  const copyDetail = async (detail: string, successText = '已复制错误详情') => {
    if (!detail) return;
    try {
      await navigator.clipboard.writeText(detail);
      showSuccess(successText);
    } catch {
      showError('复制失败，请手动选择错误文本复制');
    }
  };

  const copyLogs = async () => {
    const lines = filterLogs(status?.logs ?? [], logQuery);
    if (!lines.length) return;
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      showSuccess(logQuery.trim() ? `已复制 ${lines.length} 条匹配日志` : '已复制全部日志');
    } catch {
      showError('复制失败，请手动选择日志文本复制');
    }
  };

  const clearLogs = async () => {
    try {
      setStatus(await invoke<ServiceSnapshot>('clear_logs'));
      setLogQuery('');
      showNotice('日志已清空。');
    } catch (exc) {
      showError(String(exc));
    }
  };

  const handleLogScroll = () => {
    const el = logRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    followRef.current = nearBottom;
    setFollowLogs((current) => (current === nearBottom ? current : nearBottom));
  };

  const followLogsNow = () => {
    followRef.current = true;
    setFollowLogs(true);
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const toggleFollowLogs = () => {
    if (followLogs) {
      followRef.current = false;
      setFollowLogs(false);
    } else {
      followLogsNow();
    }
  };

  const regenerateApiKey = async () => {
    if (regenerating) return;
    setRegenerating(true);
    try {
      const nextKey = await invoke<string>('regenerate_api_key');
      setApiKey(nextKey);
      setApiKeyRevealed(false);
      setRegenPrompt(false);
      showSuccess('API Key 已重新生成，旧 Key 已立即失效。');
    } catch (exc) {
      showError(String(exc));
    } finally {
      setRegenerating(false);
    }
  };

  const state = status?.state ?? 'stopped';
  const serviceActive = state === 'starting' || state === 'ready' || state === 'not_ready';
  serviceActiveRef.current = serviceActive;

  const restartService = async (notice: string) => {
    if (!config || restartingService) return false;
    setRestartingService(true);
    try {
      const snapshot = await invoke<ServiceSnapshot>('start_service', { config });
      setStatus(snapshot);
      setLanPrompt(false);
      setDataDirPrompt(false);
      setProviderRestartNeeded(false);
      showNotice(notice);
      return true;
    } catch (exc) {
      showError(String(exc));
      return false;
    } finally {
      setRestartingService(false);
    }
  };

  const requestClose = () => {
    void (async () => {
      await flushConfigSave();
      if (serviceActiveRef.current) {
        setClosePrompt(true);
        return;
      }
      try {
        await invoke('quit_app');
      } catch (exc) {
        showError(String(exc));
      }
    })();
  };

  const minimizeToTray = async () => {
    setClosePrompt(false);
    await flushConfigSave();
    try {
      await getCurrentWindow().hide();
    } catch (exc) {
      showError(String(exc));
    }
  };

  const confirmClose = async () => {
    if (closing) return;
    setClosing(true);
    try {
      await flushConfigSave();
      await invoke('quit_app');
    } catch (exc) {
      showError(String(exc));
      setClosing(false);
    }
  };

  const deferRestart = () => {
    setLanPrompt(false);
    setDataDirPrompt(false);
    showNotice('配置已保存，重启服务后生效。');
  };

  const toggleAllowLan = async (value: boolean) => {
    if (!config) return;
    const nextConfig = { ...config, allow_lan: value };
    configRef.current = nextConfig;
    setConfig(nextConfig);
    try {
      await invoke('save_config', { config: nextConfig });
    } catch (exc) {
      configRef.current = config;
      setConfig(config);
      showError(String(exc));
      return;
    }
    setLanPrompt(serviceActive && value !== Boolean(status?.allow_lan));
  };

  if (!config) {
    return (
      <div className="shell">
        <Titlebar isMac={isMac} onClose={requestClose} />
        <main className="loading">
          {configError ? (
            <div className="config-error-card">
              <h2>加载配置失败</h2>
              <p className="error">{configError}</p>
              <p className="muted">
                可以恢复默认配置（会先备份当前配置文件），或打开配置目录手动检查修复。
              </p>
              <div className="config-error-actions">
                <button
                  type="button"
                  className="action-btn primary"
                  disabled={resettingConfig}
                  onClick={() => void resetConfig()}
                >
                  {resettingConfig ? '恢复中…' : '恢复默认配置'}
                </button>
                <button type="button" className="ghost" onClick={() => void openConfigDir()}>
                  打开配置目录
                </button>
                <button type="button" className="ghost" onClick={() => void viewConfigBackup()}>
                  查看备份
                </button>
              </div>
            </div>
          ) : (
            '加载桌面配置中…'
          )}
        </main>
        {configBackup && (
          <Modal
            title="配置备份"
            onClose={() => setConfigBackup(null)}
            footer={
              <>
                <button
                  type="button"
                  className="ghost"
                  onClick={() => void copyDetail(configBackup.content, '已复制备份内容')}
                >
                  复制内容
                </button>
                <button type="button" className="primary" onClick={() => setConfigBackup(null)}>
                  关闭
                </button>
              </>
            }
          >
            <p className="muted config-backup-path">
              备份路径：<code>{configBackup.path}</code>
            </p>
            <pre className="config-backup-content">{configBackup.content}</pre>
          </Modal>
        )}
      </div>
    );
  }

  const running = state === 'ready' || state === 'not_ready';
  const canOpen = Boolean(status?.port) && !['stopped', 'starting', 'failed'].includes(state);
  const lanActive = Boolean(status?.allow_lan) && ['starting', 'ready', 'not_ready'].includes(state);
  const lanConfigured = lanActive || (!serviceActive && config.allow_lan);
  // 局域网地址只在开关开启（或运行中的服务仍监听局域网）时展示，避免关闭状态下占一行无用信息
  const showLanEndpoint = config.allow_lan || lanActive;
  const lanEndpointValue = lanActive
    ? status?.lan_base || `本机局域网 IP:${status?.port ?? ''}`
    : state === 'stopped' || state === 'starting'
      ? '启动后显示'
      : '重启服务后显示';
  const lanMismatch =
    serviceActive &&
    Boolean(status?.port) &&
    Boolean(status?.allow_lan) !== config.allow_lan;
  const dataDirMismatch =
    serviceActive &&
    Boolean(status?.data_dir) &&
    !samePath(status?.data_dir ?? '', config.data_dir);
  const logs = status?.logs ?? [];
  const failureLog = lastFailureLog(logs);
  const searchingLogs = Boolean(logQuery.trim());
  const visibleLogs = filterLogs(logs, logQuery);
  const kbUrl = status?.api_base ? `${status.api_base}/` : '';
  const evalUrl = status?.api_base ? `${status.api_base}/eval/` : '';
  const docsUrl = status?.api_base ? `${status.api_base}/docs` : '';
  const hasEndpoints = Boolean(status?.api_base);
  const configErrors = validateConfig(config);
  const embeddingStatus = providerReadiness(config, verifications, 'embedding');
  const rerankStatus = providerReadiness(config, verifications, 'rerank');
  const llmStatus = providerReadiness(config, verifications, 'llm');
  const needsAttention = [embeddingStatus, rerankStatus, llmStatus].some(
    (value) => value === 'unconfigured' || value === 'failed',
  );

  return (
    <div className="shell">
      <Titlebar isMac={isMac} onClose={requestClose} />

      <div className="body">
        <nav className="sidebar">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item ${page === item.id ? 'active' : ''}`}
              aria-current={page === item.id ? 'page' : undefined}
              onClick={() => setPage(item.id)}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
          <div className="sidebar-foot">
            <button
              type="button"
              className={`foot-state ${state}`}
              title={`${status?.detail || STATE_LABEL[state] || state} · 点击${state === 'failed' || state === 'not_ready' ? '查看日志' : '前往启动页'}`}
              onClick={() => setPage(state === 'failed' || state === 'not_ready' ? 'logs' : 'launch')}
            >
              <span className="dot" aria-hidden="true" />
              {STATE_LABEL[state] ?? state}
            </button>
            <span className="foot-ver">v0.1.0</span>
          </div>
        </nav>

        <main className={`content ${page === 'logs' ? 'logs-view' : ''}`}>
          {page === 'launch' && (
            <section className="page">
              <div className="page-head">
                <h1>一键启动</h1>
                <p className="muted">
                  内置 Python 运行时 · 嵌入式 Chroma · {lanConfigured ? '允许局域网访问' : '仅监听 127.0.0.1'}
                </p>
              </div>

              <div className="card readiness">
                <div className="readiness-info">
                  <span className="readiness-title">模型配置</span>
                  <span
                    className={`ready-chip ${embeddingStatus}`}
                    title={chipTitle('embedding', verifications.embedding, embeddingStatus)}
                  >
                    Embedding {READINESS_LABEL.embedding[embeddingStatus]}
                  </span>
                  <span
                    className={`ready-chip ${rerankStatus}`}
                    title={chipTitle('rerank', verifications.rerank, rerankStatus)}
                  >
                    Rerank {READINESS_LABEL.rerank[rerankStatus]}
                  </span>
                  <span
                    className={`ready-chip ${llmStatus}`}
                    title={chipTitle('llm', verifications.llm, llmStatus)}
                  >
                    LLM {READINESS_LABEL.llm[llmStatus]}
                  </span>
                </div>
                {needsAttention && (
                  <button
                    type="button"
                    className="icon-btn"
                    title="去配置"
                    aria-label="去配置"
                    onClick={() => setPage('config')}
                  >
                    <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                      <path d="M3.5 6h13M3.5 10h13M3.5 14h13" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                      <circle cx="7.5" cy="6" r="1.8" fill="currentColor" />
                      <circle cx="12.5" cy="10" r="1.8" fill="currentColor" />
                      <circle cx="8.5" cy="14" r="1.8" fill="currentColor" />
                    </svg>
                  </button>
                )}
              </div>

              <div className="card launch-card">
                <div className="launch-info">
                  <span className={`state-badge ${state}`}>
                    <span className="dot" />
                    {STATE_LABEL[state] ?? state}
                  </span>
                  <div className="detail-row">
                    <p className={`detail ${state}`}>
                      {status?.detail || (running ? '服务已就绪' : '点击右侧按钮，一键拉起本地引擎')}
                    </p>
                    {(state === 'failed' || state === 'not_ready') && (
                      <button type="button" className="link-btn" onClick={() => setPage('logs')}>
                        查看日志
                      </button>
                    )}
                  </div>
                  {state === 'failed' && failureLog && (
                    <div className="failure-log" role="alert">
                      <span className="failure-log-label">最后错误</span>
                      <code className="failure-log-text">{failureLog}</code>
                      <button
                        type="button"
                        className="ghost small"
                        onClick={() => void copyDetail(failureLog)}
                      >
                        复制
                      </button>
                    </div>
                  )}
                </div>
                <div className="actions">
                  {!running && state !== 'starting' && state !== 'failed' && (
                    <button
                      className="action-btn primary"
                      type="button"
                      onClick={() => start()}
                    >
                      <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M6.5 4.6v10.8l8.4-5.4-8.4-5.4Z" fill="currentColor" />
                      </svg>
                      启动服务
                    </button>
                  )}
                  {running && (
                    <>
                      <button
                        className="action-btn secondary"
                        type="button"
                        onClick={() => setRestartPrompt(true)}
                      >
                        <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <path d="M16 10a6 6 0 1 1-1.8-4.3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                          <path d="M16 4.5V8h-3.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                        重启服务
                      </button>
                      <button
                        className="action-btn danger-soft"
                        type="button"
                        onClick={() => setStopPrompt(true)}
                      >
                        <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <rect x="4.5" y="4.5" width="11" height="11" rx="2.2" fill="currentColor" />
                        </svg>
                        停止服务
                      </button>
                    </>
                  )}
                  {state === 'starting' && (
                    <button
                      className="action-btn danger-soft"
                      type="button"
                      disabled={!cancelArmed}
                      onClick={stop}
                    >
                      <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <rect x="4.5" y="4.5" width="11" height="11" rx="2.2" fill="currentColor" />
                      </svg>
                      {cancelArmed ? '取消启动' : '启动中…'}
                    </button>
                  )}
                  {state === 'failed' && (
                    <button
                      className="action-btn primary"
                      type="button"
                      onClick={() => start()}
                    >
                      <svg width="12" height="12" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M6.5 4.6v10.8l8.4-5.4-8.4-5.4Z" fill="currentColor" />
                      </svg>
                      重试启动
                    </button>
                  )}
                </div>
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <h2>服务地址</h2>
                    <p className="muted">服务就绪后可直接复制地址或打开知识库与评测中心</p>
                  </div>
                </div>
                {hasEndpoints ? (
                <div className="endpoint">
                  <div className="endpoint-row">
                    <span className="label">API Base URL</span>
                    <code className={status?.api_base ? undefined : 'placeholder'}>
                      {status?.api_base || '启动后显示'}
                    </code>
                    <button
                      type="button"
                      className="icon-btn"
                      title="复制 API 地址"
                      aria-label="复制 API 地址"
                      disabled={!status?.api_base}
                      onClick={copyApi}
                    >
                      <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <rect x="7" y="7" width="9" height="10" rx="2" stroke="currentColor" strokeWidth="1.5" />
                        <path
                          d="M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v8A1.5 1.5 0 0 0 5.5 15H7"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          strokeLinecap="round"
                        />
                      </svg>
                    </button>
                  </div>

                  {showLanEndpoint && (
                    <div className="endpoint-row">
                      <span className="label">局域网地址</span>
                      <code className={lanActive ? undefined : 'placeholder'}>{lanEndpointValue}</code>
                      <button
                        type="button"
                        className="icon-btn"
                        title="复制局域网地址"
                        aria-label="复制局域网地址"
                        disabled={!lanActive || !status?.lan_base}
                        onClick={copyLan}
                      >
                        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <rect x="7" y="7" width="9" height="10" rx="2" stroke="currentColor" strokeWidth="1.5" />
                          <path
                            d="M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v8A1.5 1.5 0 0 0 5.5 15H7"
                            stroke="currentColor"
                            strokeWidth="1.5"
                            strokeLinecap="round"
                          />
                        </svg>
                      </button>
                    </div>
                  )}

                  <div className="endpoint-row">
                    <span className="label">知识库管理与问答</span>
                    <code className={kbUrl ? undefined : 'placeholder'}>
                      {kbUrl || '启动后显示'}
                    </code>
                    <button
                      type="button"
                      className="icon-btn"
                      title="打开知识库管理与问答"
                      aria-label="打开知识库管理与问答"
                      disabled={!canOpen}
                      onClick={() => open('kb')}
                    >
                      <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <rect x="3" y="4.5" width="14" height="11" rx="2" stroke="currentColor" strokeWidth="1.5" />
                        <path d="M3 8h14M6 6.5h.01M8 6.5h.01" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                      </svg>
                    </button>
                  </div>

                  <div className="endpoint-row">
                    <span className="label">评测中心</span>
                    <code className={evalUrl ? undefined : 'placeholder'}>
                      {evalUrl || '启动后显示'}
                    </code>
                    <button
                      type="button"
                      className="icon-btn"
                      title="打开评测中心"
                      aria-label="打开评测中心"
                      disabled={!canOpen}
                      onClick={() => open('eval')}
                    >
                      <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M4 15.5V9.5M8 15.5V4.5M12 15.5V11.5M16 15.5V7.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                      </svg>
                    </button>
                  </div>

                  <div className="endpoint-row">
                    <span className="label">API 文档</span>
                    <code className={docsUrl ? undefined : 'placeholder'}>
                      {docsUrl || '启动后显示'}
                    </code>
                    <button
                      type="button"
                      className="icon-btn"
                      title="打开 API 文档"
                      aria-label="打开 API 文档"
                      disabled={!canOpen}
                      onClick={() => open('docs')}
                    >
                      <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M5 3.5h7.5L16 7v9.5H5Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
                        <path d="M7.5 10h5M7.5 13h3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                      </svg>
                    </button>
                  </div>
                </div>
                ) : (
                  <div className="endpoint-empty">
                    <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                      <circle cx="10" cy="10" r="6.5" stroke="currentColor" strokeWidth="1.5" />
                      <path
                        d="M3.5 10h13M10 3.5c2 1.8 3 4 3 6.5s-1 4.7-3 6.5c-2-1.8-3-4-3-6.5s1-4.7 3-6.5Z"
                        stroke="currentColor"
                        strokeWidth="1.3"
                        strokeLinejoin="round"
                      />
                    </svg>
                    <span>
                      {state === 'starting'
                        ? '服务启动中，就绪后将自动显示访问地址。'
                        : '启动服务后将在此显示访问地址、知识库、评测中心与文档入口。'}
                    </span>
                  </div>
                )}
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <div className="title-row">
                      <h2>API Key</h2>
                      <InfoTip label="查看 API Key 使用说明">
                        外部调用请添加请求头 <code>Authorization: Bearer &lt;API Key&gt;</code>。
                      </InfoTip>
                    </div>
                    <p className="muted">所有 /v1 接口需携带此 Key</p>
                  </div>
                </div>
                {apiKey ? (
                  <div className="field api-key-field">
                    <div className="api-key-row">
                      <div className="secret-field">
                        {apiKeyRevealed ? (
                          <input
                            type="text"
                            value={apiKey}
                            readOnly
                            aria-label="API Key"
                            spellCheck={false}
                          />
                        ) : (
                          <div
                            className="secret-masked"
                            role="textbox"
                            aria-readonly="true"
                            aria-label={`API Key 已隐藏${
                              apiKey.length >= 8 ? `，末尾 ${apiKey.slice(-4)}` : ''
                            }`}
                            title="已隐藏，点击右侧按钮显示完整 API Key"
                          >
                            <span>
                              <MaskedApiKey value={apiKey} />
                            </span>
                          </div>
                        )}
                        <button
                          type="button"
                          className="secret-toggle"
                          aria-label={apiKeyRevealed ? '隐藏 API Key' : '显示 API Key'}
                          title={apiKeyRevealed ? '隐藏' : '显示'}
                          onClick={() => setApiKeyRevealed((current) => !current)}
                        >
                          {apiKeyRevealed ? (
                            <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                              <path d="M3 3l14 14M8.2 8.3a2.4 2.4 0 0 0 3.4 3.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                              <path d="M6.3 5.6C4.9 6.6 3.9 8 3.4 10c1.1 3 3.6 5 6.6 5 1.3 0 2.5-.4 3.5-1M9.2 5.1c.3 0 .5-.1.8-.1 3 0 5.5 2 6.6 5-.3.9-.8 1.7-1.4 2.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                            </svg>
                          ) : (
                            <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                              <path d="M3.4 10c1.1-3 3.6-5 6.6-5s5.5 2 6.6 5c-1.1 3-3.6 5-6.6 5s-5.5-2-6.6-5Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
                              <circle cx="10" cy="10" r="2.2" stroke="currentColor" strokeWidth="1.5" />
                            </svg>
                          )}
                        </button>
                      </div>
                      <button
                        type="button"
                        className="icon-btn"
                        title="重新生成 API Key"
                        aria-label="重新生成 API Key"
                        disabled={!apiKey || state === 'starting' || regenerating}
                        onClick={() => setRegenPrompt(true)}
                      >
                        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <path d="M16 10a6 6 0 1 1-1.8-4.3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                          <path d="M16 4.5V8h-3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      </button>
                      <button
                        type="button"
                        className="icon-btn"
                        title="复制 API Key"
                        aria-label="复制 API Key"
                        onClick={copyApiKey}
                      >
                        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <rect x="7" y="7" width="9" height="10" rx="2" stroke="currentColor" strokeWidth="1.5" />
                          <path
                            d="M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v8A1.5 1.5 0 0 0 5.5 15H7"
                            stroke="currentColor"
                            strokeWidth="1.5"
                            strokeLinecap="round"
                          />
                        </svg>
                      </button>
                    </div>
                  </div>
                ) : (
                  <p className="muted">首次启动服务时自动生成 API Key</p>
                )}
              </div>
            </section>
          )}

          {page === 'config' && (
            <div className="page">
              <div className="page-head row">
                <div>
                  <h1>配置</h1>
                  <p className="muted">修改后自动保存，服务运行中需重启后生效</p>
                </div>
                {saveState !== 'idle' && (
                  <span className={`save-state ${saveState}`} role="status">
                    {saveState === 'saving' && '保存中…'}
                    {saveState === 'saved' && '已自动保存'}
                    {saveState === 'error' && (
                      <>
                        保存失败
                        <button type="button" className="link-btn" onClick={retrySave}>
                          重试
                        </button>
                      </>
                    )}
                  </span>
                )}
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <h2>本地服务</h2>
                    <p className="muted">数据目录包含 <code>lamplume.db</code>、<code>uploads/</code>、<code>chroma/</code></p>
                  </div>
                </div>
                <Field
                  label="数据目录"
                  value={config.data_dir}
                  readOnly
                  action={
                    <>
                      <button
                        type="button"
                        className="icon-btn"
                        title="选择目录"
                        aria-label="选择目录"
                        onClick={chooseDataDir}
                      >
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                          <path
                            d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      </button>
                      {defaultDataDir && !samePath(config.data_dir, defaultDataDir) && (
                        <button
                          type="button"
                          className="icon-btn"
                          title="恢复默认目录"
                          aria-label="恢复默认目录"
                          onClick={() => setResetDirPrompt(true)}
                        >
                          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                            <path
                              d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"
                              stroke="currentColor"
                              strokeWidth="1.8"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            />
                            <path
                              d="M3 3v5h5"
                              stroke="currentColor"
                              strokeWidth="1.8"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            />
                          </svg>
                        </button>
                      )}
                      <button
                        type="button"
                        className="icon-btn"
                        title="打开数据目录"
                        aria-label="打开数据目录"
                        onClick={openDataDir}
                      >
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                          <path
                            d="m6 14 1.45-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.55 6a2 2 0 0 1-1.94 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.93a2 2 0 0 1 1.66.9l.82 1.2a2 2 0 0 0 1.66.9H18a2 2 0 0 1 2 2v2"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      </button>
                    </>
                  }
                />
                {!dataDirPrompt && dataDirMismatch && (
                  <p className="hint warn">
                    当前运行中的服务仍使用旧的数据目录，需重启服务后生效。
                    <span className="hint-actions">
                      <button
                        type="button"
                        className="ghost small"
                        disabled={restartingService}
                        onClick={() => restartService('正在重启服务以应用新数据目录…')}
                      >
                        {restartingService ? '重启中…' : '立即重启'}
                      </button>
                    </span>
                  </p>
                )}
              </div>

              <div className="card">
                <div className="card-head">
                  <div className="title-row">
                    <h2>局域网访问</h2>
                  </div>
                  <Toggle checked={config.allow_lan} onChange={toggleAllowLan}>
                    允许局域网连接
                  </Toggle>
                </div>
                {config.allow_lan && (
                  <p className="hint warn">局域网设备可访问知识库、评测中心与 /v1 接口，/docs 与静态页面公开，请仅在可信网络使用。</p>
                )}
                {!lanPrompt && lanMismatch && (
                  <p className="hint warn">
                    当前运行中的服务仍使用旧的监听设置，需重启服务后生效。
                    <span className="hint-actions">
                      <button
                        type="button"
                        className="ghost small"
                        disabled={restartingService}
                        onClick={() => restartService('正在重启服务以应用局域网设置…')}
                      >
                        {restartingService ? '重启中…' : '立即重启'}
                      </button>
                    </span>
                  </p>
                )}
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <h2>外部模型 API</h2>
                  </div>
                </div>
                {providerRestartNeeded && serviceActive && !lanPrompt && !dataDirPrompt && (
                  <p className="hint warn top">
                    外部模型配置已更新，运行中的服务需重启后生效。
                    <span className="hint-actions">
                      <button
                        type="button"
                        className="ghost small"
                        disabled={restartingService}
                        onClick={() => restartService('正在重启服务以应用模型配置…')}
                      >
                        {restartingService ? '重启中…' : '立即重启'}
                      </button>
                    </span>
                  </p>
                )}

                <div className="provider">
                  <div className="provider-head">
                    <h3>Embedding <span className="required">启动必需</span></h3>
                    <div className="provider-actions">
                      <TestIndicator result={verifications.embedding} />
                      <TestButton
                        kind="embedding"
                        testing={testing}
                        disabled={!config.embedding_base_url.trim() || !config.embedding_model.trim()}
                        onTest={test}
                      />
                    </div>
                  </div>
                  <TestFailure result={verifications.embedding} onCopy={copyDetail} />
                  <div className="fields two">
                    <Field
                      label="Base URL"
                      value={config.embedding_base_url}
                      onChange={(value) => update('embedding_base_url', value)}
                      placeholder="https://api.example.com/v1"
                      error={touchedFields.embedding_base_url ? configErrors.embedding_base_url : undefined}
                      onBlur={() => markTouched('embedding_base_url')}
                    />
                    <Field
                      label="模型"
                      value={config.embedding_model}
                      onChange={(value) => update('embedding_model', value)}
                      placeholder="text-embedding-3-small"
                      error={touchedFields.embedding_model ? configErrors.embedding_model : undefined}
                      onBlur={() => markTouched('embedding_model')}
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.embedding_api_key}
                      onChange={(value) => update('embedding_api_key', value)}
                      placeholder="本地 Ollama / vLLM 可留空"
                      secret
                      wide
                    />
                  </div>
                </div>

                <div className="provider">
                  <div className="provider-head">
                    <h3>
                      Rerank
                      <Toggle checked={config.rerank_enabled} onChange={(value) => update('rerank_enabled', value)}>
                        启用
                      </Toggle>
                    </h3>
                    <div className="provider-actions">
                      <TestIndicator result={verifications.rerank} />
                      <TestButton
                        kind="rerank"
                        testing={testing}
                        disabled={
                          !config.rerank_enabled ||
                          !config.rerank_base_url.trim() ||
                          !config.rerank_model.trim()
                        }
                        onTest={test}
                      />
                    </div>
                  </div>
                  <TestFailure result={verifications.rerank} onCopy={copyDetail} />
                  <div className={`fields two${config.rerank_enabled ? '' : ' dimmed'}`}>
                    <Field
                      label="Base URL"
                      value={config.rerank_base_url}
                      onChange={(value) => update('rerank_base_url', value)}
                      placeholder="https://api.example.com/v1"
                      disabled={!config.rerank_enabled}
                      error={touchedFields.rerank_base_url ? configErrors.rerank_base_url : undefined}
                      onBlur={() => markTouched('rerank_base_url')}
                    />
                    <Field
                      label="模型"
                      value={config.rerank_model}
                      onChange={(value) => update('rerank_model', value)}
                      placeholder="bge-reranker-v2-m3"
                      disabled={!config.rerank_enabled}
                      error={touchedFields.rerank_model ? configErrors.rerank_model : undefined}
                      onBlur={() => markTouched('rerank_model')}
                    />
                    <Field
                      label="路径"
                      value={config.rerank_path}
                      onChange={(value) => update('rerank_path', value)}
                      placeholder="/rerank"
                      disabled={!config.rerank_enabled}
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.rerank_api_key}
                      onChange={(value) => update('rerank_api_key', value)}
                      placeholder="本地服务可留空"
                      secret
                      disabled={!config.rerank_enabled}
                    />
                  </div>
                </div>

                <div className="provider">
                  <div className="provider-head">
                    <h3>LLM <span className="optional">未配置时问答禁用</span></h3>
                    <div className="provider-actions">
                      <TestIndicator result={verifications.llm} />
                      <TestButton
                        kind="llm"
                        testing={testing}
                        disabled={!config.llm_base_url.trim() || !config.llm_model.trim()}
                        onTest={test}
                      />
                    </div>
                  </div>
                  <TestFailure result={verifications.llm} onCopy={copyDetail} />
                  <div className="fields two">
                    <Field
                      label="Base URL"
                      value={config.llm_base_url}
                      onChange={(value) => update('llm_base_url', value)}
                      placeholder="http://127.0.0.1:11434/v1"
                      error={touchedFields.llm_base_url ? configErrors.llm_base_url : undefined}
                      onBlur={() => markTouched('llm_base_url')}
                    />
                    <Field
                      label="模型"
                      value={config.llm_model}
                      onChange={(value) => update('llm_model', value)}
                      placeholder="qwen2.5:7b"
                      error={touchedFields.llm_model ? configErrors.llm_model : undefined}
                      onBlur={() => markTouched('llm_model')}
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.llm_api_key}
                      wide
                      onChange={(value) => update('llm_api_key', value)}
                      secret
                    />
                  </div>
                </div>
              </div>
            </div>
          )}

          {page === 'logs' && (
            <section className="page logs-page">
              <div className="page-head row">
                <div>
                  <h1>服务日志</h1>
                  <p className="muted">stdout / stderr 实时输出，最多保留 800 行并持久化到本地日志文件</p>
                </div>
                <span className="muted">
                  {searchingLogs ? `${visibleLogs.length} / ${logs.length} 行` : `${logs.length} 行`}
                </span>
              </div>
              <div className="logs-toolbar">
                <div className="logs-search">
                  <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                    <circle cx="9" cy="9" r="5.5" stroke="currentColor" strokeWidth="1.5" />
                    <path d="m13.2 13.2 3.3 3.3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                  </svg>
                  <input
                    type="text"
                    value={logQuery}
                    onChange={(event) => setLogQuery(event.target.value)}
                    placeholder="搜索日志关键词…"
                    aria-label="搜索日志"
                    spellCheck={false}
                  />
                  {logQuery && (
                    <button
                      type="button"
                      className="logs-search-clear"
                      aria-label="清空搜索"
                      onClick={() => setLogQuery('')}
                    >
                      ×
                    </button>
                  )}
                </div>
                <button
                  type="button"
                  className={`ghost small${wrapLogs ? '' : ' off'}`}
                  aria-pressed={wrapLogs}
                  onClick={() => setWrapLogs((current) => !current)}
                >
                  自动换行
                </button>
                <button
                  type="button"
                  className={`ghost small${followLogs ? '' : ' off'}`}
                  aria-pressed={followLogs}
                  disabled={!visibleLogs.length}
                  onClick={toggleFollowLogs}
                >
                  {followLogs ? '跟随最新' : '回到最新'}
                </button>
                <button
                  type="button"
                  className="ghost small"
                  disabled={!visibleLogs.length}
                  onClick={copyLogs}
                >
                  {searchingLogs ? '复制匹配' : '复制全部'}
                </button>
                <button type="button" className="ghost small" disabled={!logs.length} onClick={clearLogs}>
                  清空
                </button>
              </div>
              <div className="logs-frame">
                <pre className={`logs${wrapLogs ? ' wrap' : ''}`} ref={logRef} onScroll={handleLogScroll}>
                  {visibleLogs.length
                    ? visibleLogs.join('\n')
                    : logs.length
                      ? '没有匹配的日志。'
                      : '尚未启动服务。'}
                </pre>
              </div>
            </section>
          )}
        </main>
      </div>

      {regenPrompt && (
        <ConfirmDialog
          title="重新生成 API Key"
          confirmText="确认重新生成"
          busyText="生成中…"
          danger
          busy={regenerating}
          onCancel={() => {
            if (!regenerating) setRegenPrompt(false);
          }}
          onConfirm={regenerateApiKey}
        >
          重新生成后旧 Key 会立即失效。本机页面会自动换用新 Key；局域网设备与外部客户端需要重新输入或配置。
        </ConfirmDialog>
      )}
      {lanPrompt && lanMismatch && (
        <ConfirmDialog
          title="重启服务"
          confirmText="立即重启"
          cancelText="稍后"
          busyText="重启中…"
          busy={restartingService}
          onCancel={() => {
            if (!restartingService) deferRestart();
          }}
          onConfirm={() => restartService('正在重启服务以应用局域网设置…')}
        >
          切换局域网连接需要重启服务才能生效，是否立即重启？
        </ConfirmDialog>
      )}
      {dataDirPrompt && dataDirMismatch && (
        <ConfirmDialog
          title="重启服务"
          confirmText="立即重启"
          cancelText="稍后"
          busyText="重启中…"
          busy={restartingService}
          onCancel={() => {
            if (!restartingService) deferRestart();
          }}
          onConfirm={() => restartService('正在重启服务以应用新数据目录…')}
        >
          切换数据目录需要重启服务才能生效，是否立即重启？
        </ConfirmDialog>
      )}
      {resetDirPrompt && (
        <ConfirmDialog
          title="恢复默认数据目录"
          confirmText="恢复默认"
          cancelText="取消"
          busyText="保存中…"
          busy={resettingDataDir}
          onCancel={() => {
            if (!resettingDataDir) setResetDirPrompt(false);
          }}
          onConfirm={resetDataDir}
        >
          将数据目录恢复为应用默认数据目录。旧目录中的数据不会被删除或迁移；若服务正在运行，需要重启服务后生效。
        </ConfirmDialog>
      )}
      {restartPrompt && (
        <ConfirmDialog
          title="重启服务"
          confirmText="重启服务"
          cancelText="取消"
          busyText="重启中…"
          busy={restartingService}
          onCancel={() => {
            if (!restartingService) setRestartPrompt(false);
          }}
          onConfirm={async () => {
            const ok = await restartService('服务已重启。');
            if (ok) setRestartPrompt(false);
          }}
        >
          重启后将中断正在进行的入库、评测等任务，重启期间外部客户端也将无法访问服务。确定要重启服务吗？
        </ConfirmDialog>
      )}
      {stopPrompt && (
        <ConfirmDialog
          title="停止服务"
          confirmText="停止服务"
          cancelText="取消"
          busyText="停止中…"
          danger
          busy={stopping}
          onCancel={() => {
            if (!stopping) setStopPrompt(false);
          }}
          onConfirm={stop}
        >
          停止后将中断正在进行的入库、评测等任务，外部客户端也将无法访问服务。确定要停止服务吗？
        </ConfirmDialog>
      )}
      {startAnywayPrompt && (
        <ConfirmDialog
          title="Embedding 验证失败"
          confirmText="仍然启动"
          cancelText="返回修改"
          danger
          onCancel={() => {
            setStartAnywayPrompt(false);
            setPage('config');
          }}
          onConfirm={() => {
            setStartAnywayPrompt(false);
            void start(true);
          }}
        >
          Embedding 最近一次连接测试失败
          {verifications.embedding?.detail ? `：${verifications.embedding.detail}` : '。'}
          服务仍可启动，但文档入库与检索可能失败。建议先在配置页修正并重新测试。
        </ConfirmDialog>
      )}
      {closePrompt && (
        <ConfirmDialog
          title="退出应用"
          confirmText="停止服务并退出"
          cancelText="取消"
          busyText="正在退出…"
          danger
          busy={closing}
          alternate={{ label: '最小化到托盘', onClick: minimizeToTray }}
          onCancel={() => {
            if (!closing) setClosePrompt(false);
          }}
          onConfirm={confirmClose}
        >
          退出应用会停止正在运行的本地服务，正在进行的入库、评测等任务将中断，外部客户端也将无法访问。也可以最小化到托盘，让服务继续在后台运行。
        </ConfirmDialog>
      )}
    </div>
  );
}

export default App;

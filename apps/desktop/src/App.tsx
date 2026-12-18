import { FormEvent, ReactNode, useEffect, useId, useRef, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { open as openDialog } from '@tauri-apps/plugin-dialog';
import { ConfirmDialog, InfoTip, useToast } from './ui';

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
type TestResult = { ok: boolean; detail: string };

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
  action,
}: {
  label: string;
  value: string;
  onChange?: (value: string) => void;
  placeholder?: string;
  secret?: boolean;
  readOnly?: boolean;
  action?: ReactNode;
}) {
  const id = useId();
  const control = (
    <input
      id={id}
      type={secret ? 'password' : 'text'}
      value={value}
      readOnly={readOnly}
      onChange={onChange ? (event) => onChange(event.target.value) : undefined}
      placeholder={placeholder}
      spellCheck={false}
    />
  );
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {action ? (
        <div className="field-row">
          {control}
          {action}
        </div>
      ) : (
        control
      )}
    </div>
  );
}

function TestIndicator({ result }: { result?: TestResult }) {
  if (!result) return null;
  return (
    <span
      className={`test-indicator ${result.ok ? 'ok' : 'error'}`}
      title={result.ok ? undefined : result.detail}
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
      className="icon-btn"
      title={label}
      aria-label={label}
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
    </button>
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
          <stop offset="0" stopColor="#2B1F15" />
          <stop offset="1" stopColor="#120E0B" />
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

function WindowControls({ platform }: { platform: 'mac' | 'other' }) {
  const win = getCurrentWindow();
  const minimize = () => win.minimize();
  const close = () => win.close();

  if (platform === 'mac') {
    return (
      <div className="win-controls mac">
        <button type="button" className="win-dot minimize" aria-label="最小化" onClick={minimize}>
          <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
            <path d="M1.5 4h5" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
          </svg>
        </button>
        <button type="button" className="win-dot close" aria-label="关闭" onClick={close}>
          <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
            <path d="M1.8 1.8l4.4 4.4M6.2 1.8l-4.4 4.4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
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

function Titlebar({ state, isMac }: { state: string; isMac: boolean }) {
  return (
    <header className="titlebar" data-tauri-drag-region>
      {isMac && <WindowControls platform="mac" />}
      <div className="titlebar-brand" data-tauri-drag-region>
        <LogoMark className="logo" size={22} />
        <strong data-tauri-drag-region>灯翎 Lamplume</strong>
        <span className="sep" data-tauri-drag-region />
        <span className="sub" data-tauri-drag-region>本地 RAG 引擎</span>
      </div>
      <div className="titlebar-right">
        <span className={`pill ${state}`}>
          <span className="dot" />
          {STATE_LABEL[state] ?? state}
        </span>
        {!isMac && <WindowControls platform="other" />}
      </div>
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
  const [stopPrompt, setStopPrompt] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [apiKey, setApiKey] = useState('');
  const [showApiKey, setShowApiKey] = useState(false);
  const [regenPrompt, setRegenPrompt] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [configError, setConfigError] = useState('');
  const [testing, setTesting] = useState<ProviderKind | ''>('');
  const [testResults, setTestResults] = useState<Partial<Record<ProviderKind, TestResult>>>({});
  const testTimers = useRef<Partial<Record<ProviderKind, number>>>({});
  const logRef = useRef<HTMLPreElement>(null);
  const isMac = /Mac/i.test(navigator.userAgent);
  const toast = useToast();

  const showError = (text: string) => toast.error(text);
  const showNotice = (text: string) => toast.notice(text);
  const showSuccess = (text: string) => toast.success(text);

  useEffect(() => {
    invoke<AppConfig>('load_config')
      .then((next) => {
        setConfigError('');
        setConfig(next);
      })
      .catch((exc) => {
        const text = String(exc);
        setConfigError(text);
        showError(text);
      });
    invoke<string>('get_api_key')
      .then(setApiKey)
      .catch((exc) => showError(String(exc)));
    invoke<string>('default_data_dir')
      .then(setDefaultDataDir)
      .catch((exc) => showError(String(exc)));
    let cancelled = false;
    const poll = () => {
      invoke<ServiceSnapshot>('get_status')
        .then((next) => {
          if (!cancelled) setStatus(next);
        })
        .catch((exc) => {
          if (!cancelled) showError(String(exc));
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
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [status?.logs.length, page]);

  useEffect(() => {
    setShowApiKey(false);
  }, [apiKey, page]);

  useEffect(
    () => () => {
      Object.values(testTimers.current).forEach((timer) => {
        if (timer) window.clearTimeout(timer);
      });
    },
    [],
  );

  const clearTestTimer = (kind: ProviderKind) => {
    const timer = testTimers.current[kind];
    if (timer) {
      window.clearTimeout(timer);
      delete testTimers.current[kind];
    }
  };

  const setTestResult = (kind: ProviderKind, result: TestResult | null) => {
    setTestResults((current) => {
      const next = { ...current };
      if (result) next[kind] = result;
      else delete next[kind];
      return next;
    });
  };

  const providerOfKey = (key: keyof AppConfig): ProviderKind | null => {
    if (key.startsWith('embedding_')) return 'embedding';
    if (key.startsWith('rerank_')) return 'rerank';
    if (key.startsWith('llm_')) return 'llm';
    return null;
  };

  const update = <K extends keyof AppConfig>(key: K, value: AppConfig[K]) => {
    const kind = providerOfKey(key);
    if (kind) {
      clearTestTimer(kind);
      setTestResult(kind, null);
    }
    setConfig((current) => (current ? { ...current, [key]: value } : current));
  };

  const start = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!config) return;
    try {
      const snapshot = await invoke<ServiceSnapshot>('start_service', { config });
      setStatus(snapshot);
      try {
        setApiKey(await invoke<string>('get_api_key'));
      } catch {
        // Key display will refresh on next app launch.
      }
    } catch (exc) {
      showError(String(exc));
    }
  };

  const stop = async () => {
    if (stopping) return;
    setStopping(true);
    try {
      setStatus(await invoke<ServiceSnapshot>('stop_service'));
      setStopPrompt(false);
      showNotice('服务已停止。');
    } catch (exc) {
      showError(String(exc));
    } finally {
      setStopping(false);
    }
  };

  const save = async () => {
    if (!config) return;
    try {
      await invoke('save_config', { config });
      showNotice('配置已保存。运行中的服务需要重启后生效。');
    } catch (exc) {
      showError(String(exc));
    }
  };

  const test = async (kind: ProviderKind) => {
    if (!config) return;
    clearTestTimer(kind);
    setTestResult(kind, null);
    setTesting(kind);
    try {
      await invoke<Record<string, unknown>>('test_provider', { config, kind });
      setTestResult(kind, { ok: true, detail: '' });
      testTimers.current[kind] = window.setTimeout(() => {
        delete testTimers.current[kind];
        setTestResults((current) => {
          if (!current[kind]?.ok) return current;
          const next = { ...current };
          delete next[kind];
          return next;
        });
      }, 3000);
    } catch (exc) {
      setTestResult(kind, { ok: false, detail: String(exc) });
    } finally {
      setTesting('');
    }
  };

  const open = async (target: 'console' | 'docs') => {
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
    setConfig(nextConfig);
    try {
      await invoke('save_config', { config: nextConfig });
    } catch (exc) {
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
      showError('复制失败，请手动选择 API Key 文本复制');
    }
  };

  const regenerateApiKey = async () => {
    if (regenerating) return;
    setRegenerating(true);
    try {
      const nextKey = await invoke<string>('regenerate_api_key');
      setApiKey(nextKey);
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

  const restartService = async (notice: string) => {
    if (!config || restartingService) return;
    setRestartingService(true);
    try {
      const snapshot = await invoke<ServiceSnapshot>('start_service', { config });
      setStatus(snapshot);
      setLanPrompt(false);
      setDataDirPrompt(false);
      showNotice(notice);
    } catch (exc) {
      showError(String(exc));
    } finally {
      setRestartingService(false);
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
    setConfig(nextConfig);
    try {
      await invoke('save_config', { config: nextConfig });
    } catch (exc) {
      setConfig(config);
      showError(String(exc));
      return;
    }
    setLanPrompt(serviceActive && value !== Boolean(status?.allow_lan));
  };

  if (!config) {
    return (
      <div className="shell">
        <Titlebar state={state} isMac={isMac} />
        <main className="loading">
          {configError ? <p className="error">加载配置失败：{configError}</p> : '加载桌面配置中…'}
        </main>
      </div>
    );
  }

  const running = state === 'ready' || state === 'not_ready';
  const canOpen = Boolean(status?.port) && !['stopped', 'starting', 'failed'].includes(state);
  const lanActive = Boolean(status?.allow_lan) && ['starting', 'ready', 'not_ready'].includes(state);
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
  const maskedApiKey = apiKey
    ? apiKey.length > 12
      ? `${apiKey.slice(0, 8)}${'*'.repeat(8)}${apiKey.slice(-4)}`
      : `${apiKey.slice(0, 2)}${'*'.repeat(8)}`
    : '';
  const logs = status?.logs ?? [];
  const consoleUrl = status?.api_base ? `${status.api_base}/` : '';
  const docsUrl = status?.api_base ? `${status.api_base}/docs` : '';
  const listening = ['starting', 'ready', 'not_ready'].includes(state) && Boolean(status?.port);
  const listenEndpoint = listening ? `${lanActive ? '0.0.0.0' : '127.0.0.1'}:${status?.port}` : '未监听';

  return (
    <div className="shell">
      <Titlebar state={state} isMac={isMac} />

      <div className="body">
        <nav className="sidebar">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item ${page === item.id ? 'active' : ''}`}
              onClick={() => setPage(item.id)}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
          <div className="sidebar-foot">
            <div className="foot-card">
              <span className={`foot-state ${state}`}>
                <span className="dot" />
                {STATE_LABEL[state] ?? state}
              </span>
              <code
                className={`foot-addr ${listening ? '' : 'idle'}`}
                title={listening ? `当前监听地址：${listenEndpoint}` : '服务未运行，尚未监听端口'}
              >
                {listenEndpoint}
              </code>
              <div className="foot-meta">
                <span
                  className={`foot-scope ${lanActive ? 'lan' : ''}`}
                  title={
                    lanActive
                      ? '已开启局域网访问，局域网设备可连接控制台与 /v1 接口'
                      : '仅监听 127.0.0.1，局域网设备无法访问'
                  }
                >
                  {lanActive ? '局域网' : '仅本机'}
                </span>
                <span className="foot-ver">v0.1.0</span>
              </div>
            </div>
          </div>
        </nav>

        <main className={`content ${page === 'logs' ? 'logs-view' : ''}`}>
          {page === 'launch' && (
            <section className="page">
              <div className="page-head">
                <h1>一键启动</h1>
                <p className="muted">
                  内置 Python 运行时 · 嵌入式 Chroma · {lanActive ? '允许局域网访问' : '仅监听 127.0.0.1'}
                </p>
              </div>

              <div className="card launch-card">
                <div className="launch-info">
                  <span className={`state-badge ${state}`}>
                    <span className="dot" />
                    {STATE_LABEL[state] ?? state}
                  </span>
                  <p className={`detail ${state}`}>
                    {status?.detail || (running ? '服务已就绪' : '点击右侧按钮，一键拉起本地引擎')}
                  </p>
                </div>
                <div className="actions">
                  {!running && state !== 'starting' && (
                    <button
                      className="icon-btn lg primary"
                      type="button"
                      title="启动服务"
                      aria-label="启动服务"
                      onClick={() => start()}
                      disabled={state === 'starting'}
                    >
                      <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M7 4.8v10.4l8-5.2-8-5.2Z" fill="currentColor" />
                      </svg>
                    </button>
                  )}
                  {running && (
                    <>
                      <button
                        className="icon-btn lg primary"
                        type="button"
                        title="重启服务"
                        aria-label="重启服务"
                        onClick={() => start()}
                      >
                        <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <path d="M16 10a6 6 0 1 1-1.8-4.3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                          <path d="M16 4.5V8h-3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      </button>
                      <button
                        className="icon-btn lg stop"
                        type="button"
                        title="停止服务"
                        aria-label="停止服务"
                        onClick={() => setStopPrompt(true)}
                      >
                        <svg width="16" height="16" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <rect x="4" y="4" width="12" height="12" rx="2.4" fill="currentColor" />
                        </svg>
                      </button>
                    </>
                  )}
                  {state === 'starting' && (
                    <button
                      className="icon-btn lg stop"
                      type="button"
                      title="取消启动"
                      aria-label="取消启动"
                      onClick={stop}
                    >
                      <svg width="16" height="16" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <rect x="4" y="4" width="12" height="12" rx="2.4" fill="currentColor" />
                      </svg>
                    </button>
                  )}
                  {state === 'failed' && (
                    <button
                      className="icon-btn lg primary"
                      type="button"
                      title="重试启动"
                      aria-label="重试启动"
                      onClick={() => start()}
                    >
                      <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <path d="M7 4.8v10.4l8-5.2-8-5.2Z" fill="currentColor" />
                      </svg>
                    </button>
                  )}
                </div>
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <h2>服务地址</h2>
                    <p className="muted">服务就绪后可直接复制地址或打开控制台</p>
                  </div>
                </div>
                <div className="endpoint">
                  <div className="endpoint-row">
                    <span className="label">API Base URL</span>
                    <code>{status?.api_base || '启动后显示'}</code>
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
                      <code>{lanEndpointValue}</code>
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
                    <span className="label">Web 控制台</span>
                    <code>{consoleUrl || '启动后显示'}</code>
                    <button
                      type="button"
                      className="icon-btn"
                      title="打开控制台"
                      aria-label="打开控制台"
                      disabled={!canOpen}
                      onClick={() => open('console')}
                    >
                      <svg width="14" height="14" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                        <rect x="3" y="4.5" width="14" height="11" rx="2" stroke="currentColor" strokeWidth="1.5" />
                        <path d="M3 8h14M6 6.5h.01M8 6.5h.01" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                      </svg>
                    </button>
                  </div>

                  <div className="endpoint-row">
                    <span className="label">API 文档</span>
                    <code>{docsUrl || '启动后显示'}</code>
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
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <div className="title-row">
                      <h2>API Key</h2>
                      <InfoTip label="查看 API Key 使用说明">
                        外部调用请添加请求头 <code>Authorization: Bearer &lt;API Key&gt;</code>。本机浏览器打开控制台会自动获取 Key；局域网其他设备打开控制台时需输入此 Key。Key 保存在本机系统凭据库；默认脱敏显示（保留前 8 位与后 4 位），可用小眼睛切换完整值，复制按钮始终复制完整 Key。
                      </InfoTip>
                    </div>
                    <p className="muted">所有 /v1 接口需携带此 Key</p>
                  </div>
                  <div className="actions">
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
                  </div>
                </div>
                {apiKey ? (
                  <div className="api-key-row">
                    <code className={`api-key-value ${showApiKey ? '' : 'masked'}`}>
                      {showApiKey ? apiKey : maskedApiKey}
                    </code>
                    <button
                      type="button"
                      className="icon-btn"
                      title={showApiKey ? '隐藏 API Key' : '显示 API Key'}
                      aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'}
                      aria-pressed={showApiKey}
                      onClick={() => setShowApiKey((value) => !value)}
                    >
                      {showApiKey ? (
                        <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <path d="M3.5 3.5 16.5 16.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                          <path d="M7.4 5.6A7.8 7.8 0 0 1 10 5.2c4.7 0 7.5 4.8 7.5 4.8a13 13 0 0 1-2.6 3.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                          <path d="M12.4 12.4A3.2 3.2 0 0 1 7.6 7.6M5.2 6.8A13.6 13.6 0 0 0 2.5 10s2.8 4.8 7.5 4.8c1 0 1.9-.2 2.7-.6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      ) : (
                        <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                          <path d="M2.5 10s2.8-4.8 7.5-4.8S17.5 10 17.5 10s-2.8 4.8-7.5 4.8S2.5 10 2.5 10Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
                          <circle cx="10" cy="10" r="2.2" stroke="currentColor" strokeWidth="1.5" />
                        </svg>
                      )}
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
                ) : (
                  <p className="muted">首次启动服务时自动生成 API Key</p>
                )}
              </div>
            </section>
          )}

          {page === 'config' && (
            <form className="page" onSubmit={start}>
              <div className="page-head">
                <h1>配置</h1>
                <p className="muted">修改配置后需重启服务生效</p>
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
                  <p className="hint warn">局域网设备可访问控制台与 /v1 接口，/docs 与静态页面公开，请仅在可信网络使用。</p>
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
                  <button className="ghost small" type="button" onClick={save}>
                    保存配置
                  </button>
                </div>

                <div className="provider">
                  <div className="provider-head">
                    <h3>Embedding <span className="required">启动必需</span></h3>
                    <div className="provider-actions">
                      <TestIndicator result={testResults.embedding} />
                      <TestButton
                        kind="embedding"
                        testing={testing}
                        disabled={!config.embedding_base_url.trim() || !config.embedding_model.trim()}
                        onTest={test}
                      />
                    </div>
                  </div>
                  <div className="fields two">
                    <Field
                      label="Base URL"
                      value={config.embedding_base_url}
                      onChange={(value) => update('embedding_base_url', value)}
                      placeholder="https://api.example.com/v1"
                    />
                    <Field
                      label="模型"
                      value={config.embedding_model}
                      onChange={(value) => update('embedding_model', value)}
                      placeholder="text-embedding-3-small"
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.embedding_api_key}
                      onChange={(value) => update('embedding_api_key', value)}
                      placeholder="本地 Ollama / vLLM 可留空"
                      secret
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
                      <TestIndicator result={testResults.rerank} />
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
                  <div className="fields two">
                    <Field
                      label="Base URL"
                      value={config.rerank_base_url}
                      onChange={(value) => update('rerank_base_url', value)}
                    />
                    <Field
                      label="模型"
                      value={config.rerank_model}
                      onChange={(value) => update('rerank_model', value)}
                    />
                    <Field
                      label="路径"
                      value={config.rerank_path}
                      onChange={(value) => update('rerank_path', value)}
                      placeholder="/rerank"
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.rerank_api_key}
                      onChange={(value) => update('rerank_api_key', value)}
                      secret
                    />
                  </div>
                </div>

                <div className="provider">
                  <div className="provider-head">
                    <h3>LLM <span className="optional">未配置时问答禁用</span></h3>
                    <div className="provider-actions">
                      <TestIndicator result={testResults.llm} />
                      <TestButton
                        kind="llm"
                        testing={testing}
                        disabled={!config.llm_base_url.trim() || !config.llm_model.trim()}
                        onTest={test}
                      />
                    </div>
                  </div>
                  <div className="fields two">
                    <Field
                      label="Base URL"
                      value={config.llm_base_url}
                      onChange={(value) => update('llm_base_url', value)}
                      placeholder="http://127.0.0.1:11434/v1"
                    />
                    <Field
                      label="模型"
                      value={config.llm_model}
                      onChange={(value) => update('llm_model', value)}
                    />
                    <Field
                      label="API Key（可选）"
                      value={config.llm_api_key}
                      onChange={(value) => update('llm_api_key', value)}
                      secret
                    />
                  </div>
                </div>
              </div>
            </form>
          )}

          {page === 'logs' && (
            <section className="page logs-page">
              <div className="page-head row">
                <div>
                  <h1>服务日志</h1>
                  <p className="muted">stdout / stderr 实时输出，最多保留 800 行</p>
                </div>
                <span className="muted">{logs.length} 行</span>
              </div>
              <div className="logs-frame">
                <pre className="logs" ref={logRef}>
                  {logs.length ? logs.join('\n') : '尚未启动服务。'}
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
          重新生成后旧 Key 会立即失效。本机控制台会自动换用新 Key；局域网控制台与外部客户端需要重新输入或配置。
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
    </div>
  );
}

export default App;

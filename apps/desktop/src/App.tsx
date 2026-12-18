import { FormEvent, ReactNode, useEffect, useId, useRef, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';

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
  enable_kb_console: boolean;
  enable_eval_console: boolean;
  data_dir: string;
};

type ServiceSnapshot = {
  state: 'stopped' | 'starting' | 'ready' | 'not_ready' | 'failed' | string;
  port: number;
  api_base: string;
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
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  secret?: boolean;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <input
        type={secret ? 'password' : 'text'}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        spellCheck={false}
      />
    </label>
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
  const [toast, setToast] = useState<{ kind: 'error' | 'notice'; text: string; seq: number } | null>(null);
  const toastSeq = useRef(0);
  const toastTimer = useRef<number | null>(null);
  const [testing, setTesting] = useState<ProviderKind | ''>('');
  const [testResults, setTestResults] = useState<Partial<Record<ProviderKind, TestResult>>>({});
  const testTimers = useRef<Partial<Record<ProviderKind, number>>>({});
  const logRef = useRef<HTMLPreElement>(null);
  const isMac = /Mac/i.test(navigator.userAgent);

  const dismissToast = () => {
    if (toastTimer.current) {
      window.clearTimeout(toastTimer.current);
      toastTimer.current = null;
    }
    setToast(null);
  };

  const showToast = (kind: 'error' | 'notice', text: string) => {
    if (toastTimer.current) {
      window.clearTimeout(toastTimer.current);
      toastTimer.current = null;
    }
    toastSeq.current += 1;
    const seq = toastSeq.current;
    setToast({ kind, text, seq });
    if (kind === 'notice') {
      toastTimer.current = window.setTimeout(() => {
        toastTimer.current = null;
        setToast((current) => (current?.seq === seq ? null : current));
      }, 2600);
    }
  };

  const showError = (text: string) => showToast('error', text);
  const showNotice = (text: string) => showToast('notice', text);

  useEffect(() => {
    invoke<AppConfig>('load_config')
      .then(setConfig)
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

  useEffect(
    () => () => {
      Object.values(testTimers.current).forEach((timer) => {
        if (timer) window.clearTimeout(timer);
      });
      if (toastTimer.current) window.clearTimeout(toastTimer.current);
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
    dismissToast();
    try {
      const snapshot = await invoke<ServiceSnapshot>('start_service', { config });
      setStatus(snapshot);
    } catch (exc) {
      showError(String(exc));
    }
  };

  const stop = async () => {
    dismissToast();
    try {
      setStatus(await invoke<ServiceSnapshot>('stop_service'));
    } catch (exc) {
      showError(String(exc));
    }
  };

  const save = async () => {
    if (!config) return;
    dismissToast();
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
    dismissToast();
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
    dismissToast();
    try {
      await invoke('open_target', { target });
    } catch (exc) {
      showError(String(exc));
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

  const state = status?.state ?? 'stopped';

  if (!config) {
    return (
      <div className="shell">
        <Titlebar state={state} isMac={isMac} />
        <main className="loading">
          {toast?.kind === 'error' ? <p className="error">加载配置失败：{toast.text}</p> : '加载桌面配置中…'}
        </main>
      </div>
    );
  }

  const running = state === 'ready' || state === 'not_ready';
  const canOpen = Boolean(status?.port) && !['stopped', 'starting', 'failed'].includes(state);
  const logs = status?.logs ?? [];

  return (
    <div className="shell">
      <Titlebar state={state} isMac={isMac} />
      {toast && (
        <div
          className={`toast ${toast.kind}`}
          role={toast.kind === 'error' ? 'alert' : 'status'}
          onClick={dismissToast}
        >
          {toast.text}
        </div>
      )}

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
            <span>仅监听 127.0.0.1</span>
            <span>v0.1.0</span>
          </div>
        </nav>

        <main className={`content ${page === 'logs' ? 'logs-view' : ''}`}>
          {page === 'launch' && (
            <section className="page">
              <div className="page-head">
                <h1>一键启动</h1>
                <p className="muted">内置 Python 运行时 · 嵌入式 Chroma · 仅监听 127.0.0.1</p>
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
                    <button className="primary" type="submit" onClick={() => start()} disabled={state === 'starting'}>
                      启动服务
                    </button>
                  )}
                  {running && (
                    <>
                      <button className="primary" type="button" onClick={() => start()}>
                        重启服务
                      </button>
                      <button className="ghost" type="button" onClick={stop}>
                        停止
                      </button>
                    </>
                  )}
                  {state === 'starting' && (
                    <button className="ghost" type="button" onClick={stop}>
                      取消启动
                    </button>
                  )}
                  {state === 'failed' && (
                    <button className="ghost" type="button" onClick={() => start()}>
                      重试启动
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
                  <div>
                    <span className="label">API Base URL</span>
                    <code>{status?.api_base || '启动后显示'}</code>
                  </div>
                  <div className="endpoint-actions">
                    <button type="button" className="ghost small" disabled={!status?.api_base} onClick={copyApi}>
                      复制地址
                    </button>
                    <button type="button" className="ghost small" disabled={!canOpen} onClick={() => open('console')}>
                      打开控制台
                    </button>
                    <button type="button" className="ghost small" disabled={!canOpen} onClick={() => open('docs')}>
                      API 文档
                    </button>
                  </div>
                </div>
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
                  onChange={(value) => update('data_dir', value)}
                  placeholder="留空则使用应用本地数据目录"
                />
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <h2>Web 控制台</h2>
                    <p className="muted">两个独立开关，均关闭时只提供 API 与 /docs</p>
                  </div>
                </div>
                <div className="toggles">
                  <Toggle
                    checked={config.enable_kb_console}
                    onChange={(value) => update('enable_kb_console', value)}
                  >
                    知识库管理 + 问答
                  </Toggle>
                  <Toggle
                    checked={config.enable_eval_console}
                    onChange={(value) => update('enable_eval_console', value)}
                  >
                    评测页面
                  </Toggle>
                </div>
                <p className="hint">
                  由内置 React 构建产物同时提供 <code>/</code> 与 <code>/eval</code>；修改后需重启服务。
                </p>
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
                      <button
                        type="button"
                        className="ghost small"
                        disabled={
                          !config.embedding_base_url.trim() ||
                          !config.embedding_model.trim() ||
                          testing !== ''
                        }
                        onClick={() => test('embedding')}
                      >
                        {testing === 'embedding' ? '测试中…' : '测试连接'}
                      </button>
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
                      <button
                        type="button"
                        className="ghost small"
                        disabled={
                          !config.rerank_enabled ||
                          !config.rerank_base_url.trim() ||
                          !config.rerank_model.trim() ||
                          testing !== ''
                        }
                        onClick={() => test('rerank')}
                      >
                        {testing === 'rerank' ? '测试中…' : '测试连接'}
                      </button>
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
                      <button
                        type="button"
                        className="ghost small"
                        disabled={
                          !config.llm_base_url.trim() ||
                          !config.llm_model.trim() ||
                          testing !== ''
                        }
                        onClick={() => test('llm')}
                      >
                        {testing === 'llm' ? '测试中…' : '测试连接'}
                      </button>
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
              <pre className="logs" ref={logRef}>
                {logs.length ? logs.join('\n') : '尚未启动服务。'}
              </pre>
            </section>
          )}
        </main>
      </div>
    </div>
  );
}

export default App;

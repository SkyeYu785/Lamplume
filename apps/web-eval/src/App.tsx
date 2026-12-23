import { useCallback, useEffect, useState } from 'react';
import { api, subscribeAuthState } from '@shared/api';
import EvalPage from './EvalPage';
import type { Config, Health } from '@shared/types';
import { ApiKeyGate, EmptyState, LogoMark, ToastProvider } from '@shared/ui';
import { ThemeToggle } from '@shared/theme';

function ConsoleApp() {
  const [config, setConfig] = useState<Config | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [authRequired, setAuthRequired] = useState(false);

  useEffect(() => subscribeAuthState(setAuthRequired), []);

  const load = useCallback(async () => {
    setError('');
    setLoading(true);
    try {
      const nextConfig = await api<Config>('/config');
      setConfig(nextConfig);
      try {
        setHealth(await api<Health>('/health'));
      } catch {
        // health is decorative; the console can still work from /v1/config
        setHealth(null);
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <>
      <header className="topbar">
        <a className="brand" href="/eval/">
          <LogoMark className="logo" size={26} />
          <span>灯翎 Lamplume</span>
          <span className="brand-sub">评测中心</span>
        </a>
        <div className="topbar-right">
          {health ? (
            <span
              className={`badge ${health.embedding.provider === 'hash' ? 'warn' : 'ghost'}`}
              title={`embedding: ${health.embedding.provider} / ${health.embedding.model}`}
            >
              <span className="dot" />
              {health.embedding.provider === 'hash' ? '内置 hash 向量' : health.embedding.model}
            </span>
          ) : null}
          {config && !config.llm.configured ? (
            <span className="badge warn" title="未配置 LLM，答案评测与自动评测集不可用">
              <span className="dot" />
              LLM 未配置
            </span>
          ) : null}
          <ThemeToggle />
        </div>
      </header>

      <main id="view" className="view eval-view" aria-live="polite">
        {authRequired ? (
          <ApiKeyGate onSubmitted={() => void load()} error={error} />
        ) : loading && !config ? (
          <div className="card">
            <EmptyState icon="✦" title="加载中…" text="正在连接本地灯翎服务" />
          </div>
        ) : error && !config ? (
          <div className="card">
            <EmptyState
              icon="!"
              title="无法连接灯翎服务"
              text={error}
              action={
                <button type="button" className="btn primary" onClick={() => void load()}>
                  重试
                </button>
              }
            />
          </div>
        ) : config ? (
          !config.web.eval_console ? (
            <div className="card">
              <EmptyState
                icon="✦"
                title="页面不可用"
                text="评测中心未启用或未构建，可在桌面端配置页重新开启后重启服务。"
              />
            </div>
          ) : (
            <EvalPage config={config} health={health} />
          )
        ) : null}
      </main>
    </>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <ConsoleApp />
    </ToastProvider>
  );
}

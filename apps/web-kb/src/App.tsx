import { useCallback, useEffect, useState } from 'react';
import { api, subscribeAuthState } from '@shared/api';
import KnowledgePage from './KnowledgePage';
import type { Config, Health } from '@shared/types';
import { ApiKeyGate, EmptyState, LogoMark, ToastProvider } from '@shared/ui';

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

  const isEvalPath = window.location.pathname.startsWith('/eval');

  return (
    <>
      <header className="topbar">
        <a className="brand" href="/">
          <LogoMark className="logo" size={26} />
          <span>灯翎</span>
        </a>
        <nav className="tabs" aria-label="主导航">
          {config?.web.kb_console ? (
            <a href="/" className="active">
              知识库 + 问答
            </a>
          ) : null}
          {config?.web.eval_console ? <a href="/eval/">评测</a> : null}
        </nav>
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
            <span className="badge warn" title="未配置 LLM，知识库问答不可用">
              <span className="dot" />
              LLM 未配置
            </span>
          ) : null}
        </div>
      </header>

      <main id="view" className="view" aria-live="polite">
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
          isEvalPath ? (
            <div className="card">
              <EmptyState
                icon="✦"
                title="页面不可用"
                text="评测控制台未启用或未构建，可在桌面端配置页重新开启后重启服务。"
              />
            </div>
          ) : !config.web.kb_console ? (
            <div className="card">
              <EmptyState
                icon="✦"
                title="页面不可用"
                text="该控制台已在桌面端配置中关闭，可在桌面端配置页重新开启后重启服务。"
              />
            </div>
          ) : (
            <KnowledgePage config={config} health={health} />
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

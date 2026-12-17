import { useCallback, useEffect, useState } from 'react';
import { api } from './api';
import EvalPage from './EvalPage';
import KnowledgePage from './KnowledgePage';
import type { Config, Health } from './types';
import { EmptyState, ToastProvider } from './ui';

function usePath(): [string, (to: string) => void] {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const navigate = (to: string) => {
    if (to === path) return;
    window.history.pushState({}, '', to);
    setPath(to);
  };
  return [path, navigate];
}

function ConsoleApp() {
  const [config, setConfig] = useState<Config | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [path, navigate] = usePath();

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

  const route = path === '/eval' ? 'eval' : path === '/' ? 'kb' : 'missing';
  const routeEnabled =
    config !== null &&
    ((route === 'kb' && config.web.kb_console) || (route === 'eval' && config.web.eval_console));

  return (
    <>
      <header className="topbar">
        <a
          className="brand"
          href="/"
          onClick={(event) => {
            event.preventDefault();
            if (config?.web.kb_console) navigate('/');
          }}
        >
          <span className="logo" aria-hidden="true">
            ◈
          </span>
          <span>open-rag</span>
        </a>
        <nav className="tabs" aria-label="主导航">
          {config?.web.kb_console ? (
            <a
              href="/"
              className={route === 'kb' ? 'active' : ''}
              onClick={(event) => {
                event.preventDefault();
                navigate('/');
              }}
            >
              知识库 + 问答
            </a>
          ) : null}
          {config?.web.eval_console ? (
            <a
              href="/eval"
              className={route === 'eval' ? 'active' : ''}
              onClick={(event) => {
                event.preventDefault();
                navigate('/eval');
              }}
            >
              评测
            </a>
          ) : null}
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
        {loading && !config ? (
          <div className="card">
            <EmptyState icon="◈" title="加载中…" text="正在连接本地 open-rag 服务" />
          </div>
        ) : error && !config ? (
          <div className="card">
            <EmptyState
              icon="!"
              title="无法连接 open-rag 服务"
              text={error}
              action={
                <button type="button" className="btn primary" onClick={() => void load()}>
                  重试
                </button>
              }
            />
          </div>
        ) : config ? (
          !routeEnabled ? (
            <div className="card">
              <EmptyState
                icon="◈"
                title={route === 'missing' ? '未知路由' : '页面不可用'}
                text={
                  route === 'missing'
                    ? '请从上方导航选择可用的控制台页面。'
                    : '该控制台已在桌面端配置中关闭，可在桌面端配置页重新开启后重启服务。'
                }
              />
            </div>
          ) : route === 'kb' ? (
            <KnowledgePage config={config} health={health} />
          ) : (
            <EvalPage config={config} />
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

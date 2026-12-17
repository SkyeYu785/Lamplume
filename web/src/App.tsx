import { useEffect, useState } from 'react';

type Config = {
  version: string;
  web: { kb_console: boolean; eval_console: boolean };
  answer: boolean;
  embedding: { provider: string; model: string; configured: boolean };
  rerank: { provider: string; configured: boolean };
  llm: { configured: boolean; model: string };
  vector_store: string;
};

type KnowledgeBase = {
  id: string;
  name: string;
  description: string;
  document_count: number;
  chunk_count: number;
};

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(payload?.detail ?? `${response.status} ${response.statusText}`);
  }
  return (await response.json()) as T;
}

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

function Badge({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return <span className={`badge ${ok ? 'ok' : 'warn'}`}>{children}</span>;
}

function Overview({ config, onRefresh }: { config: Config; onRefresh: () => void }) {
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [name, setName] = useState('');
  const [error, setError] = useState('');

  const load = () => {
    api<KnowledgeBase[]>('/v1/knowledge-bases')
      .then(setKbs)
      .catch((exc: Error) => setError(exc.message));
  };
  useEffect(load, []);

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    setError('');
    try {
      await api<KnowledgeBase>('/v1/knowledge-bases', {
        method: 'POST',
        body: JSON.stringify({ name: name.trim(), description: '' }),
      });
      setName('');
      load();
    } catch (exc) {
      setError((exc as Error).message);
    }
  };

  return (
    <section className="card">
      <div className="row">
        <h2>知识库 + 问答</h2>
        <button className="ghost" onClick={onRefresh}>刷新配置</button>
      </div>
      <p className="muted">
        桌面 V1 的多轮问答与知识库管理将在 Phase 3 迁移到 React。当前页面用于 Phase 0
        验证 React 静态产物挂载、能力开关与 <code>/v1</code> 连通性。
      </p>
      <div className="badges">
        <Badge ok={config.embedding.configured}>Embedding：{config.embedding.provider} / {config.embedding.model}</Badge>
        <Badge ok={config.llm.configured}>LLM：{config.llm.configured ? config.llm.model : '未配置'}</Badge>
        <Badge ok={config.rerank.configured}>Rerank：{config.rerank.provider}</Badge>
        <Badge ok={config.answer}>问答：{config.answer ? '可用' : '不可用'}</Badge>
      </div>

      <form className="row" onSubmit={create}>
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="新知识库名称"
          aria-label="新知识库名称"
        />
        <button type="submit">新建知识库</button>
      </form>
      {error && <p className="error">{error}</p>}

      <table>
        <thead>
          <tr><th>名称</th><th>文档</th><th>分块</th><th>ID</th></tr>
        </thead>
        <tbody>
          {kbs.map((kb) => (
            <tr key={kb.id}>
              <td>{kb.name}</td>
              <td>{kb.document_count}</td>
              <td>{kb.chunk_count}</td>
              <td><code>{kb.id.slice(0, 8)}</code></td>
            </tr>
          ))}
          {!kbs.length && (
            <tr><td colSpan={4} className="muted">还没有知识库</td></tr>
          )}
        </tbody>
      </table>
      <p className="muted">
        当前向量存储：<code>{config.vector_store}</code>。本页只是 Phase 0 最小 React 产物。
      </p>
    </section>
  );
}

function EvalPlaceholder() {
  return (
    <section className="card">
      <h2>评测页面</h2>
      <p className="muted">
        评测控制台将在 Phase 3 迁移到 React。此路由用于验证 <code>/eval</code> 的 SPA
        回退与独立开关。
      </p>
    </section>
  );
}

function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [error, setError] = useState('');
  const [path, navigate] = usePath();

  const loadConfig = () => {
    setError('');
    api<Config>('/v1/config')
      .then(setConfig)
      .catch((exc: Error) => setError(exc.message));
  };
  useEffect(loadConfig, []);

  if (error) {
    return <main><p className="error">无法连接 open-rag 服务：{error}</p></main>;
  }
  if (!config) {
    return <main><p className="muted">连接 open-rag 服务中…</p></main>;
  }

  const route = path === '/eval' ? 'eval' : path === '/' ? 'kb' : 'missing';
  const routeEnabled =
    (route === 'kb' && config.web.kb_console) || (route === 'eval' && config.web.eval_console);

  return (
    <>
      <header className="topbar">
        <div className="brand"><span className="logo">◈</span> open-rag 控制台</div>
        <nav>
          {config.web.kb_console && (
            <a
              href="/"
              className={route === 'kb' ? 'active' : ''}
              onClick={(event) => { event.preventDefault(); navigate('/'); }}
            >知识库 + 问答</a>
          )}
          {config.web.eval_console && (
            <a
              href="/eval"
              className={route === 'eval' ? 'active' : ''}
              onClick={(event) => { event.preventDefault(); navigate('/eval'); }}
            >评测</a>
          )}
        </nav>
      </header>
      <main>
        {!routeEnabled && (
          <section className="card">
            <h2>页面不可用</h2>
            <p className="muted">
              {route === 'missing' ? '未知路由。' : '该控制台已在桌面端配置中关闭。'}
            </p>
          </section>
        )}
        {routeEnabled && route === 'kb' && <Overview config={config} onRefresh={loadConfig} />}
        {routeEnabled && route === 'eval' && <EvalPlaceholder />}
        <footer className="muted">open-rag {config.version} · 本地 RAG 引擎</footer>
      </main>
    </>
  );
}

export default App;

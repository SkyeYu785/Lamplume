import { useState, type ReactNode } from 'react';
import type { AnswerRun, EvalRun } from '@shared/types';
import { Modal, StatusPill, fmtNum, fmtPct, fmtTime } from '@shared/ui';

export type CompareItem = {
  id: string;
  title: string;
  meta: string;
  score?: string;
  status: string;
};

export function ComparePickerModal({
  title,
  hint,
  items,
  busy = false,
  onClose,
  onConfirm,
}: {
  title: string;
  hint: string;
  items: CompareItem[];
  busy?: boolean;
  onClose: () => void;
  onConfirm: (ids: string[]) => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  // Runs that are still active or did not finish cleanly have incomplete
  // results; only completed runs can be compared.
  const selectable = items.filter((item) => item.status === 'done');

  const toggle = (id: string) => {
    if (!selectable.some((item) => item.id === id)) return;
    setSelected((current) => {
      if (current.includes(id)) return current.filter((item) => item !== id);
      if (current.length >= 2) return [current[1], id];
      return [...current, id];
    });
  };

  return (
    <Modal
      title={title}
      width={680}
      onClose={onClose}
      busy={busy}
      footer={
        <>
          <span className="faint" style={{ marginRight: 'auto', fontSize: 12 }}>
            已选 {selected.length} / 2
          </span>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={selected.length !== 2 || busy}
            onClick={() => onConfirm(selected)}
          >
            {busy ? '加载中…' : '开始对比'}
          </button>
        </>
      }
    >
      <p className="faint" style={{ fontSize: 12.5 }}>
        {hint}
      </p>
      {selectable.length < 2 ? (
        <p className="faint" style={{ fontSize: 12.5 }}>
          至少需要两次已完成的评测才能对比；未完成的评测不会出现在可选列表中。
        </p>
      ) : null}
      <div className="compare-picker">
        {items.map((item) => {
          const active = selected.includes(item.id);
          const selectableItem = selectable.some((candidate) => candidate.id === item.id);
          return (
            <button
              type="button"
              key={item.id}
              className={`compare-option ${active ? 'active' : ''}`}
              aria-pressed={active}
              disabled={!selectableItem}
              title={selectableItem ? undefined : '评测尚未结束，暂不能对比'}
              onClick={() => toggle(item.id)}
            >
              <span className={`compare-check ${active ? 'on' : ''}`} aria-hidden="true">
                {active ? '✓' : ''}
              </span>
              <span className="run-main">
                <span className="run-title">{item.title}</span>
                <span className="run-sub">{item.meta}</span>
              </span>
              {item.score ? <span className="run-score">{item.score}</span> : null}
              <StatusPill status={item.status} />
            </button>
          );
        })}
      </div>
    </Modal>
  );
}

export function CompareBanner({
  text,
  onExit,
  children,
}: {
  text: string;
  onExit: () => void;
  children?: ReactNode;
}) {
  return (
    <div className="compare-banner">
      <span>{text}</span>
      <span className="row" style={{ gap: 10, flexWrap: 'wrap' }}>
        {children}
        <button type="button" className="link-btn" onClick={onExit}>
          退出对比
        </button>
      </span>
    </div>
  );
}

type MetricKind = 'pct' | 'num' | 'ms';
type MetricDef = { key: string; label: string; kind: MetricKind; lowerBetter?: boolean };

const RETRIEVAL_METRICS: MetricDef[] = [
  { key: 'hit_rate', label: 'Hit', kind: 'pct' },
  { key: 'recall', label: 'Recall', kind: 'pct' },
  { key: 'mrr', label: 'MRR', kind: 'num' },
  { key: 'ndcg', label: 'nDCG', kind: 'num' },
  { key: 'latency_p95', label: 'P95 延迟', kind: 'ms', lowerBetter: true },
  { key: 'candidate_hit_rate', label: '候选召回', kind: 'pct' },
  { key: 'rerank_lift', label: 'Rerank 增益', kind: 'num' },
  { key: 'no_answer_accuracy', label: '拒答准确率', kind: 'pct' },
];

const ANSWER_METRICS: MetricDef[] = [
  { key: 'answer_correctness', label: '答案正确率', kind: 'pct' },
  { key: 'answer_correctness_no_rerank', label: '答案正确率（无 Rerank）', kind: 'pct' },
  { key: 'rerank_lift', label: 'Rerank 增益', kind: 'pct' },
  { key: 'faithfulness', label: '忠实度', kind: 'pct' },
  { key: 'faithfulness_no_rerank', label: '忠实度（无 Rerank）', kind: 'pct' },
  { key: 'citation_rate', label: '引用率', kind: 'pct' },
  { key: 'citation_rate_no_rerank', label: '引用率（无 Rerank）', kind: 'pct' },
  { key: 'refusal_accuracy', label: '拒答准确率', kind: 'pct' },
  { key: 'refusal_accuracy_no_rerank', label: '拒答准确率（无 Rerank）', kind: 'pct' },
  { key: 'refused_answerable', label: '可答案用例误拒', kind: 'num', lowerBetter: true },
  { key: 'latency_p95', label: 'P95 延迟', kind: 'ms', lowerBetter: true },
  { key: 'latency_p95_no_rerank', label: 'P95 延迟（无 Rerank）', kind: 'ms', lowerBetter: true },
];

function formatMetric(value: number | undefined, kind: MetricKind): string {
  if (typeof value !== 'number' || Number.isNaN(value)) return '—';
  if (kind === 'pct') return fmtPct(value);
  if (kind === 'ms') return `${Math.round(value)} ms`;
  return fmtNum(value);
}

function deltaFor(
  a: number | undefined,
  b: number | undefined,
  def: MetricDef,
): { text: string; tone: string } {
  if (typeof a !== 'number' || typeof b !== 'number') return { text: '—', tone: '' };
  const diff = b - a;
  const abs = Math.abs(diff);
  const epsilon = def.kind === 'ms' ? 0.5 : 0.0005;
  if (abs < epsilon) {
    return { text: def.kind === 'pct' ? '0.0pp' : def.kind === 'ms' ? '0 ms' : '0.000', tone: '' };
  }
  const good = def.lowerBetter ? diff < 0 : diff > 0;
  const body =
    def.kind === 'pct'
      ? `${(abs * 100).toFixed(1)}pp`
      : def.kind === 'ms'
        ? `${Math.round(abs)} ms`
        : abs.toFixed(3);
  return { text: `${diff > 0 ? '+' : '−'}${body}`, tone: good ? 'good' : 'bad' };
}

function CompareHeads({
  a,
  b,
}: {
  a: { title: string; meta: string };
  b: { title: string; meta: string };
}) {
  return (
    <div className="compare-heads">
      <div className="compare-head">
        <span className="compare-tag">A</span>
        <div className="compare-head-copy">
          <strong>{a.title}</strong>
          <span className="faint">{a.meta}</span>
        </div>
      </div>
      <div className="compare-head">
        <span className="compare-tag">B</span>
        <div className="compare-head-copy">
          <strong>{b.title}</strong>
          <span className="faint">{b.meta}</span>
        </div>
      </div>
    </div>
  );
}

function MetricDiffTable({
  a,
  b,
  defs,
}: {
  a: Record<string, number>;
  b: Record<string, number>;
  defs: MetricDef[];
}) {
  const rows = defs.filter(
    (def) => typeof a[def.key] === 'number' || typeof b[def.key] === 'number',
  );
  return (
    <div className="table-wrap compare-table-wrap">
      <table className="table compare-table">
        <thead>
          <tr>
            <th>指标</th>
            <th>运行 A</th>
            <th>运行 B</th>
            <th>Δ（B − A）</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((def) => {
            const delta = deltaFor(a[def.key], b[def.key], def);
            return (
              <tr key={def.key}>
                <td>{def.label}</td>
                <td className="num">{formatMetric(a[def.key], def.kind)}</td>
                <td className="num">{formatMetric(b[def.key], def.kind)}</td>
                <td className={`num compare-delta ${delta.tone}`}>{delta.text}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function runMeta(run: EvalRun | AnswerRun): string {
  const rerank = run.config?.rerank === false ? 'Rerank 关' : 'Rerank 开';
  const compare = run.config?.compare_rerank ? ' · 对比 Rerank' : '';
  return `${fmtTime(run.created_at)} · ${run.config?.mode ?? 'hybrid'} · Top ${run.config?.top_k ?? 5} · ${rerank}${compare} · ${run.case_count ?? 0} 条用例`;
}

export function RunCompare({ a, b }: { a: EvalRun; b: EvalRun }) {
  const [onlyDiff, setOnlyDiff] = useState(true);
  const mapA = new Map((a.results ?? []).map((item) => [item.case_id, item]));
  const mapB = new Map((b.results ?? []).map((item) => [item.case_id, item]));
  const caseIds = [...new Set([...mapA.keys(), ...mapB.keys()])];
  const entries = caseIds.map((caseId) => {
    const ra = mapA.get(caseId);
    const rb = mapB.get(caseId);
    const hitA = ra ? Number(ra.metrics?.hit ?? 0) : null;
    const hitB = rb ? Number(rb.metrics?.hit ?? 0) : null;
    const mrrA = ra ? Number(ra.metrics?.mrr ?? 0) : null;
    const mrrB = rb ? Number(rb.metrics?.mrr ?? 0) : null;
    const ndcgA = ra ? Number(ra.metrics?.ndcg ?? 0) : null;
    const ndcgB = rb ? Number(rb.metrics?.ndcg ?? 0) : null;
    const relevantA = (ra?.hits ?? [])
      .filter((hit) => hit.relevant)
      .map((hit) => hit.chunk_id)
      .sort()
      .join('|');
    const relevantB = (rb?.hits ?? [])
      .filter((hit) => hit.relevant)
      .map((hit) => hit.chunk_id)
      .sort()
      .join('|');
    const changed =
      !ra ||
      !rb ||
      hitA !== hitB ||
      Math.abs((mrrA ?? 0) - (mrrB ?? 0)) > 0.0005 ||
      Math.abs((ndcgA ?? 0) - (ndcgB ?? 0)) > 0.0005 ||
      relevantA !== relevantB;
    return {
      caseId,
      question: ra?.question ?? rb?.question ?? caseId,
      hitA,
      hitB,
      mrrA,
      mrrB,
      latencyA: ra?.latency_ms ?? null,
      latencyB: rb?.latency_ms ?? null,
      changed,
    };
  });
  const visible = onlyDiff ? entries.filter((entry) => entry.changed) : entries;

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <div>
            <h3>运行对比</h3>
            <span className="muted">同一评测集的两次检索评测，Δ 为 B 相对 A 的变化</span>
          </div>
        </div>
        <CompareHeads
          a={{
            title: `运行 A · ${a.config?.mode ?? 'hybrid'} · Top ${a.config?.top_k ?? 5}`,
            meta: runMeta(a),
          }}
          b={{
            title: `运行 B · ${b.config?.mode ?? 'hybrid'} · Top ${b.config?.top_k ?? 5}`,
            meta: runMeta(b),
          }}
        />
        <MetricDiffTable a={a.metrics ?? {}} b={b.metrics ?? {}} defs={RETRIEVAL_METRICS} />
      </div>

      <div className="card section">
        <div className="section-head">
          <div>
            <h3>逐条差异</h3>
            <span className="muted">
              {onlyDiff
                ? `${visible.length} / ${entries.length} 条用例结果不同`
                : `共 ${entries.length} 条用例`}
            </span>
          </div>
          <label className="check-inline">
            <input
              type="checkbox"
              checked={onlyDiff}
              onChange={(event) => setOnlyDiff(event.target.checked)}
            />
            <span>仅看差异</span>
          </label>
        </div>
        <div className="compare-cases">
          {!entries.length ? (
            <p className="faint">两次运行都没有逐条结果。</p>
          ) : !visible.length ? (
            <p className="faint">两次运行的逐条结果完全一致。</p>
          ) : (
            visible.map((entry) => (
              <div
                key={entry.caseId}
                className={`compare-case ${entry.changed ? 'changed' : ''}`}
              >
                <div className="compare-case-q">{entry.question}</div>
                <div className="compare-case-scores">
                  <span className={`compare-side ${entry.hitA ? 'good' : 'bad'}`}>
                    A · Hit {entry.hitA ?? '—'} · MRR {entry.mrrA?.toFixed(2) ?? '—'} ·{' '}
                    {entry.latencyA != null ? `${Math.round(entry.latencyA)} ms` : '—'}
                  </span>
                  <span className={`compare-side ${entry.hitB ? 'good' : 'bad'}`}>
                    B · Hit {entry.hitB ?? '—'} · MRR {entry.mrrB?.toFixed(2) ?? '—'} ·{' '}
                    {entry.latencyB != null ? `${Math.round(entry.latencyB)} ms` : '—'}
                  </span>
                  {entry.hitA != null && entry.hitB != null && entry.hitA !== entry.hitB ? (
                    <span className={`compare-delta ${entry.hitB > entry.hitA ? 'good' : 'bad'}`}>
                      Δ Hit {entry.hitB > entry.hitA ? '+' : '−'}
                      {Math.abs(entry.hitB - entry.hitA)}
                    </span>
                  ) : null}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </>
  );
}

type AnswerCase = {
  key: string;
  question: string;
  correct?: number;
  faithful?: number;
  cited?: number;
  refusal?: number;
  refused?: boolean;
  latency?: number;
  correctNoRerank?: number;
};

function answerCaseKey(item: { case_id?: string | null; question: string }): string {
  const caseId = item.case_id?.trim();
  return caseId ? `case:${caseId}` : `question:${item.question}`;
}

function answerCaseMap(run: AnswerRun): Map<string, AnswerCase> {
  const map = new Map<string, AnswerCase>();
  (run.results ?? []).forEach((item) => {
    const key = answerCaseKey(item);
    map.set(key, {
      key,
      question: item.question,
      correct: item.correct,
      faithful: item.faithful,
      cited: item.cited,
      refused: item.refused,
      latency: item.latency_ms,
      correctNoRerank: item.correct_no_rerank,
    });
  });
  (run.refusals ?? []).forEach((item) => {
    const key = answerCaseKey(item);
    map.set(key, {
      key,
      question: item.question,
      refusal: item.refusal_correct,
      refused: item.refused,
      latency: item.latency_ms,
    });
  });
  return map;
}

function answerChips(item: AnswerCase | undefined) {
  if (!item) return <span className="faint">缺失</span>;
  if (typeof item.refusal === 'number') {
    return (
      <>
        <span className={`mini-metric ${item.refusal >= 1 ? 'good' : 'bad'}`}>
          拒答 {item.refusal >= 1 ? '正确' : '错误'}
        </span>
        <span className={`mini-metric ${item.refused ? 'good' : 'bad'}`}>
          {item.refused ? '已拒答' : '误答'}
        </span>
      </>
    );
  }
  return (
    <>
      <span className={`mini-metric ${item.correct ? 'good' : 'bad'}`}>
        {item.correct ? '正确' : '不正确'}
      </span>
      <span className={`mini-metric ${item.faithful ? 'good' : 'bad'}`}>
        忠实 {item.faithful ? '1' : '0'}
      </span>
      <span className={`mini-metric ${item.cited ? 'good' : 'bad'}`}>
        引用 {item.cited ? '1' : '0'}
      </span>
      {typeof item.correctNoRerank === 'number' ? (
        <span className={`mini-metric ${item.correctNoRerank ? 'good' : 'bad'}`}>
          无Rerank {item.correctNoRerank ? '正确' : '不正确'}
        </span>
      ) : null}
    </>
  );
}

function answerChanged(a: AnswerCase | undefined, b: AnswerCase | undefined): boolean {
  if (!a || !b) return true;
  return (
    a.correct !== b.correct ||
    a.faithful !== b.faithful ||
    a.cited !== b.cited ||
    a.refusal !== b.refusal ||
    a.refused !== b.refused
  );
}

export function AnswerRunCompare({ a, b }: { a: AnswerRun; b: AnswerRun }) {
  const [onlyDiff, setOnlyDiff] = useState(true);
  const mapA = answerCaseMap(a);
  const mapB = answerCaseMap(b);
  const keys = [...new Set([...mapA.keys(), ...mapB.keys()])];
  const entries = keys.map((key) => {
    const caseA = mapA.get(key);
    const caseB = mapB.get(key);
    return {
      key,
      question: caseA?.question ?? caseB?.question ?? '',
      a: caseA,
      b: caseB,
      changed: answerChanged(caseA, caseB),
    };
  });
  const visible = onlyDiff ? entries.filter((entry) => entry.changed) : entries;

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <div>
            <h3>答案评测对比</h3>
            <span className="muted">同一评测集的两次答案评测，Δ 为 B 相对 A 的变化</span>
          </div>
        </div>
        <CompareHeads
          a={{
            title: `运行 A · ${a.config?.mode ?? 'hybrid'} · Top ${a.config?.top_k ?? 5}`,
            meta: runMeta(a),
          }}
          b={{
            title: `运行 B · ${b.config?.mode ?? 'hybrid'} · Top ${b.config?.top_k ?? 5}`,
            meta: runMeta(b),
          }}
        />
        <MetricDiffTable a={a.metrics ?? {}} b={b.metrics ?? {}} defs={ANSWER_METRICS} />
      </div>

      <div className="card section">
        <div className="section-head">
          <div>
            <h3>逐条差异</h3>
            <span className="muted">
              {onlyDiff
                ? `${visible.length} / ${entries.length} 条用例结果不同`
                : `共 ${entries.length} 条用例`}
            </span>
          </div>
          <label className="check-inline">
            <input
              type="checkbox"
              checked={onlyDiff}
              onChange={(event) => setOnlyDiff(event.target.checked)}
            />
            <span>仅看差异</span>
          </label>
        </div>
        <div className="compare-cases">
          {!entries.length ? (
            <p className="faint">两次运行都没有逐条结果。</p>
          ) : !visible.length ? (
            <p className="faint">两次运行的逐条结果完全一致。</p>
          ) : (
            visible.map((entry) => (
              <div
                key={entry.key}
                className={`compare-case ${entry.changed ? 'changed' : ''}`}
              >
                <div className="compare-case-q">{entry.question}</div>
                <div className="compare-case-scores">
                  <span className="compare-side">
                    <span className="compare-tag sm">A</span>
                    {answerChips(entry.a)}
                  </span>
                  <span className="compare-side">
                    <span className="compare-tag sm">B</span>
                    {answerChips(entry.b)}
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </>
  );
}

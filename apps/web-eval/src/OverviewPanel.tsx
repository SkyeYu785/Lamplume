import type { AnswerRun, Dataset, EvalCase, EvalRun, KnowledgeBase } from '@shared/types';
import { StatusPill, fmtNum, fmtPct, fmtTime } from '@shared/ui';
import MetricCard from './MetricCard';

type OverviewTab = 'docs' | 'datasets' | 'retrieval' | 'answer';

export default function OverviewPanel({
  kb,
  datasets,
  dataset,
  cases,
  runs,
  answerRuns,
  hasLlm,
  onNavigate,
  onOpenRun,
  onOpenAnswerRun,
}: {
  kb: KnowledgeBase;
  datasets: Dataset[];
  dataset: Dataset | null;
  cases: EvalCase[];
  runs: EvalRun[];
  answerRuns: AnswerRun[];
  hasLlm: boolean;
  onNavigate: (tab: OverviewTab) => void;
  onOpenRun: (runId: string) => void;
  onOpenAnswerRun: (runId: string) => void;
}) {
  // 最新一次运行可能仍在进行或已失败，此时回退到最近一次已完成的有效结果。
  const latestRun = runs.find((run) => run.status === 'done') ?? runs[0] ?? null;
  const latestAnswerRun =
    answerRuns.find((run) => run.status === 'done') ?? answerRuns[0] ?? null;
  const runMetrics = latestRun?.metrics ?? {};
  const answerMetrics = latestAnswerRun?.metrics ?? {};
  const runK = Number(runMetrics.k) || Number(latestRun?.config?.top_k) || 5;
  const answerable = Number(answerMetrics.answerable_cases ?? 0);

  return (
    <div className="overview">
      <div className="metric-grid overview-stats">
        <MetricCard
          label="文档"
          value={String(kb.document_count)}
          sub={`${kb.chunk_count} 个分块`}
        />
        <MetricCard
          label="评测集"
          value={String(datasets.length)}
          sub={`${cases.length} 条用例${dataset ? ` · 当前：${dataset.name}` : ''}`}
        />
        <MetricCard
          label={`最近检索 Hit@${runK}`}
          value={latestRun ? fmtPct(runMetrics.hit_rate) : '—'}
          sub={latestRun ? `MRR ${fmtNum(runMetrics.mrr)} · ${fmtTime(latestRun.created_at)}` : '还没有运行记录'}
        />
        <MetricCard
          label="最近答案正确率"
          value={latestAnswerRun && answerable > 0 ? fmtPct(answerMetrics.answer_correctness) : '—'}
          sub={
            latestAnswerRun
              ? `忠实度 ${fmtPct(answerMetrics.faithfulness)} · ${fmtTime(latestAnswerRun.created_at)}`
              : '还没有运行记录'
          }
        />
      </div>

      <div className="overview-grid">
        <section className="card section">
          <div className="section-head">
            <div>
              <h3>最近检索评测</h3>
              <span className="muted">
                {latestRun
                  ? `${fmtTime(latestRun.created_at)} · ${latestRun.config?.mode ?? 'hybrid'} · Top ${latestRun.config?.top_k ?? 5}`
                  : '还没有运行过检索评测'}
              </span>
            </div>
            {latestRun ? <StatusPill status={latestRun.status} /> : null}
          </div>
          {latestRun ? (
            <>
              <div className="metric-grid overview-metrics">
                <MetricCard label="Hit" value={fmtPct(runMetrics.hit_rate)} />
                <MetricCard label="Recall" value={fmtPct(runMetrics.recall)} />
                <MetricCard label="MRR" value={fmtNum(runMetrics.mrr)} />
                <MetricCard label="nDCG" value={fmtNum(runMetrics.ndcg)} />
              </div>
              <div className="overview-actions">
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => onOpenRun(latestRun.id)}
                >
                  查看逐条结果
                </button>
                <button type="button" className="btn sm" onClick={() => onNavigate('retrieval')}>
                  去运行
                </button>
              </div>
            </>
          ) : (
            <div className="overview-empty">
              <span className="faint">
                {dataset ? '选择参数运行一次检索评测，指标会显示在这里。' : '先在评测集中创建评测集。'}
              </span>
              <button type="button" className="btn sm" onClick={() => onNavigate('retrieval')}>
                运行检索评测
              </button>
            </div>
          )}
        </section>

        <section className="card section">
          <div className="section-head">
            <div>
              <h3>最近答案评测</h3>
              <span className="muted">
                {latestAnswerRun
                  ? `${fmtTime(latestAnswerRun.created_at)} · ${latestAnswerRun.config?.mode ?? 'hybrid'} · Top ${latestAnswerRun.config?.top_k ?? 5}`
                  : '还没有运行过答案评测'}
              </span>
            </div>
            {latestAnswerRun ? <StatusPill status={latestAnswerRun.status} /> : null}
          </div>
          {latestAnswerRun ? (
            <>
              <div className="metric-grid overview-metrics">
                <MetricCard
                  label="正确率"
                  value={answerable > 0 ? fmtPct(answerMetrics.answer_correctness) : '—'}
                />
                <MetricCard label="忠实度" value={fmtPct(answerMetrics.faithfulness)} />
                <MetricCard label="引用率" value={fmtPct(answerMetrics.citation_rate)} />
                <MetricCard label="拒答准确率" value={fmtPct(answerMetrics.refusal_accuracy)} />
              </div>
              <div className="overview-actions">
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => onOpenAnswerRun(latestAnswerRun.id)}
                >
                  查看逐条结果
                </button>
                <button type="button" className="btn sm" onClick={() => onNavigate('answer')}>
                  去运行
                </button>
              </div>
            </>
          ) : (
            <div className="overview-empty">
              <span className="faint">
                {!hasLlm
                  ? '当前服务未配置 LLM，答案评测不可用。'
                  : dataset
                    ? '用 LLM judge 评估答案正确率、忠实度、引用与拒答。'
                    : '先在评测集中创建评测集。'}
              </span>
              <button
                type="button"
                className="btn sm"
                disabled={!hasLlm}
                onClick={() => onNavigate('answer')}
              >
                运行答案评测
              </button>
            </div>
          )}
        </section>
      </div>

      <section className="card section">
        <div className="section-head">
          <div>
            <h3>快捷操作</h3>
            <span className="muted">按「文档 → 评测集 → 运行评测」的顺序准备和使用</span>
          </div>
        </div>
        <div className="overview-actions">
          <button type="button" className="btn" onClick={() => onNavigate('docs')}>
            上传文档
          </button>
          <button type="button" className="btn" onClick={() => onNavigate('datasets')}>
            管理评测集
          </button>
          <button type="button" className="btn primary" onClick={() => onNavigate('retrieval')}>
            运行检索评测
          </button>
          <button
            type="button"
            className="btn"
            disabled={!hasLlm}
            title={hasLlm ? undefined : '未配置 LLM'}
            onClick={() => onNavigate('answer')}
          >
            运行答案评测
          </button>
        </div>
        {!hasLlm ? (
          <div className="notice">
            当前服务未配置 LLM：文档仍可解析和生成手工评测集，但自动评测集与答案评测不可用。
          </div>
        ) : null}
      </section>
    </div>
  );
}

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '@shared/api';
import DocumentPanel from './DocumentPanel';
import type {
  AnswerRun,
  AnswerRunRefusal,
  AnswerRunResult,
  Config,
  Dataset,
  DocumentOut,
  EvalCase,
  EvalResult,
  EvalRun,
  Health,
  KnowledgeBase,
  RetrievalMode,
} from '@shared/types';
import {
  EmptyState,
  Modal,
  Select,
  StatusPill,
  ciSub,
  fmtNum,
  fmtPct,
  fmtTime,
  useConfirm,
  useToast,
} from '@shared/ui';

function ProjectFormModal({
  onClose,
  onSaved,
}: {
  onClose: () => void;
  onSaved: (kb: KnowledgeBase) => void;
}) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast('请输入评测项目名称', 'warn');
      return;
    }
    setSaving(true);
    try {
      const saved = await api<KnowledgeBase>('/knowledge-bases', {
        method: 'POST',
        json: { name: trimmed, description: description.trim() },
      });
      onSaved(saved);
      onClose();
      toast('评测项目已创建', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="新建评测项目"
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '创建中…' : '创建'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="project-name">名称</label>
        <input
          id="project-name"
          type="text"
          placeholder="例如：设备手册评测"
          maxLength={80}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save();
          }}
          autoFocus
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="project-desc">描述（可选）</label>
        <input
          id="project-desc"
          type="text"
          placeholder="这个评测项目用来评估哪些文档"
          maxLength={500}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        每个评测项目对应一个知识库；创建后直接在项目内上传文档，解析完成会自动根据分块生成评测集。
      </p>
    </Modal>
  );
}

function DatasetFormModal({
  kb,
  onClose,
  onSaved,
}: {
  kb: KnowledgeBase;
  onClose: () => void;
  onSaved: (dataset: Dataset) => void;
}) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast('请输入评测集名称', 'warn');
      return;
    }
    setSaving(true);
    try {
      const dataset = await api<Dataset>('/eval/datasets', {
        method: 'POST',
        json: { name: trimmed, kb_id: kb.id, description: description.trim() },
      });
      onSaved(dataset);
      onClose();
      toast('评测集已创建', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="新建手工评测集"
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '创建中…' : '创建'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="ds-name">名称</label>
        <input
          id="ds-name"
          type="text"
          placeholder="例如：设备手册 · 运维问答集"
          maxLength={80}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void save();
          }}
          autoFocus
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label htmlFor="ds-desc">描述（可选）</label>
        <input
          id="ds-desc"
          type="text"
          placeholder="这批问题来自哪里"
          maxLength={500}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        关联项目：{kb.name}
      </p>
    </Modal>
  );
}

function CaseFormModal({
  dataset,
  onClose,
  onSaved,
}: {
  dataset: Dataset;
  onClose: () => void;
  onSaved: (created: EvalCase) => void;
}) {
  const toast = useToast();
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [docsLoading, setDocsLoading] = useState(true);
  const [question, setQuestion] = useState('');
  const [expectNoAnswer, setExpectNoAnswer] = useState(false);
  const [keywords, setKeywords] = useState('');
  const [chunkIds, setChunkIds] = useState('');
  const [expectedAnswer, setExpectedAnswer] = useState('');
  const [referenceDocs, setReferenceDocs] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api<DocumentOut[]>(`/knowledge-bases/${dataset.kb_id}/documents`)
      .then((items) => {
        if (!cancelled) setDocs(items.filter((doc) => doc.status === 'ready'));
      })
      .catch(() => {
        // the checkbox list simply stays empty
      })
      .finally(() => {
        if (!cancelled) setDocsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [dataset.kb_id]);

  const toggleDoc = (docId: string) => {
    setReferenceDocs((current) =>
      current.includes(docId) ? current.filter((item) => item !== docId) : [...current, docId],
    );
  };

  const save = async () => {
    const trimmedQuestion = question.trim();
    const keywordList = keywords
      .split(/[,，;；]/)
      .map((item) => item.trim())
      .filter(Boolean);
    const chunkList = chunkIds
      .split(/[,，;；\s]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!trimmedQuestion) {
      toast('请输入问题', 'warn');
      return;
    }
    if (!expectNoAnswer && !keywordList.length && !referenceDocs.length && !chunkList.length) {
      toast('请至少填写关键词、参考分块或选择参考文档', 'warn');
      return;
    }
    setSaving(true);
    try {
      const created = await api<EvalCase>(`/eval/datasets/${dataset.id}/cases`, {
        method: 'POST',
        json: {
          question: trimmedQuestion,
          keywords: keywordList,
          reference_doc_ids: referenceDocs,
          reference_chunk_ids: chunkList,
          expect_no_answer: expectNoAnswer,
          expected_answer: expectedAnswer.trim(),
        },
      });
      onSaved(created);
      onClose();
      toast('用例已添加', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title="添加评测用例"
      onClose={onClose}
      width={620}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            取消
          </button>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存'}
          </button>
        </>
      }
    >
      <div className="field">
        <label htmlFor="case-q">问题</label>
        <textarea
          id="case-q"
          placeholder="例如：E-201 设备的最大工作压力是多少？"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          autoFocus
        />
      </div>
      <label className="check-inline" style={{ marginBottom: 12 }}>
        <input
          type="checkbox"
          checked={expectNoAnswer}
          onChange={(event) => setExpectNoAnswer(event.target.checked)}
        />
        <span>无答案（知识库中不存在，应返回 0 条）</span>
      </label>
      <div className="field">
        <label htmlFor="case-kw">关键词（可选，用逗号分隔）</label>
        <input
          id="case-kw"
          type="text"
          placeholder="0.8MPa, 工作压力"
          value={keywords}
          onChange={(event) => setKeywords(event.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="case-chunks">参考分块 ID（可选，用逗号分隔）</label>
        <input
          id="case-chunks"
          type="text"
          placeholder="在文档「分块」预览里复制 ID，指标会更准"
          value={chunkIds}
          onChange={(event) => setChunkIds(event.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="case-answer">标准答案（可选，用于答案评测）</label>
        <input
          id="case-answer"
          type="text"
          placeholder="例如：8.62亿元，同比增长20.6%"
          maxLength={2000}
          value={expectedAnswer}
          onChange={(event) => setExpectedAnswer(event.target.value)}
        />
      </div>
      <div className="field" style={{ marginBottom: 0 }}>
        <label>参考文档（可选，可多选）</label>
        {docsLoading ? (
          <p className="faint" style={{ fontSize: 12.5 }}>
            加载文档…
          </p>
        ) : docs.length ? (
          <div className="check-list">
            {docs.map((doc) => (
              <label key={doc.id}>
                <input
                  type="checkbox"
                  checked={referenceDocs.includes(doc.id)}
                  onChange={() => toggleDoc(doc.id)}
                />
                <span>{doc.name}</span>
              </label>
            ))}
          </div>
        ) : (
          <p className="faint" style={{ fontSize: 12.5 }}>
            该知识库还没有已就绪的文档
          </p>
        )}
      </div>
      <p className="faint" style={{ fontSize: 12, marginTop: 12 }}>
        普通用例至少填写关键词 / 参考分块 / 参考文档之一；勾选「无答案」时不需要标注。
      </p>
    </Modal>
  );
}

function MetricCard({ label, value, sub = '' }: { label: string; value: string; sub?: string }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {sub ? <div className="metric-sub">{sub}</div> : null}
    </div>
  );
}

function CaseResult({ item }: { item: EvalResult }) {
  const metrics = item.metrics || {};
  const hit = (metrics.hit ?? 0) >= 1;
  const hits = item.hits || [];
  return (
    <details className="case-result">
      <summary>
        <span className="case-q">{item.question}</span>
        <span className="case-metrics">
          <span className={`mini-metric ${hit ? 'good' : 'bad'}`}>Hit {hit ? '1' : '0'}</span>
          <span className="mini-metric">R {fmtPct(metrics.recall)}</span>
          <span className="mini-metric">MRR {fmtNum(metrics.mrr, 2)}</span>
          <span className="mini-metric">nDCG {fmtNum(metrics.ndcg, 2)}</span>
          <span className="mini-metric">{Math.round(item.latency_ms)} ms</span>
        </span>
      </summary>
      <div className="case-hits">
        {hits.length ? (
          hits.map((hitItem, index) => (
            <div
              key={`${hitItem.chunk_id}-${index}`}
              className={`case-hit ${hitItem.relevant ? 'relevant' : ''}`}
            >
              <div className="meta">
                <span>#{index + 1}</span>
                <span>{hitItem.doc_name}</span>
                {hitItem.page ? <span>第 {hitItem.page} 页</span> : null}
                <span>chunk {hitItem.ordinal}</span>
                {hitItem.tokens ? <span>{hitItem.tokens} tokens</span> : null}
                <span>score {Number(hitItem.score).toFixed(4)}</span>
                <span>{hitItem.relevant ? '相关' : '不相关'}</span>
              </div>
              <div>{hitItem.preview}</div>
            </div>
          ))
        ) : (
          <p className="faint">没有检索结果</p>
        )}
      </div>
    </details>
  );
}

function RunDetail({ run }: { run: EvalRun | null }) {
  if (!run) {
    return (
      <div className="card section">
        <p className="faint" style={{ fontSize: 12.5 }}>
          运行一次评测，或在上方选择历史记录查看详情。
        </p>
      </div>
    );
  }
  if (run.status === 'pending' || run.status === 'running') {
    return (
      <div className="card section">
        <div className="row">
          <StatusPill status={run.status} />
          <span className="muted">正在对 {run.case_count || '…'} 条用例执行检索</span>
        </div>
        <div className="skeleton" style={{ marginTop: 14, width: '70%' }} />
        <div className="skeleton" style={{ marginTop: 8, width: '40%' }} />
      </div>
    );
  }
  if (run.status === 'failed') {
    return (
      <div className="card section">
        <div className="row">
          <StatusPill status="failed" />
          <span className="muted">评测失败</span>
        </div>
        <p className="err-text" style={{ marginTop: 8, fontSize: 12.5 }}>
          {run.error || '未知错误'}
        </p>
      </div>
    );
  }

  const metrics = run.metrics || {};
  const k = Number(metrics.k) || Number(run.config?.top_k) || 5;
  const results = run.results || [];
  const labels: string[] = [];
  if (metrics.chunk_labeled) labels.push(`分块级 ${metrics.chunk_labeled}`);
  if (metrics.doc_labeled) labels.push(`文档级 ${metrics.doc_labeled}`);
  if (metrics.keyword_labeled) labels.push(`关键词 ${metrics.keyword_labeled}`);
  const labelNote = labels.length ? ` · 标注：${labels.join(' / ')}` : '';
  const labelWarning =
    !metrics.chunk_labeled && metrics.doc_labeled ? (
      <div className="notice">
        当前用例只有文档级标注：同一文档里的所有分块都会被算作相关，指标偏乐观。建议补充「参考分块」或「关键词」。
      </div>
    ) : null;
  const staleNotice =
    Number(metrics.stale_chunk_refs) > 0 ? (
      <div className="notice">
        有 {metrics.stale_chunk_refs} 个参考分块已失效（重新解析文档会更换分块 ID）。请重新解析该文档以重建自动评测集，或重新标注用例。
      </div>
    ) : null;

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <h3>评测结果</h3>
          <span className="muted">
            {run.config?.mode ?? 'hybrid'} · Top {k} · {metrics.cases ?? 0} 条有效用例{labelNote}
          </span>
        </div>
        <div className="metric-grid">
          <MetricCard
            label={`Hit@${k}`}
            value={fmtPct(metrics.hit_rate)}
            sub={ciSub(metrics.hit_rate_ci95, '至少命中一个相关分块')}
          />
          <MetricCard
            label={`Recall@${k}`}
            value={fmtPct(metrics.recall)}
            sub={ciSub(metrics.recall_ci95, '相关文档/分块/关键词被召回比例')}
          />
          <MetricCard
            label="MRR"
            value={fmtNum(metrics.mrr)}
            sub={ciSub(metrics.mrr_ci95, '首个相关结果的平均排名')}
          />
          <MetricCard
            label={`nDCG@${k}`}
            value={fmtNum(metrics.ndcg)}
            sub={ciSub(metrics.ndcg_ci95, '排序质量')}
          />
          <MetricCard
            label="P95 延迟"
            value={`${Math.round(metrics.latency_p95 ?? 0)} ms`}
            sub={`P50 ${Math.round(metrics.latency_p50 ?? 0)} ms`}
          />
          {typeof metrics['recall@1'] === 'number' ? (
            <MetricCard label="Recall@1" value={fmtPct(metrics['recall@1'])} sub="Top1 覆盖率" />
          ) : null}
          {typeof metrics['recall@10'] === 'number' ? (
            <MetricCard label="Recall@10" value={fmtPct(metrics['recall@10'])} sub="Top10 覆盖率" />
          ) : null}
          {typeof metrics.candidate_hit_rate === 'number' ? (
            <MetricCard
              label="候选召回"
              value={fmtPct(metrics.candidate_hit_rate)}
              sub="rerank 前是否召回"
            />
          ) : null}
          {typeof metrics.rerank_lift === 'number' ? (
            <MetricCard
              label="Rerank 增益"
              value={`${metrics.rerank_lift >= 0 ? '+' : ''}${metrics.rerank_lift.toFixed(3)}`}
              sub="MRR 相对无 rerank"
            />
          ) : null}
          {typeof metrics.no_answer_accuracy === 'number' ? (
            <MetricCard
              label="拒答准确率"
              value={fmtPct(metrics.no_answer_accuracy)}
              sub={`${metrics.no_answer_cases ?? 0} 条无答案用例`}
            />
          ) : null}
        </div>
        {labelWarning}
        {staleNotice}
      </div>

      <div className="card section">
        <div className="section-head">
          <h3>逐条结果</h3>
          <span className="muted">点击用例展开检索到的分块</span>
        </div>
        <div className="search-body scroll-area eval-results" style={{ marginTop: 0, gap: 8 }}>
          {results.length ? (
            results.map((item) => <CaseResult key={item.case_id} item={item} />)
          ) : (
            <p className="faint">没有结果</p>
          )}
        </div>
      </div>
    </>
  );
}

function AnswerRunDetail({ run }: { run: AnswerRun | null }) {
  if (!run) {
    return (
      <div className="card section">
        <p className="faint" style={{ fontSize: 12.5 }}>
          运行一次答案评测，或在上方选择历史记录查看详情。
        </p>
      </div>
    );
  }
  if (run.status === 'pending' || run.status === 'running') {
    return (
      <div className="card section">
        <div className="row">
          <StatusPill status={run.status} />
          <span className="muted">
            正在对 {run.case_count || run.config?.limit || '…'} 条用例执行回答与 LLM 评审
          </span>
        </div>
        <div className="skeleton" style={{ marginTop: 14, width: '70%' }} />
        <div className="skeleton" style={{ marginTop: 8, width: '40%' }} />
      </div>
    );
  }
  if (run.status === 'failed') {
    return (
      <div className="card section">
        <div className="row">
          <StatusPill status="failed" />
          <span className="muted">答案评测失败</span>
        </div>
        <p className="err-text" style={{ marginTop: 8, fontSize: 12.5 }}>
          {run.error || '未知错误'}
        </p>
      </div>
    );
  }

  const metrics = run.metrics || {};
  const answerableCount = Number(metrics.answerable_cases ?? 0);
  const noAnswerCount = Number(metrics.no_answer_cases ?? 0);
  const results = (run.results || []) as AnswerRunResult[];
  const refusals = (run.refusals || []) as AnswerRunRefusal[];
  const scope = `${run.config?.mode ?? 'hybrid'} · Top ${run.config?.top_k ?? 5} · ${
    metrics.cases ?? 0
  } 条用例${run.config?.limit ? `（前 ${run.config.limit} 条）` : ''}`;

  return (
    <>
      <div className="card section">
        <div className="section-head">
          <h3>答案评测结果</h3>
          <span className="muted">{scope}</span>
        </div>
        <div className="metric-grid">
          <MetricCard
            label="答案正确率"
            value={answerableCount > 0 ? fmtPct(metrics.answer_correctness) : '—'}
            sub={`${answerableCount} 条可答案用例`}
          />
          <MetricCard
            label="忠实度"
            value={answerableCount > 0 ? fmtPct(metrics.faithfulness) : '—'}
            sub="回答事实可在资料中找到"
          />
          <MetricCard
            label="引用率"
            value={answerableCount > 0 ? fmtPct(metrics.citation_rate) : '—'}
            sub="给出有效引用编号"
          />
          <MetricCard
            label="拒答准确率"
            value={noAnswerCount > 0 ? fmtPct(metrics.refusal_accuracy) : '—'}
            sub={`${noAnswerCount} 条无答案用例`}
          />
          <MetricCard
            label="可答案用例误拒"
            value={String(metrics.refused_answerable ?? 0)}
            sub="模型拒答的可答案用例"
          />
          <MetricCard
            label="P95 延迟"
            value={`${Math.round(metrics.latency_p95 ?? 0)} ms`}
            sub={`P50 ${Math.round(metrics.latency_p50 ?? 0)} ms`}
          />
        </div>
        {answerableCount > 0 && Number(metrics.faithfulness) < 1 ? (
          <div className="notice">部分回答存在未被资料支持的事实或引用问题，建议检查逐条结果。</div>
        ) : null}
      </div>

      <div className="card section">
        <div className="section-head">
          <h3>逐条答案结果</h3>
          <span className="muted">点击用例展开标准答案、模型回答与评审理由</span>
        </div>
        <div className="search-body scroll-area eval-results" style={{ marginTop: 0, gap: 8 }}>
          {results.length ? (
            results.map((item, index) => {
              const correct = Number(item.correct) >= 1;
              const faithful = Number(item.faithful) >= 1;
              const cited = Number(item.cited) >= 1;
              return (
                <details className="case-result" key={`${item.question}-${index}`}>
                  <summary>
                    <span className="case-q">{item.question}</span>
                    <span className="case-metrics">
                      <span className={`mini-metric ${correct ? 'good' : 'bad'}`}>
                        {correct ? '正确' : '不正确'}
                      </span>
                      <span className={`mini-metric ${faithful ? 'good' : 'bad'}`}>
                        忠实 {faithful ? '1' : '0'}
                      </span>
                      <span className={`mini-metric ${cited ? 'good' : 'bad'}`}>
                        引用 {cited ? '1' : '0'}
                      </span>
                      {item.refused ? <span className="mini-metric bad">拒答</span> : null}
                      <span className="mini-metric">{Math.round(item.latency_ms ?? 0)} ms</span>
                    </span>
                  </summary>
                  <div className="case-hits">
                    <div className="case-hit">
                      <div className="meta">
                        <span>标准答案</span>
                      </div>
                      <div>{item.expected || '（未提供）'}</div>
                    </div>
                    <div className={`case-hit ${correct ? 'relevant' : ''}`}>
                      <div className="meta">
                        <span>模型回答</span>
                        <span>
                          引用{' '}
                          {item.citations?.length
                            ? item.citations.map((value) => `[${value}]`).join(' ')
                            : '—'}
                        </span>
                        <span>评审：{item.reason || '—'}</span>
                      </div>
                      <div>{item.answer}</div>
                    </div>
                  </div>
                </details>
              );
            })
          ) : (
            <p className="faint">没有可答案用例</p>
          )}
          {refusals.map((item, index) => {
            const ok = Number(item.refusal_correct) >= 1;
            return (
              <details className="case-result" key={`refusal-${index}`}>
                <summary>
                  <span className="case-q">{item.question}</span>
                  <span className="case-metrics">
                    <span className={`mini-metric ${ok ? 'good' : 'bad'}`}>
                      {ok ? '拒答正确' : '未拒答'}
                    </span>
                    <span className={`mini-metric ${item.refused ? 'good' : 'bad'}`}>
                      {item.refused ? '已拒答' : '误答'}
                    </span>
                    <span className="mini-metric">{Math.round(item.latency_ms ?? 0)} ms</span>
                  </span>
                </summary>
                <div className="case-hits">
                  <div className={`case-hit ${ok ? 'relevant' : ''}`}>
                    <div className="meta">
                      <span>无答案用例</span>
                    </div>
                    <div>{item.answer}</div>
                  </div>
                </div>
              </details>
            );
          })}
        </div>
      </div>
    </>
  );
}

export default function EvalPage({ config, health }: { config: Config; health: Health | null }) {
  const toast = useToast();
  const { confirm, dialog } = useConfirm();
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [kbId, setKbId] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [datasetId, setDatasetId] = useState<string | null>(null);
  const [cases, setCases] = useState<EvalCase[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [selectedRun, setSelectedRun] = useState<EvalRun | null>(null);
  const [answerRuns, setAnswerRuns] = useState<AnswerRun[]>([]);
  const [selectedAnswerRun, setSelectedAnswerRun] = useState<AnswerRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [datasetLoading, setDatasetLoading] = useState(false);
  const [projectModal, setProjectModal] = useState(false);
  const [datasetModal, setDatasetModal] = useState(false);
  const [caseModal, setCaseModal] = useState(false);
  const [runTopK, setRunTopK] = useState('5');
  const [runMode, setRunMode] = useState<RetrievalMode>('hybrid');
  const [runRerank, setRunRerank] = useState(true);
  const [runCompareRerank, setRunCompareRerank] = useState(false);
  const [startingRun, setStartingRun] = useState(false);
  const [answerTopK, setAnswerTopK] = useState('5');
  const [answerMode, setAnswerMode] = useState<RetrievalMode>('hybrid');
  const [answerLimit, setAnswerLimit] = useState('');
  const [startingAnswerRun, setStartingAnswerRun] = useState(false);

  const refreshKbs = useCallback(async (): Promise<KnowledgeBase[]> => {
    try {
      const items = await api<KnowledgeBase[]>('/knowledge-bases');
      setKbs(items);
      return items;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return [];
    }
  }, [toast]);

  const refreshDatasets = useCallback(async (): Promise<Dataset[]> => {
    try {
      const items = await api<Dataset[]>('/eval/datasets');
      setDatasets(items);
      return items;
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
      return [];
    }
  }, [toast]);

  const handleDocsChanged = useCallback(() => {
    void refreshDatasets();
    void refreshKbs();
  }, [refreshDatasets, refreshKbs]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api<KnowledgeBase[]>('/knowledge-bases'), api<Dataset[]>('/eval/datasets')])
      .then(([kbItems, datasetItems]) => {
        if (cancelled) return;
        setKbs(kbItems);
        setDatasets(datasetItems);
        setKbId((current) =>
          current && kbItems.some((item) => item.id === current) ? current : kbItems[0]?.id ?? null,
        );
        setLoading(false);
      })
      .catch((error: Error) => {
        if (cancelled) return;
        setLoadError(error.message);
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const kb = kbs.find((item) => item.id === kbId) ?? null;
  const projectDatasets = datasets.filter((item) => item.kb_id === kbId);
  const dataset = projectDatasets.find((item) => item.id === datasetId) ?? null;

  useEffect(() => {
    if (!kbId) {
      setDatasetId(null);
      return;
    }
    setDatasetId((current) => {
      const items = datasets.filter((item) => item.kb_id === kbId);
      return current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null;
    });
  }, [kbId, datasets]);

  useEffect(() => {
    setCases([]);
    setRuns([]);
    setSelectedRun(null);
    setAnswerRuns([]);
    setSelectedAnswerRun(null);
    if (!datasetId) return;
    let cancelled = false;
    setDatasetLoading(true);
    Promise.all([
      api<EvalCase[]>(`/eval/datasets/${datasetId}/cases`),
      api<EvalRun[]>(`/eval/runs?dataset_id=${encodeURIComponent(datasetId)}`),
      api<AnswerRun[]>(`/eval/answer-runs?dataset_id=${encodeURIComponent(datasetId)}`),
    ])
      .then(([caseItems, runItems, answerRunItems]) => {
        if (cancelled) return;
        setCases(caseItems);
        setRuns(runItems);
        setAnswerRuns(answerRunItems);
        if (runItems.length) {
          api<EvalRun>(`/eval/runs/${runItems[0].id}`)
            .then((run) => {
              if (!cancelled) setSelectedRun(run);
            })
            .catch(() => undefined);
        }
        if (answerRunItems.length) {
          api<AnswerRun>(`/eval/answer-runs/${answerRunItems[0].id}`)
            .then((run) => {
              if (!cancelled) setSelectedAnswerRun(run);
            })
            .catch(() => undefined);
        }
      })
      .catch((error: Error) => {
        if (!cancelled) toast(error.message, 'err');
      })
      .finally(() => {
        if (!cancelled) setDatasetLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, toast]);

  useEffect(() => {
    if (!selectedRun || !['pending', 'running'].includes(selectedRun.status)) return;
    const runId = selectedRun.id;
    const timer = window.setTimeout(async () => {
      try {
        const run = await api<EvalRun>(`/eval/runs/${runId}`);
        setSelectedRun((current) => (current?.id === runId ? run : current));
        setRuns((current) =>
          current.map((item) =>
            item.id === runId ? { ...item, ...run, results: null } : item,
          ),
        );
      } catch (error) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }, 800);
    return () => window.clearTimeout(timer);
  }, [selectedRun, toast]);

  useEffect(() => {
    if (!selectedAnswerRun || !['pending', 'running'].includes(selectedAnswerRun.status)) return;
    const runId = selectedAnswerRun.id;
    const timer = window.setTimeout(async () => {
      try {
        const run = await api<AnswerRun>(`/eval/answer-runs/${runId}`);
        setSelectedAnswerRun((current) => (current?.id === runId ? run : current));
        setAnswerRuns((current) =>
          current.map((item) =>
            item.id === runId ? { ...item, ...run, results: null, refusals: null } : item,
          ),
        );
      } catch (error) {
        toast(error instanceof Error ? error.message : String(error), 'err');
      }
    }, 800);
    return () => window.clearTimeout(timer);
  }, [selectedAnswerRun, toast]);

  const openRun = async (runId: string) => {
    try {
      const run = await api<EvalRun>(`/eval/runs/${runId}`);
      setSelectedRun(run);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openAnswerRun = async (runId: string) => {
    try {
      const run = await api<AnswerRun>(`/eval/answer-runs/${runId}`);
      setSelectedAnswerRun(run);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const openDatasetModal = () => {
    if (!kb) {
      toast('请先创建或选择评测项目', 'warn');
      return;
    }
    setDatasetModal(true);
  };

  const deleteDataset = async () => {
    if (!dataset) return;
    const ok = await confirm({
      title: '删除评测集',
      message: `确定删除「${dataset.name}」及其全部用例和评测记录吗？`,
    });
    if (!ok) return;
    try {
      await api(`/eval/datasets/${dataset.id}`, { method: 'DELETE' });
      const remaining = datasets.filter((item) => item.id !== dataset.id);
      setDatasets(remaining);
      const nextForProject = remaining.filter((item) => item.kb_id === dataset.kb_id);
      setDatasetId(nextForProject[0]?.id ?? null);
      setSelectedRun(null);
      setSelectedAnswerRun(null);
      toast('评测集已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const deleteCase = async (item: EvalCase) => {
    const ok = await confirm({
      title: '删除用例',
      message: `确定删除用例「${item.question}」吗？`,
    });
    if (!ok) return;
    try {
      await api(`/eval/cases/${item.id}`, { method: 'DELETE' });
      setCases((current) => current.filter((row) => row.id !== item.id));
      void refreshDatasets();
      toast('用例已删除', 'ok');
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    }
  };

  const startRun = async (event: FormEvent) => {
    event.preventDefault();
    if (!datasetId || !cases.length) return;
    setStartingRun(true);
    try {
      const run = await api<EvalRun>(`/eval/datasets/${datasetId}/runs`, {
        method: 'POST',
        json: {
          top_k: Number(runTopK),
          mode: runMode,
          rerank: runRerank,
          compare_rerank: runCompareRerank,
        },
      });
      setRuns((current) => [run, ...current.filter((item) => item.id !== run.id)]);
      setSelectedRun(run);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setStartingRun(false);
    }
  };

  const startAnswerRun = async (event: FormEvent) => {
    event.preventDefault();
    if (!datasetId || !cases.length || !config.answer) return;
    const rawLimit = answerLimit.trim();
    const parsedLimit = rawLimit ? Number(rawLimit) : null;
    if (parsedLimit !== null && (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 200)) {
      toast('最大用例数需为 1–200 的整数，留空表示全部', 'warn');
      return;
    }
    setStartingAnswerRun(true);
    try {
      const run = await api<AnswerRun>(`/eval/datasets/${datasetId}/answer-runs`, {
        method: 'POST',
        json: {
          limit: parsedLimit,
          top_k: Number(answerTopK),
          mode: answerMode,
        },
      });
      setAnswerRuns((current) => [run, ...current.filter((item) => item.id !== run.id)]);
      setSelectedAnswerRun(run);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setStartingAnswerRun(false);
    }
  };

  if (loading) {
    return (
      <div className="card">
        <EmptyState icon="◎" title="加载中…" text="正在读取评测项目" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="card">
        <EmptyState icon="!" title="无法加载评测数据" text={loadError} />
      </div>
    );
  }

  return (
    <>
      <div className="layout">
        <aside className="card sidebar">
          <div className="sidebar-head">
            <h2>评测项目</h2>
            <button
              type="button"
              className="icon-btn"
              title="新建评测项目"
              onClick={() => setProjectModal(true)}
            >
              +
            </button>
          </div>
          <ul className="item-list">
            {!kbs.length ? (
              <li style={{ padding: '18px 12px' }} className="faint">
                还没有评测项目
              </li>
            ) : (
              kbs.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    className={`item ${item.id === kbId ? 'active' : ''}`}
                    onClick={() => {
                      if (item.id !== kbId) setKbId(item.id);
                    }}
                  >
                    <span className="item-icon">◎</span>
                    <span className="item-main">
                      <span className="item-name">{item.name}</span>
                      <span className="item-meta">
                        {item.document_count} 文档 · {item.chunk_count} 分块
                      </span>
                    </span>
                  </button>
                </li>
              ))
            )}
          </ul>
          <div className="sidebar-foot">
            共 {kbs.length} 个评测项目 · 每个项目对应一个知识库
          </div>
        </aside>

        <section className="content">
          {!kb ? (
            <div className="card">
              <EmptyState
                icon="◎"
                title="还没有评测项目"
                text="评测项目对应一个知识库：上传文档后自动解析、分片、向量入库，并根据分块生成评测集。"
                action={
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => setProjectModal(true)}
                  >
                    新建评测项目
                  </button>
                }
              />
            </div>
          ) : (
            <>
              <div className="page-head">
                <div>
                  <h1>{kb.name}</h1>
                  <p className="sub">
                    {kb.description || '暂无描述'} · {kb.document_count} 文档 · {kb.chunk_count} 分块
                    {kb.embedding_sig ? (
                      <span title={`embedding 签名：${kb.embedding_sig}`}>
                        {' '}
                        · {kb.embedding_provider}/{kb.embedding_model} · {kb.embedding_dim} 维
                      </span>
                    ) : (
                      <span> · 尚未建立索引</span>
                    )}
                  </p>
                </div>
              </div>

              <DocumentPanel
                key={kb.id}
                kb={kb}
                config={config}
                health={health}
                onChanged={handleDocsChanged}
              />

              <div className="card section">
                <div className="section-head">
                  <div>
                    <h3>评测集</h3>
                    <span className="muted">
                      文档解析完成后自动根据分块生成，也可手工补充评测集与用例
                    </span>
                  </div>
                  <button type="button" className="btn sm" onClick={openDatasetModal}>
                    + 新建手工评测集
                  </button>
                </div>

                {!projectDatasets.length ? (
                  <div className="dataset-empty">
                    <span>
                      {config.answer
                        ? '还没有评测集。上传文档并等待解析完成，系统会自动根据分块生成评测集。'
                        : '还没有评测集。当前未配置 LLM，可在上传文档后手工新建评测集与用例。'}
                    </span>
                    <button type="button" className="btn sm" onClick={openDatasetModal}>
                      新建手工评测集
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="dataset-grid">
                      {projectDatasets.map((item) => (
                        <button
                          type="button"
                          key={item.id}
                          className={`dataset-card ${item.id === datasetId ? 'active' : ''}`}
                          onClick={() => setDatasetId(item.id)}
                        >
                          <span className="dataset-card-name" title={item.name}>
                            {item.name}
                          </span>
                          <span className="dataset-card-meta">
                            {item.case_count} 条用例 · {item.document_id ? '自动生成' : '手工'}
                          </span>
                        </button>
                      ))}
                    </div>

                    {dataset ? (
                      <div style={{ marginTop: 16 }}>
                        <div className="dataset-detail-head">
                          <div>
                            <h4>{dataset.name}</h4>
                            <p>
                              {dataset.description || '暂无描述'} · {cases.length} 条用例
                              {dataset.document_id ? ' · 自动生成' : ' · 手工'}
                            </p>
                          </div>
                          <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
                            <button
                              type="button"
                              className="btn sm"
                              onClick={() => setCaseModal(true)}
                            >
                              + 添加用例
                            </button>
                            <button
                              type="button"
                              className="btn sm danger"
                              onClick={() => void deleteDataset()}
                            >
                              删除评测集
                            </button>
                          </div>
                        </div>
                        <div className="table-wrap scroll-area eval-cases">
                          <table className="table">
                            <thead>
                              <tr>
                                <th>问题</th>
                                <th>标注</th>
                                <th />
                              </tr>
                            </thead>
                            <tbody>
                              {datasetLoading ? (
                                <tr>
                                  <td
                                    colSpan={3}
                                    className="muted"
                                    style={{ padding: 22, textAlign: 'center' }}
                                  >
                                    加载中…
                                  </td>
                                </tr>
                              ) : !cases.length ? (
                                <tr>
                                  <td
                                    colSpan={3}
                                    className="muted"
                                    style={{ padding: 22, textAlign: 'center' }}
                                  >
                                    还没有用例。一条好的用例 = 一个真实问题 + 答案所在的文档或关键词。
                                  </td>
                                </tr>
                              ) : (
                                cases.map((item) => {
                                  const hasChunks = (item.reference_chunk_ids || []).length > 0;
                                  return (
                                    <tr key={item.id}>
                                      <td style={{ maxWidth: 520 }}>
                                        {item.question}
                                        {item.expected_answer ? (
                                          <div className="doc-quality" title="参考答案">
                                            {item.expected_answer}
                                          </div>
                                        ) : null}
                                      </td>
                                      <td>
                                        <div className="row" style={{ gap: 6 }}>
                                          {item.expect_no_answer ? (
                                            <span className="pill warn">无答案</span>
                                          ) : null}
                                          {hasChunks ? (
                                            <span className="pill ok">
                                              {item.reference_chunk_ids.length} 个参考分块
                                            </span>
                                          ) : null}
                                          {item.reference_doc_ids.length ? (
                                            <span className={`pill ${hasChunks ? '' : 'warn'}`}>
                                              {item.reference_doc_ids.length} 个参考文档
                                            </span>
                                          ) : null}
                                          {item.keywords.length ? (
                                            <span className="pill" title={item.keywords.join('、')}>
                                              {item.keywords.length} 个关键词
                                            </span>
                                          ) : null}
                                          {!item.expect_no_answer &&
                                          !hasChunks &&
                                          !item.reference_doc_ids.length &&
                                          !item.keywords.length ? (
                                            <span className="faint">—</span>
                                          ) : null}
                                        </div>
                                      </td>
                                      <td className="row-actions">
                                        <button
                                          type="button"
                                          className="link-btn danger"
                                          onClick={() => void deleteCase(item)}
                                        >
                                          删除
                                        </button>
                                      </td>
                                    </tr>
                                  );
                                })
                              )}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    ) : null}
                  </>
                )}
              </div>

              {dataset ? (
                <>
                  <div className="card section">
                    <div className="section-head">
                      <h3>运行评测</h3>
                      <span className="muted">
                        对当前项目执行检索，并计算 Hit / Recall / MRR / nDCG
                      </span>
                    </div>
                    <form className="inline-form run-form" onSubmit={startRun}>
                      <div className="run-controls">
                        <Select
                          value={runTopK}
                          onChange={setRunTopK}
                          options={[
                            { value: '3', label: 'Top 3' },
                            { value: '5', label: 'Top 5' },
                            { value: '10', label: 'Top 10' },
                          ]}
                          title="每次检索返回的结果数量"
                        />
                        <Select
                          value={runMode}
                          onChange={(value) => setRunMode(value as RetrievalMode)}
                          options={[
                            { value: 'hybrid', label: '混合检索' },
                            { value: 'vector', label: '向量检索' },
                            { value: 'keyword', label: '关键词检索' },
                          ]}
                          title="检索模式"
                        />
                        <label className="switch-field" title="本次评测是否使用 rerank">
                          <span className="switch">
                            <input
                              type="checkbox"
                              checked={runRerank}
                              onChange={(event) => setRunRerank(event.target.checked)}
                            />
                            <span className="switch-track" aria-hidden="true">
                              <span className="switch-thumb" />
                            </span>
                          </span>
                          <span className="switch-copy">
                            <span className="switch-title">启用 Rerank</span>
                            <span className="switch-sub">使用已配置的重排模型</span>
                          </span>
                        </label>
                        <label
                          className="switch-field"
                          title="额外用不启用 rerank 的方式检索同一批用例，对比 MRR 差异"
                        >
                          <span className="switch">
                            <input
                              type="checkbox"
                              checked={runCompareRerank}
                              onChange={(event) => setRunCompareRerank(event.target.checked)}
                            />
                            <span className="switch-track" aria-hidden="true">
                              <span className="switch-thumb" />
                            </span>
                          </span>
                          <span className="switch-copy">
                            <span className="switch-title">对比 Rerank</span>
                            <span className="switch-sub">额外计算 MRR 增益</span>
                          </span>
                        </label>
                      </div>
                      <div className="run-actions">
                        {!cases.length ? (
                          <span className="faint" style={{ fontSize: 12 }}>
                            先添加至少一条用例
                          </span>
                        ) : null}
                        <button
                          type="submit"
                          className="btn primary"
                          disabled={!cases.length || startingRun}
                        >
                          {startingRun ? '创建中…' : '开始评测'}
                        </button>
                      </div>
                    </form>
                    <div className="divider" style={{ margin: '16px 0' }} />
                    <div className="run-list scroll-area eval-runs">
                      {!runs.length ? (
                        <p className="faint" style={{ fontSize: 12.5 }}>
                          还没有评测记录
                        </p>
                      ) : (
                        runs.map((run) => {
                          const metrics = run.metrics || {};
                          const score =
                            typeof metrics.hit_rate === 'number'
                              ? `Hit ${fmtPct(metrics.hit_rate)}`
                              : '';
                          return (
                            <button
                              type="button"
                              key={run.id}
                              className={`run-item ${selectedRun?.id === run.id ? 'active' : ''}`}
                              onClick={() => void openRun(run.id)}
                            >
                              <span className="run-main">
                                <span className="run-title">
                                  {fmtTime(run.created_at)} · {run.config?.mode ?? 'hybrid'} · Top{' '}
                                  {run.config?.top_k ?? 5}
                                </span>
                                <span className="run-sub">{run.case_count ?? 0} 条用例</span>
                              </span>
                              {score ? <span className="run-score">{score}</span> : null}
                              <StatusPill status={run.status} />
                            </button>
                          );
                        })
                      )}
                    </div>
                  </div>

                  <div id="run-detail">
                    <RunDetail run={selectedRun} />
                  </div>

                  <div className="card section">
                    <div className="section-head">
                      <h3>答案评测（LLM judge）</h3>
                      <span className="muted">
                        调用无状态回答生成与 LLM judge，评估正确率、忠实度、引用与拒答
                      </span>
                    </div>
                    <form className="inline-form run-form" onSubmit={startAnswerRun}>
                      <div className="run-controls">
                        <input
                          type="number"
                          min={1}
                          max={200}
                          value={answerLimit}
                          onChange={(event) => setAnswerLimit(event.target.value)}
                          placeholder="全部用例"
                          title="最大用例数（可选，留空表示全部）"
                          aria-label="最大用例数"
                          style={{ width: 120 }}
                        />
                        <Select
                          value={answerTopK}
                          onChange={setAnswerTopK}
                          options={[
                            { value: '3', label: 'Top 3' },
                            { value: '5', label: 'Top 5' },
                            { value: '10', label: 'Top 10' },
                          ]}
                          title="每次检索返回的结果数量"
                        />
                        <Select
                          value={answerMode}
                          onChange={(value) => setAnswerMode(value as RetrievalMode)}
                          options={[
                            { value: 'hybrid', label: '混合检索' },
                            { value: 'vector', label: '向量检索' },
                            { value: 'keyword', label: '关键词检索' },
                          ]}
                          title="检索模式"
                        />
                      </div>
                      <div className="run-actions">
                        {!config.answer ? (
                          <span className="faint" style={{ fontSize: 12 }}>
                            未配置 LLM
                          </span>
                        ) : !cases.length ? (
                          <span className="faint" style={{ fontSize: 12 }}>
                            先添加至少一条用例
                          </span>
                        ) : null}
                        <button
                          type="submit"
                          className="btn primary"
                          disabled={!config.answer || !cases.length || startingAnswerRun}
                        >
                          {startingAnswerRun ? '创建中…' : '运行答案评测'}
                        </button>
                      </div>
                    </form>
                    <div className="divider" style={{ margin: '16px 0' }} />
                    <div className="run-list scroll-area eval-runs">
                      {!answerRuns.length ? (
                        <p className="faint" style={{ fontSize: 12.5 }}>
                          还没有答案评测记录
                        </p>
                      ) : (
                        answerRuns.map((run) => {
                          const metrics = run.metrics || {};
                          const answerable = Number(metrics.answerable_cases ?? 0);
                          const score =
                            typeof metrics.answer_correctness === 'number' && answerable > 0
                              ? `正确率 ${fmtPct(metrics.answer_correctness)}`
                              : '';
                          return (
                            <button
                              type="button"
                              key={run.id}
                              className={`run-item ${selectedAnswerRun?.id === run.id ? 'active' : ''}`}
                              onClick={() => void openAnswerRun(run.id)}
                            >
                              <span className="run-main">
                                <span className="run-title">
                                  {fmtTime(run.created_at)} · {run.config?.mode ?? 'hybrid'} · Top{' '}
                                  {run.config?.top_k ?? 5}
                                  {run.config?.limit ? ` · 前 ${run.config.limit} 条` : ''}
                                </span>
                                <span className="run-sub">{run.case_count ?? 0} 条用例</span>
                              </span>
                              {score ? <span className="run-score">{score}</span> : null}
                              <StatusPill status={run.status} />
                            </button>
                          );
                        })
                      )}
                    </div>
                  </div>

                  <div id="answer-run-detail">
                    <AnswerRunDetail run={selectedAnswerRun} />
                  </div>
                </>
              ) : null}
            </>
          )}
        </section>
      </div>

      {projectModal ? (
        <ProjectFormModal
          onClose={() => setProjectModal(false)}
          onSaved={(saved) => {
            setKbs((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
            setKbId(saved.id);
          }}
        />
      ) : null}
      {datasetModal && kb ? (
        <DatasetFormModal
          kb={kb}
          onClose={() => setDatasetModal(false)}
          onSaved={(saved) => {
            setDatasets((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
            setDatasetId(saved.id);
            void refreshDatasets();
          }}
        />
      ) : null}
      {caseModal && dataset ? (
        <CaseFormModal
          dataset={dataset}
          onClose={() => setCaseModal(false)}
          onSaved={(created) => {
            setCases((current) => [...current, created]);
            void refreshDatasets();
          }}
        />
      ) : null}
      {dialog}
    </>
  );
}

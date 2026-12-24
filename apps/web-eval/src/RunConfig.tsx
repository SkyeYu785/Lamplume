import type { RetrievalMode } from '@shared/types';
import { Select } from '@shared/ui';

export default function RunConfig({
  topK,
  onTopK,
  mode,
  onMode,
  limit,
  onLimit,
  rerank,
  onRerank,
  compareRerank,
  onCompareRerank,
  rerankHint,
  compareRerankHint,
  compareRerankSub,
}: {
  topK: string;
  onTopK: (value: string) => void;
  mode: RetrievalMode;
  onMode: (value: RetrievalMode) => void;
  limit?: string;
  onLimit?: (value: string) => void;
  rerank?: boolean;
  onRerank?: (value: boolean) => void;
  compareRerank?: boolean;
  onCompareRerank?: (value: boolean) => void;
  rerankHint?: string;
  compareRerankHint?: string;
  compareRerankSub?: string;
}) {
  return (
    <div className="run-controls">
      {onLimit ? (
        <input
          type="number"
          min={1}
          max={200}
          value={limit ?? ''}
          onChange={(event) => onLimit(event.target.value)}
          placeholder="全部用例"
          title="最大用例数（可选，留空表示全部）"
          aria-label="最大用例数"
        />
      ) : null}
      <Select
        value={topK}
        onChange={onTopK}
        options={[
          { value: '3', label: 'Top 3' },
          { value: '5', label: 'Top 5' },
          { value: '10', label: 'Top 10' },
        ]}
        title="每次检索返回的结果数量"
      />
      <Select
        value={mode}
        onChange={(value) => onMode(value as RetrievalMode)}
        options={[
          { value: 'hybrid', label: '混合检索' },
          { value: 'vector', label: '向量检索' },
          { value: 'keyword', label: '关键词检索' },
        ]}
        title="检索模式"
      />
      {onRerank ? (
        <label className="switch-field" title={rerankHint ?? '本次评测是否使用 rerank'}>
          <span className="switch">
            <input
              type="checkbox"
              checked={Boolean(rerank)}
              onChange={(event) => onRerank(event.target.checked)}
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
      ) : null}
      {onCompareRerank ? (
        <label
          className="switch-field"
          title={
            compareRerankHint ??
            '额外用不启用 rerank 的方式检索同一批用例，对比 MRR 差异'
          }
        >
          <span className="switch">
            <input
              type="checkbox"
              checked={Boolean(compareRerank)}
              onChange={(event) => onCompareRerank(event.target.checked)}
            />
            <span className="switch-track" aria-hidden="true">
              <span className="switch-thumb" />
            </span>
          </span>
          <span className="switch-copy">
            <span className="switch-title">对比 Rerank</span>
            <span className="switch-sub">{compareRerankSub ?? '额外计算 MRR 增益'}</span>
          </span>
        </label>
      ) : null}
    </div>
  );
}

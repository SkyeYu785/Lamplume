import type { DocumentOut, DocumentQuality, Health } from './types';
import { Modal } from './ui';

/** Shown when the backend health payload is unavailable (older server). */
export const DEFAULT_ACCEPT =
  '.pdf,.docx,.xlsx,.pptx,.csv,.tsv,.tab,.md,.markdown,.mdx,.txt,.log,' +
  '.html,.htm,.xhtml,.eml,.epub,.rtf,.odt,.ods,.odp,.json,.jsonl,.ndjson,' +
  '.ipynb,.srt,.vtt,.png,.jpg,.jpeg,.webp,.bmp,.gif,.tif,.tiff';

const SHORT_NAMES: Record<string, string> = {
  pdf: 'PDF',
  docx: 'Word',
  xlsx: 'Excel',
  pptx: 'PPT',
  csv: 'CSV/TSV',
  html: 'HTML',
  eml: '邮件',
  text: 'TXT',
  markdown: 'Markdown',
  epub: 'EPUB',
  rtf: 'RTF',
  odt: 'ODT',
  ods: 'ODS',
  odp: 'ODP',
  json: 'JSON',
  jsonl: 'JSONL',
  ipynb: 'Notebook',
  srt: 'SRT',
  vtt: 'VTT',
  image: '图片(OCR)',
};

/** Build the file picker accept list from the backend's parser registry. */
export function acceptFromHealth(health: Health | null): string {
  const formats = health?.formats;
  if (!formats?.length) return DEFAULT_ACCEPT;
  const extensions = formats.flatMap((format) => format.extensions || []);
  return extensions.length ? extensions.join(',') : DEFAULT_ACCEPT;
}

/** Common formats shown in the dropzone hint, in display order. */
const COMMON_FORMATS = ['pdf', 'docx', 'xlsx', 'pptx', 'markdown', 'image'];
const COMMON_FORMAT_LIMIT = 6;

/** Compact "supported formats" line for the upload dropzone. */
export function formatHint(health: Health | null): string {
  const formats = health?.formats;
  if (!formats?.length) {
    return '支持 PDF / Word / Excel / PPT / Markdown 等';
  }
  const available = new Set(formats.map((format) => format.name));
  const labels = COMMON_FORMATS.filter((name) => available.has(name))
    .slice(0, COMMON_FORMAT_LIMIT)
    .map((name) => SHORT_NAMES[name] || name);
  if (!labels.length) {
    return `支持 ${formats.length} 种文档格式`;
  }
  const hasMore = formats.length > labels.length;
  return `支持 ${labels.join(' / ')}${hasMore ? ' 等' : ''}`;
}

/** One-line parse summary shown under the document name. */
export function qualitySummary(quality: DocumentQuality | undefined | null): string {
  if (!quality) return '';
  const bits: string[] = [];
  const parser = quality.format || quality.engine;
  if (parser) bits.push(String(parser));
  if (quality.pages) bits.push(`${quality.pages} 页`);
  if (quality.tables) {
    bits.push(
      quality.table_rows
        ? `${quality.tables} 表/${quality.table_rows} 行`
        : `${quality.tables} 表`,
    );
  }
  if (quality.ocr_pages) bits.push(`OCR ${quality.ocr_pages} 页`);
  if (quality.ocr_images) bits.push(`OCR ${quality.ocr_images} 张图`);
  if (quality.sheets) bits.push(`${quality.sheets} 个工作表`);
  if (quality.chapters) bits.push(`${quality.chapters} 章`);
  if (quality.chunks) bits.push(`${quality.chunks} 分块`);
  return bits.join(' · ');
}

/** Full parse diagnostics modal shared by the KB console and the eval console. */
export function ParseDetailsModal({
  doc,
  onClose,
}: {
  doc: DocumentOut;
  onClose: () => void;
}) {
  const quality = doc.quality || {};
  const rows: [string, string][] = [];
  const add = (label: string, value: string | number | null | undefined) => {
    if (value === null || value === undefined || value === '') return;
    rows.push([label, String(value)]);
  };

  add('解析器', quality.format || quality.engine);
  add('解析器版本', doc.parser_version);
  add('文档标题', quality.title);
  add('页数', quality.pages);
  const ocrParts: string[] = [];
  if (quality.ocr_pages) ocrParts.push(`${quality.ocr_pages} 页`);
  if (quality.ocr_images) ocrParts.push(`${quality.ocr_images} 张图片`);
  add(
    'OCR 识别',
    ocrParts.length
      ? `${ocrParts.join(' / ')}${quality.ocr_engine ? `（${quality.ocr_engine}）` : ''}`
      : '',
  );
  add(
    '表格',
    quality.tables
      ? `${quality.tables} 个${quality.table_rows ? ` / ${quality.table_rows} 行` : ''}`
      : '',
  );
  add('工作表', quality.sheets);
  add('章节', quality.chapters);
  add('空页', quality.empty_pages);
  add('异常字符', quality.bad_chars);
  add('剔除页眉页脚', quality.boilerplate_lines ? `${quality.boilerplate_lines} 行` : '');
  add('续表合并', quality.table_continuations);
  add('内容块', quality.blocks);
  add('提取字符', doc.char_count);
  add('分块', quality.chunks ?? doc.chunk_count);
  add('Tokens', quality.tokens);

  const warnings = Array.isArray(quality.warnings) ? [...quality.warnings] : [];
  if (doc.parser_outdated) {
    warnings.unshift('该文档由旧版解析器处理，建议重新解析以应用新的解析规则');
  }
  const empty = !rows.length && !warnings.length && !doc.error;

  return (
    <Modal title={`解析详情 · ${doc.name}`} onClose={onClose} width={620}>
      <dl className="parse-meta">
        <dt>文件类型</dt>
        <dd className="mono">{doc.ext || '未知'}</dd>
        {rows.map(([label, value]) => (
          <div key={label} style={{ display: 'contents' }}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {doc.error ? (
        <div className="parse-error">
          <strong>处理错误</strong>
          <div>{doc.error}</div>
        </div>
      ) : null}
      {warnings.length ? (
        <div className="parse-warnings">
          <strong>解析提示</strong>
          <ul>
            {warnings.map((warning, index) => (
              <li key={`${index}-${warning}`}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {empty ? (
        <p className="muted" style={{ marginTop: 12 }}>
          {doc.status === 'ready'
            ? '这份文档没有额外的解析元数据。'
            : '文档尚未解析完成。'}
        </p>
      ) : null}
    </Modal>
  );
}

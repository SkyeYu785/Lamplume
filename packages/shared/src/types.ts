export type Config = {
  version: string;
  web: { kb_console: boolean; eval_console: boolean };
  answer: boolean;
  embedding: { provider: string; model: string; configured: boolean };
  rerank: { provider: string; configured: boolean };
  llm: { configured: boolean; model: string };
  vector_store: string;
};

export type DocumentFormat = {
  name: string;
  extensions: string[];
  description: string;
};

export type OcrInfo = {
  available: boolean;
  engine: string;
  hint: string;
};

export type Health = {
  status: string;
  version: string;
  embedding: { provider: string; model: string };
  rerank: { provider: string; model: string; candidates: number };
  vector_store: {
    provider: string;
    collection?: string | null;
    location?: string;
    count?: number;
  };
  llm: { configured: boolean; model: string; base_url?: string };
  max_upload_mb: number;
  parser_version?: string;
  formats?: DocumentFormat[];
  ocr?: OcrInfo;
};

export type KnowledgeBase = {
  id: string;
  name: string;
  description: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_dim: number;
  embedding_sig: string;
  document_count: number;
  chunk_count: number;
  created_at: string;
  updated_at: string;
};

export type DocumentQuality = {
  engine?: string;
  format?: string;
  title?: string;
  pages?: number | null;
  tables?: number;
  table_rows?: number;
  empty_pages?: number;
  bad_chars?: number;
  ocr_pages?: number;
  ocr_images?: number;
  ocr_engine?: string;
  boilerplate_lines?: number;
  table_continuations?: number;
  sheets?: number | null;
  chapters?: number | null;
  blocks?: number;
  truncated?: boolean;
  warnings?: string[];
  chunks?: number;
  tokens?: number;
};

export type DocStatus =
  | 'pending'
  | 'processing'
  | 'indexed'
  | 'ready'
  | 'failed'
  | 'cancelled';

export type DocumentOut = {
  id: string;
  kb_id: string;
  name: string;
  ext: string;
  size: number;
  status: DocStatus;
  error: string | null;
  chunk_count: number;
  char_count: number;
  quality: DocumentQuality;
  eval_status: string;
  eval_error: string | null;
  parser_version?: string;
  parser_outdated?: boolean;
  progress?: number;
  stage?: string;
  source_id?: string;
  source_path?: string;
  created_at: string;
  updated_at: string;
};

export type DocumentFacets = {
  total: number;
  ready: number;
  busy: number;
  failed: number;
  cancelled: number;
  outdated: number;
  total_size: number;
  exts: string[];
};

export type DocumentPage = {
  total: number;
  page: number;
  page_size: number;
  items: DocumentOut[];
  facets: DocumentFacets;
};

export type DocumentStatusPatch = {
  id: string;
  status: DocStatus;
  error: string | null;
  chunk_count: number;
  progress: number;
  stage: string;
  parser_version: string;
  parser_outdated: boolean;
  updated_at: string;
};

export type DocumentStatusSnapshot = {
  items: DocumentStatusPatch[];
  facets: DocumentFacets;
};

export type ChunkItem = {
  id: string;
  doc_id: string;
  ordinal: number;
  text: string;
  page: number | null;
  tokens: number;
  level: string;
  excluded?: boolean;
  meta?: Record<string, unknown>;
  start_offset: number | null;
  end_offset: number | null;
};

export type ChunkPage = {
  total: number;
  items: ChunkItem[];
};

export type ChunkOption = {
  id: string;
  doc_id: string;
  doc_name: string;
  ordinal: number;
  text: string;
  page: number | null;
  tokens: number;
};

export type ChunkOptionPage = {
  total: number;
  items: ChunkOption[];
};

export type ChunkDetail = ChunkItem & {
  kb_id: string;
  doc_name: string;
  parent_id: string | null;
  context: string | null;
  meta: Record<string, unknown>;
};

export type FolderSource = {
  id: string;
  kb_id: string;
  path: string;
  name: string;
  enabled: boolean;
  document_count: number;
  last_scan_at: string | null;
  next_scan_at: string | null;
  created_at: string;
  updated_at: string;
};

export type FolderAutoSyncInfo = {
  enabled: boolean;
  interval_minutes: number;
};

export type DirectoryEntry = {
  name: string;
  path: string;
};

export type DirectoryListing = {
  path: string;
  parent: string | null;
  home: string;
  roots: DirectoryEntry[];
  directories: DirectoryEntry[];
  truncated: boolean;
};

export type FolderSyncResponse = {
  source: FolderSource;
  added: number;
  updated: number;
  removed: number;
  skipped: number;
  errors: string[];
  total?: number;
  cancelled?: boolean;
};

export type FolderSyncJobStatus = 'idle' | 'queued' | 'running' | 'done' | 'failed' | 'cancelled';

export type FolderSyncTrigger = '' | 'manual' | 'startup' | 'scheduled' | 'watch';

export type FolderSyncJob = {
  source_id: string;
  kb_id: string;
  status: FolderSyncJobStatus;
  trigger: FolderSyncTrigger;
  stage: string;
  progress: number;
  processed: number;
  total: number;
  processing_total: number;
  processing_done: number;
  added: number;
  updated: number;
  removed: number;
  skipped: number;
  errors: string[];
  error: string | null;
  cancel_requested: boolean;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
};

export type VectorRebuildJobStatus = 'idle' | 'queued' | 'running' | 'done' | 'failed';

export type VectorRebuildJob = {
  id: string;
  kb_id: string;
  status: VectorRebuildJobStatus;
  progress: number;
  total_count: number;
  done_count: number;
  failed_count: number;
  errors: string[];
  error: string | null;
  active: boolean;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
};

export type KnowledgeBaseImportResponse = {
  kb: KnowledgeBase;
  documents: number;
  conversations: number;
};

export type RetrievalMode = 'hybrid' | 'vector' | 'keyword';

export type RetrievalHit = {
  chunk_id: string;
  doc_id: string;
  doc_name: string;
  ordinal: number;
  text: string;
  page: number | null;
  context: string | null;
  parent_id: string | null;
  tokens: number;
  meta: Record<string, unknown>;
  score: number;
  relevance: number;
  scores: { vector: number; keyword: number; fused: number; exact?: number; rerank?: number };
  snippet?: string;
  highlights?: number[][];
};

export type SearchResponse = {
  query: string;
  mode: RetrievalMode;
  kb_id: string;
  total_chunks: number;
  latency_ms: number;
  hits: RetrievalHit[];
};

export type RetrieveResponse = {
  query: string;
  mode: RetrievalMode;
  kb_id: string;
  total_chunks: number;
  latency_ms: number;
  recalled: number;
  returned: number;
  dropped: number;
  rerank_applied: boolean;
  rerank_warning: string | null;
  filter_score: string;
  hits: RetrievalHit[];
};

export type Citation = {
  index: number;
  chunk_id: string;
  doc_id: string;
  doc_name: string;
  page: number | null;
  score: number;
  preview: string;
  meta?: Record<string, unknown>;
  start_time?: string | null;
  end_time?: string | null;
};

export type NearbySource = {
  index?: number;
  chunk_id: string;
  doc_id?: string;
  doc_name: string;
  page?: number | null;
  meta?: Record<string, unknown>;
  preview?: string;
};

export type MessageMeta = {
  query_used?: string;
  rewritten?: boolean;
  citations?: Citation[];
  sources?: NearbySource[];
  refused?: boolean;
  grounded?: boolean;
  retried?: boolean;
  model?: string | null;
  total_chunks?: number;
  retrieve_latency_ms?: number;
  llm_latency_ms?: number;
  latency_ms?: number;
};

export type Message = {
  id: string;
  conversation_id: string;
  seq: number;
  role: 'user' | 'assistant';
  content: string;
  meta: MessageMeta;
  created_at: string;
};

export type Conversation = {
  id: string;
  kb_id: string;
  title: string;
  message_count: number;
  created_at: string;
  updated_at: string;
};

export type ConversationDetail = Conversation & {
  messages: Message[];
};

export type SendMessageResponse = {
  conversation: Conversation;
  user_message: Message;
  assistant_message: Message;
};

export type Dataset = {
  id: string;
  kb_id: string;
  document_id: string | null;
  name: string;
  description: string;
  case_count: number;
  created_at: string;
  updated_at: string;
};

export type EvalCase = {
  id: string;
  dataset_id: string;
  question: string;
  reference_doc_ids: string[];
  reference_chunk_ids: string[];
  keywords: string[];
  expect_no_answer: boolean;
  expected_answer: string;
  created_at: string;
};

export type RunConfig = {
  top_k?: number;
  mode?: RetrievalMode;
  rerank?: boolean;
  compare_rerank?: boolean;
  eval_depth?: number;
  min_score?: number | null;
  relative_cutoff?: number | null;
};

export type EvalHit = {
  chunk_id: string;
  doc_id: string;
  doc_name: string;
  page: number | null;
  ordinal: number;
  tokens: number;
  score: number;
  relevant: boolean;
  preview: string;
};

export type EvalResult = {
  case_id: string;
  question: string;
  metrics: Record<string, number>;
  latency_ms: number;
  hits: EvalHit[];
};

export type EvalRunStatus = 'pending' | 'running' | 'done' | 'failed' | 'cancelled';

export type EvalRun = {
  id: string;
  dataset_id: string;
  kb_id: string;
  status: EvalRunStatus;
  config: RunConfig;
  metrics: Record<string, number>;
  tags: string[];
  note: string;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  case_count: number;
  total_count: number;
  done_count: number;
  progress: number;
  results: EvalResult[] | null;
};

export type AnswerRunConfig = {
  limit?: number | null;
  top_k?: number;
  mode?: RetrievalMode;
  rerank?: boolean;
  compare_rerank?: boolean;
};

export type AnswerRunResult = {
  case_id?: string;
  question: string;
  answer: string;
  expected: string;
  correct: number;
  faithful: number;
  cited: number;
  reason: string;
  citations: number[];
  latency_ms?: number;
  refused?: boolean;
  correct_no_rerank?: number;
  faithful_no_rerank?: number;
  cited_no_rerank?: number;
  refused_no_rerank?: boolean;
  reason_no_rerank?: string;
  latency_ms_no_rerank?: number;
};

export type AnswerRunRefusal = {
  case_id?: string;
  question: string;
  refused: boolean;
  refusal_correct: number;
  answer: string;
  latency_ms?: number;
  refused_no_rerank?: boolean;
  refusal_correct_no_rerank?: number;
  latency_ms_no_rerank?: number;
};

export type AnswerRun = {
  id: string;
  dataset_id: string;
  kb_id: string;
  status: EvalRunStatus;
  config: AnswerRunConfig;
  metrics: Record<string, number>;
  tags: string[];
  note: string;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  case_count: number;
  total_count: number;
  done_count: number;
  progress: number;
  results: AnswerRunResult[] | null;
  refusals: AnswerRunRefusal[] | null;
};

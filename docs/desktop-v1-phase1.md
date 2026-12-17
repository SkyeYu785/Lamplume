# 桌面应用 V1 · Phase 1 数据层与多轮会话

Phase 1 在 Phase 0 技术闭环之上补齐 V1 的后端契约：embedding 强制配置与维度探测、知识库 embedding 元数据、文档入库状态机、Chroma 启动补写与旧库清理、知识库向量重建，以及持久化多轮会话与查询改写。Phase 2/3 继续做评测与 Web 控制台的完整迁移。

## 1. Embedding 配置契约

- V1 只接受 OpenAI 兼容 `/embeddings`：
  - `LAMPLUME_EMBEDDING_PROVIDER=openai`（`auto` 也解析为 `openai`）。
  - 必须提供 `LAMPLUME_EMBEDDING_BASE_URL` 与 `LAMPLUME_EMBEDDING_MODEL`；`LAMPLUME_EMBEDDING_API_KEY` 可为空（兼容本地 Ollama/vLLM）。
  - 缺失配置时：
    - `python -m lamplume` 在启动前直接退出并提示未配置 embedding；
    - FastAPI lifespan 也会拒绝启动（`require_embedding_configured()`）；
    - `/health/ready` 返回 `503` 且 `checks.embedding=false`；
    - `/v1/config` 的 `embedding.configured=false`。
- `OpenAIEmbedder` 不再信任 `LAMPLUME_EMBEDDING_DIM`：
  - 第一次调用 `/embeddings` 时从响应矩阵自动探测真实维度并缓存；
  - `signature` 使用真实维度，例如 `openai:mock-embedding:512`；
  - 校验返回数量、向量有效性与批次维度一致性。
- `hash` provider 仍然保留，但必须显式设置 `LAMPLUME_EMBEDDING_PROVIDER=hash`，用于单元测试与离线开发；`sentence-transformers` 旧配置不再允许 V1 启动。

## 2. 知识库 embedding 元数据

`knowledge_bases` 新增字段（旧库启动时自动 `ALTER TABLE`）：

| 字段 | 说明 |
| --- | --- |
| `embedding_provider` | 例如 `openai` / `hash` |
| `embedding_model` | 模型名，例如 `mock-embedding` |
| `embedding_dim` | 实际向量维度 |
| `embedding_sig` | 完整签名 `provider:model:dim` |

- 首次入库时从实际 embedding 结果写入；之后入库/检索/重建都会校验签名，不一致时：
  - 入库失败并写入明确错误信息；
  - 检索返回 `409`；
  - 知识库向量重建返回 `409`。
- 旧数据库启动时 `backfill_kb_embedding_metadata()` 会从已有 `chunks.embedding_sig` 回填知识库元数据。
- `/v1/knowledge-bases` 响应新增上述四个字段，便于 Web 控制台展示。

## 3. 入库状态机与 Chroma 恢复

文档状态：`pending → processing → indexed → ready`，解析/分块/embedding 异常时为 `failed`。

- `processing` 阶段完成解析、分块、embedding。
- SQLite 事务写入分块、知识库元数据并将文档置为 `indexed`，此时文档**不会**被检索命中。
- 随后写入向量库：
  - 成功：文档置为 `ready`，再触发生成评测集；
  - 失败（例如 Chroma 写入报错）：文档保持 `indexed`，`error` 记录“向量索引写入失败：…”，不会显示 `ready`；重启或重建后重试。
- 启动时 `reconcile_vectors_on_startup()`：
  - 回填旧知识库 embedding 元数据；
  - Chroma 模式下补写 `indexed` 文档，以及 Chroma 向量数与 SQLite 子分块数不一致的 `ready` 文档；
  - 若旧库 SQLite 中仍有 `chunks.embedding` BLOB，优先直接迁移这些向量到 Chroma，然后清空 BLOB，满足“Chroma 模式下 SQLite 不留向量副本、Chroma 不存重复文本”；
  - 补写失败时把 `ready` 降级为 `indexed` 并记录错误，避免缺失向量的文档仍可被检索。
- 内存模式下行为不变：向量仍存 SQLite BLOB，`memory` provider 的检索缓存正常失效。

### 重建知识库向量

新增接口：

```
POST /v1/knowledge-bases/{kb_id}/rebuild-vectors   -> 202 {"status": "queued", "kb_id": ...}
POST /v1/knowledge-bases/{kb_id}/reindex-vectors  -> 隐藏别名
```

- 后台任务使用 SQLite 中子分块文本与当前 embedding 模型重新向量化：
  - Chroma 模式清空并重写该知识库的全部向量；
  - memory 模式重写 SQLite 中的 `chunks.embedding` 与 `chunks.dim/embedding_sig`；
  - 文档处理失败时置为 `indexed` 并记录错误。
- 若当前 embedding 签名与知识库元数据不一致，接口同步返回 `409`，不会破坏原向量。

## 4. 多轮会话与查询改写

新增 SQLite 表（旧库启动时自动创建）：

- `conversations`：`id / kb_id / title / created_at / updated_at`，`kb_id` 外键级联删除。
- `messages`：`id / conversation_id / seq / role / content / meta / created_at`，`UNIQUE(conversation_id, seq)` 保序，`conversation_id` 级联删除。

接口：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/v1/conversations?kb_id=...` | 会话列表（按更新时间倒序，含 `message_count`） |
| POST | `/v1/conversations` | 创建会话 `{kb_id, title?}` |
| GET | `/v1/conversations/{id}` | 会话详情（含按 `seq` 排序的消息） |
| PATCH | `/v1/conversations/{id}` | 修改标题 |
| DELETE | `/v1/conversations/{id}` | 删除会话及消息 |
| GET | `/v1/conversations/{id}/messages` | 消息列表 |
| POST | `/v1/conversations/{id}/messages` | 发送消息并返回本轮问答 |

`POST /v1/conversations/{id}/messages` 请求：`{content}`（兼容 `{query}`），可选 `top_k / mode / min_score / relative_cutoff`。响应包含 `conversation`、`user_message`、`assistant_message`。

多轮规则：

- 有历史消息时，先用当前 LLM 调用改写检索 query；历史只用于消解指代。
- 改写失败（网络/LLM 异常、空输出等）自动回退为原始问题。
- 检索只使用改写后的 `query_used` 查询知识库；回答 prompt 中历史标记为“仅用于理解指代，不作为回答证据”，证据只来自检索资料。
- 回答消息的 `meta` 记录：
  - `query_used`、`rewritten`
  - `citations`、`refused`、`grounded`、`retried`
  - `model`、`total_chunks`
  - `retrieve_latency_ms`、`llm_latency_ms`、`latency_ms`
- `POST /v1/answer` 保持无状态：不创建会话/消息，也不改写 query；响应新增 `query_used` 字段（等于原 query）。
- LLM 不可用时返回 `503`，本轮不写入任何消息，避免留下半轮历史。
- 暂不实现流式输出。

## 5. 测试与验证

Phase 1 新增 `tests/test_phase1.py`，覆盖：

- 未配置 embedding 时 CLI 退出、`/health/ready` 503、`/v1/config` 配置状态；`auto` 与旧 provider 行为。
- `OpenAIEmbedder` 自动探测维度与缓存。
- 知识库 embedding 元数据持久化、模型不一致时入库失败/检索 409/重建 409。
- Chroma 写入失败文档停在 `indexed`（且设置阶段确实为 `indexed`）、不被检索、启动补写后恢复 `ready`。
- 旧库 SQLite 向量 BLOB 迁移到 Chroma 并清空、KB 元数据回填、Chroma 缺失向量补写。
- 知识库向量重建接口（Chroma 与 memory 两种模式）。
- 会话 CRUD、级联删除、多轮问答持久化、历史只作上下文、查询改写与失败回退、`query_used` 落盘、`/v1/answer` 无状态、LLM 失败不落库。

验证结果（Windows x64，`.venv`）：

- `pytest`：**115 个测试全部通过**。
- 重新构建内置运行时（`scripts/build_runtime.py --force`，303.1 MiB）后，使用 `runtime/python.exe` + `scripts/mock_embedding_server.py` 重跑 Phase 0 smoke：`PHASE0_SMOKE_OK`（OpenAI 兼容 embedding 自动 512 维、SQLite 无向量 BLOB、Chroma 无文本副本、检索/重排正常）。
- 重新执行 `desktop/` 的 `npm run tauri:build`：打包成功，安装包 72.20 MiB，打包后的 `runtime/` 可正常导入 Phase 1 新增模块（`lamplume.services.conversation` / `ingestion`）。

## 6. 已知限制与后续 Phase

- Web 控制台的完整知识库管理、多轮问答界面与评测页面迁移已在 Phase 2 完成，见 [`desktop-v1-phase2.md`](desktop-v1-phase2.md)。
- 启动补写是同步执行的；若大量文档缺失 Chroma 向量，启动就绪时间会随补写量增加，后续可考虑后台任务与进度状态。
- `pending` / `processing` 文档在进程异常退出后的自动恢复尚未实现（当前只自动处理 `indexed` 与向量缺失的 `ready` 文档；用户可对失败/中断文档执行重解析）。
- 查询改写与回答共用同一份 LLM 配置；未配置 LLM 时会话接口返回 503（与 `/v1/answer` 一致）。
- API Key 已迁移到 Windows Credential Manager，见 [`desktop-v1-phase4.md`](desktop-v1-phase4.md)。
- 仅支持 Windows x64；LAN 默认关闭；无代码签名、鉴权、多租户；不做流式输出。

# 桌面应用 V1 · Phase 3 答案级评测（LLM judge）

Phase 3 将原先只能通过 `scripts/answer_eval.py` 运行的答案级评测接入后端任务与 Web 评测页面：保持检索评测与答案评测两条链路独立，答案评测继续使用无状态回答生成（不使用会话历史），评测结果持久化在独立的 `answer_eval_runs` 表。

## 1. 后端

### 数据表

新增 `answer_eval_runs`（随 `db.init_db()` 自动创建，删除评测集时通过外键级联删除）：

| 字段 | 说明 |
| --- | --- |
| `id` / `dataset_id` / `kb_id` | 运行与关联评测集、知识库 |
| `status` | `pending` → `running` → `done` / `failed` |
| `config` | `{limit, top_k, mode}` |
| `metrics` | 正确率、忠实度、引用率、拒答准确率、误拒数、延迟等 |
| `results` / `refusals` | 可答案用例的逐条结果 / 无答案用例的拒答结果 |
| `case_count` / `error` / `created_at` / `finished_at` | 进度与错误信息 |

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/v1/eval/datasets/{dataset_id}/answer-runs` | 发起答案级评测（`{limit?, top_k?, mode?}`，需配置 LLM，未配置返回 400） |
| GET | `/v1/eval/answer-runs?dataset_id=...` | 答案评测记录列表（不返回逐条结果） |
| GET | `/v1/eval/answer-runs/{run_id}` | 答案评测详情（含 `results` 与 `refusals`） |

### 服务行为

- `services/answer_eval.py` 的 `evaluate_dataset` 支持 `limit`、`top_k`、`mode`，并在逐条结果中记录 `latency_ms`、`refused`。
- 新增 `execute_answer_run(run_id)` 后台任务：
  - 状态先置为 `running`，调用 `evaluate_dataset` 生成报告；
  - 成功写入 `metrics / results / refusals / case_count`；
  - 空评测集、LLM 不可用等异常写入 `failed` 与 `error`，不会卡在 `running`。
- 答案评测使用 `answer_question` 的无状态路径，不创建 `conversations` / `messages`，也不会触发查询改写。

## 2. Web 评测页面

在评测页面新增「答案评测（LLM judge）」区块：

- 配置项：最大用例数（留空表示全部，范围 1–200）、Top-K、混合/向量/关键词模式。
- 列表展示历史答案评测记录、正确率摘要与运行状态；点击加载历史详情。
- 详情展示：
  - 指标卡片：答案正确率、忠实度、引用率、拒答准确率、可答案用例误拒数、P50/P95 延迟；
  - 忠实度不足时的提示；
  - 逐条答案结果（标准答案、模型回答、引用编号、评审理由、正确/忠实/引用标记、延迟）；
  - 无答案用例的拒答评估结果（拒答正确 / 未拒答）。
- 运行中的答案评测按 800ms 轮询刷新，未配置 LLM 时按钮禁用并提示。

## 3. Mock 服务

`scripts/mock_embedding_server.py` 的 chat mock 增加了两类确定性响应：

- 系统提示包含「RAG 答案评审员」时返回符合 `answer_eval.parse_judgement` 的 JSON 评审结果；
- 系统提示包含「检索查询改写助手」时从用户消息中提取「当前问题」原样返回，便于多轮问答验证。

其他请求仍返回 `mock answer: ...`，保持 Phase 0/1 smoke 行为兼容。

## 4. 测试与验证

- 新增 `tests/test_phase3.py`（5 个测试）覆盖：
  - 答案评测 API 全链路：异步创建、详情指标、逐条结果、无答案拒答结果、列表不含逐条结果；
  - 未配置 LLM 返回 400；
  - 空评测集记录为 failed；
  - LLM 不可用记录为 failed 并带错误信息；
  - `evaluate_dataset` 的 `limit/top_k/mode` 参数与逐字延迟字段；
  - 删除评测集级联删除答案评测记录。
- `pytest`：**120 个测试全部通过**（含既有 115 个）。
- `web/npm run build`：通过，JS 279.49 KB（gzip 84.08 KB）、CSS 26.12 KB（gzip 5.92 KB）。
- 真实服务（`.venv` + 更新后的 mock 服务 + 嵌入式 Chroma）+ Chrome Headless CDP 界面 smoke：**`PHASE3_UI_SMOKE_OK`**：
  - 评测页加载答案评测区块；
  - 点击「运行答案评测」后展示正确率/忠实度/引用率/拒答准确率指标卡片；
  - 逐条答案与无答案拒答结果展示、评审理由可从 DOM 查看；
  - 浏览器控制台无错误。
- 重新构建内置运行时（`scripts/build_runtime.py --force`，303.1 MiB）并执行 `desktop/` 的 `npm run tauri:build`：打包成功，安装包 72.22 MiB；使用打包后的运行时、`web/` 资源与 mock 服务验证：`POST /v1/eval/datasets/{id}/answer-runs` 完成并返回 `answer_correctness=1.0`，新 React 资源可正常加载（`PACKAGED_ANSWER_EVAL_OK`）。

## 5. 已知限制与后续

- 答案评测依赖 LLM 配置；未配置时评测入口禁用。
- 答案评测未包含重跑单条失败用例或导出报告按钮（可通过 API 列表与详情获取结果；CLI 仍支持 `--report` 导出）。
- API Key 已迁移到 Windows Credential Manager，见 [`desktop-v1-phase4.md`](desktop-v1-phase4.md)。
- 仅 Windows x64；不做代码签名、鉴权、多租户；暂不做流式问答。

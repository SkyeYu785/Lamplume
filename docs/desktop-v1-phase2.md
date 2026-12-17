# 桌面应用 V1 · Phase 2 React Web 控制台

Phase 2 将 Phase 0 的最小 React 占位页替换为完整的 Vite + React 控制台，覆盖知识库管理、多轮问答与检索评测，同时遵守“仅两个控制台开关、`/docs` 始终可用、评测与 `/v1/answer` 无状态”的 V1 约束。桌面端仍只负责配置与一键启动，控制台在系统浏览器中打开。

## 1. 控制台结构

- 入口仍为 `/`（知识库管理 + 多轮问答）与 `/eval`（评测），由服务端按 `LAMPLUME_ENABLE_KB_CONSOLE` / `LAMPLUME_ENABLE_EVAL_CONSOLE` 决定是否挂载 SPA；`/docs` 不受影响。
- 前端启动时读取 `/v1/config`：
  - 只展示并允许访问已开启的控制台；
  - 顶部展示当前 embedding 模型与 LLM 配置状态；
  - 页面被关闭时显示“页面不可用”。
- 样式复用原控制台的完整主题（含深色模式、滚动区域与自定义下拉），新增 `console.css` 补充页签与聊天布局；无外部 CDN、无额外运行时依赖。

## 2. 知识库管理 + 多轮问答

### 知识库与文档

- 知识库列表/新建/编辑名称与描述/删除；删除前确认并提示关联会话、评测集一并删除。
- 显示知识库 embedding 元数据（provider / model / 维度 / 签名）。
- “重建向量”按钮调用 `POST /v1/knowledge-bases/{id}/rebuild-vectors`。
- 文档管理：
  - 拖拽或点击上传多文件，保留后端拒绝原因提示；
  - 展示文档状态（含新增的 `indexed` 已索引待同步状态）、解析质量摘要、评测集生成状态与错误信息；
  - 自动轮询处理中/评测集生成中的文档；
  - 分块预览弹窗（分页、token 数、复制分块 ID）；
  - 单文档重解析、重新生成评测集（未配置 LLM 时禁用）、删除文档。
- “检索测试”页签直接调用 `POST /v1/retrieve`，展示召回/过滤统计、rerank 状态、父块上下文与各项分数。

### 多轮问答

- 问答页签调用 Phase 1 的持久化会话 API：
  - 会话列表、新建对话（首条消息发送时创建会话）、切换、重命名、删除；
  - 刷新页面后可从会话列表恢复历史消息；
  - 发送消息调用 `POST /v1/conversations/{id}/messages`，一轮返回并展示用户消息与助手消息；
  - 展示引用 `[n]`、拒答/已引用/未引用、二次抽取、`已改写 query` 标记及实际检索 query；
  - 未配置 LLM 时输入区禁用并提示；
  - 暂不做流式输出（符合 V1 范围）。
- 不再使用旧的 `/v1/answer` 无状态面板；`/v1/answer` 继续作为无状态 API 对外保留。

## 3. 评测页面

- 评测集列表/新建（绑定知识库）/删除；自动生成评测集显示“自动生成”标记。
- 用例列表与添加用例弹窗：
  - 问题、关键词、参考分块 ID、参考文档多选、标准答案、无答案用例；
  - 支持删除用例并刷新用例计数。
- 运行评测：
  - Top 3/5/10、混合/向量/关键词模式、启用 Rerank 开关、对比 Rerank（额外计算 MRR 增益）；
  - 运行后轮询 `GET /v1/eval/runs/{id}`，完成后展示指标卡片（Hit、Recall、MRR、nDCG、P95/P50 延迟、Recall@1/10、候选召回、Rerank 增益、拒答准确率及 95% CI）；
  - 文档级标注警告与失效分块提示；
  - 逐条结果可展开查看命中的分块、相关性与分数。
- 评测数据仍保存在既有评测表，不创建会话或消息，保持评测链路无状态于对话。

## 4. 服务端小调整

- `LAMPLUME_WEB_DIST` 未显式设置时，若仓库存在已构建的 `web/dist/index.html` 则优先使用 React 控制台，否则回退到 `lamplume/web` 旧版零构建 UI；桌面端仍通过 `--web-dist` 显式指向打包资源。
- 旧版 `lamplume/web/app.js` 仅补充了 `indexed` 状态标签，作为回退界面继续可用。

## 5. 验证结果

- `pytest`：**115 个测试全部通过**。
- `web/npm run build`：通过，产物 `index.html` + CSS 26.05 KB（gzip 5.91 KB）+ JS 271.04 KB（gzip 82.69 KB）。
- 真实服务（`.venv` + mock embedding/LLM + 嵌入式 Chroma）+ Chrome Headless CDP 界面 smoke：**`PHASE2_UI_SMOKE_OK`**：
  - 知识库与文档列表加载、分块预览弹窗打开/关闭；
  - 检索测试命中 E-201 参数；
  - 两轮多轮问答（含查询改写标记）、会话创建、刷新页面后恢复历史消息；
  - 评测集创建、添加关键词用例、运行评测并展示 Hit@5 / Recall@5 / MRR / nDCG 与逐条结果；
  - 浏览器控制台无错误。
- 重新构建内置运行时（`scripts/build_runtime.py --force`，303.1 MiB）并执行 `desktop/` 的 `npm run tauri:build`：打包成功，安装包 72.21 MiB；`target/release/web/index.html` 已指向新的 React 构建产物；用打包后的运行时与 `web/` 资源重跑 Phase 0 smoke：`PHASE0_SMOKE_OK`。

## 6. 已知限制与后续

- 答案级评测（LLM judge）已在 Phase 3 接入 Web 评测页面与 API，见 [`desktop-v1-phase3.md`](desktop-v1-phase3.md)。
- 未做流式问答（V1 明确暂不需要）。
- API Key 已迁移到 Windows Credential Manager，见 [`desktop-v1-phase4.md`](desktop-v1-phase4.md)。
- 仅 Windows x64；不做代码签名、鉴权、多租户。

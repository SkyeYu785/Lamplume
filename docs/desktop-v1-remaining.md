# 桌面应用 V1 · 剩余事项清单

截至 Phase 4，V1 的 Phase 0–4 已完成：桌面启动器与内置运行时、数据层与多轮会话、React Web 控制台、答案级评测、Windows 凭据库与 NSIS 安装包均已落地。本文汇总发布前还需处理的事项，以及按 V1 范围明确不做、留待后续版本的功能与技术债。

## 1. 发布前必须完成（Release Checklist）

### 1.1 代码签名与安装包信任
- 当前 NSIS 安装包和 `lamplume-desktop.exe` 未做 Authenticode 签名，首次运行会出现 SmartScreen 提示。
- 需要准备 Windows 代码签名证书（OV/EV 或 Azure Trusted Signing），对主程序与安装包签名并加时间戳。
- 如接入 Tauri updater，需同时验证签名与更新包元数据。

### 1.2 真实外部模型端到端验收
- Phase 0–4 的自动化 smoke 均使用 `scripts/mock_embedding_server.py` 与确定性语义的替身模型。
- 发布前至少使用一套真实 OpenAI 兼容服务完成桌面端全链路验收：
  - embedding：`/embeddings` 真实维度探测、入库、重建向量、模型不匹配 409；
  - rerank：真实 `/rerank` 生效与失败回退；
  - LLM：多轮问答、查询改写、答案级 LLM judge、拒答与引用；
  - Chroma 嵌入式持久化、重启后补写与检索；
  - API Key 在 Windows 凭据库、服务进程通过环境变量读取。
- 建议同时覆盖一次真实“停掉 embedding 服务”与“重启服务补写 Chroma”的故障演练。

### 1.3 干净 Windows x64 机器验收
- 在一台未安装 Python / Node / Rust 的干净 Windows x64 环境验证：
  - 静默/交互安装、开始菜单与卸载流程、安装后体积；
  - 无系统 Python 情况下启动内置服务、打开控制台与 `/docs`；
  - 关闭窗口/强杀启动器后 Python 进程树退出（Job Object）；
  - 卸载后配置与数据目录行为，以及升级安装（覆盖旧版本）时的数据保留；
  - 凭据库条目在卸载/重装后的保留与清理说明。

### 1.4 发布产物与元数据
- 确认发布版本号（当前 `0.1.0`）、安装包文件名、应用图标、许可证与 README 说明一致。
- 生成安装包 SHA-256、Release Notes，并上传 GitHub Release（如使用 CI/Release 流程）。
- 检查打包体积与裁剪依赖没有回归（当前内置运行时约 303 MiB、安装包约 72 MiB、安装后约 312 MiB）。

### 1.5 发布前安全检查
- 确认发布包与示例配置中无真实 API Key；`config.json` 不包含 `*_api_key`；日志中不打印密钥。
- 确认桌面端 CORS 仅允许本地控制台来源、服务默认只监听 `127.0.0.1`、LAN 默认关闭。
- 确认 Tauri `csp` 配置（当前为 `null`）是否需要收紧为显式 CSP。

## 2. 已知功能限制（V1 范围内按设计暂不做）

- 仅支持 Windows x64；不支持 macOS / Linux 桌面安装包。
- 不提供鉴权、多租户、RBAC、计费；只面向本地单用户。
- 不提供内置模型权重：embedding / rerank / LLM 均需外部 API，未配置 embedding 时服务拒绝启动。
- 多轮问答暂不做流式输出（SSE/WebSocket）。
- 不做 OCR；扫描件 PDF 仍按现有解析器行为处理。
- Web 控制台仅两个开关（知识库管理+问答、评测），`/docs` 始终可用；无更多权限页面。
- 离线 `hash` embedding 仅保留给测试/开发；桌面发布配置只接受 OpenAI 兼容 embedding。
- 答案评测依赖 LLM 与 judge 输出格式；无在线模型对比/多 judge 仲裁。

## 3. 稳定性与技术债（建议后续迭代）

### 3.1 启动与入库恢复
- 启动时 `reconcile_vectors_on_startup()` 是同步执行的，缺失大量 Chroma 向量的文档会拉长服务就绪时间；后续可改为后台任务并暴露同步进度/状态。
- 进程在 `pending` / `processing` 阶段异常退出后，文档不会自动续跑；当前只自动处理 `indexed` 和向量缺失的 `ready` 文档，可增加启动续跑或批量重试入口。
- Tauri `monitor` 在启动超时后只把状态标为 `failed`，不会主动终止子进程；可改为超时后自动 stop/reap 并记录退出原因。
- Chroma 中可能存在无主向量（历史删除失败等），目前检索会忽略但未主动清理；可增加孤儿向量清理/全库一致性校验工具。

### 3.2 脚本与旧实现清理
- `scripts/migrate_vectors.py` 仍按旧架构读取 SQLite 中的向量 BLOB，在 Phase 1 之后 Chroma 模式 BLOB 为 NULL，脚本基本失效；应改为调用新的 `reconcile_vectors_on_startup()` / 按知识库 `rebuild_kb_vectors()`，或明确标记废弃并从 README 移除。
- 旧版零构建 UI (`lamplume/web/`) 仍作为未构建 `web/dist` 时的回退；可在后续版本移除，统一只维护 React 控制台。
- `docs/desktop-v1-phase0.md` 中部分“留给后续 Phase”的条目已在 Phase 1–4 完成，可在发布前整理为历史记录并加状态说明。

### 3.3 自动化测试与 CI
- 当前 `.github/workflows/ci.yml` 只跑 Python 3.10/3.12 的 `pytest`，未覆盖：
  - `web/` 的 `npm run build` 与 TypeScript 检查；
  - `desktop/` 的 `cargo test` / `cargo check` / `npm run build`；
  - Windows 专用测试（Job Object、Windows Credential Manager、NSIS 打包）；
  - 前端组件测试与浏览器端到端测试（本轮 Phase 2–4 的 CDP/WebView smoke 为本地手工验证，未提交为 CI 脚本）。
- 建议增加 Windows runner 的 PR/Release 工作流，至少覆盖 `build_runtime.py`、`npm run tauri:build`、Rust 单元测试与关键桌面 smoke（可用 mock 模型服务）。
- 可将 `scripts/phase0_smoke.py` 升级为跨阶段统一 smoke，或补充 `phase1`/`phase3`/`phase4` 对应脚本。

### 3.4 答案评测与 Web 控制台体验
- 答案评测目前不支持单条失败用例重跑、从页面导出 JSON 报告、按模型/模式批量对比历史；CLI `scripts/answer_eval.py --report` 仍可导出。
- 答案评测与检索评测共用同一套评测集与用例，但页面暂无“一键同时跑检索+答案评测”的编排。
- 多轮会话加载全部历史消息，长会话可考虑分页/搜索；会话标题目前由首条消息截断生成，可加自动摘要标题。
- 评测运行结果长列表可考虑筛选（只看失败/低分用例）、排序与复制引用。
- 桌面配置页暂无“测试全部 Provider”“保存后自动重启”“配置备份/恢复”按钮。

### 3.5 桌面与数据运维
- 数据目录（`lamplume.db`、`uploads/`、`chroma/`）仍需用户手动备份，无内置导出/导入/恢复 UI；可在后续版本提供“打开数据目录”“备份为 zip”等能力。
- 服务日志只保存在内存（最多 800 行），无日志文件导出；发布排障可增加“导出日志”按钮。
- 桌面端暂无自动更新/版本检查；需要手动分发新安装包。
- API Key 会短暂出现在配置页密码输入框与前端/后端内存中（本地可信进程内），未来如需更强隔离可考虑只在 Rust 端保存、前端仅显示“已配置”占位。
- 桌面端仅支持单实例运行/固定数据目录默认值，可补充多数据目录切换的 UX 校验。

## 4. 当前验收基线（完成项自查）

- Python 测试：`pytest` 120 个全部通过。
- Rust 单元测试：`cargo test --manifest-path desktop/src-tauri/Cargo.toml --lib` 3 个全部通过。
- 前端构建：`cd web && npm run build` 通过。
- 桌面构建：`cd desktop && npm run tauri:build` 通过（NSIS 安装包约 72.21 MiB，安装后约 312.1 MiB）。
- 阶段 smoke：Phase 0 `PHASE0_SMOKE_OK`、Phase 2 `PHASE2_UI_SMOKE_OK`、Phase 3 `PHASE3_UI_SMOKE_OK`、Phase 4 `PHASE4_CREDENTIAL_UI_OK`、打包运行时 `PACKAGED_ANSWER_EVAL_OK`。
- 详细过程见 `docs/desktop-v1-phase0.md` ~ `docs/desktop-v1-phase4.md`。

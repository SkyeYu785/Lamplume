# 桌面应用 V1 · Phase 0 技术闭环验证

> 后续 Phase 1 已补齐 embedding 强制配置、知识库元数据、入库状态机、Chroma 启动补写、旧库清理、向量重建与多轮会话/查询改写，见 [`desktop-v1-phase1.md`](desktop-v1-phase1.md)；本文保留 Phase 0 当时的验证记录。

Phase 0 的目标是验证 Windows x64 桌面版的技术路线可行：**Tauri v2 启动器 + 内置 Python 运行时 + SQLite/嵌入式 Chroma + 本地 HTTP 服务 + 条件挂载的 React Web 控制台**。Phase 0 不包含完整的多轮问答、评测页面迁移和系统凭据库（属于后续 Phase）。

## 结论

技术闭环已验证通过：

- 安装包内置 Python 3.12（python-build-standalone）及全部运行依赖，目标机器无需安装 Python/pip。
- Tauri 配置页可以启动/停止/重启内置服务，自动选择空闲 `127.0.0.1` 端口，并实时显示日志与状态。
- 服务就绪后可通过 `/v1/config` 获取公开能力信息；两个 Web 开关控制 SPA 是否挂载，`/docs` 始终可用。
- 桌面模式强制使用嵌入式 Chroma（`PersistentClient`），SQLite 的 `chunks.embedding` 为 `NULL`，Chroma 不保存重复的分块文本。
- 进程清理使用 Windows Job Object（`KILL_ON_JOB_CLOSE`）：点击“停止”或启动器进程被强杀时，Python 子进程均会退出。
- 使用确定性 mock 模型服务（`scripts/mock_embedding_server.py`）跑通上传 → 入库 → 检索 → 连通性测试全链路。

## 组成

| 路径 | 说明 |
| --- | --- |
| `desktop/` | Tauri v2 桌面配置页（React + Vite），仅包含配置、启停、状态、日志、API 地址/文档入口 |
| `desktop/src-tauri/` | Rust 启动器：配置持久化、资源定位、端口选择、子进程与 Job Object 管理、服务探测 |
| `web/` | 最小 React Web 控制台产物（Phase 0 用于验证挂载与开关，完整页面在 Phase 3 迁移） |
| `runtime/` | 由 `scripts/build_runtime.py` 生成的内置 Python 运行时（不入库） |
| `lamplume/main.py` | 新增 `/health/live`、`/health/ready`、`/v1/config`，按开关条件挂载 SPA |
| `lamplume/api/system.py` | `/v1/system/test-embedding`、`/test-rerank`、`/test-llm`、`/providers` |
| `scripts/build_runtime.py` | 构建并裁剪内置 Python 运行时 |
| `scripts/mock_embedding_server.py` | Phase 0 的确定性 embedding / rerank / chat mock 服务（默认 `127.0.0.1:18081`） |
| `scripts/phase0_smoke.py` | 针对真实运行服务的端到端 smoke 检查，成功后输出 `PHASE0_SMOKE_OK` |

## 构建与运行

前置：Windows x64、Node.js/npm、Rust（MSVC 工具链）、`uv`，以及仓库根目录的 `.venv`（仅用于构建和验证脚本）。

```powershell
# 1. 构建 Web 控制台
cd web
npm install
npm run build

# 2. 构建内置 Python 运行时（约 303 MiB，生成 runtime/）
cd ..
.venv\Scripts\python.exe scripts\build_runtime.py --force

# 3. 构建 Tauri 桌面应用与 NSIS 安装包
cd desktop
npm install
npm run tauri:build
# 产物：desktop\src-tauri\target\release\bundle\nsis\Lamplume_0.1.0_x64-setup.exe
```

开发时可在 `desktop/` 下执行 `npm run tauri:dev`。打包资源映射为 `runtime/ -> runtime/`、`web/dist/ -> web/`，启动器会优先从可执行文件所在目录/资源目录解析，并回退到仓库目录以方便开发。

### Phase 0 手动验证

1. 启动 mock 服务：`runtime\python.exe -B scripts\mock_embedding_server.py --port 18081`
2. 启动桌面应用，确认默认配置指向 `http://127.0.0.1:18081/v1`（mock 模型）。
3. 点击“启动服务”，状态变为“运行中”后，依次测试 Embedding / Rerank / LLM 连通性。
4. 点击“打开控制台”“API 文档”，分别访问 `/` 与 `/docs`。
5. 关闭两个 Web 开关并重启服务后，`/` 与 `/eval` 返回 404，`/docs` 仍返回 200。

自动化 smoke（服务已启动时执行）：

```powershell
.venv\Scripts\python.exe scripts\phase0_smoke.py --base-url http://127.0.0.1:<port> --data-dir <data-dir>
```

## 实测结果

测试环境：Windows x64，Node v24.15 / npm 11.12，Rust/Cargo 1.100（MSVC），uv 0.13.12。

| 项目 | 结果 |
| --- | --- |
| Python 单元测试（`.venv`） | 104 个测试全部通过 |
| Web 控制台构建 | 通过（JS 约 223 KB / gzip 70 KB） |
| 内置运行时体积 | 303.0 MiB（裁剪前约 398 MiB） |
| 安装后体积 | 312.0 MiB |
| NSIS 安装包体积 | 72.19 MiB |
| 独立启动就绪（裁剪后 runtime，mock） | 约 2.7 s |
| 桌面端点击启动到“运行中” | 约 4.7–5.7 s（含 Tauri 调起 Python 与健康轮询） |
| Python 服务常驻工作集 | 约 105 MiB（完成一次 smoke 入库/检索后） |
| Tauri 启动器工作集 | 约 27 MiB（不含 WebView2） |
| `/v1/retrieve` | `rerank_applied=True`，命中 E-201 参数 |
| SQLite `chunks`（Chroma 模式） | `embedding IS NULL`，`dim=512`，`embedding_sig=openai:mock-embedding:512` |
| Chroma collection | 向量与 metadata 正常，`documents` 全为 `None` |
| 连通性测试 | embedding 512 维、rerank 分数、LLM 回复均返回成功 |
| Web 开关 | 双开 `/`、`/eval`、`/docs` 均 200；双关 `/`、`/eval` 404、`/docs` 200 |
| Job Object 清理 | “停止”按钮使后端不可达；强杀启动器后 Python 子进程自动终止 |
| 安装包安装/启动验证 | 静默安装到临时目录后完整跑通 UI smoke 与 Job Object 崩溃清理 |

## 依赖裁剪

Chroma 的默认依赖中包含许多嵌入式 `PersistentClient` 路径不会使用的包。`scripts/build_runtime.py` 在安装后移除以下 `site-packages` 内容并删除对应 `dist-info`：

- `onnxruntime`（约 48 MiB）：仅用于 Chroma 默认 ONNX embedding function，本项目 embedding 全部走外部 API。
- `kubernetes`（约 70 MiB）：仅用于 Chroma 分布式 server 模式的服务发现。
- `tokenizers`、`huggingface_hub`、`hf_xet`（合计约 17 MiB）：仅用于 HuggingFace embedding function。
- `pip`、`setuptools`，以及 headless 服务不使用的 `tcl`/`tkinter` 等标准库组件。

裁剪后的运行时已通过 `import chromadb`、`PersistentClient` 读写、`lamplume` 全链路 smoke 以及安装包实测。后续如需支持本地 embedding 模型，需要恢复相应依赖。

## 已知限制（留给后续 Phase）

- **入库状态机**：`lamplume/services/ingestion.py` 仍沿用旧逻辑，在 Chroma upsert 之前就可能将文档置为 `ready`；Phase 1 改为 `pending → processing → indexed → ready / failed`，Chroma 写入失败时文档不得显示 `ready`。
- **启动时向量补写**：SQLite 与 Chroma 不一致时启动补写/重建尚未实现。
- **embedding 维度自动探测与持久化**：仍依赖配置中的维度或签名；Phase 1 补齐。
- **embedding 未配置禁止启动**：桌面配置页已校验并强制 `openai` provider，后端 Phase 0 仍保留测试用的 `hash` 回退。
- **旧库清理**：旧数据中 SQLite 的 `chunks.embedding` BLOB 尚未迁移/清理。
- **会话与多轮问答**：`conversations` / `messages` 表、`/v1/conversations/*`、查询改写均属于 Phase 1+。
- **评测页面与完整知识库页面**：当前仅最小占位，Phase 3 迁移到 React。
- **API Key 存储**：Phase 0 暂存于本地 JSON 配置；Phase 4 换 Windows 凭据库。
- **启动超时处理**：monitor 超时后只更新状态为 failed，不会自动终止子进程；在手动停止/关闭应用时仍会由 Job Object 清理。
- 仅支持 Windows x64；LAN 默认关闭；无代码签名、鉴权、多租户。

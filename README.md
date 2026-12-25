# 灯翎 Lamplume

灯翎（Lamplume）是一个最小可用的**自托管 RAG 检索后端**：上传文档 → 解析分块 → 混合检索 → 检索评测。自带 Web UI，单进程、零外部依赖即可跑起来。

> 检索链路不依赖任何 LLM，既能被 Dify / LangChain / 自研 Agent 直接当检索层用，也能独立做召回质量评测。配置 LLM 后，额外提供可选问答，并在文档入库时自动生成评测集。

```
文档入库  PDF / DOCX / XLSX / PPTX / CSV / Markdown / TXT / HTML / EML
          EPUB / RTF / ODT·ODS·ODP / JSON·JSONL / Jupyter Notebook / SRT·VTT / 图片 OCR
分块      结构感知，parent（小节/整表）+ child（检索单元），token 口径计量
检索      向量（dense）+ BM25（sparse），RRF 融合，命中 child、返回 parent 上下文
评测      Hit@k / Recall@k / MRR / nDCG@k，逐条可追溯到检索结果
```

## 特性

- **零外部服务**：SQLite 存元数据与向量，进程内暴力检索；不需要 Milvus / ES / Redis
- **中文友好**：BM25 使用汉字 uni/bi-gram，无需 jieba；混合检索对中文短查询更稳
- **父子块检索**：小块建索引保证精度，命中后回填父块保证上下文完整
- **表格行展开**：PDF / DOCX / XLSX / CSV / Markdown / HTML / EPUB / ODT·ODS / JSON 的表格按 `列名: 值` 渲染，表头随每个分块重复
- **重排 + 过滤**：可选 cross-encoder 重排（HTTP / 本地），再按相对分、父块去重和每文档上限收敛结果
- **可插拔向量存储**：默认 SQLite + 进程内矩阵；可选 Chroma，按文档增量 upsert/delete
- **可选 LLM 问答**：`POST /v1/answer` 检索后生成带引用的回答，资料不足时拒答；LLM 未配置时该接口返回 503，不影响检索
- **自动评测集**：配置 LLM 后，每篇文档解析完成即自动生成一个专属评测集：逐分块提取简洁问答，参考分块固定为当前分块，重解析时自动重建
- **解析质量报告**：每份文档记录解析引擎、页数、表格数、空页、OCR 页数/图片数、无法识别字符，UI 可展开「解析详情」查看
- **内容嗅探 + 可插拔解析器**：上传先按文件内容识别真实格式（改后缀也能正确解析），注册一个 `ParserSpec` 即可支持新格式，上传校验与前端支持列表自动更新
- **个人知识库常备格式**：电子书 EPUB、RTF、LibreOffice ODT/ODS/ODP、JSON/JSONL、Jupyter Notebook、SRT/VTT 字幕与转写；图片、扫描件 PDF 与图文混合 PDF 中的嵌入截图/图片可选 OCR
- **现代结构化解析**：HTML 去除导航/脚本/页脚并保留标题层级与合并单元格表格；Markdown 支持 front matter、标题、代码块与管道表格；DOCX 识别大纲级别与超链接；XLSX 展开合并单元格并跳过隐藏工作表；PPTX 按版面位置还原阅读顺序、推断标题并读取组合形状与图表数据
- **个人知识库管理闭环**：上传内容哈希去重、文件夹增量同步（新增/更新/移除，应用启动自动扫描）、网页 URL 导入、知识库 zip 导出与导入（含文档与会话）、解析器版本标记与旧文档一键重解析
- **分块可纠错**：分块预览支持在线编辑、停用/启用（停用后不参与检索），修改后自动重新向量化
- **问答引用直达**：正文 `[1]` 引用可直接点击定位到原文分块；流式回答阶段即按 Markdown 渲染；文档处理进度、失败恢复与 embedding 自动重试退避
- **统一文档模型**：解析结果同时提供扁平 sections 和带类型的 blocks（heading/paragraph/table，含 page/level/bbox）
- **去页眉页脚/水印**：跨页重复的短行和页码自动剔除，减少检索噪声
- **可插拔 embedding**：V1 默认只支持任意 OpenAI 兼容 `/embeddings` 接口（OpenAI、DashScope、DeepSeek、Ollama、vLLM），自动探测真实维度；内置离线 hash 向量仅保留给测试/离线开发
- **可评测**：每篇文档自动生成评测集，也可手工补充用例；改 chunk 策略 / 换模型后能立刻看到指标变化
- **两个独立前端与独立入口**：知识库管理与问答（`apps/web-kb`，挂载在 `/`）与评测中心（`apps/web-eval`，挂载在 `/eval/`）各自独立访问、互不跳转；桌面端“服务地址”卡片分别提供两个打开入口。均为 Vite + React 项目，共享 `packages/shared`，桌面安装包内置构建产物

## 架构

```
                    ┌──────────────────────────────────────────┐
   Web UI (/)  ───► │                                          │
                    │   FastAPI  /v1/*                         │
   HTTP 客户端 ───► │                                          │
                    └───────┬──────────────────────┬───────────┘
                            │                      │
                    ┌───────▼────────┐     ┌───────▼────────┐
                    │  ingestion     │     │  retrieval     │
                    │  parse → chunk │     │  vector + BM25 │
                    │  → embed       │     │  → RRF 融合     │
                    └───────┬────────┘     └───────┬────────┘
                            │                      │
                    ┌───────▼──────────────────────▼────────┐
                    │  SQLite：documents / chunks / 元数据   │
                    │  Chroma：child 向量（HNSW）            │
                    └───────────────────────────────────────┘
```

## 快速开始

```bash
# 1. 环境（Python 3.10+）
conda create -n lamplume python=3.12 -y
conda activate lamplume
pip install -e "./apps/backend[dev]"

# 2. 配置 embedding（V1 仅支持 OpenAI 兼容 /embeddings，未配置时服务拒绝启动）
export LAMPLUME_EMBEDDING_PROVIDER=openai
export LAMPLUME_EMBEDDING_BASE_URL=http://localhost:11434/v1
export LAMPLUME_EMBEDDING_MODEL=bge-m3
# 离线开发/测试可改用：export LAMPLUME_EMBEDDING_PROVIDER=hash

# 3. 启动
python -m lamplume
# → http://127.0.0.1:8000        Web UI
# → http://127.0.0.1:8000/docs    OpenAPI 文档

# 4.（可选）灌入演示数据：3 篇设备资料 + 1 个评测集
python apps/backend/scripts/seed_demo.py
```

macOS / Linux 不使用 conda 时，可用仓库内虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e "./apps/backend[dev]"
# 按需导出上面的 LAMPLUME_EMBEDDING_* 环境变量后启动
python -m lamplume
```

知识库页面、评测中心与桌面配置页本地开发（根目录 pnpm workspace）：

```bash
pnpm install
pnpm build          # 构建产物到 apps/web-kb/dist 与 apps/web-eval/dist，由后端挂载
# 或分别启动 Vite 开发服务器（默认代理 /v1 到 127.0.0.1:17800）
pnpm dev:kb         # http://localhost:5173
pnpm dev:eval       # http://localhost:5174/eval/
pnpm dev:desktop    # http://localhost:5175（Tauri 配置页）
```

### Windows 本地开发（桌面端 + 后端）

前置：Windows x64、Node.js 与 pnpm、Rust（MSVC 工具链 + WebView2）、`uv`（构建内置运行时需要）。Python 请使用 **3.12**（CI 覆盖 3.10/3.12，内置运行时固定 3.12），不要直接使用 conda `base` 中的 3.14 等较新版本。

```powershell
# 1. 安装 Node 依赖（只有 JS/TS 包，不含 Python 包和 Rust crate）
pnpm install

# 2. 在仓库根目录手动创建 Python 3.12 虚拟环境并安装后端依赖
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e "./apps/backend[dev]"

# 未安装 uv 时，也可用 conda 创建专用环境（启动桌面端前需激活，或设置 LAMPLUME_PYTHON）：
# conda create -n lamplume python=3.12 -y
# conda activate lamplume
# pip install -e "./apps/backend[dev]"

# 3. 构建两个 Web 页面产物（桌面端启动服务时会检查 apps/web-kb/dist 与 apps/web-eval/dist）
pnpm build

# 4. 启动桌面端开发（Vite 5175 + Cargo 编译 Rust，首次会下载 Cargo.lock 中的 crate）
pnpm tauri:dev
```

启动后在桌面配置页填写 embedding Base URL 与模型，再点击“启动服务”。`pnpm tauri:dev` 只启动 Vite 开发服务器并编译 Rust，**不会**自动启动 Python 后端，也不会构建或使用 `apps/desktop/runtime/`。

debug 构建查找 Python 解释器的顺序：`LAMPLUME_PYTHON` 指定的路径 → 仓库根目录 `.venv\Scripts\python.exe` → PATH 中的 `python.exe`。`.venv` 必须创建在仓库根目录（不是 `apps/backend`）。

只开发或测试后端时可跳过 Node 与 Rust：

```powershell
.venv\Scripts\python.exe -m lamplume
cd apps/backend
..\..\.venv\Scripts\python.exe -m pytest
```

## 桌面应用（Phase 0–4）

桌面版使用 Tauri v2 作为启动器，内置 Python 运行时与嵌入式 Chroma，安装后无需单独安装 Python。桌面配置页负责模型 API 配置、服务启停与状态/日志；服务就绪后，“服务地址”卡片分别提供“知识库管理与问答”和“评测中心”两个独立入口。服务运行中关闭窗口时可选择“最小化到托盘”让服务继续在后台运行；单击托盘图标可重新显示主窗口，右键菜单可显示主窗口或停止服务并退出。API Key 保存在系统凭据库（Windows 凭据管理器 / macOS 钥匙串），不写入 `config.json`。

```bash
# 首次构建前端与内置 Python 运行时（具体见文档）
pnpm install && pnpm build
.venv/bin/python apps/backend/scripts/build_runtime.py              # macOS / Linux（增量）
# .venv\Scripts\python.exe apps\backend\scripts\build_runtime.py    # Windows（增量）
pnpm tauri:dev                                                      # 本地开发
pnpm tauri:build                                                    # 打包（自动构建前端并增量更新 runtime）
```

`build_runtime.py` 默认增量执行：复用已有 `runtime/` 中的 Python 解释器；`pyproject.toml` 未变化时只重新安装本地 `lamplume` 包（不重装第三方依赖），依赖变化时才全量重装依赖。需要彻底重建运行时（例如切换 Python 版本或运行时损坏）时再加 `--force`。

本地开发（debug 构建）只使用仓库根目录 `.venv` 中的 Python（Windows：`.venv\Scripts\python.exe`，macOS / Linux：`.venv/bin/python3`）与 PATH 中的 `python` / `python3`，不会使用 `runtime/`；也可通过 `LAMPLUME_PYTHON=/path/to/python` 指定解释器。桌面启动器使用嵌入式 Chroma，开发环境安装 `pip install -e "./apps/backend[dev]"` 即可。

## Embedding 配置

V1 默认 `openai`：通过任意 OpenAI 兼容 `/embeddings` 接口获取向量，Base URL 或模型名缺失时服务拒绝启动；真实向量维度由首次响应自动探测并写入知识库元数据。

| Provider | 说明 | 适合 |
| --- | --- | --- |
| `openai` | 任意 OpenAI 兼容 `/embeddings`（OpenAI、DashScope、DeepSeek、Ollama、vLLM） | V1 生产 / 桌面默认 |
| `hash` | 内置、零依赖、512 维特征哈希（需显式设置） | 单元测试 / 离线开发 |
| `sentence-transformers` | 旧版本地模型集成，V1 桌面不再接受该配置 | 历史兼容代码 |

```bash
# 复用已有的 OpenAI 兼容模型服务
export LAMPLUME_EMBEDDING_PROVIDER=openai
export LAMPLUME_EMBEDDING_BASE_URL=http://localhost:11434/v1
export LAMPLUME_EMBEDDING_MODEL=bge-m3
export LAMPLUME_EMBEDDING_API_KEY=        # 本地服务通常留空

python -m lamplume
```

> ⚠️ 同一个知识库必须始终使用同一个 embedding 模型。模型不一致时检索/入库会明确报错（而不是静默返回错误结果）；知识库可通过 `POST /v1/knowledge-bases/{id}/rebuild-vectors` 在当前模型一致的前提下重建向量索引。

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/v1/health` | 健康检查与当前 embedding 配置 |
| GET | `/health/live` / `/health/ready` | 存活 / 就绪检查（桌面启动器使用） |
| GET | `/v1/config` | 两个页面的能力与公开配置（不含密钥） |
| GET/POST | `/v1/knowledge-bases` | 知识库列表 / 创建 |
| GET/PATCH/DELETE | `/v1/knowledge-bases/{id}` | 知识库详情（含 embedding 元数据）/ 修改 / 删除 |
| POST | `/v1/knowledge-bases/{id}/rebuild-vectors` | 用当前 embedding 模型重建该知识库全部向量 |
| GET/POST | `/v1/knowledge-bases/{id}/documents` | 文档列表 / 上传（multipart，字段名 `files`） |
| GET/DELETE | `/v1/documents/{id}` | 文档详情 / 删除 |
| POST | `/v1/documents/{id}/reindex` | 重新解析与向量化（同时重建该文档的自动评测集） |
| POST | `/v1/documents/{id}/eval-dataset` | 重新生成该文档的自动评测集（需配置 LLM） |
| GET | `/v1/documents/{id}/chunks` | 分块预览与搜索（`offset` / `limit` / `q`） |
| POST | `/v1/retrieve` | 检索：`{kb_id, query, top_k, mode, include_context, min_score, relative_cutoff, max_per_doc, dedupe_parent}` |
| POST | `/v1/answer` | 无状态检索 + LLM 生成：`{kb_id, query, top_k, mode}`，返回答案、引用、是否拒答 |
| GET/POST | `/v1/conversations` | 会话列表（可按 `kb_id` 过滤）/ 创建（`{kb_id, title?}`） |
| GET/PATCH/DELETE | `/v1/conversations/{id}` | 会话详情（含消息）/ 重命名 / 删除 |
| GET/POST | `/v1/conversations/{id}/messages` | 消息列表 / 发送消息（`{content}` 或 `{query}`），有历史时自动查询改写并持久化问答 |
| GET | `/v1/system/providers` | 当前模型配置摘要（不含密钥） |
| POST | `/v1/system/test-embedding` / `test-rerank` / `test-llm` | 桌面连通性测试 |
| GET/POST | `/v1/eval/datasets` | 评测集列表 / 创建 |
| GET/POST | `/v1/eval/datasets/{id}/cases` | 用例列表 / 添加 |
| POST | `/v1/eval/datasets/{id}/runs` | 发起一次检索评测（异步） |
| GET | `/v1/eval/runs/{id}` | 检索评测状态、指标与逐条结果 |
| POST | `/v1/eval/datasets/{id}/answer-runs` | 发起一次答案级评测（LLM judge，异步，需配置 LLM） |
| GET | `/v1/eval/answer-runs` | 答案评测记录列表（可按 `dataset_id` 过滤） |
| GET | `/v1/eval/answer-runs/{id}` | 答案评测状态、指标与逐条答案/拒答结果 |

```bash
# 创建知识库
curl -s -X POST localhost:8000/v1/knowledge-bases \
  -H 'Content-Type: application/json' \
  -d '{"name":"设备手册","description":"工厂设备资料"}'

# 上传文档
curl -s -X POST localhost:8000/v1/knowledge-bases/<KB_ID>/documents \
  -F "files=@E-201离心泵手册.md"

# 检索
curl -s -X POST localhost:8000/v1/retrieve \
  -H 'Content-Type: application/json' \
  -d '{"kb_id":"<KB_ID>","query":"E-201 最大工作压力","top_k":5,"mode":"hybrid"}'
```

检索返回示例：

```json
{
  "query": "E-201 最大工作压力",
  "mode": "hybrid",
  "total_chunks": 6,
  "recalled": 30,
  "returned": 1,
  "dropped": 29,
  "rerank_applied": true,
  "filter_score": "rerank",
  "latency_ms": 42.3,
  "hits": [
    {
      "chunk_id": "…",
      "doc_id": "…",
      "doc_name": "E-201离心泵手册.md",
      "page": null,
      "text": "[E-201 离心泵 > 技术参数]\n型号 E-201，额定流量 120 m³/h……最大工作压力 0.8MPa……",
      "context": "[E-201 离心泵 > 技术参数]\n型号 E-201……（父块全文）",
      "parent_id": "…",
      "tokens": 214,
      "meta": {"heading": "E-201 离心泵 > 技术参数", "section": 0},
      "start_offset": 42,
      "end_offset": 386,
      "score": 0.0328,
      "relevance": 0.94,
      "scores": {"vector": 0.61, "keyword": 4.27, "fused": 0.0328, "rerank": 0.94}
    }
  ]
}
```

`recalled / returned / dropped` 描述过滤过程：先召回一批候选，过滤后返回真正相关的。`relevance` 是当前用于过滤的分数（有 reranker 时为重排分）。

`mode` 可选 `hybrid`（默认）/ `vector` / `keyword`。

## 问答（可选 LLM）

配置任意 OpenAI 兼容的 `/v1/chat/completions` 端点后，`/v1/answer` 会在检索结果上生成带引用的回答：

```bash
LAMPLUME_LLM_BASE_URL=http://127.0.0.1:8082
LAMPLUME_LLM_MODEL=Qwen2.5-7B-Instruct-q4_k_m-admin-4bc7F5.gguf
LAMPLUME_LLM_MAX_TOKENS=512
LAMPLUME_LLM_TEMPERATURE=0.2
```

```bash
curl -s -X POST localhost:8000/v1/answer \
  -H 'Content-Type: application/json' \
  -d '{"kb_id":"<KB_ID>","query":"2024年营业收入是多少？同比增长多少？"}'
```

```json
{
  "answer": "2024年营业收入为8.62亿元，同比增长20.6%。[2]",
  "refused": false,
  "grounded": true,
  "retried": false,
  "citations": [{"index": 2, "doc_name": "…", "page": 1, "score": 0.0317}],
  "llm_latency_ms": 640,
  "latency_ms": 966
}
```

行为约定：

- 检索无结果 → 直接返回「根据现有资料无法回答」，不调用 LLM；
- 模型判断资料不足 → `refused=true`，仍保留引用（便于审计）；
- 第一次拒答时会做一次「指标行 + 逐字证据」重抽，成功则 `retried=true`；
- 重抽结果要过证据、数字、主体三重校验，防止编造或答非所问；
- 回答未标注 `[n]` → `grounded=false`，调用方可决定是否采信；
- LLM 不可用 → HTTP 503，检索接口不受影响。

Web UI 的「多轮问答」页签使用 `/v1/conversations/*` 持久化会话；`POST /v1/answer` 保持无状态（不创建会话、不改写 query）。

答案级评测（正确率 / 忠实度 / 引用率 / 拒答）用同一模型做 judge，可在「评测」页的运行评测区直接发起，也可用命令行：

```bash
python apps/backend/scripts/answer_eval.py --dataset "E-201离心泵手册 · 自动评测集"
```

当前结果与失败分析见 [`docs/answer-eval.md`](docs/answer-eval.md)。

## 评测怎么用

评测回答一个问题：**改完解析、分块或模型，检索到底变好了还是变差了？**

### 自动生成（推荐）

配置了 `LAMPLUME_LLM_BASE_URL` 后，每篇文档解析完成时，系统会自动：

1. 从该文档的子分块中抽取样本（默认每篇最多 20 个，`LAMPLUME_EVAL_CASES_PER_DOC`；设 `0` 表示全部分块）；
2. 调 LLM 为每个分块提取一个简洁问题和答案（限制问题/答案长度，表格分块也能出题，目录和页眉会被跳过）；
3. 建立名为 `<文档名> · 自动评测集` 的评测集，参考分块就是该分块本身。

在 **评测中心**（`/eval/`）中可以直接完成整套评测流程：新建或选择评测项目 → 上传文档 → 自动解析、分片、向量入库 → 解析完成后根据分块自动生成评测集 → 运行检索评测与答案评测。评测项目对应一个知识库，页面内支持查看分块、重建评测集、重解析文档，也保留手工评测集与手工用例作为补充。

生成后还会让 LLM 逐条质检：答案必须能被来源分块直接支持，问题必须自包含、有明确检索价值。不合格的问答直接丢弃，不会为了凑满 20 条补题；没有可提问内容的分块也会跳过，所以最终条数可能少于 20。

每个评测集只覆盖一篇文档，单次评测快，指标也能定位到具体文档。文档重新解析时会删除旧评测集、按新分块重建，不会出现分块 ID 失效导致的 0 分。文档列表会显示生成状态；LLM 未配置时跳过，不影响入库和检索。也可以调 `POST /v1/documents/{id}/eval-dataset` 手动重建。

### 手工补充

1. 在评测中心新建手工评测集（绑定当前评测项目对应的知识库）
2. 添加用例，每条用例提供至少一种标注（精度从高到低）：
   - **参考分块**：答案所在的分块 ID（在「分块」预览里复制）。最准，能直接衡量排序；
   - **关键词**：答案里必须出现的字符串（比如 `0.8MPa`），适合事实型问题；
   - **参考文档**：答案所在的文档。**粒度最粗**：同一文档的所有分块都会被算作相关，指标会明显偏乐观，只建议作为兜底。
3. 点「开始评测」，得到：

| 指标 | 含义 |
| --- | --- |
| Hit@k | Top-k 里至少有一条相关结果；衡量"能不能找到" |
| Recall@k | 相关文档 / 分块 / 关键词被召回的比例；衡量"找全了没有" |
| MRR | 第一条相关结果排名的倒数均值；衡量"排得靠不靠前" |
| nDCG@k | 考虑排序位置的相关性质量；衡量"整体排序好不好" |
| Recall@1 / Recall@10 | Top-1 / Top-10 覆盖率，看加大 k 还有没有收益 |
| 候选召回 | rerank **之前**的候选池里是否已经包含相关结果；区分"第一段没召回"和"rerank 排错" |
| Rerank 增益 | MRR（有 rerank）− MRR（无 rerank）；负值说明 rerank 在拖后腿 |
| 拒答准确率 | 无答案用例中返回 0 条的比例；衡量"不知道就说不知道" |
| 95% CI | 对 Hit / Recall / MRR / nDCG 做 bootstrap 区间，避免用 1~2 个百分点做决策 |

### Baseline

```bash
# 一次跑 vector / keyword / hybrid / hybrid+rerank 四组配置
python apps/backend/scripts/eval_baseline.py --dataset "E-201离心泵手册 · 自动评测集"
```

`docs/evaluation-p0.md` 记录了早期手工标注语料上的 baseline 结果和结论。

建议先用 **20–50 条真实问题**建立起基线，再调 `LAMPLUME_CHILD_TOKENS`、`top_k`、embedding 模型。指标不动就不要继续加功能。

## 配置

所有配置通过环境变量传入；桌面端不读取配置文件，由配置页手动填写后注入：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LAMPLUME_DATA_DIR` | `data` | 数据目录（SQLite、上传文件） |
| `LAMPLUME_EMBEDDING_PROVIDER` | `openai` | `openai`；`hash` 仅用于测试/离线开发 |
| `LAMPLUME_EMBEDDING_MODEL` | –（必填） | OpenAI 兼容模型名 |
| `LAMPLUME_EMBEDDING_BASE_URL` | –（必填） | OpenAI 兼容服务地址（如 `http://localhost:11434/v1`） |
| `LAMPLUME_EMBEDDING_API_KEY` | – | Bearer token（本地服务通常留空） |
| `LAMPLUME_EMBEDDING_DIM` | `512` | 仅 `hash` provider 的维度；`openai` 自动探测 |
| `LAMPLUME_CHILD_TOKENS` | `320` | 检索单元（child）目标长度，token |
| `LAMPLUME_PARENT_TOKENS` | `1400` | 父块（parent）目标长度，token |
| `LAMPLUME_CHUNK_OVERLAP` | `48` | 相邻 child 的重叠 token 数 |
| `LAMPLUME_TABLE_CHILD_TOKENS` | 同 `LAMPLUME_CHILD_TOKENS` | 表格 child 目标长度 |
| `LAMPLUME_TABLE_OVERLAP_TOKENS` | `0` | 表格 child 重叠 token 数 |
| `LAMPLUME_CODE_CHILD_TOKENS` | 同 `LAMPLUME_CHILD_TOKENS` | 代码块 child 目标长度 |
| `LAMPLUME_CODE_OVERLAP_TOKENS` | `0` | 代码块 child 重叠 token 数 |
| `LAMPLUME_SUBTITLE_CHILD_TOKENS` | 同 `LAMPLUME_CHILD_TOKENS` | 字幕/转写 child 目标长度 |
| `LAMPLUME_SUBTITLE_OVERLAP_TOKENS` | 同 `LAMPLUME_CHUNK_OVERLAP` | 字幕/转写 child 重叠 token 数 |
| `LAMPLUME_MAX_UPLOAD_MB` | `50` | 单文件大小上限 |
| `LAMPLUME_RERANK_PROVIDER` | `none` | `none` / `http` / `local` |
| `LAMPLUME_RERANK_BASE_URL` | `http://127.0.0.1:8082/v1` | rerank 服务地址 |
| `LAMPLUME_RERANK_PATH` | `/rerank` | rerank 路径 |
| `LAMPLUME_RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | 模型名 |
| `LAMPLUME_RERANK_API_KEY` | – | Bearer token |
| `LAMPLUME_RERANK_CANDIDATES` | `30` | 送入 rerank 的候选数 |
| `LAMPLUME_MIN_SCORE` | `0.01` | 绝对分阈值，低于该值的分块丢弃 |
| `LAMPLUME_RELATIVE_CUTOFF` | `0` | 低于 `top × 该值` 的结果丢弃；0 关闭，建议用评测集标定 |
| `LAMPLUME_MAX_PER_DOC` | `0` | 每文档最多返回的分块数，0 不限 |
| `LAMPLUME_DEDUPE_PARENT` | `true` | 同一父块只保留最高分子块 |
| `LAMPLUME_VECTOR_STORE` | `chroma` | 仅支持 `chroma`（`memory` 模式已移除） |
| `LAMPLUME_CHROMA_PATH` | `chroma` | 相对 `LAMPLUME_DATA_DIR` 的本地目录 |
| `LAMPLUME_CHROMA_URL` | – | 设置后改用 Chroma server |
| `LAMPLUME_CHROMA_COLLECTION` | `lamplume_chunks` | collection 名称 |
| `LAMPLUME_CHROMA_SEARCH_EF` | `100` | HNSW 搜索宽度，越大召回越高、越慢 |
| `LAMPLUME_LLM_BASE_URL` | – | OpenAI 兼容端点，留空则禁用 `/v1/answer` |
| `LAMPLUME_LLM_MODEL` | `local-model` | 模型名 |
| `LAMPLUME_LLM_API_KEY` | – | Bearer token（本地服务通常留空） |
| `LAMPLUME_LLM_MAX_TOKENS` | `512` | 回答长度上限 |
| `LAMPLUME_LLM_TEMPERATURE` | `0.2` | 采样温度 |
| `LAMPLUME_EVAL_AUTO_GENERATE` | `true` | 文档解析完成后自动生成评测集（需配置 LLM） |
| `LAMPLUME_EVAL_CASES_PER_DOC` | `20` | 每篇文档最多生成多少条用例；`0` 表示所有分块 |
| `LAMPLUME_PDF_ENGINE` | `auto` | `auto` / `pdfplumber` / `pypdf` |
| `LAMPLUME_STRIP_BOILERPLATE` | `true` | 去除跨页重复的页眉页脚/水印/页码 |
| `LAMPLUME_PDF_TABLE_FALLBACK` | `true` | 无框线表格的文本策略回退 |
| `LAMPLUME_OCR_MODE` | `auto` | `auto` 自动识别无文本页与嵌入图片 / `off` 关闭 OCR（桌面端已内置，自托管需安装 `ocr` 可选依赖） |
| `LAMPLUME_OCR_LANG` | `chi_sim+eng` | Tesseract 语言包；RapidOCR 使用内置中英文模型 |
| `LAMPLUME_OCR_RESOLUTION` | `300` | 扫描页渲染 DPI（72–400）；300 DPI 可减少小字号漏行 |
| `LAMPLUME_OCR_MAX_PAGES` | `50` | 单份 PDF 最多 OCR 的页数与嵌入图片数，`0` 表示不限制 |
| `LAMPLUME_HOST` / `LAMPLUME_PORT` | `127.0.0.1` / `8000` | 监听地址 |
| `LAMPLUME_CORS_ORIGINS` | `*` | 逗号分隔的允许来源 |
| `LAMPLUME_WEB_DIST` | `apps/web-kb/dist` | 知识库管理与问答页面静态产物目录（桌面端指向打包的 `web/kb/`） |
| `LAMPLUME_EVAL_WEB_DIST` | `apps/web-eval/dist` | 评测中心静态产物目录（桌面端指向打包的 `web/eval/`） |
| `LAMPLUME_ENABLE_KB_CONSOLE` | `true` | 挂载知识库管理与问答页面（`/`） |
| `LAMPLUME_ENABLE_EVAL_CONSOLE` | `true` | 挂载评测中心（`/eval/`） |

### 分块与上下文（parent / child）

解析器先还原结构（Markdown 标题、DOCX 段落与表格、XLSX/CSV 表格），再在 **token** 口径下分块（`services/tokens.py`：CJK 1 字 ≈ 1 token，拉丁 4 字符 ≈ 1 token）：

1. **按标题切块**：维护 `A > B` 标题路径，跨段落、跨表格延续；路径作为前缀写进每个分块，既参与召回也作为引用信息；
2. **表格转行**：每行渲染成 `型号: E-201；压力: 0.8MPa`，表头在**每个分块**重复；长行按单元格边界拆分并重复列名，避免键值错位；
3. **代码块保护**：识别 fenced code，整块优先；超长时按行切分，每块都保留 ``` 语言标识；
4. **字幕时间戳**：SRT / VTT 解析时把每个 cue 的时间区间写入 `chunk.meta`（`start_time` / `end_time`），支持按时间引用；
5. **两层粒度**：parent 是标题小节 / 整张表（默认 1400 tokens），child 是检索单元（默认 320 tokens，重叠 48）；表格、代码块、字幕可通过独立环境变量配置窗口与重叠；
6. **父子回填**：只索引 child；检索命中后 `context` 返回 parent，检索精度和生成上下文两头都要；
7. **可回溯**：每块带 `page`、标题路径和 `start_offset/end_offset`（相对所在解析段）。

> `LAMPLUME_CHUNK_SIZE` 仍作为 `LAMPLUME_CHILD_TOKENS` 的别名保留，但语义已从「字符」改为「token」。

### PDF 清洗与段落还原

PDF 是最容易"看起来能用、实际一团糟"的格式。解析时做了三层处理：

1. **控制字符**：PDF 常把空格编码成 `\x01` 等控制字符，原样输出就是 UI 里的「□」。统一映射为空格；
2. **兼容字形**：Office 字体经常把汉字映射成康熙部首（`⽂档`、`部⻔`），这类字符既不是常用汉字、BM25 也匹配不到。按 Unicode 兼容映射还原成标准汉字；
3. **段落还原**：PDF 抽取是逐"视觉行"输出，一行一个 `\n`。利用"行末是否有空格"区分真实段落边界和自动换行，把被折断的句子接回去；
4. **标题识别**：按字号（相对正文 ≥1.25 倍）和编号（`一、`、`1.2`、`第 3 章`）识别标题，写入 heading 路径，分块不再跨章节；
5. **表格标题/单位**：紧邻表格上方的短行（如「按产品线划分（单位：亿元）：」）会作为表标题并入分块，数值不会被抽离单位；
6. **伪表格过滤**：覆盖整页或越界的表格框会被丢弃，避免正文被当成表格吞掉；
7. **嵌入图片 OCR**：图文混合 PDF 中带文字层的页面会按版面顺序裁出嵌入图片，优先直接读取 PDF 内的原始图片（无二次缩放）、否则按页面区域渲染，识别结果与上下文按位置合并；小图标、表格内图片和已有文本层的整页扫描图会跳过，避免噪声与重复。

表格使用 pdfplumber 按 bbox 单独抽取，单元格内的换行也会合并，最终生成 `列名: 值` 的结构化分块。**换解析器后需要对已有 PDF 执行「重解析」**（文档列表里的按钮，或 `POST /v1/documents/{id}/reindex`）。

### 页眉页脚、水印与页码

跨页统计短行（≤80 字符）的出现次数，出现在 ≥60% 页面上的行判定为 running header/footer 或水印，直接删除；只由页码构成的行（`- 3 -`、`第 3 页`、`3 / 20`）也会清掉。删除条数记录在 `quality.boilerplate_lines`。

```bash
LAMPLUME_STRIP_BOILERPLATE=true   # 默认开启
```

### 表格增强

- **合并单元格**：DOCX 同一行里因合并产生的重复值去重；XLSX 保留空单元格的位置（不会再把列错位）；PDF 单元格内部的换行会合并成一行；
- **跨页续表**：上一页表格贴到底部 + 下一页表格贴着顶部 + 列数一致时，判定为同一张表，继承表头、丢弃重复表头行，标题标记「（续）」；
- **无边框表格**：优先用框线识别；没有框线时回退到 `text` 策略，并要求至少 2 列、2 行、单元格填充率 ≥ 40%，避免把正文切成假表格。

```bash
LAMPLUME_PDF_TABLE_FALLBACK=true   # 默认开启
```

### 统一文档模型

解析结果同时提供两种视图：

- `sections`：扁平、保序，供分块使用；
- `blocks`：带类型的结构，`heading / paragraph / table`，含 `page`、`level`、`bbox`。

```python
from lamplume.services.parsing import parse_file

document = parse_file(path)
for page in document.to_pages():
    for block in page.blocks:
        print(page.number, block.type, block.level, block.text[:40])
```

PDF 的 `bbox` 来自 pdfplumber 的区域/表格坐标，后续做引用高亮、多栏合并时可以直接用；Office 文档没有坐标，`bbox` 为 `None`。

### P0 测试文档

仓库不提交二进制测试文件，用脚本现场生成：

```bash
python apps/backend/scripts/make_test_docs.py --out testdata/p0
```

| 文件 | 验证点 |
| --- | --- |
| `scanned.pdf` | 无文本层 → 安装 OCR 时自动识别，未安装时明确报「可能是扫描件」，不返回空结果 |
| `two_column.pdf` | 双栏阅读顺序，左右列不得交错 |
| `header_footer.pdf` | 页眉、页脚、斜向水印、页码去除 |
| `merged_cells.docx` | 横/纵向合并单元格不丢列 |
| `multi_sheet.xlsx` | 多 sheet、空单元格、合并标题行 |
| `faq.docx` | 问答对必须落在同一个分块 |

`pytest apps/backend/tests/test_p0_documents.py`（在 `apps/backend` 下执行）会现场生成这些文件并断言上述行为。

### 向量存储（Chroma）

向量层统一使用嵌入式 Chroma（`chromadb` 已作为后端必装依赖），通过 `LAMPLUME_VECTOR_STORE` 配置（默认 `chroma`，仅支持 `chroma`）：

| | 说明 |
| --- | --- |
| 向量位置 | Chroma collection（SQLite 只保留文本与元数据） |
| 检索时 | 查询 Chroma（HNSW，cosine） |
| 文档变更 | 只 upsert / delete 该文档 |

```bash
# 环境变量
LAMPLUME_VECTOR_STORE=chroma
LAMPLUME_CHROMA_PATH=chroma
LAMPLUME_CHROMA_COLLECTION=lamplume_chunks
LAMPLUME_CHROMA_SEARCH_EF=100
```

> 注意：Chroma 只接管向量层，BM25 仍在进程内全量构建；要做到完全增量，下一步需要把 BM25 迁到 FTS5 或搜索引擎。

### 解析质量报告

每份文档入库后都会生成 `quality` 元数据（API 和 UI 都可见）：

```json
{
  "engine": "pdfplumber",
  "format": "pdf",
  "pages": 20,
  "tables": 30,
  "table_rows": 87,
  "empty_pages": 0,
  "bad_chars": 0,
  "ocr_pages": 2,
  "ocr_images": 1,
  "ocr_engine": "rapidocr",
  "boilerplate_lines": 4,
  "table_continuations": 3,
  "blocks": 59,
  "chunks": 101,
  "tokens": 18342,
  "warnings": [
    "2 页通过 OCR 识别（rapidocr）",
    "1 张嵌入图片通过 OCR 识别（rapidocr）"
  ]
}
```

`empty_pages > 0` 通常意味着扫描页或解析失败；`bad_chars` 是清洗后仍无法识别的替换字符；`ocr_pages` 记录通过 OCR 兜底识别的页数，`ocr_images` 记录图文混合 PDF 中通过 OCR 识别出文字的嵌入图片数。有异常时文档列表会在文件名下方标黄，点击「解析详情」可查看完整诊断，方便先处理"脏数据"再谈检索效果。

### 支持的文档类型

格式识别优先看**文件内容**（`%PDF`、ZIP 结构、RTF/图片头、邮件头、JSON/字幕特征），扩展名只作兜底；因此改名或没有扩展名的文件也能进入正确的解析器。`GET /v1/health` 的 `formats` 字段会返回运行时注册的完整格式列表，两个前端的上传 `accept` 与提示均来自它。

| 类型 | 扩展名 | 解析要点 |
| --- | --- | --- |
| PDF | `.pdf` | 表格/多栏/标题/页眉页脚；无文本页与嵌入图片/截图可选 OCR |
| Word | `.docx` | 段落样式与大纲级别标题、超链接、文本表格、合并单元格 |
| Excel | `.xlsx` | 多工作表、合并单元格展开、单格标题行、跳过隐藏工作表 |
| PowerPoint | `.pptx` | 按版面位置还原阅读顺序、标题识别与去重、同排编号合并、组合形状递归、表格、图表分类/系列数据、演讲者备注 |
| CSV / TSV | `.csv` `.tsv` `.tab` | 自动嗅探 `,` `;` `\t` `|` 分隔符 |
| Markdown | `.md` `.markdown` `.mdx` | YAML front matter、ATX/setext 标题、代码块、管道表格、链接清理 |
| HTML | `.html` `.htm` `.xhtml` | 去除 nav/footer/aside/script/style，保留标题与 colspan/rowspan 表格 |
| 邮件 | `.eml` | 头部信息、纯文本/HTML 正文、去引用历史、附件清单 |
| 纯文本 | `.txt` `.log` | BOM/UTF-8/GB18030 自动解码 |
| EPUB | `.epub` | 按 OPF spine 顺序读取章节，保留标题与表格 |
| RTF | `.rtf` | 无外部依赖，支持 `\uN` Unicode、代码页 `\'hh`、段落/表格换行 |
| OpenDocument | `.odt` `.ods` `.odp` | 直接解析 ZIP 内 XML，无需 LibreOffice；保留标题/表格/幻灯片 |
| JSON / JSONL | `.json` `.jsonl` `.ndjson` | 对象数组转表格，嵌套字段拍平为 `路径: 值`，JSONL 跳过坏行 |
| Jupyter Notebook | `.ipynb` | Markdown 单元按 Markdown 解析，代码与输出保留上下文 |
| 字幕 / 转写 | `.srt` `.vtt` | 去掉时间轴和 cue 编号，保留对白文本 |
| 图片 | `.png` `.jpg` `.jpeg` `.webp` `.bmp` `.gif` `.tif` `.tiff` | 需要 OCR 引擎；桌面端安装包已内置 RapidOCR，自托管安装可选装 |

#### OCR

桌面端安装包已内置 RapidOCR，图片与扫描件 PDF 开箱即用。自托管部署时 OCR 仍是可选依赖，保持普通安装轻量：

```bash
# 推荐：RapidOCR（ONNX、CPU 即可，中英文内置）
pip install -e "./apps/backend[ocr]"

# 或使用 Tesseract（另需安装 tesseract 可执行文件与中文语言包）
pip install pytesseract
```

安装后图片可直接入库，扫描件 PDF 的空页以及图文混合 PDF 中的嵌入截图/图片会自动走 OCR；`/v1/health` 的 `ocr` 字段返回 `{available, engine, hint}`。OCR 结果会写入解析质量报告的 `ocr_pages` / `ocr_images` / `ocr_engine`，并在 UI 提示。关闭 OCR 可设置 `LAMPLUME_OCR_MODE=off`。

### 扩展解析器

```python
from lamplume.services.parsing import ParsedDocument, ParserSpec, Section, register_parser


def parse_jsonl(path):
    text = path.read_text(encoding="utf-8")
    return ParsedDocument(sections=[Section(text=text)], meta={"engine": "jsonl"})


register_parser(ParserSpec("jsonl", (".jsonl",), parse_jsonl, "JSON Lines"))
```

注册后上传校验（`SUPPORTED_EXTENSIONS`）、`parse_file` 会自动包含新格式，`/v1/health` 的 `formats` 与前端上传列表也会同步更新。解析器优先按**内容**判断类型（`%PDF`、RTF/图片文件头、ZIP 内的 `word/`/`xl/`/`ppt/`/EPUB/OpenDocument 结构、邮件头、JSON/Notebook/字幕特征），扩展名只作兜底。

解析器实现按格式拆分在 `services/` 下：`parsing.py`（核心 Office/PDF/CSV/文本注册与增强）、`parsing_extra.py`（新增格式注册）、`html_doc.py`、`markdown_doc.py`、`rtf_doc.py`、`odf_doc.py`、`json_doc.py`、`subtitle_doc.py`、`ocr.py`，公共注册表与格式嗅探在 `parser_core.py`。

### 检索结果如何收敛

`top_k` 只是上限，不代表一定返回 k 条。每次检索：

1. **混合召回**（向量 + BM25，RRF），候选上限 `LAMPLUME_RERANK_CANDIDATES`；
2. **rerank**（可选）：cross-encoder 对「问题 × 候选分块」逐条打分，把"同主题"和"能回答"分开；
3. **过滤**：绝对分 `min_score`、相对分 `score < top × relative_cutoff`；
4. **去重**：同一 parent 只保留最高分子块；可选每文档上限 `max_per_doc`；
5. **截断**到 `top_k`。

响应里的 `recalled / returned / dropped / filter_score` 会告诉你每一步发生了什么。没有 reranker 时只能按向量或 BM25 分数过滤，而向量分数常常挤在很窄的区间（比如 0.61–0.70），分辨力有限——这时 rerank 的收益最大。

```bash
# 任何实现该契约的服务都可以：Cohere / Jina / vLLM / Xinference / TEI / 自建
LAMPLUME_RERANK_PROVIDER=http
LAMPLUME_RERANK_BASE_URL=http://127.0.0.1:8082/v1
LAMPLUME_RERANK_PATH=/rerank
LAMPLUME_RERANK_MODEL=BAAI/bge-reranker-v2-m3
LAMPLUME_RERANK_API_KEY=
LAMPLUME_RERANK_CANDIDATES=30
```

请求体 `{"model","query","documents","top_n"}`，响应 `{"results":[{"index","relevance_score"}]}`（也兼容 TEI 的顶层数组）。服务返回 logits 时会自动 sigmoid 归一化，阈值才能通用。本地模型用 `LAMPLUME_RERANK_PROVIDER=local` + `pip install -e "./apps/backend[local]"`。

**分数异常排查**：系统在首次使用 reranker 时，会用一对**完全相同**的文本做自检（正常模型应接近 1.0）。自检不通过才会判定服务不可用并回退到混合检索，同时在 `rerank_warning` 和 UI 中提示。典型例子是 **llama.cpp 的 `/v1/rerank` 只实现 classification-head 重排模型**（bge-reranker-v2-m3 等），而 Qwen3-Reranker 是生成式 yes/no 打分，需要 vLLM / SGLang 部署。

自检通过后，模型给低分就代表「真的不相关」：低于 `LAMPLUME_MIN_SCORE`（默认 0.01）的结果会被过滤掉，可能返回 0 条，这是正确行为，不会被误判成服务故障。

## 目录结构

```
apps/
  backend/             Python RAG 后端工程（`python -m lamplume`）
    lamplume/
      main.py          FastAPI 应用与静态页面挂载
      config.py        环境变量配置
      db.py            SQLite schema 与访问层
      models.py        Pydantic 请求/响应模型
      api/             knowledge_bases · documents · retrieval · evaluation
      services/
        parser_core.py 解析器注册表、内容格式嗅探、文本解码与表格表头辅助
        parsing.py     PDF / DOCX / XLSX / PPTX / CSV / 文本核心解析与增强
        parsing_extra.py EPUB / RTF / ODF / JSON / Notebook / 字幕 / 图片注册
        html_doc.py    结构化 HTML 解析（标题、正文、表格，去导航/脚本）
        markdown_doc.py Markdown 解析（front matter、标题、代码块、表格）
        rtf_doc.py     无依赖 RTF 文本抽取
        odf_doc.py     OpenDocument ODT / ODS / ODP 解析
        json_doc.py    JSON / JSONL / Jupyter Notebook 解析
        subtitle_doc.py SRT / WebVTT 字幕解析
        ocr.py         可选 OCR（RapidOCR / Tesseract）与图片解析
        document.py    统一文档模型（Block / Page / Section）
        pdf_text.py    PDF 控制字符清理、兼容字形还原、段落重排、页眉页脚去除
        chunking.py    parent/child 分块、表格行展开、token 计量
        tokens.py      中英混排的 token 估算（可选 tiktoken）
        embedding.py   hash / sentence-transformers / openai
        bm25.py        中文 uni/bi-gram BM25
        rerank.py      rerank 客户端（HTTP / 本地 CrossEncoder）
        vector_store.py 向量存储（Chroma）
        llm.py         OpenAI 兼容 LLM 客户端
        answer.py      检索 + 引用生成 + 拒答 + 证据重试
        answer_eval.py 答案级评测（LLM judge）
        retrieval.py   向量 + BM25 + RRF + rerank + 过滤
        ingestion.py   解析 → 分块 → 向量化 → 入库
        evaluation.py  指标计算与评测任务
        eval_generation.py 文档入库后调 LLM 生成逐文档评测集
    pyproject.toml     后端包配置
    scripts/           演示数据、迁移、评测与运行时构建脚本
    tests/             API 与单元测试
  desktop/             Tauri v2 桌面启动器与配置页（React）
    src/               桌面配置页
    src-tauri/         启动器（内置 Python 运行时、服务启停）
    runtime/           内置 Python 运行时产物（构建生成，不入库）
  web-kb/              知识库管理与多轮问答独立页面（挂载 `/`）
  web-eval/            评测中心独立页面（挂载 `/eval/`）
packages/
  shared/              共享 API 客户端、类型、UI 组件与基础样式
docs/                  评测记录
package.json           根脚本入口
pnpm-workspace.yaml    pnpm workspace 配置
```

## 测试

```bash
cd apps/backend && pytest
```

测试使用临时数据目录与 hash embedder，不依赖网络或模型下载。

## 设计取舍与已知限制

- **SQLite 元数据 + 嵌入式 Chroma 向量检索**：开箱即用、单机可运行；如未来需要更大规模，可替换为 Milvus / Qdrant / pgvector（`vector_store.py` 是唯一入口）
- **OCR 默认随桌面端内置**：桌面安装包内置 RapidOCR；自托管安装默认不含 OCR，图片上传、扫描件 PDF 会给出明确提示，安装 `lamplume[ocr]` 或 Tesseract 后自动启用（单份 PDF 默认最多 OCR 50 页/图片，可通过 `LAMPLUME_OCR_MAX_PAGES` 调整）。OCR 只提取图片中的文字，不描述纯图形、照片或复杂图表结构
- **PDF 解析依赖 pdfplumber**：有边框的表格会抽成结构化表格；无边框表格和多栏排版仍可能退化成文本
- **EML 附件正文不递归解析**：邮件会列出附件名，但不会把附件内容继续展开入库
- **没有鉴权与多租户**：请只在内网或反向代理之后暴露
- **LLM 只用于可选能力**：检索链路不依赖模型；配置 LLM 后才启用问答和自动评测集生成，未配置时两者自动跳过
- **BM25 索引在进程内构建**：知识库发生变化时按 `version` 自动重建，重启后首次查询会重建一次

## Roadmap

- [ ] 可插拔向量后端（Qdrant / pgvector）
- [x] 扫描件/图片 OCR（可选 RapidOCR / Tesseract）与表格结构化
- [ ] 邮件附件递归解析与更多电子书/音视频转录格式
- [ ] 语义分块与可配置窗口（滑窗 / 句窗 / 章节树）
- [ ] 评测：LLM-as-judge 的答案质量指标、A/B 对比视图
- [ ] API Key 鉴权与知识库级权限

## License

MIT

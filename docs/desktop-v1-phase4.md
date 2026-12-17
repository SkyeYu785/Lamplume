# 桌面应用 V1 · Phase 4 Windows 凭据库与发布收尾

Phase 4 将桌面端的 embedding / rerank / LLM API Key 从本地 `config.json` 迁移到 **Windows Credential Manager**，并移除 Phase 0 的 mock 默认配置，使桌面端达到 V1 发布形态。

## 1. Windows 凭据库

新增 `desktop/src-tauri/src/secrets.rs`，直接通过 `windows-sys` 调用 `CredWriteW / CredReadW / CredDeleteW / CredFree`：

- 使用 `CRED_TYPE_GENERIC` + `CRED_PERSIST_LOCAL_MACHINE`，按当前 Windows 用户持久化。
- 凭据 TargetName：

| 配置项 | TargetName |
| --- | --- |
| Embedding API Key | `lamplume.desktop/embedding-api-key` |
| Rerank API Key | `lamplume.desktop/rerank-api-key` |
| LLM API Key | `lamplume.desktop/llm-api-key` |

- 值以 UTF-8 字节写入 CredentialBlob；为空字符串时删除对应凭据，保存幂等。
- 非 Windows 平台保留编译占位实现（本项目 V1 仅发布 Windows x64）。

## 2. 配置读写与旧配置迁移

`desktop/src-tauri/src/lib.rs`：

- `write_config_file` 始终写入 `config.without_secrets()`，**任何路径都不会把 API Key 写入 `config.json`**。
- `persist_config`（`save_config` / `start_service` 调用）先写三个凭据，再保存 sanitized JSON；任一步失败返回明确错误，不继续启动服务。
- `load_config`：
  1. 读取 `config.json`；
  2. 如果发现 Phase 0–3 遗留的非空 API Key，写入 Windows 凭据库，并立即把 `config.json` 重写为不含密钥的版本；
  3. 从凭据库读取三个 API Key 注入内存中的配置，返回给桌面配置页；
  4. 服务启动时仍只通过环境变量（`LAMPLUME_EMBEDDING_API_KEY` / `LAMPLUME_RERANK_API_KEY` / `LAMPLUME_LLM_API_KEY`）传给 Python 子进程。

## 3. 发布形态收尾

- `AppConfig::default()` 不再指向 mock 服务：
  - embedding Base URL / 模型留空（未配置时前端校验阻止启动，后端 lifespan 也会拒绝启动）；
  - rerank 默认关闭、模型/地址留空；
  - LLM 默认未配置（问答禁用）。
- `validate()` 增加配置 LLM 时必须填写模型名的校验。
- 桌面配置页文案更新：标题改为“Windows 桌面版”，提示 API Key 保存在 Windows 凭据库、不写入 `config.json`、修改后需重启服务。
- `Cargo.toml` 的 `windows-sys` 增加 `Win32_Security_Credentials` feature。

## 4. 测试与验证

### 单元测试

- `cargo test --manifest-path desktop/src-tauri/Cargo.toml --lib`：**3 个测试全部通过**
  - `secrets::tests::credential_roundtrip`：真实 Windows Credential Manager 写入、覆盖、删除、读取；
  - `config::tests::without_secrets_removes_all_api_keys`；
  - `config::tests::default_config_requires_embedding`。
- `pytest`：**120 个测试全部通过**。

### 桌面集成 smoke（真实 release exe + WebView2 CDP）

构造 Phase 0 风格 `config.json`（含明文 API Key）后启动 release 桌面程序：

1. 加载后 `config.json` 中三个 `*_api_key` 字段均为空，`cmdkey /list` 可见三个 `lamplume.desktop/*-api-key` 凭据；
2. 配置页三个密码输入框回填了从凭据库读取的 Key；
3. 修改 Key 并点击“保存配置”后重载页面，Key 从凭据库恢复，`config.json` 仍无密钥；
4. 使用 mock 配置点击“启动服务”成功进入“运行中”，点击“停止”回到“已停止”；
5. 清空三个 Key 并保存后重载页面输入框为空，`cmdkey /list` 中不再存在 `lamplume.desktop/*` 条目。

输出：**`PHASE4_CREDENTIAL_UI_OK`**。

### 打包

- 重新执行 `desktop/npm run tauri:build`：成功生成 NSIS 安装包 **72.21 MiB**（安装后约 312.1 MiB），包含最新内置运行时、React 控制台与凭据库版桌面程序；静默安装/卸载验证通过。

## 5. 已知限制

- 仅支持 Windows x64；未接代码签名，首次运行可能出现 SmartScreen 提示。
- API Key 明文会短暂存在于配置页密码输入框与 Rust/前端内存中（本地进程内），不落盘到 `config.json`。
- 桌面配置页保存 Key 后不会自动重启正在运行的服务，需要用户点击“重启服务”。
- 不做鉴权、多租户、RBAC、计费；LAN 默认关闭。
- 答案级评测依赖外部 LLM，未做流式问答（符合 V1 范围）。

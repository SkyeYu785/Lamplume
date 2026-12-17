mod config;
mod http;
mod job;
mod secrets;
mod service;

use std::fs;
use std::path::PathBuf;
use std::time::Duration;

use tauri::{AppHandle, Manager, RunEvent, State};

use config::AppConfig;
use secrets::{TARGET_EMBEDDING, TARGET_LLM, TARGET_RERANK};
use service::{service_request, ServiceManager, ServiceSnapshot};

fn config_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("config.json"))
        .map_err(|exc| format!("无法确定配置目录：{exc}"))
}

fn write_config_file(app: &AppHandle, config: &AppConfig) -> Result<(), String> {
    let path = config_path(app)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|exc| format!("无法创建配置目录：{exc}"))?;
    }
    // Never write API keys to disk; they belong to the Windows Credential Manager.
    let safe = config.without_secrets();
    let body = serde_json::to_string_pretty(&safe).map_err(|exc| exc.to_string())?;
    fs::write(&path, body).map_err(|exc| format!("无法保存配置：{exc}"))
}

fn persist_config(app: &AppHandle, config: &AppConfig) -> Result<(), String> {
    secrets::store_secret(TARGET_EMBEDDING, &config.embedding_api_key)
        .map_err(|exc| format!("保存 embedding API Key 失败：{exc}"))?;
    secrets::store_secret(TARGET_RERANK, &config.rerank_api_key)
        .map_err(|exc| format!("保存 rerank API Key 失败：{exc}"))?;
    secrets::store_secret(TARGET_LLM, &config.llm_api_key)
        .map_err(|exc| format!("保存 LLM API Key 失败：{exc}"))?;
    write_config_file(app, config)
}

#[tauri::command]
fn load_config(app: AppHandle) -> Result<AppConfig, String> {
    let path = config_path(&app)?;
    let mut config = match fs::read_to_string(&path) {
        Ok(raw) => serde_json::from_str::<AppConfig>(&raw)
            .map_err(|exc| format!("配置文件格式错误（{}）：{exc}", path.display()))?,
        Err(exc) if exc.kind() == std::io::ErrorKind::NotFound => AppConfig::default(),
        Err(exc) => return Err(format!("无法读取配置：{exc}")),
    };

    // Migrate Phase 0-3 keys from config.json into the credential store once.
    let legacy_embedding = config.embedding_api_key.trim().to_string();
    let legacy_rerank = config.rerank_api_key.trim().to_string();
    let legacy_llm = config.llm_api_key.trim().to_string();
    if !legacy_embedding.is_empty() || !legacy_rerank.is_empty() || !legacy_llm.is_empty() {
        if !legacy_embedding.is_empty() {
            secrets::store_secret(TARGET_EMBEDDING, &legacy_embedding)
                .map_err(|exc| format!("迁移 embedding API Key 失败：{exc}"))?;
        }
        if !legacy_rerank.is_empty() {
            secrets::store_secret(TARGET_RERANK, &legacy_rerank)
                .map_err(|exc| format!("迁移 rerank API Key 失败：{exc}"))?;
        }
        if !legacy_llm.is_empty() {
            secrets::store_secret(TARGET_LLM, &legacy_llm)
                .map_err(|exc| format!("迁移 LLM API Key 失败：{exc}"))?;
        }
        write_config_file(&app, &config)?;
    }

    config.embedding_api_key = secrets::load_secret(TARGET_EMBEDDING)
        .map_err(|exc| format!("读取 embedding API Key 失败：{exc}"))?
        .unwrap_or_default();
    config.rerank_api_key = secrets::load_secret(TARGET_RERANK)
        .map_err(|exc| format!("读取 rerank API Key 失败：{exc}"))?
        .unwrap_or_default();
    config.llm_api_key = secrets::load_secret(TARGET_LLM)
        .map_err(|exc| format!("读取 LLM API Key 失败：{exc}"))?
        .unwrap_or_default();

    if config.data_dir.trim().is_empty() {
        let dir = app
            .path()
            .app_local_data_dir()
            .map_err(|exc| format!("无法确定数据目录：{exc}"))?;
        config.data_dir = dir.join("data").to_string_lossy().into_owned();
    }
    Ok(config)
}

#[tauri::command]
fn save_config(app: AppHandle, config: AppConfig) -> Result<(), String> {
    persist_config(&app, &config)
}

#[tauri::command]
fn start_service(
    app: AppHandle,
    state: State<'_, ServiceManager>,
    config: AppConfig,
) -> Result<ServiceSnapshot, String> {
    config.validate()?;
    persist_config(&app, &config)?;
    state.start(&app, &config)
}

#[tauri::command]
fn stop_service(state: State<'_, ServiceManager>) -> ServiceSnapshot {
    state.stop();
    state.snapshot()
}

#[tauri::command]
fn get_status(state: State<'_, ServiceManager>) -> ServiceSnapshot {
    state.snapshot()
}

#[tauri::command]
fn test_provider(state: State<'_, ServiceManager>, kind: String) -> Result<serde_json::Value, String> {
    let path = match kind.as_str() {
        "embedding" => "/v1/system/test-embedding",
        "rerank" => "/v1/system/test-rerank",
        "llm" => "/v1/system/test-llm",
        _ => return Err(format!("未知的连通性测试类型：{kind}")),
    };
    let (status, body) = service_request(&state, "POST", path, Duration::from_secs(150))?;
    let value: serde_json::Value = serde_json::from_str(&body)
        .unwrap_or_else(|_| serde_json::json!({"detail": body}));
    if status >= 400 {
        let detail = value
            .get("detail")
            .and_then(|item| item.as_str())
            .map(str::to_string)
            .unwrap_or_else(|| body.chars().take(500).collect());
        return Err(detail);
    }
    Ok(value)
}

#[tauri::command]
fn open_target(state: State<'_, ServiceManager>, target: String) -> Result<(), String> {
    let snapshot = state.snapshot();
    if snapshot.port == 0 || matches!(snapshot.state.as_str(), "stopped" | "starting" | "failed") {
        return Err("服务尚未启动或仍在启动中".into());
    }
    let url = match target.as_str() {
        "console" => format!("{}/", snapshot.api_base),
        "docs" => format!("{}/docs", snapshot.api_base),
        _ => return Err(format!("未知的打开目标：{target}")),
    };
    open_in_browser(&url)
}

fn open_in_browser(url: &str) -> Result<(), String> {
    #[cfg(windows)]
    {
        std::process::Command::new("explorer")
            .arg(url)
            .spawn()
            .map(|_| ())
            .map_err(|exc| format!("无法打开浏览器：{exc}"))
    }
    #[cfg(not(windows))]
    {
        let program = if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
        std::process::Command::new(program)
            .arg(url)
            .spawn()
            .map(|_| ())
            .map_err(|exc| format!("无法打开浏览器：{exc}"))
    }
}

pub fn run() {
    tauri::Builder::default()
        .manage(ServiceManager::new())
        .invoke_handler(tauri::generate_handler![
            load_config,
            save_config,
            start_service,
            stop_service,
            get_status,
            test_provider,
            open_target
        ])
        .build(tauri::generate_context!())
        .expect("error while building open-rag desktop")
        .run(|app_handle, event| {
            if let RunEvent::Exit = event {
                app_handle.state::<ServiceManager>().stop();
            }
        });
}

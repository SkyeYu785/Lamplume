mod config;
mod http;
mod job;
mod providers;
mod secrets;
mod service;

use std::fs;
use std::path::{Path, PathBuf};

use serde::Serialize;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State};

use config::{AppConfig, VerificationRecord, VerificationStore};
use secrets::{TARGET_API_KEY, TARGET_EMBEDDING, TARGET_LLM, TARGET_RERANK};
use service::{ServiceManager, ServiceSnapshot};

fn config_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("config.json"))
        .map_err(|exc| format!("无法确定配置目录：{exc}"))
}

fn config_backup_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("config.json.bak"))
        .map_err(|exc| format!("无法确定配置目录：{exc}"))
}

fn backup_config_file(app: &AppHandle, source: &Path) -> Result<Option<PathBuf>, String> {
    if !source.is_file() {
        return Ok(None);
    }
    let backup = config_backup_path(app)?;
    if let Some(parent) = backup.parent() {
        fs::create_dir_all(parent).map_err(|exc| format!("无法创建配置目录：{exc}"))?;
    }
    fs::copy(source, &backup).map_err(|exc| format!("备份配置文件失败：{exc}"))?;
    Ok(Some(backup))
}

fn default_data_dir_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_local_data_dir()
        .map(|dir| dir.join("data"))
        .map_err(|exc| format!("无法确定数据目录：{exc}"))
}

fn write_config_file(app: &AppHandle, config: &AppConfig) -> Result<(), String> {
    let path = config_path(app)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|exc| format!("无法创建配置目录：{exc}"))?;
    }
    // Never write API keys to disk; they belong to the system credential store.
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
        Ok(raw) => match serde_json::from_str::<AppConfig>(&raw) {
            Ok(config) => config,
            Err(exc) => {
                let backup_note = match backup_config_file(&app, &path) {
                    Ok(Some(backup)) => format!("；原配置已备份到 {}", backup.display()),
                    Ok(None) => String::new(),
                    Err(backup_exc) => format!("；备份原配置失败：{backup_exc}"),
                };
                return Err(format!(
                    "配置文件格式错误（{}）：{exc}{backup_note}",
                    path.display()
                ));
            }
        },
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
        config.data_dir = default_data_dir_path(&app)?
            .to_string_lossy()
            .into_owned();
    }
    Ok(config)
}

#[tauri::command]
fn default_data_dir(app: AppHandle) -> Result<String, String> {
    Ok(default_data_dir_path(&app)?
        .to_string_lossy()
        .into_owned())
}

#[tauri::command]
fn save_config(app: AppHandle, config: AppConfig) -> Result<(), String> {
    persist_config(&app, &config)
}

#[tauri::command]
fn reset_config(app: AppHandle) -> Result<AppConfig, String> {
    let path = config_path(&app)?;
    if path.is_file() {
        backup_config_file(&app, &path)?;
    }
    write_config_file(&app, &AppConfig::default())?;
    load_config(app)
}

#[tauri::command]
fn open_config_dir(app: AppHandle) -> Result<(), String> {
    let dir = app
        .path()
        .app_config_dir()
        .map_err(|exc| format!("无法确定配置目录：{exc}"))?;
    fs::create_dir_all(&dir).map_err(|exc| format!("无法创建配置目录：{exc}"))?;
    open_in_file_manager(&dir)
}

#[derive(Serialize)]
struct ConfigBackup {
    path: String,
    content: String,
}

#[tauri::command]
fn read_config_backup(app: AppHandle) -> Result<Option<ConfigBackup>, String> {
    let path = config_backup_path(&app)?;
    match fs::read_to_string(&path) {
        Ok(content) => Ok(Some(ConfigBackup {
            path: path.display().to_string(),
            content,
        })),
        Err(exc) if exc.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(exc) => Err(format!("无法读取配置备份：{exc}")),
    }
}

fn verification_path(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("verifications.json"))
        .map_err(|exc| format!("无法确定配置目录：{exc}"))
}

fn read_verifications(app: &AppHandle) -> Result<VerificationStore, String> {
    let path = verification_path(app)?;
    match fs::read_to_string(&path) {
        // Verification results are derived cache; a malformed file should not block testing.
        Ok(raw) => Ok(serde_json::from_str::<VerificationStore>(&raw).unwrap_or_default()),
        Err(exc) if exc.kind() == std::io::ErrorKind::NotFound => {
            Ok(VerificationStore::default())
        }
        Err(exc) => Err(format!("无法读取验证记录：{exc}")),
    }
}

fn write_verifications(app: &AppHandle, store: &VerificationStore) -> Result<(), String> {
    let path = verification_path(app)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|exc| format!("无法创建配置目录：{exc}"))?;
    }
    let body = serde_json::to_string_pretty(store).map_err(|exc| exc.to_string())?;
    fs::write(&path, body).map_err(|exc| format!("无法保存验证记录：{exc}"))
}

fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

#[tauri::command]
fn load_verifications(app: AppHandle, config: AppConfig) -> Result<VerificationStore, String> {
    let mut store = read_verifications(&app)?;
    store.retain_matching(&config);
    Ok(store)
}

#[tauri::command]
fn save_verification(
    app: AppHandle,
    config: AppConfig,
    kind: String,
    ok: bool,
    detail: String,
) -> Result<VerificationRecord, String> {
    let record = VerificationRecord {
        fingerprint: config.provider_fingerprint(&kind)?,
        ok,
        detail,
        checked_at: now_ms(),
    };
    let mut store = read_verifications(&app)?;
    store.set(&kind, Some(record.clone()))?;
    write_verifications(&app, &store)?;
    Ok(record)
}

#[tauri::command]
fn clear_verification(app: AppHandle, kind: String) -> Result<(), String> {
    let mut store = read_verifications(&app)?;
    let had_record = store.get(&kind).is_some();
    store.set(&kind, None)?;
    if !had_record {
        return Ok(());
    }
    write_verifications(&app, &store)
}

fn ensure_api_key() -> Result<String, String> {
    if let Some(existing) = secrets::load_secret(TARGET_API_KEY)? {
        let trimmed = existing.trim();
        if !trimmed.is_empty() {
            return Ok(trimmed.to_string());
        }
    }
    let key = secrets::generate_api_key()?;
    secrets::store_secret(TARGET_API_KEY, &key)?;
    Ok(key)
}

#[tauri::command]
fn get_api_key() -> Result<String, String> {
    Ok(secrets::load_secret(TARGET_API_KEY)?.unwrap_or_default())
}

#[tauri::command]
fn regenerate_api_key(state: State<'_, ServiceManager>) -> Result<String, String> {
    let old_key = secrets::load_secret(TARGET_API_KEY)?.unwrap_or_default();
    let new_key = secrets::generate_api_key()?;
    state.update_running_api_key(&new_key)?;
    if let Err(exc) = secrets::store_secret(TARGET_API_KEY, &new_key) {
        if !old_key.is_empty() {
            let _ = state.update_running_api_key(&old_key);
        }
        return Err(exc);
    }
    Ok(new_key)
}

#[tauri::command]
fn start_service(
    app: AppHandle,
    state: State<'_, ServiceManager>,
    config: AppConfig,
) -> Result<ServiceSnapshot, String> {
    let result = (|| -> Result<ServiceSnapshot, String> {
        config.validate()?;
        persist_config(&app, &config)?;
        let api_key = ensure_api_key()?;
        state.start(&app, &config, &api_key)
    })();
    if let Err(exc) = &result {
        state.record_failure(exc);
    }
    result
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
fn clear_logs(state: State<'_, ServiceManager>) -> ServiceSnapshot {
    state.clear_logs();
    state.snapshot()
}

#[tauri::command]
fn quit_app(app: AppHandle, state: State<'_, ServiceManager>) {
    state.stop();
    app.exit(0);
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[tauri::command]
async fn test_provider(
    config: AppConfig,
    kind: String,
) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || providers::test_provider(&config, &kind))
        .await
        .map_err(|exc| format!("连通性测试执行失败：{exc}"))?
}

#[tauri::command]
fn open_target(state: State<'_, ServiceManager>, target: String) -> Result<(), String> {
    let snapshot = state.snapshot();
    if snapshot.port == 0 || matches!(snapshot.state.as_str(), "stopped" | "starting" | "failed") {
        return Err("服务尚未启动或仍在启动中".into());
    }
    let url = match target.as_str() {
        "kb" => format!("{}/", snapshot.api_base),
        "eval" => format!("{}/eval/", snapshot.api_base),
        "docs" => format!("{}/docs", snapshot.api_base),
        _ => return Err(format!("未知的打开目标：{target}")),
    };
    open_in_browser(&url)
}

#[tauri::command]
fn open_data_dir(app: AppHandle, data_dir: String) -> Result<(), String> {
    let raw = data_dir.trim();
    let path = if raw.is_empty() {
        default_data_dir_path(&app)?
    } else {
        PathBuf::from(raw)
    };
    fs::create_dir_all(&path).map_err(|exc| format!("无法创建数据目录 {}：{exc}", path.display()))?;
    open_in_file_manager(&path)
}

fn open_in_file_manager(path: &std::path::Path) -> Result<(), String> {
    #[cfg(windows)]
    {
        std::process::Command::new("explorer")
            .arg(path)
            .spawn()
            .map(|_| ())
            .map_err(|exc| format!("无法打开目录：{exc}"))
    }
    #[cfg(not(windows))]
    {
        let program = if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
        std::process::Command::new(program)
            .arg(path)
            .spawn()
            .map(|_| ())
            .map_err(|exc| format!("无法打开目录：{exc}"))
    }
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
        .plugin(tauri_plugin_dialog::init())
        .manage(ServiceManager::new())
        .invoke_handler(tauri::generate_handler![
            load_config,
            save_config,
            reset_config,
            open_config_dir,
            read_config_backup,
            load_verifications,
            save_verification,
            clear_verification,
            get_api_key,
            regenerate_api_key,
            start_service,
            stop_service,
            get_status,
            clear_logs,
            quit_app,
            test_provider,
            open_target,
            open_data_dir,
            default_data_dir
        ])
        .setup(|app| {
            let log_file = app
                .path()
                .app_local_data_dir()
                .map(|dir| dir.join("logs").join("service.log"));
            if let Ok(path) = log_file {
                app.state::<ServiceManager>().set_log_file(path);
            }
            let show_item = MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "停止服务并退出", true, None::<&str>)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let tray_menu = Menu::with_items(app, &[&show_item, &separator, &quit_item])?;
            let mut tray_builder = TrayIconBuilder::new()
                .menu(&tray_menu)
                .show_menu_on_left_click(false)
                .show_menu_on_right_click(true)
                .tooltip("灯翎 Lamplume · 单击显示窗口，右键打开菜单")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main_window(app),
                    "quit" => {
                        app.state::<ServiceManager>().stop();
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            tray_builder.build(app)?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Lamplume desktop")
        .run(|app_handle, event| {
            if let RunEvent::Exit = event {
                app_handle.state::<ServiceManager>().stop();
            }
        });
}

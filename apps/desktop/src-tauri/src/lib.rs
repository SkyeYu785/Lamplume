mod config;
mod http;
mod job;
mod providers;
mod secrets;
mod service;

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use serde::Serialize;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State};

use config::{AppConfig, VerificationRecord, VerificationStore};
use secrets::{TARGET_API_KEY, TARGET_EMBEDDING, TARGET_LLM, TARGET_RERANK};
use service::{PendingRestart, ServiceManager, ServiceSnapshot};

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

fn record_verification(
    app: &AppHandle,
    config: &AppConfig,
    kind: &str,
    ok: bool,
    detail: String,
    meta: Option<serde_json::Value>,
) -> Result<VerificationRecord, String> {
    let record = VerificationRecord {
        fingerprint: config.provider_fingerprint(kind)?,
        ok,
        detail,
        checked_at: now_ms(),
        meta,
    };
    let mut store = read_verifications(app)?;
    store.set(kind, Some(record.clone()))?;
    write_verifications(app, &store)?;
    Ok(record)
}

#[tauri::command]
fn save_verification(
    app: AppHandle,
    config: AppConfig,
    kind: String,
    ok: bool,
    detail: String,
    meta: Option<serde_json::Value>,
) -> Result<VerificationRecord, String> {
    record_verification(&app, &config, &kind, ok, detail, meta)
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

/// Tracks the in-flight launch so the UI can cancel a slow embedding probe.
#[derive(Default)]
struct StartControl {
    active: Mutex<Option<(String, Arc<AtomicBool>)>>,
}

impl StartControl {
    fn begin(&self, id: &str) -> Arc<AtomicBool> {
        let token = Arc::new(AtomicBool::new(false));
        let mut active = self.active.lock().unwrap();
        if let Some((_, previous)) = active.as_ref() {
            previous.store(true, Ordering::SeqCst);
        }
        *active = Some((id.to_string(), token.clone()));
        token
    }

    fn cancel(&self, id: &str) -> bool {
        let active = self.active.lock().unwrap();
        match active.as_ref() {
            Some((current, token)) if current == id => {
                token.store(true, Ordering::SeqCst);
                true
            }
            _ => false,
        }
    }

    fn finish(&self, id: &str) {
        let mut active = self.active.lock().unwrap();
        if active
            .as_ref()
            .map(|(current, _)| current == id)
            .unwrap_or(false)
        {
            active.take();
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct StartServiceError {
    kind: String,
    message: String,
    detail: String,
}

impl StartServiceError {
    fn start_failed(message: String) -> Self {
        Self {
            kind: "start_failed".into(),
            message,
            detail: String::new(),
        }
    }

    fn embedding_unavailable(detail: String) -> Self {
        // Provider 探针自带“embedding 不可用：”前缀，这里去掉后统一由错误标题表达，
        // 避免出现 “Embedding 服务不可用：embedding 不可用：HTTP 404 …” 的重复提示。
        let detail = detail
            .strip_prefix("embedding 不可用：")
            .or_else(|| detail.strip_prefix("Embedding 不可用："))
            .unwrap_or(&detail)
            .to_string();
        Self {
            kind: "embedding_unavailable".into(),
            message: format!("Embedding 服务不可用（{detail}）"),
            detail,
        }
    }

    fn cancelled() -> Self {
        Self {
            kind: "cancelled".into(),
            message: "已取消启动".into(),
            detail: String::new(),
        }
    }
}

#[tauri::command]
fn cancel_start(control: State<'_, StartControl>, operation_id: String) -> bool {
    control.cancel(&operation_id)
}

#[tauri::command]
async fn start_service(
    app: AppHandle,
    config: AppConfig,
    skip_embedding_check: bool,
    operation_id: String,
) -> Result<ServiceSnapshot, StartServiceError> {
    let cancelled = app.state::<StartControl>().begin(&operation_id);
    let app_for_probe = app.clone();
    let config_for_probe = config.clone();
    let cancelled_for_probe = cancelled.clone();
    let prepared = tauri::async_runtime::spawn_blocking(
        move || -> Result<(String, Option<serde_json::Value>), StartServiceError> {
            config_for_probe
                .validate()
                .map_err(StartServiceError::start_failed)?;
            persist_config(&app_for_probe, &config_for_probe)
                .map_err(StartServiceError::start_failed)?;
            let api_key = ensure_api_key().map_err(StartServiceError::start_failed)?;
            if skip_embedding_check {
                return Ok((api_key, None));
            }
            if cancelled_for_probe.load(Ordering::SeqCst) {
                return Err(StartServiceError::cancelled());
            }
            // The persisted verification record is only a cached connectivity
            // test from the config page.  The embedding endpoint can become
            // unavailable at any time, so every launch/restart must probe it
            // again instead of trusting the previous result.
            let probe = providers::preflight_embedding(&config_for_probe);
            if cancelled_for_probe.load(Ordering::SeqCst) {
                return Err(StartServiceError::cancelled());
            }
            match probe {
                Ok(meta) => {
                    let _ = record_verification(
                        &app_for_probe,
                        &config_for_probe,
                        "embedding",
                        true,
                        String::new(),
                        Some(meta.clone()),
                    );
                    Ok((api_key, Some(meta)))
                }
                Err(detail) => {
                    let _ = record_verification(
                        &app_for_probe,
                        &config_for_probe,
                        "embedding",
                        false,
                        detail.clone(),
                        None,
                    );
                    Err(StartServiceError::embedding_unavailable(detail))
                }
            }
        },
    )
    .await;
    app.state::<StartControl>().finish(&operation_id);

    let (api_key, _probe_meta) = match prepared {
        Ok(Ok(value)) => value,
        Ok(Err(exc)) => {
            if exc.kind != "cancelled" {
                app.state::<ServiceManager>().record_failure(&exc.message);
            }
            return Err(exc);
        }
        Err(exc) => {
            let exc = StartServiceError::start_failed(format!("启动任务执行失败：{exc}"));
            app.state::<ServiceManager>().record_failure(&exc.message);
            return Err(exc);
        }
    };
    if cancelled.load(Ordering::SeqCst) {
        return Err(StartServiceError::cancelled());
    }
    match app
        .state::<ServiceManager>()
        .start(&app, &config, &api_key)
    {
        Ok(snapshot) => Ok(snapshot),
        Err(message) => {
            let exc = StartServiceError::start_failed(message);
            app.state::<ServiceManager>().record_failure(&exc.message);
            Err(exc)
        }
    }
}

#[tauri::command]
fn pending_restart(state: State<'_, ServiceManager>, config: AppConfig) -> PendingRestart {
    state.pending_restart(&config)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ProviderHealthEntry {
    ok: bool,
    detail: String,
    meta: Option<serde_json::Value>,
}

impl ProviderHealthEntry {
    fn failed(detail: impl Into<String>) -> Self {
        Self {
            ok: false,
            detail: detail.into(),
            meta: None,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeProviderHealth {
    embedding: ProviderHealthEntry,
    rerank: Option<ProviderHealthEntry>,
    llm: Option<ProviderHealthEntry>,
}

fn strip_probe_prefix(detail: &str, kind: &str) -> String {
    let stripped = match kind {
        "embedding" => detail.strip_prefix("embedding 不可用："),
        "rerank" => detail.strip_prefix("rerank 不可用："),
        "llm" => detail.strip_prefix("LLM 调用失败："),
        _ => None,
    };
    stripped.unwrap_or(detail).to_string()
}

fn runtime_provider_entry(config: &AppConfig, kind: &str) -> ProviderHealthEntry {
    match providers::probe_provider(config, kind) {
        Ok(meta) => ProviderHealthEntry {
            ok: true,
            detail: String::new(),
            meta: Some(meta),
        },
        Err(detail) => ProviderHealthEntry::failed(strip_probe_prefix(&detail, kind)),
    }
}

fn join_health(
    handle: std::thread::ScopedJoinHandle<'_, ProviderHealthEntry>,
) -> ProviderHealthEntry {
    handle
        .join()
        .unwrap_or_else(|_| ProviderHealthEntry::failed("模型检测线程异常"))
}

/// Probe every provider the running child was configured with.  The checks
/// use the running config (not unsaved edits) and run in parallel so a dead
/// provider does not multiply the timeout.
#[tauri::command]
async fn check_runtime_providers(app: AppHandle) -> Result<RuntimeProviderHealth, String> {
    let running = {
        let state = app.state::<ServiceManager>();
        let snapshot = state.snapshot();
        if !matches!(snapshot.state.as_str(), "ready" | "not_ready") {
            return Err("服务未在运行，无法检测模型状态".into());
        }
        state
            .running_config()
            .ok_or_else(|| "无法读取运行中的模型配置".to_string())?
    };
    tauri::async_runtime::spawn_blocking(move || {
        std::thread::scope(|scope| {
            let embedding = scope.spawn(|| runtime_provider_entry(&running, "embedding"));
            let rerank = running
                .rerank_enabled
                .then(|| scope.spawn(|| runtime_provider_entry(&running, "rerank")));
            let llm = (!running.llm_base_url.trim().is_empty()
                && !running.llm_model.trim().is_empty())
            .then(|| scope.spawn(|| runtime_provider_entry(&running, "llm")));
            RuntimeProviderHealth {
                embedding: join_health(embedding),
                rerank: rerank.map(join_health),
                llm: llm.map(join_health),
            }
        })
    })
    .await
    .map_err(|exc| format!("模型健康检测执行失败：{exc}"))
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

/// Reveal the window once the frontend has committed its first screen, avoiding
/// a blank white native window while WebView2 is still starting up.
#[tauri::command]
fn notify_ui_ready(app: AppHandle) {
    show_main_window(&app);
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
        .manage(StartControl::default())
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
            cancel_start,
            pending_restart,
            check_runtime_providers,
            stop_service,
            get_status,
            clear_logs,
            quit_app,
            test_provider,
            open_target,
            open_data_dir,
            default_data_dir,
            notify_ui_ready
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
            // Safety net: if the frontend never reports ready (e.g. script
            // error), reveal the hidden window anyway instead of leaving the
            // app invisible except for its tray icon.  Keep this well above
            // cold WebView2 / dev-server startup time: showing the window
            // before the first React frame reintroduces the blank white screen.
            let fallback = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs(30));
                if let Some(window) = fallback.get_webview_window("main") {
                    if !window.is_visible().unwrap_or(false) {
                        show_main_window(&fallback);
                    }
                }
            });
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn start_control_cancels_only_the_active_operation() {
        let control = StartControl::default();
        let first = control.begin("op-1");
        assert!(!control.cancel("unknown"));
        assert!(control.cancel("op-1"));
        assert!(first.load(Ordering::SeqCst));

        control.finish("op-1");
        assert!(!control.cancel("op-1"));

        let second = control.begin("op-2");
        let third = control.begin("op-3");
        // A newer launch supersedes and cancels the older in-flight probe.
        assert!(second.load(Ordering::SeqCst));
        assert!(!third.load(Ordering::SeqCst));
        // A stale finish must not clear the newer operation.
        control.finish("op-2");
        assert!(control.cancel("op-3"));
        assert!(third.load(Ordering::SeqCst));
        control.finish("op-3");
        assert!(!control.cancel("op-3"));
    }
}

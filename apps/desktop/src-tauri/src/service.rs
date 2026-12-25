use std::collections::VecDeque;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, UdpSocket};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Manager};

use crate::config::AppConfig;
use crate::http;
use crate::job::JobHandle;
use crate::secrets;

const MAX_LOGS: usize = 800;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Sanitized provider settings the running child was launched with.  API keys
/// are deliberately omitted; pending changes are detected by fingerprint.
#[derive(Clone, Serialize)]
pub struct RunningConfigSummary {
    pub embedding_base_url: String,
    pub embedding_model: String,
    pub rerank_enabled: bool,
    pub rerank_base_url: String,
    pub rerank_path: String,
    pub rerank_model: String,
    pub llm_base_url: String,
    pub llm_model: String,
}

impl From<&AppConfig> for RunningConfigSummary {
    fn from(config: &AppConfig) -> Self {
        Self {
            embedding_base_url: config.embedding_base_url.trim().to_string(),
            embedding_model: config.embedding_model.trim().to_string(),
            rerank_enabled: config.rerank_enabled,
            rerank_base_url: config.rerank_base_url.trim().to_string(),
            rerank_path: config.rerank_path.trim().to_string(),
            rerank_model: config.rerank_model.trim().to_string(),
            llm_base_url: config.llm_base_url.trim().to_string(),
            llm_model: config.llm_model.trim().to_string(),
        }
    }
}

#[derive(Clone, Serialize)]
pub struct ServiceSnapshot {
    pub state: String,
    pub port: u16,
    pub api_base: String,
    pub allow_lan: bool,
    pub lan_base: String,
    pub detail: String,
    pub data_dir: String,
    pub running_config: Option<RunningConfigSummary>,
    pub logs: Vec<String>,
}

/// Which saved settings differ from the configuration the running child uses.
/// Changing any of these requires a restart to take effect.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PendingRestart {
    pub embedding: bool,
    pub rerank: bool,
    pub llm: bool,
    pub data_dir: bool,
    pub lan: bool,
}

pub fn pending_restart_between(running: Option<&AppConfig>, current: &AppConfig) -> PendingRestart {
    let Some(running) = running else {
        return PendingRestart::default();
    };
    let changed = |kind: &str| {
        running.provider_fingerprint(kind).ok() != current.provider_fingerprint(kind).ok()
    };
    PendingRestart {
        embedding: changed("embedding"),
        rerank: changed("rerank"),
        llm: changed("llm"),
        data_dir: !same_path(&running.data_dir, &current.data_dir),
        lan: running.allow_lan != current.allow_lan,
    }
}

fn same_path(a: &str, b: &str) -> bool {
    let normalize = |value: &str| {
        let cleaned = value.trim().replace('\\', "/");
        let cleaned = cleaned.trim_end_matches('/').to_string();
        if cfg!(windows) {
            cleaned.to_ascii_lowercase()
        } else {
            cleaned
        }
    };
    normalize(a) == normalize(b)
}

struct Status {
    state: String,
    port: u16,
    detail: String,
    data_dir: String,
    allow_lan: bool,
    lan_base: String,
}

pub struct ServiceManager {
    child: Mutex<Option<Child>>,
    job: Mutex<Option<JobHandle>>,
    status: Mutex<Status>,
    running_config: Mutex<Option<AppConfig>>,
    control_token: Mutex<String>,
    logs: Mutex<VecDeque<String>>,
    log_file: Mutex<Option<PathBuf>>,
    generation: AtomicU64,
}

impl ServiceManager {
    pub fn new() -> Self {
        Self {
            child: Mutex::new(None),
            job: Mutex::new(None),
            status: Mutex::new(Status {
                state: "stopped".into(),
                port: 0,
                detail: String::new(),
                data_dir: String::new(),
                allow_lan: false,
                lan_base: String::new(),
            }),
            running_config: Mutex::new(None),
            control_token: Mutex::new(String::new()),
            logs: Mutex::new(VecDeque::new()),
            log_file: Mutex::new(None),
            generation: AtomicU64::new(0),
        }
    }

    /// Attach a persistent log file and restore its most recent lines.
    pub fn set_log_file(&self, path: PathBuf) {
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let loaded = read_log_tail(&path, MAX_LOGS);
        if !loaded.is_empty() {
            let _ = fs::write(&path, format!("{}\n", loaded.join("\n")));
        }
        {
            let mut logs = self.logs.lock().unwrap();
            logs.clear();
            for line in loaded {
                logs.push_back(line);
            }
        }
        *self.log_file.lock().unwrap() = Some(path);
    }

    pub fn snapshot(&self) -> ServiceSnapshot {
        let running_config = self.running_config.lock().unwrap().clone();
        let status = self.status.lock().unwrap();
        let logs = self.logs.lock().unwrap();
        ServiceSnapshot {
            state: status.state.clone(),
            port: status.port,
            api_base: if status.port > 0 {
                format!("http://127.0.0.1:{}", status.port)
            } else {
                String::new()
            },
            allow_lan: status.allow_lan,
            lan_base: status.lan_base.clone(),
            detail: status.detail.clone(),
            data_dir: status.data_dir.clone(),
            running_config: running_config.as_ref().map(RunningConfigSummary::from),
            logs: logs.iter().cloned().collect(),
        }
    }

    fn set_status(&self, state: &str, port: u16, detail: String) {
        let mut status = self.status.lock().unwrap();
        status.state = state.to_string();
        status.port = port;
        status.detail = detail;
    }

    fn push_log(&self, line: String) {
        if let Some(path) = self.log_file.lock().unwrap().clone() {
            append_log_file(&path, &line);
        }
        let mut logs = self.logs.lock().unwrap();
        if logs.len() >= MAX_LOGS {
            logs.pop_front();
        }
        logs.push_back(line);
    }

    pub fn clear_logs(&self) {
        self.logs.lock().unwrap().clear();
        if let Some(path) = self.log_file.lock().unwrap().clone() {
            let _ = OpenOptions::new()
                .write(true)
                .truncate(true)
                .create(true)
                .open(path);
        }
    }

    /// Record a failed start attempt so the launch card and log file expose why.
    pub fn record_failure(&self, detail: &str) {
        self.push_log(format!("[error] {detail}"));
        let mut status = self.status.lock().unwrap();
        if !matches!(status.state.as_str(), "starting" | "ready" | "not_ready") {
            status.state = "failed".into();
            status.port = 0;
            status.detail = detail.to_string();
        }
    }

    pub fn stop(&self) {
        self.generation.fetch_add(1, Ordering::SeqCst);
        if let Some(job) = self.job.lock().unwrap().take() {
            job.terminate();
            // Dropping JobHandle closes it; KILL_ON_JOB_CLOSE reaps children.
        }
        if let Some(mut child) = self.child.lock().unwrap().take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        let data_dir = self.status.lock().unwrap().data_dir.clone();
        self.set_status("stopped", 0, String::new());
        let mut status = self.status.lock().unwrap();
        status.data_dir = data_dir;
        status.allow_lan = false;
        status.lan_base.clear();
        drop(status);
        self.running_config.lock().unwrap().take();
        self.control_token.lock().unwrap().clear();
    }

    /// Provider configuration the running child was actually started with.
    pub fn running_config(&self) -> Option<AppConfig> {
        self.running_config.lock().unwrap().clone()
    }

    /// Compare the saved configuration with the running child's configuration.
    /// Only an active child can have pending changes.
    pub fn pending_restart(&self, current: &AppConfig) -> PendingRestart {
        let active = {
            let status = self.status.lock().unwrap();
            matches!(status.state.as_str(), "starting" | "ready" | "not_ready")
        };
        if !active {
            return PendingRestart::default();
        }
        let running = self.running_config.lock().unwrap().clone();
        pending_restart_between(running.as_ref(), current)
    }

    pub fn start(
        &self,
        app: &AppHandle,
        config: &AppConfig,
        api_key: &str,
    ) -> Result<ServiceSnapshot, String> {
        config.validate()?;
        let python = resolve_python(app)?;
        let kb_web_dist = resolve_web_dist(app, "kb", "web-kb", "知识库/问答")?;
        let eval_web_dist = resolve_web_dist(app, "eval", "web-eval", "评测")?;
        let data_dir = resolve_data_dir(app, config)?;
        ensure_writable(&data_dir)?;

        // Stop the previous child first so a fixed port is released before probing it.
        self.stop();
        self.push_log(format!("--- 启动服务：{} ---", python.display()));
        let port = match resolve_port(config.allow_lan, config.port) {
            Ok(port) => port,
            Err(exc) => return Err(exc),
        };
        let host = listen_host(config.allow_lan);
        let lan_base = if config.allow_lan {
            detect_lan_ip().map(|ip| format!("http://{ip}:{port}"))
        } else {
            None
        };

        self.push_log(format!("kb web dist: {}", kb_web_dist.display()));
        self.push_log(format!("eval web dist: {}", eval_web_dist.display()));
        self.push_log(format!("data dir: {}", data_dir.display()));
        self.push_log(format!(
            "监听地址: {host}:{port}（{}）",
            if config.allow_lan { "局域网可访问" } else { "仅本机" }
        ));
        if let Some(base) = &lan_base {
            self.push_log(format!("局域网地址: {base}"));
        } else if config.allow_lan {
            self.push_log("[warn] 未检测到局域网 IPv4 地址，请用本机局域网 IP 访问".into());
        }

        let control_token = secrets::generate_control_token()?;
        let mut command = build_command(
            &python,
            &data_dir,
            &kb_web_dist,
            &eval_web_dist,
            config,
            port,
            api_key,
            &control_token,
        );
        command
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .stdin(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        #[cfg(unix)]
        {
            // Own process group so stop()/exit can kill the sidecar's children too.
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }

        let mut child = match command.spawn() {
            Ok(child) => child,
            Err(exc) => return Err(format!("无法启动内置 Python 运行时：{exc}")),
        };
        let pid = child.id();

        let job = match JobHandle::new() {
            Ok(job) => match job.assign(pid) {
                Ok(()) => Some(job),
                Err(exc) => {
                    self.push_log(format!("[warn] 进程清理句柄绑定失败：{exc}"));
                    None
                }
            },
            Err(exc) => {
                self.push_log(format!("[warn] 创建进程清理句柄失败：{exc}"));
                None
            }
        };
        self.push_log(format!("python pid={pid}"));

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();
        spawn_reader(app.clone(), stdout, "out");
        spawn_reader(app.clone(), stderr, "err");

        *self.child.lock().unwrap() = Some(child);
        *self.job.lock().unwrap() = job;
        *self.control_token.lock().unwrap() = control_token;
        {
            let mut status = self.status.lock().unwrap();
            status.data_dir = data_dir.display().to_string();
            status.allow_lan = config.allow_lan;
            status.lan_base = lan_base.unwrap_or_default();
        }
        *self.running_config.lock().unwrap() = Some(config.clone());
        self.set_status("starting", port, "正在启动内置 Python 服务...".into());

        let generation = self.generation.fetch_add(1, Ordering::SeqCst) + 1;
        let monitor_app = app.clone();
        thread::spawn(move || monitor(monitor_app, generation, port));
        Ok(self.snapshot())
    }

    pub fn update_running_api_key(&self, new_key: &str) -> Result<(), String> {
        let (port, token) = {
            let status = self.status.lock().unwrap();
            match status.state.as_str() {
                "starting" => {
                    return Err("服务正在启动，请等待启动完成后再重新生成 API Key".into());
                }
                "ready" | "not_ready" if status.port > 0 => {
                    (status.port, self.control_token.lock().unwrap().clone())
                }
                _ => return Ok(()),
            }
        };
        if token.is_empty() {
            return Err("服务控制令牌缺失，请重启服务后再试".into());
        }
        let body = serde_json::json!({ "api_key": new_key }).to_string();
        let (status, response) = http::post_json(
            port,
            "/internal/auth/key",
            "X-Lamplume-Control-Token",
            &token,
            &body,
            Duration::from_secs(5),
        )?;
        if status != 200 {
            return Err(format!(
                "更新运行中服务的 API Key 失败（HTTP {status}）：{response}"
            ));
        }
        Ok(())
    }
}

impl Drop for ServiceManager {
    fn drop(&mut self) {
        self.stop();
    }
}

fn build_command(
    python: &Path,
    data_dir: &Path,
    kb_web_dist: &Path,
    eval_web_dist: &Path,
    config: &AppConfig,
    port: u16,
    api_key: &str,
    control_token: &str,
) -> Command {
    let mut command = Command::new(python);
    command
        .arg("-B")
        .arg("-m")
        .arg("lamplume")
        .arg("--host")
        .arg(listen_host(config.allow_lan))
        .arg("--port")
        .arg(port.to_string())
        .arg("--data-dir")
        .arg(data_dir)
        .arg("--web-dist")
        .arg(kb_web_dist)
        .arg("--eval-web-dist")
        .arg(eval_web_dist)
        .arg("--log-level")
        .arg("info")
        .current_dir(data_dir);

    apply_provider_env(&mut command, config);
    command
        .env("LAMPLUME_VECTOR_STORE", "chroma")
        .env("LAMPLUME_CHROMA_PATH", "chroma")
        .env(
            "LAMPLUME_CORS_ORIGINS",
            format!("http://127.0.0.1:{port}"),
        )
        .env("LAMPLUME_API_KEY", api_key)
        .env("LAMPLUME_CONTROL_TOKEN", control_token);
    command
}

fn apply_provider_env(command: &mut Command, config: &AppConfig) {
    let rerank_path = if config.rerank_path.trim().is_empty() {
        "/rerank"
    } else {
        config.rerank_path.trim()
    };
    command
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("LAMPLUME_EMBEDDING_PROVIDER", "openai")
        .env(
            "LAMPLUME_EMBEDDING_BASE_URL",
            config.embedding_base_url.trim(),
        )
        .env("LAMPLUME_EMBEDDING_MODEL", config.embedding_model.trim())
        .env(
            "LAMPLUME_EMBEDDING_API_KEY",
            config.embedding_api_key.trim(),
        )
        .env(
            "LAMPLUME_RERANK_PROVIDER",
            if config.rerank_enabled { "http" } else { "none" },
        )
        .env("LAMPLUME_RERANK_BASE_URL", config.rerank_base_url.trim())
        .env("LAMPLUME_RERANK_PATH", rerank_path)
        .env("LAMPLUME_RERANK_MODEL", config.rerank_model.trim())
        .env("LAMPLUME_RERANK_API_KEY", config.rerank_api_key.trim())
        .env("LAMPLUME_LLM_BASE_URL", config.llm_base_url.trim())
        .env("LAMPLUME_LLM_MODEL", config.llm_model.trim())
        .env("LAMPLUME_LLM_API_KEY", config.llm_api_key.trim());
}

fn append_log_file(path: &Path, line: &str) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

fn read_log_tail(path: &Path, max_lines: usize) -> Vec<String> {
    let Ok(raw) = fs::read_to_string(path) else {
        return Vec::new();
    };
    let lines: Vec<String> = raw.lines().map(str::to_string).collect();
    let skip = lines.len().saturating_sub(max_lines);
    lines[skip..].to_vec()
}

fn describe_not_ready(code: u16, body: &str) -> String {
    if let Ok(payload) = serde_json::from_str::<serde_json::Value>(body) {
        if let Some(checks) = payload.get("checks").and_then(|value| value.as_object()) {
            let labels: Vec<&str> = [
                ("database", "数据库"),
                ("vector_store", "向量库"),
                ("embedding", "Embedding"),
            ]
            .iter()
            .filter_map(|(key, label)| match checks.get(*key).and_then(|value| value.as_bool()) {
                Some(false) => Some(*label),
                _ => None,
            })
            .collect();
            if !labels.is_empty() {
                return format!("服务尚未就绪（HTTP {code}）：{} 未就绪", labels.join("/"));
            }
        }
    }
    format!("服务尚未就绪（HTTP {code}）：{body}")
}

fn spawn_reader<R: Read + Send + 'static>(app: AppHandle, reader: Option<R>, label: &'static str) {
    let Some(reader) = reader else { return };
    thread::spawn(move || {
        let state = app.state::<ServiceManager>();
        for line in BufReader::new(reader).lines().map_while(Result::ok) {
            state.push_log(format!("[{label}] {line}"));
        }
    });
}

fn monitor(app: AppHandle, generation: u64, port: u16) {
    let state = app.state::<ServiceManager>();
    let started = Instant::now();
    let mut live = false;
    let mut ready = false;
    let mut last_detail = String::new();

    loop {
        if state.generation.load(Ordering::SeqCst) != generation {
            return;
        }

        let exited = {
            let mut guard = state.child.lock().unwrap();
            match guard.as_mut() {
                Some(child) => match child.try_wait() {
                    Ok(Some(status)) => Some(status.to_string()),
                    Ok(None) => None,
                    Err(exc) => Some(format!("无法获取进程状态：{exc}")),
                },
                None => Some("进程句柄已丢失".into()),
            }
        };
        if let Some(reason) = exited {
            if state.generation.load(Ordering::SeqCst) == generation {
                state.push_log(format!("[error] 服务进程退出：{reason}"));
                state.set_status("failed", port, format!("服务进程已退出（{reason}）"));
                state.running_config.lock().unwrap().take();
            }
            return;
        }

        if !live {
            if let Ok((code, _)) = http::request(
                port,
                "GET",
                "/health/live",
                Duration::from_millis(900),
            ) {
                if code == 200 {
                    live = true;
                    state.set_status("starting", port, "进程已启动，等待数据库与向量库就绪...".into());
                }
            }
            if started.elapsed() > Duration::from_secs(75) {
                let detail = "启动超时：75 秒内未收到 /health/live 响应".to_string();
                state.push_log(format!("[error] {detail}"));
                state.set_status("failed", port, detail);
                state.running_config.lock().unwrap().take();
                return;
            }
        } else if !ready {
            match http::request(port, "GET", "/health/ready", Duration::from_secs(5)) {
                Ok((200, _)) => {
                    ready = true;
                    state.set_status("ready", port, "服务已就绪".into());
                    state.push_log(format!(
                        "[launcher] ready in {} ms",
                        started.elapsed().as_millis()
                    ));
                }
                Ok((code, body)) => {
                    let detail = describe_not_ready(code, &body);
                    if detail != last_detail {
                        last_detail = detail.clone();
                        state.set_status("not_ready", port, detail);
                    }
                }
                Err(_) => {}
            }
            if started.elapsed() > Duration::from_secs(120) {
                let detail = "服务未在 120 秒内就绪".to_string();
                state.push_log(format!("[error] {detail}"));
                state.set_status("failed", port, detail);
                state.running_config.lock().unwrap().take();
                return;
            }
        }

        thread::sleep(Duration::from_millis(if ready { 700 } else { 200 }));
    }
}

fn runtime_python_relpath() -> PathBuf {
    if cfg!(windows) {
        PathBuf::from("runtime").join("python.exe")
    } else {
        PathBuf::from("runtime").join("bin").join("python3")
    }
}

fn resolve_python(app: &AppHandle) -> Result<PathBuf, String> {
    let mut candidates = Vec::new();
    if let Ok(override_path) = std::env::var("LAMPLUME_PYTHON") {
        let trimmed = override_path.trim();
        if !trimmed.is_empty() {
            candidates.push(PathBuf::from(trimmed));
        }
    }

    let desktop_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..");
    let repo_root = desktop_root.join("..").join("..");
    let runtime_python = runtime_python_relpath();

    if cfg!(debug_assertions) {
        // 开发环境只用仓库虚拟环境 / PATH，避免误用打包产物 runtime/。
        push_venv_candidates(&mut candidates, &repo_root);
    } else {
        // 发布环境使用随安装包内置的 Python 运行时。
        if let Ok(dir) = app.path().resource_dir() {
            candidates.push(dir.join(&runtime_python));
            candidates.push(dir.join("resources").join(&runtime_python));
        }
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                candidates.push(dir.join(&runtime_python));
                candidates.push(dir.join("resources").join(&runtime_python));
            }
        }
        candidates.push(desktop_root.join(&runtime_python));
    }

    if let Some(path) = candidates.iter().find(|path| path.is_file()) {
        return Ok(path.clone());
    }

    if cfg!(debug_assertions) {
        let path_python = if cfg!(windows) { "python.exe" } else { "python3" };
        if Command::new(path_python)
            .arg("--version")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok()
        {
            return Ok(PathBuf::from(path_python));
        }
    }

    let hint = if cfg!(debug_assertions) {
        "请在仓库根目录创建 .venv 开发环境，或通过 LAMPLUME_PYTHON 指定解释器"
    } else {
        "请先运行 apps/backend/scripts/build_runtime.py 构建内置运行时"
    };
    Err(format!(
        "找不到可用的 Python 运行时（已检查：{}）。{hint}",
        candidates
            .iter()
            .map(|path| path.display().to_string())
            .collect::<Vec<_>>()
            .join("；")
    ))
}

fn push_venv_candidates(candidates: &mut Vec<PathBuf>, repo_root: &Path) {
    if cfg!(windows) {
        candidates.push(repo_root.join(".venv").join("Scripts").join("python.exe"));
    } else {
        candidates.push(repo_root.join(".venv").join("bin").join("python3"));
        candidates.push(repo_root.join(".venv").join("bin").join("python"));
    }
}

fn resolve_web_dist(
    app: &AppHandle,
    resource_name: &str,
    dev_app: &str,
    label: &str,
) -> Result<PathBuf, String> {
    let mut candidates = Vec::new();
    let apps_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..");
    let dev_dist = apps_root.join(dev_app).join("dist");
    if cfg!(debug_assertions) {
        // 开发环境优先使用仓库内最新构建产物，避免误用 target/debug 下旧的资源副本。
        candidates.push(dev_dist.clone());
    }
    if let Ok(dir) = app.path().resource_dir() {
        candidates.push(dir.join("web").join(resource_name));
        candidates.push(dir.join("resources").join("web").join(resource_name));
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("web").join(resource_name));
            candidates.push(dir.join("resources").join("web").join(resource_name));
        }
    }
    if !cfg!(debug_assertions) {
        candidates.push(dev_dist);
    }
    candidates
        .iter()
        .find(|path| path.join("index.html").is_file())
        .cloned()
        .ok_or_else(|| {
            format!(
                "找不到{label}页面产物（apps/{dev_app}/dist）。请先在仓库根目录运行 npm run build"
            )
        })
}

fn resolve_data_dir(app: &AppHandle, config: &AppConfig) -> Result<PathBuf, String> {
    let raw = config.data_dir.trim();
    if !raw.is_empty() {
        return Ok(PathBuf::from(raw));
    }
    app.path()
        .app_local_data_dir()
        .map(|dir| dir.join("data"))
        .map_err(|exc| format!("无法确定数据目录：{exc}"))
}

fn ensure_writable(data_dir: &Path) -> Result<(), String> {
    fs::create_dir_all(data_dir).map_err(|exc| format!("无法创建数据目录 {}：{exc}", data_dir.display()))?;
    let probe = data_dir.join(".lamplume-write-test");
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(&probe)
        .map_err(|exc| format!("数据目录不可写 {}：{exc}", data_dir.display()))?;
    let _ = fs::remove_file(&probe);
    Ok(())
}

fn listen_host(allow_lan: bool) -> &'static str {
    if allow_lan {
        "0.0.0.0"
    } else {
        "127.0.0.1"
    }
}

fn detect_lan_ip() -> Option<String> {
    for target in ["8.8.8.8:80", "1.1.1.1:80", "192.168.1.1:80", "10.0.0.1:80"] {
        let Ok(socket) = UdpSocket::bind("0.0.0.0:0") else {
            continue;
        };
        if socket.connect(target).is_err() {
            continue;
        }
        let Ok(addr) = socket.local_addr() else {
            continue;
        };
        let ip = addr.ip();
        if !ip.is_loopback() && !ip.is_unspecified() {
            return Some(ip.to_string());
        }
    }
    None
}

const PORT_RETRY_ATTEMPTS: u32 = 20;
const PORT_RETRY_INTERVAL: Duration = Duration::from_millis(100);

fn resolve_port(allow_lan: bool, port: u16) -> Result<u16, String> {
    resolve_port_with(allow_lan, port, PORT_RETRY_ATTEMPTS, PORT_RETRY_INTERVAL)
}

fn resolve_port_with(
    allow_lan: bool,
    port: u16,
    attempts: u32,
    interval: Duration,
) -> Result<u16, String> {
    let host = listen_host(allow_lan);
    let mut last_error = String::new();
    for attempt in 0..attempts.max(1) {
        match TcpListener::bind((host, port)) {
            Ok(listener) => {
                drop(listener);
                return Ok(port);
            }
            Err(exc) => last_error = exc.to_string(),
        }
        // On Windows the killed child's socket may take a moment to be released.
        if attempt + 1 < attempts {
            thread::sleep(interval);
        }
    }
    Err(format!(
        "端口 {port} 无法监听（{last_error}），可能已被其他程序占用。请关闭占用该端口的程序，或在 config.json 中修改 port 后重试"
    ))
}

#[cfg(test)]
mod tests {
    use super::{
        describe_not_ready, listen_host, pending_restart_between, resolve_port,
        resolve_port_with, PendingRestart,
    };
    use crate::config::AppConfig;
    use std::net::TcpListener;
    use std::thread;
    use std::time::Duration;

    #[test]
    fn pending_restart_tracks_provider_and_runtime_changes() {
        let running = AppConfig {
            embedding_base_url: "http://127.0.0.1:11434/v1".into(),
            embedding_model: "bge-m3".into(),
            embedding_api_key: "key".into(),
            data_dir: "C:/data".into(),
            ..AppConfig::default()
        };
        assert_eq!(
            pending_restart_between(Some(&running), &running),
            PendingRestart::default()
        );
        assert_eq!(pending_restart_between(None, &running), PendingRestart::default());

        let mut edited = running.clone();
        edited.embedding_model = "other-model".into();
        let pending = pending_restart_between(Some(&running), &edited);
        assert!(pending.embedding);
        assert!(!pending.rerank && !pending.llm && !pending.data_dir && !pending.lan);

        let mut key_changed = running.clone();
        key_changed.embedding_api_key = "new-key".into();
        assert!(pending_restart_between(Some(&running), &key_changed).embedding);

        let mut runtime_changed = running.clone();
        runtime_changed.data_dir = "C:\\data\\".into();
        runtime_changed.allow_lan = true;
        let pending = pending_restart_between(Some(&running), &runtime_changed);
        assert!(!pending.data_dir);
        assert!(pending.lan);
    }

    #[test]
    fn listen_host_switches_between_loopback_and_all_interfaces() {
        assert_eq!(listen_host(false), "127.0.0.1");
        assert_eq!(listen_host(true), "0.0.0.0");
    }

    #[test]
    fn resolve_port_keeps_configured_port_when_free() {
        let probe = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = probe.local_addr().unwrap().port();
        drop(probe);
        assert_eq!(resolve_port(false, port).unwrap(), port);
    }

    #[test]
    fn resolve_port_rejects_occupied_port() {
        let occupied = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = occupied.local_addr().unwrap().port();
        let err = resolve_port_with(false, port, 1, Duration::ZERO).unwrap_err();
        assert!(err.contains(&port.to_string()));
        assert!(err.contains("config.json"));
        drop(occupied);
    }

    #[test]
    fn resolve_port_retries_until_released() {
        let holder = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = holder.local_addr().unwrap().port();
        let handle = thread::spawn(move || {
            thread::sleep(Duration::from_millis(120));
            drop(holder);
        });
        assert_eq!(
            resolve_port_with(false, port, 20, Duration::from_millis(50)).unwrap(),
            port
        );
        handle.join().unwrap();
    }

    #[test]
    fn describe_not_ready_translates_failed_checks() {
        let body = r#"{"status":"not_ready","checks":{"database":true,"vector_store":false,"embedding":false}}"#;
        assert_eq!(
            describe_not_ready(503, body),
            "服务尚未就绪（HTTP 503）：向量库/Embedding 未就绪"
        );
    }

    #[test]
    fn describe_not_ready_falls_back_to_raw_body() {
        assert_eq!(
            describe_not_ready(503, "plain text"),
            "服务尚未就绪（HTTP 503）：plain text"
        );
    }
}

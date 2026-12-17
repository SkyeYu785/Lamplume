use std::collections::VecDeque;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read};
use std::net::TcpListener;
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

const MAX_LOGS: usize = 800;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Clone, Serialize)]
pub struct ServiceSnapshot {
    pub state: String,
    pub port: u16,
    pub api_base: String,
    pub detail: String,
    pub data_dir: String,
    pub logs: Vec<String>,
}

struct Status {
    state: String,
    port: u16,
    detail: String,
    data_dir: String,
}

pub struct ServiceManager {
    child: Mutex<Option<Child>>,
    job: Mutex<Option<JobHandle>>,
    status: Mutex<Status>,
    logs: Mutex<VecDeque<String>>,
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
            }),
            logs: Mutex::new(VecDeque::new()),
            generation: AtomicU64::new(0),
        }
    }

    pub fn snapshot(&self) -> ServiceSnapshot {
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
            detail: status.detail.clone(),
            data_dir: status.data_dir.clone(),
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
        let mut logs = self.logs.lock().unwrap();
        if logs.len() >= MAX_LOGS {
            logs.pop_front();
        }
        logs.push_back(line);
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
        self.status.lock().unwrap().data_dir = data_dir;
    }

    pub fn start(&self, app: &AppHandle, config: &AppConfig) -> Result<ServiceSnapshot, String> {
        config.validate()?;
        let python = resolve_python(app)?;
        let kb_web_dist = resolve_web_dist(app, "kb", "web-kb", "知识库/问答")?;
        let eval_web_dist = resolve_web_dist(app, "eval", "web-eval", "评测")?;
        let data_dir = resolve_data_dir(app, config)?;
        ensure_writable(&data_dir)?;
        let port = pick_port()?;

        self.stop();
        self.push_log(format!("--- 启动服务：{} ---", python.display()));
        self.push_log(format!("kb web dist: {}", kb_web_dist.display()));
        self.push_log(format!("eval web dist: {}", eval_web_dist.display()));
        self.push_log(format!("data dir: {}", data_dir.display()));

        let mut command = build_command(
            &python,
            &data_dir,
            &kb_web_dist,
            &eval_web_dist,
            config,
            port,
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

        let mut child = command
            .spawn()
            .map_err(|exc| format!("无法启动内置 Python 运行时：{exc}"))?;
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
        {
            let mut status = self.status.lock().unwrap();
            status.data_dir = data_dir.display().to_string();
        }
        self.set_status("starting", port, "正在启动内置 Python 服务...".into());

        let generation = self.generation.fetch_add(1, Ordering::SeqCst) + 1;
        let monitor_app = app.clone();
        thread::spawn(move || monitor(monitor_app, generation, port));
        Ok(self.snapshot())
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
) -> Command {
    let mut command = Command::new(python);
    command
        .arg("-B")
        .arg("-m")
        .arg("lamplume")
        .arg("--host")
        .arg("127.0.0.1")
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

    if !config.enable_kb_console {
        command.arg("--no-kb-console");
    }
    if !config.enable_eval_console {
        command.arg("--no-eval-console");
    }

    let rerank_path = if config.rerank_path.trim().is_empty() {
        "/rerank"
    } else {
        config.rerank_path.trim()
    };
    command
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("LAMPLUME_VECTOR_STORE", "chroma")
        .env("LAMPLUME_CHROMA_PATH", "chroma")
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
        .env("LAMPLUME_LLM_API_KEY", config.llm_api_key.trim())
        .env(
            "LAMPLUME_CORS_ORIGINS",
            format!("http://127.0.0.1:{port}"),
        )
        // Phase 0 uses the deterministic mock LLM, which cannot generate a
        // valid eval dataset.  Phase 1+ can re-enable automatic generation.
        .env("LAMPLUME_EVAL_AUTO_GENERATE", "false");
    command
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
                state.push_log(format!("[launcher] 服务进程退出：{reason}"));
                state.set_status("failed", port, format!("服务进程已退出（{reason}）"));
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
                state.set_status("failed", port, "启动超时：75 秒内未收到 /health/live 响应".into());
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
                    let detail = format!("服务尚未就绪（HTTP {code}）：{body}");
                    if detail != last_detail {
                        last_detail = detail.clone();
                        state.set_status("not_ready", port, detail);
                    }
                }
                Err(_) => {}
            }
            if started.elapsed() > Duration::from_secs(120) {
                state.set_status("failed", port, "服务未在 120 秒内就绪".into());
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
    let apps_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..");
    candidates.push(apps_root.join(dev_app).join("dist"));
    candidates
        .iter()
        .find(|path| path.join("index.html").is_file())
        .cloned()
        .ok_or_else(|| {
            format!(
                "找不到{label}控制台产物（apps/{dev_app}/dist）。请先在仓库根目录运行 npm run build"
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

fn pick_port() -> Result<u16, String> {
    let listener = TcpListener::bind(("127.0.0.1", 0))
        .map_err(|exc| format!("无法分配本地端口：{exc}"))?;
    let port = listener
        .local_addr()
        .map_err(|exc| format!("无法读取本地端口：{exc}"))?
        .port();
    Ok(port)
}

pub fn service_request(
    state: &ServiceManager,
    method: &str,
    path: &str,
    timeout: Duration,
) -> Result<(u16, String), String> {
    let snapshot = state.snapshot();
    if snapshot.port == 0 || matches!(snapshot.state.as_str(), "stopped" | "starting" | "failed") {
        return Err("服务尚未就绪，请等待状态变为 ready".into());
    }
    http::request(snapshot.port, method, path, timeout)
}

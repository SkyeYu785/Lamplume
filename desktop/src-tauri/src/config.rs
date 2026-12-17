use serde::{Deserialize, Serialize};

/// Desktop configuration for the Phase 0 launcher.
///
/// Phase 0 stores API keys in the JSON config file for convenience.  Phase 4
/// replaces this with the Windows credential store; the Python process only
/// ever receives the keys through environment variables.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct AppConfig {
    pub embedding_base_url: String,
    pub embedding_model: String,
    pub embedding_api_key: String,
    pub rerank_enabled: bool,
    pub rerank_base_url: String,
    pub rerank_path: String,
    pub rerank_model: String,
    pub rerank_api_key: String,
    pub llm_base_url: String,
    pub llm_model: String,
    pub llm_api_key: String,
    pub enable_kb_console: bool,
    pub enable_eval_console: bool,
    /// Empty means `<app local data dir>/data`.
    pub data_dir: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        // Phase 0 spike defaults point at scripts/mock_embedding_server.py.
        // Real users replace these with their own OpenAI-compatible services.
        Self {
            embedding_base_url: "http://127.0.0.1:18081/v1".into(),
            embedding_model: "mock-embedding".into(),
            embedding_api_key: String::new(),
            rerank_enabled: true,
            rerank_base_url: "http://127.0.0.1:18081/v1".into(),
            rerank_path: "/rerank".into(),
            rerank_model: "mock-rerank".into(),
            rerank_api_key: String::new(),
            llm_base_url: "http://127.0.0.1:18081/v1".into(),
            llm_model: "mock-llm".into(),
            llm_api_key: String::new(),
            enable_kb_console: true,
            enable_eval_console: true,
            data_dir: String::new(),
        }
    }
}

impl AppConfig {
    pub fn validate(&self) -> Result<(), String> {
        if self.embedding_base_url.trim().is_empty() || self.embedding_model.trim().is_empty() {
            return Err("未配置 embedding：请填写 Base URL 与模型名后再启动".into());
        }
        if !self.embedding_base_url.trim().starts_with("http://")
            && !self.embedding_base_url.trim().starts_with("https://")
        {
            return Err("Embedding Base URL 必须以 http:// 或 https:// 开头".into());
        }
        if self.rerank_enabled
            && (self.rerank_base_url.trim().is_empty() || self.rerank_model.trim().is_empty())
        {
            return Err("已开启 rerank，但未填写 Base URL 或模型名".into());
        }
        if !self.llm_base_url.trim().is_empty() && !self.llm_base_url.trim().starts_with("http") {
            return Err("LLM Base URL 必须以 http:// 或 https:// 开头".into());
        }
        Ok(())
    }
}

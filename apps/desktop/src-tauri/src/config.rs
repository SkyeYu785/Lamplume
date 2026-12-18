use serde::{Deserialize, Serialize};

/// Desktop configuration.
///
/// Non-secret settings live in ``config.json``.  API keys are stored in the
/// system credential store (Windows Credential Manager / macOS Keychain, see
/// ``secrets.rs``) and only ever reach the Python service through environment
/// variables at launch.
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
    /// Allow other devices on the LAN to reach the local service (binds 0.0.0.0).
    pub allow_lan: bool,
    /// Empty means `<app local data dir>/data`.
    pub data_dir: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        // V1 ships no model weights; providers must be configured explicitly.
        Self {
            embedding_base_url: String::new(),
            embedding_model: String::new(),
            embedding_api_key: String::new(),
            rerank_enabled: false,
            rerank_base_url: String::new(),
            rerank_path: "/rerank".into(),
            rerank_model: String::new(),
            rerank_api_key: String::new(),
            llm_base_url: String::new(),
            llm_model: String::new(),
            llm_api_key: String::new(),
            enable_kb_console: true,
            enable_eval_console: true,
            allow_lan: false,
            data_dir: String::new(),
        }
    }
}

impl AppConfig {
    /// Copy safe to serialize into ``config.json`` (API keys removed).
    pub fn without_secrets(&self) -> Self {
        let mut copy = self.clone();
        copy.embedding_api_key.clear();
        copy.rerank_api_key.clear();
        copy.llm_api_key.clear();
        copy
    }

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
        if !self.llm_base_url.trim().is_empty() && self.llm_model.trim().is_empty() {
            return Err("配置 LLM 时请填写模型名".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::AppConfig;

    #[test]
    fn without_secrets_removes_all_api_keys() {
        let config = AppConfig {
            embedding_api_key: "embed".into(),
            rerank_api_key: "rerank".into(),
            llm_api_key: "llm".into(),
            ..AppConfig::default()
        };
        let safe = config.without_secrets();
        assert!(safe.embedding_api_key.is_empty());
        assert!(safe.rerank_api_key.is_empty());
        assert!(safe.llm_api_key.is_empty());
        assert!(!config.embedding_api_key.is_empty());
    }

    #[test]
    fn lan_defaults_off_for_legacy_configs() {
        assert!(!AppConfig::default().allow_lan);
        let parsed: AppConfig = serde_json::from_str("{}").unwrap();
        assert!(!parsed.allow_lan);
    }

    #[test]
    fn default_config_requires_embedding() {
        let mut config = AppConfig::default();
        assert!(config.validate().is_err());
        config.embedding_base_url = "http://127.0.0.1:11434/v1".into();
        config.embedding_model = "bge-m3".into();
        assert!(config.validate().is_ok());
    }
}

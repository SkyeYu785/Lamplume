use serde::{Deserialize, Serialize};

/// Fixed local service port.  Chosen outside the range commonly used by local
/// dev servers so browser bookmarks and tabs stay valid across restarts.
pub const DEFAULT_PORT: u16 = 17821;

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
    /// Allow other devices on the LAN to reach the local service (binds 0.0.0.0).
    pub allow_lan: bool,
    /// Fixed local service port (1024–65535).
    pub port: u16,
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
            allow_lan: false,
            port: DEFAULT_PORT,
            data_dir: String::new(),
        }
    }
}

/// Result of the last connectivity test, tied to the exact provider settings.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct VerificationRecord {
    pub fingerprint: String,
    pub ok: bool,
    pub detail: String,
    pub checked_at: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub meta: Option<serde_json::Value>,
}

/// Persisted connectivity results stored in ``verifications.json``.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct VerificationStore {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub embedding: Option<VerificationRecord>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rerank: Option<VerificationRecord>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub llm: Option<VerificationRecord>,
}

impl VerificationStore {
    pub fn get(&self, kind: &str) -> Option<&VerificationRecord> {
        match kind {
            "embedding" => self.embedding.as_ref(),
            "rerank" => self.rerank.as_ref(),
            "llm" => self.llm.as_ref(),
            _ => None,
        }
    }

    pub fn set(&mut self, kind: &str, record: Option<VerificationRecord>) -> Result<(), String> {
        match kind {
            "embedding" => self.embedding = record,
            "rerank" => self.rerank = record,
            "llm" => self.llm = record,
            _ => return Err(format!("未知的模型类型：{kind}")),
        }
        Ok(())
    }

    /// Drop records whose fingerprint no longer matches the current config.
    pub fn retain_matching(&mut self, config: &AppConfig) {
        for kind in ["embedding", "rerank", "llm"] {
            let matches = match (self.get(kind), config.provider_fingerprint(kind)) {
                (Some(record), Ok(fingerprint)) => record.fingerprint == fingerprint,
                _ => false,
            };
            if !matches {
                let _ = self.set(kind, None);
            }
        }
    }
}

impl AppConfig {
    /// Stable fingerprint of the settings that affect a provider's connectivity.
    pub fn provider_fingerprint(&self, kind: &str) -> Result<String, String> {
        let fields: Vec<&str> = match kind {
            "embedding" => vec![
                self.embedding_base_url.trim(),
                self.embedding_model.trim(),
                self.embedding_api_key.trim(),
            ],
            "rerank" => vec![
                if self.rerank_enabled { "1" } else { "0" },
                self.rerank_base_url.trim(),
                self.rerank_path.trim(),
                self.rerank_model.trim(),
                self.rerank_api_key.trim(),
            ],
            "llm" => vec![
                self.llm_base_url.trim(),
                self.llm_model.trim(),
                self.llm_api_key.trim(),
            ],
            _ => return Err(format!("未知的模型类型：{kind}")),
        };
        Ok(fingerprint_fields(&fields))
    }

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
        if self.port < 1024 {
            return Err("服务端口需在 1024–65535 之间，请修改 config.json 中的 port".into());
        }
        Ok(())
    }
}

fn fingerprint_fields(fields: &[&str]) -> String {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for field in fields {
        for byte in field.as_bytes() {
            hash ^= u64::from(*byte);
            hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
        }
        hash ^= 0xff;
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{hash:016x}")
}

#[cfg(test)]
mod tests {
    use super::{AppConfig, VerificationRecord, VerificationStore, DEFAULT_PORT};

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
    fn port_defaults_for_legacy_configs_and_validates_range() {
        assert_eq!(AppConfig::default().port, DEFAULT_PORT);
        let parsed: AppConfig = serde_json::from_str("{}").unwrap();
        assert_eq!(parsed.port, DEFAULT_PORT);

        let mut config = AppConfig {
            embedding_base_url: "http://127.0.0.1:11434/v1".into(),
            embedding_model: "bge-m3".into(),
            ..AppConfig::default()
        };
        assert!(config.validate().is_ok());
        config.port = 80;
        assert!(config.validate().is_err());
    }

    #[test]
    fn default_config_requires_embedding() {
        let mut config = AppConfig::default();
        assert!(config.validate().is_err());
        config.embedding_base_url = "http://127.0.0.1:11434/v1".into();
        config.embedding_model = "bge-m3".into();
        assert!(config.validate().is_ok());
    }

    #[test]
    fn verification_fingerprint_tracks_provider_fields() {
        let config = AppConfig {
            embedding_base_url: "http://127.0.0.1:11434/v1".into(),
            embedding_model: "bge-m3".into(),
            ..AppConfig::default()
        };
        let first = config.provider_fingerprint("embedding").unwrap();
        let mut changed = config.clone();
        changed.embedding_base_url = "http://127.0.0.1:9999/v1".into();
        assert_ne!(first, changed.provider_fingerprint("embedding").unwrap());

        let rerank_off = config.provider_fingerprint("rerank").unwrap();
        let mut rerank_on = config.clone();
        rerank_on.rerank_enabled = true;
        assert_ne!(rerank_off, rerank_on.provider_fingerprint("rerank").unwrap());
    }

    #[test]
    fn verification_store_drops_records_for_changed_config() {
        let config = AppConfig {
            embedding_base_url: "http://127.0.0.1:11434/v1".into(),
            embedding_model: "bge-m3".into(),
            ..AppConfig::default()
        };
        let record = || VerificationRecord {
            fingerprint: config.provider_fingerprint("embedding").unwrap(),
            ok: true,
            detail: String::new(),
            checked_at: 1,
            meta: None,
        };

        let mut store = VerificationStore {
            embedding: Some(record()),
            ..VerificationStore::default()
        };
        store.retain_matching(&config);
        assert!(store.embedding.is_some());

        let mut changed = config.clone();
        changed.embedding_model = "other".into();
        store.retain_matching(&changed);
        assert!(store.embedding.is_none());
    }
}

//! Direct connectivity checks against the configured model providers.
//!
//! Mirrors the requests users would run by hand with ``curl``:
//! ``POST {base}/embeddings``, ``POST {base}{path}`` and
//! ``POST {base}/chat/completions``.  Sending them from the desktop process
//! lets the configuration page test each provider without starting the local
//! Python service.

use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::config::AppConfig;

const SELF_TEST_QUERY: &str = "rerank 自检：设备最大工作压力是多少";
const SELF_TEST_MIN_SCORE: f64 = 0.5;
const EMBEDDING_TEST_TIMEOUT: Duration = Duration::from_secs(120);
const RERANK_TEST_TIMEOUT: Duration = Duration::from_secs(30);
const LLM_TEST_TIMEOUT: Duration = Duration::from_secs(120);
const EMBEDDING_PREFLIGHT_TIMEOUT: Duration = Duration::from_secs(20);
const HEALTH_PROBE_TIMEOUT: Duration = Duration::from_secs(15);

pub fn test_provider(config: &AppConfig, kind: &str) -> Result<Value, String> {
    match kind {
        "embedding" => test_embedding_with_timeout(config, EMBEDDING_TEST_TIMEOUT),
        "rerank" => test_rerank_with_timeout(config, RERANK_TEST_TIMEOUT),
        "llm" => test_llm_with_timeout(config, LLM_TEST_TIMEOUT),
        _ => Err(format!("未知的连通性测试类型：{kind}")),
    }
}

/// Fast launch-time probe.  Runs off the UI thread so startup stays responsive
/// and can be cancelled, while still rejecting an unreachable embedding
/// endpoint before the Python service is spawned.
pub fn preflight_embedding(config: &AppConfig) -> Result<Value, String> {
    test_embedding_with_timeout(config, EMBEDDING_PREFLIGHT_TIMEOUT)
}

/// Short-lived connectivity probe used for live provider health while the
/// local service is already running.  Uses the configuration the running
/// child was actually launched with.
pub fn probe_provider(config: &AppConfig, kind: &str) -> Result<Value, String> {
    match kind {
        "embedding" => test_embedding_with_timeout(config, HEALTH_PROBE_TIMEOUT),
        "rerank" => test_rerank_with_timeout(config, HEALTH_PROBE_TIMEOUT),
        "llm" => test_llm_with_timeout(config, HEALTH_PROBE_TIMEOUT),
        _ => Err(format!("未知的连通性测试类型：{kind}")),
    }
}

fn test_embedding_with_timeout(config: &AppConfig, timeout: Duration) -> Result<Value, String> {
    let base = require_url(&config.embedding_base_url, "Embedding Base URL")?;
    let model = config.embedding_model.trim();
    if model.is_empty() {
        return Err("未配置 Embedding 模型".into());
    }
    let started = Instant::now();
    let (status, payload) = post_json(
        &format!("{base}/embeddings"),
        &config.embedding_api_key,
        &json!({"model": model, "input": ["lamplume embedding connectivity test"]}),
        timeout,
    )
    .map_err(|exc| format!("embedding 不可用：{exc}"))?;
    if status >= 400 {
        return Err(format!(
            "embedding 不可用：{}",
            error_detail(status, &payload)
        ));
    }
    let dim = payload
        .pointer("/data/0/embedding")
        .and_then(Value::as_array)
        .map(Vec::len)
        .filter(|dim| *dim > 0)
        .ok_or_else(|| "embedding 不可用：返回格式无法识别（缺少 data[0].embedding）".to_string())?;
    Ok(json!({
        "ok": true,
        "provider": "openai",
        "model": model,
        "dim": dim,
        "latency_ms": elapsed_ms(started),
    }))
}

fn test_rerank_with_timeout(config: &AppConfig, timeout: Duration) -> Result<Value, String> {
    if !config.rerank_enabled {
        return Err("未配置 rerank".into());
    }
    let base = require_url(&config.rerank_base_url, "Rerank Base URL")?;
    let model = config.rerank_model.trim();
    if model.is_empty() {
        return Err("未配置 Rerank 模型".into());
    }
    let path = config.rerank_path.trim();
    let path = if path.is_empty() {
        "/rerank".to_string()
    } else if path.starts_with('/') {
        path.to_string()
    } else {
        format!("/{path}")
    };
    let started = Instant::now();
    let (status, payload) = post_json(
        &format!("{base}{path}"),
        &config.rerank_api_key,
        &json!({
            "model": model,
            "query": SELF_TEST_QUERY,
            "documents": [SELF_TEST_QUERY, "unrelated text"],
            "top_n": 2,
        }),
        timeout,
    )
    .map_err(|exc| format!("rerank 不可用：{exc}"))?;
    if status >= 400 {
        return Err(format!(
            "rerank 不可用：{}",
            error_detail(status, &payload)
        ));
    }
    let items = payload
        .get("results")
        .and_then(Value::as_array)
        .or_else(|| payload.as_array())
        .ok_or_else(|| "rerank 不可用：返回格式无法识别".to_string())?;
    let mut raw = vec![-1e9_f64; 2];
    for item in items {
        let index = item.get("index").and_then(Value::as_u64).unwrap_or(0) as usize;
        let score = item
            .get("relevance_score")
            .or_else(|| item.get("score"))
            .and_then(Value::as_f64);
        if index < raw.len() {
            if let Some(score) = score {
                raw[index] = score;
            }
        }
    }
    if raw.iter().any(|score| *score <= -1e8) {
        return Err("rerank 不可用：没有返回有效的分数".into());
    }
    let raw = normalise_scores(raw);
    let top = raw.first().copied().unwrap_or(0.0);
    let usable = top >= SELF_TEST_MIN_SCORE;
    let warning = if usable {
        None
    } else {
        Some(format!(
            "rerank 服务自检未通过：完全相同的文本只得到 {top:.4} 分。通常是该服务不支持这个模型——llama.cpp 的 /v1/rerank 只实现 classification-head 模型（bge-reranker-v2-m3 等），Qwen3-Reranker 这类生成式模型需要 vLLM / SGLang。"
        ))
    };
    let scores: Vec<f64> = raw.iter().map(|score| (score * 1e6).round() / 1e6).collect();
    Ok(json!({
        "ok": usable,
        "provider": "http",
        "model": model,
        "usable": usable,
        "warning": warning,
        "scores": scores,
        "latency_ms": elapsed_ms(started),
    }))
}

fn test_llm_with_timeout(config: &AppConfig, timeout: Duration) -> Result<Value, String> {
    let base = require_url(&config.llm_base_url, "LLM Base URL")?;
    let model = config.llm_model.trim();
    if model.is_empty() {
        return Err("配置 LLM 时请填写模型名".into());
    }
    let base = normalise_llm_base_url(&base);
    let started = Instant::now();
    let (status, payload) = post_json(
        &format!("{base}/chat/completions"),
        &config.llm_api_key,
        &json!({
            "model": model,
            "messages": [
                {"role": "system", "content": "Reply with the single word: ok"},
                {"role": "user", "content": "ping"},
            ],
            "temperature": 0.0,
            "max_tokens": 16,
            "stream": false,
        }),
        timeout,
    )
    .map_err(|exc| format!("LLM 调用失败：{exc}"))?;
    if status >= 400 {
        return Err(format!("LLM 调用失败：{}", error_detail(status, &payload)));
    }
    let reply = payload
        .pointer("/choices/0/message/content")
        .and_then(Value::as_str)
        .ok_or_else(|| "LLM 调用失败：返回格式无法识别".to_string())?
        .trim();
    Ok(json!({
        "ok": true,
        "model": model,
        "reply": reply.chars().take(200).collect::<String>(),
        "latency_ms": elapsed_ms(started),
    }))
}

fn post_json(
    url: &str,
    api_key: &str,
    body: &Value,
    timeout: Duration,
) -> Result<(u16, Value), String> {
    let mut request = ureq::post(url)
        .header("Content-Type", "application/json")
        .header("Accept", "application/json")
        .config()
        .http_status_as_error(false)
        .timeout_global(Some(timeout))
        .build();
    if !api_key.trim().is_empty() {
        request = request.header("Authorization", &format!("Bearer {}", api_key.trim()));
    }
    let mut response = request
        .send_json(body)
        .map_err(|exc| format!("请求 {url} 失败：{exc}"))?;
    let status = response.status().as_u16();
    let text = response
        .body_mut()
        .read_to_string()
        .map_err(|exc| format!("读取 {url} 响应失败：{exc}"))?;
    let payload = serde_json::from_str(&text).unwrap_or(Value::String(text));
    Ok((status, payload))
}

fn error_detail(status: u16, payload: &Value) -> String {
    let detail = match payload.get("error") {
        Some(Value::String(text)) => Some(text.clone()),
        Some(error) if error.is_object() => error
            .get("message")
            .and_then(Value::as_str)
            .map(str::to_string),
        _ => None,
    }
    .or_else(|| {
        payload
            .get("detail")
            .and_then(Value::as_str)
            .map(str::to_string)
    })
    .or_else(|| payload.as_str().map(str::to_string))
    .unwrap_or_else(|| "服务未返回错误详情".into());
    let detail: String = detail.chars().take(500).collect();
    format!("HTTP {status}：{detail}")
}

fn require_url(raw: &str, label: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err(format!("未配置 {label}"));
    }
    if !trimmed.starts_with("http://") && !trimmed.starts_with("https://") {
        return Err(format!("{label} 必须以 http:// 或 https:// 开头"));
    }
    Ok(trimmed.trim_end_matches('/').to_string())
}

fn normalise_llm_base_url(base: &str) -> String {
    let mut url = base.replace("0.0.0.0", "127.0.0.1");
    let host_and_path = url
        .split_once("://")
        .map(|(_, rest)| rest.to_string())
        .unwrap_or_else(|| url.clone());
    if !host_and_path.contains('/') {
        url.push_str("/v1");
    }
    url
}

fn normalise_scores(scores: Vec<f64>) -> Vec<f64> {
    if scores.iter().all(|score| (0.0..=1.0).contains(score)) {
        return scores;
    }
    scores
        .into_iter()
        .map(|score| 1.0 / (1.0 + (-score.clamp(-60.0, 60.0)).exp()))
        .collect()
}

fn elapsed_ms(started: Instant) -> f64 {
    (started.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::thread;

    fn serve_once(body: &'static str) -> (String, thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_millis(300)))
                .unwrap();
            let mut request = Vec::new();
            let mut chunk = [0u8; 4096];
            loop {
                match stream.read(&mut chunk) {
                    Ok(0) | Err(_) => break,
                    Ok(size) => {
                        request.extend_from_slice(&chunk[..size]);
                        let text = String::from_utf8_lossy(&request);
                        if let Some((head, payload)) = text.split_once("\r\n\r\n") {
                            let length = head
                                .lines()
                                .find_map(|line| {
                                    line.to_ascii_lowercase()
                                        .strip_prefix("content-length:")
                                        .and_then(|value| value.trim().parse::<usize>().ok())
                                })
                                .unwrap_or(0);
                            if payload.len() >= length {
                                break;
                            }
                        }
                    }
                }
            }
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            stream.write_all(response.as_bytes()).unwrap();
            String::from_utf8_lossy(&request).into_owned()
        });
        (format!("http://127.0.0.1:{port}"), handle)
    }

    #[test]
    fn checks_embedding_with_openai_embeddings_request() {
        let (base, server) = serve_once(r#"{"data":[{"index":0,"embedding":[0.1,0.2,0.3]}]}"#);
        let config = AppConfig {
            embedding_base_url: format!("{base}/v1"),
            embedding_model: "bge-m3".into(),
            embedding_api_key: "secret".into(),
            ..AppConfig::default()
        };
        let result = test_provider(&config, "embedding").unwrap();
        assert_eq!(result["dim"], 3);
        let request = server.join().unwrap();
        assert!(request.starts_with("POST /v1/embeddings HTTP/1.1"));
        assert!(request.contains("\"model\": \"bge-m3\""), "{request}");
        assert!(request.to_ascii_lowercase().contains("authorization: bearer secret"));
    }

    #[test]
    fn preflight_and_runtime_probe_share_embedding_contract() {
        let (base, server) = serve_once(r#"{"data":[{"index":0,"embedding":[0.1,0.2]}]}"#);
        let config = AppConfig {
            embedding_base_url: format!("{base}/v1"),
            embedding_model: "bge-m3".into(),
            ..AppConfig::default()
        };
        let preflight = preflight_embedding(&config).unwrap();
        assert_eq!(preflight["dim"], 2);
        assert!(server.join().unwrap().starts_with("POST /v1/embeddings HTTP/1.1"));

        let (base, server) = serve_once(r#"{"data":[{"index":0,"embedding":[0.1,0.2,0.3,0.4]}]}"#);
        let config = AppConfig {
            embedding_base_url: format!("{base}/v1"),
            embedding_model: "bge-m3".into(),
            ..AppConfig::default()
        };
        let health = probe_provider(&config, "embedding").unwrap();
        assert_eq!(health["dim"], 4);
        assert!(server.join().unwrap().starts_with("POST /v1/embeddings HTTP/1.1"));
    }

    #[test]
    fn checks_rerank_with_configured_path() {
        let (base, server) = serve_once(
            r#"{"results":[{"index":0,"relevance_score":0.93},{"index":1,"relevance_score":0.01}]}"#,
        );
        let config = AppConfig {
            rerank_enabled: true,
            rerank_base_url: base,
            rerank_path: "/rerank".into(),
            rerank_model: "bge-reranker-v2-m3".into(),
            ..AppConfig::default()
        };
        let result = test_provider(&config, "rerank").unwrap();
        assert_eq!(result["usable"], true);
        assert_eq!(result["scores"], json!([0.93, 0.01]));
        let request = server.join().unwrap();
        assert!(request.starts_with("POST /rerank HTTP/1.1"));
    }

    #[test]
    fn checks_llm_and_appends_v1_when_base_has_no_path() {
        let (base, server) = serve_once(r#"{"choices":[{"message":{"content":"ok"}}]}"#);
        let config = AppConfig {
            llm_base_url: base,
            llm_model: "qwen2-5-7b-instruct".into(),
            ..AppConfig::default()
        };
        let result = test_provider(&config, "llm").unwrap();
        assert_eq!(result["reply"], "ok");
        let request = server.join().unwrap();
        assert!(request.starts_with("POST /v1/chat/completions HTTP/1.1"));
    }
}

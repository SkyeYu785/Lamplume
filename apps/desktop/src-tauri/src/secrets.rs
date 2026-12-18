//! System credential store wrapper for provider API keys.
//!
//! Keys are stored as generic credentials (Windows Credential Manager or
//! macOS Keychain, persisted for the current user) and never serialized into
//! ``config.json``.  The Python service only receives them through environment
//! variables at launch.

pub const TARGET_EMBEDDING: &str = "lamplume.desktop/embedding-api-key";
pub const TARGET_RERANK: &str = "lamplume.desktop/rerank-api-key";
pub const TARGET_LLM: &str = "lamplume.desktop/llm-api-key";
pub const TARGET_API_KEY: &str = "lamplume.desktop/service-api-key";

pub fn generate_api_key() -> Result<String, String> {
    Ok(format!("lmp_{}", random_hex(32)?))
}

pub fn generate_control_token() -> Result<String, String> {
    random_hex(32)
}

fn random_hex(byte_len: usize) -> Result<String, String> {
    let mut bytes = vec![0u8; byte_len];
    fill_random(&mut bytes)?;
    let mut output = String::with_capacity(byte_len * 2);
    for byte in bytes {
        use std::fmt::Write;
        let _ = write!(output, "{byte:02x}");
    }
    Ok(output)
}

#[cfg(windows)]
fn fill_random(buffer: &mut [u8]) -> Result<(), String> {
    use std::ffi::c_void;
    use windows_sys::Win32::Security::Cryptography::{
        BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG,
    };
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut::<c_void>(),
            buffer.as_mut_ptr(),
            buffer.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status < 0 {
        return Err(format!("生成随机数失败（NTSTATUS {status}）"));
    }
    Ok(())
}

#[cfg(unix)]
fn fill_random(buffer: &mut [u8]) -> Result<(), String> {
    use std::fs::File;
    use std::io::Read;
    let mut file =
        File::open("/dev/urandom").map_err(|exc| format!("无法打开系统随机源：{exc}"))?;
    file.read_exact(buffer)
        .map_err(|exc| format!("读取系统随机数失败：{exc}"))
}

#[cfg(not(any(windows, unix)))]
fn fill_random(_buffer: &mut [u8]) -> Result<(), String> {
    Err("当前平台不支持安全随机数生成".into())
}

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::ptr::null_mut;
    use std::slice;

    use windows_sys::Win32::Foundation::{GetLastError, ERROR_NOT_FOUND};
    use windows_sys::Win32::Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE,
        CRED_TYPE_GENERIC,
    };

    fn wide(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn last_error(context: &str, code: u32) -> String {
        format!(
            "{}（错误码 {}：{}）",
            context,
            code,
            std::io::Error::from_raw_os_error(code as i32)
        )
    }

    pub fn load_secret(target: &str) -> Result<Option<String>, String> {
        let target_wide = wide(target);
        let mut credential: *mut CREDENTIALW = null_mut();
        let ok = unsafe { CredReadW(target_wide.as_ptr(), CRED_TYPE_GENERIC, 0, &mut credential) };
        if ok == 0 {
            let code = unsafe { GetLastError() };
            if code == ERROR_NOT_FOUND {
                return Ok(None);
            }
            return Err(last_error("无法读取 Windows 凭据库", code));
        }
        if credential.is_null() {
            return Ok(None);
        }
        let value = unsafe {
            let credential_ref = &*credential;
            let blob = if credential_ref.CredentialBlobSize > 0
                && !credential_ref.CredentialBlob.is_null()
            {
                slice::from_raw_parts(
                    credential_ref.CredentialBlob,
                    credential_ref.CredentialBlobSize as usize,
                )
                .to_vec()
            } else {
                Vec::new()
            };
            CredFree(credential as *const c_void);
            blob
        };
        let text = String::from_utf8(value)
            .map_err(|_| "Windows 凭据库中的 API Key 不是有效的 UTF-8".to_string())?;
        if text.is_empty() {
            Ok(None)
        } else {
            Ok(Some(text))
        }
    }

    pub fn store_secret(target: &str, value: &str) -> Result<(), String> {
        let value = value.trim();
        if value.is_empty() {
            return delete_secret(target);
        }
        let target_wide = wide(target);
        let mut username = wide("lamplume");
        let mut blob = value.as_bytes().to_vec();
        let mut credential: CREDENTIALW = unsafe { std::mem::zeroed() };
        credential.Type = CRED_TYPE_GENERIC;
        credential.TargetName = target_wide.as_ptr() as *mut u16;
        credential.CredentialBlobSize = blob.len() as u32;
        credential.CredentialBlob = blob.as_mut_ptr();
        credential.Persist = CRED_PERSIST_LOCAL_MACHINE;
        credential.UserName = username.as_mut_ptr();
        credential.Comment = null_mut();
        let ok = unsafe { CredWriteW(&credential, 0) };
        if ok == 0 {
            let code = unsafe { GetLastError() };
            return Err(last_error("无法写入 Windows 凭据库", code));
        }
        Ok(())
    }

    pub fn delete_secret(target: &str) -> Result<(), String> {
        let target_wide = wide(target);
        let ok = unsafe { CredDeleteW(target_wide.as_ptr(), CRED_TYPE_GENERIC, 0) };
        if ok == 0 {
            let code = unsafe { GetLastError() };
            if code == ERROR_NOT_FOUND {
                return Ok(());
            }
            return Err(last_error("无法删除 Windows 凭据库中的条目", code));
        }
        Ok(())
    }
}

#[cfg(target_os = "macos")]
mod imp {
    use std::process::{Command, Output};

    const ACCOUNT: &str = "lamplume";
    // `security` exits with 44 when the requested item does not exist.
    const ERR_SEC_ITEM_NOT_FOUND: i32 = 44;

    fn run(args: &[&str]) -> Result<Output, String> {
        Command::new("/usr/bin/security")
            .args(args)
            .output()
            .map_err(|exc| format!("无法调用 macOS 钥匙串：{exc}"))
    }

    fn failure(context: &str, output: &Output) -> String {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        if stderr.is_empty() {
            format!("{context}（退出码 {}）", output.status.code().unwrap_or(-1))
        } else {
            format!("{context}：{stderr}")
        }
    }

    pub fn load_secret(target: &str) -> Result<Option<String>, String> {
        let output = run(&[
            "find-generic-password",
            "-a",
            ACCOUNT,
            "-s",
            target,
            "-w",
        ])?;
        if output.status.success() {
            let text = String::from_utf8(output.stdout)
                .map_err(|_| "macOS 钥匙串中的 API Key 不是有效的 UTF-8".to_string())?;
            let text = text.trim_end_matches(['\r', '\n']).to_string();
            return if text.is_empty() { Ok(None) } else { Ok(Some(text)) };
        }
        if output.status.code() == Some(ERR_SEC_ITEM_NOT_FOUND) {
            return Ok(None);
        }
        Err(failure("无法读取 macOS 钥匙串", &output))
    }

    pub fn store_secret(target: &str, value: &str) -> Result<(), String> {
        let value = value.trim();
        if value.is_empty() {
            return delete_secret(target);
        }
        let output = run(&[
            "add-generic-password",
            "-U",
            "-a",
            ACCOUNT,
            "-s",
            target,
            "-w",
            value,
        ])?;
        if output.status.success() {
            Ok(())
        } else {
            Err(failure("无法写入 macOS 钥匙串", &output))
        }
    }

    pub fn delete_secret(target: &str) -> Result<(), String> {
        let output = run(&["delete-generic-password", "-a", ACCOUNT, "-s", target])?;
        if output.status.success() || output.status.code() == Some(ERR_SEC_ITEM_NOT_FOUND) {
            Ok(())
        } else {
            Err(failure("无法删除 macOS 钥匙串中的条目", &output))
        }
    }
}

#[cfg(not(any(windows, target_os = "macos")))]
mod imp {
    pub fn load_secret(_target: &str) -> Result<Option<String>, String> {
        Err("系统凭据库暂仅支持 Windows 与 macOS".into())
    }

    pub fn store_secret(_target: &str, _value: &str) -> Result<(), String> {
        Err("系统凭据库暂仅支持 Windows 与 macOS".into())
    }

    pub fn delete_secret(_target: &str) -> Result<(), String> {
        Err("系统凭据库暂仅支持 Windows 与 macOS".into())
    }
}

#[allow(unused_imports)]
pub use imp::{delete_secret, load_secret, store_secret};

#[cfg(test)]
mod generated_tests {
    use super::*;

    #[test]
    fn generated_api_keys_are_unique_and_formatted() {
        let first = generate_api_key().expect("generate key");
        let second = generate_api_key().expect("generate key");
        assert!(first.starts_with("lmp_"));
        assert_eq!(first.len(), 4 + 64);
        assert_ne!(first, second);
        assert!(first[4..].chars().all(|ch| ch.is_ascii_hexdigit()));
    }
}

#[cfg(all(test, any(windows, target_os = "macos")))]
mod tests {
    use super::*;

    #[test]
    fn credential_roundtrip() {
        let target = format!("lamplume.desktop/test/{}", std::process::id());
        store_secret(&target, "secret-123").expect("store secret");
        assert_eq!(load_secret(&target).expect("load secret").as_deref(), Some("secret-123"));

        store_secret(&target, "updated").expect("update secret");
        assert_eq!(load_secret(&target).expect("load updated").as_deref(), Some("updated"));

        store_secret(&target, "").expect("clear secret");
        assert_eq!(load_secret(&target).expect("load cleared"), None);
        delete_secret(&target).expect("delete is idempotent");
    }
}

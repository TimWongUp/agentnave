//! User-defined generic ACP CLI profiles (`<data_root>/acp.json`, ADR-0183).
//!
//! Validation rules mirror `src/agentnave/acp_profiles.py` so files written by the tray are
//! always accepted by the Python service. Executable detection checks PATH/filesystem presence
//! only and never spawns arbitrary commands.

use crate::data_files::write_atomic;
use crate::preferences::general::text;
use crate::response::Response;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub(crate) const FILE: &str = "acp.json";
pub(crate) const DEFAULT_RESUME_METHOD: &str = "session/load";
const RESERVED_IDS: [&str; 2] = ["default", "opencode"];
const TOP_FIELDS: [&str; 3] = ["version", "default_profile", "profiles"];
const PROFILE_FIELDS: [&str; 5] = ["label", "command", "env", "resume_method", "models"];

static LOCK: Mutex<()> = Mutex::new(());

pub(crate) fn default_document() -> Value {
    json!({
        "version": 1,
        "default_profile": null,
        "profiles": {}
    })
}

fn has_control_chars(value: &str) -> bool {
    value.bytes().any(|b| b < 0x20 || b == 0x7f)
}

pub(crate) fn valid_id(id: &str) -> bool {
    if id.is_empty() || id.len() > 32 || RESERVED_IDS.contains(&id) {
        return false;
    }
    let bytes = id.as_bytes();
    if !(bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit()) {
        return false;
    }
    bytes
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-')
}

fn valid_resume_method(method: &str) -> bool {
    !method.is_empty()
        && method.len() <= 64
        && method
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'/' | b'-'))
}

pub(crate) fn validate(document: &Value) -> Result<Value, String> {
    let top = document.as_object().ok_or_else(|| {
        text(
            &format!("{FILE} 顶层必须为 JSON 对象"),
            &format!("{FILE} top level must be a JSON object"),
        )
        .to_owned()
    })?;
    if let Some(key) = top.keys().find(|k| !TOP_FIELDS.contains(&k.as_str())) {
        return Err(text(
            &format!("{FILE} 包含未知顶层字段 {key}"),
            &format!("{FILE} contains unknown top-level field {key}"),
        )
        .to_owned());
    }
    if top.get("version").and_then(Value::as_u64) != Some(1)
        || top.get("version").is_some_and(Value::is_boolean)
    {
        return Err(text(
            &format!("{FILE} 的 version 必须为 1"),
            &format!("{FILE} version must be 1"),
        )
        .to_owned());
    }
    let raw_profiles = top
        .get("profiles")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            text(
                &format!("{FILE} 的 profiles 必须为对象"),
                &format!("{FILE} profiles must be an object"),
            )
            .to_owned()
        })?;

    let mut normalized_profiles = Map::new();
    for (id, raw_profile) in raw_profiles {
        if !valid_id(id) {
            return Err(text(
                &format!(
                    "无效的 ACP 配置 ID {id:?}（需为 1-32 位小写字母/数字/连字符，且不能为 default 或 opencode）"
                ),
                &format!(
                    "Invalid ACP profile ID {id:?} (must be 1-32 lowercase letters, digits, or hyphens, and cannot be default or opencode)"
                ),
            )
            .to_owned());
        }
        let profile = raw_profile.as_object().ok_or_else(|| {
            text(
                &format!("ACP 配置 {id:?} 必须为对象"),
                &format!("ACP profile {id:?} must be an object"),
            )
            .to_owned()
        })?;
        if let Some(key) = profile
            .keys()
            .find(|k| !PROFILE_FIELDS.contains(&k.as_str()))
        {
            return Err(text(
                &format!("ACP 配置 {id:?} 包含未知字段 {key}"),
                &format!("ACP profile {id:?} contains unknown field {key}"),
            )
            .to_owned());
        }

        let label = match profile.get("label") {
            None => id.clone(),
            Some(v) => {
                let raw = v.as_str().ok_or_else(|| {
                    text(
                        &format!("ACP 配置 {id:?} 的 label 必须为非空字符串"),
                        &format!("ACP profile {id:?} label must be a non-empty string"),
                    )
                    .to_owned()
                })?;
                if raw.trim().is_empty() || has_control_chars(raw) {
                    return Err(text(
                        &format!("ACP 配置 {id:?} 的 label 必须为不含控制字符的非空字符串"),
                        &format!(
                            "ACP profile {id:?} label must be a non-empty string without control characters"
                        ),
                    )
                    .to_owned());
                }
                raw.trim().to_owned()
            }
        };

        let raw_command = profile
            .get("command")
            .and_then(Value::as_array)
            .filter(|arr| !arr.is_empty())
            .ok_or_else(|| {
                text(
                    &format!("ACP 配置 {id:?} 的 command 必须为非空字符串数组"),
                    &format!("ACP profile {id:?} command must be a non-empty string array"),
                )
                .to_owned()
            })?;
        let mut command = Vec::with_capacity(raw_command.len());
        for (idx, item) in raw_command.iter().enumerate() {
            let arg = item
                .as_str()
                .filter(|s| !s.is_empty() && !has_control_chars(s))
                .ok_or_else(|| {
                    text(
                        &format!("ACP 配置 {id:?} 的 command[{idx}] 必须为不含控制字符的非空字符串"),
                        &format!(
                            "ACP profile {id:?} command[{idx}] must be a non-empty string without control characters"
                        ),
                    )
                    .to_owned()
                })?;
            command.push(Value::String(arg.to_owned()));
        }

        let mut env_out = Map::new();
        if let Some(raw_env) = profile.get("env") {
            let env_map = raw_env.as_object().ok_or_else(|| {
                text(
                    &format!("ACP 配置 {id:?} 的 env 必须为字符串键值对象"),
                    &format!("ACP profile {id:?} env must be a string key-value object"),
                )
                .to_owned()
            })?;
            for (k, v) in env_map {
                let Some(val) = v.as_str() else {
                    return Err(text(
                        &format!("ACP 配置 {id:?} 的 env 键值必须为字符串"),
                        &format!("ACP profile {id:?} env values must be strings"),
                    )
                    .to_owned());
                };
                if k.is_empty() || k.contains('=') || has_control_chars(k) || val.contains('\0') {
                    return Err(text(
                        &format!("ACP 配置 {id:?} 的 env 包含非法变量名或 NUL 字符"),
                        &format!(
                            "ACP profile {id:?} env contains an invalid variable name or NUL character"
                        ),
                    )
                    .to_owned());
                }
                env_out.insert(k.clone(), Value::String(val.to_owned()));
            }
        }

        let resume_method = match profile.get("resume_method") {
            None => DEFAULT_RESUME_METHOD.to_owned(),
            Some(v) => {
                let method = v.as_str().ok_or_else(|| {
                    text(
                        &format!("ACP 配置 {id:?} 的 resume_method 必须为字符串"),
                        &format!("ACP profile {id:?} resume_method must be a string"),
                    )
                    .to_owned()
                })?;
                if !valid_resume_method(method) {
                    return Err(text(
                        &format!(
                            "ACP 配置 {id:?} 的 resume_method 格式无效（仅允许字母/数字/_/-//，长度 1-64）"
                        ),
                        &format!(
                            "ACP profile {id:?} has an invalid resume_method (only letters, digits, _, -, / allowed; length 1-64)"
                        ),
                    )
                    .to_owned());
                }
                method.to_owned()
            }
        };

        let mut models_out = Vec::new();
        if let Some(raw_models) = profile.get("models") {
            let arr = raw_models.as_array().ok_or_else(|| {
                text(
                    &format!("ACP 配置 {id:?} 的 models 必须为字符串数组"),
                    &format!("ACP profile {id:?} models must be a string array"),
                )
                .to_owned()
            })?;
            for (idx, item) in arr.iter().enumerate() {
                let model = item
                    .as_str()
                    .filter(|s| !s.trim().is_empty() && !has_control_chars(s))
                    .ok_or_else(|| {
                        text(
                            &format!("ACP 配置 {id:?} 的 models[{idx}] 必须为非空字符串"),
                            &format!("ACP profile {id:?} models[{idx}] must be a non-empty string"),
                        )
                        .to_owned()
                    })?;
                models_out.push(Value::String(model.trim().to_owned()));
            }
        }

        let mut entry = Map::new();
        entry.insert("label".into(), Value::String(label));
        entry.insert("command".into(), Value::Array(command));
        if !env_out.is_empty() {
            entry.insert("env".into(), Value::Object(env_out));
        }
        entry.insert("resume_method".into(), Value::String(resume_method));
        if !models_out.is_empty() {
            entry.insert("models".into(), Value::Array(models_out));
        }
        normalized_profiles.insert(id.clone(), Value::Object(entry));
    }

    let default_profile = match top.get("default_profile") {
        None | Some(Value::Null) => Value::Null,
        Some(Value::String(id)) => {
            if !valid_id(id) || !normalized_profiles.contains_key(id) {
                return Err(text(
                    &format!("{FILE} 的 default_profile {id:?} 不在已定义的 profiles 中"),
                    &format!("{FILE} default_profile {id:?} is not defined in profiles"),
                )
                .to_owned());
            }
            Value::String(id.clone())
        }
        Some(_) => {
            return Err(text(
                &format!("{FILE} 的 default_profile 必须为字符串或 null"),
                &format!("{FILE} default_profile must be a string or null"),
            )
            .to_owned());
        }
    };

    Ok(json!({
        "version": 1,
        "default_profile": default_profile,
        "profiles": normalized_profiles
    }))
}

fn reject_symlink(path: &Path) -> Result<(), String> {
    if fs::symlink_metadata(path).is_ok_and(|meta| meta.file_type().is_symlink()) {
        return Err(text(
            &format!("{FILE} 不能为符号链接"),
            &format!("{FILE} must not be a symlink"),
        )
        .to_owned());
    }
    Ok(())
}

fn revision_of_bytes(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let mut hex = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut hex, "{byte:02x}");
    }
    hex
}

fn read_with_revision(root: &Path) -> Result<(Value, String), String> {
    let path = root.join(FILE);
    reject_symlink(&path)?;
    let raw = match fs::read_to_string(&path) {
        Ok(content) => content,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Ok((default_document(), "missing".into()));
        }
        Err(_) => {
            return Err(text(
                &format!("无法读取 {FILE}"),
                &format!("Failed to read {FILE}"),
            )
            .to_owned());
        }
    };
    let rev = revision_of_bytes(raw.as_bytes());
    let parsed: Value = serde_json::from_str(&raw).map_err(|_| {
        text(
            &format!("{FILE} 不是有效的 JSON 文件"),
            &format!("{FILE} is not a valid JSON file"),
        )
        .to_owned()
    })?;
    let validated = validate(&parsed)?;
    Ok((validated, rev))
}

pub(crate) fn read(root: &Path) -> Result<Value, String> {
    read_with_revision(root).map(|(doc, _)| doc)
}

#[cfg(test)]
pub(crate) fn save(root: &Path, document: &Value) -> Result<Value, String> {
    save_checked(root, document, None)
        .map(|(doc, _)| doc)
        .map_err(|(_, e)| e)
}

fn save_checked(
    root: &Path,
    document: &Value,
    expected_revision: Option<&str>,
) -> Result<(Value, String), (u16, String)> {
    let normalized = validate(document).map_err(|e| (400, e))?;
    let _guard = LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let (_, current_rev) = read_with_revision(root).map_err(|e| {
        (
            409,
            text(
                &format!("当前 {FILE} 已损坏或不可安全读取（{e}），已拒绝覆盖以防数据丢失；请先修复或移除该文件"),
                &format!("Current {FILE} is corrupted or cannot be safely read ({e}); refused to overwrite to avoid data loss. Repair or remove the file first."),
            )
            .to_owned(),
        )
    })?;
    if let Some(expected) = expected_revision
        && expected != current_rev
    {
        return Err((
            409,
            text(
                &format!("{FILE} 已被其他操作修改，请刷新后再保存"),
                &format!("{FILE} was modified by another operation; refresh and save again"),
            )
            .to_owned(),
        ));
    }
    write_atomic(root, FILE, &normalized).map_err(|e| (500, e))?;
    let (_, new_rev) = read_with_revision(root).map_err(|e| (500, e))?;
    Ok((normalized, new_rev))
}

fn delete_profile_checked(
    root: &Path,
    id: &str,
    expected_revision: Option<&str>,
) -> Result<(Value, String), (u16, String)> {
    if !valid_id(id) {
        return Err((
            400,
            text(
                &format!("无效的 ACP 配置 ID {id:?}"),
                &format!("Invalid ACP profile ID {id:?}"),
            )
            .to_owned(),
        ));
    }
    let _guard = LOCK.lock().unwrap_or_else(|p| p.into_inner());
    let (mut doc, current_rev) = read_with_revision(root).map_err(|e| {
        (
            409,
            text(
                &format!("当前 {FILE} 已损坏或不可安全读取（{e}），已拒绝覆盖；请先修复或移除该文件"),
                &format!("Current {FILE} is corrupted or cannot be safely read ({e}); refused to overwrite. Repair or remove the file first."),
            )
            .to_owned(),
        )
    })?;
    if let Some(expected) = expected_revision
        && expected != current_rev
    {
        return Err((
            409,
            text(
                &format!("{FILE} 已被其他操作修改，请刷新后再删除"),
                &format!("{FILE} was modified by another operation; refresh and delete again"),
            )
            .to_owned(),
        ));
    }
    if let Some(profiles) = doc["profiles"].as_object_mut() {
        profiles.remove(id);
    }
    if doc["default_profile"].as_str() == Some(id) {
        doc["default_profile"] = Value::Null;
    }
    let normalized = validate(&doc).map_err(|e| (400, e))?;
    write_atomic(root, FILE, &normalized).map_err(|e| (500, e))?;
    let (_, new_rev) = read_with_revision(root).map_err(|e| (500, e))?;
    Ok((normalized, new_rev))
}

/// Check whether a profile's executable exists on disk or in PATH without executing it.
pub(crate) fn probe_executable(exe: &str) -> Option<PathBuf> {
    let expanded = if let Some(rest) = exe.strip_prefix("~/") {
        dirs::home_dir()?.join(rest)
    } else {
        PathBuf::from(exe)
    };
    if expanded.components().count() > 1 || expanded.is_absolute() {
        return expanded.is_file().then_some(expanded);
    }
    crate::detect::find_binary(exe)
}

fn detected_map(document: &Value) -> Value {
    let mut out = Map::new();
    if let Some(profiles) = document["profiles"].as_object() {
        for (id, profile) in profiles {
            let exe = profile["command"]
                .as_array()
                .and_then(|arr| arr.first())
                .and_then(Value::as_str)
                .unwrap_or_default();
            let found = if exe.is_empty() {
                None
            } else {
                probe_executable(exe)
            };
            out.insert(
                id.clone(),
                json!({
                    "installed": found.is_some(),
                    "path": found.map(|p| p.display().to_string())
                }),
            );
        }
    }
    Value::Object(out)
}

pub(crate) fn state(root: &Path) -> Value {
    match read_with_revision(root) {
        Ok((doc, revision)) => {
            let detected = detected_map(&doc);
            json!({
                "document": doc,
                "detected": detected,
                "revision": revision,
                "error": null
            })
        }
        Err(error) => json!({
            "document": default_document(),
            "detected": {},
            "revision": null,
            "error": error
        }),
    }
}

pub(crate) fn request(
    root: &Path,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    request_with_preview(root, method, path, action, body, crate::PREVIEW)
}

fn request_with_preview(
    root: &Path,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
    preview: bool,
) -> Response {
    if method == "GET" && path == "/api/acp-profiles" {
        return Response::json(&state(root));
    }
    if preview {
        return Response::error(
            403,
            text(
                "预览模式禁止修改自定义 ACP 配置",
                "Preview mode does not allow modifying custom ACP profiles",
            ),
        );
    }
    if action != Some("1") {
        return Response::error(
            403,
            text("缺少操作确认头", "Missing action confirmation header"),
        );
    }
    match (method, path) {
        ("PUT" | "POST", "/api/acp-profiles") => {
            let payload: Value = match serde_json::from_slice(body) {
                Ok(v) => v,
                Err(_) => {
                    return Response::error(
                        400,
                        text("请求体不是有效的 JSON", "Request body is not valid JSON"),
                    );
                }
            };
            let doc = payload.get("document").unwrap_or(&payload);
            let expected_revision = payload.get("expected_revision").and_then(Value::as_str);
            match save_checked(root, doc, expected_revision) {
                Ok((saved, revision)) => {
                    let detected = detected_map(&saved);
                    Response::json(&json!({
                        "document": saved,
                        "detected": detected,
                        "revision": revision,
                        "error": null
                    }))
                }
                Err((status, error)) => Response::error(status, &error),
            }
        }
        ("POST", "/api/acp-profiles/delete") => {
            let payload: Value = match serde_json::from_slice(body) {
                Ok(v) => v,
                Err(_) => {
                    return Response::error(
                        400,
                        text("请求体不是有效的 JSON", "Request body is not valid JSON"),
                    );
                }
            };
            let Some(id) = payload.get("id").and_then(Value::as_str) else {
                return Response::error(
                    400,
                    text("缺少要删除的 id", "Missing profile ID to delete"),
                );
            };
            let expected_revision = payload.get("expected_revision").and_then(Value::as_str);
            match delete_profile_checked(root, id, expected_revision) {
                Ok((saved, revision)) => {
                    let detected = detected_map(&saved);
                    Response::json(&json!({
                        "document": saved,
                        "detected": detected,
                        "revision": revision,
                        "error": null
                    }))
                }
                Err((status, error)) => Response::error(status, &error),
            }
        }
        ("DELETE", rest) if rest.starts_with("/api/acp-profiles/") => {
            let Some(id) = rest
                .strip_prefix("/api/acp-profiles/")
                .filter(|s| !s.is_empty() && !s.contains('/'))
            else {
                return Response::error(400, text("无效的 ACP 配置 ID", "Invalid ACP profile ID"));
            };
            match delete_profile_checked(root, id, None) {
                Ok((saved, revision)) => {
                    let detected = detected_map(&saved);
                    Response::json(&json!({
                        "document": saved,
                        "detected": detected,
                        "revision": revision,
                        "error": null
                    }))
                }
                Err((status, error)) => Response::error(status, &error),
            }
        }
        _ => Response::not_found(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_and_roundtrips_acp_profiles() {
        let dir = tempfile::tempdir().unwrap();
        let input = json!({
            "version": 1,
            "default_profile": "goose",
            "profiles": {
                "goose": {
                    "label": "Goose ACP",
                    "command": ["/usr/local/bin/goose", "acp"],
                    "env": {"GOOSE_MODE": "auto"},
                    "resume_method": "session/load",
                    "models": ["claude-sonnet-4-5"]
                }
            }
        });
        let saved = save(dir.path(), &input).unwrap();
        assert_eq!(saved["default_profile"], "goose");
        assert_eq!(read(dir.path()).unwrap(), saved);
    }

    #[test]
    fn rejects_invalid_ids_commands_and_fields() {
        let bad_cases = [
            json!({"version": 2, "default_profile": null, "profiles": {}}),
            json!({"version": 1, "default_profile": "missing", "profiles": {}}),
            json!({"version": 1, "default_profile": null, "profiles": {"opencode": {"label": "OC", "command": ["opencode", "acp"]}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"default": {"label": "D", "command": ["x"]}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"Bad_Id": {"label": "X", "command": ["x"]}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"ok": {"label": "X", "command": []}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"ok": {"label": "X", "command": ["x\n"]}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"ok": {"label": "X", "command": ["x"], "resume_method": "bad method"}}}),
            json!({"version": 1, "default_profile": null, "profiles": {"ok": {"label": "X", "command": ["x"], "extra": 1}}}),
        ];
        for case in bad_cases {
            assert!(validate(&case).is_err(), "expected error for {case}");
        }
    }

    #[test]
    fn preview_mode_refuses_writes_with_403_and_allows_get() {
        let dir = tempfile::tempdir().unwrap();
        let get = request_with_preview(dir.path(), "GET", "/api/acp-profiles", None, b"", true);
        assert_eq!(get.status, 200);

        let put = request_with_preview(
            dir.path(),
            "PUT",
            "/api/acp-profiles",
            Some("1"),
            br#"{"version":1,"default_profile":null,"profiles":{}}"#,
            true,
        );
        assert_eq!(put.status, 403);

        let del = request_with_preview(
            dir.path(),
            "DELETE",
            "/api/acp-profiles/goose",
            Some("1"),
            b"",
            true,
        );
        assert_eq!(del.status, 403);
    }

    #[test]
    fn http_put_and_delete_roundtrip() {
        let dir = tempfile::tempdir().unwrap();
        let body = serde_json::to_vec(&json!({
            "version": 1,
            "default_profile": "my-acp",
            "profiles": {
                "my-acp": {
                    "label": "My ACP",
                    "command": ["my-acp-cli", "--acp"]
                }
            }
        }))
        .unwrap();
        let res = request_with_preview(
            dir.path(),
            "PUT",
            "/api/acp-profiles",
            Some("1"),
            &body,
            false,
        );
        assert_eq!(res.status, 200);
        let parsed: Value = serde_json::from_slice(&res.body).unwrap();
        assert_eq!(parsed["document"]["default_profile"], "my-acp");

        let del = request_with_preview(
            dir.path(),
            "DELETE",
            "/api/acp-profiles/my-acp",
            Some("1"),
            b"",
            false,
        );
        assert_eq!(del.status, 200);
        let after: Value = serde_json::from_slice(&del.body).unwrap();
        assert!(after["document"]["default_profile"].is_null());
        assert_eq!(after["document"]["profiles"], json!({}));

        // Nested or repeated prefix paths must be rejected cleanly with 400.
        for bad_path in [
            "/api/acp-profiles/",
            "/api/acp-profiles/a/b",
            "/api/acp-profiles//api/acp-profiles/my-acp",
        ] {
            let bad = request_with_preview(dir.path(), "DELETE", bad_path, Some("1"), b"", false);
            assert_eq!(bad.status, 400, "expected 400 for {bad_path}");
        }
    }

    #[test]
    fn corrupt_file_and_stale_revision_refuse_overwrite_with_409() {
        let dir = tempfile::tempdir().unwrap();
        // 1) Corrupt acp.json must NOT be overwritten by PUT.
        let corrupt_bytes = b"{ broken json,,,";
        fs::write(dir.path().join(FILE), corrupt_bytes).unwrap();
        let put = request_with_preview(
            dir.path(),
            "PUT",
            "/api/acp-profiles",
            Some("1"),
            br#"{"version":1,"default_profile":null,"profiles":{}}"#,
            false,
        );
        assert_eq!(put.status, 409);
        assert_eq!(fs::read(dir.path().join(FILE)).unwrap(), corrupt_bytes);

        // 2) Stale expected_revision must be rejected with 409 (prevents resurrecting deleted profile).
        fs::remove_file(dir.path().join(FILE)).unwrap();
        let initial_body = serde_json::to_vec(&json!({
            "document": {
                "version": 1,
                "default_profile": "a",
                "profiles": {"a": {"label": "A", "command": ["a-cli"]}}
            },
            "expected_revision": "missing"
        }))
        .unwrap();
        let created = request_with_preview(
            dir.path(),
            "PUT",
            "/api/acp-profiles",
            Some("1"),
            &initial_body,
            false,
        );
        assert_eq!(created.status, 200);
        let created_json: Value = serde_json::from_slice(&created.body).unwrap();
        let rev1 = created_json["revision"].as_str().unwrap().to_owned();

        let del = request_with_preview(
            dir.path(),
            "DELETE",
            "/api/acp-profiles/a",
            Some("1"),
            b"",
            false,
        );
        assert_eq!(del.status, 200);

        let stale_body = serde_json::to_vec(&json!({
            "document": {
                "version": 1,
                "default_profile": "a",
                "profiles": {"a": {"label": "A", "command": ["a-cli"]}}
            },
            "expected_revision": rev1
        }))
        .unwrap();
        let conflict = request_with_preview(
            dir.path(),
            "PUT",
            "/api/acp-profiles",
            Some("1"),
            &stale_body,
            false,
        );
        assert_eq!(conflict.status, 409);
        assert_eq!(read(dir.path()).unwrap()["profiles"], json!({}));
    }
}

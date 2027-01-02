//! Meeting speech is opt-in. Only Rust owns credentials and calls cloud synthesis APIs.
mod elevenlabs;
#[cfg(test)]
mod live;
mod minimax;
pub mod player;
mod scene;
mod storage;
mod summary;
#[cfg(test)]
mod tests;
pub mod text;

use crate::preferences::general::{text, text_for};
use crate::response::Response;
use serde_json::{Value, json};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex};
use std::time::Duration;

/// A summary hears at most this much of a very long message.
const SUMMARY_INPUT_CHARS: usize = 6_000;

#[derive(Clone)]
struct Voice {
    id: String,
    name: String,
}
static CATALOGS: LazyLock<Mutex<HashMap<String, Vec<Voice>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

fn root(shared: &Path) -> PathBuf {
    if crate::PREVIEW {
        dirs::data_dir()
            .unwrap_or_else(crate::temp_dir::usable)
            .join("com.agentnave.preview")
            .join("voice")
    } else {
        shared.to_path_buf()
    }
}

// Cargo enables both ring (updater) and aws-lc (reqwest); keep HTTP clients on the
// updater's explicit provider instead of relying on ambiguous automatic selection.
fn initialize_tls() {
    let _ = rustls::crypto::ring::default_provider().install_default();
}

static HTTP_CLIENT: LazyLock<Result<reqwest::blocking::Client, ()>> = LazyLock::new(|| {
    initialize_tls();
    reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(60))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| ())
});

/// One shared client, so repeated speech keeps reusing the same connections.
fn client() -> Result<reqwest::blocking::Client, String> {
    HTTP_CLIENT
        .clone()
        .map_err(|()| text("无法创建语音网络连接", "Failed to create voice HTTP client").into())
}

fn http(request: reqwest::blocking::RequestBuilder, key: &str) -> Result<Vec<u8>, String> {
    let response = request.send().map_err(|_| {
        coded_err(
            "voice.network_error",
            "Voice request failed; check network or proxy",
        )
    })?;
    let status = response.status();
    let bytes = response
        .bytes()
        .map_err(|_| coded_err("voice.invalid_response", "Failed to read voice response"))?;
    if !status.is_success() {
        let code = status.as_u16();
        return Err(match code {
            401 | 403 => coded_err(
                "voice.auth_failed",
                "Voice API key is invalid or unauthorized",
            ),
            402 => coded_err(
                "voice.insufficient_balance",
                "Insufficient voice service balance or billing issue",
            ),
            429 => coded_err(
                "voice.rate_limited",
                "Voice service rate limit or quota reached",
            ),
            500..=599 => coded_err_with(
                "voice.service_unavailable",
                "status",
                &code.to_string(),
                format!("Voice service temporarily unavailable ({code})"),
            ),
            _ => {
                let detail = String::from_utf8_lossy(&bytes);
                let safe = if key.is_empty() {
                    detail.to_string()
                } else {
                    detail.replace(key, "[redacted]")
                };
                let brief: String = safe
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .chars()
                    .take(160)
                    .collect();
                let msg = if brief.is_empty() {
                    format!("Voice service request failed ({code})")
                } else {
                    format!("Voice service request failed ({code}): {brief}")
                };
                coded_err_with("voice.request_failed", "status", &code.to_string(), msg)
            }
        });
    }
    Ok(bytes.to_vec())
}

fn http_json(
    request: reqwest::blocking::RequestBuilder,
    body: &Value,
    key: &str,
) -> Result<Value, String> {
    let bytes = http(
        request
            .header("Content-Type", "application/json")
            .body(body.to_string()),
        key,
    )?;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| {
        text(
            "语音服务返回了无效 JSON",
            "Voice service returned invalid JSON",
        )
        .to_string()
    })?;
    Ok(value)
}

fn valid_engine(engine: &str) -> bool {
    matches!(engine, "elevenlabs" | "minimax")
}
fn valid_voice(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 200
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
}

/// The model a synthesis uses: the user's pick, else the engine's default.
fn model<'a>(settings: &'a Value, engine: &str) -> &'a str {
    settings["models"][engine]
        .as_str()
        .unwrap_or(if engine == "minimax" {
            minimax::DEFAULT_MODEL
        } else {
            elevenlabs::DEFAULT_MODEL
        })
}

fn catalog(settings: &Value, keys: &Value, engine: &str, kind: &str) -> Result<Vec<Voice>, String> {
    let key = keys[engine]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            coded_err(
                "voice.api_key_missing",
                "Save the API key for the selected voice engine first",
            )
        })?;
    let cache_key =
        storage::hash(&json!([engine, kind, settings["minimax_region"], key]).to_string());
    let cached = {
        let cache = CATALOGS.lock().unwrap_or_else(|e| e.into_inner());
        cache.get(&cache_key).cloned()
    };
    if let Some(voices) = cached {
        return Ok(voices);
    }
    let voices = match (engine, kind) {
        ("elevenlabs", "models") => elevenlabs::models(key)?,
        ("elevenlabs", _) => elevenlabs::voices(key)?,
        ("minimax", _) => {
            minimax::voices(key, settings["minimax_region"].as_str().unwrap_or("cn"))?
        }
        _ => return Err(text("未知语音引擎", "Unknown voice engine").into()),
    };
    if voices.is_empty() {
        return Err(text(
            "语音服务没有返回可用音色",
            "Voice service returned no available voices",
        )
        .into());
    }
    CATALOGS
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(cache_key, voices.clone());
    Ok(voices)
}

fn listed(items: &[Voice]) -> Value {
    Value::Array(
        items
            .iter()
            .map(|v| json!({"id":v.id,"name":v.name}))
            .collect(),
    )
}

fn coded_err(code: &str, message: impl AsRef<str>) -> String {
    format!("@{code}@{}", message.as_ref())
}

fn coded_err_with(code: &str, key: &str, val: &str, message: impl AsRef<str>) -> String {
    format!("@{code}|{key}={val}@{}", message.as_ref())
}

fn parse_coded_err(raw: &str) -> Option<(&str, Value, &str)> {
    let rest = raw.strip_prefix('@')?;
    let (head, msg) = rest.split_once('@')?;
    if !head.starts_with("voice.") {
        return None;
    }
    if let Some((code, pair)) = head.split_once('|')
        && let Some((k, v)) = pair.split_once('=')
    {
        return Some((code, json!({k: v}), msg));
    }
    Some((head, Value::Null, msg))
}

fn voice_error_response(status: u16, message: &str) -> Response {
    if let Some((code, params, clean)) = parse_coded_err(message) {
        Response::error_code(status, code, params, clean)
    } else {
        Response::error(status, message)
    }
}

pub fn get(shared: &Path, path: &str) -> Response {
    if path == "/app/voice/summary/models" {
        return Response::error(405, text("此操作只接受 POST", "This action requires POST"));
    }
    let extension = crate::settings::extension_on(shared, "voice");
    let root = root(shared);
    let result: Result<Value, String> = (|| {
        if path == "/app/voice/cache" {
            return Ok(json!({"bytes": storage::cache_bytes(&root)?}));
        }
        let settings = storage::read_settings(&root)?;
        let keys = storage::read_keys(&root)?;
        if path == "/app/voice" {
            let mut state = storage::public_state(settings, &keys);
            state["extension"] = json!(extension);
            state["enabled"] = json!(extension);
            return Ok(state);
        }
        let (kind, engine) = path
            .strip_prefix("/app/voice/voices/")
            .map(|engine| ("voices", engine))
            .or_else(|| {
                path.strip_prefix("/app/voice/models/")
                    .map(|engine| ("models", engine))
            })
            .filter(|(_, engine)| valid_engine(engine))
            .ok_or_else(|| text("未知语音引擎", "Unknown voice engine"))?;
        if (kind, engine) == ("models", "minimax") {
            return Ok(listed(&minimax::models()));
        }
        // Catalogs never contact the network while the voice extension is off.
        if !extension {
            return Err(text(
                "语音播报扩展未开启，请先在「设置 → 扩展」开启",
                "Voice playback extension is off. Turn it on in Settings → Extensions first.",
            )
            .into());
        }
        Ok(listed(&catalog(&settings, &keys, engine, kind)?))
    })();
    match result {
        Ok(value) => Response::json(&value),
        Err(error) => voice_error_response(400, &error),
    }
}

/// With the extension off nothing here reaches a voice service or changes what was set up; the
/// state still reads (as off) and the audio cache can still be measured and cleared (ADR-0181).
pub(crate) fn extension_refusal(shared: &Path, path: &str) -> Option<Response> {
    let open = matches!(
        path,
        "/app/voice" | "/app/voice/cache" | "/app/voice/cache/clear"
    );
    (!open && !crate::settings::extension_on(shared, "voice")).then(extension_off)
}

fn extension_off() -> Response {
    Response::error_code(
        409,
        "voice.extension_off",
        Value::Null,
        "Voice playback extension is off",
    )
}

pub fn request(
    shared: &Path,
    path: &str,
    method: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    if let Some(refused) = extension_refusal(shared, path) {
        return refused;
    }
    if method == "GET" {
        return get(shared, path);
    }
    if method != "POST" {
        return Response::error(405, text("此操作只接受 POST", "This action requires POST"));
    }
    if action != Some("1") {
        return Response::error(403, text("缺少操作请求头", "Missing action header"));
    }
    if body.len() > 200_000 {
        return Response::error(
            400,
            text(
                "语音请求不能超过 200000 字节",
                "Voice request cannot exceed 200,000 bytes",
            ),
        );
    }
    let payload: Value = match serde_json::from_slice(body) {
        Ok(v) => v,
        Err(_) if path == "/app/voice/cache/clear" && body.is_empty() => json!({}),
        Err(_) => {
            return Response::error(
                400,
                text(
                    "语音请求必须为 JSON 对象",
                    "Voice request must be a JSON object",
                ),
            );
        }
    };
    let root = root(shared);
    let result = match path {
        "/app/voice" if !crate::settings::extension_on(shared, "voice") => return extension_off(),
        "/app/voice" => crate::settings::pin_extension_if_missing(shared, "voice")
            .and_then(|()| storage::save_settings(&root, &payload))
            .map(|()| get(shared, "/app/voice")),
        "/app/voice/key" => crate::settings::pin_extension_if_missing(shared, "voice")
            .and_then(|()| storage::save_key(&root, &payload))
            .map(|()| {
                CATALOGS.lock().unwrap_or_else(|e| e.into_inner()).clear();
                get(shared, "/app/voice")
            }),
        "/app/voice/speak" => speak(&root, &payload),
        "/app/voice/cache/clear" => {
            storage::clear_cache(&root).map(|()| Response::json(&json!({"cleared": true})))
        }
        "/app/voice/summary/models" => summary_models(&root),
        "/app/voice/chatgpt/start" => crate::settings::pin_extension_if_missing(shared, "voice")
            .and_then(|()| summary::chatgpt::start(&root, shared))
            .map(|()| get(shared, "/app/voice")),
        "/app/voice/chatgpt/sign-out" => crate::settings::pin_extension_if_missing(shared, "voice")
            .and_then(|()| summary::chatgpt::sign_out(&root))
            .map(|()| get(shared, "/app/voice")),
        _ => return Response::error(404, text("没有此语音路由", "Unknown voice route")),
    };
    match result {
        Ok(response) => response,
        Err(error) => voice_error_response(400, &error),
    }
}

fn summary_models(root: &Path) -> Result<Response, String> {
    let settings = storage::read_settings(root)?;
    let keys = storage::read_keys(root)?;
    let key = summary::key_of(&keys, &settings["summary"]);
    let models = summary::models(root, &settings["summary"], key)?;
    Ok(Response::json(&summary::listed(&models)))
}

fn speak(root: &Path, payload: &Value) -> Result<Response, String> {
    let settings = storage::read_settings(root)?;
    let family = match payload.get("family") {
        None | Some(Value::Null) => "default",
        Some(Value::String(s))
            if s == "default" || crate::characters::FAMILIES.contains(&s.as_str()) =>
        {
            s.as_str()
        }
        _ => return Err(text("未知模型家族", "Unknown model family").into()),
    };
    let boss = match payload.get("boss") {
        None => false,
        Some(Value::Bool(boss)) => *boss,
        _ => return Err(text("boss 必须为布尔值", "boss must be a boolean").into()),
    };
    let (text, to_summarize) = source_text(payload, &settings)?;
    if text.is_empty() && to_summarize.is_none() {
        return Ok(no_audio());
    }
    let engine = settings["engine"].as_str().unwrap_or("elevenlabs");
    let keys = storage::read_keys(root)?;
    let key = keys[engine]
        .as_str()
        .filter(|key| !key.is_empty())
        .ok_or_else(|| {
            coded_err(
                "voice.api_key_missing",
                "Save the API key for the selected voice engine first",
            )
        })?;
    let scene = scene::Scene::of(payload, boss);
    let text = match to_summarize {
        Some(full_text) => {
            let summary_key = summary::key_of(&keys, &settings["summary"]);
            let prompt_lang = summary::prompt_lang(&settings["summary"], &full_text);
            let mut options = settings["summary"].clone();
            options["persona"] = json!(persona_for(&settings, family, boss, prompt_lang));
            options["identity"] = json!(scene.identity_for(prompt_lang.is_english()));
            options["code"] = settings["code"].clone();
            // A failed summary stops the speech: speaking the opening instead would be a
            // different message from the one the user asked to hear.
            summary::summarize(root, &full_text, &options, summary_key)?
        }
        None => text,
    };
    let voice = select_voice(payload, family, &settings, &keys, engine)?;
    let model = model(&settings, engine);
    let cache_key = audio_key(&settings, engine, &voice, &text);
    if let Some(audio) = storage::cached(root, &cache_key, "mp3") {
        return Ok(Response::ok("audio/mpeg", audio).with_notice(None));
    }
    let audio = match engine {
        "elevenlabs" => elevenlabs::synthesize(key, model, &voice, &text),
        "minimax" => minimax::synthesize(
            key,
            model,
            &voice,
            &text,
            settings["minimax_region"].as_str().unwrap_or("cn"),
        ),
        _ => Err(crate::preferences::general::text("未知语音引擎", "Unknown voice engine").into()),
    }?;
    if audio.is_empty() {
        return Err(crate::preferences::general::text(
            "语音服务未返回音频",
            "Voice service did not return audio",
        )
        .into());
    }
    storage::cache(root, &cache_key, &audio, "mp3")?;
    Ok(Response::ok("audio/mpeg", audio).with_notice(None))
}

fn resolve_persona<'a>(
    settings: &'a Value,
    family: &str,
    lang: summary::PromptLang,
) -> Option<&'a str> {
    let saved = settings["personas"][family]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())?;
    if storage::is_default_persona(family, saved) {
        storage::default_persona(family, lang).or(Some(saved))
    } else {
        Some(saved)
    }
}

fn persona_for(settings: &Value, family: &str, boss: bool, lang: summary::PromptLang) -> String {
    let character = resolve_persona(settings, family, lang);
    let boss_role = boss
        .then(|| resolve_persona(settings, "boss", lang))
        .flatten();
    match (character, boss_role) {
        (Some(character), Some(role)) => format!(
            "{character}\n{}{role}",
            text_for(
                lang.as_str(),
                "作为主管时的角色设定补充（只补充当前作为主管的定位，不覆盖上面的角色人设与口吻）：",
                "Supervisor role supplement (adds only your current supervisor role without overriding the character persona or tone above): ",
            )
        ),
        (Some(character), None) => character.to_string(),
        (None, Some(role)) => role.to_string(),
        (None, None) => String::new(),
    }
}

fn audio_key(settings: &Value, engine: &str, voice: &str, text: &str) -> String {
    storage::hash(
        &json!([
            engine,
            model(settings, engine),
            voice,
            settings["minimax_region"],
            text
        ])
        .to_string(),
    )
}

fn source_text(payload: &Value, settings: &Value) -> Result<(String, Option<String>), String> {
    let raw = payload["text"]
        .as_str()
        .ok_or_else(|| text("缺少发言文本", "Missing speech text"))?;
    let full = payload["full"]
        .as_bool()
        .ok_or_else(|| text("full 必须为布尔值", "full must be a boolean"))?;
    let summary_enabled = settings["summary"]["enabled"] == true;
    let code = settings["code"].as_str().unwrap_or("skip");
    let language = if summary_enabled && !full {
        settings["summary"]["language"].as_str().unwrap_or("source")
    } else {
        "source"
    };
    // With summaries on, every message is spoken through the summary model, which knows who
    // speaks to whom; only a full read, like a voice sample, is read as written.
    if !summary_enabled || full {
        return Ok((text::clean_with_code(raw, full, code, language), None));
    }
    let cleaned = text::clean_with_code(raw, true, code, language);
    if cleaned.is_empty() {
        return Ok((cleaned, None));
    }
    Ok((
        String::new(),
        Some(cleaned.chars().take(SUMMARY_INPUT_CHARS).collect()),
    ))
}

fn no_audio() -> Response {
    let mut response = Response::ok("audio/mpeg", vec![]);
    response.status = 204;
    response
}

fn select_voice(
    payload: &Value,
    family: &str,
    settings: &Value,
    keys: &Value,
    engine: &str,
) -> Result<String, String> {
    let selected = payload
        .get("voice")
        .or_else(|| settings["voices"].get(family));
    if let Some(value) = selected {
        return value
            .as_str()
            .filter(|id| valid_voice(id))
            .map(str::to_string)
            .ok_or_else(|| text("音色 ID 无效", "Invalid voice ID").into());
    }
    let voices = catalog(settings, keys, engine, "voices")?;
    let index = crate::characters::FAMILIES
        .iter()
        .position(|item| *item == family)
        .unwrap_or(crate::characters::FAMILIES.len());
    Ok(voices[index % voices.len()].id.clone())
}

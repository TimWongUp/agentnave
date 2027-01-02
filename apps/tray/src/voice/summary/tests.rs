use super::*;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::thread;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

#[derive(Clone)]
struct Reply {
    status: u16,
    body: Value,
}

#[derive(Clone)]
struct Recorded {
    path: String,
    headers: String,
    body: Vec<u8>,
}

struct FakeServer {
    root: String,
    stop: Arc<AtomicBool>,
    worker: Option<thread::JoinHandle<Vec<Recorded>>>,
}

fn header_end(bytes: &[u8]) -> Option<usize> {
    bytes.windows(4).position(|window| window == b"\r\n\r\n")
}

fn content_length(headers: &str) -> usize {
    headers
        .lines()
        .find_map(|line| {
            let (name, value) = line.split_once(':')?;
            name.eq_ignore_ascii_case("content-length")
                .then(|| value.trim().parse().ok())
                .flatten()
        })
        .unwrap_or(0)
}

fn read_request(stream: &mut TcpStream) -> std::io::Result<Recorded> {
    let mut bytes = Vec::new();
    let end = loop {
        if let Some(end) = header_end(&bytes) {
            break end;
        }
        let mut chunk = [0; 4096];
        let read = stream.read(&mut chunk)?;
        if read == 0 {
            return Err(std::io::ErrorKind::UnexpectedEof.into());
        }
        bytes.extend_from_slice(&chunk[..read]);
    };
    let headers = String::from_utf8_lossy(&bytes[..end]).into_owned();
    let length = content_length(&headers);
    while bytes.len() < end + 4 + length {
        let mut chunk = [0; 4096];
        let read = stream.read(&mut chunk)?;
        if read == 0 {
            return Err(std::io::ErrorKind::UnexpectedEof.into());
        }
        bytes.extend_from_slice(&chunk[..read]);
    }
    let path = headers
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .unwrap_or("")
        .to_string();
    Ok(Recorded {
        path,
        headers,
        body: bytes[end + 4..end + 4 + length].to_vec(),
    })
}

fn error_of<T>(result: Result<T, String>) -> String {
    result.err().expect("expected an error")
}

fn error(result: Result<Response, String>) -> String {
    match result {
        Ok(_) => panic!("expected an error"),
        Err(error) => error,
    }
}

impl FakeServer {
    fn start<F>(count: usize, mut respond: F) -> Self
    where
        F: FnMut(&Recorded) -> Reply + Send + 'static,
    {
        const IDLE_TIMEOUT: Duration = Duration::from_secs(15);
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let address = listener.local_addr().unwrap();
        let stop = Arc::new(AtomicBool::new(false));
        let worker_stop = stop.clone();
        let worker = thread::spawn(move || {
            let mut last_activity = Instant::now();
            let mut requests = Vec::new();
            while requests.len() < count
                && !worker_stop.load(Ordering::Acquire)
                && last_activity.elapsed() < IDLE_TIMEOUT
            {
                let Ok((mut stream, _)) = listener.accept() else {
                    thread::sleep(Duration::from_millis(2));
                    continue;
                };
                if worker_stop.load(Ordering::Acquire) {
                    break;
                }
                stream.set_nonblocking(false).unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let request = match read_request(&mut stream) {
                    Ok(request) => request,
                    Err(_) => continue,
                };
                let reply = respond(&request);
                let (content_type, body) = match &reply.body {
                    Value::String(raw) => ("text/event-stream", raw.clone()),
                    value => ("application/json", value.to_string()),
                };
                let _ = write!(
                    stream,
                    "HTTP/1.1 {} X\r\nContent-Type: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    reply.status,
                    content_type,
                    body.len(),
                    body
                );
                requests.push(request);
                last_activity = Instant::now();
            }
            requests
        });
        Self {
            root: format!("http://{address}"),
            stop,
            worker: Some(worker),
        }
    }

    fn finish(mut self) -> Vec<Recorded> {
        self.worker.take().unwrap().join().unwrap()
    }
}

impl Drop for FakeServer {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(worker) = self.worker.take() {
            let _ = TcpStream::connect(
                self.root
                    .trim_start_matches("http://")
                    .trim_end_matches("/v1"),
            );
            let _ = worker.join();
        }
    }
}

fn summary_settings(root: &str, provider: &str, model: &str) -> Value {
    json!({"enabled":true,"provider":provider,"base_url":root,"model":model})
}

fn catalog() -> Reply {
    Reply {
        status: 200,
        body: json!({"data":[
            {
                "id":"opencode-go/deepseek-v4.1-flash",
                "display_name":"DeepSeek V4.1 Flash",
                "owned_by":"opencode-go",
                "reasoning_levels":["low","max","low"],
                "supported_reasoning_levels":[{"effort":"medium"},{"effort":"low"},{"effort":"high"}]
            },
            {"id":"anthropic/haiku","display_name":"Claude Haiku","owned_by":"anthropic"},
            {"id":"opencode-go/deepseek-v4.1-flash","display_name":"Duplicate retained","owned_by":"opencode-go"}
        ]}),
    }
}

fn chat(summary: &str) -> Reply {
    Reply {
        status: 200,
        body: json!({"choices":[{"finish_reason":"stop","message":{"content":summary}}]}),
    }
}

#[test]
fn magpie_identity_catalog_display_names_and_low_reasoning_are_preserved() {
    let server = FakeServer::start(5, |request| match request.path.as_str() {
        "/api/hello" => Reply {
            status: 200,
            body: json!({"name":"magpie","version":"test"}),
        },
        "/v1/models" => catalog(),
        "/v1/chat/completions" => chat("先说结论。理由是改动直接。主要分歧在费用。"),
        _ => Reply {
            status: 404,
            body: json!({}),
        },
    });
    let settings = summary_settings("", "magpie", "opencode-go/deepseek-v4.1-flash");
    let (base, key, magpie) = endpoint_at(&settings, "", Some(&server.root)).unwrap();
    assert!(magpie);
    assert_eq!(key, MAGPIE_KEY);
    let models = models_at(&base, &key).unwrap();
    assert_eq!(models.len(), 3);
    assert_eq!(models[0].id, "opencode-go/deepseek-v4.1-flash");
    assert_eq!(models[0].display_name, "DeepSeek V4.1 Flash");
    assert_eq!(models[0].owned_by.as_deref(), Some("opencode-go"));
    assert_eq!(models[0].reasoning_levels, ["low", "max", "medium", "high"]);
    assert_eq!(models[1].id, "anthropic/haiku");
    assert_eq!(listed(&models)[0]["display_name"], "DeepSeek V4.1 Flash");
    assert_eq!(listed(&models)[0]["owned_by"], "opencode-go");
    assert_eq!(
        listed(&models)[0]["reasoning_levels"],
        json!(["low", "max", "medium", "high"])
    );

    let directory = tempfile::tempdir().unwrap();
    assert!(
        summarize_at(
            directory.path(),
            "这是一段需要摘要的长发言。",
            &settings,
            "",
            Some(&server.root)
        )
        .unwrap()
        .contains("先说结论")
    );
    let requests = server.finish();
    assert_eq!(requests.len(), 5);
    assert!(
        requests[0]
            .headers
            .contains(&format!("authorization: Bearer {MAGPIE_KEY}"))
            || requests[0]
                .headers
                .contains(&format!("Authorization: Bearer {MAGPIE_KEY}"))
    );
    assert!(requests[0].headers.contains(USER_AGENT));
    let body: Value = serde_json::from_slice(&requests[4].body).unwrap();
    assert_eq!(body["model"], "opencode-go/deepseek-v4.1-flash");
    assert_eq!(body["reasoning_effort"], "low");
    assert_eq!(body["stream"], false);
    assert_eq!(body["max_tokens"], 1000);
}

#[test]
fn explicit_effort_is_sent_exactly_and_unsupported_effort_is_not_sent() {
    let server = FakeServer::start(3, |request| match request.path.as_str() {
        "/api/hello" => Reply {
            status: 200,
            body: json!({"name":"magpie"}),
        },
        "/v1/models" => catalog(),
        "/v1/chat/completions" => chat("结论不变。理由清楚。分歧保留。"),
        _ => Reply {
            status: 404,
            body: json!({}),
        },
    });
    let mut settings = summary_settings("", "magpie", "opencode-go/deepseek-v4.1-flash");
    settings["effort"] = json!("max");
    let directory = tempfile::tempdir().unwrap();
    summarize_at(
        directory.path(),
        "这是一段需要摘要的长发言。",
        &settings,
        "",
        Some(&server.root),
    )
    .unwrap();
    let requests = server.finish();
    let body: Value = serde_json::from_slice(&requests[2].body).unwrap();
    assert_eq!(body["reasoning_effort"], "max");

    let unsupported = FakeServer::start(2, |request| match request.path.as_str() {
        "/api/hello" => Reply {
            status: 200,
            body: json!({"name":"magpie"}),
        },
        "/v1/models" => catalog(),
        _ => Reply {
            status: 200,
            body: json!({"choices":[{"finish_reason":"stop","message":{"content":"不应发送"}}]}),
        },
    });
    settings["effort"] = json!("ultra");
    let error = summarize_at(
        directory.path(),
        "另一段需要摘要的长发言。",
        &settings,
        "",
        Some(&unsupported.root),
    )
    .unwrap_err();
    assert!(error.contains("不支持"));
    assert_eq!(unsupported.finish().len(), 2);
}

#[test]
fn summary_model_route_returns_complete_ordered_metadata() {
    let server = FakeServer::start(1, |_| catalog());
    let directory = tempfile::tempdir().unwrap();
    let settings = json!({
        "enabled":false,
        "engine":"elevenlabs",
        "rate":"normal",
        "minimax_region":"cn",
        "models":{},
        "voices":{},
        "summary":summary_settings(&server.root, "custom", "opencode-go/deepseek-v4.1-flash")
    });
    crate::settings::switch(directory.path(), json!({"voice": false}));
    storage::save_settings(directory.path(), &settings).unwrap();
    let path = "/app/voice/summary/models";
    assert_eq!(
        super::super::request(directory.path(), path, "POST", Some("1"), b"{}").status,
        409
    );
    crate::settings::switch(directory.path(), json!({"voice": true}));
    assert_eq!(get(directory.path(), path).status, 405);
    assert_eq!(
        super::super::request(directory.path(), path, "POST", None, b"{}").status,
        403
    );
    // Even with legacy voice.json#enabled == false, the extension switch alone unlocks summary models.
    let response = super::super::request(directory.path(), path, "POST", Some("1"), b"{}");
    assert_eq!(response.status, 200);
    let models: Value = serde_json::from_slice(&response.body).unwrap();
    assert_eq!(models.as_array().unwrap().len(), 3);
    assert_eq!(models[0]["id"], "opencode-go/deepseek-v4.1-flash");
    assert_eq!(models[0]["display_name"], "DeepSeek V4.1 Flash");
    assert_eq!(models[0]["owned_by"], "opencode-go");
    assert_eq!(
        models[0]["reasoning_levels"],
        json!(["low", "max", "medium", "high"])
    );
    assert_eq!(models[2]["id"], "opencode-go/deepseek-v4.1-flash");
    assert_eq!(server.finish().len(), 1);
}

#[test]
fn anthropic_headers_follow_the_endpoint_instead_of_the_key_prefix() {
    for (base, key, anthropic) in [
        ("https://api.anthropic.com/v1", "rotated-key", true),
        ("https://api.openai.com/v1", "sk-ant-other", false),
    ] {
        let request = request(
            summary_client().unwrap().get(format!("{base}/models")),
            key,
            base,
        )
        .build()
        .unwrap();
        let headers = request.headers();
        assert_eq!(headers.contains_key("x-api-key"), anthropic);
        assert_eq!(headers.contains_key("anthropic-version"), anthropic);
        assert_eq!(headers["authorization"], format!("Bearer {key}"));
        if anthropic {
            assert_eq!(headers["x-api-key"], key);
        }
    }
}

#[test]
fn custom_urls_are_https_or_loopback_without_credentials_query_or_fragment() {
    assert_eq!(
        normalize_base_url("https://api.example.com/v1/").unwrap(),
        "https://api.example.com/v1"
    );
    assert!(normalize_base_url("http://127.0.0.1:8080/v1").is_ok());
    assert!(normalize_base_url("http://[::1]:8080/v1").is_ok());
    for invalid in [
        "http://api.example.com/v1",
        "https://user@api.example.com/v1",
        "https://@api.example.com/v1",
        "https:user:pass@api.example.com/v1",
        "https://api.example.com/v1?key=bad",
        "https://api.example.com/v1#bad",
    ] {
        assert!(normalize_base_url(invalid).is_err(), "{invalid}");
    }
}

#[test]
fn summary_output_rejects_empty_symbols_and_length_without_cutting_complete_speech() {
    for choice in [
        json!({"finish_reason":"stop","message":{"content":""}}),
        json!({"finish_reason":"stop","message":{"content":"……！？"}}),
        json!({"finish_reason":"length","message":{"content":"有内容"}}),
    ] {
        assert!(output(&json!({"choices":[choice]})).is_err());
    }
    let content = format!("{}。{}。", "甲".repeat(200), "乙".repeat(200));
    let value = json!({"choices":[{"finish_reason":"stop","message":{"content":content}}]});
    let generated = output(&value).unwrap();
    assert_eq!(generated, content);
    assert!(generated.ends_with('。'));
}

#[test]
fn a_summary_past_three_times_its_limit_is_cut_at_a_sentence_end() {
    let server = FakeServer::start(2, |request| {
        if request.path.ends_with("/models") {
            return Reply {
                status: 200,
                body: json!({"data":[{"id":"model"}]}),
            };
        }
        chat(&"这一句一共有十个字。".repeat(60))
    });
    let directory = tempfile::tempdir().unwrap();
    let settings = summary_settings(&server.root, "custom", "model");
    let summary = summarize(directory.path(), "很长的原话", &settings, "").unwrap();
    assert_eq!(summary, "这一句一共有十个字。".repeat(45));
}

#[test]
fn a_summary_cut_to_only_symbols_is_rejected_without_caching() {
    let server = FakeServer::start(2, |request| {
        if request.path.ends_with("/models") {
            return Reply {
                status: 200,
                body: json!({"data":[{"id":"model"}]}),
            };
        }
        chat(&format!("{}有内容", "…".repeat(500)))
    });
    let directory = tempfile::tempdir().unwrap();
    let settings = summary_settings(&server.root, "custom", "model");
    assert_eq!(
        error_of(summarize(directory.path(), "原话", &settings, "")),
        "摘要服务返回了空结果"
    );
    assert!(!directory.path().join("voice-cache").exists());
}

#[test]
fn summary_cache_deduplicates_and_model_or_effort_changes_invalidate() {
    let first_chat = AtomicBool::new(true);
    let server = FakeServer::start(10, move |request| {
        if request.path.ends_with("/models") {
            return Reply {
                status: 200,
                body: json!({"data":[
                    {"id":"model-a","reasoning_levels":["low","high"]},
                    {"id":"model-b","reasoning_levels":["low","high"]}
                ]}),
            };
        }
        let _: Value = serde_json::from_slice(&request.body).unwrap();
        if first_chat.swap(false, Ordering::AcqRel) {
            thread::sleep(Duration::from_millis(150));
        }
        chat("摘要完成：相同长发言。理由清楚。分歧保留。")
    });
    let directory = Arc::new(tempfile::tempdir().unwrap());
    let mut configured = summary_settings(&server.root, "custom", "model-a");
    configured["effort"] = json!("low");
    let settings = Arc::new(configured);
    let base = normalize_base_url(&server.root).unwrap();
    // Hold other cache inputs fixed so the version change alone rejects an old valid summary.
    for (version, cached) in [
        (PROMPT_VERSION, "……"),
        ("message-compression-v2", "旧的第三人称总结。"),
    ] {
        let cache_key = storage::hash(
            &json!([
                version,
                PromptLang::Zh.as_str(),
                base,
                "model-a",
                storage::hash(""),
                "low",
                "low",
                fixed_prompt(DEFAULT_PROMPT, &settings),
                "",
                "",
                "相同长发言"
            ])
            .to_string(),
        );
        storage::cache(directory.path(), &cache_key, cached.as_bytes(), "txt").unwrap();
    }
    // One catalog read serves every later summary of the same model.
    assert!(catalog_levels(&base, "", "model-a").unwrap().is_some());
    let workers: Vec<_> = (0..2)
        .map(|_| {
            let directory = directory.clone();
            let settings = settings.clone();
            thread::spawn(move || summarize(directory.path(), "相同长发言", &settings, "").unwrap())
        })
        .collect();
    for worker in workers {
        assert_eq!(
            worker.join().unwrap(),
            "摘要完成：相同长发言。理由清楚。分歧保留。"
        );
    }
    assert_eq!(
        summarize(directory.path(), "相同长发言", &settings, "").unwrap(),
        "摘要完成：相同长发言。理由清楚。分歧保留。"
    );
    let mut high = summary_settings(&server.root, "custom", "model-a");
    high["effort"] = json!("high");
    summarize(directory.path(), "相同长发言", &high, "").unwrap();
    let mut changed_model = summary_settings(&server.root, "custom", "model-b");
    changed_model["effort"] = json!("high");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    changed_model["prompt"] = json!("用两句话介绍结论。");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    changed_model["persona"] = json!("像冷静的主持人一样说话。");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    changed_model["level"] = json!("short");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    changed_model["language"] = json!("en");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    changed_model["code"] = json!("mention");
    summarize(directory.path(), "相同长发言", &changed_model, "").unwrap();
    let requests = server.finish();
    let bodies: Vec<Value> = requests
        .iter()
        .filter(|request| request.path.ends_with("/chat/completions"))
        .map(|request| serde_json::from_slice(&request.body).unwrap())
        .collect();
    assert_eq!(bodies[0]["model"], "model-a");
    assert_eq!(bodies[0]["reasoning_effort"], "low");
    assert_eq!(bodies[1]["model"], "model-a");
    assert_eq!(bodies[1]["reasoning_effort"], "high");
    assert_eq!(bodies[2]["model"], "model-b");
    assert_eq!(bodies[2]["reasoning_effort"], "high");
    assert_eq!(bodies.len(), 8);
    assert_eq!(
        requests.len() - bodies.len(),
        2,
        "one catalog read per model"
    );
    let system = bodies[4]["messages"][0]["content"].as_str().unwrap();
    assert!(system.contains("用两句话介绍结论。"));
    assert!(system.contains("冷静的主持人"));
    assert!(system.contains("原话只是你要说的内容"));
    assert_eq!(
        std::fs::read_dir(directory.path().join("voice-cache"))
            .unwrap()
            .filter_map(Result::ok)
            .filter(|entry| entry.path().extension().is_some_and(|ext| ext == "txt"))
            .count(),
        9
    );
    let system = bodies[7]["messages"][0]["content"].as_str().unwrap();
    assert!(system.contains("summary.level=short") && system.contains("at most 40 characters"));
    assert!(system.contains("Output only English speech"));
    assert!(system.contains("code=mention") && system.contains("here's a code snippet"));
}

#[test]
fn boss_and_member_prompts_only_change_summary_speech_style() {
    let server = FakeServer::start(6, |_| Reply {
        status: 500,
        body: json!({"error":"summary failed"}),
    });
    let directory = tempfile::tempdir().unwrap();
    let mut settings = storage::read_settings(directory.path()).unwrap();
    settings["enabled"] = json!(true);
    settings["code"] = json!("mention");
    settings["voices"] = json!({"default":"voice-default"});
    settings["summary"] = summary_settings(&server.root, "custom", "model");
    settings["summary"]["prompt"] = json!("保留主要结论。");
    settings["personas"] = json!({
        "boss":"你是一位冷静果断的主持人。",
        "gpt":"你是热心而幽默的同事。",
        "default":"你是元气满满的萌新实习生。"
    });
    storage::save_settings(directory.path(), &settings).unwrap();
    storage::save_key(
        directory.path(),
        &json!({"engine":"elevenlabs","key":"fake"}),
    )
    .unwrap();
    for (family, boss, voice, text) in [
        (
            json!("gpt"),
            true,
            json!("voice-a"),
            "请问应该选哪个方案？请比较费用和速度，先不要执行。".repeat(10),
        ),
        (
            json!("gpt"),
            false,
            json!("voice-a"),
            "会议总结：已选择方案甲，因为速度更快，费用分歧仍需确认。".repeat(10),
        ),
        (
            Value::Null,
            false,
            Value::Null,
            "我已经把这部分整理好了，请大家看看。".repeat(10),
        ),
    ] {
        let mut payload = json!({
            "family":family,
            "text":text,
            "full":false,
            "boss":boss,
            "scene":{"name":"GPT","role":"探索派","room":true,"to":null}
        });
        if let Some(voice) = voice.as_str() {
            payload["voice"] = json!(voice);
        }
        let failed = error(speak(directory.path(), &payload));
        assert!(
            failed.starts_with("@voice.service_unavailable|status=500@"),
            "{failed}"
        );
    }
    let requests = server.finish();
    // Both speakers' summaries are one conversation, so the endpoint can reuse its prompt cache.
    let session = |index: usize| {
        requests[index].headers.lines().find_map(|line| {
            line.to_lowercase()
                .strip_prefix("x-session-id:")
                .map(|v| v.trim().to_string())
        })
    };
    assert!(session(1).is_some() && session(1) == session(3) && session(1) == session(5));
    let default_body: Value = serde_json::from_slice(&requests[5].body).unwrap();
    let default_system = default_body["messages"][0]["content"].as_str().unwrap();
    assert!(default_system.contains("你是元气满满的萌新实习生。"));
    assert!(!default_system.contains("你是一位冷静果断的主持人。"));
    for (index, is_boss) in [(1, true), (3, false)] {
        let body: Value = serde_json::from_slice(&requests[index].body).unwrap();
        let system = body["messages"][0]["content"].as_str().unwrap();
        assert!(system.contains("你是热心而幽默的同事。"));
        assert_eq!(system.contains("你是一位冷静果断的主持人。"), is_boss);
        assert_eq!(
            system.contains(
                "作为主管时的角色设定补充（只补充当前作为主管的定位，不覆盖上面的角色人设与口吻）"
            ),
            is_boss
        );
        // Messages differ only after the fixed head, which providers can then cache.
        let mut options = settings["summary"].clone();
        options["code"] = json!("mention");
        assert!(system.starts_with(&fixed_prompt("保留主要结论。", &options)));
        assert!(system.contains("code=mention") && system.contains("原话含代码提示时保留该提示"));
        assert!(system.contains("保留主要结论。"));
        assert!(system.contains("不替自己回答") && system.contains("不说成已完成"));
        assert!(system.contains("不看你是主管还是员工"));
        assert!(system.contains("你的人设（性格、措辞与口吻）"));
        assert!(system.contains(if index == 1 {
            "你是这个工作区的主管"
        } else {
            "你是员工 GPT，职责是「探索派」"
        }));
        // The limit is said last in both messages, after the persona and after the original.
        assert!(system.ends_with("不超过 150 字，三句以内（at most 150 characters, three sentences or fewer）；放不下就删细节，人设的语气也不能把话拉长。"));
        let original = body["messages"][1]["content"].as_str().unwrap();
        assert!(original.starts_with("下面是你要说的原话"));
        assert!(original.ends_with("你说出来的话不超过 150 字，三句以内（at most 150 characters, three sentences or fewer）。"));
        assert!(original.contains(if index == 1 {
            "请问应该选哪个方案？"
        } else {
            "会议总结：已选择方案甲"
        }));
    }
}

#[test]
fn every_message_is_summarized_and_a_failed_summary_stops_with_error() {
    let directory = tempfile::tempdir().unwrap();
    let mut settings = json!({
        "enabled":true,
        "engine":"elevenlabs",
        "rate":"normal",
        "minimax_region":"cn",
        "models":{},
        "voices":{},
        "summary":summary_settings("http://127.0.0.1:9/v1", "custom", "model")
    });
    storage::save_settings(directory.path(), &settings).unwrap();
    let short = error(speak(
        directory.path(),
        &json!({"family":null,"text":"这是一句短话。","full":true}),
    ));
    assert!(short.starts_with("@voice.api_key_missing@"), "{short}");
    let long = error(speak(
        directory.path(),
        &json!({"family":null,"text":"字".repeat(51),"full":true}),
    ));
    assert!(long.starts_with("@voice.api_key_missing@"), "{long}");

    let server = FakeServer::start(2, |_| Reply {
        status: 500,
        body: json!({"error":"summary failed"}),
    });
    settings["summary"] = summary_settings(&server.root, "custom", "model");
    storage::save_settings(directory.path(), &settings).unwrap();
    storage::save_key(
        directory.path(),
        &json!({"engine":"elevenlabs","key":"fake-tts-key"}),
    )
    .unwrap();
    // Even a short message goes to the summary model, and a failed summary speaks nothing.
    let raw = "这是一句短话。";
    let failed = super::super::request(
        directory.path(),
        "/app/voice/speak",
        "POST",
        Some("1"),
        &serde_json::to_vec(&json!({"family":null,"text":raw,"full":false,"voice":"voice-a"}))
            .unwrap(),
    );
    assert_eq!(failed.status, 400);
    let body: Value = serde_json::from_slice(&failed.body).unwrap();
    let message = body["error"].as_str().unwrap();
    assert_eq!(body["code"], "voice.service_unavailable");
    assert_eq!(body["params"]["status"], "500");
    assert!(message.contains("500"), "{message}");
    assert!(
        !message.contains("@voice."),
        "internal code leaked: {message}"
    );
    let requests = server.finish();
    assert_eq!(requests.len(), 2);
    assert!(requests[0].path.ends_with("/models"));
    assert!(requests[1].path.ends_with("/chat/completions"));
    let body: Value = serde_json::from_slice(&requests[1].body).unwrap();
    assert!(body["reasoning_effort"].is_null());
}

#[test]
fn summary_limits_and_magpie_config_are_explicit() {
    let directory = tempfile::tempdir().unwrap();
    let settings = json!({
        "enabled":true,
        "engine":"elevenlabs",
        "rate":"normal",
        "minimax_region":"cn",
        "models":{},
        "voices":{},
        "summary":summary_settings("http://127.0.0.1:9/v1", "custom", "model")
    });
    storage::save_settings(directory.path(), &settings).unwrap();
    // A very long message is no longer refused; it still needs the engine's key.
    assert!(
        error(speak(
            directory.path(),
            &json!({"family":null,"text":"字".repeat(30_001),"full":true}),
        ))
        .starts_with("@voice.api_key_missing@")
    );
    assert!(
        error(speak(
            directory.path(),
            &json!({"family":null,"text":"字".repeat(51),"full":true,"preview":true}),
        ))
        .starts_with("@voice.api_key_missing@")
    );
    assert_eq!(
        super::super::request(
            directory.path(),
            "/app/voice/speak",
            "POST",
            Some("1"),
            &vec![b' '; 200_001],
        )
        .status,
        400
    );

    let config = tempfile::tempdir().unwrap();
    let magpie = config.path().join("magpie");
    std::fs::create_dir_all(&magpie).unwrap();
    let path = magpie.join("settings.json");
    std::fs::write(&path, r#"{"port":4312,"private":"not read"}"#).unwrap();
    let before = std::fs::read(&path).unwrap();
    assert_eq!(magpie_port_in(Some(config.path()), None), 4312);
    assert_eq!(std::fs::read(path).unwrap(), before);
    assert_eq!(
        magpie_port_in(Some(&config.path().join("missing")), None),
        3425
    );
}

#[test]
fn each_platform_keeps_its_own_key_and_needs_one() {
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    let settings = json!({"provider":"deepseek"});
    assert!(
        error_of(endpoint_at(&settings, "", None))
            .contains("voice.summary_key_missing|platform=deepseek")
    );
    let (base, key, magpie) = endpoint_at(&settings, "k", None).unwrap();
    assert_eq!(
        (base.as_str(), key.as_str(), magpie),
        ("https://api.deepseek.com/v1", "k", false)
    );
    storage::save_key(root, &json!({"engine":"summary:deepseek","key":"ds"})).unwrap();
    storage::save_key(root, &json!({"engine":"summary","key":"mine"})).unwrap();
    let keys = storage::read_keys(root).unwrap();
    assert_eq!(key_of(&keys, &settings), "ds");
    assert_eq!(key_of(&keys, &json!({"provider":"qwen"})), "");
    assert_eq!(key_of(&keys, &json!({"provider":"custom"})), "mine");
    for refused in ["chatgpt", "chatgpt_host", "summary:unknown"] {
        assert!(storage::save_key(root, &json!({"engine":refused,"key":"x"})).is_err());
    }
    let mut saved = storage::read_settings(root).unwrap();
    saved["summary"]["provider"] = json!("nobody");
    assert!(storage::validate(&saved).is_err());
    for platform in platform_list().as_array().unwrap() {
        saved["summary"]["provider"] = platform["id"].clone();
        assert!(storage::validate(&saved).is_ok());
    }
}

#[test]
fn a_chatgpt_catalog_lists_its_slugs_for_pickers_and_their_levels() {
    let value = json!({"models":[
        {"slug":"gpt-a","visibility":"list","supported_reasoning_levels":[{"effort":"low"}]},
        {"slug":"gpt-hidden","visibility":"hide"}
    ]});
    let items = catalog_items(&value).unwrap();
    assert_eq!(items.len(), 1);
    assert_eq!(model_id(items[0]), Some("gpt-a"));
    assert_eq!(levels(items[0]), ["low"]);
}

#[test]
fn openai_chat_gets_its_own_token_limit_field() {
    let raw = request_prompt("m", "t", None, "s");
    assert!(raw.get("temperature").is_none());
    let body = for_openai(raw);
    assert!(body.get("temperature").is_none() && body.get("max_tokens").is_none());
    assert_eq!(body["max_completion_tokens"], 1000);
}

fn save_chatgpt_account(root: &Path, user: &str, client: &str, plan: &str, access: &str) {
    let expires = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
        + 3600;
    storage::edit_keys(root, |keys| {
        keys["chatgpt"] = json!({
            "client": client,
            "host": "urn:uuid:test-host",
            "user": user,
            "plan": plan,
            "access": access,
            "refresh": "refresh-token",
            "expires": expires,
        });
        Ok(())
    })
    .unwrap();
}

fn responses_sse(text: &str) -> Reply {
    Reply {
        status: 200,
        body: Value::String(format!(
            "data: {}\n\ndata: {{\"type\":\"response.completed\"}}\n",
            json!({"type":"response.output_text.delta","delta":text})
        )),
    }
}

#[test]
fn chatgpt_summary_reuses_cached_models_and_refresh_still_hits_network() {
    let model_calls = AtomicUsize::new(0);
    let server = FakeServer::start(4, move |request| match request.path.as_str() {
        "/models" => {
            let levels = if model_calls.fetch_add(1, Ordering::AcqRel) == 0 {
                json!([{"effort":"low"},{"effort":"high"}])
            } else {
                json!([{"effort":"medium"}])
            };
            Reply {
                status: 200,
                body: json!({"models":[
                    {"slug":"gpt-5.4-mini","visibility":"list","supported_reasoning_levels":levels}
                ]}),
            }
        }
        "/responses" => responses_sse("摘要结果清楚。"),
        _ => Reply {
            status: 404,
            body: json!({}),
        },
    });
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    save_chatgpt_account(root, "u1@example.com", "client-1", "plus", "access-token-1");
    let settings = json!({"enabled":true,"provider":"chatgpt","model":"gpt-5.4-mini"});

    assert_eq!(
        summarize_at(root, "第一段原话", &settings, "", Some(&server.root)).unwrap(),
        "摘要结果清楚。"
    );
    // Access token rotates for the same account: cached models stay valid.
    save_chatgpt_account(root, "u1@example.com", "client-1", "plus", "access-token-2");
    assert_eq!(
        summarize_at(root, "第二段原话", &settings, "", Some(&server.root)).unwrap(),
        "摘要结果清楚。"
    );
    // Cached summary replay hits neither /models nor /responses.
    assert_eq!(
        summarize_at(root, "第二段原话", &settings, "", Some(&server.root)).unwrap(),
        "摘要结果清楚。"
    );
    // Settings refresh still hits /models directly and updates the cache.
    let account = chatgpt::access_token(root).unwrap();
    let refreshed = chatgpt::models_at(&server.root, &account).unwrap();
    assert!(refreshed.iter().any(|model| model.id == "gpt-5.4-mini"));
    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "").unwrap(),
        Some("medium".into())
    );

    let requests = server.finish();
    assert_eq!(requests.len(), 4);
    assert_eq!(requests[0].path, "/models");
    assert_eq!(requests[1].path, "/responses");
    assert_eq!(requests[2].path, "/responses");
    assert!(
        requests[2]
            .headers
            .to_ascii_lowercase()
            .contains("authorization: bearer access-token-2")
    );
    assert_eq!(requests[3].path, "/models");
}

#[test]
fn chatgpt_model_fetch_failure_is_not_cached_and_keeps_effort_behavior() {
    let calls = AtomicUsize::new(0);
    let server = FakeServer::start(3, move |_| {
        let attempt = calls.fetch_add(1, Ordering::AcqRel);
        if attempt < 2 {
            Reply {
                status: 500,
                body: json!({"error":"temporary"}),
            }
        } else {
            Reply {
                status: 200,
                body: json!({"models":[
                    {"slug":"gpt-5.4-mini","visibility":"list","supported_reasoning_levels":[{"effort":"low"},{"effort":"high"}]}
                ]}),
            }
        }
    });
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    save_chatgpt_account(root, "fail@example.com", "client-f", "plus", "tok-f");
    let account = chatgpt::access_token(root).unwrap();

    // Unselected effort degrades silently on /models failure; failure is not cached.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "").unwrap(),
        None
    );
    // Explicit effort errors on /models failure; failure is still not cached.
    assert!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "high")
            .unwrap_err()
            .contains("不支持")
    );
    // Once /models recovers, the next call fetches and caches it.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "high").unwrap(),
        Some("high".into())
    );
    // Subsequent lookup reuses the cache without hitting /models again.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "").unwrap(),
        Some("low".into())
    );
    assert_eq!(server.finish().len(), 3);
}

#[test]
fn chatgpt_models_cache_isolates_different_accounts_and_plans() {
    let server = FakeServer::start(3, |request| {
        let headers = request.headers.to_ascii_lowercase();
        let effort = if headers.contains("authorization: bearer tok-a-plus") {
            "low"
        } else if headers.contains("authorization: bearer tok-a-pro") {
            "medium"
        } else {
            "high"
        };
        Reply {
            status: 200,
            body: json!({"models":[
                {"slug":"gpt-5.4-mini","visibility":"list","supported_reasoning_levels":[{"effort":effort}]}
            ]}),
        }
    });
    let dir_a = tempfile::tempdir().unwrap();
    let dir_b = tempfile::tempdir().unwrap();
    save_chatgpt_account(
        dir_a.path(),
        "a@example.com",
        "client-a",
        "plus",
        "tok-a-plus",
    );
    save_chatgpt_account(dir_b.path(), "b@example.com", "client-b", "pro", "tok-b");
    let account_a_plus = chatgpt::access_token(dir_a.path()).unwrap();
    let account_b = chatgpt::access_token(dir_b.path()).unwrap();

    assert_eq!(
        chatgpt::effort_at(&server.root, &account_a_plus, "gpt-5.4-mini", "").unwrap(),
        Some("low".into())
    );
    // Switching to another account must not reuse account A's cached levels.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account_b, "gpt-5.4-mini", "high").unwrap(),
        Some("high".into())
    );
    // Same account on a different plan must not reuse the previous plan's cached levels.
    save_chatgpt_account(
        dir_a.path(),
        "a@example.com",
        "client-a",
        "pro",
        "tok-a-pro",
    );
    let account_a_pro = chatgpt::access_token(dir_a.path()).unwrap();
    assert_eq!(
        chatgpt::effort_at(&server.root, &account_a_pro, "gpt-5.4-mini", "").unwrap(),
        Some("medium".into())
    );
    // Original account/plan still hits its own cache without a fourth request.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account_a_plus, "gpt-5.4-mini", "").unwrap(),
        Some("low".into())
    );
    assert_eq!(server.finish().len(), 3);
}

#[test]
fn chatgpt_models_cache_refetches_after_ttl_expires() {
    let calls = AtomicUsize::new(0);
    let server = FakeServer::start(2, move |_| {
        let effort = if calls.fetch_add(1, Ordering::AcqRel) == 0 {
            "low"
        } else {
            "high"
        };
        Reply {
            status: 200,
            body: json!({"models":[
                {"slug":"gpt-5.4-mini","visibility":"list","supported_reasoning_levels":[{"effort":effort}]}
            ]}),
        }
    });
    let directory = tempfile::tempdir().unwrap();
    let root = directory.path();
    save_chatgpt_account(root, "ttl@example.com", "client-ttl", "plus", "tok-ttl");
    let account = chatgpt::access_token(root).unwrap();

    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "").unwrap(),
        Some("low".into())
    );
    // Fresh cache entry is reused within TTL.
    assert_eq!(
        chatgpt::effort_at(&server.root, &account, "gpt-5.4-mini", "").unwrap(),
        Some("low".into())
    );
    // Zero TTL treats the entry as expired without clock subtraction.
    assert_eq!(
        chatgpt::effort_with_ttl(&server.root, &account, "gpt-5.4-mini", "", Duration::ZERO)
            .unwrap(),
        Some("high".into())
    );
    assert_eq!(server.finish().len(), 2);
}

#[test]
fn summary_prompt_routes_en_zh_and_source_without_cjk_leakage() {
    let has_cjk = |s: &str| contains_cjk(s);

    // 1. language="en" forces pure English prompt suite with zero CJK even on Chinese source.
    let server = FakeServer::start(3, |request| match request.path.as_str() {
        "/v1/models" => catalog(),
        "/v1/chat/completions" => chat("All tests passed and ready to ship."),
        _ => Reply {
            status: 404,
            body: json!({}),
        },
    });
    let dir = tempfile::tempdir().unwrap();
    let mut en_settings = summary_settings(
        &format!("{}/v1", server.root),
        "custom",
        "opencode-go/deepseek-v4.1-flash",
    );
    en_settings["language"] = json!("en");
    en_settings["prompt"] = json!(DEFAULT_PROMPT);
    en_settings["identity"] = json!(
        scene::Scene::of(
            &json!({"scene":{"name":"boss","room":true,"to":[{"name":"Claude","role":"Reviewer"}]}}),
            true
        )
        .identity_for(true)
    );
    summarize_at(
        dir.path(),
        "Tests passed; ready to ship.",
        &en_settings,
        "sk-test",
        None,
    )
    .unwrap();

    // 2. language="source" with English source also selects pure English prompt suite and zero CJK.
    let mut source_en_settings = en_settings.clone();
    source_en_settings["language"] = json!("source");
    summarize_at(
        dir.path(),
        "Please check the build failure in CI.",
        &source_en_settings,
        "sk-test",
        None,
    )
    .unwrap();

    let requests = server.finish();
    assert_eq!(requests.len(), 3);
    for req in &requests[1..] {
        let body: Value = serde_json::from_slice(&req.body).unwrap();
        let system = body["messages"][0]["content"].as_str().unwrap();
        let user = body["messages"][1]["content"].as_str().unwrap();
        assert!(
            !has_cjk(system),
            "English summary system prompt leaked CJK: {system}"
        );
        assert!(
            !has_cjk(user),
            "English summary user message leaked CJK: {user}"
        );
        assert!(system.contains("Speaking instructions:"));
        assert!(system.contains(DEFAULT_PROMPT_EN));
        assert!(user.contains("Below are the exact words you need to speak."));
    }

    // 3. language="zh" forces Chinese prompt suite even on English source.
    assert_eq!(
        prompt_lang(&json!({"language": "zh"}), "All checks passed."),
        PromptLang::Zh
    );
    // 4. language="source" routes by CJK presence and falls back to UI language on symbols/empty.
    assert_eq!(
        prompt_lang(&json!({"language": "source"}), "测试全部通过。"),
        PromptLang::Zh
    );
    assert_eq!(
        prompt_lang(&json!({"language": "source"}), "All tests passed."),
        PromptLang::En
    );
    crate::preferences::general::with_test_language("en", || {
        assert_eq!(
            prompt_lang(&json!({"language": "source"}), "12345 !!!"),
            PromptLang::En
        );
    });
    crate::preferences::general::with_test_language("zh", || {
        assert_eq!(
            prompt_lang(&json!({"language": "source"}), "12345 !!!"),
            PromptLang::Zh
        );
    });
}

#[test]
fn voice_defaults_and_errors_are_english_without_cjk_in_en_mode() {
    let has_cjk = |s: &str| contains_cjk(s);
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let mut settings = storage::read_settings(dir.path()).unwrap();
        assert_eq!(settings["summary"]["prompt"], DEFAULT_PROMPT_EN);

        // Legacy and Chinese defaults both normalize to DEFAULT_PROMPT_EN in English UI.
        settings["summary"]["prompt"] = json!(DEFAULT_PROMPT);
        let public = storage::public_state(settings.clone(), &json!({}));
        assert_eq!(public["summary"]["prompt"], DEFAULT_PROMPT_EN);
        for platform in public["summary_platforms"].as_array().unwrap() {
            let name = platform["name"].as_str().unwrap();
            assert!(!has_cjk(name), "platform name leaked CJK: {name}");
        }

        settings["summary"]["prompt"] = json!(LEGACY_DEFAULT_PROMPTS[0]);
        let validated = storage::validate(&settings).unwrap();
        assert_eq!(validated["summary"]["prompt"], DEFAULT_PROMPT_EN);

        // Custom prompt is preserved verbatim.
        settings["summary"]["prompt"] = json!("Keep it ultra concise.");
        let validated_custom = storage::validate(&settings).unwrap();
        assert_eq!(
            validated_custom["summary"]["prompt"],
            "Keep it ultra concise."
        );

        // Uncoded errors in voice modules contain no CJK in English mode.
        let errs = [
            normalize_base_url("").unwrap_err(),
            storage::validate(&json!({"enabled": "yes"})).unwrap_err(),
            minimax::decode("zz").unwrap_err(),
            minimax::check(&json!({"base_resp": {"status_code": 1}})).unwrap_err(),
            elevenlabs::synthesize("", "m", "v", "hi").unwrap_err(),
            error_of(chatgpt::access_token(dir.path())),
        ];
        for err in errs {
            assert!(
                !has_cjk(&err),
                "unexpected CJK in English voice error: {err}"
            );
        }
    });
}

#[test]
fn voice_default_personas_are_english_in_en_mode_and_preserve_custom() {
    let has_cjk = |s: &str| contains_cjk(s);
    assert_eq!(
        storage::DEFAULT_PERSONAS_EN.len(),
        storage::DEFAULT_PERSONAS.len()
    );
    for (family, en_persona) in storage::DEFAULT_PERSONAS_EN {
        assert!(
            !has_cjk(en_persona),
            "DEFAULT_PERSONAS_EN[{family}] contains CJK"
        );
        assert!(
            en_persona.chars().count() <= 500,
            "DEFAULT_PERSONAS_EN[{family}] exceeds 500 chars"
        );
    }

    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let settings = storage::read_settings(dir.path()).unwrap();
        let personas = settings["personas"].as_object().unwrap();
        for (family, en_persona) in storage::DEFAULT_PERSONAS_EN {
            let val = personas[family].as_str().unwrap();
            assert_eq!(
                val, en_persona,
                "read_settings persona mismatch for {family}"
            );
            assert!(
                !has_cjk(val),
                "read_settings persona leaked CJK for {family}"
            );
        }

        // Saved Chinese default & legacy personas normalize to English defaults in English UI.
        let mut zh_saved = settings.clone();
        zh_saved["personas"]["claude"] = json!(storage::DEFAULT_PERSONAS[1].1);
        zh_saved["personas"]["boss"] = json!(storage::LEGACY_DEFAULT_PERSONAS[0].1);
        zh_saved["personas"]["gpt"] = json!("My custom persona stays untouched.");
        let public = storage::public_state(zh_saved.clone(), &json!({}));
        assert_eq!(
            public["personas"]["claude"],
            storage::DEFAULT_PERSONAS_EN[1].1
        );
        assert_eq!(
            public["personas"]["boss"],
            storage::DEFAULT_PERSONAS_EN[0].1
        );
        assert_eq!(
            public["personas"]["gpt"],
            "My custom persona stays untouched."
        );

        // Platform display names match i18n-codes.js casing & naming.
        let platforms = public["summary_platforms"].as_array().unwrap();
        assert_eq!(
            platforms.iter().find(|p| p["id"] == "chatgpt").unwrap()["name"],
            "ChatGPT subscription"
        );
        assert_eq!(
            platforms.iter().find(|p| p["id"] == "volcengine").unwrap()["name"],
            "Volcengine Ark (Doubao)"
        );

        // persona_for routes built-in defaults by prompt_lang without overwriting custom personas.
        let en_composed = persona_for(&zh_saved, "claude", true, PromptLang::En);
        assert!(
            !has_cjk(&en_composed),
            "English persona_for leaked CJK: {en_composed}"
        );
        assert!(en_composed.contains(storage::DEFAULT_PERSONAS_EN[1].1));
        assert!(en_composed.contains(storage::DEFAULT_PERSONAS_EN[0].1));

        let custom_composed = persona_for(&zh_saved, "gpt", false, PromptLang::En);
        assert_eq!(custom_composed, "My custom persona stays untouched.");
    });
}

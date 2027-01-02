use super::*;

fn document() -> Value {
    json!({"version": 1})
}

#[test]
fn the_shared_samples_are_read_and_refused_as_the_service_does() {
    let dir =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures/app-files/decision-model");
    let mut checked = 0;
    for sample in fs::read_dir(&dir).unwrap() {
        let sample = sample.unwrap().path();
        let stem = sample.file_stem().unwrap().to_string_lossy().into_owned();
        let document: Value = serde_json::from_slice(&fs::read(&sample).unwrap()).unwrap();
        let result = validate(&document);
        assert_eq!(
            result.is_ok(),
            stem.starts_with("valid-"),
            "{stem}: {result:?}"
        );
        checked += 1;
    }
    assert!(checked >= 6);
    // A file that holds seats, or anything else of the older file, is not this one.
    for key in ["seats", "random_candidates", "picker"] {
        let mut file = document();
        file[key] = json!([]);
        assert!(validate(&file).is_err(), "{key}");
    }
    for version in [json!(2), json!("1"), Value::Null] {
        let mut file = document();
        file["version"] = version.clone();
        assert!(validate(&file).is_err(), "{version}");
    }
}

#[test]
fn a_document_that_is_not_an_object_is_left_alone_and_refused() {
    for original in [
        json!([1, 2]),
        json!("text"),
        json!(7),
        json!(false),
        json!(null),
    ] {
        let mut document = original.clone();
        normalize(&mut document);
        assert_eq!(document, original);
        assert!(validate(&document).is_err(), "{original}");
    }
}

#[test]
fn the_page_copy_is_made_ready_and_a_saved_file_reads_back() {
    let dir = tempfile::tempdir().unwrap();
    assert!(read(dir.path()).unwrap().is_none());
    let mut file = document();
    normalize(&mut file);
    save(dir.path(), &file).unwrap();
    assert_eq!(
        read(dir.path()).unwrap().unwrap(),
        json!({"version": 1, "decision_model": "gemini-decision-2"})
    );
    // A damaged file is reported, not replaced by no decision model.
    std::fs::write(dir.path().join(FILE), "{broken").unwrap();
    assert!(self::read(dir.path()).is_err());
    assert_eq!(
        std::fs::read_to_string(dir.path().join(FILE)).unwrap(),
        "{broken"
    );
}

#[test]
fn the_older_files_decision_model_is_copied_only_when_it_names_a_good_one() {
    let dir = tempfile::tempdir().unwrap();
    let old = |content: Value| {
        fs::write(dir.path().join(LEGACY_FILE), content.to_string()).unwrap();
        legacy(dir.path())
    };
    assert_eq!(legacy(dir.path()), None);
    // The three fields, without the seats, the switch or anything else the older file kept.
    assert_eq!(
        old(
            json!({"version": 1, "decision_provider": "custom", "decision_model": "m",
            "decision_base_url": "https://a.example/v1", "random_candidates": true,
            "seats": [{"id": "s-1"}]})
        ),
        Some(
            json!({"version": 1, "decision_provider": "custom", "decision_model": "m",
            "decision_base_url": "https://a.example/v1"})
        )
    );
    assert_eq!(
        old(json!({"version": 1, "decision_model": "gemini-decision-1", "seats": []})),
        Some(json!({"version": 1, "decision_model": "gemini-decision-1"}))
    );
    // Nothing named, a removed source, a source this version refuses or a damaged file: nothing.
    for content in [
        json!({"version": 1, "seats": []}),
        json!({"version": 1, "decision_provider": "ollama", "decision_model": "m"}),
        json!({"version": 1, "decision_provider": "openai", "decision_model": "other"}),
        json!([1]),
    ] {
        assert_eq!(old(content.clone()), None, "{content}");
    }
    fs::write(dir.path().join(LEGACY_FILE), "{broken").unwrap();
    assert_eq!(legacy(dir.path()), None);
    // Reading this file never falls back to the older one outside a preview build.
    old(json!({"version": 1, "decision_model": "gemini-decision-1"}));
    assert!(read(dir.path()).unwrap().is_none());
}

#[test]
fn an_older_file_that_names_a_decision_model_or_cannot_be_read_still_counts() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join(LEGACY_FILE);
    assert!(!legacy_names_one(dir.path()));
    for (content, names) in [
        (r#"{"version": 1, "seats": []}"#, false),
        (r#"{"version": 1, "decision_provider": null}"#, false),
        ("[1]", false),
        (r#"{"version": 1, "decision_provider": "ollama"}"#, true),
        ("{broken", true),
    ] {
        fs::write(&path, content).unwrap();
        assert_eq!(legacy_names_one(dir.path()), names, "{content}");
    }
}

fn with_source(fields: Value) -> Value {
    let mut file = document();
    for (key, value) in fields.as_object().unwrap() {
        file[key] = value.clone();
    }
    file
}

#[test]
fn every_source_keeps_to_its_own_model_and_address_rules() {
    let ok = |fields: Value| validate(&with_source(fields)).is_ok();
    // The default source, spelled out or not, takes any model id and no address.
    assert!(ok(json!({})));
    assert!(ok(
        json!({"decision_provider": "gemini", "decision_model": "gemini-decision-1"})
    ));
    assert!(ok(json!({"decision_model": "gemini-decision-3"})));
    assert!(!ok(json!({"decision_model": "bad model"})));
    assert!(!ok(
        json!({"decision_provider": "gemini", "decision_base_url": "https://a.example"})
    ));
    assert!(ok(json!({"decision_provider": "openai"})));
    assert!(ok(
        json!({"decision_provider": "openai", "decision_model": "gpt-6-luna"})
    ));
    assert!(!ok(
        json!({"decision_provider": "openai", "decision_model": "gemini-decision-1"})
    ));
    // Fixed-address sources take any visible ASCII id of 1..=200 characters, and no address.
    for provider in ["typesafe", "openrouter", "perplexity"] {
        assert!(ok(json!({"decision_provider": provider})), "{provider}");
        assert!(ok(
            json!({"decision_provider": provider, "decision_model": "a/b:free"})
        ));
        assert!(ok(
            json!({"decision_provider": provider, "decision_model": "m".repeat(200)})
        ));
        for bad in [
            json!(""),
            json!("a b"),
            json!("模型"),
            json!("m".repeat(201)),
            json!(3),
        ] {
            assert!(
                !ok(json!({"decision_provider": provider, "decision_model": bad})),
                "{provider} {bad}"
            );
        }
        assert!(!ok(
            json!({"decision_provider": provider, "decision_base_url": "https://a.example"})
        ));
        // An empty address is no address.
        assert!(ok(
            json!({"decision_provider": provider, "decision_base_url": ""})
        ));
    }
    // A custom endpoint needs both.
    assert!(!ok(
        json!({"decision_provider": "custom", "decision_model": "m"})
    ));
    assert!(!ok(
        json!({"decision_provider": "custom", "decision_model": "m", "decision_base_url": ""})
    ));
    assert!(!ok(
        json!({"decision_provider": "custom", "decision_base_url": "https://a.example/v1"})
    ));
    assert!(ok(
        json!({"decision_provider": "custom", "decision_model": "m",
        "decision_base_url": "https://a.example/v1"})
    ));
    // Unknown sources and wrongly typed fields are refused.
    for fields in [
        json!({"decision_provider": "magpie"}),
        json!({"decision_provider": 1}),
        json!({"decision_provider": "custom", "decision_model": "m", "decision_base_url": 1}),
    ] {
        assert!(!ok(fields.clone()), "{fields}");
    }
}

#[test]
fn an_address_is_https_or_loopback_without_credentials_query_or_fragment() {
    let custom = |url: &str| {
        validate(&with_source(
            json!({"decision_provider": "custom", "decision_model": "m", "decision_base_url": url}),
        ))
    };
    for good in [
        "https://api.example.com/v1",
        " https://api.example.com/v1/ ",
        "http://127.0.0.1:11434",
        "http://localhost:11434/v1",
        "http://[::1]:8080",
        &format!("https://{}.example", "a".repeat(40)),
    ] {
        assert!(custom(good).is_ok(), "{good}");
    }
    for bad in [
        "http://api.example.com/v1",
        "http://192.168.1.5:11434",
        "ftp://127.0.0.1",
        "https://user@api.example.com",
        "https://@api.example.com",
        "https:user:pass@api.example.com",
        "https://api.example.com/v1?key=1",
        "https://api.example.com/v1#frag",
        "https://api.example.com:0/v1",
        "https://api.example.com:/v1",
        "http://[::ffff:127.0.0.1]:11434",
        "not a url",
        &format!("https://api.example.com/{}", "a".repeat(512)),
    ] {
        assert!(custom(bad).is_err(), "{bad}");
    }
    // 512 characters is the limit.
    let edge = format!(
        "https://a.example/{}",
        "p".repeat(512 - "https://a.example/".len())
    );
    assert_eq!(edge.len(), 512);
    assert!(custom(&edge).is_ok());
    assert!(custom(&format!("{edge}p")).is_err());
}

#[test]
fn the_page_copy_names_the_model_of_its_source_and_leaves_the_default_source_implicit() {
    let normal = |fields: Value| {
        let mut file = with_source(fields);
        normalize(&mut file);
        file
    };
    let keys = |file: &Value| {
        let mut keys: Vec<_> = file.as_object().unwrap().keys().cloned().collect();
        keys.sort();
        keys
    };
    // The default source stays what older services read, however the page spells it.
    for fields in [
        json!({}),
        json!({"decision_provider": "gemini"}),
        json!({"decision_provider": "gemini", "decision_base_url": ""}),
    ] {
        let file = normal(fields);
        assert_eq!(keys(&file), ["decision_model", "version"]);
        assert_eq!(file["decision_model"], "gemini-decision-2");
    }
    let bad_gemini =
        normal(json!({"decision_provider": "gemini", "decision_base_url": "https://a.example"}));
    assert!(validate(&bad_gemini).is_err());
    let file = normal(json!({"decision_provider": "openai"}));
    assert_eq!(file["decision_provider"], "openai");
    assert_eq!(file["decision_model"], "gpt-6-luna");
    assert!(file.get("decision_base_url").is_none());
    assert_eq!(
        normal(json!({"decision_provider": "typesafe"}))["decision_model"],
        "jev-1.16.0"
    );
    assert_eq!(
        normal(json!({"decision_provider": "openrouter", "decision_model": " a/b "}))["decision_model"],
        "a/b"
    );
    // A good address is saved as the service reads it; a bad one is refused later.
    let file = normal(json!({"decision_provider": "custom", "decision_model": "m",
        "decision_base_url": " https://a.example/v1/ "}));
    assert_eq!(file["decision_base_url"], "https://a.example/v1");
    let file = normal(json!({"decision_provider": "custom", "decision_model": "m",
        "decision_base_url": "http://a.example"}));
    assert_eq!(file["decision_base_url"], "http://a.example");
    assert!(validate(&file).is_err());
    // A model is never made up for a source that has none to offer.
    assert!(
        normal(json!({"decision_provider": "custom"}))
            .get("decision_model")
            .is_none()
    );
    // A file saved with another source reads back with it.
    let dir = tempfile::tempdir().unwrap();
    let file = normal(json!({"decision_provider": "custom", "decision_model": "m",
        "decision_base_url": "https://a.example/v1"}));
    save(dir.path(), &file).unwrap();
    assert_eq!(
        read(dir.path()).unwrap().unwrap()["decision_provider"],
        "custom"
    );
    // A removed source reads with its name only; saving it is refused.
    fs::write(
        dir.path().join(FILE),
        json!({"version": 1, "decision_provider": "ollama", "decision_model": "m",
            "decision_base_url": "http://127.0.0.1:11434"})
        .to_string(),
    )
    .unwrap();
    let old = read(dir.path()).unwrap().unwrap();
    assert_eq!(old, json!({"version": 1, "decision_provider": "ollama"}));
    assert!(save(dir.path(), &old).is_err());
    // Any other source it does not know, a misspelled one too, is still a broken file.
    for provider in [
        "Gemini",
        "OpenAI",
        " openrouter",
        "perplexity_local",
        "magpie",
    ] {
        fs::write(
            dir.path().join(FILE),
            json!({"version": 1, "decision_provider": provider}).to_string(),
        )
        .unwrap();
        assert!(read(dir.path()).is_err(), "{provider}");
    }
}

#[test]
fn each_source_keeps_its_own_key_and_none_is_answered() {
    let dir = tempfile::tempdir().unwrap();
    let state = || keys_state(dir.path()).unwrap();
    let all_off = json!({"gemini": false, "openai": false, "typesafe": false,
        "openrouter": false, "perplexity": false, "custom": false});
    assert_eq!(state(), all_off);
    // No source named is the default one.
    assert_eq!(
        save_key(dir.path(), &json!({"key": "g-key"})).unwrap(),
        "gemini"
    );
    assert_eq!(
        save_key(
            dir.path(),
            &json!({"provider": "openrouter", "key": " or-key "})
        )
        .unwrap(),
        "openrouter"
    );
    assert_eq!(state()["gemini"], true);
    assert_eq!(state()["openrouter"], true);
    assert_eq!(state()["openai"], false);
    let file: Value =
        serde_json::from_slice(&std::fs::read(dir.path().join("decision-keys.json")).unwrap())
            .unwrap();
    assert_eq!(
        file,
        json!({"version": 1, "keys": {"gemini": "g-key", "openrouter": "or-key"}})
    );
    assert!(!state().to_string().contains("key"));
    // Clearing one leaves the others.
    save_key(dir.path(), &json!({"provider": "gemini", "key": ""})).unwrap();
    assert_eq!(state()["gemini"], false);
    assert_eq!(state()["openrouter"], true);
    // An unknown source and a bad key are refused and change nothing.
    for payload in [
        json!({"provider": "magpie", "key": "k"}),
        json!({"provider": 3, "key": "k"}),
        json!({"provider": "custom", "key": "a b"}),
        json!({"provider": "custom", "key": "密钥"}),
        json!({"provider": "custom", "key": "k".repeat(4097)}),
        json!({"provider": "custom"}),
    ] {
        assert!(save_key(dir.path(), &payload).is_err(), "{payload}");
    }
    assert_eq!(state()["custom"], false);
    assert!(
        save_key(
            dir.path(),
            &json!({"provider": "custom", "key": "k".repeat(4096)})
        )
        .is_ok()
    );
}

#[test]
fn saved_keys_are_previewed_masked_and_only_for_the_keys_that_are_set() {
    let dir = tempfile::tempdir().unwrap();
    assert_eq!(key_previews(dir.path()), json!({}));
    let long = "AIzaSyD-abcdefghijklmnopqrstuvwxyzKLMN";
    save_key(dir.path(), &json!({"provider": "gemini", "key": long})).unwrap();
    save_key(dir.path(), &json!({"provider": "custom", "key": "short"})).unwrap();
    let previews = key_previews(dir.path());
    assert_eq!(previews, json!({"gemini": "AIza…KLMN", "custom": "••••"}));
    assert!(!previews.to_string().contains(long));
    // Clearing a key drops its entry; a damaged file previews nothing.
    save_key(dir.path(), &json!({"provider": "custom", "key": ""})).unwrap();
    assert_eq!(key_previews(dir.path()), json!({"gemini": "AIza…KLMN"}));
    std::fs::write(dir.path().join("decision-keys.json"), "{broken").unwrap();
    assert_eq!(key_previews(dir.path()), json!({}));
}

#[test]
fn the_sources_are_described_for_the_page() {
    let list = providers();
    let ids: Vec<_> = list
        .as_array()
        .unwrap()
        .iter()
        .map(|one| one["id"].as_str().unwrap())
        .collect();
    assert_eq!(
        ids,
        [
            "gemini",
            "openai",
            "typesafe",
            "openrouter",
            "perplexity",
            "custom"
        ]
    );
    let by = |id: &str| {
        list.as_array()
            .unwrap()
            .iter()
            .find(|one| one["id"] == id)
            .unwrap()
            .clone()
    };
    assert_eq!(by("gemini")["fixed_model"], false);
    assert_eq!(by("gemini")["default_model"], "gemini-decision-2");
    assert_eq!(by("gemini")["models"][1]["id"], "gemini-decision-1");
    assert_eq!(by("openrouter")["models"].as_array().unwrap().len(), 9);
    assert_eq!(by("openrouter")["default_model"], "liquid/d1.3-ultra");
    assert_eq!(by("openrouter")["models"][0]["id"], "liquid/d1.3-ultra");
    assert_eq!(by("openrouter")["models"][1]["id"], "liquid/d1.2-ultra");
    assert_eq!(by("typesafe")["default_model"], "jev-1.16.0");
    assert_eq!(by("typesafe")["models"][0]["id"], "jev-1.16.0");
    assert_eq!(by("typesafe")["models"][1]["id"], "jev-1.14.0");
    assert_eq!(by("typesafe")["models"][2]["id"], "jev-latest");
    assert_eq!(by("perplexity")["default_model"], "pplx-decider-v1.3");
    assert_eq!(
        by("perplexity")["models"][1]["id"],
        "pplx-decider-flash-v1.3"
    );
    assert_eq!(by("perplexity")["catalog"], false);
    assert_eq!(by("custom")["key"], "optional");
    assert_eq!(by("custom")["url_required"], true);
    assert_eq!(by("gemini")["catalog"], false);
    // Every default model is one the file accepts for its own source.
    for one in list.as_array().unwrap() {
        if let Some(model) = one["default_model"].as_str() {
            let file =
                with_source(json!({"decision_provider": one["id"], "decision_model": model}));
            assert!(validate(&file).is_ok(), "{one}");
        }
    }
}

mod catalog {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::{Arc, Mutex};
    use std::thread;

    /// A server on this machine that answers each request from `reply(path)` and records what it got.
    fn serve(
        reply: impl Fn(&str) -> (u16, Value) + Send + 'static,
    ) -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let record = seen.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else { return };
                let mut buffer = [0; 8192];
                let read = stream.read(&mut buffer).unwrap_or(0);
                let request = String::from_utf8_lossy(&buffer[..read]).into_owned();
                let path = request.split_whitespace().nth(1).unwrap_or("").to_owned();
                let (status, body) = reply(&path);
                record.lock().unwrap().push(request);
                let body = body.to_string();
                let _ = write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
            }
        });
        (format!("http://{address}"), seen)
    }

    #[test]
    fn openrouter_and_typesafe_lists_are_read_as_their_services_answer() {
        let listed = models::parse_openrouter(&json!({"data": [
            {"id": "b/two", "name": "Two", "pricing": {"prompt": "0"}, "context_length": 4096},
            {"id": "a/one"},
            {"id": "a/one"},
            {"id": "bad id"},
            {"name": "no id"},
        ]}));
        assert_eq!(
            listed,
            [
                json!({"id": "a/one", "name": "a/one"}),
                json!({"id": "b/two", "name": "Two", "price": "0", "context_length": 4096}),
            ]
        );
        assert!(models::parse_openrouter(&json!({"data": "x"})).is_empty());
        let ids = |models: Vec<Value>| -> Vec<String> {
            models
                .iter()
                .map(|one| one["id"].as_str().unwrap().to_owned())
                .collect()
        };
        assert_eq!(
            ids(models::parse_typesafe(
                &json!({"models": [{"name": "jev-2"}, {"name": "jev-1"}]})
            )),
            ["jev-1", "jev-2"]
        );
        assert_eq!(
            ids(models::parse_typesafe(&json!({"data": [{"id": "jev-3"}]}))),
            ["jev-3"]
        );
        assert_eq!(
            ids(models::parse_listed(&json!({"data": [{"id": "x"}]}))),
            ["x"]
        );
        assert_eq!(
            ids(models::parse_listed(
                &json!({"models": [{"name": "y"}, {"id": "z"}]})
            )),
            ["y", "z"]
        );
    }

    #[test]
    fn a_typesafe_catalog_needs_a_saved_key_and_a_fixed_source_has_no_catalog() {
        let dir = tempfile::tempdir().unwrap();
        let (status, message) = fetch_models(dir.path(), "typesafe", None, true).unwrap_err();
        assert_eq!(status, 400);
        assert!(message.contains("密钥"), "{message}");
        for provider in ["gemini", "openai", "magpie", ""] {
            assert_eq!(
                fetch_models(dir.path(), provider, None, true)
                    .unwrap_err()
                    .0,
                400
            );
        }
        // A custom endpoint without an address, or with one the App would not call, is refused.
        for base in [
            None,
            Some("http://example.com"),
            Some("https://u@example.com"),
        ] {
            assert_eq!(
                fetch_models(dir.path(), "custom", base, true)
                    .unwrap_err()
                    .0,
                400,
                "{base:?}"
            );
        }
    }

    #[test]
    fn a_catalog_that_is_down_is_reported_not_remembered_as_empty() {
        let dir = tempfile::tempdir().unwrap();
        let (down, _) = serve(|_| (500, json!({})));
        let failed = fetch_models(dir.path(), "custom", Some(&down), true).unwrap_err();
        assert_eq!(failed.0, 502);
        let (bad, _) = serve(|_| (200, json!("not a list")));
        assert!(
            fetch_models(dir.path(), "custom", Some(&bad), true)
                .unwrap()
                .is_empty()
        );
    }

    /// Saves a file whose source is a custom endpoint at `base`.
    fn save_custom(root: &Path, base: &str) {
        let mut file = with_source(json!({"decision_provider": "custom", "decision_model": "m",
            "decision_base_url": base}));
        normalize(&mut file);
        save(root, &file).unwrap();
    }

    fn authorization(request: &str) -> Option<String> {
        request
            .to_lowercase()
            .lines()
            .find(|line| line.starts_with("authorization:"))
            .map(str::to_owned)
    }

    #[test]
    fn a_custom_endpoint_is_asked_for_its_models_with_the_saved_key_at_the_saved_address_only() {
        let dir = tempfile::tempdir().unwrap();
        let (base, seen) = serve(|path| match path {
            "/v1/models" | "/models" | "/other/v1/models" => {
                (200, json!({"data": [{"id": "m-2"}, {"id": "m-1"}]}))
            }
            _ => (404, json!({})),
        });
        let first = |models: Vec<Value>| models[0]["id"].as_str().unwrap().to_owned();
        let last = || authorization(seen.lock().unwrap().last().unwrap());
        // Nothing is sent without a key.
        assert_eq!(
            first(fetch_models(dir.path(), "custom", Some(&base), true).unwrap()),
            "m-1"
        );
        assert_eq!(last(), None);
        // A key kept for no custom address is sent to none: the one typed on the page is new.
        save_key(dir.path(), &json!({"provider": "custom", "key": "sk-abc"})).unwrap();
        fetch_models(dir.path(), "custom", Some(&base), true).unwrap();
        assert_eq!(last(), None);
        // Saved with this address, the key goes to it as a bearer token ...
        save_custom(dir.path(), &base);
        fetch_models(dir.path(), "custom", Some(&base), true).unwrap();
        assert_eq!(last().as_deref(), Some("authorization: bearer sk-abc"));
        // ... also when the page gives the same address another way, or none at all.
        for given in [Some(format!("{base}/")), None] {
            fetch_models(dir.path(), "custom", given.as_deref(), true).unwrap();
            assert_eq!(
                last().as_deref(),
                Some("authorization: bearer sk-abc"),
                "{given:?}"
            );
        }
        // Another address, even on the same machine, gets no key.
        let other = base.replace("127.0.0.1", "localhost");
        fetch_models(dir.path(), "custom", Some(&other), true).unwrap();
        assert_eq!(last(), None);
        for given in [format!("{base}/v1"), format!("{base}/other/v1")] {
            fetch_models(dir.path(), "custom", Some(&given), true).unwrap();
            assert_eq!(last(), None, "{given}");
        }
        // The address as the service takes it: with /v1, with /systemone, or bare.
        let before = seen.lock().unwrap().len();
        for given in [format!("{base}/v1/systemone"), format!("{base}/systemone")] {
            fetch_models(dir.path(), "custom", Some(&given), true).unwrap();
        }
        let paths: Vec<String> = seen
            .lock()
            .unwrap()
            .iter()
            .skip(before)
            .map(|request| request.split_whitespace().nth(1).unwrap().to_owned())
            .collect();
        assert_eq!(paths, ["/v1/models", "/v1/models"]);
        // The key of another source does not stand in, nor does the address of another source.
        save_key(dir.path(), &json!({"provider": "custom", "key": ""})).unwrap();
        save_key(
            dir.path(),
            &json!({"provider": "openai", "key": "sk-other"}),
        )
        .unwrap();
        fetch_models(dir.path(), "custom", Some(&base), true).unwrap();
        assert_eq!(last(), None);
    }

    #[test]
    fn a_changed_key_is_never_answered_from_what_an_old_one_was_given() {
        let dir = tempfile::tempdir().unwrap();
        let (base, seen) = serve(|_| (200, json!({"data": [{"id": "m"}]})));
        save_custom(dir.path(), &base);
        save_key(dir.path(), &json!({"provider": "custom", "key": "sk-one"})).unwrap();
        fetch_models(dir.path(), "custom", None, false).unwrap();
        fetch_models(dir.path(), "custom", None, false).unwrap();
        assert_eq!(seen.lock().unwrap().len(), 1, "remembered");
        save_key(dir.path(), &json!({"provider": "custom", "key": "sk-two"})).unwrap();
        fetch_models(dir.path(), "custom", None, false).unwrap();
        let sent = seen.lock().unwrap();
        assert_eq!(sent.len(), 2, "asked again under the new key");
        assert_eq!(
            authorization(&sent[1]).as_deref(),
            Some("authorization: bearer sk-two")
        );
        drop(sent);
        // Another data root never reads this one's answers.
        let elsewhere = tempfile::tempdir().unwrap();
        fetch_models(elsewhere.path(), "custom", Some(&base), false).unwrap();
        assert_eq!(seen.lock().unwrap().len(), 3);
        // Clearing the key is a change too.
        save_key(dir.path(), &json!({"provider": "custom", "key": ""})).unwrap();
        fetch_models(dir.path(), "custom", None, false).unwrap();
        assert_eq!(seen.lock().unwrap().len(), 4);
        assert_eq!(authorization(&seen.lock().unwrap()[3]), None);
    }

    #[test]
    fn the_preview_never_reads_the_installed_apps_keys_for_a_catalog() {
        let dir = tempfile::tempdir().unwrap();
        let (base, seen) = serve(|_| (200, json!({"data": [{"id": "m"}]})));
        save_custom(dir.path(), &base);
        for provider in ["custom", "typesafe", "openrouter", "perplexity"] {
            save_key(
                dir.path(),
                &json!({"provider": provider, "key": "sk-installed"}),
            )
            .unwrap();
        }
        // A custom endpoint is read without its key, even at the address it was saved with.
        models::fetch_catalog(dir.path(), "custom", None, true, true).unwrap();
        assert_eq!(authorization(&seen.lock().unwrap()[0]), None);
        fetch_models(dir.path(), "custom", None, true).unwrap();
        assert!(authorization(&seen.lock().unwrap()[1]).is_some());
        // TypeSafe has no catalog without the key, which the preview does not use.
        let (status, message) =
            models::fetch_catalog(dir.path(), "typesafe", None, true, true).unwrap_err();
        assert_eq!(status, 403);
        assert!(message.contains("预览版"), "{message}");
        // OpenRouter's public catalog stays as it was, with no key.
        let source = |id| models::source(id).unwrap();
        for (id, preview, key) in [
            ("openrouter", true, None),
            ("openrouter", false, Some("sk-installed")),
            ("typesafe", false, Some("sk-installed")),
        ] {
            assert_eq!(
                models::request_key(dir.path(), source(id), "", preview).unwrap(),
                key.map(str::to_owned),
                "{id} {preview}"
            );
        }
        // A 401 when the key was withheld explains why instead of blaming the saved key.
        let (locked_base, _) = serve(|_| (401, json!({"error": "unauthorized"})));
        let (_, unsaved_msg) =
            models::fetch_catalog(dir.path(), "custom", Some(&locked_base), true, false)
                .unwrap_err();
        assert!(unsaved_msg.contains("先保存当前地址"), "{unsaved_msg}");
        let (_, preview_msg) =
            models::fetch_catalog(dir.path(), "custom", Some(&locked_base), true, true)
                .unwrap_err();
        assert!(preview_msg.contains("预览版"), "{preview_msg}");
    }

    #[test]
    fn catalog_urls_follow_the_address_the_service_is_given() {
        // Host names like `v1` or `systemone` must never be stripped as path suffixes.
        assert_eq!(
            models::custom_models_url("https://systemone").unwrap(),
            "https://systemone/v1/models"
        );
        assert_eq!(
            models::custom_models_url("https://a.example").unwrap(),
            "https://a.example/v1/models"
        );
        assert_eq!(
            models::custom_models_url("https://a.example/v1beta").unwrap(),
            "https://a.example/v1beta/models"
        );
        assert_eq!(
            models::custom_models_url("https://a.example/api/models").unwrap(),
            "https://a.example/api/models"
        );
        assert_eq!(
            models::custom_models_url("https://a.example/v1/systemone").unwrap(),
            "https://a.example/v1/models"
        );
    }

    #[test]
    fn saving_a_key_clears_only_its_own_root_and_echoed_keys_are_dropped() {
        let dir_a = tempfile::tempdir().unwrap();
        let (base, seen) = serve(|_| {
            (
                200,
                json!({"data": [
                    {"id": "sk-secret-echo-1234", "name": "ok"},
                    {"id": "real-decider", "name": "Decider"}
                ]}),
            )
        });
        save_custom(dir_a.path(), &base);
        save_key(
            dir_a.path(),
            &json!({"provider": "custom", "key": "sk-secret-echo-1234"}),
        )
        .unwrap();
        let listed = fetch_models(dir_a.path(), "custom", None, true).unwrap();
        assert_eq!(
            listed,
            vec![json!({"id": "real-decider", "name": "real-decider"})]
        );
        assert!(models::value_echoes_secret(
            &json!({"id": "m", "name": "m", "price": "sk-secret-echo-1234"}),
            "sk-secret-echo-1234"
        ));
        // Saving a key in another data root (even one sharing a `root|` prefix on POSIX) must not clear dir_a's cache.
        let parent = tempfile::tempdir().unwrap();
        let dir_prefix = parent.path().join("root");
        let sibling_name = if cfg!(windows) {
            "root-other"
        } else {
            "root|other"
        };
        let dir_sibling = parent.path().join(sibling_name);
        std::fs::create_dir_all(&dir_prefix).unwrap();
        std::fs::create_dir_all(&dir_sibling).unwrap();
        save_custom(&dir_sibling, &base);
        save_key(
            &dir_sibling,
            &json!({"provider": "custom", "key": "sk-secret-echo-1234"}),
        )
        .unwrap();
        fetch_models(&dir_sibling, "custom", None, true).unwrap();
        save_key(
            &dir_prefix,
            &json!({"provider": "gemini", "key": "gm-other"}),
        )
        .unwrap();
        fetch_models(&dir_sibling, "custom", None, false).unwrap();
        assert_eq!(seen.lock().unwrap().len(), 2);
        fetch_models(dir_a.path(), "custom", None, false).unwrap();
        assert_eq!(seen.lock().unwrap().len(), 2);
    }
}

#[test]
fn decision_model_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let errors = [
            validate(&json!({"version": 2})).unwrap_err(),
            validate(&json!({"version": 1, "decision_provider": "unknown"})).unwrap_err(),
            validate(&json!({"version": 1, "decision_provider": "custom", "decision_base_url": "http://api.example.com/v1", "decision_model": "m"})).unwrap_err(),
            save_key(dir.path(), &json!({"provider": "unknown", "key": "k"})).unwrap_err(),
            save_key(dir.path(), &json!({"provider": "gemini", "key": "bad key with spaces"})).unwrap_err(),
        ];
        for err in errors {
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error: {err}"
            );
        }
    });
}

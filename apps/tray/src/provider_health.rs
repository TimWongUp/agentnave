//! Shared CLI cooldown state. Writers use the server's disposable OS lock.
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    path::Path,
};

const FILE: &str = "provider-health.json";
/// The user's freezes: provider -> account -> model -> end time, `ANY` for every account or model.
const FROZEN: &str = "frozen";
const ANY: &str = "*";

/// Each CLI's records, with its user freezes beside them under `frozen`.
pub fn read(root: &Path) -> Value {
    let document = fs::read(root.join(FILE))
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok());
    match document {
        Some(d) if d["version"].as_i64() == Some(1) && d["providers"].is_object() => {
            with_freezes(d["providers"].clone(), &d[FROZEN])
        }
        _ => json!({}),
    }
}

fn with_freezes(mut providers: Value, frozen: &Value) -> Value {
    for (provider, accounts) in frozen.as_object().into_iter().flatten() {
        let entry = &mut providers[provider];
        // A version 1 record is the CLI's own; keep it as the default beside the freezes.
        if entry.get("code").is_some() {
            let mut record = entry.take();
            let accounts = record.as_object_mut().and_then(|r| r.remove("accounts"));
            *entry = json!({"default": record});
            if let Some(accounts) = accounts {
                entry["accounts"] = accounts;
            }
        } else if !entry.is_object() {
            *entry = json!({});
        }
        entry[FROZEN] = accounts.clone();
    }
    providers
}

/// Return only records that can currently block dispatch, without modifying the file.
pub fn active(root: &Path) -> Value {
    filter_active(read(root), chrono::Utc::now())
}

fn filter_active(mut providers: Value, now: chrono::DateTime<chrono::Utc>) -> Value {
    let Some(providers) = providers.as_object_mut() else {
        return json!({});
    };
    providers.retain(|_, entry| {
        if entry.get("code").is_some() {
            return is_active(entry, now);
        }
        let Some(object) = entry.as_object_mut() else {
            return false;
        };
        prune(object, now);
        // A named account keeps its own records under `accounts.<id>`, shaped like the CLI's.
        if let Some(accounts) = object.get_mut("accounts").and_then(Value::as_object_mut) {
            accounts.retain(|_, account| {
                let Some(account) = account.as_object_mut() else {
                    return false;
                };
                prune(account, now);
                holds_records(account)
            });
            if accounts.is_empty() {
                object.remove("accounts");
            }
        } else {
            object.remove("accounts");
        }
        if let Some(frozen) = object.get_mut(FROZEN).and_then(Value::as_object_mut) {
            frozen.retain(|_, models| {
                models.as_object_mut().is_some_and(|models| {
                    models.retain(|_, until| end_time(until).is_some_and(|end| end > now));
                    !models.is_empty()
                })
            });
            if frozen.is_empty() {
                object.remove(FROZEN);
            }
        } else {
            object.remove(FROZEN);
        }
        holds_records(object) || object.contains_key("accounts") || object.contains_key(FROZEN)
    });
    Value::Object(providers.clone())
}

/// Drops what no longer blocks dispatch from a `default` / `models` / `groups` object.
fn prune(object: &mut serde_json::Map<String, Value>, now: chrono::DateTime<chrono::Utc>) {
    if object
        .get("default")
        .is_some_and(|record| !is_active(record, now))
    {
        object.remove("default");
    }
    for key in ["models", "groups"] {
        if let Some(records) = object.get_mut(key).and_then(Value::as_object_mut) {
            records.retain(|_, record| is_active(record, now));
            if records.is_empty() {
                object.remove(key);
            }
        } else {
            object.remove(key);
        }
    }
}

fn holds_records(object: &serde_json::Map<String, Value>) -> bool {
    ["default", "models", "groups"]
        .iter()
        .any(|key| object.contains_key(*key))
}

fn is_active(record: &Value, now: chrono::DateTime<chrono::Utc>) -> bool {
    let code = record["code"].as_str();
    if code == Some("auth") && record["until"].is_null() {
        return true;
    }
    if !matches!(code, Some("auth" | "quota" | "billing")) {
        return false;
    }
    end_time(&record["until"])
        .is_some_and(|end| end > now && end <= now + chrono::Duration::days(8))
}

fn end_time(until: &Value) -> Option<chrono::DateTime<chrono::FixedOffset>> {
    chrono::DateTime::parse_from_rfc3339(until.as_str()?).ok()
}

#[cfg(unix)]
fn same_file(file: &File, path: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    match (file.metadata(), fs::metadata(path)) {
        (Ok(a), Ok(b)) => a.dev() == b.dev() && a.ino() == b.ino(),
        _ => false,
    }
}
#[cfg(not(unix))]
fn same_file(_file: &File, path: &Path) -> bool {
    path.exists()
}

/// What one clear removes: the account's or CLI's own record, one model's, or one quota group's.
#[derive(Clone, Copy)]
pub enum Scope<'a> {
    Cli,
    Model(&'a str),
    Group(&'a str),
    /// The user's freeze of one model, or of all of them.
    Frozen(Option<&'a str>),
}

/// `account` names a named account's records under the CLI; None is the default account's, or for
/// a freeze the one set for every account.
pub fn clear(
    root: &Path,
    provider: &str,
    account: Option<&str>,
    scope: Scope,
) -> Result<(), String> {
    let lock_path = root.join("locks/provider-health.lock");
    fs::create_dir_all(lock_path.parent().unwrap()).map_err(|_| {
        crate::preferences::general::text(
            "暂时无法更新冷却状态，请稍后重试",
            "Unable to update cooldown status right now; try again later",
        )
        .to_string()
    })?;
    for _ in 0..5 {
        let mut options = OpenOptions::new();
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            options.share_mode(3); // Match Python: readers/writers may open, deletion waits.
        }
        let lock = options
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&lock_path)
            .map_err(|_| {
                crate::preferences::general::text(
                    "暂时无法更新冷却状态，请稍后重试",
                    "Unable to update cooldown status right now; try again later",
                )
                .to_string()
            })?;
        lock.try_lock().map_err(|_| {
            crate::preferences::general::text(
                "CLI 冷却状态正忙，请重试",
                "CLI cooldown status is busy; try again",
            )
            .to_string()
        })?;
        if !same_file(&lock, &lock_path) {
            continue;
        }
        let result = clear_locked(root, provider, account, scope);
        #[cfg(unix)]
        let _ = fs::remove_file(&lock_path);
        drop(lock);
        #[cfg(not(unix))]
        let _ = fs::remove_file(&lock_path);
        return result;
    }
    Err(crate::preferences::general::text(
        "CLI 冷却状态正忙，请重试",
        "CLI cooldown status is busy; try again",
    )
    .into())
}

fn clear_locked(
    root: &Path,
    provider: &str,
    account: Option<&str>,
    scope: Scope,
) -> Result<(), String> {
    let path = root.join(FILE);
    let bytes = match fs::read(&path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(_) => {
            return Err(crate::preferences::general::text(
                &format!(
                    "无法读取冷却状态文件（{}），请检查文件权限后重试",
                    path.display()
                ),
                &format!(
                    "Failed to read cooldown status file ({}); check file permissions and try again",
                    path.display()
                ),
            )
            .to_owned());
        }
    };
    let mut document: Value = serde_json::from_slice(&bytes).map_err(|_| {
        crate::preferences::general::text(
            &format!(
                "冷却状态文件（{}）格式损坏，删除该文件即可清除全部冷却",
                path.display()
            ),
            &format!(
                "Cooldown status file ({}) is corrupted; delete it to clear all cooldowns",
                path.display()
            ),
        )
        .to_owned()
    })?;
    if document["version"].as_i64() != Some(1) {
        return Err(crate::preferences::general::text(
            &format!(
                "冷却状态文件（{}）版本不受支持，删除该文件即可清除全部冷却",
                path.display()
            ),
            &format!(
                "Cooldown status file ({}) version is unsupported; delete it to clear all cooldowns",
                path.display()
            ),
        )
        .to_owned());
    }
    if let (Scope::Frozen(model), true) = (scope, document["providers"].is_object()) {
        if clear_freeze(
            &mut document,
            provider,
            account.unwrap_or(ANY),
            model.unwrap_or(ANY),
        ) {
            crate::data_files::write_atomic(root, FILE, &document)?;
        }
        return Ok(());
    }
    let providers = document["providers"].as_object_mut().ok_or_else(|| {
        crate::preferences::general::text(
            &format!(
                "冷却状态文件（{}）格式损坏，删除该文件即可清除全部冷却",
                path.display()
            ),
            &format!(
                "Cooldown status file ({}) is corrupted; delete it to clear all cooldowns",
                path.display()
            ),
        )
        .to_owned()
    })?;
    let changed = match providers.get_mut(provider) {
        Some(item) => match account {
            Some(account) => clear_account(item, account, scope),
            None => clear_item(item, scope),
        },
        None => false,
    };
    if changed && providers.get(provider).is_some_and(is_empty_record) {
        providers.remove(provider);
    }
    if changed {
        crate::data_files::write_atomic(root, FILE, &document)?;
    }
    Ok(())
}

/// Take one freeze out of the file; the observed records and the other freezes stay.
fn clear_freeze(document: &mut Value, provider: &str, account: &str, model: &str) -> bool {
    let Some(frozen) = document.get_mut(FROZEN).and_then(Value::as_object_mut) else {
        return false;
    };
    let Some(accounts) = frozen.get_mut(provider).and_then(Value::as_object_mut) else {
        return false;
    };
    let removed = remove_entry(accounts, account, model);
    if accounts.is_empty() {
        frozen.remove(provider);
    }
    if frozen.is_empty()
        && let Some(document) = document.as_object_mut()
    {
        document.remove(FROZEN);
    }
    removed
}

/// Take the scope's record out of one named account's entry; true when something was removed.
/// The CLI's own records and the other accounts' stay as they are.
fn clear_account(item: &mut Value, account: &str, scope: Scope) -> bool {
    let Some(accounts) = item.get_mut("accounts").and_then(Value::as_object_mut) else {
        return false;
    };
    let Some(entry) = accounts.get_mut(account) else {
        return false;
    };
    let changed = clear_item(entry, scope);
    if changed && is_empty_record(entry) {
        accounts.remove(account);
    }
    if accounts.is_empty()
        && let Some(object) = item.as_object_mut()
    {
        object.remove("accounts");
    }
    changed
}

/// Take the scope's record out of one provider's entry; true when something was removed.
fn clear_item(item: &mut Value, scope: Scope) -> bool {
    // A version 1 record is the CLI's own and has no models or groups.
    if item.get("code").is_some() {
        if !matches!(scope, Scope::Cli) {
            return false;
        }
        let accounts = item.get("accounts").cloned();
        *item = json!({});
        if let Some(accounts) = accounts {
            item["accounts"] = accounts;
        }
        return true;
    }
    let Some(object) = item.as_object_mut() else {
        return false;
    };
    match scope {
        Scope::Cli => object.remove("default").is_some(),
        Scope::Model(name) => remove_entry(object, "models", name),
        Scope::Group(name) => remove_entry(object, "groups", name),
        Scope::Frozen(_) => false,
    }
}

fn remove_entry(object: &mut serde_json::Map<String, Value>, key: &str, name: &str) -> bool {
    let removed = object
        .get_mut(key)
        .and_then(Value::as_object_mut)
        .and_then(|entries| entries.remove(name))
        .is_some();
    if object
        .get(key)
        .and_then(Value::as_object)
        .is_some_and(|entries| entries.is_empty())
    {
        object.remove(key);
    }
    removed
}

fn is_empty_record(item: &Value) -> bool {
    item.as_object().is_some_and(|object| object.is_empty())
}

pub(crate) fn request(
    root: &std::path::Path,
    method: &str,
    action: Option<&str>,
    body: &[u8],
) -> crate::response::Response {
    use crate::response::{Response, post};

    post(method, action, body, |payload| {
        let Some(provider) = payload["provider"]
            .as_str()
            .filter(|p| crate::providers::PROVIDERS.contains(p))
        else {
            return Response::error(
                400,
                crate::preferences::general::text("需要有效的 CLI", "A valid CLI is required"),
            );
        };
        if !payload["model"].is_null() && payload["model"].as_str().is_none_or(str::is_empty) {
            return Response::error(
                400,
                crate::preferences::general::text("需要有效的模型", "A valid model is required"),
            );
        }
        if !payload["group"].is_null() && payload["group"].as_str().is_none_or(str::is_empty) {
            return Response::error(
                400,
                crate::preferences::general::text(
                    "需要有效的额度组",
                    "A valid quota group is required",
                ),
            );
        }
        if !payload["account"].is_null()
            && !payload["account"]
                .as_str()
                .is_some_and(crate::accounts::valid_id)
        {
            return Response::error(
                400,
                crate::preferences::general::text("需要有效的账号", "A valid account is required"),
            );
        }
        let account = payload["account"].as_str();
        let frozen = payload["frozen"].as_bool() == Some(true);
        let scope = match (payload["model"].as_str(), payload["group"].as_str()) {
            (model, None) if frozen => Scope::Frozen(model),
            (_, Some(_)) if frozen => {
                return Response::error(
                    400,
                    crate::preferences::general::text(
                        "冻结没有额度组",
                        "Frozen entries do not have a quota group",
                    ),
                );
            }
            (Some(_), Some(_)) => {
                return Response::error(
                    400,
                    crate::preferences::general::text(
                        "模型与额度组只能选一个",
                        "Specify either a model or a quota group, not both",
                    ),
                );
            }
            (Some(model), None) => Scope::Model(model),
            (None, Some(group)) => Scope::Group(group),
            (None, None) => Scope::Cli,
        };
        match crate::provider_health::clear(root, provider, account, scope) {
            Ok(()) => Response::json(&json!({"cleared": true})),
            Err(error) => Response::error(400, &error),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn active_filters_expired_and_out_of_range_without_writing() {
        let root = tempfile::tempdir().unwrap();
        let now = chrono::Utc::now();
        let document = json!({"version": 1, "providers": {"claude": {
            "default": {"code":"auth", "until":null},
            "models": {
                "live": {"code":"quota", "until":(now + chrono::Duration::hours(1)).to_rfc3339()},
                "expired": {"code":"quota", "until":(now - chrono::Duration::seconds(1)).to_rfc3339()},
                "far": {"code":"billing", "until":(now + chrono::Duration::days(9)).to_rfc3339()}
            }, "groups": {"bad": {"code":"quota", "until":"invalid"}}
        }}});
        let bytes = serde_json::to_vec(&document).unwrap();
        fs::write(root.path().join(FILE), &bytes).unwrap();
        let reader = crate::data::Reader::new(root.path().to_path_buf());
        let response = reader.request("GET", "/app/provider-health", None, &[]);
        assert_eq!(response.status, 200);
        let response: Value = serde_json::from_slice(&response.body).unwrap();
        let filtered = &response["providers"];
        assert_eq!(filtered["claude"]["default"]["code"], "auth");
        assert_eq!(filtered["claude"]["models"].as_object().unwrap().len(), 1);
        assert!(filtered["claude"]["groups"].is_null());
        assert_eq!(fs::read(root.path().join(FILE)).unwrap(), bytes);
    }
    #[test]
    fn freezes_are_listed_beside_records_and_lifted_on_their_own() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join(FILE);
        let now = chrono::Utc::now();
        let live = (now + chrono::Duration::hours(1)).to_rfc3339();
        let past = (now - chrono::Duration::hours(1)).to_rfc3339();
        let document = json!({"version": 1,
        "providers": {
            "codex": {"code": "auth", "until": null},
            "claude": {"default": {"code": "auth", "until": null}}
        },
        "quota_cleared": {"codex": {"": {"": past}}},
        "frozen": {
            "codex": {"*": {"*": live, "gpt": live}, "a1": {"*": live}},
            "grok": {"*": {"*": live}},
            "claude": {"*": {"*": past}}
        }});
        // A freeze set at the 8-day limit still shows after the clock steps back; a malformed one
        // does not, and a file without readable records is refused unchanged.
        let far = (now + chrono::Duration::days(8) + chrono::Duration::minutes(5)).to_rfc3339();
        let odd = json!({"frozen": {"codex": {"*": {"*": far}}, "grok": "bad"}});
        assert_eq!(
            filter_active(with_freezes(json!({}), &odd["frozen"]), now),
            json!({"codex": {"frozen": {"*": {"*": far}}}})
        );
        let broken = serde_json::to_vec(&json!({"version": 1, "frozen": odd["frozen"]})).unwrap();
        fs::write(&path, &broken).unwrap();
        assert!(clear(root.path(), "codex", None, Scope::Frozen(None)).is_err());
        assert_eq!(fs::read(&path).unwrap(), broken);

        fs::write(&path, serde_json::to_vec(&document).unwrap()).unwrap();
        let shown = active(root.path());
        assert_eq!(shown["codex"]["default"]["code"], "auth");
        assert_eq!(shown["codex"]["frozen"], document["frozen"]["codex"]);
        assert_eq!(shown["grok"], json!({"frozen": {"*": {"*": live}}}));
        assert!(shown["claude"].get("frozen").is_none());
        assert_eq!(shown["claude"]["default"]["code"], "auth");

        // Lifting a freeze keeps the observed record, and clearing the record keeps the freezes.
        let lift = |body: Value| {
            let body = serde_json::to_vec(&body).unwrap();
            request(root.path(), "POST", Some("1"), &body).status
        };
        assert_eq!(lift(json!({"provider": "codex", "frozen": true})), 200);
        let left = read(root.path());
        assert_eq!(
            left["codex"]["frozen"],
            json!({"*": {"gpt": live}, "a1": {"*": live}})
        );
        assert_eq!(left["codex"]["default"]["code"], "auth");
        assert_eq!(lift(json!({"provider": "codex"})), 200);
        let left = read(root.path());
        assert!(left["codex"].get("default").is_none());
        assert_eq!(left["codex"]["frozen"]["a1"]["*"], json!(live));
        assert_eq!(
            lift(json!({"provider": "codex", "group": "g", "frozen": true})),
            400
        );
        for body in [
            json!({"provider": "codex", "model": "gpt", "frozen": true}),
            json!({"provider": "codex", "account": "a1", "frozen": true}),
            json!({"provider": "grok", "frozen": true}),
            json!({"provider": "claude", "frozen": true}),
        ] {
            assert_eq!(lift(body), 200);
        }
        let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert!(saved.get("frozen").is_none());
        assert_eq!(saved["quota_cleared"], document["quota_cleared"]);
    }
    #[test]
    fn clear_one_model_keeps_siblings() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join(FILE);
        fs::write(&path, r#"{"version":1,"providers":{"claude":{"models":{"a":{"code":"auth","until":null},"b":{"code":"billing","until":"future"}}}}}"#).unwrap();
        clear(root.path(), "claude", None, Scope::Model("a")).unwrap();
        assert!(read(root.path())["claude"]["models"].get("a").is_none());
        assert_eq!(
            read(root.path())["claude"]["models"]["b"]["code"],
            "billing"
        );
    }
    #[test]
    fn clear_one_group_keeps_models_and_other_groups() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join(FILE);
        let until = "2999-01-01T00:00:00Z";
        let group = |name: &str| json!({"code": "quota", "until": until, "reset": name});
        let document = json!({"version": 1, "providers": {"antigravity": {
            "models": {"m": {"code": "quota", "until": until}},
            "groups": {"Gemini Models": group("a"), "Claude and GPT models": group("b")}}}});
        fs::write(&path, serde_json::to_vec(&document).unwrap()).unwrap();
        let shown = read(root.path());
        assert_eq!(
            shown["antigravity"]["groups"]["Gemini Models"]["reset"],
            "a"
        );
        clear(root.path(), "antigravity", None, Scope::Model("m")).unwrap();
        assert!(read(root.path())["antigravity"].get("models").is_none());
        assert_eq!(
            read(root.path())["antigravity"]["groups"]
                .as_object()
                .unwrap()
                .len(),
            2
        );
        clear(
            root.path(),
            "antigravity",
            None,
            Scope::Group("Gemini Models"),
        )
        .unwrap();
        let left = read(root.path());
        assert!(left["antigravity"]["groups"].get("Gemini Models").is_none());
        assert_eq!(
            left["antigravity"]["groups"]["Claude and GPT models"],
            group("b")
        );
        clear(
            root.path(),
            "antigravity",
            None,
            Scope::Group("Claude and GPT models"),
        )
        .unwrap();
        assert!(read(root.path()).get("antigravity").is_none());
    }
    #[test]
    fn clear_preserves_other_providers_and_unknown_versions() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join(FILE);
        fs::write(&path, r#"{"version":1,"providers":{"claude":{"code":"auth","until":"future"},"grok":{"code":"quota","until":"future"}}}"#).unwrap();
        clear(root.path(), "claude", None, Scope::Cli).unwrap();
        assert!(read(root.path()).get("claude").is_none());
        assert_eq!(read(root.path())["grok"]["code"], "quota");
        let future = r#"{"version":2,"providers":{"grok":{}}}"#;
        fs::write(&path, future).unwrap();
        assert!(clear(root.path(), "grok", None, Scope::Cli).is_err());
        assert_eq!(fs::read_to_string(path).unwrap(), future);
    }
    #[test]
    fn a_named_account_is_filtered_and_cleared_on_its_own() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join(FILE);
        let now = chrono::Utc::now();
        let live = |hours: i64| json!({"code": "quota", "until": (now + chrono::Duration::hours(hours)).to_rfc3339()});
        let expired =
            json!({"code": "quota", "until": (now - chrono::Duration::hours(1)).to_rfc3339()});
        let document = json!({"version": 1, "providers": {"claude": {
            "default": {"code": "auth", "until": null},
            "accounts": {
                "a1": {"default": {"code": "auth", "until": null}, "models": {"opus": live(1)}},
                "a2": {"default": expired}
            }
        }}});
        fs::write(&path, serde_json::to_vec(&document).unwrap()).unwrap();
        let active = filter_active(read(root.path()), now);
        assert_eq!(active["claude"]["default"]["code"], "auth");
        assert_eq!(
            active["claude"]["accounts"]["a1"]["default"]["code"],
            "auth"
        );
        assert!(active["claude"]["accounts"].get("a2").is_none());

        clear(root.path(), "claude", Some("a1"), Scope::Cli).unwrap();
        let left = read(root.path());
        assert_eq!(left["claude"]["default"]["code"], "auth");
        assert!(left["claude"]["accounts"]["a1"].get("default").is_none());
        assert!(
            left["claude"]["accounts"]["a1"]["models"]
                .get("opus")
                .is_some()
        );

        // Clearing the default account keeps every named account's records.
        clear(root.path(), "claude", None, Scope::Cli).unwrap();
        let left = read(root.path());
        assert!(left["claude"].get("default").is_none());
        assert!(
            left["claude"]["accounts"]["a1"]["models"]
                .get("opus")
                .is_some()
        );

        clear(root.path(), "claude", Some("a1"), Scope::Model("opus")).unwrap();
        clear(root.path(), "claude", Some("a2"), Scope::Cli).unwrap();
        assert!(read(root.path())["claude"]["accounts"].get("a1").is_none());
    }
}

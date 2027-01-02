//! The row identity and effective orchestration modes shared with the MCP service.
use super::{Host, Hosts, managed_entry, split, transaction};
use crate::preferences::general::text;
use serde_json::{Map, Value, json};

const DISPATCH_TOOLS: [&str; 2] = ["start_agent", "recommend_seat"];

fn ordinary_mode<'a>(host: &Host, document: &'a Value) -> &'a str {
    if let Some(effective) = document.get("effective_apps") {
        effective[host.id].as_str().unwrap_or("off")
    } else {
        document["apps"][host.id]
            .as_str()
            .or(document["preset"].as_str())
            .unwrap_or("off")
    }
}

/// Mirrors OrchestrationFile.mode / t3_state_for_host for the row whose native config we write.
/// CodeBuddy and Pi share their MCP configs with T3 Code, so their selected T3 entry takes
/// precedence there.
fn dispatch_entry(
    host: &Host,
    document: &Value,
    t3: Result<Option<&Value>, ()>,
) -> Option<&'static str> {
    let ordinary = ordinary_mode(host, document);
    let ordinary_entry = match ordinary {
        "meetings" => return None,
        "off" => None,
        _ => Some("start_agent"),
    };
    if !matches!(host.boss, "codebuddy" | "pi") && !split::is_t3_antigravity_row(host.id) {
        return ordinary_entry;
    }

    match t3 {
        Err(()) if ordinary_entry.is_some() => Some("recommend_seat"),
        Ok(Some(t3)) if crate::rules::selects_t3(host.boss, document, t3) => Some("recommend_seat"),
        _ => ordinary_entry,
    }
}

/// Non-T3 Antigravity rows run `wait` in the background wherever the service tells an interactive
/// agy boss to wait that way: every orchestration mode, but not on Windows (wait_guidance probes
/// the agy CLI only on macOS and Linux).
fn wants_background_wait(host: &Host) -> bool {
    host.boss == "antigravity" && !split::is_t3_antigravity_row(host.id) && !cfg!(windows)
}

/// The variables a connection runs with: the host its service acts as, and the row it came from.
pub(super) fn host_env(host: &Host) -> Value {
    json!({"AGENTNAVE_HOST": host.boss, "AGENTNAVE_HOST_APP": host.id})
}
/// Add the connection's variables to an entry, keeping its other ones.
pub(super) fn set_host_env(entry: &mut Value, host: &Host, code: &str) -> Result<(), String> {
    let key = host.env_key();
    if entry.get(key).is_none() {
        entry[key] = json!({});
    }
    let env = entry[key].as_object_mut().ok_or(
        text(
            &format!("{code}:{key} 必须为对象"),
            &format!("{code}:{key} must be an object"),
        )
        .to_owned(),
    )?;
    if let Value::Object(wanted) = host_env(host) {
        env.extend(wanted);
    }
    drop_self_exclusion(env, crate::providers::own_provider(host.boss));
    Ok(())
}

/// Reconcile only the keys the tray manages, preserving explicit host values and other tools.
fn expose_dispatch(
    entry: &mut Value,
    key: &str,
    field: Option<&str>,
    marker: &Value,
    dispatch: Option<&str>,
) {
    // Pi's string shorthand applies to the whole server. The existing codemode shorthand can
    // be expanded to a per-tool map to make a single dispatch entry direct.
    if dispatch.is_some()
        && (entry.get(key).is_none() || (field.is_none() && entry[key] == "codemode"))
    {
        entry[key] = json!({});
    }
    let Some(tools) = entry.get_mut(key).and_then(Value::as_object_mut) else {
        return;
    };
    let was_empty = tools.is_empty();
    for tool in DISPATCH_TOOLS {
        if Some(tool) == dispatch {
            let value = tools
                .entry(tool)
                .or_insert_with(|| field.map_or_else(|| marker.clone(), |_| json!({})));
            if let Some(field) = field
                && let Some(settings) = value.as_object_mut()
            {
                settings.entry(field).or_insert_with(|| marker.clone());
            }
        } else {
            remove_marker(tools, tool, field, marker);
        }
    }
    if !was_empty && tools.is_empty() {
        entry.as_object_mut().unwrap().remove(key);
    }
}

fn reconcile_tool_marker(
    entry: &mut Value,
    key: &str,
    tool: &str,
    field: &str,
    marker: &Value,
    enabled: bool,
) {
    if enabled && entry.get(key).is_none() {
        entry[key] = json!({});
    }
    let Some(tools) = entry.get_mut(key).and_then(Value::as_object_mut) else {
        return;
    };
    let was_empty = tools.is_empty();
    if enabled {
        let value = tools.entry(tool).or_insert_with(|| json!({}));
        if let Some(settings) = value.as_object_mut() {
            settings.entry(field).or_insert_with(|| marker.clone());
        }
    } else {
        remove_marker(tools, tool, Some(field), marker);
    }
    if !was_empty && tools.is_empty() {
        entry.as_object_mut().unwrap().remove(key);
    }
}

fn remove_marker(tools: &mut Map<String, Value>, tool: &str, field: Option<&str>, marker: &Value) {
    let remove = match field {
        Some(field) => tools
            .get_mut(tool)
            .and_then(Value::as_object_mut)
            .is_some_and(|settings| {
                if settings.get(field) == Some(marker) {
                    settings.remove(field);
                    return settings.is_empty();
                }
                false
            }),
        None => tools.get(tool) == Some(marker),
    };
    if remove {
        tools.remove(tool);
    }
}

/// The manual setup once excluded each host's own CLI; that choice now lives in
/// `orchestration.json`, so only the other providers stay excluded (ADR-0096).
fn drop_self_exclusion(env: &mut serde_json::Map<String, Value>, own: &str) {
    const KEY: &str = "AGENTNAVE_EXCLUDED_PROVIDERS";
    let Some(listed) = env.get(KEY).and_then(Value::as_str) else {
        return;
    };
    let names: Vec<&str> = listed.split(',').collect();
    if !names
        .iter()
        .any(|name| name.trim().eq_ignore_ascii_case(own))
    {
        return;
    }
    let others: Vec<&str> = names
        .into_iter()
        .map(str::trim)
        .filter(|name| !name.is_empty() && !name.eq_ignore_ascii_case(own))
        .collect();
    if others.is_empty() {
        env.remove(KEY);
    } else {
        env.insert(KEY.into(), json!(others.join(",")));
    }
}

impl Hosts {
    /// Every connected row's mode as the rules files apply it, kept in orchestration.json.
    pub fn effective_apps(&self, document: &Value) -> Value {
        crate::rules::effective(&self.connected_rule_apps(), &self.context.home, document)
    }

    pub(super) fn sync_dispatch(
        &self,
        document: &Value,
        t3: Result<Option<&Value>, ()>,
    ) -> Vec<Value> {
        let mut failures = Vec::new();
        if self.uninstalling || self.settings_error.is_some() {
            return failures;
        }
        for host in self
            .registry()
            .into_iter()
            .filter(|host| host.root.confirmed)
        {
            let (key, field, marker) = match host.boss {
                "antigravity" => ("tools", Some("eager"), json!(true)),
                "codebuddy" => ("tools", Some("defer_loading"), json!(false)),
                "pi" => ("toolExposure", None, json!("direct")),
                _ => continue,
            };
            let dispatch = dispatch_entry(&host, document, t3);
            let ordinary_antigravity =
                host.boss == "antigravity" && !split::is_t3_antigravity_row(host.id);
            let wait_bg = wants_background_wait(&host);
            let wait_eager = ordinary_antigravity && dispatch == Some("start_agent");
            let wait_bg_marker = json!("always");
            for path in &host.user_layers {
                if !path.exists() {
                    continue;
                }
                if let Err(error) = transaction::edit(
                    transaction::Target {
                        path,
                        home: &self.context.home,
                        app: &self.context.app,
                        id: host.id,
                        format: host.format,
                        key: host.key,
                    },
                    |latest| {
                        if let Some(entry) =
                            latest.as_mut().filter(|entry| managed_entry(&host, entry))
                        {
                            let row = entry[host.env_key()]["AGENTNAVE_HOST_APP"]
                                .as_str()
                                .map(str::trim);
                            match row {
                                Some(row) if row == host.id => {
                                    expose_dispatch(entry, key, field, &marker, dispatch);
                                    if ordinary_antigravity {
                                        reconcile_tool_marker(
                                            entry,
                                            "tools",
                                            "wait",
                                            "background",
                                            &wait_bg_marker,
                                            wait_bg,
                                        );
                                        reconcile_tool_marker(
                                            entry, "tools", "wait", "eager", &marker, wait_eager,
                                        );
                                    }
                                }
                                None | Some("") => {
                                    expose_dispatch(entry, key, field, &marker, None);
                                    if ordinary_antigravity {
                                        reconcile_tool_marker(
                                            entry,
                                            "tools",
                                            "wait",
                                            "background",
                                            &wait_bg_marker,
                                            false,
                                        );
                                        reconcile_tool_marker(
                                            entry, "tools", "wait", "eager", &marker, false,
                                        );
                                    }
                                }
                                // The connection identifies itself as a different row.
                                _ => {}
                            }
                        }
                        Ok(())
                    },
                ) {
                    failures.push(json!({"path": path, "error": error}));
                }
            }
        }
        failures
    }
}

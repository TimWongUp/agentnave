//! Whether a direct pick names something this machine has: a registered account of that CLI,
//! an installed CLI, one of its listed text models and a level that model offers. The model
//! catalog is the one the settings page already loaded (the last probe plus `members.json`), so
//! this runs only when the user saves a new pick; a run checks the account alone and leaves the
//! CLI's health to the service.

use crate::accounts::Account;
use crate::preferences::general::text;
use serde_json::Value;

/// The direct pick's account, when it names one, must still be registered for that CLI.
pub(crate) fn account_problem(
    provider: &str,
    account: Option<&str>,
    accounts: Result<&[Account], &str>,
) -> Option<String> {
    let account = account?;
    let accounts = match accounts {
        Ok(accounts) => accounts,
        Err(error) => {
            return Some(format!(
                "{}{error}",
                text("无法确认所选账号：", "Could not verify selected account: ")
            ));
        }
    };
    (!accounts
        .iter()
        .any(|item| item.id == account && item.provider == provider))
    .then(|| {
        text(
            &format!("所选账号 {account} 已不是 {provider} 的已登记账号，请在记忆页重新选择"),
            &format!("Selected account {account} is no longer a registered {provider} account; choose another on the Memory page"),
        )
        .to_owned()
    })
}

/// The ids `members.json` keeps for `provider`'s models.
fn configured<'a>(
    members: Option<&'a Value>,
    provider: &str,
) -> Option<&'a serde_json::Map<String, Value>> {
    members?["clis"][provider]["models"].as_object()
}

/// The probe's entry for `id`, by its id or by one of the `aliases` the probe gives it (Codex
/// lists one model as `codex/X` or `X`), as the settings page's `listedEntry` finds it.
fn listed_entry<'a>(probe: &'a Value, id: &str) -> Option<&'a Value> {
    let listed = probe["models"].as_array()?;
    listed.iter().find(|item| item["id"] == id).or_else(|| {
        listed.iter().find(|item| {
            item["aliases"]
                .as_array()
                .is_some_and(|aliases| aliases.iter().any(|alias| alias == id))
        })
    })
}

/// Whether two saved names are one model: equal, or the same listed entry (`sameModel`).
fn same_model(probe: &Value, a: &str, b: &str) -> bool {
    let key = |id: &str| {
        listed_entry(probe, id)
            .and_then(|item| item["id"].as_str())
            .map_or_else(|| id.to_owned(), str::to_owned)
    };
    a == b || key(a) == key(b)
}

/// Whether `members.json` enables `provider` for `scenario = false` calls, matching
/// `member_policy.py::cli_confirmed`. Without `members.json`, every installed CLI is enabled.
fn cli_confirmed(members: Option<&Value>, provider: &str) -> bool {
    let Some(modes) = members.and_then(|doc| doc["modes"].as_object()) else {
        return true;
    };
    if modes.contains_key("task") && modes.contains_key("discussion") {
        return modes.values().any(|selection| {
            selection
                .as_object()
                .is_some_and(|selection| selection.contains_key(provider))
        });
    }
    modes
        .get("task")
        .and_then(Value::as_object)
        .is_none_or(|selection| selection.contains_key(provider))
}

/// The model allow-list `member_policy.py::select_model` applies when `scenario = false` and
/// `mode = "task"`: explicit `clis[provider].allowed_models` (where `null` means unrestricted),
/// otherwise the legacy `modes.task[provider].models` (falling back to `modes.discussion`) list.
fn allowed_pool<'a>(members: Option<&'a Value>, provider: &str) -> Option<&'a Vec<Value>> {
    let doc = members?;
    if let Some(cli) = doc["clis"][provider].as_object()
        && let Some(value) = cli.get("allowed_models")
    {
        return value.as_array();
    }
    let modes = doc["modes"].as_object()?;
    let selection = modes
        .get("task")
        .and_then(|mode| mode.get(provider))
        .or_else(|| modes.get("discussion").and_then(|mode| mode.get(provider)))?;
    selection["models"]
        .as_array()
        .filter(|models| !models.is_empty())
}

/// The pick's CLI, model and level against the loaded catalog and `members.json`, matching the
/// service's `apply_member(..., mode="task", scenario=False, seat_selected=False)` policy:
/// the CLI must be installed and enabled in `members.json`; the model must be in the probe's
/// models (or saved models when unprobed) and within the CLI's `allowed_models` or legacy scene
/// list; when `clis[provider].models[model].efforts` is non-empty it restricts the allowed levels,
/// otherwise the model's own probe levels (else its CLI's) plus any configured default effort
/// apply. The catalogs hold the CLIs' text models only; an image seat is a seat kind, never one.
pub(crate) fn model_problem(
    provider: &str,
    model: &str,
    effort: Option<&str>,
    detected: &Value,
    members: Option<&Value>,
) -> Option<String> {
    let probe = &detected[provider];
    if probe["installed"] != true {
        return Some(
            text(
                &format!("客户端 {provider} 未安装或未检测到，请先在设置里配置"),
                &format!("CLI {provider} is not installed or not detected; configure it in Settings first"),
            )
            .to_owned(),
        );
    }
    if !cli_confirmed(members, provider) {
        return Some(
            text(
                &format!("客户端 {provider} 未在应用里启用，请先在设置里启用或改选其他客户端"),
                &format!("CLI {provider} is not enabled in the app; enable it in Settings or choose another CLI"),
            )
            .to_owned(),
        );
    }
    let same = |a: &str, b: &str| same_model(probe, a, b);
    let modes = members
        .and_then(|doc| doc["modes"].as_object())
        .into_iter()
        .flat_map(|modes| modes.values());
    let known = if probe["models"].as_array().is_some_and(|m| !m.is_empty()) {
        listed_entry(probe, model).is_some()
    } else {
        configured(members, provider)
            .into_iter()
            .flat_map(|models| models.keys().map(String::as_str))
            .chain(
                modes
                    .filter_map(|mode| mode[provider]["models"].as_array())
                    .flatten()
                    .filter_map(Value::as_str),
            )
            .any(|id| id == model)
    };
    let pool = allowed_pool(members, provider);
    let in_pool = |pool: &Vec<Value>| {
        pool.iter()
            .filter_map(Value::as_str)
            .any(|id| same(id, model))
    };
    if !known || pool.is_some_and(|pool| !in_pool(pool)) {
        return Some(
            text(
                &format!("模型 {model} 不在 {provider} 可用的文本模型里"),
                &format!("Model {model} is not in {provider}'s available text models"),
            )
            .to_owned(),
        );
    }
    let effort = effort?;
    // Configured levels sit under the name the settings already give the model (`savedName`).
    let saved = configured(members, provider)
        .and_then(|models| models.keys().find(|id| same(id, model)))
        .map_or(model, String::as_str);
    let shared = configured(members, provider).and_then(|models| models.get(saved));
    let shared_efforts = shared
        .and_then(|config| config["efforts"].as_array())
        .filter(|levels| !levels.is_empty());
    let offered = if let Some(allowed) = shared_efforts {
        // Matches `MemberFile.apply(..., scenario=False)`: non-empty `config.efforts` is the allow-list.
        allowed.iter().any(|level| level == effort)
    } else {
        let own = listed_entry(probe, model)
            .and_then(|item| item["efforts"].as_array())
            .or_else(|| probe["efforts"].as_array());
        own.into_iter().flatten().any(|level| level == effort)
            || shared.is_some_and(|config| config["effort"] == effort)
    };
    (!offered).then(|| {
        text(
            &format!("模型 {model} 不支持推理档 {effort}"),
            &format!("Model {model} does not support reasoning effort {effort}"),
        )
        .to_owned()
    })
}

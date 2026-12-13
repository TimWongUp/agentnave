//! Whether a direct pick names something this machine has: a registered account of that CLI,
//! an installed CLI, one of its listed text models and a level that model offers. The model
//! catalog is the one the settings page already loaded (the last probe plus `members.json`), so
//! this runs only when the user saves a new pick; a run checks the account alone and leaves the
//! CLI's health to the service.

use crate::accounts::Account;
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
        Err(error) => return Some(format!("无法确认所选账号：{error}")),
    };
    (!accounts
        .iter()
        .any(|item| item.id == account && item.provider == provider))
    .then(|| format!("所选账号 {account} 已不是 {provider} 的已登记账号，请在记忆页重新选择"))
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

/// The pick's CLI, model and level against the loaded catalog, by the settings page's rules
/// (`getAllModelIds`, `outOfPool`, `effortLevels`), names matched through the probe's aliases:
/// the probe's models, or without a listing the ones `members.json` names for that CLI;
/// narrowed by the CLI's `allowed_models`; a model's own levels, else its CLI's, plus the
/// configured ones. The catalogs hold the CLIs' text models only; an image seat is a seat kind,
/// never one of them.
pub(crate) fn model_problem(
    provider: &str,
    model: &str,
    effort: Option<&str>,
    detected: &Value,
    members: Option<&Value>,
) -> Option<String> {
    let probe = &detected[provider];
    if probe["installed"] != true {
        return Some(format!(
            "客户端 {provider} 未安装或未检测到，请先在设置里配置"
        ));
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
                    .clone()
                    .filter_map(|mode| mode[provider]["models"].as_array())
                    .flatten()
                    .filter_map(Value::as_str),
            )
            .any(|id| id == model)
    };
    let pool = members.and_then(|doc| doc["clis"][provider]["allowed_models"].as_array());
    let in_pool = |pool: &Vec<Value>| {
        pool.iter()
            .filter_map(Value::as_str)
            .any(|id| same(id, model))
    };
    if !known || pool.is_some_and(|pool| !in_pool(pool)) {
        return Some(format!("模型 {model} 不在 {provider} 可用的文本模型里"));
    }
    let effort = effort?;
    let own = listed_entry(probe, model)
        .and_then(|item| item["efforts"].as_array())
        .or_else(|| probe["efforts"].as_array());
    // Configured levels sit under the name the settings already give the model (`savedName`).
    let saved = configured(members, provider)
        .and_then(|models| models.keys().find(|id| same(id, model)))
        .map_or(model, String::as_str);
    let shared = configured(members, provider).and_then(|models| models.get(saved));
    let overrides = modes.filter_map(|mode| mode[provider]["overrides"].get(saved));
    let offered = own.into_iter().flatten().any(|level| level == effort)
        || shared.into_iter().chain(overrides).any(|config| {
            config["effort"] == effort
                || config["efforts"]
                    .as_array()
                    .is_some_and(|levels| levels.iter().any(|level| level == effort))
        });
    (!offered).then(|| format!("模型 {model} 不支持推理档 {effort}"))
}

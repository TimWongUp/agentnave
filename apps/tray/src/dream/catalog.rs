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

/// The pick's CLI, model and level against the loaded catalog, the way the settings page
/// lists them: the probe's models (or, without a listing, the configured ones), narrowed by
/// the CLI's `allowed_models`; a model's own levels, else its CLI's, plus configured ones.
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
    let listed = probe["models"]
        .as_array()
        .filter(|models| !models.is_empty());
    let entry = listed.and_then(|models| models.iter().find(|item| item["id"] == model));
    let known = match listed {
        Some(_) => entry.is_some(),
        None => configured(members, provider).is_some_and(|models| models.contains_key(model)),
    };
    let pool = members
        .map(|doc| &doc["clis"][provider]["allowed_models"])
        .and_then(Value::as_array);
    if !known || pool.is_some_and(|pool| !pool.iter().any(|item| item == model)) {
        return Some(format!("模型 {model} 不在 {provider} 可用的文本模型里"));
    }
    let effort = effort?;
    let own = entry
        .and_then(|item| item["efforts"].as_array())
        .or_else(|| probe["efforts"].as_array());
    let shared = configured(members, provider).and_then(|models| models.get(model));
    let overrides = members
        .and_then(|doc| doc["modes"].as_object())
        .into_iter()
        .flat_map(|modes| modes.values())
        .filter_map(|mode| mode[provider]["overrides"].get(model));
    let offered = own.into_iter().flatten().any(|level| level == effort)
        || shared.into_iter().chain(overrides).any(|config| {
            config["effort"] == effort
                || config["efforts"]
                    .as_array()
                    .is_some_and(|levels| levels.iter().any(|level| level == effort))
        });
    (!offered).then(|| format!("模型 {model} 不支持推理档 {effort}"))
}

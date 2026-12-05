//! One Codex model goes by two names: a gateway that takes over Codex (magpie) lists OpenAI
//! models as `codex/X`, Codex's own cache as `X`. The model lists the App reads carry the other
//! name as `aliases`, so a setting saved under either name still finds its model; the settings
//! files keep the name they were saved with. Mirrors `agentnave.adapters.codex_models`.
use serde_json::{Value, json};

const CODEX_PREFIX: &str = "codex/";

/// The other name of `model` for the CLI (or T3 driver) `provider`; any other `route/model` slug
/// is a different route, never the same model.
pub fn alias(provider: &str, model: &str) -> Option<String> {
    if provider != "codex" {
        return None;
    }
    match model.strip_prefix(CODEX_PREFIX) {
        Some(bare) => (!bare.is_empty() && !bare.contains('/')).then(|| bare.to_owned()),
        None => {
            (!model.is_empty() && !model.contains('/')).then(|| format!("{CODEX_PREFIX}{model}"))
        }
    }
}

/// Adds `aliases` to each model of a list whose other name the list does not carry itself.
pub fn annotate(provider: &str, models: &mut [Value], id_key: &str) {
    let listed: Vec<String> = models
        .iter()
        .filter_map(|model| model[id_key].as_str().map(str::to_owned))
        .collect();
    for model in models.iter_mut() {
        let Some(other) = model[id_key].as_str().and_then(|id| alias(provider, id)) else {
            continue;
        };
        if !listed.contains(&other) {
            model["aliases"] = json!([other]);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_codex_prefix_names_one_model_twice() {
        assert_eq!(
            alias("codex", "gpt-6.2-sol").as_deref(),
            Some("codex/gpt-6.2-sol")
        );
        assert_eq!(
            alias("codex", "codex/gpt-6.2-sol").as_deref(),
            Some("gpt-6.2-sol")
        );
        for other in [
            "trae-cn/deepseek-v4",
            "google/gemini",
            "grok/x",
            "codex/trae-cn/x",
            "codex/",
            "",
        ] {
            assert_eq!(alias("codex", other), None, "{other}");
        }
        assert_eq!(alias("claude", "sonnet"), None);
    }

    #[test]
    fn a_list_names_the_other_spelling_it_lacks() {
        let mut models = vec![
            json!({"id": "codex/gpt-6.2-sol"}),
            json!({"id": "gpt-6.1-terra"}),
            json!({"id": "codex/gpt-6.1-terra"}),
            json!({"id": "trae-cn/deepseek-v4"}),
        ];
        annotate("codex", &mut models, "id");
        assert_eq!(models[0]["aliases"], json!(["gpt-6.2-sol"]));
        assert!(models[1].get("aliases").is_none() && models[2].get("aliases").is_none());
        assert!(models[3].get("aliases").is_none());
    }
}

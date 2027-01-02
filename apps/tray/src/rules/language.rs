//! The language of what the App writes into the hosts' global rules: the orchestration block, the
//! memory block and the pages a new memory root starts with. It is its own saved choice
//! (`rules_language` in settings.json), so switching the interface language never rewrites a host.
use crate::preferences::general::{current_language, text};
use serde_json::Value;
use std::path::{Path, PathBuf};

pub(crate) const ALL: [&str; 2] = ["zh", "en"];

/// Files an App before this setting left in the data root; their rules were always Chinese.
const EARLIER_FILES: [&str; 4] = [
    "settings.json",
    "orchestration.json",
    "seats.json",
    "t3-seats.json",
];

/// The name as one of [`ALL`].
pub(crate) fn known(language: &str) -> Option<&'static str> {
    ALL.into_iter().find(|known| *known == language)
}

/// The language a rules document (`rules::rules_document`) is written in.
pub(crate) fn of(document: &Value) -> &'static str {
    document["rules_language"]
        .as_str()
        .and_then(known)
        .unwrap_or("zh")
}

/// The saved language. Without one, an install from before this setting stays Chinese and a new
/// one starts in the interface language. Errs while settings.json cannot be read.
pub(crate) fn resolve(data: &Path) -> Result<&'static str, String> {
    if let Some(saved) = crate::settings::rules_language(data)? {
        return Ok(saved);
    }
    let earlier = EARLIER_FILES
        .iter()
        .any(|name| std::fs::symlink_metadata(data.join(name)).is_ok());
    Ok(if earlier { "zh" } else { current_language() })
}

/// Settle the language once, at start-up before anything else writes to the data root.
pub(crate) fn ensure_saved(data: &Path) {
    if crate::PREVIEW || matches!(crate::settings::rules_language(data), Ok(Some(_))) {
        return;
    }
    let saved =
        resolve(data).and_then(|language| crate::settings::save_rules_language(data, language));
    if let Err(error) = saved {
        eprintln!("Failed to save the rules language: {error}");
    }
}

/// The language the blocks in these files are in, for when the saved choice cannot be read: a
/// damaged settings.json must not turn a host's rules into the other language.
pub(crate) fn written_in(paths: &[PathBuf]) -> &'static str {
    let english_title = super::catalog::section_in("en", "shared").lines().next();
    let chinese_title = super::catalog::section_in("zh", "shared").lines().next();
    // A custom block may have no title. Only use complete generated lines as evidence.
    let roles = [false, true].map(|medium| super::roles::sections_in("en", medium));
    let generated = |line: &str| {
        line == super::catalog::section_in("en", "image_generation").trim_start()
            || roles
                .iter()
                .filter_map(Value::as_object)
                .flat_map(|m| m.values())
                .filter_map(Value::as_str)
                .any(|text| text.trim_start() == line)
    };
    let english = paths.iter().any(|path| {
        let content = std::fs::read_to_string(path).unwrap_or_default();
        let block = |found: Result<Option<(usize, usize)>, String>| {
            found
                .ok()
                .flatten()
                .map(|(start, end)| &content[start..end])
        };
        block(super::find(&content)).is_some_and(|block| {
            let title = block.lines().nth(1);
            title == english_title || (title != chinese_title && block.lines().any(generated))
        }) || block(super::find_memory(&content)).is_some_and(|block| {
            block
                .lines()
                .find_map(crate::memory::l0::parse_root_header)
                .is_some_and(|(language, _)| language == "en")
        })
    });
    if english { "en" } else { "zh" }
}

/// The language a request names.
pub(crate) fn requested(payload: &Value) -> Result<&'static str, String> {
    payload["language"].as_str().and_then(known).ok_or_else(|| {
        text(
            "规则语言必须为 zh 或 en",
            "The rules language must be zh or en",
        )
        .to_owned()
    })
}

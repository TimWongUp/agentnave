//! Validation and defaults shared by the pages and native App integrations.
use std::sync::atomic::{AtomicU8, Ordering};

use serde_json::{Value, json};

const LANG_UNSET: u8 = 0;
const LANG_ZH: u8 = 1;
const LANG_EN: u8 = 2;

pub(super) struct LanguageCache(AtomicU8);

impl LanguageCache {
    pub(super) const fn new() -> Self {
        Self(AtomicU8::new(LANG_UNSET))
    }

    fn decode(code: u8) -> Option<&'static str> {
        match code {
            LANG_ZH => Some("zh"),
            LANG_EN => Some("en"),
            _ => None,
        }
    }

    fn encode(lang: &str) -> u8 {
        if is_english_lang(lang) {
            LANG_EN
        } else {
            LANG_ZH
        }
    }

    pub(super) fn get_or_init(&self, init: impl FnOnce() -> &'static str) -> &'static str {
        Self::decode(self.0.load(Ordering::Acquire)).unwrap_or_else(|| self.store(init()))
    }

    pub(super) fn refresh_from_document(&self, document: &Value, locale: &str) -> &'static str {
        let language = document
            .get("general")
            .and_then(|section| section.get("language"))
            .and_then(Value::as_str)
            .filter(|language| ["zh", "en"].contains(language))
            .unwrap_or("system");
        self.store(resolved_language(language, locale))
    }

    fn store(&self, lang: &'static str) -> &'static str {
        self.0.store(Self::encode(lang), Ordering::Release);
        lang
    }
}

static LANGUAGE_CACHE: LanguageCache = LanguageCache::new();

pub fn validate(field: &str, value: &Value) -> Result<(), String> {
    let name = format!("general.{field}");
    match field {
        "character_style" => super::one_of(value, &["static", "video-272", "video-544"], &name),
        "language" => super::one_of(value, &["system", "zh", "en"], &name),
        "theme" => super::one_of(value, &["system", "light", "dark"], &name),
        "motion" => super::one_of(value, &["system", "reduce", "full"], &name),
        "office_theme" => super::one_of(value, &["clockwork", "tide", "fan"], &name),
        "tray_click" => super::one_of(value, &["panel", "office"], &name),
        "tray_font" => super::one_of(
            value,
            &["futura", "baskerville", "typewriter", "marker"],
            &name,
        ),
        "scale" if matches!(value.as_u64(), Some(90 | 100 | 115)) => Ok(()),
        "scale" => Err(text(
            &format!("{name} 必须为 90、100 或 115"),
            &format!("{name} must be 90, 100, or 115"),
        )
        .into()),
        "autostart" | "open_on_start" | "tray_count" | "keep_awake" | "battery_still"
        | "pause_unfocused"
            if value.is_boolean() =>
        {
            Ok(())
        }
        "autostart" | "open_on_start" | "tray_count" | "keep_awake" | "battery_still"
        | "pause_unfocused" => Err(text(
            &format!("{name} 必须为布尔值"),
            &format!("{name} must be a boolean"),
        )
        .into()),
        _ => Err(format!(
            "{}{name}",
            text("未知的设置项：", "Unknown setting: ")
        )),
    }
}

pub fn effective(document: &Value, autostart: bool) -> Value {
    let mut result = json!({
        "language": "system", "theme": "system", "office_theme": "clockwork", "motion": "system", "scale": 100,
        "autostart": autostart, "open_on_start": true, "tray_click": "panel",
        "tray_count": true, "tray_font": "baskerville", "keep_awake": false, "battery_still": false, "pause_unfocused": true, "character_style": "static",
    });
    if let Some(saved) = document["general"].as_object() {
        for (field, value) in saved {
            if field != "autostart" && validate(field, value).is_ok() {
                result[field] = value.clone();
            }
        }
    }
    result
}

pub fn current() -> Value {
    let document = Value::Object(super::read(&super::dir()).unwrap_or_default());
    effective(&document, false)
}

pub fn reject_autostart(preview: bool, changes: &Value) -> Result<(), String> {
    if preview && changes["general"].get("autostart").is_some() {
        Err(text(
            "预览版不可修改开机启动",
            "Cannot change launch at login in preview builds",
        )
        .into())
    } else {
        Ok(())
    }
}

pub fn resolved_language(language: &str, locale: &str) -> &'static str {
    match language {
        "en" => "en",
        "zh" => "zh",
        _ if locale
            .trim()
            .as_bytes()
            .get(..2)
            .is_some_and(|prefix| prefix.eq_ignore_ascii_case(b"zh")) =>
        {
            "zh"
        }
        _ => "en",
    }
}

pub fn is_english_lang(lang: &str) -> bool {
    lang.eq_ignore_ascii_case("en")
}

pub fn text_for<'a>(lang: &str, zh: &'a str, en: &'a str) -> &'a str {
    if is_english_lang(lang) { en } else { zh }
}

#[cfg(not(test))]
pub(crate) fn system_locale() -> String {
    sys_locale::get_locale().unwrap_or_default()
}

/// Pin test locale so Rust unit tests do not depend on the host OS locale.
#[cfg(test)]
pub(crate) fn system_locale() -> String {
    "zh-CN".into()
}

#[cfg(test)]
std::thread_local! {
    static TEST_LANGUAGE_OVERRIDE: std::cell::Cell<Option<&'static str>> =
        const { std::cell::Cell::new(None) };
}

#[cfg(test)]
struct TestLanguageGuard(Option<&'static str>);

#[cfg(test)]
impl Drop for TestLanguageGuard {
    fn drop(&mut self) {
        TEST_LANGUAGE_OVERRIDE.with(|cell| cell.set(self.0));
    }
}

#[cfg(test)]
pub fn with_test_language<T>(lang: &str, f: impl FnOnce() -> T) -> T {
    let normalized = if is_english_lang(lang) { "en" } else { "zh" };
    let previous = TEST_LANGUAGE_OVERRIDE.with(|cell| cell.replace(Some(normalized)));
    let _guard = TestLanguageGuard(previous);
    f()
}

pub fn current_language() -> &'static str {
    #[cfg(test)]
    if let Some(lang) = TEST_LANGUAGE_OVERRIDE.with(|cell| cell.get()) {
        return lang;
    }
    LANGUAGE_CACHE.get_or_init(saved_language)
}

fn saved_language() -> &'static str {
    resolved_language(&super::language(&super::dir()), &system_locale())
}

pub fn refresh_language() -> &'static str {
    LANGUAGE_CACHE.store(saved_language())
}

pub(super) fn refresh_language_from(document: &Value) -> &'static str {
    LANGUAGE_CACHE.refresh_from_document(document, &system_locale())
}

pub fn text<'a>(zh: &'a str, en: &'a str) -> &'a str {
    text_for(current_language(), zh, en)
}

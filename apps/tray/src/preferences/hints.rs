//! One-time hints the user has put away; a hint once dismissed never shows again.

use serde_json::Value;

/// The hints the pages know: the decision model is set up while the boss still picks the seats.
const HINTS: &[&str] = &["decision_picker"];

pub(super) fn validate(field: &str, value: &Value) -> Result<(), String> {
    if !HINTS.contains(&field) {
        return Err(format!("未知的设置项：hints.{field}"));
    }
    match value {
        Value::Bool(true) => Ok(()),
        _ => Err(format!("hints.{field} 只能为 true")),
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    #[test]
    fn a_dismissed_hint_is_kept_and_cannot_be_brought_back() {
        let dir = tempfile::tempdir().unwrap();
        let saved =
            crate::preferences::update(dir.path(), &json!({"hints": {"decision_picker": true}}))
                .unwrap();
        assert_eq!(saved["hints"]["decision_picker"], true);
        assert_eq!(
            crate::preferences::read(dir.path()).unwrap()["hints"]["decision_picker"],
            true
        );
        for patch in [
            json!({"decision_picker": false}),
            json!({"decision_picker": "yes"}),
            json!({"other": true}),
        ] {
            let result = crate::preferences::update(dir.path(), &json!({"hints": patch}));
            assert!(result.is_err(), "{patch}");
        }
    }
}

use super::*;
use tempfile::tempdir;

fn candidate(instance: &str, model: &str) -> Value {
    json!({"instance": instance, "model": model, "options": []})
}

#[test]
fn slots_catalog_loads_from_single_source_in_order() {
    let ids: Vec<&str> = slots()
        .as_array()
        .unwrap()
        .iter()
        .map(|slot| slot["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, vec!["review-main", "review-quick", "review-verify"]);
    assert!(is_slot_id("review-main"));
    assert!(!is_slot_id("correctness-reviewer"));
    assert!(is_legacy_role("correctness-reviewer"));
    assert!(is_reserved_id("review-main"));
    assert!(is_reserved_id("adversarial-verifier"));
    assert!(!is_reserved_id("custom-seat"));
}

#[test]
fn resolve_derives_from_legacy_with_verify_priority() {
    let dir = tempdir().unwrap();
    let review = json!({
        "version": 1,
        "seats": {
            "correctness-reviewer": {"provider": "codex", "model": "gpt-6.1-sol"},
            "correctness-reviewer-easy": {"provider": "pi", "model": "fast-m"},
            "architecture-reviewer": {"provider": "claude", "model": "sonnet"},
            "security-reviewer": {"provider": "claude", "model": "opus"}
        }
    });
    fs::write(dir.path().join("review.json"), review.to_string()).unwrap();

    let t3 = json!({
        "version": 1,
        "enabled": true,
        "seats": [],
        "review": {
            "correctness-reviewer": [candidate("codex", "gpt-6.2")],
            "security-reviewer": [candidate("claudeAgent", "opus")],
            "adversarial-verifier": [candidate("codex", "gpt-6.2-verify")]
        }
    });
    fs::write(dir.path().join("t3-seats.json"), t3.to_string()).unwrap();

    let derived = resolve(dir.path()).unwrap();
    assert_eq!(derived["local"]["review-main"]["model"], "gpt-6.1-sol");
    assert_eq!(derived["local"]["review-quick"]["model"], "fast-m");
    // security-reviewer beats architecture-reviewer when adversarial-verifier is absent.
    assert_eq!(derived["local"]["review-verify"]["model"], "opus");
    // adversarial-verifier wins verify priority in T3.
    assert_eq!(derived["t3"]["review-main"][0]["model"], "gpt-6.2");
    assert!(derived["t3"].get("review-quick").is_none());
    assert_eq!(derived["t3"]["review-verify"][0]["model"], "gpt-6.2-verify");
    assert!(!dir.path().join(FILE).exists());
}

#[test]
fn review_slots_file_wins_over_legacy_and_corrupt_file_errors() {
    let dir = tempdir().unwrap();
    let legacy = json!({
        "version": 1,
        "seats": {"correctness-reviewer": {"provider": "codex", "model": "old-model"}}
    });
    fs::write(dir.path().join("review.json"), legacy.to_string()).unwrap();
    let current = json!({
        "version": 1,
        "local": {"review-main": {"provider": "claude", "model": "new-model"}},
        "t3": {}
    });
    save(dir.path(), &current).unwrap();

    let resolved = resolve(dir.path()).unwrap();
    assert_eq!(resolved["local"]["review-main"]["model"], "new-model");

    // Corrupt review-slots.json must report an error instead of falling back to review.json.
    fs::write(dir.path().join(FILE), "{broken").unwrap();
    assert!(resolve(dir.path()).is_err());
}

#[test]
fn auto_migrate_writes_only_in_non_preview_and_preserves_legacy_files() {
    let dir = tempdir().unwrap();
    let legacy_review = r#"{"version":1,"seats":{"correctness-reviewer":{"provider":"codex","model":"gpt-6.1-sol"}}}"#;
    let legacy_t3 = r#"{"version":1,"enabled":true,"seats":[],"review":{"correctness-reviewer-easy":[{"instance":"codex","model":"mini","options":[]}]}}"#;
    fs::write(dir.path().join("review.json"), legacy_review).unwrap();
    fs::write(dir.path().join("t3-seats.json"), legacy_t3).unwrap();

    // Preview build must never write review-slots.json.
    assert!(!auto_migrate(dir.path(), true).unwrap());
    assert!(!dir.path().join(FILE).exists());

    // Non-preview migrates once and leaves legacy files untouched byte-for-byte.
    assert!(auto_migrate(dir.path(), false).unwrap());
    assert!(dir.path().join(FILE).exists());
    assert_eq!(
        fs::read_to_string(dir.path().join("review.json")).unwrap(),
        legacy_review
    );
    assert_eq!(
        fs::read_to_string(dir.path().join("t3-seats.json")).unwrap(),
        legacy_t3
    );

    // Calling again is a no-op.
    assert!(!auto_migrate(dir.path(), false).unwrap());
}

#[test]
fn auto_migrate_skips_when_nothing_to_migrate() {
    let dir = tempdir().unwrap();
    assert!(!auto_migrate(dir.path(), false).unwrap());
    assert!(!dir.path().join(FILE).exists());
}

#[test]
fn http_get_and_post_round_trip() {
    let dir = tempdir().unwrap();
    let hosts = Mutex::new(None);

    let get = request(dir.path(), &hosts, "GET", None, b"");
    assert_eq!(get.status, 200);
    let body: Value = serde_json::from_slice(&get.body).unwrap();
    assert_eq!(body["slots"].as_array().unwrap().len(), 3);
    assert_eq!(body["document"], empty());
    assert!(body["error"].is_null());

    let payload = json!({
        "version": 1,
        "local": {"review-main": {"provider": "codex", "model": "gpt-6.1-sol"}},
        "t3": {"review-main": [candidate("codex", "gpt-6.2")]}
    });
    let no_action = request(
        dir.path(),
        &hosts,
        "POST",
        None,
        payload.to_string().as_bytes(),
    );
    assert_eq!(no_action.status, 403);

    let saved = request(
        dir.path(),
        &hosts,
        "POST",
        Some("1"),
        payload.to_string().as_bytes(),
    );
    assert_eq!(saved.status, 200);
    assert!(has_t3_candidates_in_root(dir.path()));

    let invalid = request(
        dir.path(),
        &hosts,
        "POST",
        Some("1"),
        br#"{"version":1,"local":{"correctness-reviewer":{"provider":"codex","model":"m"}}}"#,
    );
    assert_eq!(invalid.status, 400);
}

#[test]
fn t3_activation_respects_sole_truth_and_derivable_legacy_roles() {
    let dir = tempdir().unwrap();
    let hosts = Mutex::new(None);

    // Unmapped legacy role alone does not yield derived T3 candidates or activate T3.
    let unmapped = json!({
        "version": 1,
        "enabled": true,
        "seats": [],
        "review": {"performance-reviewer": [candidate("codex", "gpt-6.2")]}
    });
    fs::write(dir.path().join("t3-seats.json"), unmapped.to_string()).unwrap();
    assert!(!has_derived_t3_candidates(&unmapped));
    assert!(!has_t3_candidates_for_t3_doc(dir.path(), &unmapped));
    assert!(!t3_active_in_root(dir.path()));
    assert!(!crate::t3_seats::is_active(&unmapped));

    // Mapped legacy role activates T3 when review-slots.json is absent.
    let mapped = json!({
        "version": 1,
        "enabled": true,
        "seats": [],
        "review": {"correctness-reviewer": [candidate("codex", "gpt-6.2")]}
    });
    fs::write(dir.path().join("t3-seats.json"), mapped.to_string()).unwrap();
    assert!(has_derived_t3_candidates(&mapped));
    assert!(has_t3_candidates_for_t3_doc(dir.path(), &mapped));
    assert!(t3_active_in_root(dir.path()));

    // Clearing T3 review slots via POST writes review-slots.json (sole truth), transitions
    // active true -> false even though legacy t3-seats.json.review stays intact, and returns files.
    let cleared = request(
        dir.path(),
        &hosts,
        "POST",
        Some("1"),
        br#"{"version":1,"local":{},"t3":{}}"#,
    );
    assert_eq!(cleared.status, 200);
    let body: Value = serde_json::from_slice(&cleared.body).unwrap();
    assert!(body.get("files").is_some());
    assert!(!t3_active_in_root(dir.path()));
    assert!(!has_t3_candidates_for_t3_doc(dir.path(), &mapped));
    assert!(
        crate::t3_seats::validate_for_save_with_review(
            &mapped,
            has_t3_candidates_for_t3_doc(dir.path(), &mapped),
        )
        .is_err()
    );
}

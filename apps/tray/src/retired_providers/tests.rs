use serde_json::json;

#[test]
fn files_naming_a_retired_cli_read_without_it() {
    let (claude, devin) = (
        json!({"provider": "claude", "model": "opus"}),
        json!({"provider": "devin", "model": "swe"}),
    );
    let mut members = json!({
        "clis": {"devin": {}, "codex": {}},
        "modes": {"task": {"devin": {}, "codex": {}}},
        "defaults": {"discussion": {"devin": "swe"}},
    });
    super::members(&mut members);
    assert_eq!(
        members,
        json!({"clis": {"codex": {}}, "modes": {"task": {"codex": {}}}, "defaults": {"discussion": {}}})
    );

    let mut review = json!({"seats": {
        "security-reviewer": {"provider": "devin", "model": "swe", "fallbacks": [claude]},
        "performance-reviewer": {"provider": "devin", "model": "swe", "fallbacks": [devin]},
    }});
    super::review(&mut review);
    assert_eq!(
        review,
        json!({"seats": {"security-reviewer": {"provider": "claude", "model": "opus", "fallbacks": []}}})
    );

    let mut orchestration = json!({
        "explorer": {"easy": devin},
        "image_generation": devin,
        "meeting": {"count": 3, "seats": [
            devin,
            {"provider": "devin", "fallbacks": [{"provider": "codex"}]},
            {"provider": "claude", "fallbacks": [devin, {"provider": "grok"}]},
        ]},
    });
    super::orchestration(&mut orchestration);
    assert_eq!(
        orchestration,
        json!({"explorer": {}, "meeting": {"count": 3, "seats": [
            null,
            {"provider": "codex", "fallbacks": []},
            {"provider": "claude", "fallbacks": [{"provider": "grok"}]},
        ]}})
    );

    let mut table = json!({"seats": [
        {"id": "a", "provider": "devin", "model": "swe", "fast": true, "fallbacks": [claude]},
        {"id": "b", "provider": "devin", "model": "swe"},
    ]});
    super::seats(&mut table);
    assert_eq!(
        table,
        json!({"seats": [{"id": "a", "provider": "claude", "model": "opus", "fallbacks": []}]})
    );

    let mut slots = json!({
        "version": 1,
        "local": {
            "review-main": {"provider": "devin", "model": "swe", "fallbacks": [claude]},
            "review-quick": {"provider": "devin", "model": "swe"}
        },
        "t3": {"review-main": [{"instance": "codex", "model": "gpt-6.2", "options": []}]}
    });
    super::review_slots(&mut slots);
    assert_eq!(
        slots,
        json!({
            "version": 1,
            "local": {"review-main": {"provider": "claude", "model": "opus", "fallbacks": []}},
            "t3": {"review-main": [{"instance": "codex", "model": "gpt-6.2", "options": []}]}
        })
    );
}

#[test]
fn a_promoted_candidate_takes_its_own_weight_into_the_primary_place() {
    let mut table = json!({"seats": [
        {"id": "a", "provider": "devin", "model": "swe", "weight": 3,
         "fallbacks": [{"provider": "claude", "model": "opus", "weight": 5}, {"provider": "codex", "model": "o3"}]},
        {"id": "b", "provider": "devin", "model": "swe", "weight": 4,
         "fallbacks": [{"provider": "codex", "model": "o3"}]},
    ]});
    super::seats(&mut table);
    assert_eq!(table["seats"][0]["weight"], 5);
    assert_eq!(
        table["seats"][0]["fallbacks"],
        json!([{"provider": "codex", "model": "o3"}])
    );
    assert!(table["seats"][1].get("weight").is_none());
}

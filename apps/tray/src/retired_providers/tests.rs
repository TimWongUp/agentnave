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

    let mut decision = json!({"seats": [
        {"id": "a", "provider": "devin", "model": "swe", "fallbacks": [claude]},
        {"id": "b", "provider": "devin", "model": "swe"},
    ]});
    super::decision_seats(&mut decision);
    assert_eq!(
        decision,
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

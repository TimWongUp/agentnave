use super::*;

#[test]
fn a_streaming_tail_replaces_the_preview_and_only_its_metadata() {
    let row = json!({
        "id": "a", "seat_id": "a", "status": "running", "output": "saved preview",
        "output_truncated": true, "output_chars": 10000, "output_locator": {},
        "instruction_truncated": true, "instruction_locator": {},
    });
    let saved = json!({"director": {"tasks": [row], "round": {"seats": [row]}}});
    let tails =
        json!({"seats": {"a": {"output": "seat tail"}}, "tasks": {"a": {"output": "task tail"}}});
    let patched = lay_tails(&saved, &tails, None);
    for (row, expected) in [
        (&patched["director"]["tasks"][0], "task tail"),
        (&patched["director"]["round"]["seats"][0], "seat tail"),
    ] {
        assert_eq!(row["output"], expected);
        for field in ["output_truncated", "output_chars", "output_locator"] {
            assert!(row.get(field).is_none());
        }
        assert_eq!(row["instruction_truncated"], true);
        assert_eq!(row["instruction_locator"], json!({}));
    }
}

#[test]
fn office_projects_every_authoritative_locator_on_its_message_text() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let date = "2026-10-15T02:00:00Z";
    let mut task = task_snapshot("task", "succeeded", date);
    let target = &mut task["director"]["tasks"][0];
    let prompt_loc = json!({"kind": "task", "task_id": "t-task", "field": "prompt"});
    let task_loc = json!({"kind": "task", "task_id": "t-task", "field": "output"});
    target["prompt"] = json!("prompt preview");
    target["prompt_truncated"] = json!(true);
    target["prompt_chars"] = json!(7000);
    target["prompt_locator"] = prompt_loc.clone();
    target["output"] = json!("output preview");
    target["output_truncated"] = json!(true);
    target["output_chars"] = json!(7000);
    target["output_locator"] = task_loc.clone();
    save(root, &task);

    let mut show = office_show("meeting", date, date);
    let director = &mut show["director"];
    let answer = |seat| json!({"kind": "seat", "round": 1, "seat_id": seat, "field": "output"});
    let instruct =
        |seat| json!({"kind": "seat", "round": 1, "seat_id": seat, "field": "instruction"});
    let entry_loc = json!({"kind": "entry", "position": 0});
    director["seats"] =
        json!([{"id": "a", "provider": "claude"}, {"id": "b", "provider": "codex"}]);
    director["messages"] = json!([{"speaker": "@host", "kind": "host", "text": "public preview",
        "truncated": true, "full_chars": 7000, "body_locator": entry_loc}]);
    director["private_messages"] = json!([{"seat_id": "a", "text": "private preview", "round": 1,
        "truncated": true, "full_chars": 7000, "body_locator": answer("a")}]);
    director["instructions"] = json!([{"seat_id": "a", "text": "instruction preview", "round": 1,
        "truncated": true, "full_chars": 7000, "body_locator": instruct("a")}]);
    director["round"] = json!({"number": 1, "status": "review", "seats": [
        {"seat_id": "b", "status": "succeeded", "review": "pending",
         "output": "pending preview", "output_truncated": true, "output_chars": 7000, "output_locator": answer("b"),
         "instruction": "round instruction preview", "instruction_truncated": true,
         "instruction_chars": 7000, "instruction_locator": instruct("b")}
    ]});
    save(root, &show);
    let reader = Reader::new(root.to_path_buf());
    let workspace = state(&reader, &format!("/app/chats/{MANAGER}"));
    let messages = workspace["messages"].as_array().unwrap();
    for (preview, locator) in [
        ("prompt preview", prompt_loc),
        ("output preview", task_loc),
        ("public preview", entry_loc),
        ("private preview", answer("a")),
        ("instruction preview", instruct("a")),
        ("pending preview", answer("b")),
        ("round instruction preview", instruct("b")),
    ] {
        let row = messages
            .iter()
            .find(|m| m["text"] == preview)
            .unwrap_or_else(|| panic!("{preview}"));
        assert_eq!(row["truncated"], true, "{preview}");
        assert_eq!(row["full_chars"], 7000, "{preview}");
        assert_eq!(row["body_locator"], locator, "{preview}");
    }
}

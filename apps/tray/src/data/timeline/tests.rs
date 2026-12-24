use super::*;
use std::io::Write;

const GOLDEN: &[u8] =
    include_bytes!("../../../../../tests/fixtures/app-files/timeline/valid-v1.jsonl");

fn save(root: &Path, host: &str, status: &str) {
    let task = json!({"id":"c123-t0", "status":"succeeded", "output":"done", "prompt":"check",
        "steers":[{"steer_id":"s", "message":"also", "sent_at":"2026-01-01T00:00:00Z", "delivery_status":status}],
        "prompts":[{"kind":"permission", "tool_input":"PRIVATE", "status":"pending"},
                    {"kind":"question", "questions":[{"question":"which?", "tool_input":"PRIVATE"}],
                    "answer":{"actor":"boss", "answers":{"which?":"first", "raw":{"token":"PRIVATE"}}}}]});
    crate::db::put(
        root,
        "c123",
        &json!({"tasks":[task]}),
        &json!({"version":1,
        "summary":{"id":"c123","mode":"task", "host":host},"director":{"tasks":[task]}}),
    );
}

fn fetch(reader: &Reader, cursor: Option<&str>) -> Value {
    let suffix = cursor.map(|s| format!("/after/{s}")).unwrap_or_default();
    let response = reader.respond(&format!("/app/conversations/c123/timeline/c123-t0{suffix}"));
    assert_eq!(response.status, 200);
    assert_eq!(response.cache_control, "no-store");
    serde_json::from_slice(&response.body).unwrap()
}

#[test]
fn python_v1_and_complete_line_cursors() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let dir = root.join("timelines/c123");
    fs::create_dir_all(&dir).unwrap();
    let path = dir.join("t456.jsonl");
    let golden = String::from_utf8_lossy(GOLDEN).replace("\r\n", "\n");
    let (head, last) = golden.split_at(golden.len() - 1);
    fs::write(&path, head).unwrap();
    let first = page(root, "c123", "t456", None).unwrap();
    assert_eq!(first["events"].as_array().unwrap().len(), 9);
    assert_eq!(first["damaged"], false);
    assert_eq!(first["events"][2]["item_id"], first["events"][5]["item_id"]);
    assert_eq!(first["events"][3]["item_id"], first["events"][4]["item_id"]);
    assert_eq!(first["events"][7]["data"]["text"], "你好，世界");
    assert_eq!(first["events"][8]["data"]["reason"], "truncated");
    assert_eq!(first["incomplete"], true);
    let c = Cursor::parse(first["cursor"].as_str().unwrap()).unwrap();
    assert_eq!(c.offset as usize, head.rfind('\n').unwrap() + 1);
    File::options()
        .append(true)
        .open(&path)
        .unwrap()
        .write_all(last.as_bytes())
        .unwrap();
    let next = page(root, "c123", "t456", Some(&c)).unwrap();
    assert_eq!(next["reset"], false);
    assert_eq!(next["events"][0]["seq"], 10);
    let replacement = dir.join("replacement");
    fs::write(&replacement, golden.replace("你好", "您好")).unwrap();
    fs::remove_file(&path).unwrap();
    fs::rename(&replacement, &path).unwrap();
    assert_eq!(page(root, "c123", "t456", Some(&c)).unwrap()["reset"], true);
    fs::write(&path, b"{}\n").unwrap();
    let short = page(root, "c123", "t456", Some(&c)).unwrap();
    assert_eq!(short["reset"], true);
    assert_eq!(short["incomplete"], true);
}

#[test]
fn rejects_bad_rows_and_bounds_each_page() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let dir = root.join("timelines/c123");
    fs::create_dir_all(&dir).unwrap();
    let path = dir.join("t456.jsonl");
    let sample = String::from_utf8_lossy(GOLDEN);
    let line = sample.lines().next().unwrap().to_owned() + "\n";
    let invalid =
        line.replace("\"v\": 1", "\"v\": 2") + &line.replace("t456", "elsewhere") + "broken\n";
    fs::write(&path, invalid + &line.repeat(201)).unwrap();
    let first = page(root, "c123", "t456", None).unwrap();
    assert_eq!(first["events"].as_array().unwrap().len(), 197);
    assert_eq!(first["damaged"], true);
    assert_eq!(first["has_more"], true);
    assert_eq!(first["incomplete"], true);
    let long = line.replace("codex", &"x".repeat(12000));
    fs::write(path, long.repeat(30)).unwrap();
    let response = page(root, "c123", "t456", None).unwrap();
    let cursor = Cursor::parse(response["cursor"].as_str().unwrap()).unwrap();
    assert!(cursor.offset <= PAGE as u64 && cursor.offset > 0);
    assert_eq!(response["has_more"], true);
    assert_eq!(response["incomplete"], false);
}

#[test]
fn a_settled_lead_can_still_be_waiting_before_the_first_flush() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    let reader = Reader::new(root.to_owned());
    let task =
        json!({"id":"c123-t0","swarm_role":"sub_boss","invocation_id":"run","status":"succeeded"});
    crate::db::put(
        root,
        "c123",
        &json!({"tasks":[task]}),
        &json!({"version":1, "summary":{"id":"c123","mode":"task","host":"pi"},"director":{"tasks":[task]}}),
    );
    fs::create_dir_all(root.join("locks")).unwrap();
    let file = File::create(crate::db::lock_path(root, "c123")).unwrap();
    file.try_lock().unwrap();
    assert_eq!(
        fetch(&reader, None)["snapshot"]["waiting_for_children"],
        true
    );
    drop(file);
    assert_eq!(
        fetch(&reader, None)["snapshot"]["waiting_for_children"],
        false
    );
}

#[test]
fn task_membership_hidden_sessions_and_late_ack() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let reader = Reader::new(root.to_owned());
    save(root, "pi", "unknown");
    let old = fetch(&reader, None);
    assert_eq!(old["snapshot"]["final"]["output"], "done");
    assert!(!old.to_string().contains("PRIVATE"));
    assert_eq!(
        old["snapshot"]["prompts"][1]["answer"]["answers"],
        json!({"which?":"first"})
    );
    assert_eq!(old["snapshot"]["steers"][0]["delivery_status"], "unknown");
    let dir = root.join("timelines/c123");
    fs::create_dir_all(&dir).unwrap();
    fs::write(
        dir.join("c123-t0.jsonl"),
        String::from_utf8_lossy(GOLDEN).replace("t456", "c123-t0"),
    )
    .unwrap();
    let first = fetch(&reader, None);
    assert_eq!(first["events"].as_array().unwrap().len(), 10);
    let reopened = Reader::new(root.to_owned());
    assert_eq!(fetch(&reopened, None), first);
    save(root, "pi", "accepted");
    let next = fetch(&reader, first["cursor"].as_str());
    assert_eq!(next["events"], json!([]));
    assert_eq!(next["snapshot"]["steers"][0]["delivery_status"], "accepted");
    for path in [
        "../timeline/c123-t0",
        "c123/timeline/..",
        "c123/timeline/%2F",
        "c123/timeline/CON",
        "c123/timeline/c123-t0/after/1",
    ] {
        assert_eq!(
            reader.respond(&format!("/app/conversations/{path}")).status,
            400
        );
    }
    assert_eq!(
        reader
            .respond("/app/conversations/c123/timeline/t456")
            .status,
        404
    );
    save(root, "bot-room", "unknown");
    assert_eq!(
        reader
            .respond("/app/conversations/c123/timeline/c123-t0")
            .status,
        404
    );
    let key = snapshot::dream_manager_session(Some("pi"));
    crate::db::put(
        root,
        "c123",
        &json!({"tasks":[{}]}),
        &json!({"version":1,"summary":{"id":"c123","mode":"task","host":"pi","manager_session":key},"director":{"tasks":[{"id":"c123-t0","role":"dream"}]}}),
    );
    assert_eq!(
        reader
            .respond("/app/conversations/c123/timeline/c123-t0")
            .status,
        404
    );
    for path in ["/chat/chat-timeline.js", "/chat/chat-timeline.css"] {
        assert_eq!(reader.respond(path).status, 200);
    }
}

#[test]
fn a_task_without_a_record_is_told_from_a_damaged_one() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    let reader = Reader::new(root.to_owned());
    let manager = "s-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    let saved = |output: &str| {
        let task = json!({"id":"c123-t0", "provider":"codex", "status":"succeeded", "prompt":"check", "output":output});
        crate::db::put(
            root,
            "c123",
            &json!({"tasks":[task]}),
            &json!({"version":1, "summary":{"id":"c123","mode":"task","host":"pi","manager_session":manager},
                "director":{"tasks":[task]}}),
        );
    };
    let offered = || {
        let response = reader.respond(&format!("/app/chats/{manager}"));
        let chat: Value = serde_json::from_slice(&response.body).unwrap();
        let mut prompts = chat["messages"].as_array().unwrap().iter();
        prompts.find(|m| m["kind"] == "prompt").unwrap()["has_timeline"].clone()
    };
    saved("one");
    assert_eq!(offered(), false);
    let none = fetch(&reader, None);
    assert_eq!(none["missing"], true);
    assert_eq!(none["incomplete"], false);
    assert_eq!(none["events"], json!([]));
    assert_eq!(
        none["snapshot"]["final"]["output"], "one",
        "its result is there"
    );

    let dir = root.join("timelines/c123");
    fs::create_dir_all(&dir).unwrap();
    let path = dir.join("c123-t0.jsonl");
    fs::write(
        &path,
        String::from_utf8_lossy(GOLDEN).replace("t456", "c123-t0"),
    )
    .unwrap();
    saved("two");
    assert_eq!(offered(), true);
    assert!(fetch(&reader, None).get("missing").is_none());

    // Something is there and cannot be read: that is said, not passed over as never recorded.
    fs::remove_file(&path).unwrap();
    fs::create_dir(&path).unwrap();
    let broken = fetch(&reader, None);
    assert_eq!(
        (&broken["missing"], &broken["incomplete"]),
        (&json!(false), &json!(true))
    );
    saved("three");
    assert_eq!(offered(), false);
    for (cid, tid) in [
        ("..", "c123-t0"),
        ("c123", ".."),
        ("c123", "a/b"),
        ("CON", "c123-t0"),
    ] {
        assert!(!recorded(root, cid, tid));
    }
}

#[cfg(unix)]
#[test]
fn neither_linked_parent_nor_linked_leaf_is_read() {
    use std::os::unix::fs::symlink;
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path();
    fs::create_dir_all(root.join("other/c123")).unwrap();
    fs::write(root.join("other/c123/t456.jsonl"), GOLDEN).unwrap();
    symlink(root.join("other"), root.join("timelines")).unwrap();
    assert!(page(root, "c123", "t456", None).is_err());
    assert!(!recorded(root, "c123", "t456"));
    fs::remove_file(root.join("timelines")).unwrap();
    fs::create_dir(root.join("timelines")).unwrap();
    symlink(root.join("other/c123"), root.join("timelines/c123")).unwrap();
    assert!(!recorded(root, "c123", "t456"));
    assert!(page(root, "c123", "t456", None).is_err());
    fs::remove_file(root.join("timelines/c123")).unwrap();
    fs::create_dir(root.join("timelines/c123")).unwrap();
    symlink(
        root.join("other/c123/t456.jsonl"),
        root.join("timelines/c123/t456.jsonl"),
    )
    .unwrap();
    assert!(!recorded(root, "c123", "t456"));
    assert!(page(root, "c123", "t456", None).is_err());
}

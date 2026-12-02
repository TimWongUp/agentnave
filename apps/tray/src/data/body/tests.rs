use super::*;
use crate::data::Reader;

fn put(root: &Path) {
    crate::db::put(
        root,
        "office",
        &json!({"kind": "show", "rounds": [{"seats": [
            {"seat_id": "a", "output": "审核中的长答复", "instruction": "一段私下指示"},
            {"seat_id": "b", "instruction": "另一个席位"}
        ]}]}),
        &json!({"version": 1, "summary": {"id": "office", "title": "saved", "mode": "show"}}),
    );
    crate::db::put(
        root,
        "tasks",
        &json!({"tasks": [{"status": "succeeded", "prompt": "original prompt", "output": "α\r\n末尾🪶"}]}),
        &json!({"version": 1, "summary": {"id": "tasks", "title": "saved", "mode": "task"}}),
    );
    let conn = crate::db::write(root).unwrap().unwrap();
    conn.execute(
        "UPDATE rounds SET number = 2 WHERE conversation_id = 'office'",
        [],
    )
    .unwrap();
    conn.execute(
        "INSERT INTO entries VALUES ('office', 0, ?1)",
        [json!({"text": "committed answer"}).to_string()],
    )
    .unwrap();
}

#[test]
fn authoritative_route_reads_only_the_named_conversation_and_field() {
    let temp = tempfile::tempdir().unwrap();
    put(temp.path());
    let reader = Reader::new(temp.path().to_owned());
    for (path, expected) in [
        ("tasks/body/task/tasks-t0/output", "α\r\n末尾🪶"),
        ("tasks/body/task/tasks-t0/prompt", "original prompt"),
        ("office/body/entry/0", "committed answer"),
        ("office/body/seat/2/%61/output", "审核中的长答复"),
        ("office/body/seat/2/a/instruction", "一段私下指示"),
    ] {
        let res = reader.respond(&format!("/app/conversations/{path}"));
        assert_eq!(res.status, 200, "{path}");
        assert_eq!(res.cache_control, "no-store");
        assert_eq!(
            serde_json::from_slice::<Value>(&res.body).unwrap(),
            json!({"text": expected})
        );
    }
    for path in [
        "office/body/task/tasks-t0/output",
        "tasks/body/entry/0",
        "tasks/body/seat/2/a/output",
        "office/body/entry/1",
        "office/body/seat/2/b/output",
        "unknown/body/entry/0",
    ] {
        assert_eq!(
            reader.respond(&format!("/app/conversations/{path}")).status,
            404,
            "{path}"
        );
    }
    for path in [
        "%2E%2E/body/entry/0",
        "office/body/entry/-1",
        "office/body/entry/999999999999999999999",
        "office/body/seat/2/a/review",
        "office/body/seat/2/%2F/output",
        "tasks/body/task/tasks-t0/session_id",
    ] {
        assert_eq!(
            reader.respond(&format!("/app/conversations/{path}")).status,
            400,
            "{path}"
        );
    }
}

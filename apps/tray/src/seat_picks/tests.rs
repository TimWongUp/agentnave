use super::*;

fn candidate(provider: &str, status: &str) -> Value {
    json!({
        "provider": provider, "instance": null, "model": format!("{provider}-m"), "effort": "high",
        "account": null, "status": status,
        "reason": if status == "skipped" { json!("额度用尽（每周）") } else { Value::Null },
        "resets_at": if status == "skipped" { json!(1_797_030_060_000_u64) } else { Value::Null },
        "by": if status == "skipped" { json!("quota") } else { Value::Null },
    })
}

fn pick(id: &str, at: u64, outcome: &str, picked: Option<&str>, seats: Value) -> String {
    json!({
        "version": 1, "id": id, "at": at, "host": "claude", "mode": "agn", "access": "write",
        "task": format!("task {id}"), "decider": {"source": "gemini", "model": "gemini-x"},
        "outcome": outcome,
        "error": if outcome == "failed" { json!({"code": "timeout", "message": "decision timed out"}) } else { Value::Null },
        "picked": picked, "seats": seats,
    })
    .to_string()
}

fn seat(id: &str, candidates: Vec<Value>) -> Value {
    json!({"id": id, "name": "通用执行", "kind": "worker", "probability": 0.6, "candidates": candidates})
}

fn write(root: &Path, name: &str, lines: &[String]) {
    fs::create_dir_all(root.join(DIR)).unwrap();
    let mut body = lines.join("\n");
    body.push('\n');
    fs::write(root.join(DIR).join(name), body).unwrap();
}

fn ids(value: &Value) -> Vec<&str> {
    value["records"]
        .as_array()
        .unwrap()
        .iter()
        .map(|record| record["id"].as_str().unwrap())
        .collect()
}

#[test]
fn only_day_files_are_read() {
    assert!(day_file("2026-12-10.jsonl"));
    for bad in [
        "2026-12-10.json",
        "2026-12-1.jsonl",
        "2026_12_10.jsonl",
        "../2026-12-10.jsonl",
        "x2026-12-10.jsonl",
        "2026-12-10.jsonl.tmp",
        ".jsonl",
    ] {
        assert!(!day_file(bad), "{bad}");
    }
}

#[test]
fn records_come_newest_first_across_days_and_damaged_lines_are_skipped() {
    let root = tempfile::tempdir().unwrap();
    let plain = || json!([seat("a", vec![candidate("claude", "first")])]);
    write(
        root.path(),
        "2026-12-09.jsonl",
        &[
            pick("p1", 100, "picked", Some("a"), plain()),
            pick("p2", 200, "picked", Some("a"), plain()),
        ],
    );
    write(
        root.path(),
        "2026-12-10.jsonl",
        &[
            pick("p3", 300, "picked", Some("a"), plain()),
            "{not json".into(),
            // A newer format, an unknown outcome and a candidate with an unknown status.
            pick("v2", 310, "picked", Some("a"), plain()).replace("\"version\":1", "\"version\":2"),
            pick("bad-outcome", 320, "weird", None, plain()),
            pick(
                "bad-status",
                330,
                "picked",
                Some("a"),
                json!([seat("a", vec![candidate("claude", "maybe")])]),
            ),
            pick("p4", 400, "picked", Some("a"), plain()),
        ],
    );
    // Not a day file, and a line still being written: neither is read.
    write(
        root.path(),
        "notes.jsonl",
        &[pick("foreign", 999, "picked", Some("a"), plain())],
    );
    let path = root.path().join(DIR).join("2026-12-10.jsonl");
    let mut body = fs::read_to_string(&path).unwrap();
    body.push_str(&pick("partial", 500, "picked", Some("a"), plain())[..40]);
    fs::write(&path, body).unwrap();

    let value = list(root.path());
    assert_eq!(ids(&value), ["p4", "p3", "p2", "p1"]);
    assert_eq!(value["skipped"], 4);
    assert_eq!(value["truncated"], false);
    assert_eq!(value["counts"]["picks"], 4);
    let first = &value["records"][0];
    assert_eq!(first["task"], "task p4");
    assert_eq!(first["decider"]["model"], "gemini-x");
    assert_eq!(first["seats"][0]["candidates"][0]["status"], "first");
}

#[test]
fn counters_cover_every_record_and_reroutes_require_skipped_before_first() {
    let root = tempfile::tempdir().unwrap();
    let lines = vec![
        // The picked seat's own first choice was blocked: rerouted.
        pick(
            "skipped-first",
            1,
            "picked",
            Some("a"),
            json!([seat(
                "a",
                vec![candidate("codex", "skipped"), candidate("claude", "first")]
            )]),
        ),
        // A backup before first was skipped: still ordered before first, so rerouted.
        pick(
            "skipped-mid",
            2,
            "picked",
            Some("a"),
            json!([seat(
                "a",
                vec![
                    candidate("grok", "backup"),
                    candidate("codex", "skipped"),
                    candidate("claude", "first")
                ]
            )]),
        ),
        // A skipped candidate after first (e.g. an unused backup): first choice was used, not rerouted.
        pick(
            "skipped-last",
            3,
            "picked",
            Some("a"),
            json!([seat(
                "a",
                vec![candidate("claude", "first"), candidate("codex", "skipped")]
            )]),
        ),
        // Only another seat had a blocked candidate: not rerouted.
        pick(
            "other-seat",
            4,
            "picked",
            Some("a"),
            json!([
                seat("a", vec![candidate("claude", "first")]),
                seat("b", vec![candidate("codex", "skipped")]),
            ]),
        ),
        // Nothing was picked: neither rerouted nor failed.
        pick(
            "unavailable",
            5,
            "unavailable",
            None,
            json!([seat("a", vec![candidate("codex", "skipped")])]),
        ),
        pick("failed", 6, "failed", None, json!([])),
    ];
    write(root.path(), "2026-12-10.jsonl", &lines);
    let value = list(root.path());
    assert_eq!(
        value["counts"],
        json!({"picks": 6, "rerouted": 2, "failed": 1})
    );
    let by_id = |id: &str| {
        value["records"]
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["id"] == id)
            .unwrap()
            .clone()
    };
    assert_eq!(by_id("skipped-first")["rerouted"], true);
    assert_eq!(by_id("skipped-mid")["rerouted"], true);
    assert_eq!(by_id("skipped-last")["rerouted"], false);
    assert_eq!(by_id("other-seat")["rerouted"], false);
    assert_eq!(by_id("unavailable")["rerouted"], false);
    let failed = &value["records"][0];
    assert_eq!(failed["outcome"], "failed");
    assert_eq!(
        failed["error"],
        json!({"code": "timeout", "message": "decision timed out"})
    );
}

#[test]
fn the_list_is_bounded_but_the_counters_are_not() {
    let root = tempfile::tempdir().unwrap();
    let lines: Vec<String> = (0..MAX_LISTED as u64 + 20)
        .map(|n| pick(&format!("p{n}"), n, "picked", Some("a"), json!([])))
        .collect();
    write(root.path(), "2026-12-10.jsonl", &lines);
    let value = list(root.path());
    assert_eq!(value["records"].as_array().unwrap().len(), MAX_LISTED);
    assert_eq!(value["counts"]["picks"], MAX_LISTED as u64 + 20);
    assert_eq!(ids(&value)[0], format!("p{}", MAX_LISTED + 19));
}

#[test]
fn a_record_without_a_decider_keeps_null_probabilities() {
    let root = tempfile::tempdir().unwrap();
    let line = json!({
        "version": 1, "id": "solo", "at": 7, "host": null, "mode": "t3", "access": "read",
        "task": "x", "decider": null, "outcome": "picked", "error": null, "picked": "a",
        "seats": [{"id": "a", "name": "通用执行", "probability": null, "candidates": [candidate("claude", "first")]}],
        "prompt": "never shown",
    })
    .to_string();
    write(root.path(), "2026-12-10.jsonl", &[line]);
    let value = list(root.path());
    let record = &value["records"][0];
    assert_eq!(record["decider"], Value::Null);
    assert_eq!(record["seats"][0]["probability"], Value::Null);
    assert_eq!(record["host"], Value::Null);
    // Fields outside the contract are not passed on.
    assert!(record.get("prompt").is_none());
}

#[test]
fn nothing_outside_the_folder_is_read() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(
        list(root.path()),
        json!({"records": [], "counts": {"picks": 0, "rerouted": 0, "failed": 0}, "skipped": 0, "truncated": false})
    );
    #[cfg(unix)]
    {
        let elsewhere = tempfile::tempdir().unwrap();
        write(
            elsewhere.path(),
            "2026-12-10.jsonl",
            &[pick("outside", 1, "picked", Some("a"), json!([]))],
        );
        // A linked folder is not read.
        std::os::unix::fs::symlink(elsewhere.path().join(DIR), root.path().join(DIR)).unwrap();
        assert_eq!(list(root.path())["counts"]["picks"], 0);
        fs::remove_file(root.path().join(DIR)).unwrap();
        // Nor is a linked day file inside the real folder.
        fs::create_dir_all(root.path().join(DIR)).unwrap();
        std::os::unix::fs::symlink(
            elsewhere.path().join(DIR).join("2026-12-10.jsonl"),
            root.path().join(DIR).join("2026-12-11.jsonl"),
        )
        .unwrap();
        assert_eq!(list(root.path())["counts"]["picks"], 0);
    }
}

#[test]
fn only_get_on_the_exact_path_is_served() {
    let root = tempfile::tempdir().unwrap();
    let reader = Reader::new(root.path().to_path_buf());
    assert_eq!(request(&reader, "POST", "/app/seat-picks").status, 405);
    assert_eq!(request(&reader, "GET", "/app/seat-picks/x").status, 404);
    assert_eq!(request(&reader, "GET", "/app/seat-picks").status, 200);
}

#[test]
fn a_day_file_over_the_cap_keeps_its_newest_lines() {
    let root = tempfile::tempdir().unwrap();
    let lines: Vec<String> = (0..50)
        .map(|n| pick(&format!("p{n}"), n, "picked", Some("a"), json!([])))
        .collect();
    write(root.path(), "2026-12-10.jsonl", &lines);
    let path = root.path().join(DIR).join("2026-12-10.jsonl");
    let length = fs::metadata(&path).unwrap().len();
    let mut file = open_plain(&path).unwrap();
    // Room for a little over three lines: the cut line before them is dropped.
    let limit = (lines[49].len() as u64 + 1) * 3 + 10;
    let (bytes, _) = newest_bytes(&mut file, length, limit).unwrap();
    let mut totals = Totals::default();
    let kept: Vec<String> = parse_lines(&bytes, &mut totals)
        .iter()
        .map(|record| record["id"].as_str().unwrap().to_owned())
        .collect();
    assert_eq!(kept, ["p47", "p48", "p49"]);
    assert_eq!(totals.skipped, 0);
}

#[test]
fn a_pick_naming_no_seat_is_a_damaged_line() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        "2026-12-10.jsonl",
        &[
            pick("bad", 3, "picked", None, json!([])),
            pick("blank", 2, "picked", Some(""), json!([])),
            pick("good", 1, "picked", Some("a"), json!([])),
        ],
    );
    let value = list(root.path());
    assert_eq!(ids(&value), ["good"]);
    assert_eq!(value["skipped"], 2);
}

#[test]
fn a_window_starting_on_a_line_keeps_it() {
    let root = tempfile::tempdir().unwrap();
    let lines: Vec<String> = (0..10)
        .map(|n| pick(&format!("p{n}"), n, "picked", Some("a"), json!([])))
        .collect();
    write(root.path(), "2026-12-10.jsonl", &lines);
    let path = root.path().join(DIR).join("2026-12-10.jsonl");
    let length = fs::metadata(&path).unwrap().len();
    let mut file = open_plain(&path).unwrap();
    let limit = (lines[8].len() + lines[9].len() + 2) as u64;
    let (bytes, read) = newest_bytes(&mut file, length, limit).unwrap();
    let mut totals = Totals::default();
    assert_eq!(parse_lines(&bytes, &mut totals).len(), 2);
    assert_eq!(read, limit + 1);
}

#[test]
fn bytes_dropped_from_a_cut_line_still_spend_the_budget() {
    let root = tempfile::tempdir().unwrap();
    // Newer days hold one line too long for a read, so every read is cut and keeps nothing;
    // together they spend the whole budget, and the oldest day is not read at all.
    let long = "x".repeat((MAX_FILE_BYTES as usize) + 10);
    let days = MAX_TOTAL_BYTES / MAX_FILE_BYTES;
    for day in 1..=days {
        write(
            root.path(),
            &format!("2026-12-0{day}.jsonl"),
            std::slice::from_ref(&long),
        );
    }
    write(
        root.path(),
        "2026-11-30.jsonl",
        &[pick("old", 1, "picked", Some("a"), json!([]))],
    );
    let value = list(root.path());
    assert_eq!(value["truncated"], true);
    assert!(ids(&value).is_empty());
}

#[test]
fn a_result_line_replaces_its_running_line_and_running_picks_are_not_counted() {
    let root = tempfile::tempdir().unwrap();
    let seats = json!([seat("a", vec![candidate("claude", "backup")])]);
    let done = json!([seat("a", vec![candidate("claude", "first")])]);
    write(
        root.path(),
        "2026-12-09.jsonl",
        &[pick("late", 10, "running", None, seats.clone())],
    );
    write(
        root.path(),
        "2026-12-10.jsonl",
        &[
            pick("late", 20, "picked", Some("a"), done.clone()),
            pick("open", 30, "running", None, seats),
        ],
    );
    let listed = list(root.path());
    // A result written the next day still ends the running line of the day before.
    assert_eq!(ids(&listed), ["open", "late"]);
    assert_eq!(listed["records"][0]["outcome"], "running");
    assert_eq!(listed["records"][1]["outcome"], "picked");
    assert_eq!(listed["counts"]["picks"], 1);
    assert_eq!(listed["skipped"], 0);
    assert_eq!(listed["records"][1]["seats"][0]["kind"], "worker");
}

#[test]
fn a_t3_specialist_pick_keeps_who_and_where_and_says_nothing_of_a_start() {
    let root = tempfile::tempdir().unwrap();
    // As t3_recommend writes it: the T3 seats with nothing first, the specialist row first.
    let mut line: Value = serde_json::from_str(&pick(
        "spec",
        10,
        "picked",
        Some("bot:video@agn-writer"),
        json!([
            seat("t3-worker", vec![candidate("codex", "backup")]),
            {"id": "bot:video@agn-writer", "name": "video (视频制作师)", "kind": "specialist",
             "probability": 0.8, "candidates": [candidate("claude", "first")]},
        ]),
    ))
    .unwrap();
    line["mode"] = json!("t3");
    write(root.path(), "2026-12-10.jsonl", &[line.to_string()]);
    let listed = list(root.path());
    let record = &listed["records"][0];
    assert_eq!(record["mode"], "t3");
    assert_eq!(record["outcome"], "picked");
    assert_eq!(record["picked"], "bot:video@agn-writer");
    let specialist = &record["seats"][1];
    assert_eq!(specialist["kind"], "specialist");
    assert_eq!(specialist["name"], "video (视频制作师)");
    assert_eq!(specialist["candidates"][0]["provider"], "claude");
    assert_eq!(specialist["candidates"][0]["model"], "claude-m");
    // A pick record carries no execution state: starts and results are the office's.
    let keys: Vec<_> = record.as_object().unwrap().keys().cloned().collect();
    for key in ["status", "invocation_id", "started", "result"] {
        assert!(!keys.iter().any(|k| k == key), "{key}");
    }
}

#[test]
fn an_unchanged_folder_answers_from_the_last_read_and_an_append_is_seen() {
    let root = tempfile::tempdir().unwrap();
    let seats = json!([seat("a", vec![candidate("claude", "backup")])]);
    write(
        root.path(),
        "2026-12-10.jsonl",
        &[pick("one", 1, "running", None, seats.clone())],
    );
    assert_eq!(ids(&cached(root.path())), ["one"]);
    let path = root.path().join(DIR).join("2026-12-10.jsonl");
    let mut file = fs::OpenOptions::new().append(true).open(&path).unwrap();
    std::io::Write::write_all(
        &mut file,
        format!("{}\n", pick("two", 2, "running", None, seats)).as_bytes(),
    )
    .unwrap();
    assert_eq!(ids(&cached(root.path())), ["two", "one"]);
    assert_eq!(signature(root.path()).len(), 1);
}

#[test]
fn the_decision_strip_shows_while_the_decision_model_picks_the_seats() {
    let root = tempfile::tempdir().unwrap();
    let table = |picker: &str| {
        fs::write(
            root.path().join("seats.json"),
            json!({"version": 1, "picker": picker, "seats": []}).to_string(),
        )
        .unwrap();
    };
    // A new user: the boss picks.
    assert!(!decision_mode(root.path()));
    // The older decision mode no longer turns it on.
    fs::write(
        root.path().join("orchestration.json"),
        json!({"version": 1, "preset": "decision", "apps": {"claude": "decision"}}).to_string(),
    )
    .unwrap();
    assert!(!decision_mode(root.path()));
    table("decision");
    assert!(decision_mode(root.path()));
    table("boss");
    assert!(!decision_mode(root.path()));
    // A damaged table reads as the boss picking.
    fs::write(root.path().join("seats.json"), "{broken").unwrap();
    assert!(!decision_mode(root.path()));
}

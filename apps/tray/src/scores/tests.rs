use super::*;
use std::io::Write;

const ID: &str = "score-0123456789ab";

fn status(id: &str, created: &str, state: &str) -> String {
    json!({
        "version": 1, "score_id": id, "pid": 4242, "status": state, "total": 3, "completed": 2,
        "source": {"provider": "gemini", "model": "gemini-x"},
        "counts": {"keep": 1, "drop": 1, "review": 0}, "errors": 0,
        "results_path": "/secret/place.jsonl", "created_at": created, "updated_at": created,
        "rank_by": "quality",
    })
    .to_string()
}

fn line(id: &str, verdict: &str, text: &str) -> String {
    json!({
        "id": id, "object": {"kind": "text", "text": text}, "source": {"provider": "gemini", "model": "m"},
        "status": "scored", "answers": {"quality": {"type": "score", "score": 3.5}},
        "verdict": verdict, "reasons": ["quality: score 3.50 < 4"], "score": 3.5,
    })
    .to_string()
}

fn write(dir: &Path, name: &str, body: &str) {
    fs::create_dir_all(dir.join(DIR)).unwrap();
    fs::write(dir.join(DIR).join(name), body).unwrap();
}

#[test]
fn only_strict_score_ids_are_read() {
    assert!(valid_id(ID));
    for bad in [
        "score-0123456789AB",
        "score-0123456789a",
        "score-0123456789abc",
        "score-../../etc",
        "task-0123456789ab",
        "",
    ] {
        assert!(!valid_id(bad), "{bad}");
    }
}

#[test]
fn the_list_shows_newest_first_and_skips_damaged_or_foreign_files() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        "score-aaaaaaaaaaaa.json",
        &status("score-aaaaaaaaaaaa", "2026-12-01T00:00:00Z", "finished"),
    );
    write(
        root.path(),
        "score-bbbbbbbbbbbb.json",
        &status("score-bbbbbbbbbbbb", "2026-12-03T00:00:00Z", "finished"),
    );
    write(root.path(), "score-cccccccccccc.json", "{not json");
    // A file whose own id disagrees with its name is not that task.
    write(
        root.path(),
        "score-dddddddddddd.json",
        &status("score-eeeeeeeeeeee", "2026-12-04T00:00:00Z", "finished"),
    );
    write(
        root.path(),
        "notes.json",
        &status("score-ffffffffffff", "2026-12-05T00:00:00Z", "finished"),
    );
    write(root.path(), "score-aaaaaaaaaaaa.jsonl", "");
    let tasks = list(root.path());
    let ids: Vec<&str> = tasks["tasks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|task| task["score_id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["score-bbbbbbbbbbbb", "score-aaaaaaaaaaaa"]);
    // Paths and process ids stay on disk.
    assert!(tasks["tasks"][0].get("results_path").is_none());
    assert!(tasks["tasks"][0].get("pid").is_none());
    assert_eq!(tasks["tasks"][0]["rank_by"], "quality");
}

#[test]
fn a_missing_scores_folder_is_an_empty_list() {
    let root = tempfile::tempdir().unwrap();
    assert_eq!(list(root.path()), json!({ "tasks": [] }));
}

#[test]
fn a_running_task_whose_service_is_gone_reads_as_interrupted() {
    let document: Value =
        serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "running")).unwrap();
    assert_eq!(
        project_status(ID, &document, &|_| false).unwrap()["status"],
        "interrupted"
    );
    assert_eq!(
        project_status(ID, &document, &|pid| pid == 4242).unwrap()["status"],
        "running"
    );
    let finished: Value =
        serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "finished")).unwrap();
    assert_eq!(
        project_status(ID, &finished, &|_| false).unwrap()["status"],
        "finished"
    );
}

#[test]
fn rows_are_read_in_steps_and_a_half_written_line_waits() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    let first = format!("{}\n", line("a", "keep", "alpha"));
    let second = line("b", "drop", "beta");
    write(
        root.path(),
        &format!("{ID}.jsonl"),
        &format!("{first}{second}"),
    );
    let one = detail(root.path(), ID, 0).unwrap();
    assert_eq!(one["rows"].as_array().unwrap().len(), 1);
    assert_eq!(one["next"], first.len());
    assert_eq!(one["more"], false);
    // The service finishes the line; reading on from `next` returns only the new row.
    let path = root.path().join(DIR).join(format!("{ID}.jsonl"));
    fs::OpenOptions::new()
        .append(true)
        .open(&path)
        .unwrap()
        .write_all(b"\n")
        .unwrap();
    let two = detail(root.path(), ID, first.len() as u64).unwrap();
    assert_eq!(two["rows"][0]["id"], "b");
    assert_eq!(two["next"], first.len() + second.len() + 1);
    let past = detail(root.path(), ID, 1 << 40).unwrap();
    assert_eq!(past["rows"], json!([]));
}

#[test]
fn damaged_oversized_and_misshapen_lines_are_skipped() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    let huge = line("big", "keep", &"x".repeat(MAX_LINE_BYTES));
    let bad_verdict = line("v", "maybe", "t");
    let body = [
        line("a", "keep", "ok"),
        "{broken".to_owned(),
        huge,
        bad_verdict,
        r#"{"id":"o","object":{"kind":"video"},"verdict":"keep"}"#.to_owned(),
        String::new(),
        line("z", "review", "fine"),
    ]
    .join("\n")
        + "\n";
    write(root.path(), &format!("{ID}.jsonl"), &body);
    let got = detail(root.path(), ID, 0).unwrap();
    let ids: Vec<&str> = got["rows"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| r["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["a", "z"]);
    assert_eq!(got["skipped"], 4);
}

#[test]
fn a_row_keeps_only_what_the_page_draws_and_cuts_long_text() {
    let long = "字".repeat(MAX_TEXT_CHARS + 50);
    let value = row(line("a", "keep", &long).as_bytes()).unwrap();
    assert_eq!(
        value["object"]["text"].as_str().unwrap().chars().count(),
        MAX_TEXT_CHARS
    );
    assert!(value.get("source").is_none());
    assert_eq!(value["score"], 3.5);
    assert_eq!(value["answers"]["quality"]["type"], "score");
    let image = json!({"id": "i", "object": {"kind": "image", "path": "pics/a.png"}, "verdict": "review",
        "status": "error", "answers": {}, "reasons": ["bad"]});
    let image = row(image.to_string().as_bytes()).unwrap();
    assert_eq!(
        image["object"],
        json!({"kind": "image", "path": "pics/a.png"})
    );
    assert_eq!(image["status"], "error");
    assert!(image.get("score").is_none());
}

#[test]
fn one_chunk_stops_at_the_response_cap_and_says_there_is_more() {
    let mut body = String::new();
    while (body.len() as u64) < MAX_CHUNK_BYTES + 1024 {
        body.push_str(&line("a", "keep", &"y".repeat(500)));
        body.push('\n');
    }
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    write(root.path(), &format!("{ID}.jsonl"), &body);
    let first = detail(root.path(), ID, 0).unwrap();
    assert_eq!(first["more"], true);
    let next = first["next"].as_u64().unwrap();
    assert!(next <= MAX_CHUNK_BYTES);
    let rest = detail(root.path(), ID, next).unwrap();
    assert_eq!(rest["more"], false);
    let total = first["rows"].as_array().unwrap().len() + rest["rows"].as_array().unwrap().len();
    assert_eq!(total, body.lines().count());
}

#[cfg(unix)]
#[test]
fn linked_files_and_folders_are_not_followed() {
    let root = tempfile::tempdir().unwrap();
    let elsewhere = tempfile::tempdir().unwrap();
    fs::write(
        elsewhere.path().join("a.json"),
        status("score-aaaaaaaaaaaa", "2026-12-01T00:00:00Z", "finished"),
    )
    .unwrap();
    fs::create_dir_all(root.path().join(DIR)).unwrap();
    std::os::unix::fs::symlink(
        elsewhere.path().join("a.json"),
        root.path().join(DIR).join("score-aaaaaaaaaaaa.json"),
    )
    .unwrap();
    assert_eq!(list(root.path()), json!({ "tasks": [] }));
    assert!(detail(root.path(), "score-aaaaaaaaaaaa", 0).is_none());

    let linked = tempfile::tempdir().unwrap();
    fs::create_dir_all(elsewhere.path().join("real")).unwrap();
    fs::write(
        elsewhere.path().join("real/score-bbbbbbbbbbbb.json"),
        status("score-bbbbbbbbbbbb", "2026-12-01T00:00:00Z", "finished"),
    )
    .unwrap();
    std::os::unix::fs::symlink(elsewhere.path().join("real"), linked.path().join(DIR)).unwrap();
    assert_eq!(list(linked.path()), json!({ "tasks": [] }));
}

#[test]
fn a_status_file_over_the_size_cap_is_not_read() {
    let root = tempfile::tempdir().unwrap();
    let padded = format!(
        "{}{}",
        status(ID, "2026-12-01T00:00:00Z", "finished"),
        " ".repeat(MAX_STATUS_BYTES as usize)
    );
    write(root.path(), &format!("{ID}.json"), &padded);
    assert!(detail(root.path(), ID, 0).is_none());
}

#[test]
fn the_routes_answer_reads_only_and_refuse_other_names() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    write(
        root.path(),
        &format!("{ID}.jsonl"),
        &format!("{}\n", line("a", "keep", "alpha")),
    );
    let reader = Reader::new(root.path().to_path_buf());
    assert_eq!(request(&reader, "GET", "/app/scores", None).status, 200);
    let got = request(&reader, "GET", &format!("/app/scores/{ID}"), Some("from=0"));
    assert_eq!(got.status, 200);
    let body: Value = serde_json::from_slice(&got.body).unwrap();
    assert_eq!(body["rows"][0]["id"], "a");
    for method in ["POST", "PUT", "DELETE"] {
        assert_eq!(
            request(&reader, method, "/app/scores", None).status,
            405,
            "{method}"
        );
        assert_eq!(
            request(&reader, method, &format!("/app/scores/{ID}"), None).status,
            405,
            "{method}"
        );
    }
    for path in [
        "/app/scores/..",
        "/app/scores/score-ZZZZZZZZZZZZ",
        "/app/scores/score-aaaaaaaaaaaa",
        "/app/scores/",
    ] {
        assert_eq!(request(&reader, "GET", path, None).status, 404, "{path}");
    }
}

#[test]
fn long_ids_count_characters_like_the_service() {
    let id: String = "编".repeat(128); // 384 bytes, 128 characters
    assert!(row(line(&id, "keep", "t").as_bytes()).is_some());
    assert!(row(line(&"编".repeat(129), "keep", "t").as_bytes()).is_none());
}

#[test]
fn a_running_task_without_a_usable_process_id_reads_as_interrupted() {
    for pid in [json!(null), json!(0), json!(-4), json!("12")] {
        let mut document: Value =
            serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "running")).unwrap();
        document["pid"] = pid.clone();
        assert_eq!(
            project_status(ID, &document, &|_| true).unwrap()["status"],
            "interrupted",
            "{pid}"
        );
    }
    let mut document: Value =
        serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "running")).unwrap();
    document.as_object_mut().unwrap().remove("pid");
    assert_eq!(
        project_status(ID, &document, &|_| true).unwrap()["status"],
        "interrupted"
    );
}

#[test]
fn past_the_scan_cap_the_newest_files_are_the_ones_listed() {
    let root = tempfile::tempdir().unwrap();
    let dir = root.path().join(DIR);
    fs::create_dir_all(&dir).unwrap();
    let old = std::time::SystemTime::now() - std::time::Duration::from_secs(3600);
    for n in 0..=MAX_SCANNED_TASKS {
        let id = format!("score-{n:012x}");
        let path = dir.join(format!("{id}.json"));
        fs::write(&path, status(&id, "2026-12-01T00:00:00Z", "finished")).unwrap();
        if n != MAX_SCANNED_TASKS {
            fs::File::options()
                .write(true)
                .open(&path)
                .unwrap()
                .set_modified(old)
                .unwrap();
        }
    }
    // The last-written file sorts last by name, so a name cut would drop it.
    let listed = list(root.path());
    let ids: Vec<&str> = listed["tasks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["score_id"].as_str().unwrap())
        .collect();
    assert!(ids.contains(&format!("score-{MAX_SCANNED_TASKS:012x}").as_str()));
}

#[test]
fn a_file_cut_short_since_it_was_measured_does_not_ask_to_be_read_again() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("r.jsonl");
    fs::write(&path, "").unwrap();
    let (rows, next, more, skipped, _) = read_rows(File::open(&path).unwrap(), 0);
    assert!(rows.is_empty() && !more && skipped == 0);
    assert_eq!(next, 0);
    // Without a single line end in a whole chunk the read still moves on.
    let chunk = "x".repeat(MAX_CHUNK_BYTES as usize + 10);
    fs::write(&path, chunk).unwrap();
    let (_, next, more, skipped, _) = read_rows(File::open(&path).unwrap(), 0);
    assert!(next > 0 && more && skipped == 1);
}

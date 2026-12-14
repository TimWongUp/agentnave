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
    assert_eq!(
        request(&reader, "GET", "/app/scores", None, None).status,
        200
    );
    let got = request(
        &reader,
        "GET",
        &format!("/app/scores/{ID}"),
        Some("from=0"),
        None,
    );
    assert_eq!(got.status, 200);
    let body: Value = serde_json::from_slice(&got.body).unwrap();
    assert_eq!(body["rows"][0]["id"], "a");
    for method in ["POST", "PUT", "DELETE"] {
        assert_eq!(
            request(&reader, method, "/app/scores", None, None).status,
            405,
            "{method}"
        );
        assert_eq!(
            request(&reader, method, &format!("/app/scores/{ID}"), None, None).status,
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
        assert_eq!(
            request(&reader, "GET", path, None, None).status,
            404,
            "{path}"
        );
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

// ---- scored videos (ADR-0149 §6) ----------------------------------------------------------

#[test]
fn audio_video_and_pdf_rows_are_kept_without_the_recorded_file() {
    for kind in ["audio", "video", "pdf"] {
        let document = json!({"id": "m", "object": {"kind": kind, "path": "media/clip",
            "file": {"path": "/abs/clip", "size": 1, "mtime_ns": 1, "dev": 1, "ino": 1, "mime": "video/mp4"}},
            "verdict": "keep", "status": "scored", "answers": {}, "reasons": []});
        let value = row(document.to_string().as_bytes()).expect(kind);
        assert_eq!(
            value["object"],
            json!({"kind": kind, "path": "media/clip"}),
            "{kind}"
        );
    }
}

#[test]
fn ranges_are_single_bounded_and_cut_to_the_response_cap() {
    use media::{MAX_RANGE_BYTES as CAP, span};
    assert_eq!(span(Some("bytes=0-99"), 1000), Some((0, 99)));
    assert_eq!(span(Some("bytes=10-5000"), 1000), Some((10, 999)));
    assert_eq!(span(Some("bytes=900-"), 1000), Some((900, 999)));
    assert_eq!(span(Some("bytes=-100"), 1000), Some((900, 999)));
    assert_eq!(span(Some("bytes=-5000"), 1000), Some((0, 999)));
    // No header reads as bytes=0-, still within the cap.
    assert_eq!(span(None, 1000), Some((0, 999)));
    let big = 3 * CAP;
    assert_eq!(span(None, big), Some((0, CAP - 1)));
    assert_eq!(span(Some("bytes=5-"), big), Some((5, CAP + 4)));
    assert_eq!(
        span(Some(&format!("bytes=0-{big}")), big),
        Some((0, CAP - 1))
    );
    assert_eq!(
        span(Some(&format!("bytes=-{big}")), big),
        Some((0, CAP - 1))
    );
    for bad in [
        "bytes=1000-",
        "bytes=1000-1001",
        "bytes=5-2",
        "bytes=-0",
        "bytes=-",
        "bytes=a-b",
        "bytes=0-1,5-6",
        "bytes=+1-2",
        "items=0-1",
        "",
    ] {
        assert_eq!(span(Some(bad), 1000), None, "{bad}");
    }
    assert_eq!(span(None, 0), None);
    // A start near the top of u64 does not overflow when cut to the cap.
    let start = u64::MAX - 10;
    assert_eq!(
        span(Some(&format!("bytes={start}-")), u64::MAX),
        Some((start, u64::MAX - 1))
    );
}

/// A video row whose `file` records `clip` as it is now, and a reader over that data root.
fn video_fixture(root: &Path, clip: &Path, id: &str) -> Reader {
    let meta = fs::metadata(clip).unwrap();
    let modified = meta
        .modified()
        .unwrap()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos() as i64;
    #[cfg(unix)]
    let (dev, ino) = {
        use std::os::unix::fs::MetadataExt;
        (meta.dev(), meta.ino())
    };
    #[cfg(not(unix))]
    let (dev, ino) = (0u64, 0u64);
    let file = json!({"path": clip.to_str().unwrap(), "size": meta.len(), "mtime_ns": modified,
        "dev": dev, "ino": ino, "mime": "video/mp4"});
    let video = json!({"id": id, "object": {"kind": "video", "path": "clip.mp4", "file": file},
        "verdict": "keep", "status": "scored", "answers": {}, "reasons": []});
    let lines = [
        "{broken".to_owned(),
        line("t", "keep", "text"),
        json!({"id": "i", "object": {"kind": "image", "path": "a.png", "file": file},
            "verdict": "keep", "status": "scored", "answers": {}, "reasons": []})
        .to_string(),
        json!({"id": "bare", "object": {"kind": "video", "path": "b.mp4"},
            "verdict": "keep", "status": "scored", "answers": {}, "reasons": []})
        .to_string(),
        video.to_string(),
    ];
    write(
        root,
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    write(
        root,
        &format!("{ID}.jsonl"),
        &format!("{}\n", lines.join("\n")),
    );
    Reader::new(root.to_path_buf())
}

fn media_path(object: &str) -> String {
    format!("/app/scores/{ID}/media/{object}")
}

fn header<'a>(response: &'a Response, name: &str) -> Option<&'a str> {
    response
        .headers
        .iter()
        .find(|(key, _)| *key == name)
        .map(|(_, value)| value.as_str())
}

#[test]
fn a_recorded_video_is_served_in_ranges_from_disk() {
    let root = tempfile::tempdir().unwrap();
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    let bytes: Vec<u8> = (0..10_000u32).map(|n| n as u8).collect();
    fs::write(&clip, &bytes).unwrap();
    // The object id is encoded in the path: "片 1/a" -> %E7%89%87%201%2Fa
    let reader = video_fixture(root.path(), &clip, "片 1/a");
    let path = media_path("%E7%89%87%201%2Fa");
    let part = request(&reader, "GET", &path, None, Some("bytes=100-199"));
    assert_eq!(part.status, 206);
    assert_eq!(part.body, bytes[100..200]);
    assert_eq!(part.content_type, "video/mp4");
    assert_eq!(header(&part, "Content-Range"), Some("bytes 100-199/10000"));
    assert_eq!(header(&part, "Accept-Ranges"), Some("bytes"));
    assert_eq!(header(&part, "Content-Length"), Some("100"));
    let whole = request(&reader, "GET", &path, None, None);
    assert_eq!((whole.status, whole.body.len()), (206, 10_000));
    assert_eq!(header(&whole, "Content-Range"), Some("bytes 0-9999/10000"));
    let head = request(&reader, "HEAD", &path, None, Some("bytes=0-"));
    assert_eq!(head.status, 206);
    assert!(head.body.is_empty());
    assert_eq!(header(&head, "Content-Length"), Some("10000"));
    let refused = request(&reader, "GET", &path, None, Some("bytes=20000-"));
    assert_eq!(refused.status, 416);
    assert_eq!(header(&refused, "Content-Range"), Some("bytes */10000"));
    assert_eq!(request(&reader, "POST", &path, None, None).status, 405);
    // Nothing was written: the clip and the scores folder are as they were.
    assert_eq!(fs::read(&clip).unwrap(), bytes);
}

#[test]
fn only_a_video_row_with_a_complete_file_record_is_served() {
    let root = tempfile::tempdir().unwrap();
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    fs::write(&clip, b"0123456789").unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    for object in ["t", "i", "bare", "missing", "", "%zz"] {
        assert_eq!(
            request(&reader, "GET", &media_path(object), None, None).status,
            404,
            "{object}"
        );
    }
    assert_eq!(
        request(
            &reader,
            "GET",
            "/app/scores/score-zzzzzzzzzzzz/media/v",
            None,
            None
        )
        .status,
        404
    );
    // Windows does not compare device and inode numbers, so only Unix needs both.
    let partial = json!({"object": {"kind": "video", "path": "c", "file": {"path": "/c", "size": 1,
        "mtime_ns": 1, "dev": 1, "mime": "video/mp4"}}});
    assert_eq!(media::recorded(&partial).is_none(), cfg!(unix));
    let foreign = json!({"object": {"kind": "video", "path": "c", "file": {"path": "/c", "size": 1,
        "mtime_ns": 1, "dev": 1, "ino": 1, "mime": "text/html"}}});
    assert!(media::recorded(&foreign).is_none());
    // A file gone since it was scored is not found.
    fs::remove_file(&clip).unwrap();
    assert_eq!(
        request(&reader, "GET", &media_path("v"), None, None).status,
        404
    );
}

#[test]
fn a_changed_file_is_refused_as_changed() {
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    let get = |reader: &Reader| request(reader, "GET", &media_path("v"), None, None).status;

    // A different size.
    let root = tempfile::tempdir().unwrap();
    fs::write(&clip, b"0123456789").unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    assert_eq!(get(&reader), 206);
    fs::write(&clip, b"0123456789-longer").unwrap();
    assert_eq!(get(&reader), 409);

    // The same size, another mtime.
    let root = tempfile::tempdir().unwrap();
    fs::write(&clip, b"0123456789").unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    let later =
        fs::metadata(&clip).unwrap().modified().unwrap() + std::time::Duration::from_secs(5);
    File::options()
        .write(true)
        .open(&clip)
        .unwrap()
        .set_modified(later)
        .unwrap();
    assert_eq!(get(&reader), 409);
    let body = request(&reader, "GET", &media_path("v"), None, None).body;
    assert_eq!(
        serde_json::from_slice::<Value>(&body).unwrap()["error"],
        "文件已变动"
    );
}

#[cfg(unix)]
#[test]
fn another_file_in_the_same_place_or_a_link_is_refused() {
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    let get = |reader: &Reader| request(reader, "GET", &media_path("v"), None, None).status;

    // Same size and mtime, but another inode.
    let root = tempfile::tempdir().unwrap();
    fs::write(&clip, b"0123456789").unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    let modified = fs::metadata(&clip).unwrap().modified().unwrap();
    let other = place.path().join("other.mp4");
    fs::write(&other, b"abcdefghij").unwrap();
    File::options()
        .write(true)
        .open(&other)
        .unwrap()
        .set_modified(modified)
        .unwrap();
    // Hold the old inode open so the new one cannot reuse its number.
    let _held = File::open(&clip).unwrap();
    fs::rename(&other, &clip).unwrap();
    assert_eq!(get(&reader), 409);

    // The recorded path is now a link to the very same file: not followed.
    let root = tempfile::tempdir().unwrap();
    let real = place.path().join("real.mp4");
    fs::write(&real, b"0123456789").unwrap();
    let reader = video_fixture(root.path(), &real, "v");
    let moved = place.path().join("moved.mp4");
    fs::rename(&real, &moved).unwrap();
    std::os::unix::fs::symlink(&moved, &real).unwrap();
    assert_eq!(get(&reader), 409);
}

#[test]
fn the_mtime_is_compared_in_whole_seconds() {
    use std::time::{Duration, UNIX_EPOCH};
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    fs::write(&clip, b"0123456789").unwrap();
    let set = |at: Duration| {
        File::options()
            .write(true)
            .open(&clip)
            .unwrap()
            .set_modified(UNIX_EPOCH + at)
            .unwrap();
    };
    set(Duration::new(1_700_000_000, 100));
    let root = tempfile::tempdir().unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    let get = || request(&reader, "GET", &media_path("v"), None, None).status;
    // Only the sub-second digits moved: the same file.
    set(Duration::new(1_700_000_000, 900_000_000));
    assert_eq!(get(), 206);
    set(Duration::new(1_700_000_001, 100));
    assert_eq!(get(), 409);
}

#[test]
fn a_found_record_is_remembered_and_a_missing_one_is_not() {
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    fs::write(&clip, b"0123456789").unwrap();
    let root = tempfile::tempdir().unwrap();
    let reader = video_fixture(root.path(), &clip, "v");
    let get = |object: &str| request(&reader, "GET", &media_path(object), None, None).status;
    assert_eq!(get("v"), 206);
    assert_eq!(get("late"), 404);
    // The results now hold "late" and no longer "v": "v" is served from memory, and the miss
    // for "late" was not remembered.
    video_fixture(root.path(), &clip, "late");
    assert_eq!(get("late"), 206);
    assert_eq!(get("v"), 206);
    // A remembered record is still checked against the file on every request.
    fs::write(&clip, b"0123456789-longer").unwrap();
    assert_eq!(get("v"), 409);
}

#[test]
fn an_oversized_line_is_skipped_on_the_way_to_the_row() {
    let place = tempfile::tempdir().unwrap();
    let clip = place.path().join("clip.mp4");
    fs::write(&clip, b"0123456789").unwrap();
    let root = tempfile::tempdir().unwrap();
    video_fixture(root.path(), &clip, "v");
    let results = root.path().join(DIR).join(format!("{ID}.jsonl"));
    let real = fs::read_to_string(&results).unwrap();
    let huge = json!({"id": "v", "object": {"kind": "text", "text": "x".repeat(MAX_LINE_BYTES)}});
    fs::write(&results, format!("{huge}\n{real}")).unwrap();
    let reader = Reader::new(root.path().to_path_buf());
    assert_eq!(
        request(&reader, "GET", &media_path("v"), None, None).status,
        206
    );
}

#[test]
fn device_and_inode_numbers_may_be_signed() {
    let file = |dev: Value| {
        json!({"object": {"kind": "video", "path": "c", "file": {"path": "/c", "size": 1,
            "mtime_ns": 1, "dev": dev, "ino": 7, "mime": "video/mp4"}}})
    };
    let found = media::recorded(&file(json!(-16777220))).unwrap();
    assert_eq!(found.node, Some((-16_777_220, 7)));
    let found = media::recorded(&file(json!(u64::MAX))).unwrap();
    assert_eq!(found.node, Some((i128::from(u64::MAX), 7)));
    // Unix needs both numbers; Windows does not compare them.
    let missing = file(json!("x"));
    assert_eq!(media::recorded(&missing).is_some(), cfg!(not(unix)));
}

#[test]
fn status_title_is_whitelisted_and_cut_when_long() {
    let mut with_title: Value =
        serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "finished")).unwrap();
    with_title["title"] = json!("  筛选高价值评论  ");
    assert_eq!(
        project_status(ID, &with_title, &|_| false).unwrap()["title"],
        "筛选高价值评论"
    );
    with_title["title"] = json!("字".repeat(80));
    let projected = project_status(ID, &with_title, &|_| false).unwrap();
    assert_eq!(projected["title"].as_str().unwrap().chars().count(), 64);

    // Blank or missing title is omitted.
    with_title["title"] = json!("   ");
    assert!(
        project_status(ID, &with_title, &|_| false)
            .unwrap()
            .get("title")
            .is_none()
    );
    let legacy: Value =
        serde_json::from_str(&status(ID, "2026-12-01T00:00:00Z", "finished")).unwrap();
    assert!(
        project_status(ID, &legacy, &|_| false)
            .unwrap()
            .get("title")
            .is_none()
    );
}

#[test]
fn checks_are_read_only_when_from_is_zero_and_whitelisted() {
    let root = tempfile::tempdir().unwrap();
    write(
        root.path(),
        &format!("{ID}.json"),
        &status(ID, "2026-12-01T00:00:00Z", "finished"),
    );
    let first = format!("{}\n", line("a", "keep", "alpha"));
    let second = format!("{}\n", line("b", "drop", "beta"));
    write(
        root.path(),
        &format!("{ID}.jsonl"),
        &format!("{first}{second}"),
    );
    write(
        root.path(),
        &format!("{ID}.checks.json"),
        &json!({
            "version": 1,
            "extra_top": "ignored",
            "checks": {
                "quality": {
                    "type": "score",
                    "label": "综合重要度",
                    "instructions": "打分说明",
                    "levels": ["差", "中", "好"],
                    "rule": { "min_score": 1.5, "min_confidence": 0.5, "secret": "drop-me" },
                    "secret": "drop-me"
                },
                "tone": {
                    "type": "choice",
                    "label": "语气",
                    "options": { "formal": "正式", "casual": "口语" },
                    "rule": { "allowed": ["formal"], "min_probability": 0.6 }
                },
                "bad": { "type": "unknown" }
            }
        })
        .to_string(),
    );

    let full = detail(root.path(), ID, 0).unwrap();
    let checks = full["checks"].as_object().unwrap();
    assert!(checks.contains_key("quality"));
    assert!(checks.contains_key("tone"));
    assert!(!checks.contains_key("bad"));
    assert_eq!(checks["quality"]["label"], "综合重要度");
    assert_eq!(checks["quality"]["levels"], json!(["差", "中", "好"]));
    assert!(checks["quality"].get("secret").is_none());
    assert!(checks["quality"]["rule"].get("secret").is_none());
    assert_eq!(checks["quality"]["rule"]["min_score"], 1.5);
    assert_eq!(checks["tone"]["options"]["formal"], "正式");

    // Incremental polling with from > 0 must never re-read or return checks.
    let next_poll = detail(root.path(), ID, first.len() as u64).unwrap();
    assert!(next_poll.get("checks").is_none());
    assert_eq!(next_poll["rows"].as_array().unwrap().len(), 1);
}

#[test]
fn oversized_damaged_or_wrong_version_checks_are_silently_ignored() {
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

    // Oversized (> 256 KiB)
    let big = json!({
        "version": 1,
        "checks": { "q": { "type": "yes_no", "instructions": "x".repeat(MAX_CHECKS_BYTES as usize + 10) } }
    })
    .to_string();
    write(root.path(), &format!("{ID}.checks.json"), &big);
    assert!(detail(root.path(), ID, 0).unwrap().get("checks").is_none());

    // Damaged JSON
    write(root.path(), &format!("{ID}.checks.json"), "{broken");
    assert!(detail(root.path(), ID, 0).unwrap().get("checks").is_none());

    // Wrong version
    write(
        root.path(),
        &format!("{ID}.checks.json"),
        &json!({ "version": 2, "checks": { "q": { "type": "yes_no" } } }).to_string(),
    );
    assert!(detail(root.path(), ID, 0).unwrap().get("checks").is_none());
}

#[test]
fn why_is_whitelisted_while_legacy_rows_omit_it() {
    let legacy = row(line("a", "drop", "old").as_bytes()).unwrap();
    assert!(legacy.get("why").is_none());
    assert_eq!(legacy["reasons"], json!(["quality: score 3.50 < 4"]));

    let new_row = json!({
        "id": "b",
        "object": { "kind": "text", "text": "hello" },
        "status": "scored",
        "answers": {},
        "verdict": "drop",
        "reasons": ["tone: not allowed"],
        "why": [
            { "check": "tone", "code": "choice_not_allowed", "allowed": ["formal", "casual"], "extra": "drop" },
            { "check": "quality", "code": "below_min_score", "min": 1.5 },
            { "check": "q", "code": "provider_error", "error_code": "refused" },
            { "check": null, "code": "network" },
            { "check": "broken" }
        ]
    });
    let parsed = row(new_row.to_string().as_bytes()).unwrap();
    assert_eq!(
        parsed["why"],
        json!([
            { "check": "tone", "code": "choice_not_allowed", "allowed": ["formal", "casual"] },
            { "check": "quality", "code": "below_min_score", "min": 1.5 },
            { "check": "q", "code": "provider_error", "error_code": "refused" },
            { "check": null, "code": "network" }
        ])
    );

    let kept = json!({
        "id": "k",
        "object": { "kind": "text", "text": "ok" },
        "status": "scored",
        "answers": {},
        "verdict": "keep",
        "reasons": [],
        "why": []
    });
    assert_eq!(row(kept.to_string().as_bytes()).unwrap()["why"], json!([]));
}

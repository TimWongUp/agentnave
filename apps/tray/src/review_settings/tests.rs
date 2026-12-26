use super::*;
use crate::data::Reader;
use tempfile::tempdir;

const PATH: &str = "/app/review-settings";

fn post(reader: &Reader, body: &Value) -> (u16, Value) {
    let response = reader.request("POST", PATH, Some("1"), body.to_string().as_bytes());
    (
        response.status,
        serde_json::from_slice(&response.body).unwrap(),
    )
}

fn get(reader: &Reader) -> Value {
    let response = reader.request("GET", PATH, None, b"");
    assert_eq!(response.status, 200);
    serde_json::from_slice(&response.body).unwrap()
}

fn file(root: &Path) -> Value {
    serde_json::from_slice(&fs::read(root.join(FILE)).unwrap()).unwrap()
}

#[test]
fn a_missing_file_has_no_switch_set_and_reading_writes_nothing() {
    let dir = tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    assert_eq!(
        get(&reader),
        json!({"document": {"version": 1}, "error": null})
    );
    assert!(!dir.path().join(FILE).exists());
}

#[test]
fn a_save_sets_only_the_switch_picked() {
    let dir = tempdir().unwrap();
    let slots = json!({"version": 1, "local": {}, "t3": {}}).to_string();
    fs::write(dir.path().join("review-slots.json"), &slots).unwrap();
    let reader = Reader::new(dir.path().to_path_buf());

    let (status, answer) = post(&reader, &json!({"prefer_different_family": false}));
    assert_eq!(status, 200);
    let wanted = json!({"version": 1, "prefer_different_family": false});
    assert_eq!(answer, json!({"saved": true, "document": wanted}));
    assert_eq!(file(dir.path()), wanted, "auto_depth stays unset");

    assert_eq!(post(&reader, &json!({"auto_depth": false})).0, 200);
    let both = json!({"version": 1, "auto_depth": false, "prefer_different_family": false});
    assert_eq!(file(dir.path()), both);
    assert_eq!(get(&reader)["document"], both);
    assert_eq!(
        fs::read_to_string(dir.path().join("review-slots.json")).unwrap(),
        slots
    );
}

#[test]
fn only_named_boolean_switches_are_taken() {
    let dir = tempdir().unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    for body in [
        json!({}),
        json!([]),
        json!({"auto_depth": 1}),
        json!({"auto_depth": "true"}),
        json!({"auto_depth": null}),
        json!({"auto_depth": true, "picker": "boss"}),
        json!({"version": 1, "auto_depth": true}),
    ] {
        assert_eq!(post(&reader, &body).0, 400, "{body}");
    }
    let body = br#"{"auto_depth": true}"#;
    assert_eq!(reader.request("POST", PATH, None, body).status, 403);
    assert_eq!(reader.request("DELETE", PATH, Some("1"), b"").status, 405);
    assert!(!dir.path().join(FILE).exists());
}

#[test]
fn a_damaged_file_is_reported_and_never_overwritten() {
    for content in [
        "{",
        "[]",
        "{}",
        r#"{"version": 2}"#,
        r#"{"version": true}"#,
        r#"{"version": 1, "auto_depth": 1}"#,
        r#"{"version": 1, "auto_depth": null}"#,
        r#"{"version": 1, "other": true}"#,
    ] {
        let dir = tempdir().unwrap();
        fs::write(dir.path().join(FILE), content).unwrap();
        let reader = Reader::new(dir.path().to_path_buf());
        let state = get(&reader);
        assert!(state["document"].is_null(), "{content}");
        assert!(state["error"].as_str().unwrap().contains(FILE), "{content}");
        let (status, answer) = post(&reader, &json!({"auto_depth": true}));
        assert_eq!(status, 409, "{content}");
        assert!(answer["error"].as_str().unwrap().contains(FILE));
        assert_eq!(
            fs::read_to_string(dir.path().join(FILE)).unwrap(),
            content,
            "kept as it was"
        );
    }
}

#[test]
fn a_file_that_cannot_be_read_is_an_error_too() {
    let dir = tempdir().unwrap();
    fs::create_dir(dir.path().join(FILE)).unwrap();
    let reader = Reader::new(dir.path().to_path_buf());
    assert!(get(&reader)["error"].is_string());
    assert_eq!(post(&reader, &json!({"auto_depth": true})).0, 409);
}

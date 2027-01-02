use super::*;

#[test]
fn updates_merge_fields_and_keep_unknown_ones() {
    let dir = tempfile::tempdir().unwrap();
    let folder = dir.path().join("config");
    assert_eq!(state(&folder)["preferences"], json!({}));
    assert_eq!(language(&folder), "system");
    fs::create_dir_all(&folder).unwrap();
    fs::write(
        folder.join(FILE),
        br#"{"general":{"future":1},"later":{"x":true}}"#,
    )
    .unwrap();
    update(&folder, &json!({"general": {"language": "en"}})).unwrap();
    assert_eq!(
        read(&folder).unwrap(),
        *json!({"general": {"future": 1, "language": "en"}, "later": {"x": true}})
            .as_object()
            .unwrap()
    );
    assert_eq!(language(&folder), "en");
    for bad in [
        json!({"general": {"language": "fr"}}),
        json!({"general": {"typo": 1}}),
        json!({"nowhere": {"language": "en"}}),
        json!({"general": "en"}),
        json!([]),
    ] {
        assert!(update(&folder, &bad).is_err(), "{bad}");
    }
    assert_eq!(language(&folder), "en");
}

#[test]
fn a_broken_file_reads_empty_and_is_replaced_by_the_next_change() {
    let dir = tempfile::tempdir().unwrap();
    fs::write(dir.path().join(FILE), b"{oops").unwrap();
    assert!(state(dir.path())["error"].is_string());
    assert_eq!(language(dir.path()), "system");
    update(dir.path(), &json!({"general": {"language": "zh"}})).unwrap();
    assert_eq!(state(dir.path())["error"], Value::Null);
    assert_eq!(language(dir.path()), "zh");
}

#[test]
fn pages_open_with_preferences_before_first_paint() {
    let html = b"<!doctype html>\n<html lang=\"zh-CN\">\n<head>";
    let general = general::effective(
        &json!({"general": {
            "language": "en", "theme": "dark", "motion": "reduce", "character_style": "video-272"
        }}),
        false,
    );
    let page = String::from_utf8(localize(html, &general)).unwrap();
    assert!(
        page.contains(r#"<html lang="en" data-lang="en" data-theme="dark" data-office-theme="clockwork" data-motion="reduce" data-character-style="video-272" data-battery-still="false" data-pause-unfocused="true">"#)
    );
    // A look that was picked is there again when the page is opened anew.
    let dir = tempfile::tempdir().unwrap();
    for theme in ["tide", "fan"] {
        update(dir.path(), &json!({"general": {"office_theme": theme}})).unwrap();
        let picked = general::effective(&Value::Object(read(dir.path()).unwrap()), false);
        assert_eq!(picked["office_theme"], theme);
        let page = String::from_utf8(localize(html, &picked)).unwrap();
        assert!(page.contains(&format!(r#"data-office-theme="{theme}""#)));
    }
    assert_eq!(localize(b"<html>", &general), b"<html>");
    let office = localize(br#"<html lang="zh-CN" data-idle-blur>"#, &general);
    assert!(
        String::from_utf8(office)
            .unwrap()
            .ends_with(r#"data-battery-still="false" data-pause-unfocused="true" data-idle-blur>"#)
    );
}

#[test]
fn general_validates_all_contract_fields_without_accepting_coercions() {
    let dir = tempfile::tempdir().unwrap();
    for (field, values) in [
        (
            "character_style",
            vec![json!("static"), json!("video-272"), json!("video-544")],
        ),
        ("language", vec![json!("system"), json!("zh"), json!("en")]),
        (
            "theme",
            vec![json!("system"), json!("light"), json!("dark")],
        ),
        (
            "office_theme",
            vec![json!("clockwork"), json!("tide"), json!("fan")],
        ),
        (
            "motion",
            vec![json!("system"), json!("reduce"), json!("full")],
        ),
        ("scale", vec![json!(90), json!(100), json!(115)]),
        ("tray_click", vec![json!("panel"), json!("office")]),
        ("autostart", vec![json!(true), json!(false)]),
        ("open_on_start", vec![json!(true), json!(false)]),
        ("tray_count", vec![json!(true), json!(false)]),
        (
            "tray_font",
            vec![
                json!("futura"),
                json!("baskerville"),
                json!("typewriter"),
                json!("marker"),
            ],
        ),
        ("keep_awake", vec![json!(true), json!(false)]),
        ("battery_still", vec![json!(true), json!(false)]),
        ("pause_unfocused", vec![json!(true), json!(false)]),
    ] {
        for value in values {
            assert!(general::validate(field, &value).is_ok(), "{field} {value}");
        }
        for value in [json!(null), json!({}), json!([]), json!("true"), json!(0)] {
            assert!(general::validate(field, &value).is_err(), "{field} {value}");
        }
    }
    for value in [json!(100.0), json!("100"), json!(101), json!(-90)] {
        assert!(update(dir.path(), &json!({"general": {"scale": value}})).is_err());
    }
    assert!(general::validate("theme", &json!("auto")).is_err());
    assert!(general::validate("motion", &json!("none")).is_err());
}

// What a version that knows fewer looks does with a newer one's: it shows the default, and as long as nobody picks another the
// file keeps the choice, so it is there again after the next update.
#[test]
fn an_office_theme_this_version_does_not_know_shows_the_default_and_stays_in_the_file() {
    let dir = tempfile::tempdir().unwrap();
    let saved = json!({"general": {"office_theme": "later", "theme": "dark"}});
    std::fs::write(dir.path().join(FILE), saved.to_string()).unwrap();
    let general = general::effective(&Value::Object(read(dir.path()).unwrap()), false);
    assert_eq!(general["office_theme"], "clockwork");
    assert_eq!(general["theme"], "dark");
    assert!(update(dir.path(), &json!({"general": {"office_theme": "later"}})).is_err());
    update(dir.path(), &json!({"general": {"theme": "light"}})).unwrap();
    assert_eq!(
        read(dir.path()).unwrap()["general"]["office_theme"],
        "later"
    );
}

#[test]
fn effective_fills_defaults_and_uses_the_os_autostart_value() {
    let defaults = general::effective(&json!({}), true);
    assert_eq!(
        defaults,
        json!({
            "language": "system", "theme": "system", "office_theme": "clockwork", "motion": "system", "scale": 100,
            "autostart": true, "open_on_start": true, "tray_click": "panel",
            "tray_count": true, "tray_font": "baskerville", "keep_awake": false, "battery_still": false,
            "pause_unfocused": true, "character_style": "static",
        })
    );
    let effective = general::effective(
        &json!({"general": {
            "autostart": true, "scale": 115, "theme": "light", "motion": "full",
            "open_on_start": false, "tray_click": "office", "tray_count": false,
            "tray_font": "futura", "keep_awake": true,
            "future": 1
        }}),
        false,
    );
    assert_eq!(effective["autostart"], false);
    assert_eq!(effective["scale"], 115);
    assert_eq!(effective["motion"], "full");
    assert_eq!(effective["tray_click"], "office");
    assert_eq!(effective["tray_count"], false);
    assert_eq!(effective["tray_font"], "futura");
    assert!(effective.get("future").is_none());
    assert_eq!(
        general::effective(
            &json!({"general": {"theme": "<script>", "scale": 1}}),
            false
        )["theme"],
        "system"
    );
}

#[test]
fn preview_refuses_autostart_even_when_disabling_and_before_writing() {
    for enabled in [false, true] {
        let changes = json!({"general": {"autostart": enabled, "theme": "light"}});
        assert!(general::reject_autostart(true, &changes).is_err());
        assert!(general::reject_autostart(false, &changes).is_ok());
        if crate::PREVIEW {
            let dir = tempfile::tempdir().unwrap();
            assert!(update(dir.path(), &changes).is_err());
            assert!(!dir.path().join(FILE).exists());
        }
    }
    assert!(general::reject_autostart(true, &json!({"general": {"theme": "dark"}})).is_ok());
}

#[test]
fn native_menu_and_html_resolve_system_language_consistently() {
    for locale in [
        "zh",
        "zh-CN",
        "zh_CN.UTF-8",
        "zh-Hant-TW",
        "ZH-CN",
        "Zh_Hans",
        "zh-SG",
        " zh-HK ",
    ] {
        assert_eq!(
            general::resolved_language("system", locale),
            "zh",
            "{locale}"
        );
    }
    for locale in [
        "en",
        "en-US",
        "en_GB.UTF-8",
        "ja-JP",
        "fr-FR",
        "de-DE",
        "ko-KR",
        "es-ES",
        "C",
        "POSIX",
        "C.UTF-8",
        "",
        "   ",
    ] {
        assert_eq!(
            general::resolved_language("system", locale),
            "en",
            "{locale}"
        );
    }
    assert_eq!(general::resolved_language("en", "zh-CN"), "en");
    assert_eq!(general::resolved_language("en", "ZH-Hant-TW"), "en");
    assert_eq!(general::resolved_language("zh", "en-US"), "zh");
    assert_eq!(general::resolved_language("zh", "ja-JP"), "zh");
    assert_eq!(general::resolved_language("zh", "C"), "zh");
    assert_eq!(general::resolved_language("zh", ""), "zh");

    assert!(general::is_english_lang("en"));
    assert!(general::is_english_lang("EN"));
    assert!(!general::is_english_lang("zh"));
    assert!(!general::is_english_lang("system"));
    assert_eq!(general::text_for("zh", "中文", "English"), "中文");
    assert_eq!(general::text_for("en", "中文", "English"), "English");
    assert_eq!(general::text("中文", "English"), "中文");
}

#[test]
fn language_cache_reads_once_and_refreshes_on_save_without_affecting_isolated_dirs() {
    let dir = tempfile::tempdir().unwrap();
    let isolated = tempfile::tempdir().unwrap();
    update(dir.path(), &json!({"general": {"language": "en"}})).unwrap();
    let cache = general::LanguageCache::new();
    assert_eq!(
        cache.get_or_init(|| general::resolved_language(&language(dir.path()), "zh-CN")),
        "en"
    );

    // Mutating the file on disk does not re-read until an explicit refresh.
    fs::remove_file(dir.path().join(FILE)).unwrap();
    assert_eq!(
        cache.get_or_init(|| panic!("cache hit must not read preferences or locale")),
        "en"
    );

    // Saving in an isolated directory leaves this cache untouched.
    update(isolated.path(), &json!({"general": {"language": "zh"}})).unwrap();
    assert_eq!(
        cache.get_or_init(|| panic!("cache hit must not read preferences or locale")),
        "en"
    );

    // Synchronous refresh after /app/preferences save updates the cached value immediately.
    let saved = update(dir.path(), &json!({"general": {"language": "zh"}})).unwrap();
    assert_eq!(cache.refresh_from_document(&saved, "en-US"), "zh");
    assert_eq!(
        cache.get_or_init(|| panic!("cache hit must not read preferences or locale")),
        "zh"
    );

    let saved_system = update(dir.path(), &json!({"general": {"language": "system"}})).unwrap();
    assert_eq!(cache.refresh_from_document(&saved_system, "ja-JP"), "en");
    assert_eq!(
        cache.get_or_init(|| panic!("cache hit must not read preferences or locale")),
        "en"
    );
}

#[test]
fn get_response_backfills_autostart_and_exposes_effective_values_without_writing() {
    let dir = tempfile::tempdir().unwrap();
    update(
        dir.path(),
        &json!({"general": {"theme": "light", "scale": 115}}),
    )
    .unwrap();
    let before = fs::read(dir.path().join(FILE)).unwrap();
    let actual = runtime::response(state(dir.path()), true, 115, false);
    assert_eq!(actual["preferences"]["general"]["autostart"], true);
    assert_eq!(actual["effective"]["general"]["autostart"], true);
    assert_eq!(actual["effective"]["general"]["scale"], 115);
    assert_eq!(actual["effective"]["general"]["theme"], "light");
    assert_eq!(actual["autostart_available"], true);
    assert_eq!(fs::read(dir.path().join(FILE)).unwrap(), before);
    let preview = runtime::response(state(dir.path()), false, 100, true);
    assert_eq!(preview["autostart_available"], false);
    assert_eq!(preview["preferences"]["general"]["autostart"], false);
}

#[test]
fn updates_check_hours_is_one_of_the_offered_intervals() {
    let temp = tempfile::tempdir().unwrap();
    let folder = temp.path().join("config");
    update(&folder, &json!({"updates": {"check_hours": 4}})).unwrap();
    assert_eq!(read(&folder).unwrap()["updates"]["check_hours"], json!(4));
    for bad in [json!(6), json!("4"), json!(null)] {
        assert!(update(&folder, &json!({"updates": {"check_hours": bad}})).is_err());
    }
}

#[test]
fn updates_auto_check_is_a_boolean() {
    let dir = tempfile::tempdir().unwrap();
    let folder = dir.path().join("config");
    update(&folder, &json!({"updates": {"auto_check": false}})).unwrap();
    assert_eq!(
        read(&folder).unwrap()["updates"]["auto_check"],
        json!(false)
    );
    for bad in [
        json!({"updates": {"auto_check": "off"}}),
        json!({"updates": {"auto_check": null}}),
        json!({"updates": {"typo": true}}),
        json!({"updates": true}),
    ] {
        assert!(update(&folder, &bad).is_err(), "{bad}");
    }
    assert_eq!(
        read(&folder).unwrap()["updates"]["auto_check"],
        json!(false)
    );
}

#[test]
fn preferences_validation_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        for bad in [
            json!("not-an-object"),
            json!({"unknown": {"k": 1}}),
            json!({"updates": {"auto_check": "off"}}),
            json!({"updates": {"check_hours": 5}}),
            json!({"alerts": {"threshold": 20}}),
            json!({"isolated_cleanup": {"idle_days": 10}}),
            json!({"hints": {"decision_picker": false}}),
            json!({"onboarding": {"typo": true}}),
        ] {
            let err = update(dir.path(), &bad).unwrap_err();
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error for {bad}: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error for {bad}: {err}"
            );
        }
    });
}

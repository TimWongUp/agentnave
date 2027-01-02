use super::request::{Context, request};
use super::*;
use serde_json::json;
use std::sync::Mutex;

fn account(id: &str, dir: &Path, managed: bool) -> Account {
    Account {
        id: id.to_owned(),
        provider: PROVIDER.to_owned(),
        kind: Kind::Named,
        label: id.to_uppercase(),
        dir: dir.to_owned(),
        managed,
        shares: None,
    }
}

/// A POST to an accounts route with no host connections behind it.
fn post(root: &Path, home: &Path, path: &str, body: Value) -> (u16, Value) {
    let hosts = Mutex::new(None);
    let idle = || Ok(());
    let ctx = Context {
        root,
        home: home.to_owned(),
        hosts: &hosts,
        idle: &idle,
    };
    let reply = request(
        &ctx,
        None,
        "POST",
        path,
        Some("1"),
        body.to_string().as_bytes(),
    );
    (
        reply.status,
        serde_json::from_slice(&reply.body).unwrap_or_default(),
    )
}

#[test]
fn labels_are_short_trimmed_names_without_control_characters() {
    assert_eq!(clean_label("  工作 ").unwrap(), "工作");
    assert!(clean_label("   ").is_err());
    assert!(clean_label(&"长".repeat(41)).is_err());
    assert!(clean_label("a\u{7}b").is_err());
    assert!(clean_label(&"长".repeat(40)).is_ok());
}

#[test]
fn a_missing_file_is_no_account_and_a_broken_one_says_so() {
    let root = tempfile::tempdir().unwrap();
    assert!(read(root.path()).unwrap().is_empty());
    fs::write(
        root.path().join(FILE),
        r#"{"version": 1, "accounts": [{"id": "A b"}]}"#,
    )
    .unwrap();
    assert!(read(root.path()).unwrap_err().contains("格式错误"));
    assert_eq!(state(root.path())["accounts"], json!([]));
    assert!(state(root.path())["error"].is_string());
}

#[test]
fn creating_makes_the_folder_and_ids_are_not_given_again() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let first = create(root.path(), home.path(), "工作").unwrap();
    assert_eq!(first.id, "a1");
    assert!(first.managed && first.dir.is_dir());
    assert!(first.dir.ends_with(".agentnave-accounts/claude/a1"));
    let second = create(root.path(), home.path(), "个人").unwrap();
    assert_eq!(second.id, "a2");

    // The highest id is gone, folder and all; the next account still takes a new one.
    unbind(root.path(), "a2").unwrap();
    fs::remove_dir_all(&second.dir).unwrap();
    assert_eq!(create(root.path(), home.path(), "新").unwrap().id, "a3");
    let ids: Vec<_> = read(root.path())
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(ids, ["a1", "a3"]);
    // The saved file passes the shared check.
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    validate(&saved).unwrap();
}

#[test]
fn clean_accounts_get_a_bare_folder_per_cli_and_share_the_id_sequence() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    create(root.path(), home.path(), "工作").unwrap();
    let codex = create_clean(root.path(), home.path(), "codex", "干净 Codex", None).unwrap();
    assert_eq!((codex.id.as_str(), codex.kind), ("a2", Kind::Clean));
    assert!(codex.dir.ends_with(".agentnave-accounts/codex/a2"));
    assert_eq!(fs::read_dir(&codex.dir).unwrap().count(), 0);
    let claude = create_clean(
        root.path(),
        home.path(),
        "claude",
        "干净 Claude",
        Some("a1"),
    )
    .unwrap();
    assert_eq!(claude.id, "a3");
    // A repository under the home folder must not hand the clean Claude the usual global rules.
    let settings: Value =
        serde_json::from_slice(&fs::read(claude.dir.join("settings.json")).unwrap()).unwrap();
    let rules = real(home.path()).join(".claude");
    assert_eq!(
        settings["claudeMdExcludes"],
        json!([
            rules.join("CLAUDE.md").display().to_string(),
            rules.join("rules").join("**").display().to_string()
        ])
    );
    assert!(create_clean(root.path(), home.path(), "grok", "x", None).is_err());
    assert_eq!(
        create_clean(root.path(), home.path(), "antigravity", "agy", None).is_ok(),
        cfg!(not(windows))
    );

    // The named accounts and the clean ones stand apart on the page.
    let shown = state(root.path());
    assert_eq!(shown["accounts"].as_array().unwrap().len(), 1);
    assert_eq!(shown["clean"][0]["kind"], "clean");
    assert_eq!(shown["clean"][0]["provider"], "codex");
    assert!(shown["clean"][0].get("shares").is_none());
    assert_eq!(shown["clean"][1]["shares"], "a1");
    let named: Vec<_> = super::named(root.path())
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(named, ["a1"]);
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    validate(&saved).unwrap();
    assert!(saved["accounts"][0].get("kind").is_none());
    assert_eq!(read(root.path()).unwrap()[2].shares.as_deref(), Some("a1"));

    // The clean folder is deleted from its own CLI's managed root.
    remove::delete(&codex, home.path()).unwrap();
    assert!(!codex.dir.exists());
}

#[test]
fn a_clean_account_shares_only_a_registered_named_account_of_its_own_cli() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let work = create(root.path(), home.path(), "工作").unwrap();
    let clean = create_clean(root.path(), home.path(), "claude", "干净", None).unwrap();
    for (provider, shares) in [
        ("claude", "a9"),
        ("codex", work.id.as_str()),
        ("claude", clean.id.as_str()),
    ] {
        assert!(
            create_clean(root.path(), home.path(), provider, "x", Some(shares)).is_err(),
            "{provider} {shares}"
        );
    }
    // A refused account leaves neither a row nor a folder behind.
    assert_eq!(read(root.path()).unwrap().len(), 2);
    assert_eq!(
        fs::read_dir(managed_root(home.path(), "codex")).map_or(0, Iterator::count),
        0
    );
}

#[cfg(unix)]
#[test]
fn a_clean_account_folder_is_saved_as_its_real_absolute_path() {
    let (root, temp) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let real = fs::canonicalize(temp.path()).unwrap().join("real");
    fs::create_dir(&real).unwrap();
    // Reached through a symbolic link and a `..`, as a home folder can be written.
    std::os::unix::fs::symlink(&real, temp.path().join("link")).unwrap();
    let home = temp.path().join("link/../link");
    let made = create_clean(root.path(), &home, "claude", "干净", None).unwrap();
    let wanted = real.join(".agentnave-accounts/claude/a1");
    assert_eq!(made.dir, wanted);
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    assert_eq!(saved["accounts"][0]["dir"], wanted.display().to_string());
}

#[test]
fn an_antigravity_folder_with_a_library_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    assert!(keychain_free("antigravity", dir.path()).is_ok());
    fs::create_dir(dir.path().join("Library")).unwrap();
    assert!(keychain_free("antigravity", dir.path()).is_err());
    // Only Antigravity finds the system keychain through it.
    assert!(keychain_free("codex", dir.path()).is_ok());
}

#[test]
fn the_page_creates_a_clean_account_without_syncing_and_removes_it() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let (status, created) = post(
        root.path(),
        home.path(),
        "/app/accounts/create-clean",
        json!({"provider": "codex", "label": "干净", "shares": null}),
    );
    assert_eq!(status, 200, "{created}");
    assert!(created.get("sync").is_none());
    assert_eq!(created["state"]["clean"][0]["id"], "a1");
    assert_eq!(created["state"]["accounts"], json!([]));
    let dir = PathBuf::from(created["account"]["dir"].as_str().unwrap());
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 0);
    let bad = json!({"provider": "grok", "label": "干净"});
    assert_eq!(
        post(root.path(), home.path(), "/app/accounts/create-clean", bad).0,
        400
    );
    let bad = json!({"provider": "codex", "label": "干净", "shares": "a9"});
    assert_eq!(
        post(root.path(), home.path(), "/app/accounts/create-clean", bad).0,
        400
    );

    // Nothing was synced, so nothing is taken out: no host connection is even asked.
    let (status, removed) = post(
        root.path(),
        home.path(),
        "/app/accounts/remove",
        json!({"id": "a1", "delete_dir": true}),
    );
    assert_eq!(status, 200, "{removed}");
    assert!(removed["unsync_error"].is_null());
    assert_eq!(removed["deleted"], true);
    assert_eq!(removed["state"]["clean"], json!([]));
    assert!(!dir.exists());
}

#[test]
fn an_account_a_clean_one_shares_is_not_removed_or_unsynced() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    create(root.path(), home.path(), "工作").unwrap();
    create_clean(root.path(), home.path(), "claude", "干净", Some("a1")).unwrap();
    let (status, reply) = post(
        root.path(),
        home.path(),
        "/app/accounts/remove",
        json!({"id": "a1", "delete_dir": false}),
    );
    assert_eq!(status, 409, "{reply}");
    assert!(
        read(root.path())
            .unwrap()
            .iter()
            .any(|account| account.id == "a1")
    );
}

#[test]
fn renaming_changes_only_the_label() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let made = create(root.path(), home.path(), "工作").unwrap();
    rename(root.path(), "a1", " 公司 ").unwrap();
    let now = read(root.path()).unwrap();
    assert_eq!((now[0].id.as_str(), now[0].label.as_str()), ("a1", "公司"));
    assert_eq!(now[0].dir, made.dir);
    assert!(rename(root.path(), "a1", "").is_err());
    assert!(rename(root.path(), "zz", "x").is_err());
}

#[test]
fn only_the_folder_the_app_made_for_a_managed_account_is_deleted() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let made = create(root.path(), home.path(), "工作").unwrap();
    fs::write(made.dir.join("chat.jsonl"), "x").unwrap();
    // An external folder, or a managed id pointed elsewhere, stays.
    let outside = home.path().join("elsewhere");
    fs::create_dir_all(&outside).unwrap();
    assert!(remove::deletable(&account("a9", &outside, false), home.path()).is_err());
    assert!(remove::deletable(&account("a1", &outside, true), home.path()).is_err());
    remove::delete(&made, home.path()).unwrap();
    assert!(!made.dir.exists() && outside.is_dir());
}

#[cfg(unix)]
#[test]
fn a_managed_folder_that_is_a_link_is_not_followed() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let made = create(root.path(), home.path(), "工作").unwrap();
    let precious = home.path().join("precious");
    fs::create_dir_all(&precious).unwrap();
    fs::write(precious.join("keep"), "x").unwrap();
    fs::remove_dir_all(&made.dir).unwrap();
    std::os::unix::fs::symlink(&precious, &made.dir).unwrap();
    assert!(remove::delete(&made, home.path()).is_err());
    assert!(precious.join("keep").is_file());
}

#[test]
fn the_page_creates_renames_and_removes_accounts() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let (status, created) = post(
        root.path(),
        home.path(),
        "/app/accounts/create",
        json!({"label": "工作"}),
    );
    assert_eq!(status, 200, "{created}");
    assert_eq!(created["account"]["id"], "a1");
    assert_eq!(created["state"]["accounts"][0]["label"], "工作");
    let dir = PathBuf::from(created["account"]["dir"].as_str().unwrap());
    assert!(dir.is_dir());

    let blank = post(
        root.path(),
        home.path(),
        "/app/accounts/create",
        json!({"label": " "}),
    );
    assert_eq!(blank.0, 400);
    let (_, renamed) = post(
        root.path(),
        home.path(),
        "/app/accounts/rename",
        json!({"id": "a1", "label": "公司"}),
    );
    assert_eq!(renamed["state"]["accounts"][0]["label"], "公司");

    // A CLI's default account takes a name too, kept through other writes; an empty one takes it
    // back, and a CLI without accounts has none to name.
    let rename = |body| post(root.path(), home.path(), "/app/accounts/rename", body);
    let (status, named) = rename(json!({"id": "default", "provider": "codex", "label": " Plus "}));
    assert_eq!(status, 200, "{named}");
    assert_eq!(named["state"]["default_labels"], json!({"codex": "Plus"}));
    let (_, kept) = rename(json!({"id": "a1", "label": "工作"}));
    assert_eq!(kept["state"]["default_labels"], json!({"codex": "Plus"}));
    assert_eq!(
        super::default_label(root.path(), "codex").as_deref(),
        Some("Plus")
    );
    let (_, cleared) = rename(json!({"id": "default", "provider": "codex", "label": ""}));
    assert_eq!(cleared["state"]["default_labels"], json!({}));
    assert_eq!(
        rename(json!({"id": "default", "provider": "grok", "label": "G"})).0,
        400
    );

    // Removing only unbinds: the folder and its sign-in stay.
    let remove = |body| post(root.path(), home.path(), "/app/accounts/remove", body);
    let (status, removed) = remove(json!({"id": "a1"}));
    assert_eq!(status, 200);
    assert_eq!(removed["state"]["accounts"], json!([]));
    assert_eq!(removed["deleted"], false);
    assert!(dir.is_dir());
    assert_eq!(remove(json!({"id": "a1"})).0, 404);
}

#[test]
fn deleting_the_folder_waits_for_running_work() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let create = json!({"label": "工作"});
    let (_, created) = post(root.path(), home.path(), "/app/accounts/create", create);
    let dir = PathBuf::from(created["account"]["dir"].as_str().unwrap());
    let hosts = Mutex::new(None);
    let busy = || Err::<(), _>("还有任务在跑".to_owned());
    let ctx = Context {
        root: root.path(),
        home: home.path().to_owned(),
        hosts: &hosts,
        idle: &busy,
    };
    let body = json!({"id": "a1", "delete_dir": true}).to_string();
    let path = "/app/accounts/remove";
    let reply = request(&ctx, None, "POST", path, Some("1"), body.as_bytes());
    assert_eq!(reply.status, 409);
    // Nothing changed: still registered, folder still there.
    assert_eq!(read(root.path()).unwrap().len(), 1);
    assert!(dir.is_dir());
    let (status, removed) = post(
        root.path(),
        home.path(),
        path,
        json!({"id": "a1", "delete_dir": true}),
    );
    assert_eq!(status, 200);
    assert_eq!(removed["deleted"], true);
    assert!(!dir.exists());
}

#[test]
fn existing_external_accounts_stay_readable_renamable_and_unbind_without_deleting_their_folder() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let folder = home.path().join(".claude_personal");
    fs::create_dir_all(folder.join("projects")).unwrap();
    let doc = json!({
        "version": 1,
        "accounts": [{
            "id": "a1",
            "provider": "claude",
            "label": "个人",
            "dir": folder.display().to_string(),
            "managed": false
        }]
    });
    fs::write(root.path().join(FILE), doc.to_string()).unwrap();

    let (_, renamed) = post(
        root.path(),
        home.path(),
        "/app/accounts/rename",
        json!({"id": "a1", "label": "外部个人"}),
    );
    assert_eq!(renamed["state"]["accounts"][0]["label"], "外部个人");
    assert_eq!(renamed["state"]["accounts"][0]["managed"], false);

    // Unbinding an existing external folder never deletes it, whatever the page asks.
    let (status, _) = post(
        root.path(),
        home.path(),
        "/app/accounts/remove",
        json!({"id": "a1", "delete_dir": true}),
    );
    assert_eq!(status, 409);
    let (status, removed) = post(
        root.path(),
        home.path(),
        "/app/accounts/remove",
        json!({"id": "a1", "delete_dir": false}),
    );
    assert_eq!(status, 200);
    assert_eq!(removed["state"]["accounts"], json!([]));
    assert!(folder.is_dir());
}

#[test]
fn linking_registers_an_existing_folder_as_an_external_account() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let home = home.path();
    let default = home.join(".claude");
    let personal = home.join(".claude_personal");
    for dir in [
        &default,
        &personal,
        &home.join(".claude_work"),
        &home.join(".claude_bare"),
    ] {
        fs::create_dir_all(dir).unwrap();
    }
    // The scan wants `.claude` names with a `.claude.json` inside: a folder without one, a file
    // of that name and other names are passed over, as are the default and registered folders.
    for dir in [&default, &personal, &home.join(".claude_work")] {
        fs::write(dir.join(".claude.json"), "{}").unwrap();
    }
    fs::write(home.join(".claude.json"), "{}").unwrap();
    fs::create_dir_all(home.join(".other")).unwrap();
    fs::write(home.join(".other/.claude.json"), "{}").unwrap();
    let found = |accounts: &[Account]| link::discover(home, &default, accounts);
    assert_eq!(found(&[]), [personal.clone(), home.join(".claude_work")]);

    let work = link::link(root.path(), home, &default, " 工作 ", "~/.claude_work/").unwrap();
    assert_eq!((work.id.as_str(), work.managed), ("a1", false));
    assert_eq!(work.dir, home.join(".claude_work"));
    assert_eq!(found(&read(root.path()).unwrap()), vec![personal.clone()]);
    // A linked folder is never deleted with its account, and its id is not given again.
    assert!(remove::deletable(&work, home).is_err());
    unbind(root.path(), "a1").unwrap();
    let again = link::link(
        root.path(),
        home,
        &default,
        "个人",
        &personal.display().to_string(),
    );
    assert_eq!(again.unwrap().id, "a2");

    let refuse = |dir: &str| link::link(root.path(), home, &default, "x", dir).unwrap_err();
    assert!(refuse("~/.claude").contains("默认账号"));
    assert!(refuse("~/.claude_personal").contains("已关联"));
    assert!(refuse("~/missing").contains("不存在"));
    assert!(refuse("~/.claude_work/.claude.json").contains("不是文件夹"));
    assert!(refuse("relative/dir").contains("绝对路径"));
    assert!(link::link(root.path(), home, &default, " ", "~/.claude_work").is_err());
    let saved: Value = serde_json::from_slice(&fs::read(root.path().join(FILE)).unwrap()).unwrap();
    validate(&saved).unwrap();
}

#[test]
fn the_page_links_a_folder_and_lists_the_ones_it_can_link() {
    let (root, home) = (tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap());
    let folder = home.path().join(".claude_personal");
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join(".claude.json"), "{}").unwrap();
    let dirs = link::discover(home.path(), &home.path().join(".claude"), &[]);
    let listed = link::candidates(&dirs, None);
    assert_eq!(listed[0]["name"], ".claude_personal");
    assert_eq!(listed[0]["dir"], folder.display().to_string());
    assert!(listed[0]["state"]["error"].is_string());

    let (status, linked) = post(
        root.path(),
        home.path(),
        "/app/accounts/link",
        json!({"label": "个人", "dir": "~/.claude_personal"}),
    );
    assert_eq!(status, 200, "{linked}");
    assert_eq!(linked["account"]["managed"], false);
    assert_eq!(
        linked["state"]["accounts"][0]["dir"],
        folder.display().to_string()
    );
    let again = post(
        root.path(),
        home.path(),
        "/app/accounts/link",
        json!({"label": "再来", "dir": folder.display().to_string()}),
    );
    assert_eq!(again.0, 400);
}

#[cfg(unix)]
#[test]
fn the_sign_in_state_keeps_only_what_the_row_shows_and_reads_the_named_folder() {
    use std::os::unix::fs::PermissionsExt;
    let temp = tempfile::tempdir().unwrap();
    let cli = temp.path().join("claude");
    fs::write(
        &cli,
        "#!/bin/sh\nif [ \"$CLAUDE_CONFIG_DIR\" = \"/named\" ]; then\n\
         printf '{\"loggedIn\":true,\"authMethod\":\"claude.ai\",\"email\":\"a@b.c\",\
         \"subscriptionType\":\"max\",\"orgId\":\"secret\",\"orgName\":\"Org\"}'\n\
         else printf '{\"loggedIn\":false,\"authMethod\":\"none\"}'; exit 1; fi\n",
    )
    .unwrap();
    fs::set_permissions(&cli, fs::Permissions::from_mode(0o700)).unwrap();
    let named = auth::status_with(&cli, Some(Path::new("/named")));
    assert_eq!(
        named,
        json!({"logged_in": true, "method": "claude.ai", "email": "a@b.c",
            "plan": "max", "error": null})
    );
    let signed_out = auth::status_with(&cli, None);
    assert_eq!(signed_out["logged_in"], false);
    assert_eq!(signed_out["method"], "none");
    assert!(auth::status_with(&temp.path().join("missing"), None)["error"].is_string());
}

#[cfg(unix)]
#[test]
fn a_clean_codex_or_antigravity_account_tells_its_sign_in_state_from_its_own_folder() {
    use std::os::unix::fs::PermissionsExt;
    let temp = tempfile::tempdir().unwrap();
    let write = |name: &str, body: &str| {
        let cli = temp.path().join(name);
        fs::write(&cli, format!("#!/bin/sh\n{body}")).unwrap();
        fs::set_permissions(&cli, fs::Permissions::from_mode(0o700)).unwrap();
        cli
    };
    let codex = write(
        "codex",
        "[ \"$1 $2\" = \"login status\" ] || exit 9\n\
         if [ \"$CODEX_HOME\" = /in ]; then echo 'Logged in using ChatGPT'; \
         else echo 'Not logged in' >&2; exit 1; fi\n",
    );
    let signed_in = auth::clean_status_with("codex", &codex, Path::new("/in"));
    assert_eq!(
        signed_in,
        json!({"logged_in": true, "method": "ChatGPT", "email": null, "plan": null, "error": null})
    );
    assert_eq!(
        auth::clean_status_with("codex", &codex, Path::new("/out"))["logged_in"],
        false
    );
    // Antigravity lists its models in the account's HOME, with the sign-in kept in a file and
    // the legacy profile home dropped; anything but a sign-in request is no answer.
    let agy = write(
        "agy",
        "[ \"$1\" = models ] || exit 9\n\
         [ \"$AGY_CLI_FORCE_FILE_TOKEN_STORAGE\" = 1 ] && [ -z \"$GEMINI_HOME\" ] || exit 8\n\
         case \"$HOME\" in /in) echo 'gemini\tGemini';; /out) \
         echo 'Error: Please sign in to view available models.'; exit 1;; \
         *) echo 'network down'; exit 1;; esac\n",
    );
    assert_eq!(
        auth::clean_status_with("antigravity", &agy, Path::new("/in"))["logged_in"],
        true
    );
    assert_eq!(
        auth::clean_status_with("antigravity", &agy, Path::new("/out"))["logged_in"],
        false
    );
    assert!(auth::clean_status_with("antigravity", &agy, Path::new("/x"))["error"].is_string());
}

#[test]
fn accounts_errors_are_english_without_cjk_in_en_mode() {
    crate::preferences::general::with_test_language("en", || {
        let dir = tempfile::tempdir().unwrap();
        let errors = [
            clean_label("").unwrap_err(),
            validate(&json!({"version": 2, "accounts": []})).unwrap_err(),
            validate(&json!({"version": 1, "accounts": "bad"})).unwrap_err(),
            rename(dir.path(), "a99", "Work").unwrap_err(),
            rename_default(dir.path(), "unknown-cli", "Default").unwrap_err(),
        ];
        for err in errors {
            assert!(
                !err.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c)),
                "unexpected CJK in English error: {err}"
            );
            assert!(
                !err.chars().any(|c| "：（）「」、。！？".contains(c)),
                "unexpected Chinese punctuation in English error: {err}"
            );
        }
    });
}

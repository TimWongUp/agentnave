//! The accounts page's routes: list, sign-in state, create, link, rename, sign in and remove, for
//! named and clean accounts alike. Every write answers with the accounts as they are afterwards.
//! A named account's folder is synced like a boss; a clean account's gets only the memory block
//! and write access while a Bot runs on it (ADR-0152 §6).

use super::{Account, Kind, auth, link, remove};
use crate::hosts::Hosts;
use crate::preferences::general::text;
use crate::response::{self, Response};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use tauri::AppHandle;

/// What a request needs from the App around it.
pub(crate) struct Context<'a> {
    pub root: &'a Path,
    pub home: PathBuf,
    pub hosts: &'a Mutex<Option<Hosts>>,
    /// Whether no task or meeting runs, or why one does.
    pub idle: &'a dyn Fn() -> Result<(), String>,
}

pub(crate) fn request(
    ctx: &Context,
    app: Option<&AppHandle>,
    method: &str,
    path: &str,
    action: Option<&str>,
    body: &[u8],
) -> Response {
    let (route, query) = path.split_once('?').unwrap_or((path, ""));
    match (method, route) {
        ("GET", "/app/accounts") => Response::json(&super::state(ctx.root)),
        ("GET", "/app/accounts/status") => status(ctx, query),
        (_, "/app/accounts/create") => {
            response::post(method, action, body, |payload| create(ctx, &payload))
        }
        (_, "/app/accounts/create-clean") => {
            response::post(method, action, body, |payload| create_clean(ctx, &payload))
        }
        ("GET", "/app/accounts/discover") => discover(ctx),
        (_, "/app/accounts/link") => {
            response::post(method, action, body, |payload| link_existing(ctx, &payload))
        }
        (_, "/app/accounts/rename") => {
            response::post(method, action, body, |payload| rename(ctx, &payload))
        }
        (_, "/app/accounts/login") => {
            response::post(method, action, body, |payload| login(ctx, app, &payload))
        }
        (_, "/app/accounts/remove") => {
            response::post(method, action, body, |payload| remove(ctx, app, &payload))
        }
        _ => Response::not_found(),
    }
}

fn param<'a>(query: &'a str, name: &str) -> Option<&'a str> {
    query
        .split('&')
        .find_map(|pair| pair.strip_prefix(name)?.strip_prefix('='))
}

/// The default account's folder: the `claude` row's, which follows the environment.
fn default_dir(ctx: &Context) -> PathBuf {
    crate::hosts::default_claude_dir(ctx.hosts).unwrap_or_else(|| {
        std::env::var_os(auth::CONFIG_VARIABLE)
            .filter(|dir| !dir.is_empty())
            .map_or_else(|| ctx.home.join(".claude"), PathBuf::from)
    })
}

fn registered(ctx: &Context, id: &str) -> Result<Account, Response> {
    let accounts = super::read(ctx.root).map_err(|error| Response::error(409, &error))?;
    accounts
        .into_iter()
        .find(|account| account.id == id)
        .ok_or_else(|| Response::error(404, text("找不到这个账号", "Account not found")))
}

fn status(ctx: &Context, query: &str) -> Response {
    let state = match param(query, "id") {
        Some("default") => {
            // Only a folder the environment named is passed on; the usual one is Claude's own pick.
            let dir = default_dir(ctx);
            auth::status((dir != ctx.home.join(".claude")).then_some(dir.as_path()))
        }
        Some(id) => match registered(ctx, id) {
            Ok(account) if account.provider != super::PROVIDER => {
                auth::clean_status(&account.provider, &account.dir)
            }
            Ok(account) => auth::status(Some(&account.dir)),
            Err(reply) => return reply,
        },
        None => return Response::error(400, text("缺少账号", "Missing account")),
    };
    Response::json(&state)
}

/// The sync's outcome as the page tells it; the account is registered either way.
fn sync(ctx: &Context, id: &str) -> Value {
    match crate::hosts::sync_account(ctx.root, ctx.hosts, id) {
        Ok(message) => json!({"ok": true, "message": message}),
        Err(message) => json!({"ok": false, "message": message}),
    }
}

fn create(ctx: &Context, payload: &Value) -> Response {
    let label = payload["label"].as_str().unwrap_or_default();
    let account = match super::create(ctx.root, &ctx.home, label) {
        Ok(account) => account,
        Err(error) => return Response::error(400, &error),
    };
    let sync = sync(ctx, &account.id);
    Response::json(&json!({
        "account": account.value(), "sync": sync, "state": super::state(ctx.root)
    }))
}

/// A clean account gets its folder and nothing else: no connection, orchestration rules or Skill;
/// the memory block follows once a Bot runs on it. `shares` is the account whose quota it spends;
/// left out or `null`, the CLI's default account.
fn create_clean(ctx: &Context, payload: &Value) -> Response {
    let provider = payload["provider"].as_str().unwrap_or_default();
    let label = payload["label"].as_str().unwrap_or_default();
    let shares = match &payload["shares"] {
        Value::Null => None,
        Value::String(id) => Some(id.as_str()),
        _ => {
            return Response::error(
                400,
                text(
                    "共用额度的账号需为账号 ID",
                    "The quota-sharing account must be an account ID",
                ),
            );
        }
    };
    match super::create_clean(ctx.root, &ctx.home, provider, label, shares) {
        Ok(account) => {
            log_memory_failures(crate::memory::clean::sync(ctx.root, &ctx.home, &[]));
            Response::json(&json!({
                "account": account.value(), "state": super::state(ctx.root)
            }))
        }
        Err(error) => Response::error(400, &error),
    }
}

fn log_memory_failures(failures: Vec<Value>) {
    for failure in failures {
        eprintln!("Failed to sync memory block for isolated environment: {failure}");
    }
}

/// The folders a scan of the home folder finds that can be linked, with their sign-in states.
fn discover(ctx: &Context) -> Response {
    let accounts = match super::read(ctx.root) {
        Ok(accounts) => accounts,
        Err(error) => return Response::error(409, &error),
    };
    let dirs = link::discover(&ctx.home, &default_dir(ctx), &accounts);
    Response::json(
        &json!({"candidates": link::candidates(&dirs, auth::program(super::PROVIDER).as_deref())}),
    )
}

fn link_existing(ctx: &Context, payload: &Value) -> Response {
    let label = payload["label"].as_str().unwrap_or_default();
    let dir = payload["dir"].as_str().unwrap_or_default();
    let account = match link::link(ctx.root, &ctx.home, &default_dir(ctx), label, dir) {
        Ok(account) => account,
        Err(error) => return Response::error(400, &error),
    };
    let sync = sync(ctx, &account.id);
    Response::json(&json!({
        "account": account.value(), "sync": sync, "state": super::state(ctx.root)
    }))
}

fn rename(ctx: &Context, payload: &Value) -> Response {
    let id = payload["id"].as_str().unwrap_or_default();
    let label = payload["label"].as_str().unwrap_or_default();
    let renamed = if id == "default" {
        let provider = payload["provider"].as_str().unwrap_or(super::PROVIDER);
        super::rename_default(ctx.root, provider, label)
    } else {
        super::rename(ctx.root, id, label).map(drop)
    };
    match renamed {
        Ok(()) => Response::json(&json!({"state": super::state(ctx.root)})),
        Err(error) => Response::error(400, &error),
    }
}

fn login(ctx: &Context, app: Option<&AppHandle>, payload: &Value) -> Response {
    let Some(app) = app else {
        return Response::error(500, text("无法打开终端", "Failed to open terminal"));
    };
    let id = payload["id"].as_str().unwrap_or_default();
    let account = if id == "default" {
        None
    } else {
        match registered(ctx, id) {
            Ok(account) => Some(account),
            Err(reply) => return reply,
        }
    };
    let provider = account
        .as_ref()
        .map_or(super::PROVIDER, |account| account.provider.as_str());
    let Some(program) = auth::program(provider) else {
        return Response::error(400, text("这个 CLI 没有安装", "This CLI is not installed"));
    };
    // A clean account's sign-in starts in its own folder, away from the user's files.
    let cwd = match &account {
        Some(account) if account.kind == Kind::Clean => &account.dir,
        _ => &ctx.home,
    };
    let target = crate::terminal::LoginTarget {
        account: account
            .as_ref()
            .map_or("default", |account| account.id.as_str()),
        provider,
        dir: account.as_ref().map(|account| account.dir.as_path()),
        cwd,
    };
    let size = (payload["cols"].as_u64(), payload["rows"].as_u64());
    match crate::terminal::open_login(app, &target, &program, size) {
        Ok(session) => Response::json(&json!({"session": session})),
        Err(error) => Response::error(500, &error),
    }
}

fn remove(ctx: &Context, app: Option<&AppHandle>, payload: &Value) -> Response {
    let account = match registered(ctx, payload["id"].as_str().unwrap_or_default()) {
        Ok(account) => account,
        Err(reply) => return reply,
    };
    // A clean account sharing this one's quota would name an account that is gone; nothing is
    // touched until that is settled.
    let shared = super::read(ctx.root).map(|all| {
        all.iter()
            .any(|other| other.shares.as_deref() == Some(account.id.as_str()))
    });
    match shared {
        Ok(true) => {
            return Response::error(
                409,
                text(
                    "有干净账号与这个账号共用额度，先删除那些干净账号",
                    "Isolated environments share quota with this account; remove them first",
                ),
            );
        }
        Ok(false) => {}
        Err(error) => return Response::error(500, &error),
    }
    let delete = payload["delete_dir"].as_bool().unwrap_or(false);
    if delete {
        // Everything that could still be using the folder is checked before anything changes.
        if let Err(error) = remove::deletable(&account, &ctx.home).and_then(|()| (ctx.idle)()) {
            return Response::error(409, &error);
        }
        if app.is_some_and(|app| crate::terminal::account_in_use(app, &account.id)) {
            return Response::error(
                409,
                text(
                    "这个账号还有打开的终端，关闭后才能删除目录",
                    "This account still has an open terminal; close it before deleting the directory",
                ),
            );
        }
    }
    // The connection leaves the folder while the account still names it; a folder that cannot be
    // cleaned does not keep the account from being unbound.
    // A clean account only ever got the memory block and write access, which leave it here.
    let named = account.kind == Kind::Named;
    let unsync = named
        .then(|| crate::hosts::unsync_account(ctx.root, ctx.hosts, &account.id).err())
        .flatten();
    log_memory_failures(crate::memory::clean::clear_account(
        &account, ctx.root, &ctx.home,
    ));
    if let Err(error) = super::unbind(ctx.root, &account.id) {
        return Response::error(500, &error);
    }
    if named {
        crate::hosts::resync_after_unbind(ctx.root, ctx.hosts, &account.id, &account.dir);
    }
    let deleted = delete.then(|| remove::delete(&account, &ctx.home));
    Response::json(&json!({
        "state": super::state(ctx.root),
        "deleted": deleted.as_ref().is_some_and(Result::is_ok),
        "delete_error": deleted.and_then(Result::err),
        "unsync_error": unsync,
    }))
}

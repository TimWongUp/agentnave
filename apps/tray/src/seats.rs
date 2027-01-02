//! seats.json (ADR-0155): who picks the seats, the random-candidates switch, which groups of the
//! role catalog are on, and the one seat table every mode dispatches from. Only the App writes it;
//! the Python service reads it on every call. The checks here mirror the service's, so a file this
//! module writes is one the service accepts.
//!
//! A card is a kind, a role and one seat per difficulty: a group of the role catalog has the fixed
//! ids `{seat_prefix}-{difficulty}`, a card of the user's own (`custom`) random ids, and an image
//! card one seat without a difficulty: the first keeps `image-generator`, added ones take random
//! ids. A turned-off group keeps its seats.
//!
//! When the App first runs this version it writes the file for a new user and resets the other
//! settings that go with it (`prepare`); the older decision-seats.json and the seat fields of
//! orchestration.json are neither read nor written after that, so an older App still finds them.

use crate::data_files::write_atomic;
use crate::orchestration_roles::{
    self as roles, CUSTOM_KIND, IMAGE_KIND, MAX_SEATS, object, trim_text, validate_seat_cards,
    validate_seat_metadata,
};
use crate::preferences::general::text;
use crate::providers::PROVIDERS;
use serde_json::{Map, Value, json};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

pub(crate) const FILE: &str = "seats.json";
/// The id the first image card keeps; image cards added later take random ids.
pub(crate) const IMAGE_ID: &str = "image-generator";
/// `boss` names a seat itself; `decision` leaves `seat="auto"` to the decision model.
pub(crate) const PICKERS: [&str; 2] = ["boss", "decision"];
pub(crate) const DEFAULT_PICKER: &str = "boss";
const TOP_FIELDS: [&str; 5] = [
    "version",
    "picker",
    "random_candidates",
    "enabled_roles",
    "seats",
];
const SEAT_FIELDS: [&str; 14] = [
    "id",
    "kind",
    "role",
    "description",
    "provider",
    "account",
    "acp_profile",
    "model",
    "effort",
    "fast",
    "weight",
    "fallbacks",
    "access",
    "difficulty",
];

fn prefix_of(kind: &str) -> Option<&'static str> {
    roles::catalog()
        .as_array()?
        .iter()
        .find(|role| role["group"] == kind)
        .and_then(|role| role["seat_prefix"].as_str())
}

/// Whether an id names a group seat, `image-generator`, `auto` or a review role: a card of the
/// user's own may not take one, and an image card only `image-generator`.
pub(crate) fn reserved(id: &str) -> bool {
    let fixed = roles::catalog()
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|role| role["seat_prefix"].as_str())
        .any(|prefix| {
            id.strip_prefix(prefix)
                .and_then(|rest| rest.strip_prefix('-'))
                .is_some_and(|level| roles::DIFFICULTIES.contains(&level))
        });
    fixed || id == IMAGE_ID || id == "auto" || crate::review_slots::is_reserved_id(id)
}

fn validate_seat(seat: &Value, what: &str) -> Result<(), String> {
    let fields = object(seat, what)?;
    if let Some(key) = fields
        .keys()
        .find(|key| !SEAT_FIELDS.contains(&key.as_str()))
    {
        return Err(text(
            &format!("{what} 含未知字段 {key}"),
            &format!("{what} contains unknown field {key}"),
        )
        .to_owned());
    }
    validate_seat_metadata(fields, what)?;
    let str_field = |key: &str| fields.get(key).and_then(Value::as_str);
    let id = str_field("id").unwrap_or_default();
    let kind = str_field("kind").unwrap_or_default();
    match kind {
        IMAGE_KIND if id != IMAGE_ID && reserved(id) => {
            return Err(text(
                &format!("{what} 的标识与分组工位或评审角色重名"),
                &format!("{what} ID conflicts with a group seat or review role"),
            )
            .to_owned());
        }
        CUSTOM_KIND if reserved(id) => {
            return Err(text(
                &format!("{what} 的标识与分组工位、生图工位或评审角色重名"),
                &format!("{what} ID conflicts with a group seat, image seat, or review role"),
            )
            .to_owned());
        }
        IMAGE_KIND | CUSTOM_KIND => {}
        group => {
            let wanted = prefix_of(group)
                .map(|prefix| format!("{prefix}-{}", str_field("difficulty").unwrap_or_default()));
            if wanted.as_deref() != Some(id) {
                return Err(text(
                    &format!("{what} 是分组工位，标识必须为分组前缀加难度"),
                    &format!(
                        "{what} is a group seat; its ID must be the group prefix plus difficulty"
                    ),
                )
                .to_owned());
            }
        }
    }
    if !str_field("provider").is_some_and(|provider| PROVIDERS.contains(&provider)) {
        return Err(text(
            &format!("{what} 的 CLI 不受支持"),
            &format!("{what} uses an unsupported CLI"),
        )
        .to_owned());
    }
    if !str_field("model").is_some_and(|model| !model.trim().is_empty()) {
        return Err(text(
            &format!("{what} 缺少模型"),
            &format!("{what} is missing a model"),
        )
        .to_owned());
    }
    if fields
        .get("effort")
        .is_some_and(|effort| !effort.is_string())
    {
        return Err(text(
            &format!("{what} 的 effort 必须为字符串"),
            &format!("{what}.effort must be a string"),
        )
        .to_owned());
    }
    crate::members::validate_fast(fields, what)?;
    crate::members::validate_acp_profile(fields, what)?;
    crate::members::validate_account(fields, what)?;
    // An image seat keeps its order even while candidates are drawn at random.
    let weighted = kind != IMAGE_KIND;
    crate::members::validate_weight(fields, what, weighted)?;
    crate::members::validate_fallbacks(fields, what, weighted)
}

/// seats.json: `{"version": 1, "picker"?: "boss" | "decision", "random_candidates"?: bool,
/// "enabled_roles"?: [group], "seats"?: [{id, kind, role, description, provider, account?, model,
/// effort?, fast?, fallbacks?, access, difficulty?}]}`. A missing `picker` is `boss`, a missing
/// `enabled_roles` the catalog's default groups.
pub fn validate(document: &Value) -> Result<(), String> {
    let top = object(document, FILE)?;
    if let Some(key) = top.keys().find(|key| !TOP_FIELDS.contains(&key.as_str())) {
        return Err(text(
            &format!("{FILE} 含未知字段 {key}"),
            &format!("{FILE} contains unknown field {key}"),
        )
        .to_owned());
    }
    if document["version"].as_u64() != Some(1) {
        return Err(text(
            &format!("{FILE} 的 version 必须为 1"),
            &format!("{FILE} version must be 1"),
        )
        .to_owned());
    }
    if top.get("picker").is_some_and(|picker| {
        !picker
            .as_str()
            .is_some_and(|picker| PICKERS.contains(&picker))
    }) {
        return Err(text(
            "picker 必须为 boss 或 decision",
            "picker must be boss or decision",
        )
        .into());
    }
    if top
        .get("random_candidates")
        .is_some_and(|value| !value.is_boolean())
    {
        return Err(text(
            "random_candidates 必须为布尔值",
            "random_candidates must be a boolean",
        )
        .into());
    }
    // The service reads a missing list as a new user's groups, never null.
    if top.get("enabled_roles").is_some_and(Value::is_null) {
        return Err(text("enabled_roles 必须为数组", "enabled_roles must be an array").into());
    }
    roles::enabled_groups(document)?;
    let seats = match top.get("seats") {
        None => &Vec::new(),
        Some(seats) => seats
            .as_array()
            .ok_or_else(|| text("seats 必须为数组", "seats must be an array"))?,
    };
    if seats.len() > MAX_SEATS {
        return Err(text(
            &format!("工位最多 {MAX_SEATS} 个"),
            &format!("At most {MAX_SEATS} seats are allowed"),
        )
        .to_owned());
    }
    for (index, seat) in seats.iter().enumerate() {
        validate_seat(seat, &format!("seats[{index}]"))?;
    }
    validate_seat_cards(seats)
}

/// The document as the page sends it, made ready to save: roles trimmed, as the service does, and
/// every weight of 1 left out.
pub fn normalize(document: &mut Value) {
    for seat in document
        .get_mut("seats")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        if let Some(role) = seat
            .get("role")
            .and_then(Value::as_str)
            .map(|role| trim_text(role).to_owned())
        {
            seat["role"] = json!(role);
        }
        let Some(fields) = seat.as_object_mut() else {
            continue;
        };
        crate::members::drop_default_weight(fields);
        for fallback in fields
            .get_mut("fallbacks")
            .and_then(Value::as_array_mut)
            .into_iter()
            .flatten()
            .filter_map(Value::as_object_mut)
        {
            crate::members::drop_default_weight(fallback);
        }
    }
}

/// What a new user starts with: the boss picks, no random candidates, the catalog's default
/// groups on and no seats.
pub fn new_user() -> Value {
    json!({
        "version": 1,
        "picker": DEFAULT_PICKER,
        "random_candidates": false,
        "enabled_roles": roles::enabled_groups(&json!({})).unwrap_or_default(),
        "seats": [],
    })
}

/// Whether this version already ran here: the file is written once, on its first start.
pub fn exists(root: &Path) -> bool {
    fs::symlink_metadata(root.join(FILE)).is_ok()
}

fn read_file(root: &Path, preview: bool) -> Result<Option<Value>, String> {
    let content = match fs::read(root.join(FILE)) {
        Ok(content) => content,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(text(
                &format!("无法读取 {FILE}：{error}"),
                &format!("Failed to read {FILE}: {error}"),
            )
            .to_owned());
        }
    };
    let mut document = serde_json::from_slice(&content).map_err(|error| {
        text(
            &format!("{FILE} 损坏：{error}"),
            &format!("{FILE} is corrupted: {error}"),
        )
        .to_owned()
    })?;
    if preview {
        convert_groups(&mut document, false);
    }
    crate::retired_providers::seats(&mut document);
    validate(&document).map_err(|error| {
        text(
            &format!("{FILE} 格式错误：{error}"),
            &format!("{FILE} has an invalid format: {error}"),
        )
        .to_owned()
    })?;
    Ok(Some(document))
}

/// The saved table, or a new user's while there is none (a preview build that never wrote it, or
/// a start-up that could not).
pub fn read(root: &Path) -> Result<Value, String> {
    read_as(root, crate::PREVIEW)
}

pub(crate) fn read_as(root: &Path, preview: bool) -> Result<Value, String> {
    Ok(read_file(root, preview)?.unwrap_or_else(new_user))
}

pub fn save(root: &Path, document: &Value) -> Result<(), String> {
    validate(document)?;
    write_atomic(root, FILE, document)
}

pub fn picker(document: &Value) -> &'static str {
    if document["picker"] == "decision" {
        "decision"
    } else {
        DEFAULT_PICKER
    }
}

/// Whether the decision model picks the seats; a broken file is the boss picking.
pub fn decision_picks(root: &Path) -> bool {
    read(root).is_ok_and(|document| picker(&document) == "decision")
}

/// The seats offered for dispatch, in file order: every custom and image seat, and the seats of
/// the groups turned on. A turned-off group's seats stay in the file but are not offered.
pub fn offered(document: &Value) -> Vec<&Value> {
    let enabled = roles::enabled_groups(document).unwrap_or_default();
    document["seats"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|seat| {
            let kind = seat["kind"].as_str().unwrap_or_default();
            matches!(kind, CUSTOM_KIND | IMAGE_KIND) || enabled.contains(&kind)
        })
        .collect()
}

/// The orchestration settings as the rules see them: the seat fields of orchestration.json (left
/// for an older App) give way to this table's groups, image seats (`image_generation`, a list kept
/// only while there is one) and picker. A table that cannot be read is a new user's.
pub(crate) fn rules_view(orchestration: &Value, seats: &Value) -> Value {
    let mut document = orchestration.clone();
    let Some(top) = document.as_object_mut() else {
        return document;
    };
    for group in roles::legacy_groups() {
        top.remove(group);
    }
    top.remove("image_generation");
    top.insert(
        "enabled_roles".into(),
        json!(roles::enabled_groups(seats).unwrap_or_default()),
    );
    top.insert("picker".into(), json!(picker(seats)));
    let images: Vec<Value> = seats["seats"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|seat| seat["kind"] == IMAGE_KIND)
        .cloned()
        .collect();
    if !images.is_empty() {
        top.insert("image_generation".into(), json!(images));
    }
    for seat in seats["seats"].as_array().into_iter().flatten() {
        let kind = seat["kind"].as_str().unwrap_or_default();
        if roles::group_access(kind).is_some()
            && let Some(difficulty) = seat["difficulty"].as_str()
        {
            let group = top
                .entry(kind.to_owned())
                .or_insert_with(|| Value::Object(Map::new()));
            group[difficulty] = seat.clone();
        }
    }
    document
}

pub(crate) fn with_seats(orchestration: &Value, root: &Path) -> Value {
    rules_view(orchestration, &read(root).unwrap_or_else(|_| new_user()))
}

/// What the first run of this version changes in orchestration.json: the decision model's mode is
/// now split work with the decision model picking, and the dispatch switches start as a new user's.
/// The seat fields stay for an older App. Returns whether anything changed.
pub(crate) fn migrate_orchestration(document: &mut Value) -> bool {
    let Some(top) = document.as_object_mut() else {
        return false;
    };
    let mut changed = false;
    if top.get("preset").and_then(Value::as_str) == Some("decision") {
        top.insert("preset".into(), json!("split"));
        changed = true;
    }
    for key in ["apps", "effective_apps"] {
        for mode in top
            .get_mut(key)
            .and_then(Value::as_object_mut)
            .into_iter()
            .flat_map(|apps| apps.values_mut())
        {
            if mode == "decision" {
                *mode = json!("split");
                changed = true;
            }
        }
    }
    for key in ["decision_options", "split_options"] {
        changed |= top.remove(key).is_some();
    }
    changed
}

/// The first run of this version: copy the decision model, move the decision mode to split work,
/// reset the dispatch switches and the dream's seat, and last write a new user's seat table, which
/// marks the run done. A step that fails leaves the table unwritten, so the next start tries again.
fn migrate(root: &Path) -> Result<(), String> {
    if fs::symlink_metadata(root.join(crate::decision_model::FILE)).is_err()
        && crate::data_files::read_to_migrate(root, crate::decision_model::LEGACY_FILE)?.is_some()
        && let Some(model) = crate::decision_model::legacy(root)
    {
        crate::decision_model::save(root, &model)?;
    }
    if let Some(mut document) = crate::data_files::read_to_migrate(root, "orchestration.json")?
        && migrate_orchestration(&mut document)
    {
        write_atomic(root, "orchestration.json", &document)?;
    }
    crate::dream::forget_seat(root)?;
    save(root, &new_user())
}

fn old_group(kind: &Value) -> Option<&'static Value> {
    let kind = kind.as_str()?;
    roles::presets().iter().find(|entry| entry["group"] == kind)
}

/// Keep the original JSON, including every candidate and its options. Only the old group
/// discriminator, generated group ids and, where a custom card already has its name, the name
/// change: the seats of one old group stay one card under a name no other custom card has.
/// T3 already uses random ids in normal use.
pub(crate) fn convert_groups(document: &mut Value, t3: bool) -> bool {
    let mut changed = false;
    if !t3
        && let Some(enabled) = document
            .get_mut("enabled_roles")
            .and_then(Value::as_array_mut)
    {
        let before = enabled.len();
        enabled.retain(|kind| old_group(kind).is_none());
        changed = before != enabled.len();
    }
    let Some(seats) = document.get_mut("seats").and_then(Value::as_array_mut) else {
        return changed;
    };
    let mut taken: HashSet<String> = seats
        .iter()
        .filter(|seat| seat["kind"] == CUSTOM_KIND)
        .filter_map(|seat| seat["role"].as_str())
        .map(|role| trim_text(role).to_owned())
        .collect();
    let mut names: HashMap<(String, String), String> = HashMap::new();
    for seat in seats {
        let Some(entry) = old_group(&seat["kind"]) else {
            continue;
        };
        let prefix = entry["seat_prefix"].as_str().expect("legacy seat prefix");
        if roles::DIFFICULTIES
            .iter()
            .any(|level| seat["id"] == format!("{prefix}-{level}"))
        {
            // A random key per process keeps repeated preview reads stable without writing ids.
            use std::hash::{BuildHasher, RandomState};
            use std::sync::LazyLock;
            static KEY: LazyLock<RandomState> = LazyLock::new(RandomState::new);
            let random = KEY.hash_one(&seat["id"]);
            let tag = if t3 { "t3" } else { "s" };
            seat["id"] = json!(format!("{tag}-{random:016x}"));
        }
        let role = trim_text(seat["role"].as_str().unwrap_or_default()).to_owned();
        let kind = seat["kind"].as_str().unwrap_or_default().to_owned();
        let name = names
            .entry((kind, role.clone()))
            .or_insert_with(|| free_name(&role, &mut taken))
            .clone();
        if name != role {
            seat["role"] = json!(name);
        }
        seat["kind"] = json!(CUSTOM_KIND);
        changed = true;
    }
    changed
}

/// `role`, or when a custom card already has it, `role（专项）` and then a number, cut to fit.
fn free_name(role: &str, taken: &mut HashSet<String>) -> String {
    let mut number = 1;
    let mut name = role.to_owned();
    while taken.contains(&name) {
        let suffix = if number == 1 {
            text("（专项）", " (Specialty)").to_owned()
        } else {
            text(
                &format!("（专项{number}）"),
                &format!(" (Specialty {number})"),
            )
            .to_owned()
        };
        let room = roles::ROLE_MAX_CHARS.saturating_sub(suffix.chars().count());
        name = format!("{}{suffix}", role.chars().take(room).collect::<String>());
        number += 1;
    }
    taken.insert(name.clone());
    name
}

/// Converts one table on its own, checked as it will be read (retired CLIs dropped), so a table
/// that cannot be converted leaves the other one and the first run to go ahead.
fn migrate_table(root: &Path, file: &str) -> Result<(), String> {
    let Some(mut document) = crate::data_files::read_to_migrate(root, file)? else {
        return Ok(());
    };
    let t3 = file == crate::t3_seats::FILE;
    if !convert_groups(&mut document, t3) {
        return Ok(());
    }
    if t3 {
        crate::t3_seats::validate(&document)?;
    } else {
        let mut readable = document.clone();
        crate::retired_providers::seats(&mut readable);
        validate(&readable)?;
    }
    write_atomic(root, file, &document)
}

fn migrate_groups(root: &Path) {
    for file in [FILE, crate::t3_seats::FILE] {
        if let Err(error) = migrate_table(root, file) {
            eprintln!("Failed to migrate specialty seats in {file}: {error}");
        }
    }
}

/// Run once at start-up, before any rules are written; a preview build only reads what this would
/// write.
pub fn prepare(root: &Path) {
    prepare_as(root, crate::PREVIEW);
}

pub(crate) fn prepare_as(root: &Path, preview: bool) {
    if preview {
        return;
    }
    migrate_groups(root);
    if exists(root) {
        return;
    }
    if let Err(error) = migrate(root) {
        eprintln!("Failed to migrate seat settings: {error}");
    }
}

#[cfg(test)]
mod tests;

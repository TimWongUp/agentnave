//! A bot's team (ADR-0144 §8): whom it may dispatch to. Members are other bots or AgentNave's own
//! seats; bots never run in T3 Code, so `t3-seats.json` is never read here.
use super::store::StoreError;
use super::{BotConfig, BotTeamMember, TeamTargetKind, short, trim};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::path::Path;

/// AgentNave's non-T3 seats a team may name, in this order: the user's own seats
/// (`decision-seats.json`), the review slots, then the fixed seats of `orchestration.json`.
/// The first entry wins when an id repeats; an unreadable file contributes nothing.
pub(crate) fn available_seats(root: &Path) -> Vec<Value> {
    let mut seats = Vec::new();
    if let Ok(Some(document)) = crate::decision_seats::read(root) {
        for seat in document["seats"].as_array().into_iter().flatten() {
            let id = seat["id"].as_str().unwrap_or_default();
            let role = seat["role"].as_str().filter(|role| !role.is_empty());
            let difficulty = seat["difficulty"].as_str().filter(|diff| !diff.is_empty());
            let label = match (role, difficulty) {
                (Some(role), Some(diff)) => format!("{role} · {diff}"),
                (Some(role), None) => role.to_owned(),
                (None, _) => id.to_owned(),
            };
            seats.push(json!({
                "id": id,
                "label": label,
                "description": seat["description"],
                "provider": seat["provider"],
                "model": seat["model"],
                "access": seat["access"],
                "source": "decision",
            }));
        }
    }
    let review = crate::review_slots::local_slots(root);
    for slot in crate::review_slots::slots()
        .as_array()
        .into_iter()
        .flatten()
    {
        let id = slot["id"].as_str().unwrap_or_default();
        let Some(seat) = review.get(id) else { continue };
        seats.push(json!({
            "id": id,
            "label": slot["name_zh"],
            "description": slot["hint_zh"],
            "provider": seat["provider"],
            "model": seat["model"],
            "source": "review",
        }));
    }
    if let Ok(document) = crate::members::read_orchestration(root) {
        let enabled = crate::orchestration_roles::enabled_groups(&document).unwrap_or_default();
        for role in crate::orchestration_roles::catalog()
            .as_array()
            .into_iter()
            .flatten()
        {
            let (Some(group), Some(prefix)) =
                (role["group"].as_str(), role["seat_prefix"].as_str())
            else {
                continue;
            };
            if !enabled.contains(&group) {
                continue;
            }
            for difficulty in crate::orchestration_roles::DIFFICULTIES {
                let seat = &document[group][difficulty];
                if !seat.is_object() {
                    continue;
                }
                seats.push(json!({
                    "id": format!("{prefix}-{difficulty}"),
                    "label": format!("{} · {difficulty}", role["name_zh"].as_str().unwrap_or(group)),
                    "description": role["scope_zh"],
                    "provider": seat["provider"],
                    "model": seat["model"],
                    "access": role["access"],
                    "source": "orchestration",
                }));
            }
        }
        let image = &document["image_generation"];
        if image.is_object() {
            seats.push(json!({
                "id": "image-generator",
                "label": "生图",
                "description": Value::Null,
                "provider": image["provider"],
                "model": image["model"],
                "access": "write",
                "source": "orchestration",
            }));
        }
    }
    let mut seen = HashSet::new();
    seats.retain(|seat| {
        seat["id"]
            .as_str()
            .is_some_and(|id| !id.is_empty() && seen.insert(id.to_owned()))
    });
    seats
}

/// The `team` of a save request, trimmed; missing or null is an empty team.
pub(crate) fn parse(payload: &Value) -> Result<Vec<BotTeamMember>, StoreError> {
    let items = match payload.get("team") {
        None | Some(Value::Null) => return Ok(Vec::new()),
        Some(Value::Array(items)) => items,
        Some(_) => return Err(StoreError::bad_request("team 必须为数组")),
    };
    if items.len() > 32 {
        return Err(StoreError::bad_request("团队名单最多 32 项"));
    }
    let mut team = Vec::with_capacity(items.len());
    let mut seen = HashSet::new();
    for item in items {
        let kind: TeamTargetKind = serde_json::from_value(item["kind"].clone())
            .map_err(|_| StoreError::bad_request("团队成员 kind 仅支持 bot 或 seat"))?;
        let id = item["id"]
            .as_str()
            .map(trim)
            .filter(|id| !id.is_empty())
            .ok_or_else(|| StoreError::bad_request("团队成员缺少 id"))?
            .to_owned();
        let description = match item.get("description") {
            None | Some(Value::Null) => None,
            Some(Value::String(text)) if trim(text).is_empty() => None,
            Some(Value::String(text)) if short(text, 200) => Some(trim(text).to_owned()),
            Some(Value::String(_)) => {
                return Err(StoreError::bad_request("团队成员简介需为 1–200 个字符"));
            }
            Some(_) => return Err(StoreError::bad_request("团队成员简介必须为字符串")),
        };
        if !seen.insert((kind, id.clone())) {
            return Err(StoreError::bad_request(format!(
                "团队成员 {}:{id} 重复",
                kind.as_str()
            )));
        }
        team.push(BotTeamMember {
            kind,
            id,
            description,
        });
    }
    Ok(team)
}

/// Every member must exist: a bot in `bots` other than the one being saved (`own` holds its
/// new id and, on a rename, its old one), a seat among `seats`.
pub(crate) fn check(
    team: &[BotTeamMember],
    own: &[&str],
    bots: &[BotConfig],
    seats: &[Value],
) -> Result<(), StoreError> {
    for member in team {
        let id = member.id.as_str();
        match member.kind {
            TeamTargetKind::Bot if own.contains(&id) => {
                return Err(StoreError::bad_request("团队名单不能包含自己"));
            }
            TeamTargetKind::Bot if id == super::STEWARD_BOT_ID => {
                return Err(StoreError::bad_request("团队名单不能包含总管"));
            }
            TeamTargetKind::Bot if !bots.iter().any(|bot| bot.id == id) => {
                return Err(StoreError::bad_request(format!(
                    "找不到团队成员 Bot `{id}`"
                )));
            }
            TeamTargetKind::Seat if !seats.iter().any(|seat| seat["id"] == id) => {
                return Err(StoreError::bad_request(format!(
                    "团队成员工位 `{id}` 不是 AgentNave 已配置的工位"
                )));
            }
            _ => {}
        }
    }
    Ok(())
}

/// Points other bots' members at a renamed bot's new id.
pub(crate) fn rename(bots: &mut [BotConfig], from: &str, to: &str) {
    for member in bots.iter_mut().flat_map(|bot| bot.team.iter_mut()) {
        if member.kind == TeamTargetKind::Bot && member.id == from {
            to.clone_into(&mut member.id);
        }
    }
}

/// Removes a deleted bot from every team.
pub(crate) fn forget(bots: &mut [BotConfig], id: &str) {
    for bot in bots {
        bot.team
            .retain(|member| member.kind != TeamTargetKind::Bot || member.id != id);
    }
}

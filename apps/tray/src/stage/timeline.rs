//! Read-only, per-task projection. A file cursor never versions the SQLite snapshot.
use super::{array, text};
use serde_json::{Value, json};

pub(crate) fn snapshot(task: &Value) -> Value {
    let status = text(task, "status");
    let steers: Vec<_> = array(task, "steers")
        .map(|s| {
            json!({
                "steer_id": s["steer_id"], "sent_at": s["sent_at"], "message": s["message"],
                "delivery_status": s["delivery_status"], "reason": s["reason"]
            })
        })
        .collect();
    // Keep native tool inputs and private audit fields out of the timeline, including on replay.
    let prompts: Vec<_> = array(task, "prompts")
        .map(|p| {
            let answer = &p["answer"];
            let questions: Vec<_> = array(p, "questions")
                .filter_map(|q| q["question"].as_str())
                .map(|question| json!({"question": question}))
                .collect();
            let answers: serde_json::Map<_, _> = answer["answers"]
                .as_object().into_iter().flatten()
                .filter(|(_, v)| v.is_string())
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect();
            json!({"prompt_id": p["prompt_id"], "kind": p["kind"], "created_at": p["created_at"],
            "status": p["status"], "tool_name": p["tool_name"], "questions": questions,
            "answer": {"actor": answer["actor"], "decision": answer["decision"], "message": answer["message"],
                       "answers": answers, "answered_at": answer["answered_at"]}})
        })
        .collect();
    let settled = !matches!(status, "running" | "pending");
    json!({"status":status, "turn_index":task["turn_index"].as_u64().unwrap_or(1),
        "dispatch":{"text": task["prompt"], "at":task["time"]},
        "steers": steers, "prompts": prompts, "phase":task["swarm_phase"],
        "pending_asks":task["swarm_pending_asks"],
        "final": settled.then(|| json!({"output":task["output"], "error":task["error"],
            "truncated":task["output_truncated"], "body_locator":task["output_locator"],
            "full_chars":task["output_chars"]}))})
}

/// Only forward v1 fields for the requested task. Never reflect a malformed line into the page.
pub(crate) fn event(line: &[u8], cid: &str, tid: &str) -> Option<Value> {
    let mut row: Value = serde_json::from_slice(line).ok()?;
    if row["v"] != 1
        || row["conversation_id"] != cid
        || row["task_id"] != tid
        || row["seq"].as_u64()? == 0
        || row["turn_index"].as_u64()? == 0
        || !matches!(
            text(&row, "op"),
            "start" | "append" | "finish" | "update" | "point"
        )
        || !matches!(
            text(&row, "state"),
            "" | "running"
                | "waiting"
                | "succeeded"
                | "failed"
                | "cancelled"
                | "interrupted"
                | "unknown"
        )
        || ["at", "item_id", "provider"]
            .iter()
            .any(|k| text(&row, k).is_empty())
    {
        return None;
    }
    let fields: &[&str] = match text(&row, "kind") {
        "assistant" => &["text"],
        "thinking" => &["duration_ms"],
        "tool" => &["name", "category", "duration_ms", "exit_code"],
        "file" => &["action", "path", "additions", "deletions"],
        "plan" => &["title"],
        "phase" => &["phase", "pending_asks"],
        "usage" => &["scope", "input_tokens", "output_tokens", "total_tokens"],
        "error" => &["code"],
        "gap" => &["reason"],
        _ => return None,
    };
    row["data"].as_object_mut()?.retain(|k, v| {
        fields.contains(&k.as_str())
            && match k.as_str() {
                "exit_code" => v.is_i64(),
                "duration_ms" | "additions" | "deletions" | "pending_asks" | "input_tokens"
                | "output_tokens" | "total_tokens" => v.is_u64(),
                _ => v.is_string(),
            }
    });
    row.as_object_mut()?.retain(|k, _| {
        matches!(
            k.as_str(),
            "v" | "conversation_id"
                | "task_id"
                | "seq"
                | "turn_index"
                | "at"
                | "provider"
                | "kind"
                | "item_id"
                | "op"
                | "state"
                | "data"
        )
    });
    Some(row)
}

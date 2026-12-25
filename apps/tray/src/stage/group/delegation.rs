//! Bot dispatch trees (ADR-0144 §8): the lineage a task carries, its messages' source, and one
//! node per invocation however many turns a wake-up added.
use super::*;

/// One invocation of a dispatch tree, merged over its turns.
pub(in crate::stage) struct Delegation {
    /// (start, turn order) of the first and latest turn: turns saved in the same instant
    /// still order by their turn number, whatever order they arrive in.
    first: (i64, Turn),
    last: (i64, Turn),
    end: i64,
    turns: u64,
    provider: String,
    model: String,
    pub(super) value: Value,
}

/// The lineage a task carries, attached to its messages; None for a task without one.
pub(super) fn lineage(task: &Value) -> Option<Value> {
    opt_text(task, "invocation_id")?;
    Some(json!({
        "invocation_id": task["invocation_id"],
        "parent_invocation_id": task["parent_invocation_id"],
        "root_invocation_id": task["root_invocation_id"],
        "dispatched_by": task["dispatched_by"],
        "depth": task["delegation_depth"],
        "source_result_ids": source_ids(task),
        "bot": task["bot"],
        "seat": task["seat"],
        "access": task["access"],
    }))
}

fn source_ids(task: &Value) -> Vec<&str> {
    array(task, "source_result_ids")
        .filter_map(Value::as_str)
        .collect()
}

/// A task a bot dispatched speaks as that bot, not as boss.
pub(super) fn delegator(task: &Value) -> Option<Value> {
    let by = opt_text(task, "dispatched_by")?;
    Some(
        json!({"role": "delegator", "provider": "", "model": "", "label": by,
        "handle": format!("@{by}")}),
    )
}

/// A turn's order within its invocation: its turn number (saved from the second turn on, so
/// none is the first), then its place in the task list for records older than turn numbers.
pub(super) type Turn = (i64, i64);

pub(super) fn turn_order(task: &Value, index: usize) -> Turn {
    (
        task["turn_index"].as_i64().unwrap_or(1),
        i64::try_from(index).unwrap_or(i64::MAX),
    )
}

/// A room seat's run that may dispatch: the depth-1 root its delegated children name.
pub(in crate::stage) struct RoomRun<'a> {
    pub invocation: &'a str,
    pub seat: &'a Value,
    pub message: &'a str,
    pub desk: &'a str,
    pub started: Option<i64>,
    pub time: &'a str,
    pub status: &'a str,
    pub output: &'a str,
}

/// The lineage a room seat's message carries: it is the root of its own dispatch tree.
pub(in crate::stage) fn room_lineage(invocation: &str, seat: &Value) -> Value {
    json!({
        "invocation_id": invocation,
        "parent_invocation_id": Value::Null,
        "root_invocation_id": invocation,
        "dispatched_by": Value::Null,
        "depth": 1,
        "source_result_ids": [],
        "bot": seat["bot"],
        "seat": Value::Null,
        "access": seat["access"],
    })
}

impl Group {
    pub(in crate::stage) fn record_room_delegation(&mut self, item: &Item, run: &RoomRun<'_>) {
        let ended = timestamp(run.time).unwrap_or_default();
        let started = run.started.unwrap_or(ended).min(ended);
        let seat = run.seat;
        let output = run.output;
        let status = run.status;
        self.delegations.insert(
            run.invocation.to_owned(),
            Delegation {
                first: (started, (0, 0)),
                last: (started, (0, 0)),
                end: ended,
                turns: 1,
                provider: text(seat, "provider").to_owned(),
                model: model(seat).to_owned(),
                value: json!({
                    "invocation_id": run.invocation,
                    "parent_invocation_id": Value::Null,
                    "root_invocation_id": run.invocation,
                    "dispatched_by": Value::Null,
                    "depth": 1,
                    "kind": "bot",
                    "target": opt_text(seat, "bot").unwrap_or_else(|| text(seat, "id").to_owned()),
                    "label": desk_role(seat).unwrap_or_else(|| text(seat, "id").to_owned()),
                    "source_result_ids": [],
                    "time": iso(started),
                    "conversation": item.id,
                    "message": run.message,
                    "message_id": Value::Null,
                    "prompt_preview": Value::Null,
                    "status": status,
                    "desk": run.desk,
                    "access": seat["access"],
                    "isolation_branch": Value::Null,
                    "output_preview": if output.is_empty() && matches!(status, "running" | "pending") {
                        Value::Null
                    } else {
                        json!(line(status, output, ""))
                    },
                    "error": Value::Null,
                }),
            },
        );
    }

    pub(super) fn record_delegation(
        &mut self,
        item: &Item,
        task: &Value,
        (prompt_id, order): (&str, Turn),
        raw_start: &str,
        (desk, time, status): (&str, &str, &str),
        name: Option<&str>,
    ) {
        let Some(invocation) = opt_text(task, "invocation_id") else {
            return;
        };
        let started = timestamp(raw_start).unwrap_or_default();
        let ended = timestamp(time).unwrap_or(started);
        let key = (started, order);
        let (kind, target) = match opt_text(task, "bot") {
            Some(bot) => ("bot", bot),
            None => (
                "seat",
                opt_text(task, "seat")
                    .or_else(|| desk_role(task))
                    .unwrap_or_default(),
            ),
        };
        let node = self
            .delegations
            .entry(invocation.clone())
            .or_insert_with(|| Delegation {
                first: (i64::MAX, (i64::MAX, i64::MAX)),
                last: (i64::MIN, (i64::MIN, i64::MIN)),
                end: i64::MIN,
                turns: 0,
                provider: String::new(),
                model: String::new(),
                value: json!({
                    "invocation_id": invocation,
                    "parent_invocation_id": task["parent_invocation_id"],
                    "root_invocation_id": task["root_invocation_id"],
                    "dispatched_by": task["dispatched_by"],
                    "depth": task["delegation_depth"],
                    "swarm_role": Value::Null,
                    "kind": kind,
                    "target": target,
                    "label": name.unwrap_or_else(|| model(task)),
                    "source_result_ids": [],
                }),
            });
        if !text(task, "prompt").is_empty() {
            node.turns += 1;
        }
        node.end = node.end.max(ended);
        let value = &mut node.value;
        if let Some(role) = opt_text(task, "swarm_role") {
            value["swarm_role"] = json!(role);
        }
        // The first turn is the dispatch itself; later turns are wake-ups with results.
        if key < node.first {
            node.first = key;
            value["time"] = json!(raw_start);
            value["conversation"] = json!(item.id);
            value["message"] = json!(prompt_id);
            value["message_id"] = task["message_id"].clone();
            value["prompt_preview"] = json!(line("succeeded", text(task, "prompt"), ""));
        }
        let mut sources: Vec<Value> = value["source_result_ids"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        for id in source_ids(task) {
            if !sources.iter().any(|known| known == id) {
                sources.push(json!(id));
            }
        }
        value["source_result_ids"] = json!(sources);
        if key >= node.last {
            node.last = key;
            node.provider = text(task, "provider").to_owned();
            node.model = model(task).to_owned();
            value["status"] = json!(status);
            value["desk"] = json!(desk);
            value["access"] = task["access"].clone();
            value["isolation_branch"] = opt_text(task, "isolation_branch")
                .map_or(Value::Null, |b| {
                    json!(b.strip_prefix("refs/heads/").unwrap_or(&b))
                });
            let output = text(task, "output");
            value["output_preview"] =
                if output.is_empty() && matches!(status, "running" | "pending") {
                    Value::Null
                } else {
                    json!(line(status, output, text(task, "error")))
                };
            value["error"] = opt_text(task, "error").map_or(Value::Null, |e| json!(e));
        }
    }

    /// The nodes of every dispatch tree in this workspace, oldest first: each dispatched task,
    /// plus each task that dispatched one.
    pub(in crate::stage) fn delegations(&self) -> Vec<Value> {
        let parents: BTreeSet<&str> = self
            .delegations
            .values()
            .flat_map(|node| {
                ["parent_invocation_id", "root_invocation_id"]
                    .into_iter()
                    .filter_map(|key| node.value[key].as_str())
            })
            .collect();
        let mut nodes: Vec<_> = self
            .delegations
            .iter()
            .filter(|(id, node)| {
                node.value["parent_invocation_id"].is_string() || parents.contains(id.as_str())
            })
            .map(|(_, node)| node)
            .collect();
        nodes.sort_by_key(|node| node.first);
        nodes
            .into_iter()
            .map(|node| {
                let mut value = node.value.clone();
                value["turns"] = json!(node.turns);
                value["elapsed_ms"] = json!(node.end.saturating_sub(node.first.0).max(0) / 1000);
                value
            })
            .collect()
    }

    /// A delegated prompt takes its dispatcher's face and desk once the dispatcher is known.
    pub(super) fn name_delegators(&mut self) {
        for message in &mut self.messages {
            if message["speaker"]["role"] != "delegator" {
                continue;
            }
            let Some(parent) = message["delegation"]["parent_invocation_id"]
                .as_str()
                .and_then(|id| self.delegations.get(id))
            else {
                continue;
            };
            let speaker = &mut message["speaker"];
            speaker["provider"] = json!(parent.provider);
            speaker["model"] = json!(parent.model);
            speaker["desk"] = parent.value["desk"].clone();
        }
    }
}

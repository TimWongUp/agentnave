//! Saved task prompts and results projected as private messages.
use super::delegation::{delegator, lineage, turn_order};
use super::*;
use crate::data::body::{Field, project};

struct TaskMessage<'a> {
    id: &'a str,
    desk: &'a str,
    time: &'a str,
    status: &'a str,
    message_id: Option<&'a str>,
    delegation: Option<&'a Value>,
    // What the dispatch is for: its role, else the title its boss wrote.
    name: Option<String>,
    // What it is about: that title, else its prompt's first line.
    title: Option<String>,
}

/// One line of a title, short enough for a list.
fn clipped(title: &str) -> String {
    const LIMIT: usize = 80;
    let mut chars = title.trim().chars();
    let mut kept: String = chars.by_ref().take(LIMIT).collect();
    if chars.next().is_some() {
        kept.push('…');
    }
    kept
}

impl Group {
    /// The title a desk without a role goes by. Renaming the agent rewrites its first
    /// conversation's title, which then names the agent and not what this desk is for; a title that
    /// is a prompt's whole first line is the service's, like one cut from it.
    fn dispatch_title<'a>(&self, snapshot: &'a Snapshot) -> Option<&'a str> {
        let names_agent = self.renamed
            && self
                .first_title
                .as_ref()
                .is_some_and(|(_, _, id)| *id == snapshot.item.id);
        chosen_title(snapshot).filter(|title| {
            !names_agent
                && !array(&snapshot.view["director"], "tasks").any(|task| {
                    let line = text(task, "prompt").trim().lines().next();
                    line.is_some_and(|line| line.trim() == *title)
                })
        })
    }

    pub(in crate::stage) fn tasks(&mut self, snapshot: &Snapshot) {
        let item = &snapshot.item;
        let title = self.dispatch_title(snapshot);
        let prompt_line = |task: &Value| -> Option<String> {
            let lines: Vec<&str> = text(task, "prompt")
                .lines()
                .map(str::trim)
                .filter(|l| !l.is_empty())
                .collect();
            lines
                .iter()
                .find(|l| l.chars().count() > 6)
                .or_else(|| lines.first())
                .map(|s| (*s).to_owned())
        };
        let mut first_title_by_desk: HashMap<String, String> = HashMap::new();
        for (index, task) in array(&snapshot.view["director"], "tasks").enumerate() {
            let task_id = task["id"]
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| index.to_string());
            let id = format!("{}:task:{task_id}", item.id);
            let raw_start = text(task, "time");
            let start = event_time(raw_start, &item.updated);
            let time = timestamp(raw_start)
                .map(|start| {
                    iso(start.saturating_add(
                        task["elapsed_ms"]
                            .as_i64()
                            .unwrap_or(0)
                            .saturating_mul(1000),
                    ))
                })
                .unwrap_or_else(|| start.clone());
            let status = member_status(text(task, "status"));
            let provider = text(task, "provider");
            let desk = task_desk(&item.id, task, &task_id);
            let desk_ref = (!provider.is_empty()).then_some(desk.as_str());
            let message_id = opt_text(task, "message_id");
            let delegation = lineage(task);
            let message = TaskMessage {
                id: &id,
                desk: &desk,
                time: &time,
                status,
                message_id: message_id.as_deref(),
                delegation: delegation.as_ref(),
                name: desk_role(task).or_else(|| title.map(str::to_owned)),
                title: title.map(str::to_owned).or_else(|| prompt_line(task)),
            };
            self.observe_task_desk(item, task, &task_id, raw_start, &message);
            self.record_delegation(
                item,
                task,
                (&format!("{id}:prompt"), turn_order(task, index)),
                raw_start,
                (&desk, &time, status),
                message.name.as_deref(),
            );
            self.task_approvals(item, task, &id, &desk, &time);
            // A run's closing record (it ended while waiting on its children) has no prompt.
            if self.include_messages
                && let Some(prompt) = task["prompt"].as_str().filter(|p| !p.is_empty())
            {
                let who = delegator(task).unwrap_or_else(|| {
                    manager_speaker(task, item.host.as_deref(), self.manager_label())
                });
                let mut msg = Self::message(
                    format!("{id}:prompt"),
                    &start,
                    &item.id,
                    "prompt",
                    who,
                    prompt,
                );
                if let Some(delegation) = &delegation {
                    msg["delegation"] = delegation.clone();
                }
                route_to(&mut msg, vec![recipient(&desk, task)]);
                annotate(
                    &mut msg,
                    "private",
                    desk_thread(&desk),
                    desk_ref,
                    message_id.as_deref(),
                    None,
                );
                let forwards: Vec<_> = array(task, "forward")
                    .filter_map(Value::as_str)
                    .map(|id| json!({"message_id": id, "source": ""}))
                    .collect();
                if !forwards.is_empty() {
                    msg["forwards"] = json!(forwards);
                }
                if let Some(branch) = opt_text(task, "isolation_branch") {
                    msg["isolation_branch"] =
                        json!(branch.strip_prefix("refs/heads/").unwrap_or(&branch));
                }
                let turn_index = task["turn_index"].as_u64().unwrap_or(1);
                let seen_desk_title = first_title_by_desk.get(&desk).cloned();
                let resumed = turn_index > 1 || seen_desk_title.is_some();
                if seen_desk_title.is_none() {
                    let seed = if index == 0 {
                        title.map(str::to_owned).or_else(|| prompt_line(task))
                    } else {
                        prompt_line(task)
                    };
                    if let Some(seed) = seed
                        && !seed.is_empty()
                    {
                        first_title_by_desk.insert(desk.clone(), seed);
                    }
                }
                msg["task_id"] = json!(task_id);
                msg["turn_index"] = json!(turn_index);
                if resumed {
                    let orig = seen_desk_title.or_else(|| title.map(str::to_owned));
                    if let Some(orig) = orig
                        && !orig.is_empty()
                    {
                        msg["task_title"] = json!(orig);
                    }
                }
                project(&mut msg, task, Field::Prompt);
                self.messages.push(msg);
            }
            if self.include_messages {
                self.task_steers(item, task, &message, &start);
            }
            self.member(
                snapshot,
                (&desk, task),
                status,
                text(task, "output"),
                text(task, "error"),
                &time,
            );
            self.task_result(item, task, &message);
        }
    }
    fn task_steers(&mut self, item: &Item, task: &Value, message: &TaskMessage<'_>, start: &str) {
        let TaskMessage { id, desk, .. } = *message;
        for steer in array(task, "steers") {
            let Some(steer_id) = opt_text(steer, "steer_id") else {
                continue;
            };
            // A late ACK updates delivery in place, never the original send time or thread.
            let mut msg = Self::message(
                format!("{id}:steer:{steer_id}"),
                &event_time(text(steer, "sent_at"), start),
                &item.id,
                "steer",
                manager_speaker(task, item.host.as_deref(), self.manager_label()),
                text(steer, "message"),
            );
            msg["status"] = json!(text(steer, "delivery_status"));
            msg["detail"] = json!(text(steer, "reason"));
            msg["reply_to"] = json!(format!("{id}:prompt"));
            route_to(&mut msg, vec![recipient(desk, task)]);
            annotate(
                &mut msg,
                "private",
                desk_thread(desk),
                Some(desk),
                None,
                None,
            );
            self.messages.push(msg);
        }
    }

    fn observe_task_desk(
        &mut self,
        item: &Item,
        task: &Value,
        task_id: &str,
        raw_start: &str,
        message: &TaskMessage<'_>,
    ) {
        let TaskMessage {
            desk, time, status, ..
        } = *message;
        let provider = text(task, "provider");
        if !provider.is_empty() {
            let entry = self.desks.entry(desk.to_owned()).or_insert_with(|| Desk {
                key: desk.to_owned(),
                provider: provider.to_owned(),
                ..Desk::default()
            });
            let started = timestamp(raw_start);
            let started_at = started.unwrap_or_default();
            entry.label(
                started_at,
                text(task, "model"),
                opt_text(task, "effort"),
                task["fast"] == true,
                message.name.clone(),
            );
            if entry.labelled == Some(started_at) {
                entry.task = message.title.as_deref().map(clipped);
                entry.bot = opt_text(task, "bot");
                entry.invocation = opt_text(task, "invocation_id");
                entry.account = account_of(task);
            }
            entry.identify(started_at, &task["identity"]);
            entry.briefed(started, text(task, "prompt"));
            entry.seen(started_at);
            entry.prompt(started);
            entry.declare(started_at, opt_text(task, "access"));
            entry.observe(timestamp(time).unwrap_or_default(), status);
            entry.reported(timestamp(time).unwrap_or_default(), task);
            if active(status) {
                entry
                    .activities
                    .push(json!({"kind": "private", "status": status, "conversation": item.id}));
            }
            entry.tasks += 1;
            if desk.starts_with("thread:") {
                entry.aliases.push(format!("task:{}:{task_id}", item.id));
            }
            if status == "running" {
                entry.running += 1;
                entry.asking += array(task, "prompts")
                    .filter(|prompt| prompt["status"] == "pending")
                    .count();
            }
        }
    }
    fn task_result(&mut self, item: &Item, task: &Value, message: &TaskMessage<'_>) {
        let TaskMessage {
            id,
            desk,
            time,
            status,
            message_id,
            delegation,
            ..
        } = *message;
        let desk_ref = (!text(task, "provider").is_empty()).then_some(desk);
        if self.include_messages && status != "running" && status != "pending" {
            let who = member_speaker(task);
            // Failed calls can still contain a useful native answer; keep it beside the
            // failure notice now that chat is the App's only history reader.
            if !matches!(status, "succeeded" | "review") && !text(task, "output").is_empty() {
                let mut output = Self::message(
                    format!("{id}:output"),
                    time,
                    &item.id,
                    "reply",
                    who.clone(),
                    text(task, "output"),
                );
                output["status"] = json!(status);
                output["task_id"] = task["id"].clone();
                output["turn_index"] = json!(task["turn_index"].as_u64().unwrap_or(1));
                if let Some(delegation) = delegation {
                    output["delegation"] = delegation.clone();
                }
                annotate(
                    &mut output,
                    "private",
                    desk_thread(desk),
                    desk_ref,
                    message_id,
                    None,
                );
                project(&mut output, task, Field::Output);
                self.messages.push(output);
            }
            let body = if status == "succeeded" {
                text(task, "output").to_owned()
            } else if status == "review" {
                crate::preferences::general::text(
                    "待审核，请在主管对话中决定",
                    "Awaiting review; decide in the Supervisor conversation",
                )
                .into()
            } else {
                failure(status).into()
            };
            let mut msg = Self::message(
                format!("{id}:result"),
                time,
                &item.id,
                if status == "succeeded" {
                    "reply"
                } else {
                    "notice"
                },
                who,
                &body,
            );
            msg["status"] = json!(status);
            msg["detail"] = json!(text(task, "error"));
            msg["task_id"] = task["id"].clone();
            msg["turn_index"] = json!(task["turn_index"].as_u64().unwrap_or(1));
            if let Some(delegation) = delegation {
                msg["delegation"] = delegation.clone();
            }
            annotate(
                &mut msg,
                "private",
                desk_thread(desk),
                desk_ref,
                message_id,
                None,
            );
            if status == "succeeded" {
                project(&mut msg, task, Field::Output);
            }
            self.messages.push(msg);
        }
    }
}

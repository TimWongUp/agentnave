//! A desk in the office: one native session and what its calls have shown.
use super::*;

/// Microseconds, as in `timestamp`; the same half hour after which an idle desk reads as resting.
pub(super) const FAILURE_SETTLES_AFTER: i64 = 30 * 60 * 1_000_000;

/// A failure nobody needs to act on stops standing out once the office has moved on from it.
pub(super) fn failure_settled_status(status: &str, now: i64, last_activity: Option<i64>) -> bool {
    matches!(status, "failed" | "unknown")
        && last_activity.is_some_and(|last| now - last > FAILURE_SETTLES_AFTER)
}

/// A desk seen in one workspace: one native session (a private thread or a show seat), with
/// the labels of its latest call and its history.
#[derive(Default)]
pub(super) struct Desk {
    pub(super) key: String,
    // The room a seat desk belongs to; None for a private thread.
    pub(super) room: Option<String>,
    pub(super) provider: String,
    pub(super) model: String,
    pub(super) effort: Option<String>,
    // The latest call was started with the CLI's fast mode on.
    pub(super) fast: bool,
    // What the latest call is for; a private call without a role goes by its dispatch's title.
    pub(super) role: Option<String>,
    // The opening line of the first brief it was given, for a desk without a role.
    pub(super) brief: Option<(i64, String)>,
    // What the latest call is about: the title its boss gave the dispatch, else its prompt's first line.
    pub(super) task: Option<String>,
    // The specialist's stable id when the latest call was a specialist's; its name is `role`.
    pub(super) bot: Option<String>,
    pub(super) labelled: Option<i64>,
    // The service's name for this desk now; null on a view it has not rebuilt yet.
    pub(super) identity: Value,
    pub(super) identified: Option<i64>,
    pub(super) first: Option<i64>,
    pub(super) last: Option<i64>,
    pub(super) prompted: Option<i64>,
    pub(super) latest: Option<(i64, String)>,
    pub(super) active: bool,
    pub(super) tasks: usize,
    pub(super) running: usize,
    pub(super) activities: Vec<Value>,
    // A thread desk's earlier `task:` keys, from before its tasks had a native session.
    pub(super) aliases: Vec<String>,
    pub(super) reported: Option<(i64, String)>,
    // The latest declared access tier; the server records declarations without enforcing them.
    pub(super) access: Option<(i64, String)>,
    // The latest private call's invocation, which places the desk in a swarm.
    pub(super) invocation: Option<String>,
    // The account the latest private call ran on, as `account_of` gives it.
    pub(super) account: Value,
    // Prompts its running calls are waiting on.
    pub(super) asking: usize,
}

impl Desk {
    /// Model and role follow the desk's latest call; a resumed thread may relabel it.
    pub(super) fn label(
        &mut self,
        at: i64,
        model: &str,
        effort: Option<String>,
        fast: bool,
        role: Option<String>,
    ) {
        if self.labelled.is_none_or(|old| at >= old) {
            self.labelled = Some(at);
            self.model = model.to_owned();
            self.effort = effort;
            self.fast = fast;
            self.role = role;
        }
    }

    /// A private desk goes by the name of its latest call.
    pub(super) fn identify(&mut self, at: i64, identity: &Value) {
        if self.identified.is_none_or(|old| at >= old) {
            self.identified = Some(at);
            self.identity = identity.clone();
        }
    }

    /// The first call with a prompt says what the desk is for; later ones only carry on. One
    /// without a time gives way to any with one, and what the service wakes a lead with is no brief.
    pub(super) fn briefed(&mut self, at: Option<i64>, prompt: &str) {
        const LIMIT: usize = 200;
        let at = at.unwrap_or(i64::MAX);
        let woken = prompt
            .lines()
            .nth(1)
            .is_some_and(|line| line.starts_with("<swarm_updates>"));
        if woken || self.brief.as_ref().is_some_and(|(old, _)| at >= *old) {
            return;
        }
        let Some(line) = prompt
            .lines()
            .map(str::trim)
            .find(|line| !line.starts_with("```") && line.chars().any(char::is_alphanumeric))
        else {
            return;
        };
        let mut chars = line.chars();
        let mut kept: String = chars.by_ref().take(LIMIT).collect();
        if chars.next().is_some() {
            kept.push('…');
        }
        self.brief = Some((at, kept));
    }

    pub(super) fn declare(&mut self, at: i64, access: Option<String>) {
        if let Some(access) = access
            && self.access.as_ref().is_none_or(|(old_at, _)| at >= *old_at)
        {
            self.access = Some((at, access));
        }
    }

    pub(super) fn seen(&mut self, at: i64) {
        self.first = Some(self.first.map_or(at, |first| first.min(at)));
        self.last = Some(self.last.map_or(at, |last| last.max(at)));
    }

    pub(super) fn prompt(&mut self, at: Option<i64>) {
        if let Some(at) = at {
            self.prompted = Some(self.prompted.map_or(at, |old| old.max(at)));
        }
    }

    pub(super) fn prompted(&self) -> Option<i64> {
        self.prompted.or(self.last)
    }

    pub(super) fn observe(&mut self, at: i64, status: &str) {
        self.seen(at);
        let status = member_status(status);
        if active(status) {
            self.active = true;
        } else if self.latest.as_ref().is_none_or(|(old, _)| at >= *old) {
            self.latest = Some((at, status.to_owned()));
        }
    }

    pub(super) fn seat(&mut self, at: i64, status: &str, meeting: Option<(&str, &str)>) {
        self.observe(at, status);
        let status = member_status(status);
        if let Some((room, seat)) = meeting
            && active(status)
        {
            self.activities
                .push(json!({"kind": "meeting", "room": room, "seat": seat, "status": status}));
        }
    }

    pub(super) fn reported(&mut self, at: i64, identity: &Value) {
        if let Some(model) = opt_text(identity, "reported_model")
            && self.reported.as_ref().is_none_or(|(old, _)| at >= *old)
        {
            self.reported = Some((at, model));
        }
    }

    /// The model the CLI reported for the latest call, unless a newer call has yet to report.
    fn reported_model(&self) -> Option<&str> {
        let (at, model) = self.reported.as_ref()?;
        (self.model.is_empty() || self.labelled.is_none_or(|labelled| *at >= labelled))
            .then_some(model.as_str())
    }

    /// What the desk's figure is drawn from: the reported model, else the requested one, else
    /// the CLI's own default. The default only dresses the figure, it never names the member.
    pub(super) fn art_model(&self) -> String {
        if let Some(model) = self.reported_model() {
            model.to_owned()
        } else if !self.model.is_empty() {
            self.model.clone()
        } else {
            crate::detect::cached_native(&self.provider).unwrap_or_default()
        }
    }

    pub(super) fn status(&self) -> &'static str {
        if self.active {
            "running"
        } else {
            match &self.latest {
                Some((_, status)) if status == "pending" => "pending",
                // Ended without a result the service saw (a restart cut it off): not a failure.
                Some((_, status)) if status == "interrupted" => "unknown",
                Some((_, status)) if urgency(status) == 1 => "failed",
                _ => "idle",
            }
        }
    }

    /// What the panel says about the desk's latest task; it started at `last_prompted`.
    pub(super) fn task(&self) -> Value {
        let result = self.latest.as_ref().filter(|_| !self.active);
        json!({"title": self.task, "result": result.map(|(_, status)| status)})
    }

    /// A failure nobody needs to act on stops standing out once the office has moved on from it.
    pub(super) fn failure_settled(&self, now: i64, last_activity: Option<i64>) -> bool {
        failure_settled_status(self.status(), now, last_activity)
    }

    pub(super) fn value(&self) -> Value {
        let status = self.status();
        let meeting = self
            .activities
            .iter()
            .rev()
            .find(|a| a["kind"] == "meeting")
            .map(|a| json!({"room": a["room"], "seat": a["seat"], "status": a["status"]}))
            .unwrap_or_else(
                || json!({"room": Value::Null, "seat": Value::Null, "status": Value::Null}),
            );
        json!({
            "key": self.key,
            "kind": if self.room.is_some() { "seat" } else { "task" },
            "room": self.room,
            "provider": self.provider,
            "model": self.model,
            "effort": self.effort,
            "fast": self.fast,
            "role": self.role,
            "brief": self.brief.as_ref().map(|(_, line)| line),
            "bot": self.bot,
            "access": self.access.as_ref().map(|(_, access)| access),
            "identity": self.identity,
            "account": self.account,
            "art_model": self.art_model(),
            "activities": self.activities.iter().rev().collect::<Vec<_>>(),
            "first_seen": iso(self.first.unwrap_or_default()),
            "last_active": iso(self.last.unwrap_or_default()),
            "last_prompted": iso(self.prompted().unwrap_or_default()),
            "status": status,
            "private": {"tasks": self.tasks, "running": self.running},
            "aliases": self.aliases,
            "meeting": meeting,
        })
    }
}

use super::*;

mod delegation;
mod swarm;
mod tasks;

pub(super) use delegation::{Delegation, RoomRun, room_lineage};

/// Full figures a meeting shows at most (`CROWD_SEATS` in `ui/office-gears.js`); the rest are a number.
const MEETING_FIGURES: usize = 3;

impl Group {
    pub(super) fn new(id: String) -> Self {
        Self {
            color: color(&id),
            id,
            latest_end: None,
            host: None,
            handoff: Handoff::default(),
            app: None,
            cli_title: None,
            boss_effort: None,
            renamed: false,
            created: String::new(),
            created_at: None,
            updated: String::new(),
            at: i64::MIN,
            title: String::new(),
            first_title: None,
            first_id: None,
            first_prompt: None,
            origin: None,
            project_name: None,
            project: None,
            live: false,
            status: "idle",
            conversations: Vec::new(),
            members: BTreeMap::new(),
            desks: BTreeMap::new(),
            rooms: Vec::new(),
            messages: Vec::new(),
            typing: BTreeMap::new(),
            sources: Vec::new(),
            include_messages: false,
            isolated: Vec::new(),
            handoff_to: Vec::new(),
            handoff_from: Vec::new(),
            handoff_links: Vec::new(),
            delegations: BTreeMap::new(),
        }
    }
    /// A workspace a boss opened by handing over: only that boss, no desks or conversations yet.
    pub(super) fn only_boss(id: String, handoff: &Handoff) -> Self {
        let mut group = Self::new(id);
        group.host.clone_from(&handoff.host);
        group.title = handoff.title.clone().unwrap_or_default();
        group.project_name = handoff.cwd.as_deref().and_then(project_name);
        group.origin = handoff
            .cwd
            .clone()
            .map(|cwd| (i64::MIN, String::new(), 0, cwd));
        if let Some(released) = &handoff.released {
            group.updated.clone_from(released);
            group.at = timestamp(released).unwrap_or_default();
            group.consider_created(released);
        }
        group
    }
    pub(super) fn created_time(&self) -> &str {
        if self.created.is_empty() {
            &self.updated
        } else {
            &self.created
        }
    }
    fn consider_created(&mut self, raw: &str) {
        let Some(at) = timestamp(raw) else {
            return;
        };
        if self.created_at.is_none_or(|known| at < known) {
            self.created_at = Some(at);
            self.created = raw.to_owned();
        }
    }
    fn record_snapshot_created(&mut self, snapshot: &Snapshot) {
        let director = &snapshot.view["director"];
        self.consider_created(text(director, "created"));
        if snapshot.item.mode == "task" {
            for task in array(director, "tasks") {
                self.consider_created(text(task, "time"));
            }
        } else {
            for key in ["messages", "instructions", "private_messages"] {
                for entry in array(director, key) {
                    self.consider_created(text(entry, "time"));
                }
            }
            for seat in array(&director["round"], "seats") {
                self.consider_created(text(seat, "finished"));
            }
        }
        self.consider_created(&snapshot.item.updated);
    }
    pub(super) fn manager_label(&self) -> &str {
        boss_label(self.host.as_deref(), self.app)
    }
    /// The name shown for this agent everywhere: the user's own in the App, else the one the
    /// user gave in the CLI, else the CLI's own, else the title the boss dispatched with (or the
    /// first prompt, which is what an untitled dispatch is named by).
    pub(super) fn display_title(&self) -> &str {
        let cli = |custom: bool| {
            self.cli_title
                .as_ref()
                .filter(|title| title.custom == custom)
                .map(|title| title.text.as_str())
        };
        match cli(true).or_else(|| cli(false)) {
            Some(named) if !self.renamed => named,
            _ => &self.title,
        }
    }

    pub(super) fn header(&self) -> Value {
        let host = match &self.handoff.host {
            Some(host) if self.handoff.changed => Some(host.as_str()),
            _ => self.host.as_deref(),
        };
        let app = boss_name(host, self.app).0;
        let previous = self
            .handoff
            .previous_host
            .as_deref()
            .map(|host| boss_label(Some(host), None))
            .unwrap_or_else(|| crate::preferences::general::text("这个工作区", "this workspace"));
        let label = boss_label(host, self.app);
        let handoff = if self.handoff.pending {
            Some("pending")
        } else {
            self.handoff.changed.then_some("changed")
        };
        let took_over = (handoff == Some("changed")).then(|| {
            crate::preferences::general::text(
                &format!("{label} 接手了 {previous}"),
                &format!("{label} took over from {previous}"),
            )
            .to_owned()
        });
        // A workspace handed on again keeps its former boss while it waits for the next one.
        let previous_host = self
            .handoff
            .previous_host
            .as_deref()
            .filter(|_| self.handoff.changed);
        let project = self
            .project
            .as_ref()
            .filter(|p| p.key != crate::projects::OTHER);
        json!({"group": self.id, "host": host, "app": app, "label": label, "label_code": boss_label_code(host, self.app), "handoff": handoff,
            "boss_effort": self.boss_effort,
            "cli_session": crate::git_pr::is_cli_boss(host, self.app),
            "took_over": took_over, "previous_host": previous_host,
            "previous_label": previous_host.map(|_| previous),
            "previous_label_code": previous_host.and_then(|h| boss_label_code(Some(h), None)),
            "handoff_to": self.handoff_to, "handoff_from": self.handoff_from,
            "project": self.project_name, "title": self.title,
            "display_title": self.display_title(),
            "cli_title": self.cli_title.as_ref().map(|title| &title.text),
            "cli_title_custom": self.cli_title.as_ref().is_some_and(|title| title.custom),
            "title_id": self.first_title.as_ref().map(|(_, _, id)| id)
                .or(self.first_id.as_ref().map(|(_, id)| id)),
            "color": self.color, "live": self.live, "status": self.status, "updated": self.updated,
            "isolated_count": self.isolated.len(),
            "project_key": project.map_or(crate::projects::OTHER, |p| p.key.as_str()),
            "project_label": project.map(|p| &p.label), "project_path": project.map(|p| &p.path),
            "boss_key": format!("{}|{}", host.unwrap_or_default(), label)})
    }
    pub(super) fn members(&self) -> Vec<Value> {
        let mut members: Vec<_> = self.members.values().collect();
        members.sort_by_key(|m| {
            (
                !active(text(&m.value, "status")),
                Reverse(m.at),
                text(&m.value, "key"),
            )
        });
        members.into_iter().map(|m| m.value.clone()).collect()
    }
    pub(super) fn timeline(&self, focus: Option<&str>, complete: bool) -> Vec<Value> {
        let mut typing: Vec<_> = self.typing.values().map(|(_, message)| message).collect();
        typing.sort_by_key(|m| {
            (
                timestamp(text(m, "time")).unwrap_or_default(),
                text(m, "id"),
            )
        });
        let typing_keys: BTreeSet<_> = typing.iter().filter_map(|m| typing_anchor(m)).collect();
        let mut messages = Vec::with_capacity(self.messages.len() + typing.len());
        let mut attached: BTreeMap<TypingAnchor<'_>, Vec<&Value>> = BTreeMap::new();
        for message in &self.messages {
            if is_pending_approval(message)
                && let Some(anchor) = typing_anchor(message)
                && typing_keys.contains(&anchor)
            {
                attached.entry(anchor).or_default().push(message);
            } else {
                messages.push(message);
            }
        }
        messages.sort_by_key(|m| timestamp(text(m, "time")).unwrap_or_default());
        for bubble in typing {
            let anchor = typing_anchor(bubble);
            messages.push(bubble);
            if let Some(mut pending) = anchor.and_then(|key| attached.remove(&key)) {
                pending.sort_by_key(|m| timestamp(text(m, "time")).unwrap_or_default());
                messages.extend(pending);
            }
        }
        let skip = messages.len().saturating_sub(300);
        messages
            .into_iter()
            .enumerate()
            .filter(|(index, message)| {
                complete
                    || *index >= skip
                    || focus.is_some_and(|id| text(message, "conversation") == id)
            })
            .map(|(_, message)| message.clone())
            .collect()
    }
    /// Office identities survive the message window without sending older prompt bodies.
    /// Keep each host's latest activity and last known model on either side of the handoff.
    pub(super) fn boss_messages(&self) -> Vec<Value> {
        let boundary = self
            .handoff
            .changed
            .then(|| self.handoff.released.as_deref().and_then(timestamp))
            .flatten();
        let mut prompts: Vec<_> = self
            .messages
            .iter()
            .filter(|m| m["speaker"]["role"] == "manager" && m["kind"] == "prompt")
            .collect();
        prompts.sort_by_key(|m| timestamp(text(m, "time")));
        let mut identities = BTreeMap::<(&str, bool), Value>::new();
        for message in prompts {
            let after = boundary
                .is_some_and(|at| timestamp(text(message, "time")).is_some_and(|time| time >= at));
            let identity = identities
                .entry((text(&message["speaker"], "provider"), after))
                .or_insert_with(|| json!({"kind": "prompt", "speaker": message["speaker"]}));
            identity["time"] = message["time"].clone();
            if !text(&message["speaker"], "model").is_empty() {
                identity["speaker"] = message["speaker"].clone();
            }
        }
        let mut messages: Vec<_> = identities.into_values().collect();
        if self.handoff.changed {
            messages.extend(
                self.messages
                    .iter()
                    .filter(|m| {
                        m["kind"] == "handoff" && !text(m, "id").contains(":handoff:claim:")
                    })
                    .map(|m| json!({"kind": "handoff", "time": m["time"]})),
            );
        }
        messages.sort_by_key(|m| timestamp(text(m, "time")));
        messages
    }
    /// Select whole teams, direct employees, and meetings in the office under one `limit`
    /// (ADR-0169), which counts the full figures on the canvas: one for a team or a direct employee,
    /// up to `MEETING_FIGURES` for a meeting. Busy units always appear (allowing overflow), a quiet
    /// one only where all of its figures still fit, and settled failures drop out after the same
    /// half-hour window.
    pub(super) fn office_slots(
        &self,
        limit: usize,
        listed: usize,
        referenced: &BTreeSet<String>,
    ) -> (Vec<Value>, Value, Vec<Value>) {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |elapsed| elapsed.as_micros() as i64);
        self.office_slots_at(limit, listed, referenced, now)
    }

    pub(super) fn office_slots_at(
        &self,
        limit: usize,
        listed: usize,
        referenced: &BTreeSet<String>,
        now: i64,
    ) -> (Vec<Value>, Value, Vec<Value>) {
        enum Unit<'a> {
            Desk(&'a Desk),
            Room(usize),
        }
        let swarm = self.swarm();
        let mut children: BTreeMap<&str, Vec<&Desk>> = BTreeMap::new();
        let mut roots = Vec::new();
        let mut shown = Vec::new();
        for d in self.desks.values() {
            if let Some(lead) = swarm.get(&d.key).and_then(|s| s["lead"].as_str()) {
                children.entry(lead).or_default().push(d);
            } else if d.room.is_some() {
                shown.push(d);
            } else {
                roots.push(d);
            }
        }
        let members = |d: &Desk| children.get(d.key.as_str()).into_iter().flatten().copied();
        let working = |d: &Desk| {
            d.active || d.asking > 0 || (swarm.contains_key(&d.key) && d.status() == "pending")
        };
        let desk_busy = |d: &Desk| working(d) || members(d).any(working);
        let desk_recent = |d: &Desk| members(d).fold(d.last, |last, m| last.max(m.last));

        let mut rooms = self.rooms();
        let mut units: Vec<(bool, Option<i64>, String, bool, Unit<'_>)> = roots
            .into_iter()
            .map(|d| {
                let busy = desk_busy(d);
                let recent = desk_recent(d);
                let settled = d.failure_settled(now, recent);
                (busy, recent, d.key.clone(), settled, Unit::Desk(d))
            })
            .collect();
        for (idx, room) in rooms.iter().enumerate() {
            let room_id = text(room, "id");
            let room_status = text(room, "status");
            let pending_review = room["pending_review"].as_u64().unwrap_or(0) > 0;
            let room_desks: Vec<&Desk> = self
                .desks
                .values()
                .filter(|d| d.room.as_deref() == Some(room_id))
                .collect();
            let seat_desks = array(room, "seats")
                .filter_map(|s| self.desks.get(text(s, "desk")))
                .chain(room_desks.iter().copied());
            let mut seat_busy = false;
            let mut recent = timestamp(text(room, "last_active"));
            for d in seat_desks {
                if d.active || d.asking > 0 {
                    seat_busy = true;
                }
                recent = recent.max(d.last);
            }
            let busy = active(room_status) || pending_review || seat_busy;
            let settled = desk::failure_settled_status(room_status, now, recent);
            units.push((
                busy,
                recent,
                format!("room:{room_id}"),
                settled,
                Unit::Room(idx),
            ));
        }
        units.sort_by(|a, b| (!a.0, Reverse(a.1), &a.2).cmp(&(!b.0, Reverse(b.1), &b.2)));

        let mut rest = Vec::new();
        let mut shown_rooms = vec![false; rooms.len()];
        let mut used = 0;
        for (busy, _, _, settled, unit) in units {
            let figures = match unit {
                Unit::Desk(_) => 1,
                Unit::Room(idx) => array(&rooms[idx], "seats")
                    .count()
                    .clamp(1, MEETING_FIGURES),
            };
            if busy || (used + figures <= limit && !settled) {
                used += figures;
                match unit {
                    Unit::Desk(d) => {
                        shown.push(d);
                        shown.extend(members(d));
                    }
                    Unit::Room(idx) => {
                        shown_rooms[idx] = true;
                    }
                }
            } else if let Unit::Desk(d) = unit {
                rest.push(d);
            }
        }
        for (room, is_shown) in rooms.iter_mut().zip(shown_rooms) {
            room["shown"] = json!(is_shown);
        }
        shown.sort_by_key(|d| (Reverse(d.first.unwrap_or_default()), &d.key));
        let value = |d: &Desk| {
            let mut value = d.value();
            value["swarm"] = swarm.get(&d.key).cloned().unwrap_or_default();
            value
        };
        // Keep the flat key index for chat, timeline and voice. Resolve references before
        // truncating history so a message can never pull in just part of a team.
        let mut folded = Vec::new();
        let mut count = 0;
        for (index, d) in rest.into_iter().enumerate() {
            let team = std::iter::once(d).chain(members(d));
            count += team.clone().count();
            if index < listed
                || swarm.contains_key(&d.key)
                || team.clone().any(|m| referenced.contains(&m.key))
            {
                folded.extend(team.map(value));
            }
        }
        (
            shown.into_iter().map(value).collect(),
            json!({"count": count, "desks": folded}),
            rooms,
        )
    }

    /// The panel keeps its independent flat, prompt-ordered list of active desks plus the latest
    /// idle desks.
    pub(super) fn desks(
        &self,
        limit: usize,
        panel: bool,
        listed: usize,
        referenced: &BTreeSet<String>,
    ) -> (Vec<Value>, Value) {
        if !panel {
            let (desks, optimized, _) = self.office_slots(limit, listed, referenced);
            return (desks, optimized);
        }
        let swarm = self.swarm();
        let mut roots: Vec<&Desk> = self.desks.values().collect();
        roots.sort_by_cached_key(|d| (!d.active, Reverse(d.prompted()), &d.key));
        let mut shown = Vec::new();
        let mut rest = Vec::new();
        let mut used = 0;
        for d in roots {
            if d.active || used < limit {
                if !d.active {
                    used += 1;
                }
                shown.push(d);
            } else {
                rest.push(d);
            }
        }
        let value = |d: &Desk| {
            let mut value = d.value();
            value["swarm"] = swarm.get(&d.key).cloned().unwrap_or_default();
            value["task"] = d.task();
            value
        };
        let mut folded = Vec::new();
        let mut count = 0;
        for (index, d) in rest.into_iter().enumerate() {
            count += 1;
            if index < listed || referenced.contains(&d.key) {
                folded.push(value(d));
            }
        }
        (
            shown.into_iter().map(value).collect(),
            json!({"count": count, "desks": folded}),
        )
    }

    pub(super) fn rooms(&self) -> Vec<Value> {
        let mut rooms: Vec<_> = self.rooms.iter().collect();
        rooms.sort_by(|a, b| (a.0, &a.1).cmp(&(b.0, &b.1)));
        rooms.into_iter().map(|(_, _, room)| room.clone()).collect()
    }
    /// Record one seat observation; `created` anchors first_seen so ordering stays stable.
    pub(super) fn desk_seat(
        &mut self,
        (room, seat): (&str, &str),
        identity: &Value,
        status: &str,
        (created, prompted, at): (i64, Option<i64>, i64),
        meeting: bool,
    ) {
        let provider = text(identity, "provider");
        if provider.is_empty() {
            return;
        }
        let key = seat_desk(room, seat);
        let desk = self.desks.entry(key.clone()).or_insert_with(|| Desk {
            key,
            room: Some(room.to_owned()),
            provider: provider.to_owned(),
            ..Desk::default()
        });
        desk.label(
            created,
            text(identity, "model"),
            opt_text(identity, "effort"),
            identity["fast"] == true,
            desk_role(identity),
        );
        desk.seen(created);
        desk.prompt(prompted);
        desk.declare(created, opt_text(identity, "access"));
        desk.seat(at, status, meeting.then_some((room, seat)));
        desk.reported(at, identity);
    }
    pub(super) fn message(
        id: String,
        time: &str,
        conversation: &str,
        kind: &str,
        who: Value,
        body: &str,
    ) -> Value {
        json!({"id": id, "time": time, "conversation": conversation, "kind": kind,
            "speaker": who, "to": [], "text": body, "status": "", "detail": "",
            "message_id": Value::Null, "visibility": "private", "thread": Value::Null,
            "desk": Value::Null, "forward": Value::Null, "reply_to": Value::Null})
    }
    pub(super) fn member(
        &mut self,
        snapshot: &Snapshot,
        (desk, identity): (&str, &Value),
        status: &str,
        output: &str,
        error: &str,
        time: &str,
    ) {
        let provider = text(identity, "provider");
        if provider.is_empty() {
            return;
        }
        let model = model(identity);
        let key = format!("{provider}/{model}");
        let at = timestamp(time).unwrap_or_default();
        let status = member_status(status);
        if !active(status)
            && status != "pending"
            && self
                .latest_end
                .as_ref()
                .is_none_or(|(old_at, _)| at >= *old_at)
        {
            self.latest_end = Some((at, status.to_owned()));
        }
        let who = member_speaker(identity);
        let typing = self.typing_message(snapshot, (desk, identity), status, output, &key, who);
        if let Some((typing_key, typing)) = typing
            && self
                .typing
                .get(&typing_key)
                .is_none_or(|(old_at, _)| at >= *old_at)
        {
            self.typing.insert(typing_key, (at, typing));
        }
        let (summary_line, line_code, line_detail) = summary::line_parts(status, output, error);
        let member = Member {
            at,
            value: json!({"key": key, "provider": provider, "model": model, "label": cli_label(identity, provider),
            "status": status, "line": summary_line, "line_code": line_code, "line_detail": line_detail, "updated": time, "conversation": snapshot.item.id}),
        };
        if self.members.get(&key).is_none_or(|old| at >= old.at) {
            self.members.insert(key, member);
        }
    }
    pub(super) fn add(&mut self, snapshot: &Snapshot, index: usize) {
        let item = &snapshot.item;
        let at = timestamp(&item.updated).unwrap_or_default();
        if at >= self.at {
            self.at = at;
            self.updated.clone_from(&item.updated);
            self.host.clone_from(&item.host);
        }
        self.record_snapshot_created(snapshot);
        // Later calls may work elsewhere; the workspace stays with where it began.
        if let Some(origin) = origin::snapshot_origin(snapshot)
            && self.origin.as_ref().is_none_or(|known| origin < *known)
        {
            self.project_name = project_name(&origin.3);
            self.origin = Some(origin);
        }
        // The first dispatch names the whole chat and never changes; later titles name only
        // their own chat or meeting.
        let created = timestamp(text(&snapshot.view["director"], "created")).unwrap_or(at);
        if self.first_id.as_ref().is_none_or(|(c, _)| created < *c) {
            self.first_id = Some((created, item.id.clone()));
        }
        if chosen_title(snapshot).is_some()
            && self
                .first_title
                .as_ref()
                .is_none_or(|(c, _, _)| created < *c)
        {
            self.first_title = Some((created, item.title.clone(), item.id.clone()));
        }
        if let Some(prompt) = snapshot_first_prompt(snapshot, created)
            && self
                .first_prompt
                .as_ref()
                .is_none_or(|(c, _)| prompt.0 < *c)
        {
            self.first_prompt = Some(prompt);
        }
        self.title = self
            .first_title
            .as_ref()
            .map(|(_, t, _)| t.clone())
            .or_else(|| self.first_prompt.as_ref().map(|(_, p)| p.clone()))
            .or_else(|| self.project_name.clone())
            .unwrap_or_default();
        self.live |= snapshot.live;
        let status = conversation_status(snapshot);
        if urgency(status) > urgency(self.status) {
            self.status = status;
        }
        self.sources.push(index);
        self.conversations.push(
            json!({"id": item.id, "title": item.title, "mode": item.mode, "status": item.status}),
        );
    }
    pub(super) fn project(&mut self, snapshots: &[Snapshot], include_messages: bool) {
        self.include_messages = include_messages;
        self.latest_end = None;
        self.desks.clear();
        self.members.clear();
        self.messages.clear();
        self.typing.clear();
        self.rooms.clear();
        self.delegations.clear();
        for index in 0..self.sources.len() {
            let snapshot = &snapshots[self.sources[index]];
            if snapshot.item.mode == "task" {
                self.tasks(snapshot);
            } else {
                self.show(snapshot);
            }
        }
        self.name_delegators();
        self.finish_messages();
        if include_messages {
            self.push_handoff_messages();
        }
        if !active(self.status) {
            self.status = if self
                .latest_end
                .as_ref()
                .is_some_and(|(_, status)| urgency(status) == 1)
            {
                "failed"
            } else {
                "idle"
            };
        }
    }
    fn push_handoff_messages(&mut self) {
        let own_from = self.handoff.host.as_deref().or(self.host.as_deref());
        let from_label = boss_label(own_from, self.app).to_owned();
        if self.handoff.changed && !self.handoff.pending && self.handoff_links.is_empty() {
            let Some(released) = self.handoff.released.as_deref() else {
                return;
            };
            let to_label = boss_label(self.handoff.host.as_deref(), self.app);
            let text = match self.handoff.previous_host.as_deref() {
                Some(from) => {
                    let from_label = boss_label(Some(from), None);
                    crate::preferences::general::text(
                        &format!("{from_label} 交出工作区，{to_label} 已接手"),
                        &format!("{from_label} handed off workspace; {to_label} took over"),
                    )
                    .to_owned()
                }
                None => crate::preferences::general::text(
                    &format!("工作区已交出，{to_label} 已接手"),
                    &format!("Workspace handed off; {to_label} took over"),
                )
                .to_owned(),
            };
            self.messages.push(handoff_card(
                format!("{}:handoff:{released}", self.id),
                released,
                &text,
                json!(self.handoff.note),
                None,
            ));
            return;
        }
        let latest_claim = (!self.handoff.pending)
            .then(|| {
                self.handoff_links
                    .iter()
                    .enumerate()
                    .max_by_key(|(_, link)| {
                        (
                            timestamp(&link.claimed_at).unwrap_or(i64::MIN),
                            &link.target_boss,
                        )
                    })
                    .map(|(index, _)| index)
            })
            .flatten();
        for (index, link) in self.handoff_links.iter().enumerate() {
            let text = if link.target_boss == crate::manage::MARKED_BY_USER {
                crate::preferences::general::text(
                    &format!("{from_label} 交出工作区，已标为已接手"),
                    &format!("{from_label} handed off workspace (marked as taken over)"),
                )
                .to_owned()
            } else {
                crate::preferences::general::text(
                    &format!("{from_label} 交出工作区，已由 {} 接手", link.label),
                    &format!(
                        "{from_label} handed off workspace; taken over by {}",
                        link.label
                    ),
                )
                .to_owned()
            };
            let detail = if latest_claim == Some(index) {
                json!(self.handoff.note)
            } else {
                Value::Null
            };
            self.messages.push(handoff_card(
                format!("{}:handoff:claim:{}", self.id, link.target_boss),
                &link.claimed_at,
                &text,
                detail,
                Some("claimed"),
            ));
        }
        if self.handoff.pending
            && let Some(released) = self.handoff.released.as_deref()
        {
            let text = crate::preferences::general::text(
                &format!("{from_label} 交出工作区，等待接手"),
                &format!("{from_label} handed off workspace, awaiting takeover"),
            )
            .to_owned();
            self.messages.push(handoff_card(
                format!("{}:handoff:pending", self.id),
                released,
                &text,
                json!(self.handoff.note),
                Some("pending"),
            ));
        }
    }
    pub(super) fn finish_messages(&mut self) {
        // The round's task comes first; a host remark posted after the round shares its number
        // and must not take over as the prompt the answers reply to.
        let mut prompts = BTreeMap::new();
        for m in self
            .messages
            .iter()
            .filter(|m| m["kind"] == "prompt" && m["thread"]["kind"] == "room")
        {
            prompts
                .entry((text(m, "conversation").to_owned(), m["round"].to_string()))
                .or_insert_with(|| m["id"].clone());
        }
        for msg in self
            .messages
            .iter_mut()
            .chain(self.typing.values_mut().map(|(_, m)| m))
        {
            finish_message(msg, &prompts);
        }
        self.name_forward_sources();
    }
    /// A private task's forwards carry no source text; name each from the message it quotes, as
    /// a meeting's forward does. A task prompt and its reply share one id: the reply wins.
    fn name_forward_sources(&mut self) {
        let mut sources = HashMap::new();
        for m in &self.messages {
            let Some(id) = m["message_id"].as_str() else {
                continue;
            };
            if m["kind"] == "prompt" && sources.contains_key(id) {
                continue;
            }
            let who = &m["speaker"];
            let name = [text(who, "handle"), text(who, "label")]
                .into_iter()
                .find(|name| !name.is_empty())
                .unwrap_or_default();
            sources.insert(id.to_owned(), format!("{name} · {}", text(m, "time")));
        }
        for m in &mut self.messages {
            for forward in m
                .get_mut("forwards")
                .and_then(Value::as_array_mut)
                .into_iter()
                .flatten()
            {
                if let Some(source) = forward["message_id"]
                    .as_str()
                    .and_then(|id| sources.get(id))
                {
                    forward["source"] = json!(source);
                }
            }
        }
    }
    pub(super) fn threads(&self) -> Vec<Value> {
        let mut threads = BTreeMap::<String, Value>::new();
        for msg in self
            .messages
            .iter()
            .chain(self.typing.values().map(|(_, m)| m))
        {
            let thread = &msg["thread"];
            if thread.is_null() {
                continue;
            }
            let key = thread.to_string();
            let entry = threads.entry(key).or_insert_with(|| {
                let mut value = thread.clone();
                value["count"] = json!(0);
                value["last"] = msg["time"].clone();
                if thread["kind"] != "desk" {
                    value["title"] = self
                        .rooms
                        .iter()
                        .find(|(_, id, _)| id == text(thread, "id"))
                        .map_or(Value::Null, |(_, _, r)| r["title"].clone());
                }
                value
            });
            entry["count"] = json!(entry["count"].as_u64().unwrap_or_default() + 1);
            if timestamp(text(msg, "time")) > timestamp(text(entry, "last")) {
                entry["last"] = msg["time"].clone();
            }
        }
        let mut threads: Vec<_> = threads.into_values().collect();
        threads.sort_by_key(|t| Reverse(timestamp(text(t, "last"))));
        threads
    }
    fn typing_message(
        &self,
        snapshot: &Snapshot,
        (desk, identity): (&str, &Value),
        status: &str,
        output: &str,
        key: &str,
        who: Value,
    ) -> Option<(String, Value)> {
        if self.include_messages && status == "running" {
            let tail: Vec<_> = output
                .lines()
                .rev()
                .filter(|s| !s.trim().is_empty())
                .take(4)
                .collect();
            let tail = tail.into_iter().rev().collect::<Vec<_>>().join("\n");
            let mut message = Self::message(
                key.to_owned(),
                &event_time(
                    snapshot.live_updated.as_deref().unwrap_or(""),
                    &snapshot.item.updated,
                ),
                &snapshot.item.id,
                "typing",
                who,
                &tail,
            );
            crate::data::copy_progress(&mut message, identity);
            let is_task = snapshot.item.mode == "task";
            let room_seat = if is_task { "" } else { text(identity, "seat") };
            if !room_seat.is_empty() {
                message["focus"] = json!(format!("seat:{}:{room_seat}", snapshot.item.id));
            }
            let thread = if is_task || room_seat.is_empty() {
                desk_thread(desk)
            } else {
                room_thread(&snapshot.item.id)
            };
            let message_id = if is_task || room_seat.is_empty() {
                opt_text(identity, "message_id")
            } else {
                None
            };
            annotate(
                &mut message,
                "private",
                thread,
                Some(desk),
                message_id.as_deref(),
                None,
            );
            message["round"] = snapshot.view["director"]["round"]["number"].clone();
            if is_task {
                message["reply_to"] = json!(format!(
                    "{}:task:{}:prompt",
                    snapshot.item.id,
                    text(identity, "id")
                ));
                message["task_id"] = identity["id"].clone();
                message["turn_index"] = json!(identity["turn_index"].as_u64().unwrap_or(1));
                if let Some(delegation) = delegation::lineage(identity) {
                    message["delegation"] = delegation;
                }
            }
            // One bubble per running thread: desks sharing a provider/model, or one desk's private
            // and meeting work running together, must not overwrite each other.
            let typing_key = format!("typing:{desk}:{}:{room_seat}", snapshot.item.id);
            message["id"] = json!(typing_key);
            Some((typing_key, message))
        } else {
            None
        }
    }
}

#[derive(Eq, PartialEq, Ord, PartialOrd)]
enum TypingAnchor<'a> {
    Room(&'a str, &'a str, Option<u64>),
    Task(&'a str, &'a str, &'a str),
}

fn is_pending_approval(message: &Value) -> bool {
    message["kind"] == "approval" && message["approval"]["status"] == "pending"
}

fn typing_anchor(message: &Value) -> Option<TypingAnchor<'_>> {
    let conversation = text(message, "conversation");
    if conversation.is_empty() {
        return None;
    }
    if message["thread"]["kind"] == "room" {
        let focus = text(message, "focus");
        let seat = if focus.is_empty() {
            text(message, "desk")
        } else {
            focus
        };
        if seat.is_empty() {
            return None;
        }
        Some(TypingAnchor::Room(
            conversation,
            seat,
            message["round"].as_u64(),
        ))
    } else {
        let reply_to = text(message, "reply_to");
        if reply_to.is_empty() {
            return None;
        }
        Some(TypingAnchor::Task(
            conversation,
            text(message, "desk"),
            reply_to,
        ))
    }
}

fn finish_message(msg: &mut Value, prompts: &BTreeMap<(String, String), Value>) {
    let conversation = text(msg, "conversation").to_owned();
    // A round that called some seats, an instruction and a private task keep their addressees.
    let addressed = msg["answering"].is_array()
        || msg["kind"] == "instruction"
        || (matches!(text(msg, "kind"), "prompt" | "steer") && msg["thread"]["kind"] == "desk");
    if !addressed {
        msg["to"] = if msg["visibility"] == "public" && msg["thread"]["kind"] == "room" {
            json!([{"key": "@all", "handle": "@all"}])
        } else {
            json!([{"key": "@boss", "handle": "@boss"}])
        };
    }
    // A bot's dispatch opens its thread just as boss's task does.
    let sender = matches!(
        msg["speaker"]["role"].as_str(),
        Some("manager" | "delegator")
    );
    if !sender || msg["kind"] == "instruction" {
        if msg["thread"]["kind"] == "room" {
            msg["reply_to"] = prompts
                .get(&(conversation, msg["round"].to_string()))
                .cloned()
                .unwrap_or(Value::Null);
        } else if !matches!(text(msg, "kind"), "typing" | "approval")
            && let Some((prefix, _)) = text(msg, "id").rsplit_once(':')
        {
            msg["reply_to"] = json!(format!("{prefix}:prompt"));
        }
    }
}

fn handoff_card(id: String, time: &str, text: &str, detail: Value, status: Option<&str>) -> Value {
    let mut message = Group::message(
        id,
        time,
        "",
        "handoff",
        json!({
            "role": "system",
            "label": crate::preferences::general::text("工作区交接", "Workspace handoff"),
        }),
        text,
    );
    message["detail"] = detail;
    if let Some(status) = status {
        message["status"] = json!(status);
    }
    message
}

/// The title a boss wrote for a conversation, not one the service made up for it.
fn chosen_title(snapshot: &Snapshot) -> Option<&str> {
    let title = snapshot.item.title.trim();
    (meaningful_title(title) && !cut_from_prompt(snapshot)).then_some(title)
}

/// Whether a task's title is only the opening of its prompt: the service names an untitled dispatch
/// by its first line, cut where the next character would pass the title limit (an untitled Bot's at
/// 30 characters). A shorter title was chosen, even when the prompt opens with the same words.
fn cut_from_prompt(snapshot: &Snapshot) -> bool {
    use crate::manage::{TITLE_WIDTH, title_width};
    const BOT_TITLE: usize = 30;
    let title = snapshot.item.title.trim();
    !title.is_empty()
        && array(&snapshot.view["director"], "tasks").any(|task| {
            let line = text(task, "prompt").trim().lines().next().unwrap_or("");
            let Some(rest) = line.strip_prefix(title) else {
                return false;
            };
            // The cut drops the spaces it ends on, so they count towards the limit too.
            let gap = rest.len() - rest.trim_start().len();
            let Some(next) = rest[gap..].chars().next() else {
                return false;
            };
            let kept = &line[..title.len() + gap];
            let cut = title_width(kept) + title_width(next.encode_utf8(&mut [0; 4])) > TITLE_WIDTH;
            let bot_cut = title.chars().count() <= BOT_TITLE && kept.chars().count() >= BOT_TITLE;
            cut || bot_cut
        })
}

fn prompt_title(raw: &str) -> Option<String> {
    const LIMIT: usize = 60;
    let line = raw.lines().map(str::trim).find(|line| !line.is_empty())?;
    let clean: String = line.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.is_empty() {
        return None;
    }
    let mut chars = clean.chars();
    let head: String = chars.by_ref().take(LIMIT).collect();
    Some(if chars.next().is_some() {
        format!("{head}…")
    } else {
        head
    })
}

fn snapshot_first_prompt(snapshot: &Snapshot, fallback: i64) -> Option<(i64, String)> {
    let director = &snapshot.view["director"];
    let mut best: Option<(i64, String)> = None;
    let consider = |best: &mut Option<(i64, String)>, time: &str, raw: &str| {
        let Some(title) = prompt_title(raw) else {
            return;
        };
        let at = timestamp(time).unwrap_or(fallback);
        if best.as_ref().is_none_or(|(b, _)| at < *b) {
            *best = Some((at, title));
        }
    };
    if snapshot.item.mode == "task" {
        for task in array(director, "tasks") {
            consider(&mut best, text(task, "time"), text(task, "prompt"));
        }
    } else {
        for entry in array(director, "messages")
            .filter(|entry| matches!(text(entry, "kind"), "task" | "host"))
        {
            consider(&mut best, text(entry, "time"), text(entry, "text"));
        }
        if best.is_none() {
            for entry in array(director, "instructions") {
                consider(&mut best, text(entry, "time"), text(entry, "text"));
            }
        }
    }
    best
}

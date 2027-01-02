//! App-local reminders. Observe saved task/round transitions even while reminders are off,
//! so enabling them never replays work that ended earlier in this App process.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::thread;

use serde_json::{Map, Value, json};
use tauri::AppHandle;

use crate::data::Reader;
use crate::preferences::general::text_for;
use crate::response::Response;

mod permission;
mod projection;
#[cfg(test)]
mod tests;

pub(crate) use projection::observations;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Outcome {
    Completed,
    RoundEnded,
    Review,
    Failed,
    Blocked,
}

/// A notification-worthy event, before settings and the startup baseline are applied.
#[derive(Clone)]
pub(crate) struct Observation {
    key: String,
    title: String,
    meeting: bool,
    problem: bool,
    unstamped_problem: bool,
    outcome: Outcome,
    elapsed_ms: Option<u64>,
}

/// `None` marks an unreadable conversation; an empty vector is a successful read
/// with no finished work. Both matter when deciding whether to establish a baseline.
pub(crate) type Readings = HashMap<String, Option<Vec<Observation>>>;

struct Options {
    enabled: bool,
    meetings_only: bool,
    threshold_ms: u64,
    problems: bool,
    english: bool,
}

impl Options {
    fn from(document: &Map<String, Value>) -> Self {
        let alerts = document.get("alerts");
        let field = |name: &str| alerts.and_then(|value| value.get(name));
        Self {
            enabled: field("notify").and_then(Value::as_str) == Some("system"),
            meetings_only: field("scope").and_then(Value::as_str) == Some("meetings"),
            threshold_ms: field("threshold")
                .and_then(Value::as_u64)
                .filter(|n| [0, 10, 30].contains(n))
                .unwrap_or(10)
                * 60_000,
            problems: field("problems").and_then(Value::as_bool).unwrap_or(false),
            english: crate::preferences::general::is_english_lang(
                crate::preferences::general::resolved_language(
                    document
                        .get("general")
                        .and_then(|v| v.get("language"))
                        .and_then(Value::as_str)
                        .unwrap_or("system"),
                    &crate::preferences::general::system_locale(),
                ),
            ),
        }
    }

    fn accepts(&self, event: &Observation) -> bool {
        self.enabled
            && (!self.meetings_only || event.meeting)
            && if event.problem {
                self.problems
            } else {
                event.elapsed_ms.is_some_and(|ms| ms >= self.threshold_ms)
            }
    }
}

#[derive(Clone, Debug, PartialEq)]
struct Notice {
    title: String,
    body: String,
}

impl Observation {
    fn notice(&self, english: bool) -> Notice {
        let lang = if english { "en" } else { "zh" };
        let status = match self.outcome {
            Outcome::Completed => text_for(lang, "完成", "Completed"),
            Outcome::RoundEnded => text_for(lang, "本轮结束", "Round ended"),
            Outcome::Review => text_for(lang, "待审核", "Awaiting review"),
            Outcome::Failed => text_for(lang, "失败", "Failed"),
            Outcome::Blocked => text_for(lang, "受阻", "Blocked"),
        };
        let duration = match self.elapsed_ms {
            Some(ms) => text_for(
                lang,
                &format!("{}分{}秒", ms / 60_000, ms / 1_000 % 60),
                &format!("{}m {}s", ms / 60_000, ms / 1_000 % 60),
            )
            .to_owned(),
            None => text_for(lang, "耗时未知", "duration unavailable").to_owned(),
        };
        Notice {
            title: self.title.clone(),
            body: format!("{status} · {duration}"),
        }
    }
}

#[derive(Default)]
struct Conversation {
    seen: HashSet<String>,
    unstamped_problems: HashSet<String>,
}

impl Conversation {
    fn observe(
        &mut self,
        events: Vec<Observation>,
        options: &Options,
        baseline: bool,
    ) -> Vec<(String, Notice)> {
        // Launch errors may have no saved finish time. An observed return to running
        // rearms only these events; timestamped results already identify each attempt.
        // A retry wholly between polls cannot be distinguished without a saved attempt id
        // when neither failure has a finish time.
        let current: HashSet<_> = events
            .iter()
            .filter(|e| e.unstamped_problem)
            .map(|e| e.key.clone())
            .collect();
        for key in self.unstamped_problems.difference(&current) {
            self.seen.remove(key);
        }
        self.unstamped_problems = current;
        let mut notices = Vec::new();
        for event in events {
            if self.seen.contains(&event.key) {
                continue;
            }
            if baseline {
                self.seen.insert(event.key);
            } else if options.accepts(&event) {
                notices.push((event.key.clone(), event.notice(options.english)));
            } else if !options.enabled
                || (options.meetings_only && !event.meeting)
                || (event.problem && !options.problems)
                || event.elapsed_ms.is_some()
            {
                // Final events filtered by user settings are never replayed. Missing
                // duration can still be repaired, so leave that event eligible.
                self.seen.insert(event.key);
            }
        }
        notices
    }
}

#[derive(Default)]
pub(crate) struct Monitor {
    initialized: bool,
    pending_baselines: HashSet<String>,
    conversations: HashMap<String, Conversation>,
}

impl Monitor {
    pub(crate) fn tick(&mut self, app: &AppHandle, reader: &Reader) {
        let Ok(events) = reader.alert_observations() else {
            return;
        };
        let document = crate::preferences::read(&crate::preferences::dir()).unwrap_or_default();
        let options = Options::from(&document);
        self.deliver(events, &options, |notice| {
            send(app, notice, false, options.english)
        });
    }

    fn deliver(
        &mut self,
        readings: Readings,
        options: &Options,
        mut send: impl FnMut(&Notice) -> Result<(), String>,
    ) {
        for (id, events) in readings {
            let Some(events) = events else {
                if !self.conversations.contains_key(&id) {
                    self.pending_baselines.insert(id);
                }
                continue;
            };
            let recovered = self.pending_baselines.remove(&id);
            let baseline = !self.initialized || recovered;
            let conversation = self.conversations.entry(id).or_default();
            for (key, notice) in conversation.observe(events, options, baseline) {
                let result = send(&notice);
                conversation.seen.insert(key);
                if let Err(reason) = result {
                    eprintln!("agentnave: notification: {reason}");
                }
            }
        }
        self.initialized = true;
    }
}

/// Native permission callbacks must not stall tray counts or keep-awake polling.
pub(crate) fn start(app: AppHandle, reader: Arc<Reader>) {
    permission::install();
    thread::spawn(move || {
        let mut monitor = Monitor::default();
        loop {
            monitor.tick(&app, &reader);
            thread::sleep(crate::POLL);
        }
    });
}

fn send(app: &AppHandle, notice: &Notice, request: bool, english: bool) -> Result<(), String> {
    permission::check(app, request, english)?;
    permission::send(app, &notice.title, &notice.body, english)
}

/// Test delivery uses the same notification switch and native permission checks.
pub(crate) fn test(app: &AppHandle, method: &str, action: Option<&str>) -> Response {
    crate::response::action(method, action, || {
        let document = crate::preferences::read(&crate::preferences::dir()).unwrap_or_default();
        let options = Options::from(&document);
        let english = options.english;
        let lang = if english { "en" } else { "zh" };
        if !options.enabled {
            return Response::json(&json!({
                "sent": false,
                "reason": text_for(lang, "提醒已关闭", "Notifications are turned off"),
            }));
        }
        let notice = Notice {
            title: "AgentNave".into(),
            body: text_for(lang, "测试通知", "Test notification").into(),
        };
        let result = match send(app, &notice, true, english) {
            Ok(()) => json!({"sent": true}),
            Err(reason) => json!({"sent": false, "reason": reason}),
        };
        Response::json(&result)
    })
}

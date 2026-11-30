//! Real activity state of a boss terminal for the office status badge (ADR-0128 §4).

#[cfg(all(test, unix))]
mod tests;

use super::Running;

fn osc_activity(osc: Option<&str>) -> &'static str {
    match osc {
        Some("blocked") => "blocked",
        Some("working") => "working",
        Some("idle" | "done" | "error") => "idle",
        _ => "unknown",
    }
}

impl Running {
    /// Activity reported for a live boss terminal: `"blocked"`, `"working"`, `"idle"`, or
    /// `"unknown"` when the CLI has not emitted an explicit signal yet.
    pub(super) fn boss_activity(&self) -> &'static str {
        osc_activity(self.session.osc_snapshot().1.as_deref())
    }
}

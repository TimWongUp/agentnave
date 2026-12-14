//! A bot's old team (ADR-0144 §8). Since ADR-0153 a roster dispatches nothing and can no longer
//! be edited; it is kept as it was, dropping only Bots that are deleted (IDs are stable).
use super::{BotConfig, TeamTargetKind};

/// Removes a deleted bot from every team.
pub(crate) fn forget(bots: &mut [BotConfig], id: &str) {
    for bot in bots {
        bot.team
            .retain(|member| member.kind != TeamTargetKind::Bot || member.id != id);
    }
}

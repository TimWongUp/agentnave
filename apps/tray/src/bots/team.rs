//! A bot's old team (ADR-0144 §8). Since ADR-0153 a roster dispatches nothing and can no longer
//! be edited; it is kept as it was, following only renames and deletions of the Bots it names.
use super::{BotConfig, TeamTargetKind};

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

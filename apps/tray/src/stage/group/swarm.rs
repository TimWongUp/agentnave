//! Which sub-boss a worker's desk belongs to, resolved from the dispatch ids its calls carry.
use super::*;

/// A desk's place in a swarm, by desk key; desks outside one are absent.
pub(super) type Swarm = BTreeMap<String, Value>;

impl Group {
    /// A desk can outlive a turn. Keep a lead's frame even before the first dispatch and
    /// after a direct continuation. A new worker assignment takes precedence over history.
    pub(super) fn swarm(&self) -> Swarm {
        let mut swarm = Swarm::new();
        for call in self.delegations.values().map(|node| &node.value) {
            if call["swarm_role"] == "sub_boss"
                && let Some(desk) = call["desk"].as_str().and_then(|key| self.desks.get(key))
                && !self.is_worker(desk)
            {
                swarm
                    .entry(desk.key.clone())
                    .or_insert_with(|| self.swarm_seat(desk, None));
            }
        }
        for desk in self.desks.values().filter(|desk| self.is_worker(desk)) {
            if let Some(lead) = self.swarm_lead(desk) {
                swarm.insert(desk.key.clone(), self.swarm_seat(desk, Some(&lead.key)));
            }
        }
        swarm
    }

    fn is_worker(&self, desk: &Desk) -> bool {
        self.latest_call(desk)
            .is_some_and(|call| call["swarm_role"] == "worker")
    }

    fn latest_call(&self, desk: &Desk) -> Option<&Value> {
        let invocation = desk.invocation.as_deref()?;
        Some(&self.delegations.get(invocation)?.value)
    }

    fn swarm_lead(&self, desk: &Desk) -> Option<&Desk> {
        let call = self.latest_call(desk)?;
        let parent = &self
            .delegations
            .get(call["parent_invocation_id"].as_str()?)?
            .value;
        let lead = self.desks.get(parent["desk"].as_str()?)?;
        (parent["swarm_role"] == "sub_boss" && !self.is_worker(lead)).then_some(lead)
    }

    fn swarm_seat(&self, desk: &Desk, lead: Option<&str>) -> Value {
        let call = self.latest_call(desk);
        // A direct continuation keeps the lead's team but has no delegation record.
        let status = call.and_then(|c| c["status"].as_str()).unwrap_or_else(|| {
            if desk.active {
                "running"
            } else {
                desk.latest.as_ref().map_or("pending", |(_, s)| s.as_str())
            }
        });
        let mut seat = json!({
            "lead": lead,
            "status": status,
            "asking": desk.asking,
        });
        if call.is_some_and(|call| {
            call["kind"] == "seat"
                && matches!(
                    call["target"].as_str(),
                    Some("review-main" | "review-quick" | "review-verify")
                )
        }) {
            seat["review"] = json!(true);
        }
        seat
    }
}

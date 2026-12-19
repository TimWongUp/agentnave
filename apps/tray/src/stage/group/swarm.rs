//! Which sub-boss a worker's desk belongs to, resolved from the dispatch ids its calls carry.
use super::*;

/// A desk's place in a swarm, by desk key; desks outside one are absent.
pub(super) type Swarm = BTreeMap<String, Value>;

impl Group {
    /// A worker joins the sub-boss its latest call names as parent, when that call ran in this
    /// workspace and the sub-boss's desk is still on swarm work. Anything else (no role, as on
    /// ordinary tasks, bots and older records, or a parent that is not here) stays ordinary.
    pub(super) fn swarm(&self) -> Swarm {
        let mut swarm = Swarm::new();
        for desk in self.desks.values() {
            let Some(lead) = self.swarm_lead(desk) else {
                continue;
            };
            swarm.insert(desk.key.clone(), self.swarm_seat(desk, Some(&lead.key)));
            swarm
                .entry(lead.key.clone())
                .or_insert_with(|| self.swarm_seat(lead, None));
        }
        swarm
    }

    fn latest_call(&self, desk: &Desk) -> Option<&Value> {
        let invocation = desk.invocation.as_deref()?;
        Some(&self.delegations.get(invocation)?.value)
    }

    fn swarm_lead(&self, desk: &Desk) -> Option<&Desk> {
        let call = self.latest_call(desk)?;
        if call["swarm_role"] != "worker" {
            return None;
        }
        let parent = &self
            .delegations
            .get(call["parent_invocation_id"].as_str()?)?
            .value;
        let lead = self.desks.get(parent["desk"].as_str()?)?;
        let leads = |call: &Value| call["swarm_role"] == "sub_boss";
        (leads(parent) && self.latest_call(lead).is_some_and(leads)).then_some(lead)
    }

    fn swarm_seat(&self, desk: &Desk, lead: Option<&str>) -> Value {
        json!({
            "lead": lead,
            "status": self.latest_call(desk).map_or(&Value::Null, |call| &call["status"]),
            "asking": desk.asking,
        })
    }
}

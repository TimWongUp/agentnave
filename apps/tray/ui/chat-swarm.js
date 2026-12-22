"use strict";
// Swarm teams in the open desks: which drawn desks stand together, and the foldable frame around
// them. The desks themselves are drawn and patched by chat-office.js; this file only moves them.
const ChatSwarm = (() => {
  const pods = new WeakMap(); // the lead's desk record -> its frame, gone with the desk
  const folded = new Set(); // lead desk keys the reader folded
  const open = (d) => d.status === "running" || d.status === "pending";
  const foldKeys = (lead) => [lead.key, ...(lead.aliases || [])];

  // Desk key -> team, for a drawn lead and its drawn workers. `workers` also has the ones past the
  // running limit, which count toward progress; a lead with no worker on the floor stays a plain desk.
  function teams(c, ctx) {
    const found = new Map();
    for (const d of c.desks) {
      const key = d.swarm?.lead;
      if (!key || !ctx.drawn.has(key)) continue;
      let team = found.get(key);
      if (!team) {
        const workers = [...ctx.desks.values()].filter((x) => x.swarm?.lead === key);
        found.set(key, (team = { lead: ctx.desks.get(key), workers, drawn: [] }));
      }
      // Oldest first: a worker that joins is added at the end and moves nobody.
      team.drawn.unshift(d);
      found.set(d.key, team);
    }
    return found;
  }

  // What a team adds to a desk's usual mood: a question waiting for an answer, a cancelled call,
  // or a lead whose own turn is over while its workers go on.
  function mood(s, d, team) {
    if (s.away) return s;
    if (d.swarm.asking) return { mood: "review", say: L("待答复", "Needs answer"), word: L("等待答复", "Waiting for an answer"), away: null };
    if (d.status !== "idle") return s;
    const waiting = d.key === team.lead.key ? team.workers.filter(open).length : 0;
    if (waiting) return { mood: "idle", say: L(`等 ${waiting} 位`, `Waiting on ${waiting}`), word: L(`等 ${waiting} 位员工`, `Waiting on ${waiting} workers`), away: null, held: true };
    if (d.swarm.status === "cancelled") return { mood: "idle", say: L("已取消", "Cancelled"), word: L("已取消", "Cancelled"), away: null, held: true };
    return s;
  }

  function progress(workers) {
    const n = { run: 0, done: 0, bad: 0 };
    for (const d of workers) if (!d.swarm.asking) n[open(d) ? "run" : d.swarm.status === "succeeded" ? "done" : "bad"]++;
    return [
      ["run", n.run, L(`${n.run} 进行中`, `${n.run} running`)],
      ["done", n.done, L(`${n.done} 完成`, `${n.done} done`)],
      ["bad", n.bad, L(`${n.bad} 未成功`, `${n.bad} unsuccessful`)],
    ].filter(([, count]) => count);
  }

  function create() {
    const rec = {
      name: h("span.pod-name"),
      heads: h("span.td-heads.pod-heads"),
      tally: h("span.pod-tally"),
      ask: h("button.tag.pod-ask", { type: "button" }),
      grid: h("div.pod-grid"),
    };
    rec.toggle = h("button.pod-toggle", { type: "button" }, h("i.pod-caret", { "aria-hidden": "true" }), rec.name, rec.heads, rec.tally);
    rec.el = h("section.pod", {}, h("div.pod-h", {}, rec.toggle, rec.ask), rec.grid);
    rec.toggle.addEventListener("click", () => {
      const shut = isFolded(rec.team.lead);
      for (const key of foldKeys(rec.team.lead)) folded.delete(key);
      if (!shut) folded.add(rec.team.lead.key);
      if (state.chat) renderAll(state.chat);
    });
    // Each press goes on to the next question, so several are all within reach.
    rec.ask.addEventListener("click", () => {
      const asking = askers(rec.team);
      const at = state.drawer?.kind === "desk" ? asking.findIndex((d) => d.key === state.drawer.key) : -1;
      const next = asking[(at + 1) % asking.length];
      if (!next) return;
      for (const key of foldKeys(rec.team.lead)) folded.delete(key);
      if (state.chat) renderAll(state.chat);
      const node = state.deskRecs.get(next.key)?.el;
      openScope({ kind: "desk", key: next.key }, node);
      node?.scrollIntoView?.({ block: "nearest" });
    });
    return rec;
  }
  const isFolded = (lead) => foldKeys(lead).some((key) => folded.has(key));
  const askers = (team) => [team.lead, ...team.drawn].filter((d) => d.swarm.asking);

  function update(rec, team, selected) {
    rec.team = team;
    const { lead, workers } = team;
    const shut = isFolded(lead);
    const name = lead.role || deskName(lead);
    const tally = progress(workers);
    const asking = askers(team).length;
    const inside = shut && [lead, ...team.drawn].some((d) => d.key === selected);
    setClass(rec.el, `pod${shut ? " shut" : ""}${inside ? " sel" : ""}`);
    setText(rec.name, name);
    const who = L(`组长 ${handleOf(lead)} · ${workers.length} 位员工`, `Team lead ${handleOf(lead)} · ${workers.length} workers`);
    setAttr(rec.toggle, "title", `${name}\n${who}`);
    setAttr(rec.toggle, "aria-expanded", String(!shut));
    setAttr(rec.toggle, "aria-label", [L(`小组 ${name}`, `Team ${name}`), who, ...tally.map(([, , text]) => text)].join(L("，", ", ")));
    rec.grid.hidden = shut;
    const faces = shut ? [lead, ...team.drawn].slice(0, 5).map(deskChar) : [];
    const key = JSON.stringify([faces, tally, ART.version()]);
    if (rec.key !== key) {
      rec.key = key;
      rec.heads.replaceChildren(...faces.map((face) => ART.head(face)));
      rec.tally.replaceChildren(...tally.map(([tone, , text]) => h(`span.pod-n.${tone}`, {}, text)));
    }
    if (!asking && globalThis.document?.activeElement === rec.ask) rec.toggle.focus({ preventScroll: true });
    rec.ask.hidden = !asking;
    setText(rec.ask, L(`${asking} 待答复`, `${asking} to answer`));
    setAttr(rec.ask, "aria-label", L(`${asking} 个工位待答复，查看`, `${asking} desks waiting for an answer, view`));
  }

  // The open desks' nodes in order, each team in one frame where its lead stands.
  function arrange(c, ctx, selected) {
    const nodes = [];
    for (const d of c.desks) {
      const desk = state.deskRecs.get(d.key);
      const team = ctx.teams.get(d.key);
      if (!team) nodes.push(desk.el);
      if (team?.lead.key !== d.key) continue;
      let rec = pods.get(desk);
      if (!rec) pods.set(desk, (rec = create()));
      update(rec, team, selected);
      reconcile(rec.grid, [d, ...team.drawn].map((x) => state.deskRecs.get(x.key).el));
      nodes.push(rec.el);
    }
    return nodes;
  }

  return { teams, mood, arrange };
})();

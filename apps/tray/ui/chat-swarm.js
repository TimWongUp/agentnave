"use strict";
// Swarm teams in the open desks: which drawn desks stand together, and the foldable frame around
// them. Both full and folded rosters use the same desk renderer in chat-office.js.
const ChatSwarm = (() => {
  const pods = new WeakMap(); // the lead's desk record -> its frame, gone with the desk
  const folded = new Set(); // lead desk keys the reader folded
  const open = (d) => d.status === "running" || d.status === "pending";
  const canvas = () => typeof Orbit !== "undefined" && Boolean(Orbit?.on()); // orbit's camera goes to what is opened
  const foldKeys = (lead) => [lead.key, ...(lead.aliases || [])];

  // Index both lists once. A lead owns the entire roster, even on an older split snapshot.
  function teams(ctx) {
    const found = new Map();
    const values = [...ctx.desks.values()];
    for (const lead of values) {
      if (lead.swarm && !lead.swarm.lead) found.set(lead.key, { lead, workers: [] });
    }
    for (const d of values.reverse()) {
      const team = found.get(d.swarm?.lead);
      if (!team || team.lead.key !== d.swarm.lead) continue;
      team.workers.push(d);
      found.set(d.key, team);
    }
    return found;
  }

  function tone(d) {
    if (d.swarm?.asking || d.status === "review") return "ask";
    if (open(d)) return "run";
    if (d.status === "idle" && (!d.swarm || d.swarm.status === "succeeded")) return "done";
    return d.status === "failed" || d.swarm?.status === "failed" ? "bad" : "off";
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

  // Resolve historical turns by invocation before using the desk's *current* assignment.
  // Steers, native prompts and live tails point back to their dispatch via reply_to.
  function channels(ctx) {
    const { c, desks, delegations, aliases } = ctx;
    const leadKeys = new Set();
    const owner = new Map();
    const byId = new Map(c.messages.map(m => [m.id, m]));
    const resolve = key => aliases.get(key) || key;
    for (const d of desks.values()) if (d.swarm) leadKeys.add(resolve(d.swarm.lead || d.key));
    const byPrompt = new Map();
    for (const node of delegations.values()) {
      if (node.swarm_role === "sub_boss" && node.desk) leadKeys.add(resolve(node.desk));
      if (node.message) byPrompt.set(node.message, node);
    }
    const leadOf = m => {
      const prompt = byId.get(m.reply_to);
      const lineage = m.delegation || prompt?.delegation;
      const call = delegations.get(lineage?.invocation_id || m.approval?.invocation_id) || lineage || byPrompt.get(m.reply_to);
      if (call) {
        // A bot may also delegate outside a swarm. Its old turns must not inherit
        // a new team's ownership when the worker's native session is reused.
        if (call.swarm_role === "sub_boss") return null;
        const seen = new Set([call.invocation_id]);
        let parent = delegations.get(call.parent_invocation_id) || delegations.get(call.root_invocation_id);
        while (parent && !seen.has(parent.invocation_id)) {
          if (parent.swarm_role === "sub_boss" && parent.desk) return resolve(parent.desk);
          seen.add(parent.invocation_id);
          parent = delegations.get(parent.parent_invocation_id) || delegations.get(call.root_invocation_id);
        }
        return null;
      }
      return resolve(desks.get(resolve(m.desk))?.swarm?.lead) || null;
    };
    for (const m of c.messages) {
      if (m.thread?.kind === "room" || m.kind === "handoff") continue;
      const lead = leadOf(m);
      if (lead) leadKeys.add(lead);
      owner.set(m.id, lead);
    }
    return { owner, leadKeys, byId };
  }

  function deskScope(key, ctx) {
    const d = ctx.desks.get(key);
    if (d?.room && ctx.rooms.has(d.room)) return { kind: "room", id: d.room, key };
    const parent = d?.swarm?.lead;
    const lead = ctx.aliases.get(parent) || parent || (ctx.channels.leadKeys.has(key) ? key : null);
    return { kind: "channel", lead, key };
  }

  function channelMessages(ctx, lead) {
    const current = ctx.aliases.get(lead) || lead;
    return ctx.c.messages.filter(m => ctx.channels.owner.get(m.id) === current);
  }

  function create() {
    const rec = {
      name: h("span.pod-name"),
      heads: h("span.td-heads.pod-heads"),
      tally: h("span.pod-tally"),
      ask: h("button.tag.pod-ask", { type: "button" }),
      talk: h("button.pod-talk", { type: "button" }, L("群聊", "Group chat")),
      grid: h("div.pod-grid"),
    };
    rec.toggle = h("button.pod-toggle", { type: "button" }, h("i.pod-caret", { "aria-hidden": "true" }), rec.name, rec.heads, rec.tally);
    rec.el = h("section.pod", {}, h("div.pod-h", {}, rec.toggle, rec.ask, rec.talk), rec.grid);
    const unfold = () => { for (const key of foldKeys(rec.team.lead)) folded.delete(key); };
    const talk = (opener) => openScope({ kind: "channel", lead: rec.team.lead.key, key: rec.team.lead.key }, opener);
    rec.talk.addEventListener("click", () => talk(rec.talk));
    rec.toggle.addEventListener("click", (e) => {
      // On the canvas a click anywhere on the team goes to it; the caret, or the keyboard, folds it.
      if (canvas() && e.detail && !e.target.closest(".pod-caret")) return;
      const shut = isFolded(rec.team.lead);
      unfold();
      if (!shut) folded.add(rec.team.lead.key);
      if (state.chat) renderAll(state.chat);
    });
    rec.el.addEventListener("click", (e) => {
      if (!canvas() || e.target.closest(".desk, .pod-ask, .pod-talk, .pod-caret") || (e.target.closest("button") && !e.detail)) return;
      unfold();
      talk(rec.toggle);
    });
    // Each press goes on to the next question, so several are all within reach.
    rec.ask.addEventListener("click", () => {
      const asking = askers(rec.team);
      const at = state.drawer?.key ? asking.findIndex((d) => d.key === state.drawer.key) : -1;
      const next = asking[(at + 1) % asking.length];
      if (!next) return;
      for (const key of foldKeys(rec.team.lead)) folded.delete(key);
      if (state.chat) renderAll(state.chat);
      const node = state.deskRecs.get(next.key)?.el;
      const top = next.key === rec.team.lead.key && state.ctx?.channels;
      openScope(top ? { kind: "channel", lead: null, key: next.key } : { kind: "desk", key: next.key }, node);
      if (!canvas()) node?.scrollIntoView?.({ block: "nearest" });
    });
    return rec;
  }
  const isFolded = (lead) => foldKeys(lead).some((key) => folded.has(key));
  const askers = (team) => [team.lead, ...team.workers].filter((d) => d.swarm.asking);

  function update(rec, team, selected) {
    rec.team = team;
    const { lead, workers } = team;
    const shut = isFolded(lead);
    const name = lead.role || deskName(lead);
    const tally = progress(workers);
    const asking = askers(team).length;
    const inside = shut && [lead, ...team.workers].some((d) => d.key === selected);
    setClass(rec.el, `pod${shut ? " shut" : ""}${inside ? " sel" : ""}`);
    rec.el.style.setProperty("--team", `var(--m${deskHash(lead.key) % 8})`);
    // Even rows: five side by side, then two or more rows of about the same length.
    rec.el.style.setProperty("--per", String(Math.ceil(workers.length / Math.ceil(workers.length / 5 || 1)) || 1));
    setText(rec.name, name);
    setAttr(rec.talk, "aria-label", L(`打开${name}小组群聊`, `Open ${name} team chat`));
    const who = L(`组长 ${handleOf(lead)} · ${workers.length} 位员工`, `Team lead ${handleOf(lead)} · ${workers.length} workers`);
    setAttr(rec.toggle, "title", `${name}\n${who}`);
    setAttr(rec.toggle, "aria-expanded", String(!shut));
    setAttr(rec.toggle, "aria-label", [L(`小组 ${name}`, `Team ${name}`), who, ...tally.map(([, , text]) => text)].join(L("，", ", ")));
    rec.grid.hidden = shut;
    const faces = shut && !linearOffice() ? [lead, ...workers].slice(0, 5).map(deskChar) : [];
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
      const children = team.workers.map(x => state.deskRecs.get(x.key).el);
      if (linearOffice()) {
        if (desk.el.parentNode !== rec.el) rec.el.insertBefore(desk.el, rec.grid);
        reconcile(rec.grid, children);
      } else reconcile(rec.grid, [desk.el, ...children]);
      nodes.push(rec.el);
    }
    return nodes;
  }

  function foldedGroups(list, ctx) {
    const rows = [], direct = [];
    for (const d of list) {
      const team = ctx.teams?.get(d.key);
      if (team && team.lead !== d) continue;
      const head = createDesk(d);
      updateDesk(head, d, ctx, true);
      if (!team) {
        direct.push(head.el);
        continue;
      }
      const tally = progress(team.workers).map(([tone, , text]) => h(`span.pod-n.${tone}`, {}, text));
      const talk = h("button.pod-talk", { type: "button" }, L("群聊", "Group chat"));
      talk.onclick = () => openScope({ kind: "channel", lead: d.key, key: d.key }, talk);
      const children = team.workers.map(w => {
        const row = createDesk(w);
        updateDesk(row, w, ctx, true);
        return row.el;
      });
      rows.push(h("section.folded-team", {}, h("div.folded-head", {}, head.el, h("span.pod-tally", {}, tally), talk),
        h("div.pod-grid", {}, children)));
    }
    if (direct.length) rows.push(h("section.folded-direct", {}, h("h3", {}, L("直属员工", "Direct reports")), direct));
    return rows;
  }

  function drawHive(ctx) {
    const desks = [...ctx.desks.values()].filter(d => !d.room);
    const leads = [...ctx.channels.leadKeys].sort();
    const pending = new Set(ctx.c.messages.filter(m => m.approval?.status === "pending").map(m => m.desk));
    const status = d => pending.has(d.key) ? "ask" : tone(d) === "off" ? "bad" : tone(d);
    const solo = desks.filter(d => !d.swarm?.lead && !leads.includes(d.key));
    const key = JSON.stringify([ctx.c.group, leads, desks.map(d => [d.key, d.role, d.swarm?.lead, status(d)]),
      ctx.c.rooms.map(r => [r.id, r.title, r.status]), document.documentElement.lang]);
    if (el.hive.dataset.key === key && el.hive.firstChild) return;
    el.hive.dataset.key = key;
    const counts = { run: 0, ask: 0, done: 0, bad: 0 };
    const cells = (list) => list.map(d => {
      const tone = status(d);
      counts[tone]++;
      return tone;
    });
    const units = [{ name: L("主管大群", "Supervisor chat"), scope: { kind: "channel", lead: null }, tones: ["boss", ...cells(solo)] }];
    for (const lead of leads) {
      const workers = desks.filter(d => d.swarm?.lead === lead);
      const list = [ctx.desks.get(lead), ...workers].filter(Boolean);
      units.push({ name: channelName(ctx, lead), scope: { kind: "channel", lead, key: lead },
        tones: cells(list), color: deskHash(lead) % 8 });
    }
    for (const room of ctx.rooms.values()) units.push({ name: room.title, scope: { kind: "room", id: room.id },
      tones: ["room", ...room.seats.map(() => "seat")] });
    const map = h(units.length > 7 ? "div.hive-map.crowded" : "div.hive-map");
    const ring = [[0, 0], [-1, 0], [1, 0], [-.5, -.86], [.5, -.86], [-.5, .86], [.5, .86]];
    units.forEach(({ name, scope, tones, color }, i) => {
      const angle = (i - 1) * 2 * Math.PI / Math.max(1, units.length - 1) - Math.PI;
      const x = i ? 50 + 34 * Math.cos(angle) : 50;
      const y = i ? 50 + 32 * Math.sin(angle) : 50;
      const button = h("button.hive-unit", { type: "button", title: name, "aria-label": name,
        style: `left:${x}%;top:${y}%;--team:${color == null ? "var(--muted)" : "var(--m" + color + ")"}` });
      for (const [j, tone] of (tones.length ? tones.slice(0, 7) : ["seat"]).entries()) {
        const [dx, dy] = ring[j];
        button.append(h(`i.${tone}`, { style: `left:${50 + dx * 31}%;top:${50 + dy * 34}%` }));
      }
      button.onclick = () => {
        // A finished team waits in the folded area; going to it opens that.
        if (canvas() && scope.lead && !ctx.drawn.has(scope.lead)) state.optimizedOpen = true;
        openScope(scope, button);
        if (canvas()) return;
        const target = scope.id ? state.roomRecs.get(scope.id)?.el : scope.lead
          ? state.deskRecs.get(scope.lead)?.el.closest(".pod") : el.boss;
        target?.scrollIntoView({ block: "nearest" });
      };
      map.append(button);
    });
    const n = leads.length, r = ctx.rooms.size;
    const summary = L(`${n} 个组 · 直属 ${solo.length} 人 · ${r} 场会`, `${n} teams · ${solo.length} direct · ${r} meetings`);
    const legend = [["run", L("进行中", "Running")], ["ask", L("待答复", "Waiting")],
      ["done", L("已完成", "Done")], ["bad", L("未成功", "Other")]];
    el.hive.replaceChildren(map, h("div.hive-caption", {}, summary),
      h("div.hive-key", {}, legend.map(([k, name]) => h(`span.${k}`, {}, name, h("b", {}, String(counts[k]))))));
  }
  return { teams, tone, mood, arrange, foldedGroups, channels, deskScope, channelMessages, drawHive };
})();

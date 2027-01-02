"use strict";
// Swarm teams in the open desks: which drawn desks stand together, and the frame around them, which
// folds in linear. Both full and folded rosters use the same desk renderer in chat-office.js.
const ChatSwarm = (() => {
  const pods = new WeakMap(); // the lead's desk record -> its frame, gone with the desk
  // Lead desk keys, in linear alone (on the canvas a team is always open): the teams the reader folded, and those whose
  // finished members, folded by themselves, the reader opened.
  const folded = new Set(), unfolded = new Set();
  let asked = false; // the reader opened, closed or went there: it is so at once, and nothing slides
  const open = (d) => d.status === "running" || d.status === "pending";
  const canvas = () => typeof Orbit !== "undefined" && Boolean(Orbit?.on()); // orbit's camera goes to what is opened
  const foldKeys = (lead) => [lead.key, ...(lead.aliases || [])];
  const holds = (set, lead) => foldKeys(lead).some((key) => set.has(key));
  const put = (set, lead, on) => { for (const key of foldKeys(lead)) set.delete(key); if (on) set.add(lead.key); };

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

  // Dispatch order is still the reading order and breaks ties on first arrival.
  function clock(ctx) {
    const units = new Map(), at = (time) => AN.at?.(time) || 0;
    const count = (id, d) => units.set(id, Math.max(units.get(id) || 0, at(d.last_prompted || d.last_active)));
    for (const d of ctx.desks.values()) {
      if (!d.room) count(ctx.desks.has(d.swarm?.lead) ? d.swarm.lead : d.key, d);
      else if (ctx.fullRooms?.has(d.room)) count(`room:${d.room}`, d);
    }
    for (const id of ctx.fullRooms || []) if (!units.has(`room:${id}`)) units.set(`room:${id}`, at(ctx.rooms?.get(id)?.last_active)); // nobody has sat down yet, or seats are direct desks
    return [...units].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).map(([id]) => id);
  }
  // Positions belong to this open workspace. Keep empty places for later arrivals, but start a fresh circle when the row of
  // meetings changes, or once there are more than half as many empty places as people: they would stand small and to one side.
  let floor;
  function positions(ctx) {
    if (ctx.positions) return ctx.positions;
    const group = ctx.c.group, before = floor?.group === group ? floor : { desks: [], rooms: [] };
    const ids = clock(ctx), visible = new Set(ctx.floor.map((d) => d.key));
    const desks = ids.filter((id) => visible.has(id)), meetings = ids.filter((id) => id.startsWith("room:"));
    const pending = new Set(desks);
    const slots = before.desks.map((id) => {
      const key = ctx.aliases?.get(id) || id;
      return pending.delete(key) ? key : null;
    });
    for (const key of pending) {
      const hole = slots.indexOf(null);
      if (hole < 0) slots.push(key);
      else slots[hole] = key;
    }
    const rooms = before.rooms.filter((id) => meetings.includes(id));
    for (const id of meetings) if (!rooms.includes(id)) rooms.push(id);
    // Only exchange the middle seat if an active meeting would otherwise be off-centre.
    const live = (id) => ctx.liveRooms?.has(id.slice(5)), mid = Math.floor(rooms.length / 2);
    const first = rooms.findIndex(live);
    if (rooms.length % 2 && first >= 0 && !live(rooms[mid])) [rooms[first], rooms[mid]] = [rooms[mid], rooms[first]];
    const reset = rooms.length !== before.rooms.length || 2 * (slots.length - desks.length) > desks.length;
    floor = { group, rooms, desks: reset ? slots.filter(Boolean) : slots };
    ctx.positions = floor;
    return floor;
  }
  // The hours of a clock with n of them, as ways from its middle.
  const hours = (n) => Array.from({ length: n }, (_, i) => { const turn = (i / n) * 2 * Math.PI; return { x: Math.sin(turn), y: -Math.cos(turn) }; });

  // ---- rings. Whoever answers to the supervisor stands around them, with whoever they lead, SHOWN at most (OfficeGears.team).
  const SHOWN = 7;
  // A part is a box with round corners [x, y, half its width, half its height, corner]: a disc has no box, a box no
  // corner. How far part b, moved by (x, y), is from part a.
  const between = (a, b, x, y) => Math.hypot(Math.max(0, Math.abs(x + b[0] - a[0]) - a[2] - b[2]), Math.max(0, Math.abs(y + b[1] - a[1]) - a[3] - b[3])) - a[4] - b[4];
  const turned = (parts, x, y) => { const far = Math.hypot(x, y) || 1, c = x / far, s = y / far; return parts.map(([px, py, w, h, r]) => [px * c - py * s, px * s + py * c, w, h, r]); };
  // Stands units on those hours around the middle at 0,0, on the smallest orbit that keeps them all apart and every
  // line to the middle clear; of the ovals tried it is the one that shows everything largest in `room`. A unit is
  // a desk followed by its members, turning with the way it stands, or a stationary meeting (meetings last, left to right). Its line ends at `hook`, or in its
  // middle, behind whatever of its own is in the way; `spare` is how much lower a meeting's hook could be. `core`: the middle's own parts.
  // An `oval` once chosen stays unless another shows them `loyal` times as large.
  function ring(units, core, room, { gap, clear = gap, oval = null, loyal = 1, widest = 2 }) {
    const tables = units.filter((u) => u.hook), m = tables.length, n = units.length - m;
    // Three across would set the scale for the whole floor. Lift the centre table by
    // about two thirds of its height and bring the other two in to the swept outline.
    const bottom = (u) => Math.max(...u.parts.map(([, y, , h, r]) => y + h + r));
    const rise = m === 3 ? bottom(tables[1]) * 4 / 3 : 0;
    let step = m > 1 ? Math.ceil(gap + 2 * Math.max(...tables.flatMap((u) => u.parts.map(([x, , w, , r]) => Math.abs(x) + w + r)))) : 0;
    if (m === 2) step += step % 2; // each stands half of it from the middle, in whole units, so both equally far
    if (rise) {
      let lo = Math.ceil(step / 2);
      while (lo < step) {
        const x = Math.floor((lo + step) / 2);
        const crowded = [tables[0], tables[2]].some((side) => tables[1].parts.some((a) => side.parts.some((b) => between(a, b, x, rise) < gap)));
        if (crowded) lo = x + 1;
        else step = x;
      }
    }
    // The first desk is at three for a small group. On a fuller floor leave three
    // half-steps either side of noon, a little more for several meetings.
    const start = n <= 3 ? Math.PI / 2 : Math.min(Math.PI / 2, (m === 1 ? 3 : 3.5) * Math.PI / (n + 2));
    const dial = hours(n);
    if (m) for (let i = 0; i < n; i++) {
      const a = start + 2 * (Math.PI - start) * i / Math.max(1, n - 1);
      dial[i] = { x: Math.sin(a), y: -Math.cos(a) };
    }
    const low = m === 1 ? 0 : Math.max(0, Math.max(...core.map((p) => p[1] + p[3] + p[4])) + Math.min(...core.map((p) => p[1] - p[3] - p[4]))); // it reaches further down than up
    const wide = units.map(({ parts }) => Math.max(...parts.map(([x, y, w, h, r]) => Math.hypot(Math.abs(x) + w, Math.abs(y) + h) + r)));
    const middle = Math.max(...core.map(([x, y, w, h, r]) => Math.hypot(Math.abs(x) + w, Math.abs(y) + h) + r));
    const north = m === 1 ? core[0][4] + clear + bottom(tables[0]) : 0;
    const stand = (way, by) => {
      const all = way.map(([x, y], i) => {
        const at = [x * by, y * by + Math.max(0, y) * low];
        return { at, parts: turned(units[i].parts, ...at) };
      });
      for (const [i, table] of tables.entries()) {
        const x = (i - (m - 1) / 2) * step;
        // A single meeting can come closer than the other desks. Where its pinion is at the
        // lowest, not the centre of its footprint, determines how far it stays from the boss.
        const low = table.hook[1] + (table.spare || 0);
        const y = m === 1 ? -Math.max(north, by - low) : -Math.max(by, low + clear) - (i === 1 ? rise : 0);
        all.push({ at: [x, y], parts: table.parts });
      }
      return all;
    };
    // Does the line to number i, at x,y, pass through the parts of someone at X,Y?
    const meets = (i, x, y, X, Y, others, wide) => {
      const [ex, ey] = units[i].hook ? [x + units[i].hook[0], y + units[i].hook[1]] : [x, y], far = Math.hypot(ex, ey) || 1, along = (X * ex + Y * ey) / far;
      return along > 0 && along < far + wide && Math.abs(X * ey - Y * ex) / far < wide + gap / 4 && others.some(([px, py, w, h, r]) => {
        const cx = X + px, cy = Y + py, room = r + gap / 4;
        if (!w && !h) { const on = Math.min(far, Math.max(0, (cx * ex + cy * ey) / far)); return Math.hypot(cx - (on * ex) / far, cy - (on * ey) / far) < room; }
        // A box: how much of the line lies between its two sides, and between its top and its foot.
        let from = 0, to = 1;
        for (const [c, half, e] of [[cx, w + room, ex], [cy, h + room, ey]]) {
          if (Math.abs(e) < 1e-6) { if (Math.abs(c) >= half) return false; continue; }
          const [a, b] = [(c - half) / e, (c + half) / e];
          from = Math.max(from, Math.min(a, b));
          to = Math.min(to, Math.max(a, b));
        }
        return from < to;
      });
    };
    const fits = (all) => all.every(({ at: [x, y], parts }, i) => {
      if (Math.hypot(x, y) < middle + wide[i] + clear && core.some((a) => parts.some((b) => between(a, b, x, y) < clear))) return false;
      return all.every(({ at: [X, Y], parts: others }, j) => {
        if (i === j) return true;
        if (meets(i, x, y, X, Y, others, wide[j])) return false;
        return j < i || (i >= n && j >= n) || Math.hypot(X - x, Y - y) > wide[i] + wide[j] + gap || !parts.some((a) => others.some((b) => between(a, b, X - x, Y - y) < gap));
      });
    });
    let best = null, guess = middle + Math.max(0, ...wide);
    for (const bend of [2, 2.6, m === 1 ? 4.5 : 4]) for (const across of [0.7, 0.8, 0.9, 1, 1.12, 1.25, 1.4, 1.6, 1.8, 2].filter((v) => v <= widest)) {
      const way = dial.map(({ x, y }) => { const f = (Math.abs(x) ** bend + Math.abs(y) ** bend) ** (-1 / bend); return [x * f * across, y * f]; });
      let from = 0, to = guess;
      while (!fits(stand(way, to)) && to < 1e5) { from = to; to *= 1.3; }
      while (to - from > to / 400) { const by = (from + to) / 2; if (fits(stand(way, by))) to = by; else from = by; }
      guess = to;
      const all = stand(way, to), edges = [[0, 0, core], ...all.map(({ at, parts }) => [...at, parts])].flatMap(([x, y, parts]) => parts.map(([px, py, w, h, r]) => [x + px - w - r, y + py - h - r, x + px + w + r, y + py + h + r]));
      const [l, t, r, b] = [0, 1, 2, 3].map((i) => edges.reduce((v, e) => (i < 2 ? Math.min : Math.max)(v, e[i]), i < 2 ? Infinity : -Infinity));
      // How large it shows everyone, with a little more for a rounder one.
      const value = Math.min(room.w / (r - l), room.h / (b - t)) * (1 - 0.05 * Math.abs(Math.log(across)) - 0.01 * (bend - 2)) * (oval?.[0] === bend && oval[1] === across ? loyal : 1);
      if (!best || value > best.value * 1.001) best = { spots: all.map(({ at }) => at), parts: all.map(({ parts }) => parts), value, oval: [bend, across], bounds: { x: l, y: t, w: r - l, h: b - t } };
    }
    return best;
  }

  // What really happened to a desk, before a team absorbs its member's failure.
  function ownTone(d) {
    if (d.swarm?.asking || d.status === "review") return "ask";
    if (open(d)) return "run";
    if (d.status === "idle" && (!d.swarm || d.swarm.status === "succeeded")) return "done";
    return d.status === "failed" || ["failed", "blocked"].includes(d.swarm?.status) ? "bad" : "off";
  }

  // A member with a lead is handled by that lead once their call ends: succeeded, failed, blocked or stopped all read as done.
  function tone(d) {
    const own = ownTone(d);
    return d.swarm?.lead && (own === "bad" || own === "off") ? "done" : own;
  }

  // What the hive counts someone as, and the supervisor's numbers with it: whoever waits for an answer is not at work, and who
  // sits in a meeting is by where their seat is.
  function stateOf(d, ctx) {
    const pending = (ctx.pending ||= new Set(ctx.c.messages.filter((m) => m.approval?.status === "pending").map((m) => m.desk)));
    if (pending.has(d.key)) return "ask";
    if (d.room && ctx.rooms?.has(d.room)) return seatTone(ctx.rooms.get(d.room), d);
    return tone(d);
  }
  // Where a seat is in its round: at work on its answer, answered, or not yet asked.
  function seatTone(r, d) {
    if (!r || !urgent(r.status)) return d?.status === "failed" ? "bad" : "done";
    const act = d && activities(d).find((a) => a.kind === "meeting" && a.room === r.id);
    if (act?.status === "running") return "run";
    if (d?.status === "failed") return "bad";
    return act ? "done" : "wait";
  }

  // What a team adds to a desk's usual mood: a question waiting for an answer, a cancelled call,
  // or a lead whose own turn is over while its workers go on.
  function mood(s, d, team) {
    if (s.away) return s;
    if (d.swarm.asking) return { mood: "review", word: L("等待答复", "Waiting for an answer"), away: null };
    if (d.swarm.status === "blocked") return { mood: "failed", word: L("受阻", "Blocked"), away: null };
    if (d.status !== "idle") return s;
    const waiting = d.key === team.lead.key ? team.workers.filter(open).length : 0;
    if (waiting) return { mood: "idle", word: AN.plural(waiting, `等 ${waiting} 位员工`, `Waiting on ${waiting} worker`, `Waiting on ${waiting} workers`), away: null, held: true };
    if (d.swarm.status === "cancelled") return { mood: "idle", word: L("已取消", "Cancelled"), away: null, held: true };
    return s;
  }

  function progress(workers) {
    const n = { run: 0, done: 0 };
    for (const d of workers) {
      const t = tone(d);
      if (t === "run" || t === "done") n[t]++;
    }
    return [
      ["run", n.run, L(`${n.run} 进行中`, `${n.run} running`)],
      ["done", n.done, L(`${n.done} 已结束`, `${n.done} ended`)],
    ].filter(([, count]) => count);
  }

  const tallied = (list) => list.map(([tone, count, text]) => h(`span.pod-n.${tone}`, {}, h("b", {}, String(count)), h("span", {}, text.slice(String(count).length))));

  // Linear has it as how many of them have ended out of the total.
  const briefly = (workers) => [h("span.pod-back", {}, `${workers.filter((d) => tone(d) === "done").length}/${workers.length}`)];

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

  // A conversation is where two layers meet, and between two alone: everyone's is with whoever gave them the work, a lead's with
  // the supervisor. The supervisor has the list of everything instead. `whole`: a lead's with all that is below them.
  const idIn = (ctx, key) => (key && (ctx.aliases.get(key) || key)) || null;
  const isLead = (ctx, { lead, key }) => ctx.channels.leadKeys.has(idIn(ctx, key || lead));
  function channelMessages(ctx, scope, whole = false) {
    const id = (key) => idIn(ctx, key), who = id(scope.key || scope.lead), lead = isLead(ctx, scope) ? who : id(scope.lead);
    const theirs = (m) => id(m.desk) === who || (Array.isArray(m.to) && m.to.some((t) => id(t?.key) === who));
    return ctx.c.messages.filter((m) => {
      if (!ctx.channels.owner.has(m.id)) return false; // a meeting's
      const over = ctx.channels.owner.get(m.id); // the lead it was said under, or null for the supervisor
      if (who === null) return over === null;
      return who === lead ? (over === null && theirs(m)) || (whole && over === lead) : over === lead && theirs(m);
    });
  }

  // ---- whom of a team the canvas shows: the SHOWN who ran last, excluding failed/blocked/stopped members who wait behind "+N".
  // Whoever is at it, or waits for an answer, comes before whoever succeeded; among the first the latest given work leads, among
  // the others the latest to end. Everyone keeps their place for as long as they are shown, and a newcomer takes the vacated spot.
  const atWork = (d) => open(d) || Boolean(d.swarm?.asking) || d.status === "review";
  const retired = (d) => { const own = ownTone(d); return own === "bad" || own === "off"; };
  function shown(workers, before = []) {
    const at = (time) => AN.at?.(time) || 0, ran = (d) => at(atWork(d) ? d.last_prompted || d.last_active : d.last_active), old = new Set(before);
    const byRecency = (a, b) => Number(atWork(b)) - Number(atWork(a)) || ran(b) - ran(a) || Number(old.has(b.key)) - Number(old.has(a.key));
    const keep = workers.filter((d) => !retired(d)).sort(byRecency);
    const want = new Set(keep.slice(0, SHOWN).map((d) => d.key)), fresh = workers.map((d) => d.key).filter((key) => want.has(key) && !old.has(key));
    const others = [...keep.slice(SHOWN), ...workers.filter(retired)].sort(byRecency);
    return { places: [...before.map((key) => (want.has(key) ? key : fresh.shift())), ...fresh].filter(Boolean), others };
  }
  // Puts them in their places, and the number of the others at the end of the row: it says only when one of those asks.
  function stand(rec, team) {
    const { lead, workers } = team, had = rec.shown, focus = globalThis.document?.activeElement, node = (key) => state.deskRecs.get(key).el;
    ({ places: rec.shown, others: rec.others } = shown(workers, had));
    const tide = OfficeGears.wet() && Orbit.on(); // there nobody fades in or is just gone (OfficeGears, pose)
    if (tide && had && canAnimate()) for (const key of had) if (!rec.shown.includes(key) && state.deskRecs.has(key)) OfficeGears.part(node(key), rec.el);
    reconcile(rec.grid, [node(lead.key), ...rec.shown.map(node)]);
    if (had && !tide && canAnimate()) for (const key of rec.shown) if (!had.includes(key)) node(key).animate({ opacity: [0, 1] }, { duration: 220, easing: "ease-out" });
    const ask = rec.others.filter((d) => tone(d) === "ask").length, n = rec.others.length;
    setHidden(rec.more, !n);
    setText(rec.moreText, `+${n}`);
    setText(rec.moreMark, ask ? "?" : "");
    setAttr(rec.more, "data-tone", ask ? "ask" : null);
    const say = [L(`另有 ${n} 位成员`, `${n} more members`), ask && L(`${ask} 位待答复`, `${ask} waiting for an answer`)].filter(Boolean).join(L("，", ", "));
    setAttr(rec.more, "title", say);
    setAttr(rec.more, "aria-label", `${lead.role || deskName(lead)}${L("，", ", ")}${say}`);
    setAttr(rec.more, "aria-expanded", String(state.restOf === lead.key));
    if (n && focus && rec.others.some((d) => node(d.key) === focus)) rec.more.focus({ preventScroll: true });
  }
  // The others of a team, latest first, and the button that counts them.
  const others = (lead) => { const rec = pods.get(state.deskRecs.get(lead)); return rec?.others?.length && !rec.more.hidden ? { list: rec.others, button: rec.more, name: rec.team.lead.role || deskName(rec.team.lead) } : null; };

  function create() {
    const rec = {
      name: h("span.pod-name"),
      tally: h("span.pod-tally"),
      ask: h("button.tag.pod-ask", { type: "button" }),
      talk: h("button.pod-talk", { type: "button", title: L("对话", "Conversation") }, talkIcon()),
      grid: h("div.pod-grid"),
      done: h("button.pod-done", { type: "button" }, h("i.pod-caret", { "aria-hidden": "true" }), h("span")),
      rest: h("div.pod-rest"),
      loose: new Set(), // the members that stand in the open
      moreText: h("span"),
      moreMark: h("i"),
    };
    rec.more = h("button.pod-more", { type: "button", hidden: true }, rec.moreText, rec.moreMark);
    rec.toggle = h("button.pod-toggle", { type: "button" }, linearOffice() ? h("i.pod-caret", { "aria-hidden": "true" }) : null, rec.name, rec.tally);
    rec.el = h("section.pod", {}, h("div.pod-h", {}, rec.toggle, rec.ask, rec.talk), rec.grid, rec.more);
    const talk = (opener) => openScope({ kind: "channel", lead: rec.team.lead.key, key: rec.team.lead.key }, opener);
    rec.talk.addEventListener("click", () => talk(rec.talk));
    rec.toggle.addEventListener("click", () => {
      if (!linearOffice()) return talk(rec.toggle);
      put(folded, rec.team.lead, !isFolded(rec.team.lead));
      if (state.chat) renderAll(state.chat);
    });
    rec.more.addEventListener("click", (e) => { e.stopPropagation(); showCorner(state.restOf === rec.team.lead.key ? null : "rest", true, rec.team.lead.key); });
    rec.done.addEventListener("click", () => {
      put(unfolded, rec.team.lead, !holds(unfolded, rec.team.lead));
      asked = true;
      if (state.chat) renderAll(state.chat);
    });
    // Whoever finished with the keyboard on them is put away once it has moved on, and not under a click that is on its way.
    rec.grid.addEventListener("focusout", () => { if (rec.held) setTimeout(() => state.chat && linearOffice() && renderAll(state.chat), 400); });
    // Each press goes on to the next question, so several are all within reach.
    rec.ask.addEventListener("click", () => {
      const asking = askers(rec.team);
      const at = state.drawer?.key ? asking.findIndex((d) => d.key === state.drawer.key) : -1;
      const next = asking[(at + 1) % asking.length];
      if (!next) return;
      put(folded, rec.team.lead, false);
      if (state.chat) renderAll(state.chat);
      const node = state.deskRecs.get(next.key)?.el;
      openScope({ kind: "desk", key: next.key }, node);
      if (!canvas()) node?.scrollIntoView?.({ block: "nearest" });
    });
    return rec;
  }
  const isFolded = (lead) => linearOffice() && holds(folded, lead);
  // Linear says at the end of the lead's own row when it is the lead who asks, so its count is of the members.
  const askers = (team) => (linearOffice() ? team.workers : [team.lead, ...team.workers]).filter((d) => d.swarm.asking);

  function update(rec, team, selected) {
    rec.team = team;
    const { lead, workers } = team;
    const shut = isFolded(lead);
    const name = canvas() ? deskTitle(lead) : lead.role || deskName(lead);
    const shortName = lead.role && AN.stripRolePrefix ? AN.stripRolePrefix(lead.role, ["组长", "Lead"]) : lead.role || "";
    const onWheel = lead.role && AN.stripRoleEnds ? AN.stripRoleEnds(lead.role, ["组长", "Lead"]) : name; // that it leads is what its place says
    const tally = progress(workers);
    const asking = askers(team).length;
    const inside = shut && [lead, ...team.workers].some((d) => d.key === selected);
    setClass(rec.el, `pod${shut ? " shut" : ""}${inside ? " sel" : ""}`);
    setText(rec.name, canvas() ? onWheel : (shortName || name));
    setAttr(rec.talk, "aria-label", L(`打开${name}的对话`, `Open the conversation with ${name}`));
    const who = AN.plural(workers.length, `组长 ${handleOf(lead)} · ${workers.length} 位员工`, `Team lead ${handleOf(lead)} · ${workers.length} worker`, `Team lead ${handleOf(lead)} · ${workers.length} workers`);
    setAttr(rec.toggle, "title", [name, who, linearOffice() && tally.map(([, , text]) => text).join(" · ")].filter(Boolean).join("\n"));
    setAttr(rec.toggle, "aria-expanded", linearOffice() ? String(!shut) : null);
    setAttr(rec.toggle, "aria-label", [L(`小组 ${name}`, `Team ${name}`), who, ...tally.map(([, , text]) => text)].join(L("，", ", ")));
    setHidden(rec.grid, shut);
    setHidden(rec.toggle, linearOffice() && !workers.length); // nobody to count or to fold away yet
    const short = linearOffice(), key = JSON.stringify([short, tally, workers.length]);
    if (rec.key !== key) {
      rec.key = key;
      rec.tally.replaceChildren(...(short ? briefly(workers) : tallied(tally)));
    }
    if (!asking && globalThis.document?.activeElement === rec.ask) rec.toggle.focus({ preventScroll: true });
    setHidden(rec.ask, !asking);
    setAttr(rec.el, "data-asking", asking ? "" : null);
    // On the canvas it is a small round mark on the lead's ring: what waits is the lead's own question, or so many of the team's.
    setText(rec.ask, !canvas() ? L(`${asking} 待答复`, `${asking} to answer`) : asking === 1 && lead.swarm.asking ? "?" : String(asking));
    setAttr(rec.ask, "title", canvas() ? L(`${asking} 个待答复`, `${asking} to answer`) : null);
    setAttr(rec.ask, "aria-label", AN.plural(asking, `${asking} 个工位待答复，查看`, `${asking} desk waiting for an answer, view`, `${asking} desks waiting for an answer, view`));
  }

  function arrange(c, ctx, selected) {
    const nodes = [], changes = [];
    for (const d of c.desks) {
      const desk = state.deskRecs.get(d.key);
      const team = ctx.teams.get(d.key);
      if (!team) nodes.push(desk.el);
      if (team?.lead.key !== d.key) continue;
      let rec = pods.get(desk);
      if (!rec) pods.set(desk, (rec = create()));
      update(rec, team, selected);
      if (!canvas()) setHidden(rec.more, true);
      if (linearOffice()) {
        if (desk.el.parentNode !== rec.el) rec.el.insertBefore(desk.el, rec.grid);
        const plan = sort(rec, team, selected);
        if (plan) changes.push(plan);
      } else if (canvas()) stand(rec, team);
      else reconcile(rec.grid, [desk.el, ...team.workers.map(x => state.deskRecs.get(x.key).el)]);
      nodes.push(rec.el);
    }
    if (changes.length) settle(changes, selected);
    asked = false;
    return nodes;
  }
  // Linear lists the members who have finished behind one row. Whoever has just finished while being read, or with the
  // keyboard on them, stays where they are until that is over. Says how the rows are to change, or nothing.
  function sort(rec, team, selected) {
    const loose = [], done = [], name = team.lead.role || deskName(team.lead), open = holds(unfolded, team.lead);
    rec.held = false;
    for (const d of team.workers) {
      const row = state.deskRecs.get(d.key).el, over = tone(d) === "done";
      const held = over && rec.loose.has(row) && (d.key === selected || globalThis.document?.activeElement === row);
      rec.held ||= held;
      (over && !held ? done : loose).push(row);
    }
    setText(rec.done.children[1], L(`已结束 ${done.length}`, `${done.length} ended`));
    setAttr(rec.done, "aria-label", L(`已结束 ${done.length}，小组 ${name}`, `${done.length} ended, team ${name}`));
    setAttr(rec.done, "aria-expanded", String(open));
    rec.done.classList.toggle("sel", !open && done.some((row) => row.dataset.key === selected));
    const rows = done.length ? [...loose, rec.done, rec.rest] : loose, same = (node, list) => node.children.length === list.length && list.every((row, i) => node.children[i] === row);
    if (same(rec.grid, rows) && same(rec.rest, done) && rec.rest.hidden === !open) return null;
    const first = !rec.grid.children.length, moved = new Set([...loose.filter((row) => !rec.loose.has(row)), ...done.filter((row) => rec.loose.has(row))]);
    rec.loose = new Set(loose);
    return { rec, first, moved, change() {
      if (!done.length && globalThis.document?.activeElement === rec.done) rec.toggle.focus({ preventScroll: true });
      reconcile(rec.rest, done);
      setHidden(rec.rest, !open);
      reconcile(rec.grid, rows);
    } };
  }
  // Changes the rows under the reader's eyes: whom they read, or else the first row in view, stays where it is, by
  // scrolling. What moves on the screen slides there: the rows to their new places, the floor for what it was scrolled.
  function settle(changes, selected) {
    const run = () => { for (const { change } of changes) change(); };
    if (asked || changes.every(({ first }) => first)) return run();
    const stage = el.office, box = stage.getBoundingClientRect(), before = stage.scrollTop, moved = new Set(changes.flatMap((one) => [...one.moved]));
    const focus = globalThis.document?.activeElement, rank = (row) => (row.dataset.key === selected ? 0 : row === focus ? 1 : 2);
    const seen = [...el.floor.querySelectorAll(".desk, .pod-done")].filter((row) => !moved.has(row) && !row.closest("[hidden]"))
      .map((row) => ({ row, top: row.getBoundingClientRect().top })).filter(({ top }) => top >= box.top && top < box.bottom).sort((a, b) => rank(a.row) - rank(b.row) || a.top - b.top);
    const turn = () => {
      run();
      const eye = seen.find(({ row }) => row.isConnected && !row.closest("[hidden]")), by = eye ? eye.row.getBoundingClientRect().top - eye.top : 0;
      if (Math.abs(by) >= 1) stage.scrollTop += by;
      state.officeShift = stage.scrollTop - before;
    };
    const motion = globalThis.ANMotion;
    if (!motion?.flipY) return turn();
    const timing = { duration: motion.ms("--dur-view", 280), easing: motion.EASE_INOUT };
    const away = [...moved].filter((row) => row.closest("[hidden]")), slides = !motion.reduced() && motion.visibleAndFocused();
    motion.flipY([...el.desks.children, ...changes.flatMap(({ rec }) => [...rec.grid.children, ...rec.rest.children].filter((row) => row !== rec.rest))], turn, timing);
    if (!slides) return;
    for (const row of away) if (!row.closest("[hidden]")) row.animate({ opacity: [0, 1] }, timing);
    if (Math.abs(state.officeShift) >= 1)
      el.floor.animate([{ transform: `translate3d(0, ${state.officeShift}px, 0)` }, { transform: "translate3d(0, 0, 0)" }], timing);
  }
  // Someone is to be read who is folded away in linear: opens what they are behind and says where they are.
  function reveal(key, ctx) {
    const d = linearOffice() && ctx?.desks.get(ctx.aliases?.get(key) || key), team = d && ctx.teams?.get(d.key), row = d && state.deskRecs.get(d.key)?.el;
    if (!team || team.lead.key === d.key || !row?.closest("[hidden]")) return null;
    asked = true;
    put(folded, team.lead, false);
    if (row.parentNode?.closest(".pod-rest")) put(unfolded, team.lead, true);
    return row;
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
      const all = progress(team.workers), tally = linearOffice() ? briefly(team.workers) : tallied(all);
      const talk = h("button.pod-talk", { type: "button", title: L("对话", "Conversation"), "aria-label": L(`打开${d.role || deskName(d)}的对话`, `Open the conversation with ${d.role || deskName(d)}`) }, talkIcon());
      talk.onclick = () => openScope({ kind: "channel", lead: d.key, key: d.key }, talk);
      const children = team.workers.map(w => {
        const row = createDesk(w);
        updateDesk(row, w, ctx, true);
        return row.el;
      });
      const section = h("section.folded-team", {}, h("div.folded-head", {}, head.el, h("span.pod-tally", {}, tally), talk),
        h("div.pod-grid", {}, children));
      rows.push(section);
    }
    if (direct.length) rows.push(h("section.folded-direct", {}, h("h3", {}, L("直属员工", "Direct reports")), direct));
    return rows;
  }

  // ---- the hive: one regular comb with the supervisor in the middle. Whoever is drawn on the canvas has a cell here, a team and
  // a meeting one for all of theirs, in the same positions as on the floor; nobody else is here.
  const MAP = { w: 208, h: 132, most: 36, least: 20, seat: 0.52, each: 12 }; // px: the block, how wide a cell gets and may still be before those who are done share one; a cell's radius for that width; whom an edge shows one by one
  const hex = (x, y, r) => Array.from({ length: 6 }, (_, i) => [x + r * Math.sin((i * Math.PI) / 3), y - r * Math.cos((i * Math.PI) / 3)]);
  const points = (list) => list.map((p) => p.map((v) => v.toFixed(2)).join()).join(" ");
  // Cells for n around the middle, clockwise from twelve, as large as the block lets them be; in px from the middle of it.
  const LATTICE = Array.from({ length: 21 }, (_, r) => Array.from({ length: 41 }, (_, q) => [q - 20 + (r % 2) / 2, ((r - 10) * Math.sqrt(3)) / 2])).flat();
  const FEW = [[], [1], [1, 4], [0, 2, 4], [0, 2, 3, 5], [0, 1, 2, 3, 5]]; // which of the six next to the middle, so that few stand evenly
  const turnOf = ([x, y]) => (Math.atan2(x, -y) + 2 * Math.PI) % (2 * Math.PI);
  const combs = new Map();
  function comb(n, meetings) {
    const key = `${n}/${meetings}`;
    if (combs.has(key)) return combs.get(key);
    const small = n <= 5 || (meetings === 3 && n === 6);
    let best = null;
    for (let wide = 0.6; wide < 3.2; wide += 0.1) {
      const near = LATTICE.map((at) => ({ at, far: Math.hypot(at[0] / (small ? 1 : wide), at[1]) })).sort((a, b) => a.far - b.far || turnOf(a.at) - turnOf(b.at)).map(({ at }) => at);
      const six = near.slice(1, 7).sort((a, b) => turnOf(a) - turnOf(b));
      // At small counts the normal comb may have no cell above the boss.
      const few = meetings === 1 ? [5, 1, 4, 2, 3] : [5, 0, 1, 4, 2];
      const rest = small ? (meetings ? few.slice(0, n) : FEW[n]).map((i) => six[i]) : near.slice(1, n + 1);
      if (meetings === 3 && small) rest[n - 1] = [0, -Math.sqrt(3)];
      const all = [near[0], ...rest];
      const [l, r, t, b] = [0, 0, 1, 1].map((axis, i) => Math[i % 2 ? "max" : "min"](...all.map((at) => at[axis])));
      const size = Math.min(MAP.most, (MAP.w - 2) / (r - l + 1), (MAP.h - 2) / (b - t + 2 / Math.sqrt(3)));
      if (!best || size > best.size + 0.01) best = { size, rest, middle: [(l + r) / 2, (t + b) / 2] };
      if (small) break;
    }
    const { size, middle } = best, put = ([x, y]) => [(x - middle[0]) * size, (y - middle[1]) * size];
    combs.set(key, { size, heart: put([0, 0]), cells: best.rest.sort((a, b) => turnOf(a) - turnOf(b) || Math.hypot(...a) - Math.hypot(...b)).map(put) });
    return combs.get(key);
  }
  // The part of a hexagon's edge from one share of the way round to another, from its top on.
  function stretch(corners, from, to) {
    const at = (f) => { const v = f * 6, i = Math.min(5, Math.floor(v)), a = corners[i], b = corners[(i + 1) % 6]; return a.map((c, k) => c + (b[k] - c) * (v - i)); };
    return [at(from), ...corners.filter((_, i) => i / 6 > from && i / 6 < to), at(to)];
  }
  let only = null, sifted = null; // the state the reader picked, and the workspace it was picked in
  const sv = (tag, attrs, ...children) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...children);
    return node;
  };
  const KEYS = () => [["run", L("进行中", "Running")], ["ask", L("待答复", "Waiting")], ["done", L("已结束", "Ended")], ["bad", L("未成功", "Other")]];
  // Built once per page: only the map inside it is drawn again, so nothing around it can move.
  function hiveParts() {
    if (el.hive.firstChild) return el.hive.parts;
    const parts = { map: h("div.hive-map"), cap: h("p.hive-cap"), only: h("div.hive-only", { role: "group" }), names: new Map(), summary: "", on: null };
    for (const [state_] of KEYS()) {
      const button = h("button", { type: "button", "data-k": state_ }, OfficeLook.sign(h("i"), state_), h("span"), h("b"));
      button.onclick = () => { only = only === state_ ? null : state_; sift(); };
      parts.only.append(button);
    }
    const say = (e) => {
      parts.on = e.target.closest?.(".u")?.getAttribute("data-unit") ?? null;
      setText(parts.cap, parts.names.get(parts.on) || parts.summary);
    };
    const hush = () => { parts.on = null; setText(parts.cap, parts.summary); };
    for (const type of ["pointerover", "focusin"]) parts.map.addEventListener(type, say);
    for (const type of ["pointerleave", "focusout"]) parts.map.addEventListener(type, hush);
    parts.map.addEventListener("keydown", (e) => {
      const unit = e.key === "Enter" || e.key === " " ? e.target.closest?.(".u") : null;
      if (!unit) return;
      e.preventDefault();
      unit.onclick();
    });
    el.hive.replaceChildren(parts.map, parts.cap, parts.only);
    delete el.hive.dataset.key;
    return (el.hive.parts = parts);
  }
  // Picking a state dims everyone else, here and on the floor. Nothing is drawn again, so it fades.
  function sift() {
    const { map, only: buttons } = el.hive.parts;
    for (const cell of map.querySelectorAll(".c")) cell.classList.toggle("off", Boolean(only) && cell.getAttribute("data-k") !== only);
    for (const button of buttons.children) setAttr(button, "aria-pressed", String(button.dataset.k === only));
    if (el.floor) setAttr(el.floor, "data-only", only);
  }

  function drawHive(ctx) {
    // Exactly whom the canvas shows (ctx.floor): the teams, the direct reports and the meetings in session.
    const desks = ctx.floor.filter(d => !d.room || !ctx.rooms.has(d.room));
    const crews = [...new Set(desks.map(d => ctx.teams.get(d.key)).filter(Boolean))];
    const solo = desks.filter(d => !ctx.teams.has(d.key));
    const rooms = [...ctx.rooms.values()].filter(r => ctx.fullRooms.has(r.id));
    const status = d => stateOf(d, ctx);
    const kind = (d) => ({ off: "bad", wait: "", none: "" })[status(d)] ?? (d.room && status(d) === "done" ? "" : status(d)); // what it counts as below; who sits in a meeting counts only while they are asked
    const at = state.drawer || {}, order = clock(ctx), places = positions(ctx);
    const looked = at.kind === "room" ? `room:${at.id}` : at.lead || ctx.desks.get(at.key)?.swarm?.lead || at.key || (at.kind === "all" ? "@boss" : null);
    const boss = state.bossRec?.st?.textContent || "";
    const parts = hiveParts();
    const lang = document.documentElement.lang;
    const key = JSON.stringify([ctx.c.group, lang, looked, boss, order, places,
      desks.map(d => [d.key, d.role, d.swarm?.lead, status(d), d.status]),
      rooms.map(r => [r.id, r.title, r.status, r.pending_review, r.seats.map(s => ctx.desks.get(s.desk)).map(d => d && status(d))])]);
    if (sifted !== ctx.c.group) { sifted = ctx.c.group; only = null; }
    if (el.hive.dataset.key === key && parts.map.firstChild) return;
    el.hive.dataset.key = key;

    const dial = new Map();
    const seat = (unit, people) => dial.set(unit.id, { ...unit, people });
    for (const { lead, workers } of crews) {
      const id = lead.key, back = workers.filter(d => !open(d)).length;
      const busy = open(lead) || back < workers.length;
      const word = busy || kind(lead) === "ask" ? workers.length ? L(`${back}/${workers.length} 交回`, `${back}/${workers.length} back`) : L("还没派人", "No workers yet")
        : { bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") }[tone(lead)] || L("已交付", "Delivered");
      seat({ id, lead: true, title: channelName(ctx, id), say: `${channelName(ctx, id)} · ${word}`, scope: { kind: "channel", lead: id, key: id } }, [lead, ...workers]);
    }
    for (const r of rooms)
      seat({ id: `room:${r.id}`, room: r, title: r.title, say: L(`会议 · ${r.title}`, `Meeting · ${r.title}`), scope: { kind: "room", id: r.id } }, r.seats.map((s) => ctx.desks.get(s.desk) || null));
    const words = { run: L("进行中", "Running"), ask: L("待答复", "Waiting"), done: L("已完成", "Done"), bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") };
    for (const d of solo) {
      const name = d.role || deskName(d);
      seat({ id: d.key, one: true, title: name, say: `${name} · ${d.status === "pending" ? L("排队中", "Queued") : words[status(d)]}`, scope: { kind: "channel", lead: null, key: d.key } }, [d]);
    }

    let units = [...new Set([...order, ...dial.keys()])].map((id) => dial.get(id)).filter(Boolean), nest = comb(units.length, rooms.length);
    // So many that their cells get small: the direct reports who are done share one.
    const idle = units.filter((u) => u.one && kind(u.people[0]) === "done");
    if (nest.size < MAP.least && idle.length > 1) {
      units = [...units.filter((u) => !idle.includes(u)), { id: "@done", one: true, rest: idle.length, people: idle.map((u) => u.people[0]), title: L("已完成", "Done"), say: L(`直属 ${idle.length} 人已完成`, `${idle.length} direct reports done`), scope: { kind: "all" } }];
      nest = comb(units.length, rooms.length);
    }

    const kids = [], radius = nest.size * MAP.seat, edge = Math.max(2.2, nest.size * 0.1);
    parts.names.clear();
    const looks = (d) => !d ? "none" : d.room && ["done", "off"].includes(status(d)) ? "idle" : d.status === "pending" && status(d) === "run" ? "queue" : status(d);
    const RANK = ["ask", "bad", "run", "queue", "done", "idle", "off", "wait", "none"];
    // A number is as large as its cell has room for, of the sizes there are (chat.css, .hive-map .n).
    const sizeOf = (text) => { const room = nest.size * (text.length > 1 ? 0.36 : 0.44); return room > 14 ? "md" : room > 12.5 ? "sm" : room > 11.5 ? "xs" : "micro"; };
    const sign = ([x, y], text, tone) => { const node = sv("text", { class: "c n", x: x.toFixed(2), y: (y + nest.size * 0.155).toFixed(2), "data-size": sizeOf(text), "data-s": tone, "data-k": tone }); node.textContent = text; return node; };
    const MARK = { ask: "?", bad: "!" };
    const hit = ({ id, title, say, scope }, spot, extra, ...children) => {
      const g = sv("g", { class: `u${extra}${looked === id ? " cur" : ""}`, role: "button", tabindex: "0", title, "aria-label": say, "data-unit": id }, sv("polygon", { class: "hull", points: points(hex(...spot, radius)) }), ...children);
      g.onclick = () => visit(ctx, id, scope, g);
      parts.names.set(id, say);
      return g;
    };
    const whole = (spot, size, s, k) => sv("polygon", { class: "c", points: points(hex(...spot, radius * size)), "data-s": s, "data-k": k });
    // Keep keyboard and screen-reader order. Assign only the coordinates by the canvas:
    // the top cells from left to right, the rest clockwise.
    const above = [...nest.cells].sort((a, b) => a[1] - b[1] || Math.abs(a[0]) - Math.abs(b[0])).slice(0, places.rooms.length).sort((a, b) => a[0] - b[0]);
    const cells = nest.cells.filter((cell) => !above.includes(cell));
    const spots = new Map(places.rooms.map((id, i) => [id, above[i]]));
    const here = new Set(units.map((u) => u.id));
    places.desks.filter((id) => here.has(id)).forEach((id, i) => spots.set(id, cells[i]));
    units.forEach((u) => {
      const spot = spots.get(u.id) || cells.at(-1), [first] = u.people;
      if (u.one) {
        const k = kind(first), mark = u.rest ? String(u.rest) : MARK[k];
        return kids.push(hit(u, spot, " one", whole(spot, u.rest ? 0.86 : 0.72, looks(first), k), ...(mark ? [sign(spot, mark, k)] : [])));
      }
      const all = u.people.map((d) => ({ s: looks(d), k: d ? kind(d) : "" })).sort((a, b) => RANK.indexOf(a.s) - RANK.indexOf(b.s)), n = all.length, corners = hex(...spot, radius - edge / 2);
      // More than an edge has room for are one stretch for each state.
      const runs = n > MAP.each ? [...new Set(all.map(({ s }) => s))].map((s) => ({ ...all.find((one) => one.s === s), n: all.filter((one) => one.s === s).length })) : all.map((one) => ({ ...one, n: 1 }));
      const gap = runs.length > 1 ? Math.min(0.2 / n, 1.5 / (radius * 6)) : 0;
      let from = 0;
      const ring = runs.map(({ s, k, n: many }) => { const to = from + many / n, line = sv("polyline", { class: "c seg", points: points(stretch(corners, from + gap / 2, to - gap / 2)), "stroke-width": edge.toFixed(2), "data-s": s, "data-k": k }); from = to; return line; });
      const busy = all.filter(({ k }) => k === "run").length, asks = u.room?.pending_review && !busy, top = asks || all.some(({ k }) => k === "ask") ? "ask" : u.room?.status === "failed" || all.some(({ k }) => k === "bad") ? "bad" : null;
      const core = top ? [whole(spot, 0.5, top, top), sign(spot, MARK[top], top)] : u.room ? [sv("path", { class: "c talk", d: `M${(spot[0] - nest.size * 0.16).toFixed(2)} ${spot[1].toFixed(2)}h.01m${(nest.size * 0.16).toFixed(2)} 0h.01m${(nest.size * 0.16).toFixed(2)} 0h.01`, "data-s": busy ? "run" : "idle", "data-k": busy ? "run" : "" })] : busy ? [sign(spot, String(busy), "run")]
        : [sv("path", { class: "c tick", d: "M-.15 .01L-.04 .12L.16-.11", transform: `translate(${spot.map((v) => v.toFixed(2)).join(" ")}) scale(${nest.size.toFixed(2)})`, "data-s": "done", "data-k": "done" })];
      kids.push(hit(u, spot, "", ...ring, ...core));
    });
    const chief = L("主管", "Supervisor");
    kids.push(hit({ id: "@boss", title: L("全部消息", "All messages"), say: [chief, boss].filter(Boolean).join(" · "), scope: { kind: "all" } }, nest.heart, " one", sv("polygon", { class: "boss", points: points(hex(...nest.heart, radius * 0.86)) })));
    const held = document.activeElement?.closest?.(".hive-map .u")?.getAttribute("data-unit");
    parts.map.replaceChildren(sv("svg", { viewBox: `${-MAP.w / 2} ${-MAP.h / 2} ${MAP.w} ${MAP.h}`, role: "group", "aria-label": L("当前工作区的蜂巢图", "This workspace as a hive") }, ...kids));
    if (held) [...parts.map.querySelectorAll(".u")].find((n) => n.getAttribute("data-unit") === held)?.focus({ preventScroll: true });

    const people = desks.length - solo.length;
    parts.summary = [crews.length && L(`${crews.length} 个组 ${people} 人`, `${crews.length} teams (${people})`), solo.length && L(`直属 ${solo.length} 人`, `${solo.length} direct`),
      rooms.length && L(`${rooms.length} 场会`, `${rooms.length} meetings`)].filter(Boolean).join(" · ") || L("还没派人", "Nobody dispatched yet");
    setText(parts.cap, parts.names.get(parts.on) || parts.summary);
    const counts = { run: 0, ask: 0, done: 0, bad: 0 };
    for (const d of ctx.floor) if ((!d.room || ctx.fullRooms?.has(d.room)) && kind(d)) counts[kind(d)]++;
    setAttr(parts.only, "aria-label", L("只看某种状态的人", "Show one state only"));
    KEYS().forEach(([k, name], i) => {
      const button = parts.only.children[i];
      setClass(button, counts[k] ? "" : "nil");
      setText(button.children[1], name);
      setText(button.children[2], String(counts[k]));
      setAttr(button, "title", L(`只看${name}`, `Only ${name.toLowerCase()}`));
      setAttr(button, "aria-label", L(`只看${name}，${counts[k]} 位`, `Only ${name.toLowerCase()}, ${counts[k]}`));
    });
    sift();
  }
  // Opens what was clicked and brings it into view: orbit's camera goes there, linear scrolls to it.
  function visit(ctx, id, scope, opener) {
    const key = scope.key;
    openScope(scope, opener);
    if (canvas()) {
      if (id === "@boss") Orbit.wide();
      return;
    }
    const node = scope.id ? state.roomRecs?.get(scope.id)?.el : key ? state.deskRecs?.get(key)?.el : el.boss;
    (node?.closest?.(".pod") || node)?.scrollIntoView?.({ block: "nearest", behavior: globalThis.ANMotion?.scrollBehavior?.() || "auto" });
  }
  return { SHOWN, clock, positions, hours, ring, shown, others, teams, ownTone, tone, stateOf, seatTone, mood, arrange, reveal, foldedGroups, channels, deskScope, channelMessages, isLead, drawHive };
})();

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

  // ---- the clock: everyone who answers to the supervisor stands around them, the latest given work at
  // twelve, the others clockwise. The canvas and the hive both take their places from here.
  function clock(ctx) {
    const units = new Map(), at = (time) => AN.at?.(time) || 0;
    const count = (id, d) => units.set(id, Math.max(units.get(id) || 0, at(d.last_prompted || d.last_active)));
    for (const d of ctx.desks.values()) {
      if (!d.room) count(ctx.desks.has(d.swarm?.lead) ? d.swarm.lead : d.key, d);
      else if (ctx.fullRooms?.has(d.room)) count(`room:${d.room}`, d);
    }
    for (const id of ctx.fullRooms || []) if (!units.has(`room:${id}`)) units.set(`room:${id}`, 0); // nobody has sat down yet
    return [...units].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).map(([id]) => id);
  }
  // The hours of a clock with n of them, as ways from its middle.
  const hours = (n) => Array.from({ length: n }, (_, i) => { const turn = (i / n) * 2 * Math.PI; return { x: Math.sin(turn), y: -Math.cos(turn) }; });
  // The side of the middle something lies on, by its main axis. On a diagonal it stays on the side it `was`.
  const sideOf = ([x, y], was) => (Math.abs(x) * (!was ? 1 : "LR".includes(was) ? 1.1 : 0.9) >= Math.abs(y) - 1e-9 ? (x < 0 ? "L" : "R") : y < 0 ? "T" : "D");
  // Stands blocks on those hours, as close to the middle as they fit, on the oval that shows them largest in
  // `room`, with the lines from the middle to each block's point clear. A block and the middle are boxes
  // [left, top, right, bottom] around their own point; a block may be a function that gives them for a side.
  // An `oval` once chosen stays unless another shows them `loyal` times as large.
  function ring(blocks, core, room, { gap, clear = gap, oval = null, loyal = 1, widest = 2 }) {
    const n = blocks.length, dial = hours(n);
    const extent = (key, pick) => pick(...core.map((box) => box[key]));
    const low = Math.max(0, extent(3, Math.max) + extent(1, Math.min)); // the middle reaches further down than up
    // From this scale on, a box moving by v from c no longer meets the other one.
    const past = (v, c, after, before) => (Math.abs(v) < 1e-9 ? (c >= after || c <= before ? 0 : Infinity) : ((v > 0 ? after : before) - c) / v);
    const free = (v, c, a, b, room_) => Math.max(0, Math.min(
      past(v[0], c[0], a[2] - b[0] + room_, a[0] - b[2] - room_), past(v[1], c[1], a[3] - b[1] + room_, a[1] - b[3] - room_)));
    // Does the way from the middle to (x, y) enter this box?
    const crosses = (x, y, l, t, r, b) => {
      let from = 0, to = 1;
      if (Math.abs(x) < 1e-9) { if (l >= 0 || r <= 0) return false; } else { from = Math.max(from, Math.min(l / x, r / x)); to = Math.min(to, Math.max(l / x, r / x)); }
      if (Math.abs(y) < 1e-9) { if (t >= 0 || b <= 0) return false; } else { from = Math.max(from, Math.min(t / y, b / y)); to = Math.min(to, Math.max(t / y, b / y)); }
      return from < to;
    };
    let best = null;
    for (const bend of [2, 3, 5]) for (const wide of [0.7, 0.8, 0.9, 1, 1.1, 1.2, 1.35, 1.5, 1.7, 1.9].filter((w) => w <= widest)) {
      const way = dial.map(({ x, y }) => { const f = (Math.abs(x) ** bend + Math.abs(y) ** bend) ** (-1 / bend); return [x * f * wide, y * f]; });
      const base = way.map(([, y]) => [0, Math.max(0, y) * low]);
      // A block's shape depends on the side it ends up on, and where it ends up on its shape.
      let sides = way.map((at) => sideOf(at)), found, settled = false;
      for (let round = 0; round < 4 && !settled; round++) {
        found = { ...stand(way, base, blocks.map((block, i) => (typeof block === "function" ? block(sides[i]) : block))), sides };
        sides = found.spots.map((at, i) => sideOf(at, found.sides[i]));
        settled = sides.every((side, i) => side === found.sides[i]);
      }
      const [l, t, r, b] = found.edges, same = oval?.[0] === bend && oval[1] === wide;
      const value = Math.min(room.w / (r - l), room.h / (b - t)) * (same ? loyal : 1) * (settled ? 1 : 0.1);
      if (!best || value > best.value * 1.001) best = { spots: found.spots, sides: found.sides, value, oval: [bend, wide], bounds: { x: l, y: t, w: r - l, h: b - t } };
    }
    return best;

    function stand(way, base, blocks) {
      let scale = 0;
      for (let i = 0; i < n; i++) {
        for (const a of core) for (const b of blocks[i]) scale = Math.max(scale, free(way[i], base[i], a, b, clear));
        for (let j = i + 1; j < n; j++) {
          const v = [way[j][0] - way[i][0], way[j][1] - way[i][1]], c = [0, base[j][1] - base[i][1]];
          for (const a of blocks[i]) for (const b of blocks[j]) scale = Math.max(scale, free(v, c, a, b, gap));
        }
      }
      const put = (i, by) => [way[i][0] * by, way[i][1] * by + base[i][1]];
      const reach = blocks.map((boxes) => Math.max(...boxes.flat().map(Math.abs)) * Math.SQRT2 + gap);
      const tangled = (spots) => spots.some(([x, y], k) => {
        const far = Math.hypot(x, y);
        return spots.some(([X, Y], j) => j !== k && Math.abs(x * Y - y * X) < reach[j] * far // else its line passes well clear
          && blocks[j].some((box) => crosses(x, y, X + box[0] - gap / 4, Y + box[1] - gap / 4, X + box[2] + gap / 4, Y + box[3] + gap / 4)));
      });
      let spots = way.map((_, i) => put(i, scale));
      for (let i = 0; i < 40 && tangled(spots); i++) spots = way.map((_, k) => put(k, scale *= 1.04 ** (1 / n)));
      // The hour that needed the most room set the scale; the others now come in, each with its mirror image.
      for (let i = 0; i < n && i <= n / 2; i++) {
        const j = (n - i) % n, pair = i === j ? [i] : [i, j];
        let by = 0;
        for (const one of pair) for (const b of blocks[one]) {
          for (const a of core) by = Math.max(by, free(way[one], base[one], a, b, clear));
          for (let k = 0; k < n; k++) if (!pair.includes(k)) for (const a of blocks[k]) by = Math.max(by, free(way[one], [base[one][0] - spots[k][0], base[one][1] - spots[k][1]], a, b, gap));
        }
        if (i !== j) for (const a of blocks[i]) for (const b of blocks[j]) by = Math.max(by, free([way[j][0] - way[i][0], way[j][1] - way[i][1]], [0, 0], a, b, gap));
        const nearer = spots.map((spot, k) => (pair.includes(k) ? put(k, Math.min(by, scale)) : spot));
        if (!tangled(nearer)) spots = nearer;
      }
      const all = [...core, ...blocks.flatMap((boxes, k) => boxes.map(([l, t, r, b]) => [spots[k][0] + l, spots[k][1] + t, spots[k][0] + r, spots[k][1] + b]))];
      return { spots, edges: [0, 1, 2, 3].map((i) => (i < 2 ? Math.min : Math.max)(...all.map((box) => box[i]))) };
    }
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

  const tallied = (list) => list.map(([tone, count, text]) => h(`span.pod-n.${tone}`, {}, h("b", {}, String(count)), h("span", {}, text.slice(String(count).length))));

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

  // A conversation is where two layers meet. The supervisor's is with everyone who answers to them; a lead's is
  // both with the supervisor and with each member; anyone else's is theirs alone with whoever gave them the work.
  const idIn = (ctx, key) => (key && (ctx.aliases.get(key) || key)) || null;
  const isLead = (ctx, { lead, key }) => ctx.channels.leadKeys.has(idIn(ctx, key || lead));
  function channelMessages(ctx, scope) {
    const id = (key) => idIn(ctx, key), who = id(scope.key || scope.lead), lead = isLead(ctx, scope) ? who : id(scope.lead);
    const theirs = (m) => id(m.desk) === who || (Array.isArray(m.to) && m.to.some((t) => id(t?.key) === who));
    return ctx.c.messages.filter((m) => {
      if (!ctx.channels.owner.has(m.id)) return false; // a meeting's
      const over = ctx.channels.owner.get(m.id); // the lead it was said under, or null for the supervisor
      if (!who) return over === null;
      return who === lead ? over === lead || (over === null && theirs(m)) : over === lead && theirs(m);
    });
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
    rec.el.prepend(sv("svg", { class: "comb", "aria-hidden": "true" })); // the ground orbit draws under a team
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
      openScope({ kind: "desk", key: next.key }, node);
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
    setText(rec.name, name);
    setAttr(rec.talk, "aria-label", L(`打开${name}小组群聊`, `Open ${name} team chat`));
    const who = L(`组长 ${handleOf(lead)} · ${workers.length} 位员工`, `Team lead ${handleOf(lead)} · ${workers.length} workers`);
    setAttr(rec.toggle, "title", `${name}\n${who}`);
    setAttr(rec.toggle, "aria-expanded", String(!shut));
    setAttr(rec.toggle, "aria-label", [L(`小组 ${name}`, `Team ${name}`), who, ...tally.map(([, , text]) => text)].join(L("，", ", ")));
    rec.grid.hidden = shut;
    setAttr(rec.el, "data-tone", shut ? tone(lead) : null);
    const faces = shut && !linearOffice() ? [lead, ...workers].slice(0, 5).map(deskChar) : [];
    const key = JSON.stringify([faces, tally, ART.version()]);
    if (rec.key !== key) {
      rec.key = key;
      rec.heads.replaceChildren(...faces.map((face) => ART.head(face)));
      rec.tally.replaceChildren(...tallied(tally));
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
      const tally = tallied(progress(team.workers));
      const talk = h("button.pod-talk", { type: "button" }, L("群聊", "Group chat"));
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

  // ---- the hive: the workspace in miniature. The supervisor sits in the middle; whoever is on the canvas
  // has the same hour of the clock here, and what has finished fills the free spots around them. Every team
  // is a flower of up to seven cells with its lead at the heart.
  const R3 = Math.sqrt(3);
  const lattice = (q, r) => [R3 * (q + r / 2), 1.5 * r];
  const ROSE = [[1, 0], [-1, 0], [1, -1], [-1, 1], [0, 1], [0, -1]].map((spot) => lattice(...spot));
  const APART = 5.4; // from one flower of a large team to its next
  const hex = (x, y, size, from = Math.PI / 6) => Array.from({ length: 6 }, (_, i) =>
    `${(x + size * Math.cos(from + (i * Math.PI) / 3)).toFixed(2)},${(y + size * Math.sin(from + (i * Math.PI) / 3)).toFixed(2)}`).join(" ");
  // Nearest first; the map is wide, so sideways counts as nearer.
  const SPOTS = (() => {
    const list = [], far = ([x, y]) => Math.hypot(x / 1.9, y);
    for (let x = -30; x <= 30; x += 0.5) for (let y = -16; y <= 16; y += 0.5) list.push([x, y]);
    return list.sort((a, b) => far(a) - far(b));
  })();
  const MAP = { w: 25.2, h: 15.8 }; // a small workspace is not drawn larger than this
  const MEETINGS = 4; // those in session, then the latest ones; the supervisor's desk lists them all
  let only = null, sifted = null; // the state the reader picked, and the workspace it was picked in
  const sv = (tag, attrs, ...children) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...children);
    return node;
  };
  const KEYS = () => [["run", L("进行中", "Running")], ["ask", L("待答复", "Waiting")], ["done", L("已完成", "Done")], ["bad", L("未成功", "Other")]];
  // Built once per page: only the map inside it is drawn again, so nothing around it can move.
  function hiveParts() {
    if (el.hive.firstChild) return el.hive.parts;
    const parts = { map: h("div.hive-map"), cap: h("p.hive-cap"), only: h("div.hive-only", { role: "group" }), names: new Map(), summary: "", on: null };
    for (const [state_] of KEYS()) {
      const button = h("button", { type: "button", "data-k": state_ }, h("i"), h("span"), h("b"));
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
    for (const cell of map.querySelectorAll(".c[data-k]")) cell.classList.toggle("off", Boolean(only) && cell.getAttribute("data-k") !== only);
    for (const button of buttons.children) setAttr(button, "aria-pressed", String(button.dataset.k === only));
    if (el.floor) setAttr(el.floor, "data-only", only);
  }

  function drawHive(ctx) {
    const desks = [...ctx.desks.values()].filter(d => !d.room);
    const order = clock(ctx), rank = new Map(order.map((id, i) => [id, i]));
    const latest = (a, b) => (rank.get(a) ?? Infinity) - (rank.get(b) ?? Infinity) || (a < b ? -1 : 1);
    const leads = [...ctx.channels.leadKeys].sort(latest);
    const pending = new Set(ctx.c.messages.filter(m => m.approval?.status === "pending").map(m => m.desk));
    const status = d => pending.has(d.key) ? "ask" : tone(d);
    const kind = d => status(d) === "off" ? "bad" : status(d); // what it counts as below
    const solo = desks.filter(d => !d.swarm?.lead && !leads.includes(d.key)).sort((a, b) => latest(a.key, b.key));
    const recent = (r) => AN.at?.(r.last_active) || 0;
    const live = (r) => Number(Boolean(ctx.fullRooms?.has(r.id)));
    const at = state.drawer || {};
    const rooms = [...ctx.rooms.values()].sort((a, b) => live(b) - live(a) || recent(b) - recent(a));
    const drawn = rooms.filter((r, i) => i < MEETINGS || live(r) || (at.kind === "room" && at.id === r.id));
    const looked = at.kind === "room" ? `room:${at.id}` : at.lead || ctx.desks.get(at.key)?.swarm?.lead || at.key || (at.kind === "channel" ? "@boss" : null);
    const boss = state.bossRec?.st?.textContent || "";
    const parts = hiveParts();
    const lang = document.documentElement.lang;
    const key = JSON.stringify([ctx.c.group, lang, looked, boss, rooms.length, order, [...ctx.drawn || []],
      desks.map(d => [d.key, d.role, d.swarm?.lead, status(d), d.status]),
      drawn.map(r => [r.id, r.title, r.seats.map(s => ctx.desks.get(s.desk)).map(d => d && status(d))])]);
    if (sifted !== ctx.c.group) { sifted = ctx.c.group; only = null; }
    if (el.hive.dataset.key === key && parts.map.firstChild) return;
    el.hive.dataset.key = key;

    // Who is on the canvas, by hour, and what else there is, the latest first.
    const dial = new Map(order.filter((id) => id.startsWith("room:") || ctx.drawn?.has(id)).map((id) => [id, null]));
    const others = [];
    const seat = (unit, people) => {
      if (dial.has(unit.id)) dial.set(unit.id, { ...unit, people });
      else others.push({ ...unit, people });
    };
    for (const id of leads) {
      const lead = ctx.desks.get(id);
      const workers = desks.filter(d => d.swarm?.lead === id);
      const back = workers.filter(d => !open(d)).length;
      const busy = (lead && open(lead)) || back < workers.length;
      const word = busy || (lead && kind(lead) === "ask") ? workers.length ? L(`${back}/${workers.length} 交回`, `${back}/${workers.length} back`) : L("还没派人", "No workers yet")
        : { bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") }[lead ? tone(lead) : ""] || L("已交付", "Delivered");
      seat({ id, lead: true, title: channelName(ctx, id), say: `${channelName(ctx, id)} · ${word}`, color: `var(--m${deskHash(id) % 8})`, scope: { kind: "channel", lead: id, key: id } }, [lead || null, ...workers]);
    }
    for (const r of drawn)
      seat({ id: `room:${r.id}`, title: r.title, say: L(`会议 · ${r.title}`, `Meeting · ${r.title}`), scope: { kind: "room", id: r.id } }, [null, ...r.seats.map(s => ctx.desks.get(s.desk) || null)]);
    const words = { run: L("进行中", "Running"), ask: L("待答复", "Waiting"), done: L("已完成", "Done"), bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") };
    for (const d of solo.filter((x) => dial.has(x.key))) {
      const name = d.role || deskName(d);
      seat({ id: d.key, one: true, title: name, say: `${name} · ${d.status === "pending" ? L("排队中", "Queued") : words[status(d)]}`, scope: { kind: "channel", lead: null, key: d.key } }, [d]);
    }
    const crowd = solo.filter((d) => !dial.has(d.key));
    if (crowd.length) seat({ id: "@direct", title: L("直属员工", "Direct reports"), say: L(`直属员工 · 另外 ${crowd.length} 人`, `Direct reports · ${crowd.length} more`), scope: { kind: "channel", lead: null } }, crowd);

    // A flower opens away from the supervisor, as the team does on the canvas; past seven people it has a second one.
    const grow = ({ people }, hour, side) => {
      const rose = [[0, 0], ...(hour ? [...ROSE].sort((a, b) => b[0] * hour.x + b[1] * hour.y - a[0] * hour.x - a[1] * hour.y) : ROSE)];
      return people.map((_, i) => {
        const n = Math.floor(i / 7), [x, y] = rose[i % 7];
        const along = !hour ? n : side === "L" ? -n : side === "R" ? n : Math.ceil(n / 2) * (n % 2 ? 1 : -1);
        return [x + along * APART, y];
      });
    };
    const around = (cells) => [Math.min(...cells.map(([x]) => x)) - 0.87, Math.min(...cells.map(([, y]) => y)) - 1, Math.max(...cells.map(([x]) => x)) + 0.87, Math.max(...cells.map(([, y]) => y)) + 1];
    const units = [...dial.values()].filter(Boolean), dialled = hours(units.length);
    const heart = [-1, -1.15, 1, 1.15], found = ring(units.map((u, i) => (side) => [around(grow(u, dialled[i], side))]), [heart], MAP, { gap: 0.6, clear: 0.8, widest: 1.1 });
    units.forEach((u, i) => Object.assign(u, { spot: found.spots[i], cells: grow(u, dialled[i], found.sides[i]) }));
    const taken = [heart, ...units.map((u) => around(u.cells).map((v, i) => v + u.spot[i % 2]))];
    for (const u of others) {
      u.cells = grow(u);
      const [l, t, r, b] = around(u.cells), clear = ([x, y]) => taken.every((q) => x + l >= q[2] + 0.6 || x + r <= q[0] - 0.6 || y + t >= q[3] + 0.6 || y + b <= q[1] - 0.6);
      u.spot = SPOTS.find(clear);
      if (!u.spot) continue;
      taken.push([l, t, r, b].map((v, i) => v + u.spot[i % 2]));
      units.push(u);
    }

    const spots = new Map(), box = [], kids = [];
    parts.names.clear();
    const cell = (d, x, y, extra = "") => {
      if (d) spots.set(d.key, [x, y]);
      box.push([Math.abs(x) + 1.15, Math.abs(y) + 1.25]);
      const s = !d ? "none" : d.room && ["done", "off"].includes(status(d)) ? "idle" : d.status === "pending" && status(d) === "run" ? "queue" : status(d);
      return sv("polygon", { points: hex(x, y, extra ? 1.02 : .9), class: `c${extra}`, "data-s": extra ? null : s, "data-k": extra ? null : ["none", "idle"].includes(s) ? "" : kind(d) });
    };
    const hit = ({ id, title, say, scope, color }, extra, ...children) => {
      const g = sv("g", { class: `u${extra}${looked === id ? " cur" : ""}`, role: "button", tabindex: "0", title, "aria-label": say, "data-unit": id, style: color && `--t:${color}` }, ...children);
      g.onclick = () => visit(ctx, id, scope, g);
      parts.names.set(id, say);
      return g;
    };
    for (const u of units) {
      const [x, y] = u.spot, put = u.cells.map(([dx, dy]) => [x + dx, y + dy]);
      const kin = u.people.map((d, i) => cell(d, ...put[i]));
      if (u.lead) kin.push(sv("circle", { class: "ld", cx: x.toFixed(2), cy: y.toFixed(2), r: .42 }));
      const hulls = u.one ? [] : put.filter((_, i) => i % 7 === 0).map((at) => sv("polygon", { class: "hull", points: hex(...at, 2.86, 0) }));
      kids.push(hit(u, `${u.one ? " one" : ""}${dial.has(u.id) ? "" : " past"}`, ...hulls, ...kin));
    }
    // A question goes from whoever asks through their lead to the supervisor, who answers it.
    for (const d of ctx.desks.values()) {
      if (status(d) !== "ask" || !spots.has(d.key)) continue;
      const way = [spots.get(d.key), spots.get(d.swarm?.lead), [0, 0]].filter(Boolean);
      const points = way.map((p) => p.map((v) => v.toFixed(2)).join()).join(" ");
      for (const name of ["rise b", "rise"]) kids.push(sv("polyline", { class: name, points }));
    }
    const chief = L("主管", "Supervisor");
    kids.push(hit({ id: "@boss", title: L("主管大群", "Supervisor chat"), say: [chief, boss].filter(Boolean).join(" · "), scope: { kind: "channel", lead: null } }, " one", cell(null, 0, 0, " boss")));
    const X = Math.max(12.6, ...box.map(([x]) => x)), Y = Math.max(7.9, ...box.map(([, y]) => y));
    const held = document.activeElement?.closest?.(".hive-map .u")?.getAttribute("data-unit");
    parts.map.replaceChildren(sv("svg", { viewBox: `${-X.toFixed(2)} ${-Y.toFixed(2)} ${(2 * X).toFixed(2)} ${(2 * Y).toFixed(2)}`, role: "group", "aria-label": L("当前工作区的蜂巢图", "This workspace as a hive") }, ...kids));
    if (held) [...parts.map.querySelectorAll(".u")].find((n) => n.getAttribute("data-unit") === held)?.focus({ preventScroll: true });

    const people = desks.length - solo.length;
    parts.summary = [leads.length && L(`${leads.length} 个组 ${people} 人`, `${leads.length} teams (${people})`), solo.length && L(`直属 ${solo.length} 人`, `${solo.length} direct`),
      rooms.length && L(`${rooms.length} 场会`, `${rooms.length} meetings`)].filter(Boolean).join(" · ") || L("还没派人", "Nobody dispatched yet");
    setText(parts.cap, parts.names.get(parts.on) || parts.summary);
    const counts = { run: 0, ask: 0, done: 0, bad: 0 };
    for (const d of desks) counts[kind(d)]++;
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
    // A finished team or desk waits in the folded area; going to it opens that.
    if (key && !ctx.drawn?.has(key)) state.optimizedOpen = true;
    openScope(scope, opener);
    if (canvas()) {
      if (id === "@boss") Orbit.wide();
      return;
    }
    const folded_ = () => [...el.desks?.querySelectorAll?.(".optimized .desk") || []].find((n) => n.dataset.key === key);
    const node = scope.id ? state.roomRecs?.get(scope.id)?.el : key ? state.deskRecs?.get(key)?.el || folded_() : el.boss;
    (node?.closest?.(".pod, .folded-team") || node)?.scrollIntoView?.({ block: "nearest", behavior: globalThis.ANMotion?.scrollBehavior?.() || "auto" });
  }
  return { clock, hours, ring, teams, tone, mood, arrange, foldedGroups, channels, deskScope, channelMessages, isLead, drawHive };
})();

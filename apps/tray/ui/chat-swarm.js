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
    rec.el.style.setProperty("--n", String(workers.length || 1));
    // Beside the supervisor: columns of up to three.
    rec.el.style.setProperty("--cols", String(Math.ceil(workers.length / 3) || 1));
    rec.el.style.setProperty("--rows", String(Math.ceil(workers.length / Math.ceil(workers.length / 3 || 1)) || 1));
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
      const section = h("section.folded-team", {}, h("div.folded-head", {}, head.el, h("span.pod-tally", {}, tally), talk),
        h("div.pod-grid", {}, children));
      section.style.setProperty("--n", String(children.length || 1));
      rows.push(section);
    }
    if (direct.length) rows.push(h("section.folded-direct", {}, h("h3", {}, L("直属员工", "Direct reports")), direct));
    return rows;
  }

  // ---- the hive: the workspace in miniature. The supervisor sits in the middle, direct reports lean on
  // them, and every team is a flower of up to seven cells with its lead at the heart.
  const R3 = Math.sqrt(3);
  const lattice = (q, r) => [R3 * (q + r / 2), 1.5 * r];
  const ROSE = [[1, 0], [-1, 0], [1, -1], [-1, 1], [0, 1], [0, -1]];
  const BESIDE = [[-1, 0], [1, 0], [-1, 1], [1, -1], [0, -1], [0, 1]]; // left and right of the supervisor in turn
  const hex = (x, y, size, from = Math.PI / 6) => Array.from({ length: 6 }, (_, i) =>
    `${(x + size * Math.cos(from + (i * Math.PI) / 3)).toFixed(2)},${(y + size * Math.sin(from + (i * Math.PI) / 3)).toFixed(2)}`).join(" ");
  // Where flowers fit without touching, nearest first; the map is wide, so sideways counts as nearer.
  const SPOTS = (() => {
    const list = [], far = ([x, y]) => Math.hypot(x / 1.9, y);
    for (let i = -4; i <= 4; i++) for (let j = -4; j <= 4; j++) if (i || j) list.push(lattice(2 * i - j, i + 3 * j).map((v) => v * 1.13));
    return list.sort((a, b) => far(a) - far(b));
  })();
  const MEETINGS = 4; // those in session, then the latest ones; the supervisor's desk lists them all
  const hives = new Map(); // workspace -> where everyone was put; a place once given is kept
  let only = null, sifted = null; // the state the reader picked, and the workspace it was picked in
  const sv = (tag, attrs, ...children) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...children);
    return node;
  };
  // A desk's key changes once its session is known; its place does not.
  const remembered = (map, d) => map.get([d.key, ...(d.aliases || [])].find((key) => map.has(key)));

  function settle(place, units) {
    const fresh = units.filter((u) => !place.sides.has(u.id));
    const first = !place.sides.size;
    const put = (u, side) => {
      place.sides.set(u.id, side);
      if (side in place.load) place.load[side] += u.room ? 1.2 : 1 + u.size / 3;
    };
    const teams = [...new Map(fresh.filter((u) => u.lead).map((u) => [u.id, u])).values()].sort((a, b) => b.size - a.size);
    if (first && (teams.length === 1 || teams.length > 2)) put(teams.shift(), "T");
    for (const u of [...teams, ...fresh.filter((x) => !x.lead)])
      if (!place.sides.has(u.id)) put(u, place.load.L <= place.load.R ? "L" : "R");
    const side = (u) => place.sides.get(u.id);
    if (!place.spots.size) {
      // The first time round the nearest places are shared out: the top one, then left and right from top to bottom.
      let free = SPOTS.slice(0, units.length);
      const give = (u, spot) => { place.spots.set(u.key, spot); free = free.filter((x) => x !== spot); };
      for (const u of units.filter((x) => side(x) === "T")) give(u, free.reduce((best, spot) => (spot[1] < best[1] ? spot : best)));
      free.sort((a, b) => a[0] - b[0]);
      const left = units.filter((u) => side(u) === "L"), right = units.filter((u) => side(u) === "R");
      const west = free.slice(0, left.length), east = free.slice(left.length);
      for (const [list, spots] of [[left, west], [right, east]]) {
        spots.sort((a, b) => a[1] - b[1]);
        list.forEach((u, i) => spots[i] && give(u, spots[i]));
      }
    }
    const taken = new Set(place.spots.values());
    for (const u of units) {
      if (place.spots.has(u.key)) continue;
      const free = SPOTS.filter((spot) => !taken.has(spot));
      const spot = free.find(([x]) => side(u) === "T" || (side(u) === "L" ? x < 0 : x > 0)) || free[0];
      if (!spot) continue;
      taken.add(spot);
      place.spots.set(u.key, spot);
    }
  }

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
    const leads = [...ctx.channels.leadKeys].sort();
    const pending = new Set(ctx.c.messages.filter(m => m.approval?.status === "pending").map(m => m.desk));
    const status = d => pending.has(d.key) ? "ask" : tone(d);
    const kind = d => status(d) === "off" ? "bad" : status(d); // what it counts as below
    const solo = desks.filter(d => !d.swarm?.lead && !leads.includes(d.key));
    const recent = (r) => AN.at?.(r.last_active) || 0;
    const live = (r) => Number(Boolean(ctx.fullRooms?.has(r.id)));
    const at = state.drawer || {};
    const rooms = [...ctx.rooms.values()].sort((a, b) => live(b) - live(a) || recent(b) - recent(a));
    const drawn = rooms.filter((r, i) => i < MEETINGS || live(r) || (at.kind === "room" && at.id === r.id));
    const looked = at.kind === "room" ? `room:${at.id}` : at.lead || ctx.desks.get(at.key)?.swarm?.lead || at.key || (at.kind === "channel" ? "@boss" : null);
    const boss = state.bossRec?.st?.textContent || "";
    const parts = hiveParts();
    const lang = document.documentElement.lang;
    const key = JSON.stringify([ctx.c.group, lang, looked, boss, rooms.length, leads,
      desks.map(d => [d.key, d.role, d.swarm?.lead, status(d), d.status]),
      drawn.map(r => [r.id, r.title, r.seats.map(s => ctx.desks.get(s.desk)).map(d => d && status(d))])]);
    if (sifted !== ctx.c.group) { sifted = ctx.c.group; only = null; }
    if (el.hive.dataset.key === key && parts.map.firstChild) return;
    el.hive.dataset.key = key;

    let place = hives.get(ctx.c.group);
    if (!place) hives.set(ctx.c.group, (place = { sides: new Map(), spots: new Map(), load: { L: 0, R: 0 }, beside: new Map() }));
    // Six direct reports fit around the supervisor; more share a flower of their own.
    const near = new Map();
    for (const d of solo) { const slot = remembered(place.beside, d); if (slot != null && !near.has(slot)) near.set(slot, d); }
    for (const d of solo) {
      if ([...near.values()].includes(d)) continue;
      const slot = BESIDE.findIndex((_, i) => !near.has(i));
      if (slot >= 0) near.set(slot, d);
    }
    for (const [slot, d] of near) place.beside.set(d.key, slot);
    const seated = new Set(near.values());

    const units = [];
    const flowers = (unit, cells) => {
      for (let i = 0; i < Math.max(cells.length, 1); i += 7) units.push({ ...unit, size: cells.length, key: unit.id + (i ? `+${i / 7}` : ""), cells: cells.length ? cells.slice(i, i + 7) : [null], heart: !i && Boolean(unit.lead) });
    };
    for (const id of leads) {
      const lead = ctx.desks.get(id);
      const workers = desks.filter(d => d.swarm?.lead === id);
      for (const map of lead ? [place.sides, place.spots] : []) if (!map.has(id) && remembered(map, lead)) map.set(id, remembered(map, lead));
      const back = workers.filter(d => !open(d)).length;
      const busy = (lead && open(lead)) || back < workers.length;
      const word = busy || (lead && kind(lead) === "ask") ? workers.length ? L(`${back}/${workers.length} 交回`, `${back}/${workers.length} back`) : L("还没派人", "No workers yet")
        : { bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") }[lead ? tone(lead) : ""] || L("已交付", "Delivered");
      flowers({ id, lead: true, title: channelName(ctx, id), say: `${channelName(ctx, id)} · ${word}`, color: `var(--m${deskHash(id) % 8})`, scope: { kind: "channel", lead: id, key: id } }, [lead || null, ...workers]);
    }
    for (const r of drawn)
      flowers({ id: `room:${r.id}`, room: true, title: r.title, say: L(`会议 · ${r.title}`, `Meeting · ${r.title}`), scope: { kind: "room", id: r.id } }, [null, ...r.seats.map(s => ctx.desks.get(s.desk) || null)]);
    const crowd = solo.filter(d => !seated.has(d));
    if (crowd.length) flowers({ id: "@direct", title: L("直属员工", "Direct reports"), say: L(`直属员工 · 另外 ${crowd.length} 人`, `Direct reports · ${crowd.length} more`), scope: { kind: "channel", lead: null } }, crowd);
    settle(place, units);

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
      const spot = place.spots.get(u.key);
      if (!spot) continue;
      const [x, y] = spot;
      const petals = u.cells.map((d, i) => { const [dx, dy] = i ? lattice(...ROSE[i - 1]) : [0, 0]; return cell(d, x + dx, y + dy); });
      if (u.heart) petals.push(sv("circle", { class: "ld", cx: x.toFixed(2), cy: y.toFixed(2), r: .42 }));
      kids.push(hit(u, "", sv("polygon", { class: "hull", points: hex(x, y, 2.86, 0) }), ...petals));
    }
    const words = { run: L("进行中", "Running"), ask: L("待答复", "Waiting"), done: L("已完成", "Done"), bad: L("未成功", "Unsuccessful"), off: L("已取消", "Cancelled") };
    for (const [slot, d] of [...near].sort((a, b) => a[0] - b[0])) {
      const name = d.role || deskName(d);
      kids.push(hit({ id: d.key, title: name, say: `${name} · ${d.status === "pending" ? L("排队中", "Queued") : words[status(d)]}`, scope: { kind: "channel", lead: null, key: d.key } }, " one", cell(d, ...lattice(...BESIDE[slot]))));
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
  return { teams, tone, mood, arrange, foldedGroups, channels, deskScope, channelMessages, drawHive };
})();

"use strict";
// The linear view: one list, the same whatever theme the office wears. Under the supervisor whoever they sent out, in the order
// they joined; the members of a team are behind a few words on their lead's row; meetings are a list of their own. A change of state
// is drawn where the row is, and everything about order comes from the data, so a reload shows the same. Nobody under the supervisor
// waits for the user: a question, a failure or an answer to review is the supervisor's or the lead's, so it is said in words, not in a colour (ADR-0182).
const Linear = (() => {
  // In sight is who is at work, whoever was within the last LINGER, and the latest up to this many. The time is what keeps those
  // near the limit from going in and out: to be active once is to stay that long.
  const PEOPLE = 6, ROOMS = 3, LINGER = 30 * 60e3;
  const OPEN_KEY = "agentnave.office.linear.open";
  const root = $("roster");
  const recs = new Map(); // desk key, "room:<id>" or "@boss" -> its row
  const opened = new Set((stored(OPEN_KEY) || "").split("\n").filter(Boolean)); // what the reader opened: teams by their lead, "earlier" by list and workspace
  let placed = null; // who is listed where
  let inside = false, held = false; // the pointer is on the list; the list is not what it would be because of the reader

  const ul = (cls) => h(`ul.${cls}`, { role: "list" });
  const part = (kind) => {
    const more = h("button.ln-h", { type: "button" }, h("span"), h("i.ln-caret", { "aria-hidden": "true" }));
    more.addEventListener("click", () => toggle([earlier(kind)]));
    const id = `ln-${kind}`, title = h("h2.ln-title", { id }), list = ul("ln-list");
    return { title, list, more, moreRow: h("li.ln-un", {}, more), el: h("section", { "aria-labelledby": id }, title, list) };
  };
  const earlier = (kind) => `${kind}:${state.chat.group}`;
  const people = part("people"), rooms = part("rooms"), rest = h("li.ln-note");
  const draw = () => { if (state.chat && linearOffice()) renderAll(state.chat); };
  function put(keys, on) {
    for (const key of keys) opened.delete(key);
    if (on) opened.add(keys[0]);
    for (const old of [...opened].slice(0, -60)) opened.delete(old); // the longest ago
    store(OPEN_KEY, [...opened].join("\n") || null);
  }
  const toggle = (keys) => { put(keys, !keys.some((key) => opened.has(key))); draw(); };
  root.addEventListener("pointerenter", (e) => { inside = e.pointerType !== "touch"; });
  // Under a click that is on its way, or a pointer that only crossed the edge, nothing moves.
  const release = () => setTimeout(() => { if (held) draw(); }, 400);
  root.addEventListener("pointerleave", () => { inside = false; release(); });
  root.addEventListener("focusout", release);

  // What gives way first: the model, then who leads, a meeting's size and what the team is doing. The name is cut short, how it stands stays.
  new ResizeObserver(() => {
    const wide = root.offsetWidth; // its own padding, which this changes, included
    root.toggleAttribute("data-narrow", wide > 0 && wide < 700);
    root.toggleAttribute("data-tight", wide > 0 && wide < 520);
  }).observe(root);

  // ---- who is at work, and the words for it
  const keysOf = (d) => [d.key, ...(d.aliases || [])];
  const open = (d) => keysOf(d).some((key) => opened.has(key));
  const meets = (d, ctx) => { const acts = activities(d); return acts.length > 0 && !d.swarm?.asking && acts.every((a) => a.kind === "meeting" && isLiveRoom(a.room, ctx)); };
  const asks = (d, ctx) => ChatSwarm.stateOf(d, ctx) === "ask";
  const busy = (d, ctx) => d.status === "running" || d.status === "pending" || meets(d, ctx) || asks(d, ctx);
  // Who is listed as long as it lasts is not all at work: some wait for an answer, and some have yet to start.
  const waits = (d, ctx) => d.status === "pending" && !meets(d, ctx) && !asks(d, ctx);
  const works = (d, ctx) => busy(d, ctx) && !asks(d, ctx) && !waits(d, ctx);
  // How it stands is one phrase. At work, and for how long; once through, only when that was; anything else is named first.
  // `full` has the word that is left out, for who has it read out.
  function during(word, begun, from) {
    const start = AN.at(from), m = Math.floor(Math.max(0, Date.now() - start) / 6e4), hours = Math.floor(m / 60), days = Math.floor(hours / 24);
    const time = m < 60 ? L(`${m} 分钟`, `${m}m`)
      : days < 1 ? (m % 60 ? L(`${hours} 小时 ${m % 60} 分`, `${hours}h ${m % 60}m`) : L(`${hours} 小时`, `${hours}h`))
      : hours % 24 ? L(`${days} 天 ${hours % 24} 小时`, `${days}d ${hours % 24}h`) : L(`${days} 天`, `${days}d`);
    const text = !start ? word : m < 1 ? begun : `${word} ${time}`;
    return { tone: "run", text, full: text };
  }
  const since = (tone, word, at) => { const text = [word, AN.at(at) && relTime(at)].filter(Boolean).join(" · "); return { tone, text, full: text }; };
  function ended(word, at) {
    const time = AN.at(at) ? relTime(at) : "";
    return { tone: "done", text: !time ? word : Date.now() - AN.at(at) < 45e3 ? L("刚结束", "Just ended") : time, full: [word, time].filter(Boolean).join(L("，", ", ")) };
  }
  const latest = (all) => all.reduce((at, d) => (AN.at(d.last_active) > AN.at(at) ? d.last_active : at), all[0].last_active);
  // When the task someone is at was given to them, or a meeting its question.
  function began(ctx) {
    if (ctx.began) return ctx.began;
    const all = (ctx.began = new Map());
    for (const m of ctx.c.messages) {
      if (m.kind !== "prompt" || (m.thread?.kind !== "room" && (m.guidance || reportOf(m)))) continue; // what members hand in is no task
      all.set(m.thread?.kind === "room" ? `room:${m.conversation}` : ctx.aliases.get(m.desk) || m.desk, m.time);
    }
    return all;
  }
  // When whoever waits for an answer asked: the first question that is still open. They may have been at work for long by then.
  function asked(ctx) {
    if (ctx.asked) return ctx.asked;
    const all = (ctx.asked = new Map());
    for (const m of ctx.c.messages) {
      const key = ctx.aliases.get(m.desk) || m.desk, was = all.get(key);
      if (m.approval?.status === "pending" && AN.at(m.time) && !(was && AN.at(was) <= AN.at(m.time))) all.set(key, m.time);
    }
    return all;
  }
  // How someone stands. `team`: the one they lead or belong to. Whoever is behind a lead's row counts with it.
  function stateOf(d, ctx, team) {
    const led = team && team.lead !== d, workers = team && !led ? team.workers : [], at = d.last_active;
    if (meets(d, ctx)) return during(L("开会中", "In meeting"), L("刚开始开会", "Meeting just began"), d.last_prompted);
    if (d.status === "review") return since("wait", L("等主管审阅", "In review"), at);
    if (asks(d, ctx)) return since("wait", led ? L("等组长答复", "Asked lead") : L("等主管答复", "Asked supervisor"), asked(ctx).get(d.key) || at);
    if (d.status === "pending") return since("wait", L("排队中", "Queued"));
    if (d.status === "running") return during(L("工作中", "Working"), L("刚开始工作", "Just started"), began(ctx).get(d.key) || d.last_prompted);
    const working = workers.filter((w) => works(w, ctx)).length, waiting = workers.filter((w) => asks(w, ctx)).length, queued = workers.filter((w) => waits(w, ctx)).length;
    // Folded, their dot is here; opened, each has their own.
    if (working) return { ...since(open(d) ? "wait" : "run", AN.plural(working, `${working} 名组员在工作`, `${working} member working`, `${working} members working`)), team: true };
    if (waiting) return since("wait", AN.plural(waiting, `${waiting} 名组员等答复`, `${waiting} member waiting`, `${waiting} members waiting`));
    if (queued) return since("wait", AN.plural(queued, `${queued} 名组员排队中`, `${queued} member queued`, `${queued} members queued`));
    const how = d.swarm?.status;
    if (how === "blocked") return since("bad", L("受阻", "Blocked"), at);
    if (how === "cancelled") return since("bad", L("已取消", "Cancelled"), at);
    if (d.status === "failed" || how === "failed") return since("bad", L("没成功", "Didn’t succeed"), at);
    if (d.status === "unknown" || how === "unknown" || how === "interrupted") return since("bad", L("结果未知", "Result unknown"), at);
    return ended(L("已完成", "Done"), latest([d, ...(open(d) ? [] : workers)]));
  }

  // ---- a row
  function createRow(id) {
    const rec = {
      id, logoKey: "",
      go: h("button.ln-go", { type: "button" }),
      logo: h("span.ln-logo", { "aria-hidden": "true" }),
      name: h("b"), tag: h("small"),
      fold: h("button.ln-fold", { type: "button", hidden: true }, h("i.ln-caret", { "aria-hidden": "true" }), h("span"), h("b"), h("span")), // the arrow first: what comes after it moves nothing
      side: h("span.ln-side"),
      word: h("span.ln-word"),
      team: ul("ln-team"),
    };
    rec.row = h("div.ln", {}, rec.go, rec.logo, h("span.ln-name", {}, rec.name, rec.tag, rec.fold), rec.side, h("span.ln-how", {}, h("i", { "aria-hidden": "true" }), rec.word));
    rec.el = h("li.ln-un", {}, rec.row);
    rec.go.addEventListener("click", () => openScope(rec.scope, rec.go));
    rec.fold.addEventListener("click", () => toggle(keysOf(rec.d)));
    rec.row.addEventListener("contextmenu", (e) => { if (rec.scope?.kind === "room") Actions.roomMenu(rec.scope.id, e); });
    return rec;
  }
  const rowOf = (id) => recs.get(id) || recs.set(id, createRow(id)).get(id);
  function fill(rec, v) {
    Object.assign(rec, { scope: v.scope, d: v.d });
    setClass(rec.row, `ln${v.boss ? " boss" : ""}${v.sel ? " sel" : ""}`);
    setAttr(rec.row, "data-key", v.boss ? null : rec.id);
    setAttr(rec.row, "data-tone", v.tone);
    setAttr(rec.row, "data-k", v.k || null); // what the hive counts them as, for its filter
    if (rec.logoKey !== v.logoKey) { rec.logoKey = v.logoKey; rec.logo.replaceChildren(v.logo()); }
    setText(rec.name, v.name);
    setAttr(rec.name, "data-name", v.name); // as wide in bold as not (chat.css): nothing beside it moves with the state
    setText(rec.tag, v.tag || "");
    const side = typeof v.side === "string" ? v.side : v.side?.key || "";
    if (rec.sideKey !== side) { rec.sideKey = side; rec.side.replaceChildren(...(typeof v.side === "string" ? [v.side] : v.side?.nodes() || [])); }
    setText(rec.word, v.text);
    rec.full = v.full;
    setHidden(rec.fold, !v.fold);
    if (v.fold) {
      v.fold.text.forEach((text, i) => setText(rec.fold.children[i + 1], text));
      setAttr(rec.fold, "aria-expanded", String(v.fold.open));
      setAttr(rec.fold, "aria-label", L(`${v.name}，${v.fold.full}`, `${v.name}, ${v.fold.full}`));
    }
    setAttr(rec.go, "aria-label", [v.name, v.tag || v.role, ...(v.more || []), v.full, v.does].filter(Boolean).join(L("，", ", ")));
  }

  const nameOf = (d) => (d.role ? (d.swarm && !d.swarm.lead && AN.stripRolePrefix ? AN.stripRolePrefix(d.role, ["组长", "Lead"]) : d.role) : d.brief ? deskTitle(d) : deskName(d));
  // What opens a team says how many they are, and who of them is at work where nothing else does: not the end of the row, nor their own.
  function sizeOf(team, ctx, said) {
    const all = team.workers.length, at = team.workers.filter((w) => works(w, ctx)).length, waiting = team.workers.filter((w) => asks(w, ctx)).length, queued = team.workers.filter((w) => waits(w, ctx)).length, over = all - at - waiting - queued;
    return {
      open: open(team.lead), text: [L("组长 · ", "Lead of "), L(`${all} 人`, String(all)), at && !said && !open(team.lead) ? L(`，${at} 人在工作`, `, ${at} working`) : ""],
      full: [AN.plural(all, `${all} 位组员`, `${all} member`, `${all} members`), at && L(`${at} 人在工作`, `${at} working`), waiting && L(`${waiting} 人等答复`, `${waiting} waiting for an answer`), queued && L(`${queued} 人排队中`, `${queued} queued`), over && L(`${over} 人已结束`, `${over} ended`)].filter(Boolean).join(L("，", ", ")),
    };
  }
  function drawDesk(d, ctx, team, chosen) {
    const rec = rowOf(d.key), lead = team?.lead === d, name = nameOf(d), s = stateOf(d, ctx, team), fold = lead && team.workers.length ? sizeOf(team, ctx, s.team) : null;
    fill(rec, {
      d, sel: d.key === chosen, name, ...s, fold, k: ChatSwarm.stateOf(d, ctx), scope: { kind: "desk", key: d.key },
      logoKey: modelLogoKey(d), logo: () => modelLogo(d),
      role: lead && L("组长", "Lead"), tag: lead && !fold ? L("组长", "Lead") : "",
      side: name === deskName(d) ? "" : deskName(d),
      more: [d.role && d.brief && L(`任务 ${deskTitle({ ...d, role: "" })}`, `task ${deskTitle({ ...d, role: "" })}`), deskName(d), cliOf(d), accountOf(d), d.bot && L("专业员工", "Specialist"), d.swarm?.review && L("评审", "Review"), accessOf(d), ledBy(d, team)],
      does: L("查看对话", "view conversation"),
    });
    return rec;
  }
  const accessOf = (d) => ({ read: L("只读", "Read-only"), write: L("可写", "Writable") })[d.access] || "";
  const ledBy = (d, team) => (team && team.lead !== d ? L(`由 ${nameOf(team.lead)} 派出`, `Dispatched by ${nameOf(team.lead)}`) : "");
  function drawRoom(r, ctx, chosen) {
    const rec = rowOf(`room:${r.id}`), live = liveRoom(r), tone = roomTone(r), here = r.seats.map((s) => ctx.desks.get(s.desk)).filter(Boolean), seats = live ? here.map((d) => ChatSwarm.seatTone(r, d)) : [];
    const n = r.round?.number, waiting = r.status === "waiting" || r.round?.status === "waiting";
    const rounds = n ? AN.plural(n, `${n} 轮`, `${n} round`, `${n} rounds`) : "", people = AN.plural(r.seats.length, `${r.seats.length} 人`, `${r.seats.length} person`, `${r.seats.length} people`);
    const at = r.last_active, state = tone === "ask" ? since("wait", L("等主管审阅", "In review"), at)
      : tone === "run" ? during(L("开会中", "In meeting"), L("刚开始开会", "Meeting just began"), began(ctx).get(rec.id))
      : tone === "bad" ? since("bad", L("没成功", "Didn’t succeed"), at)
      : waiting ? since("done", L("等下一轮", "Between rounds"), at) : n ? ended(L("已结束", "Ended"), at) : since("done", L("还没开始", "Not started"));
    fill(rec, {
      sel: rec.id === chosen, name: r.title, ...state, k: { run: "run", ask: "ask", bad: "bad" }[tone] || "room", scope: { kind: "room", id: r.id },
      logoKey: "room", logo: talkIcon,
      side: { key: JSON.stringify([here.map(modelLogoKey), seats]), nodes: () => [h("span.ln-faces", { "aria-hidden": "true", "data-busy": seats.includes("run") ? "" : null }, here.slice(0, 4).map((d, i) => h("span", { "data-tone": seats[i] }, modelLogo(d))), here.length > 4 && h("small", {}, `+${here.length - 4}`))] },
      tag: [people, rounds].filter(Boolean).join(" · "),
      more: [live && here.map((d, i) => `${d.role || deskName(d)} ${SEAT[seats[i]]().word}`).join(L("、", ", "))],
      does: L("查看会议", "view meeting"),
    });
    rec.r = r;
    return rec;
  }
  function drawBoss(c, n, sel) {
    const rec = rowOf("@boss"), { named } = bossModel(c), { text } = bossStatus(c, n), key = c.app || c.host;
    fill(rec, {
      boss: true, sel, name: AN.groupLabel(c), tag: L("主管", "Supervisor"), tone: "wait", text, full: text, scope: { kind: "all" },
      logoKey: key, logo: () => hostTile(key, c.label),
      side: [named.name, named.effort].filter(Boolean).join(" · "),
      more: [[named.name, named.effort].filter(Boolean).join(" · "), ...handoffNotes(c).map((p) => p.text)],
      does: L("查看全部消息", "view all messages"),
    });
    state.bossRec = { st: rec.word }; // the hive says it too
    return rec;
  }

  // ---- the page
  const focused = () => document.hasFocus() && root.contains(document.activeElement) && document.activeElement.matches(":focus-visible");
  const byId = (a, b) => (a.id < b.id ? -1 : 1);
  function render(c, ctx, n, fresh) {
    if (fresh || !root.firstChild) start();
    for (const [old, key] of ctx.aliases) if (recs.has(old) && !recs.has(key)) { // a task has its session now: it is the same row
      recs.set(key, Object.assign(recs.get(old), { id: key }));
      recs.delete(old);
    }
    for (const id of recs.keys()) if (id !== "@boss" && !(id.startsWith("room:") ? ctx.rooms.has(id.slice(5)) : ctx.desks.has(id))) recs.delete(id);
    const sel = activeSelection(), chosen = sel?.kind === "room" ? `room:${sel.id}` : sel?.kind === "desk" ? sel.key : null;

    // Everyone who answers to the supervisor, whoever is under them with them, and the meetings, each in the order they came.
    const units = new Map(), ids = new Set();
    const unit = (id, all, live, over, more) => units.set(id, { id, all, live, over, ...more }).get(id);
    for (const d of ctx.desks.values()) {
      const team = ctx.teams.get(d.key);
      if ((d.room && ctx.rooms.has(d.room)) || (team && team.lead !== d)) continue;
      const all = [d, ...(team?.workers || [])];
      unit(d.key, all, all.some((one) => busy(one, ctx)), AN.at(latest(all)), { d, team });
    }
    for (const r of c.rooms) unit(`room:${r.id}`, [], liveRoom(r), AN.at(r.last_active), { r });
    const joined = (a, b) => AN.at(a.first_seen) - AN.at(b.first_seen) || (a.key < b.key ? -1 : 1);
    const has = (u) => u.id === chosen || u.all.some((d) => d.key === chosen);
    const inSight = new Set([...(placed?.people.near || []), ...(placed?.rooms.near || [])]);
    const split = (all, most) => {
      const ranked = [...all].sort((a, b) => b.live - a.live || b.over - a.over || byId(a, b));
      const near = new Set(ranked.filter((u, i) => i < most || u.live || Date.now() - u.over < LINGER || (has(u) && inSight.has(u.id))));
      const id = (u) => u.id;
      return { near: all.filter((u) => near.has(u)).map(id), far: ranked.filter((u) => !near.has(u)).map(id) };
    };
    const all = [...units.values()], next = {
      people: split(all.filter((u) => u.d).sort((a, b) => joined(a.d, b.d)), PEOPLE),
      rooms: split(all.filter((u) => u.r), ROOMS), // they come in the order they were called
      teams: Object.fromEntries(all.filter((u) => u.team).map((u) => [u.id, [...u.team.workers].sort(joined).map((w) => w.key)])),
    };
    // Nobody comes or goes while the reader is on the list.
    held = Boolean(placed) && !AN.isHidden() && (inside || focused()) && JSON.stringify(placed) !== JSON.stringify(next);
    if (!held) placed = next;
    else {
      const { teams } = placed;
      for (const u of all) if (u.team && !open(u.d)) teams[u.id] = next.teams[u.id]; // but who is behind a folded row nobody sees: opened now, it has them all
      // Whoever another lead has called stays where they were read until that lead's row is opened, and then is there and here no more.
      for (const u of all) if (u.team && open(u.d)) {
        const theirs = new Set((teams[u.id] || []).filter((key) => next.teams[u.id].includes(key)));
        for (const id of Object.keys(teams)) if (id !== u.id) teams[id] = teams[id].filter((key) => !theirs.has(ctx.aliases.get(key) || key));
      }
    }

    const boss = drawBoss(c, n, sel?.kind === "boss"), there = (list, of) => list.map((id) => of.get(ctx.aliases.get(id) || id)).filter(Boolean);
    if (boss.row.parentNode !== root) root.prepend(boss.row);
    const teamOf = (w) => { const team = ctx.teams.get(w.key); return team?.lead === w ? null : team; }; // by now, wherever they are read
    const show = (u) => {
      if (u.r) return drawRoom(u.r, ctx, chosen).el;
      const rec = drawDesk(u.d, ctx, u.team, chosen), isOpen = u.team && open(u.d);
      const members = isOpen ? there(keysOf(u.d).map((key) => placed.teams[key]).find(Boolean) || [], ctx.desks).map((w) => drawDesk(w, ctx, teamOf(w), chosen).el) : [];
      reconcile(rec.team, members);
      reconcile(rec.el, members.length ? [rec.row, rec.team] : [rec.row]);
      rec.row.classList.toggle("holds", !isOpen && u.id !== chosen && has(u));
      return rec.el;
    };
    const list = (kind, to, text, note) => {
      const near = there(placed[kind].near, units), far = there(placed[kind].far, units), isOpen = opened.has(earlier(kind));
      setText(to.more.firstChild, text(far));
      setAttr(to.more, "aria-expanded", String(isOpen));
      to.more.classList.toggle("holds", !isOpen && far.some(has));
      reconcile(to.list, [...near.map(show), ...(far.length || note ? [to.moreRow] : []), ...(isOpen ? [...far.map(show), ...(note ? [note] : [])] : [])]);
    };
    const unlisted = Math.max(0, (c.optimized?.count || 0) - (c.optimized?.desks?.length || 0));
    setHidden(people.el, !next.people.near.length && !next.people.far.length && !unlisted);
    setText(people.title, L("员工", "Workers"));
    setText(rest, L(`还有 ${unlisted} 人更早，没有列出`, `${unlisted} more from earlier, not listed`));
    list("people", people, (far) => { const k = far.reduce((sum, u) => sum + u.all.length, unlisted); return L(`更早的 ${k} 人`, `${k} from earlier`); }, unlisted ? rest : null);
    setHidden(rooms.el, !c.rooms.length);
    setText(rooms.title, L("会议", "Meetings"));
    list("rooms", rooms, (far) => L(`更早的 ${far.length} 场`, `${far.length} from earlier`));
  }
  function start() {
    stop();
    root.append(people.el, rooms.el);
  }
  // Another workspace, or the other view.
  function stop() {
    for (const node of [people.list, rooms.list, root]) node.replaceChildren();
    recs.clear();
    placed = null;
    inside = held = false;
  }

  // ---- for the rest of the page
  // Someone is to be read: opens whatever they are behind.
  function reveal({ kind, id, key }, ctx) {
    const target = kind === "room" ? `room:${id}` : ctx?.aliases?.get(key) || key, d = ctx?.desks.get(target), team = d && ctx.teams?.get(target);
    if (!linearOffice() || !(d || ctx?.rooms.has(id)) || recs.get(target)?.row.isConnected) return;
    if (team && team.lead !== d) put(keysOf(team.lead), true);
    const top = team ? team.lead.key : target, list = d ? "people" : "rooms";
    if (placed?.[list].far.includes(top)) put([earlier(list)], true);
    else if (!placed?.[list].near.includes(top) || (team && !placed.teams[top]?.includes(target) && top !== target)) placed = null; // came while the reader was on the list
  }
  const find = ({ kind, id, key }) => recs.get(kind === "room" ? `room:${id}` : kind === "all" ? "@boss" : key)?.row;
  // The card on resting the pointer on a row: all there is to know of them.
  function card(row, tell) {
    const rec = recs.get(row.dataset.key), ctx = state.ctx;
    if (!rec) return;
    if (rec.scope.kind === "room") {
      const { r } = rec, live = liveRoom(r), line = (d) => [d.role, deskName(d), live && SEAT[ChatSwarm.seatTone(r, d)]().word].filter(Boolean).join(" · ");
      return tell(row, r.title, [roundText(r), AN.plural(r.seats.length, `${r.seats.length} 位参会`, `${r.seats.length} seat`, `${r.seats.length} seats`)], null, ...r.seats.map((s) => ctx.desks.get(s.desk)).filter(Boolean).map((d) => h("small", {}, line(d))));
    }
    const d = ctx.desks.get(rec.id), team = ctx.teams.get(rec.id), last = ctx.c.messages.findLast((m) => m.desk === d.key && m.kind !== "typing" && m.text);
    tell(row, d.role || nameOf(d), [nameOf(d) !== deskName(d) && deskName(d), accountOf(d), cliOf(d), team?.lead === d ? L("组长", "Lead") : d.bot ? L("专业员工", "Specialist") : d.swarm?.review && L("评审", "Review"), accessOf(d), rec.full], last,
      h("small", {}, [ledBy(d, team), L(`首次出现 ${fullTime(d.first_seen)}`, `First seen ${fullTime(d.first_seen)}`), L(`最近 ${fullTime(d.last_active)}`, `Last active ${fullTime(d.last_active)}`)].filter(Boolean).join(" · ")),
      d.identity?.model_source === "unknown" && h("small", {}, unknownModelNote().trim()));
  }
  return { render, stop, reveal, find, card };
})();

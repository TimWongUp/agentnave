const test = require("node:test");
const assert = require("node:assert/strict");
const { createPage } = require("./helpers/dom.cjs");

// The office drawn by the real common.js, chat-swarm.js and chat-office.js from an /app/chats/:id
// payload; only figures, the conversation column and layout are stood in for.
function office(routes = {}) {
  const page = createPage(routes);
  const { context, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  // A browser drops the focus of a node that is taken out of the page, even to put it back at once.
  const moves = [];
  const { remove } = proto;
  Object.assign(proto, {
    focus() { document.activeElement = this; },
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    remove() {
      if (this.parentNode) moves.push(this);
      if (this.contains(document.activeElement)) document.activeElement = document.body;
      remove.call(this);
    },
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    scrollIntoView(options) { this.shown = options; },
  });
  Object.defineProperty(proto, "isConnected", { get() { return document.documentElement.contains(this); } });
  Object.defineProperty(proto, "nextSibling", { get() { const all = this.parentNode?.children || []; return all[all.indexOf(this) + 1] || null; } });
  document.activeElement = document.body;
  const zone = (tag, cls) => page.add(tag, { class: cls });
  const el = { boss: zone("section", "boss"), desks: zone("div", "desks"), rooms: zone("div", "rooms"), floor: zone("div", "floor"),
    office: zone("div", "office"), deskCount: zone("span", "count"), head: zone("header", "head") };
  const state = { groupsData: [], drawer: { kind: "all" }, ready: true, bossRec: null, deskRecs: new Map(), roomRecs: new Map(), seatRecs: new Map(), away: new Map(), closing: new Map(), known: new Set() };
  const figure = () => document.createElement("span");
  Object.assign(context, context.AN, {
    el, state, FIG: 100, DONE_FOR: 8000, UNKNOWN_MODEL_NOTE: "", deskChar: () => "c", reduceMotion: { matches: true },
    ART: { ...context.AN.art, character: () => "c", figure, head: figure, roundHead: figure, lid: figure, url: (p) => p, version: () => 1 },
    Laptop: { create: () => Object.assign(document.createElement("i"), { laptop: { dress() {} } }) },
    ResizeObserver: class { observe() {} },
    getComputedStyle: () => ({ getPropertyValue: () => "2", columnGap: "10px", gridTemplateColumns: "1fr" }),
  });
  let shown;
  const draw = (chat = shown, newGroup = false) => {
    shown = state.chat = chat;
    const listed = [...chat.desks, ...(chat.optimized?.desks || [])];
    const ctx = { c: chat, desks: new Map(listed.map((d) => [d.key, d])), drawn: new Set(chat.desks.map((d) => d.key)),
      rooms: new Map(chat.rooms.map((r) => [r.id, r])), fullRooms: new Set(chat.rooms.filter((r) => r.status === "running").map((r) => r.id)) };
    moves.length = 0;
    state.ctx = ctx;
    context.renderOffice(chat, ctx, { running: 0, review: 0 }, newGroup);
  };
  context.renderAll = draw;
  context.openScope = (scope, opener) => { state.drawer = scope; state.opener = opener; draw(); };
  context.setTimeout = (fn, ms) => { const id = setTimeout(fn, ms); id.unref?.(); return id; }; // the clock on the wall would keep the test going
  page.load("office-gears.js");
  page.load("office-look.js");
  page.load("chat-swarm.js");
  page.load("chat-office.js");
  const desk = (key) => state.deskRecs.get(key)?.el;
  return { page, el, state, document, draw, desk, moves, pods: () => el.desks.querySelectorAll(".pod"),
    top: () => el.desks.children.map((n) => (n.classList.contains("pod") ? "pod" : [...state.deskRecs].find(([, r]) => r.el === n)?.[0])) };
}

const at = new Date().toISOString();
const desk = (key, status = "idle", swarm = null, extra = {}) => ({
  key, kind: "task", provider: "codex", model: "m", role: `职责 ${key}`, status, swarm, aliases: [], room: null,
  identity: { handle: `@${key}`, handle_short: `@${key}`, cli: "Codex" },
  activities: status === "running" ? [{ kind: "private", status }] : [], first_seen: at, last_active: at, ...extra,
});
const lead = (status = "idle", swarm = {}, extra) => desk("lead", status, { lead: null, status: "succeeded", asking: 0, ...swarm }, extra);
const worker = (key, status, swarm = {}) =>
  desk(key, status, { lead: "lead", status: status === "idle" ? "succeeded" : status, asking: 0, ...swarm });
const chat = (desks, extra = {}) => ({ group: "ws", host: "pi", label: "Pi", desks, rooms: [], messages: [], optimized: { count: 0, desks: [] }, ...extra });
// Newest first, as the payload orders drawn desks.
const team = () => [desk("new"), worker("w2", "running"), worker("w1", "idle"), lead(), desk("old")];

test("a team stands in one frame at its lead's place and ordinary desks stay as they are", () => {
  const o = office();
  o.draw(chat(team()), true);
  assert.deepEqual(o.top(), ["new", "pod", "old"]);
  const [pod] = o.pods();
  const inside = pod.querySelector(".pod-grid").children;
  assert.deepEqual(inside, ["lead", "w1", "w2"].map(o.desk), "the lead first, then workers as they joined");
  assert.equal(pod.querySelector(".pod-name").textContent, "职责 lead");
  assert.equal(pod.querySelector(".pod-tally").textContent, "1 进行中1 已结束");
  assert.equal(o.state.deskRecs.get("lead").say.textContent, "", "nothing stands over a lead in the usual course of things");
  assert.match(o.desk("lead").getAttribute("aria-label"), /等 1 位员工/, "it is read out all the same");
  assert.equal(o.state.deskRecs.get("lead").lead.hidden, false);
  assert.equal(o.state.deskRecs.get("lead").lead.textContent, "组长");
  assert.match(pod.querySelector(".pod-toggle").getAttribute("aria-label"), /组长 @lead · 2 位员工/);
  assert.equal(o.state.deskRecs.get("w1").lead.hidden, true);
  assert.match(o.desk("w1").getAttribute("aria-label"), /由 @lead 派出/);
  assert.doesNotMatch(o.desk("old").getAttribute("aria-label"), /派出/);

  // The same desks without a swarm draw the plain office.
  const plain = office();
  plain.draw(chat(team().map((d) => ({ ...d, swarm: null }))), true);
  assert.deepEqual(plain.top(), ["new", "w2", "w1", "lead", "old"]);
  assert.equal(plain.pods().length, 0);
});

test("legacy payloads retain all desks and a split team follows its lead on either side of the limit", () => {
  const o = office();
  const legacy = team().map(({ swarm, ...d }) => d);
  o.draw(chat(legacy), true);
  assert.equal(o.pods().length, 0);
  assert.equal(o.top().length, 5);
  // Even a legacy split payload cannot create orphaned or duplicate desks.
  o.state.optimizedOpen = true;
  o.draw(chat([worker("w1", "idle"), desk("old")], { optimized: { count: 1, desks: [lead()] } }));
  assert.deepEqual(o.top().slice(0, 1), ["old"]);
  assert.equal(o.pods().length, 0);
  assert.equal(o.el.desks.querySelectorAll(".folded-team .desk").length, 2);
  o.draw(chat([lead(), desk("old")], { optimized: { count: 1, desks: [worker("w1", "idle")] } }));
  assert.equal(o.pods().length, 1);
  assert.equal(o.state.deskRecs.get("lead").lead.hidden, false);
  assert.equal(o.el.desks.querySelector(".optimized"), null);
  assert.equal(o.pods()[0].querySelector(".worker"), o.desk("w1"));
  o.draw(chat([lead(), desk("old")]));
  assert.equal(o.pods().length, 1, "a childless lead still has its group chat");
  assert.equal(o.pods()[0].querySelector(".desk"), o.desk("lead"));
});

test("progress counts every ended worker together, also those past the running limit", () => {
  const o = office();
  const desks = [worker("stop", "idle", { status: "cancelled" }), worker("cut", "unknown", { status: "interrupted" }), worker("ask", "running", { asking: 2 }), lead()];
  o.draw(chat(desks, { optimized: { count: 1, desks: [worker("gone", "idle")] } }), true);
  const [pod] = o.pods();
  assert.equal(pod.querySelector(".pod-tally").textContent, "3 已结束");
  assert.equal(pod.querySelector(".pod-ask").textContent, "1 待答复");
  assert.match(pod.querySelector(".pod-ask").getAttribute("aria-label"), /1 个工位待答复/);
  assert.equal(o.state.deskRecs.get("ask").say.textContent, "?");
  assert.match(o.desk("ask").getAttribute("aria-label"), /等待答复/);
  assert.equal(o.state.deskRecs.get("stop").say.textContent, "");
  assert.match(o.desk("stop").getAttribute("aria-label"), /已取消/);
  const retired = o.desk("gone");
  assert.equal(retired.closest(".pod"), pod);
  assert.equal(retired.querySelector(".role").textContent, "职责 gone");
  retired.click();
  assert.equal(o.state.drawer.key, "gone");
});

test("unchanged polls move nothing, and a desk keeps its node and focus as it joins and leaves a team", () => {
  const o = office();
  const loose = team().map((d) => (d.key === "w2" ? { ...d, swarm: null } : d));
  o.draw(chat(loose), true);
  const node = o.desk("w2");
  node.focus();
  o.draw(chat(team()));
  assert.equal(node.parentNode, o.pods()[0].querySelector(".pod-grid"));
  assert.equal(o.document.activeElement, node);
  const frame = o.pods()[0];
  const chips = frame.querySelectorAll(".pod-n");
  o.draw(chat(team()));
  assert.equal(o.moves.length, 0, "an unchanged poll takes nothing out of the page");
  assert.equal(o.pods()[0], frame);
  assert.deepEqual(frame.querySelectorAll(".pod-n"), chips);
  // A worker that joins is added behind the others.
  o.draw(chat([worker("w3", "running"), ...team()]));
  assert.equal(o.moves.length, 0);
  assert.deepEqual(frame.querySelector(".pod-grid").children, ["lead", "w1", "w2", "w3"].map(o.desk));
  // The session goes on with ordinary work: the team dissolves around the same desks.
  o.draw(chat(team().map((d) => ({ ...d, swarm: null }))));
  assert.equal(o.desk("w2"), node);
  assert.equal(o.document.activeElement, node);
  assert.deepEqual(o.top(), ["new", "w2", "w1", "lead", "old"]);
});

test("in linear a folded team stays folded across polls and leads to each question in turn", () => {
  const o = office();
  o.el.floor.dataset.layout = "linear";
  const desks = () => [worker("b", "running", { asking: 1 }), worker("a", "running", { asking: 1 }), worker("w", "running"), lead()];
  o.draw(chat(desks()), true);
  const [pod] = o.pods();
  const toggle = pod.querySelector(".pod-toggle"), grid = pod.querySelector(".pod-grid"), ask = pod.querySelector(".pod-ask");
  toggle.focus();
  toggle.click();
  assert.equal(grid.hidden, true);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.ok(toggle.querySelector(".pod-caret"));
  assert.equal(o.document.activeElement, toggle);
  // Its session was named meanwhile: the desk has a new key and its old one as an alias.
  o.draw(chat(desks()));
  assert.equal(grid.hidden, true);
  const renamed = desks().map((d) => (d.key === "lead" ? { ...d, key: "thread", aliases: ["lead"] } : { ...d, swarm: { ...d.swarm, lead: "thread" } }));
  o.draw(chat(renamed));
  assert.equal(o.pods()[0].querySelector(".pod-grid").hidden, true);
  o.draw(chat(desks()));

  assert.equal(ask.hidden, false);
  o.pods()[0].querySelector(".pod-ask").click();
  assert.equal(o.pods()[0].querySelector(".pod-grid").hidden, false);
  assert.equal(o.state.drawer.key, "a");
  assert.equal(o.state.opener, o.desk("a"));
  assert.ok(o.desk("a").shown);
  o.pods()[0].querySelector(".pod-ask").click();
  assert.equal(o.state.drawer.key, "b");

  // Folded around the open desk, the frame carries the selection; answered, the button goes and its focus stays near.
  o.pods()[0].querySelector(".pod-toggle").click();
  assert.equal(o.pods()[0].classList.contains("sel"), true);
  o.pods()[0].querySelector(".pod-ask").focus();
  o.draw(chat(desks().map((d) => ({ ...d, swarm: { ...d.swarm, asking: 0 } }))));
  assert.equal(o.pods()[0].querySelector(".pod-ask").hidden, true);
  assert.equal(o.document.activeElement, o.pods()[0].querySelector(".pod-toggle"));
});

// A team in linear: who stands in the open, whom the row of the finished holds, and what that row says.
function linearTeam() {
  const o = office();
  o.el.floor.dataset.layout = "linear";
  const grid = () => o.pods()[0].querySelector(".pod-grid"), row = () => grid().querySelector(".pod-done"), rest = () => grid().querySelector(".pod-rest");
  const keys = (node) => node.children.filter((n) => n.classList.contains("desk")).map((n) => n.dataset.key);
  return { ...o, grid, row, rest, open: () => keys(grid()), put: () => (rest() ? keys(rest()) : []),
    said: () => row() && [row().children[1].textContent, row().getAttribute("aria-expanded"), rest().hidden] };
}

test("in linear every ended member (succeeded, failed, blocked, stopped) waits behind one row; expanding still shows their true outcome", () => {
  const o = linearTeam();
  // Newest first in the payload, oldest first in the list.
  o.draw(chat([worker("lost", "idle", { status: "unknown" }), worker("bad", "failed"), worker("blk", "idle", { status: "blocked" }), worker("ask", "running", { asking: 1 }),
    worker("one", "idle"), worker("run", "running"), lead()]), true);
  assert.deepEqual([o.open(), o.put(), o.said()], [["run", "ask"], ["one", "blk", "bad", "lost"], ["已结束 4", "false", true]]);
  assert.equal(o.row().tagName, "BUTTON");
  assert.match(o.row().getAttribute("aria-label"), /^已结束 4，小组 职责 lead$/);
  assert.equal(o.grid().children.at(-1), o.rest(), "they come right after their row");
  // Expanding the ended row still shows each member's real result and screen-reader status.
  o.row().click();
  assert.deepEqual(o.said(), ["已结束 4", "true", false]);
  assert.equal(o.desk("bad").querySelector(".row-state").textContent, "未成功");
  assert.equal(o.desk("blk").querySelector(".row-state").textContent, "未成功");
  assert.equal(o.desk("lost").querySelector(".row-state").textContent, "已停止");
  assert.equal(o.desk("one").querySelector(".row-state").textContent, "");
  assert.match(o.desk("bad").getAttribute("aria-label"), /上次失败/);
  assert.match(o.desk("blk").getAttribute("aria-label"), /受阻/);
  // English copy switches "已结束 N" -> "N ended" as well.
  o.document.documentElement.lang = "en";
  o.draw();
  assert.equal(o.row().children[1].textContent, "4 ended");
  assert.match(o.row().getAttribute("aria-label"), /^4 ended, team 职责 lead$/);
  o.document.documentElement.lang = "zh-CN";
  // A failed member dispatched again comes back out as running.
  o.draw(chat([worker("lost", "idle", { status: "unknown" }), worker("bad", "running"), worker("blk", "idle", { status: "blocked" }), worker("ask", "running", { asking: 1 }),
    worker("one", "idle"), worker("run", "running"), lead()]));
  assert.deepEqual([o.open(), o.put()], [["run", "ask", "bad"], ["one", "blk", "lost"]]);
  // Nobody has ended: no row for it.
  o.draw(chat([worker("run", "running"), lead()]));
  assert.deepEqual([o.open(), o.row()], [["run"], null]);
  // On the canvas nothing is put away behind a linear row.
  const orbit = office();
  orbit.draw(chat([worker("run", "running"), worker("one", "idle"), lead()]), true);
  assert.equal(orbit.pods()[0].querySelector(".pod-done"), null);
  assert.equal(orbit.desk("one").closest(".pod-rest"), null);
});

test("opened by the reader it stays open across polls and a new session name, and takes in whoever finishes next", () => {
  const o = linearTeam(), desks = (w2 = "running") => [worker("w2", w2), worker("w1", "idle"), lead()];
  o.draw(chat(desks()), true);
  o.row().focus();
  o.row().click();
  assert.deepEqual(o.said(), ["已结束 1", "true", false]);
  assert.equal(o.document.activeElement, o.row());
  o.draw(chat(desks()));
  assert.deepEqual(o.said(), ["已结束 1", "true", false]);
  o.draw(chat(desks("idle")));
  assert.deepEqual([o.open(), o.put(), o.said()], [[], ["w1", "w2"], ["已结束 2", "true", false]]);
  o.draw(chat(desks("idle").map((d) => (d.key === "lead" ? { ...d, key: "thread", aliases: ["lead"] } : { ...d, swarm: { ...d.swarm, lead: "thread" } }))));
  assert.deepEqual(o.said(), ["已结束 2", "true", false]);
  o.row().click();
  assert.deepEqual(o.said(), ["已结束 2", "false", true]);
  // Set to work again, a member comes out by itself.
  o.draw(chat(desks()));
  assert.deepEqual([o.open(), o.put()], [["w2"], ["w1"]]);
});

test("whoever is being read or has the keyboard stays in place when they finish and is put away afterwards", () => {
  const o = linearTeam(), as = (a, b) => chat([worker("c", "running"), worker("b", b), worker("a", a), lead()]);
  o.draw(as("running", "running"), true);
  o.desk("a").click();
  o.desk("b").focus();
  o.draw(as("idle", "idle"));
  assert.deepEqual([o.open(), o.row()], [["a", "b", "c"], null]);
  assert.equal(o.document.activeElement, o.desk("b"));
  o.desk("c").focus();
  o.draw();
  assert.deepEqual([o.open(), o.put()], [["a", "c"], ["b"]]);
  o.desk("c").click();
  assert.deepEqual([o.open(), o.put()], [["c"], ["a", "b"]]);
});

test("someone put away is brought out when they are to be read, also from within a folded team", () => {
  const o = linearTeam(), desks = [worker("w2", "running"), { ...worker("w1", "idle"), aliases: ["early"] }, lead()];
  o.draw(chat(desks), true);
  const reveal = (key) => o.page.run("ChatSwarm").reveal(key, o.state.ctx);
  assert.equal(reveal("w2"), null, "nothing to open for whoever is in the open");
  assert.equal(reveal("w1"), o.desk("w1"));
  o.draw();
  assert.deepEqual(o.said(), ["已结束 1", "true", false]);
  assert.equal(reveal("w1"), null);
  o.row().click();
  o.pods()[0].querySelector(".pod-toggle").click();
  assert.equal(o.grid().hidden, true);
  reveal("w1");
  o.draw();
  assert.deepEqual([o.grid().hidden, o.said()], [false, ["已结束 1", "true", false]]);
});

test("only leads and direct employees get scenes, workers keep their button and status avatar", () => {
  const o = office();
  const specialist = { ...worker("art", "idle"), bot: "artist" };
  o.draw(chat([...team(), specialist, desk("solo", "idle", null, { bot: "artist" }),
    worker("wait", "running", { asking: 1 }), worker("fail", "failed"), worker("audit", "idle", { review: true })]), true);
  const done = o.desk("w1");
  // A face and, around it, the line that carries the state: nothing else marks who is done.
  const cell = (key) => o.desk(key).querySelector(".finished-face").children.map((n) => n.getAttribute("class"));
  const [, line] = cell("w1");
  assert.equal(line, "frame");
  for (const [key, tone] of Object.entries({ art: "done", w1: "done", w2: "run", fail: "done", wait: "ask", audit: "done" })) {
    assert.equal(o.desk(key).dataset.tone, tone);
    assert.equal(o.desk(key).querySelector(".scene"), null);
    assert.deepEqual([cell(key).length, cell(key)[1]], [2, "frame"]);
    assert.doesNotMatch(o.desk(key).textContent, /✓/);
  }
  assert.equal(o.desk("art").querySelector(".worker-badge").textContent, "专业");
  assert.equal(o.desk("audit").querySelector(".worker-badge").textContent, "评审");
  for (const key of ["lead", "solo", "new", "old"]) {
    const node = o.desk(key);
    assert.ok(node.querySelector(".scene .l-chair"));
    assert.ok(node.querySelector(".scene .l-desk"));
  }
  assert.equal(o.state.deskRecs.get("art").specialist.hidden, false);
  o.draw(chat([worker("w1", "running"), lead()]));
  assert.equal(o.desk("w1"), done);
  assert.equal(done.querySelector(".scene"), null);
  assert.equal(done.dataset.tone, "run");
  // Leads and direct employees who fail still alert with data-tone="bad" and "!".
  o.draw(chat([lead("failed", { status: "failed" }), desk("directFail", "failed"), worker("fail", "failed")]));
  assert.deepEqual([o.desk("lead").dataset.tone, o.state.deskRecs.get("lead").say.textContent], ["bad", "!"]);
  assert.deepEqual([o.desk("directFail").dataset.tone, o.state.deskRecs.get("directFail").say.textContent], ["bad", "!"]);
  assert.deepEqual([o.desk("fail").dataset.tone, o.state.deskRecs.get("fail").say.textContent], ["done", ""]);
});

test("folded Orbit workers place specialist and review captions below their names", () => {
  const o = office();
  o.el.floor.dataset.layout = "orbit";
  o.state.optimizedOpen = true;
  const pro = { ...worker("pro", "idle"), bot: "artist" };
  const audit = worker("audit", "idle", { review: true });
  o.draw(chat([], { optimized: { count: 3, desks: [lead(), pro, audit] } }), true);
  const badges = o.el.desks.querySelectorAll(".folded-team .worker .desk-tags .worker-badge");
  assert.deepEqual(Array.from(badges, badge => badge.textContent).sort(), ["专业", "评审"]);
  const css = require("node:fs").readFileSync(__dirname + "/../chat.css", "utf8");
  // In orbit's corner list a member is a face in a cell; what the mark says is in the name read out for it.
  assert.match(css, /\.corner \.worker :is\(\.label, \.desk-tags\) \{ display: none; \}/);
  assert.match(css, /\.corner \.desk:not\(\.worker\) \.desk-tags \{ position: static; order: 2; flex: none; flex-direction: row; gap: 5px; max-width: none; \}/);
  const spoken = o.el.desks.querySelectorAll(".folded-team .worker").map((n) => n.getAttribute("aria-label"));
  for (const word of ["专业", "评审"]) assert.ok(spoken.some((label) => label.includes(word)), `${word}: ${spoken}`);
});

test("swarm preview distinguishes undeclared, read and write access on visible and folded desks", async () => {
  const page = createPage({}, { Response, setTimeout() {}, location: new URL("http://localhost/preview.html?mock&scene=swarm&history&limit=3") });
  page.context.window.fetch = page.context.fetch;
  page.load("mock.js");
  const data = await (await page.context.window.fetch("/app/chats/swarm-office")).json();
  const access = Object.fromEntries([...data.desks, ...data.optimized.desks].map(d => [d.key, d.access]));
  for (const key of ["ui", "design", "docs"]) assert.equal(access[key], null);
  assert.equal(access.review, "read");
  assert.equal(access.links, "read");
  assert.equal(access.palette, "write");
});

test("the preview's demo is one round of ordinary work: people come, ask, fail, hand in and meet, and it can be held", async () => {
  let now = Date.parse("2026-01-01T00:00:00Z"), hold = null;
  const Clock = class extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } };
  const page = createPage({}, { Response, setTimeout() {}, Date: Clock, addEventListener: (type, fn) => { if (type === "agentnave:demo") hold = fn; }, location: new URL("http://localhost/preview.html?mock&demo") });
  page.context.window.fetch = page.context.fetch;
  page.load("mock.js");
  const begin = now, look = async (second) => { now = begin + second * 1000; return (await page.context.window.fetch("/app/chats/swarm-office")).json(); };
  const team = (c) => c.desks.filter((d) => d.swarm?.lead === "ui");
  assert.deepEqual((await look(0)).desks, []);
  const steps = { 9: await look(9), 22: await look(22), 29: await look(29), 35: await look(35), 44: await look(44), 55: await look(55) };
  assert.equal(steps[9].desks.filter((d) => !d.swarm?.lead).length, 5, "five direct reports");
  assert.equal(steps[22].desks.find((d) => d.key === "palette").swarm.asking, 1);
  assert.deepEqual([steps[29].desks.find((d) => d.key === "palette").swarm.asking, steps[29].desks.find((d) => d.key === "review").status], [0, "failed"]);
  assert.equal(team(steps[35]).length, 10, "more than the canvas has faces for");
  assert.equal(steps[44].rooms[0].status, "running");
  assert.ok(steps[55].desks.every((d) => d.status !== "running"));
  for (const c of Object.values(steps)) assert.equal(new Set(c.messages.map((m) => m.id)).size, c.messages.length);
  // The next round begins anew, with messages the page has not seen.
  const next = await look(69), seen = new Set(steps[9].messages.map((m) => m.id));
  assert.ok(next.messages.length && next.messages.every((m) => !seen.has(m.id)));
  hold({ detail: { paused: true } });
  assert.equal((await look(95)).desks.length, next.desks.length, "held, it stays where it is");
  hold({ detail: { paused: false } });
  assert.ok((await look(110)).desks.length > next.desks.length);
});

test("linear desks show Read-only only for declared read access, even after the same desk changes", () => {
  const o = office();
  o.el.floor.dataset.layout = "linear";
  const who = lead();
  for (const [access, label] of [["read", "只读"], ["write", "可写"], [null, ""], [undefined, ""], ["read", "只读"]]) {
    o.draw(chat([{ ...who, access }, desk("design", "idle", null, { bot: "artist" })]));
    const tag = o.desk("lead").querySelector(".tag-access");
    assert.equal(tag.hidden, !label);
    assert.equal(tag.textContent, label);
    assert.equal(o.desk("design").querySelector(".tag-access").hidden, true);
  }
  const css = require("node:fs").readFileSync(__dirname + "/../chat.css", "utf8");
  assert.match(css, /\.desk-tags \[hidden\]\s*\{\s*display: none !important/);
});

test("role labels follow the layout, language and the worker's current assignment", () => {
  const o = office();
  const pro = { ...worker("pro", "idle"), bot: "artist", access: "read" };
  const reviewer = worker("audit", "idle", { review: true });
  o.el.floor.dataset.layout = "linear";
  o.draw(chat([lead(), pro, reviewer]), true);
  const tag = (who, name) => o.desk(who).querySelector(name === "role" ? ".who .tag-role" : ".desk-tags .tag-" + name); // "Lead" stands by the name
  assert.equal(o.el.desks.querySelector(".worker-badge"), null);
  for (const [who, name, label] of [
    ["lead", "role", "组长"], ["pro", "specialist", "专业"], ["pro", "access", "只读"], ["audit", "review", "评审"],
  ]) {
    assert.equal(tag(who, name).hidden, false);
    assert.equal(tag(who, name).textContent, label);
  }
  o.document.documentElement.lang = "en";
  o.draw();
  assert.equal(tag("pro", "specialist").textContent, "Specialist");
  assert.equal(tag("audit", "review").textContent, "Review");
  o.el.floor.dataset.layout = "orbit";
  o.draw();
  assert.equal(o.desk("audit").querySelector(".worker-badge").textContent, "Review");
  o.draw(chat([lead(), pro, worker("audit", "idle")]));
  assert.equal(o.desk("audit").querySelector(".worker-badge"), null);
  assert.equal(tag("audit", "review").hidden, true);
});

test("linear tree uses model logos on every level and folds whole teams separately from direct staff", () => {
  const o = office();
  o.el.floor.dataset.layout = "linear";
  o.state.optimizedOpen = true;
  o.page.context.window.Avatars = {
    family: (_, model) => model === "m" ? "gpt" : null,
    custom: () => false,
    create: (kind, family) => {
      assert.equal(kind, "family");
      assert.equal(family, "gpt");
      return o.document.createElement("img");
    },
  };
  const archived = { ...lead(), key: "archive" };
  const member = worker("x", "idle", { lead: "archive" });
  const meeting = { id: "r", status: "running", seats: [{ seat: "s", desk: "seat" }], title: "讨论" };
  o.draw(chat([...team(), desk("seat", "idle", null, { room: "r" })], {
    optimized: { count: 3, desks: [member, desk("direct"), archived] }, rooms: [meeting],
  }), true);
  assert.equal(o.el.boss.querySelectorAll(".model-logo").length, 1); // whoever sits in the meeting: the supervisor has the mark of their app
  assert.equal(o.el.boss.querySelector(".scene"), null);
  assert.equal(o.el.desks.querySelector(".scene"), null);
  assert.equal(o.el.desks.querySelectorAll(".folded-team .model-logo").length, 2);
  assert.equal(o.el.desks.querySelectorAll(".folded-direct .desk").length, 1);
  assert.equal(o.el.desks.querySelector(".folded-team .pod-tally").textContent, "1/1");
  member.access = "read";
  o.draw();
  assert.equal(o.el.desks.querySelector(".folded-team .worker .tag-access").textContent, "只读");
  o.document.documentElement.lang = "en";
  o.draw();
  assert.match(o.el.desks.querySelector(".optimized-h").textContent, /Optimized/);
  assert.equal(o.el.desks.querySelector(".folded-team .pod-tally").textContent, "1/1");
  assert.equal(o.el.desks.querySelector(".folded-team .worker").dataset.key, "x");
  assert.equal(o.pods()[0].querySelectorAll(".worker").length, 2);
  o.el.desks.querySelector(".folded-team .worker").click();
  assert.equal(o.state.drawer.key, "x");
  o.el.desks.querySelector(".folded-head .desk").click();
  assert.equal(o.state.drawer.key, "archive");
  o.page.context.reduceMotion.matches = false;
  assert.equal(o.page.run("canAnimate()"), false);
  const css = require("node:fs").readFileSync(__dirname + "/../chat.css", "utf8");
  assert.match(css, /\[data-layout="linear"\] \*[^{}]+\{ animation: none !important; transition: none !important/);
});

test("a finished face follows replacement and restoration of its character set", async () => {
  const routes = { "/app/characters": {} };
  const o = office(routes);
  const { context } = o.page;
  context.window.Avatars = { family: () => "gpt", custom: () => false };
  context.ART = { ...context.ART, head: context.AN.art.head, roundHead: context.AN.art.roundHead };
  context.deskChar = d => context.AN.art.character(d.provider, d.model);
  const face = () => o.desk("w1").querySelector(".finished-face").children[0].dataset.char;
  o.draw(chat(team()), true);
  const original = face();
  for (const version of ["1", "2", null]) {
    routes["/app/characters"] = version ? { gpt: version } : {};
    await context.AN.art.charactersChanged();
    o.draw();
    assert.equal(face(), version ? "@gpt@" + version : original);
  }
});

test("a member sitting in a meeting still reads as in the meeting", () => {
  const o = office();
  const seated = { ...lead(), room: "r", activities: [{ kind: "meeting", room: "r", seat: "s", status: "running" }] };
  o.draw(chat([worker("w", "running"), seated], { rooms: [{ id: "r", title: "评审", status: "running", seats: [{ seat: "s", desk: "lead" }], round: null }] }), true);
  assert.equal(o.state.deskRecs.get("lead").say.textContent, "");
  assert.match(o.desk("lead").getAttribute("aria-label"), /在会议室「评审」/);
  assert.equal(o.desk("lead").classList.contains("away"), true);
  assert.equal(o.el.rooms.children.length, 1);
});

test("several questions from one desk count as that one desk, from the office's own answer", () => {
  const o = office();
  // The payload data/tests/swarm.rs holds the App to.
  o.draw(chat(require("./fixtures/swarm-questions.json")), true);
  const ask = o.pods()[0].querySelector(".pod-ask");
  assert.equal(ask.textContent, "1 待答复");
  assert.equal(ask.getAttribute("aria-label"), "1 个工位待答复，查看");
  assert.equal(o.pods()[0].querySelector(".pod-tally").textContent, "1 进行中");
  for (let press = 0; press < 2; press++) {
    ask.click();
    assert.equal(o.state.drawer.key, "thread:asks", "the one desk, however often it is pressed");
  }
});

test("in linear every row ends with its state: a small wheel goes round for whoever is at work, a tick for done, and a word only for what else there is to know", () => {
  const o = office(), root = o.document.documentElement, all = ["lead", "solo", "rest", "run", "ask", "bad", "off", "end"];
  o.el.floor.dataset.layout = "linear";
  const seat = (key, status) => desk(key, status, null, { room: "r", activities: [{ kind: "meeting", room: "r", seat: key, status: status === "running" ? status : "succeeded" }] });
  const people = [lead("running"), worker("run", "running"), worker("ask", "running", { asking: 1 }), worker("bad", "failed"), worker("off", "idle", { status: "cancelled" }), worker("end", "idle"), desk("solo", "running"), desk("rest", "idle"), seat("s1", "running"), seat("s2", "idle")];
  const rooms = [{ id: "r", status: "running", title: "讨论", seats: ["s1", "s2"].map((key) => ({ seat: key, desk: key })) }, { id: "q", status: "review", pending_review: 1, title: "复核", seats: [] }, { id: "z", status: "idle", title: "旧会", seats: [] }];
  o.draw(chat(people, { rooms }), true);
  const state = (row) => { const cell = row.children.at(-1), [word, sign] = cell.children; assert.equal(cell.className, "row-state"); return [word.textContent, sign.dataset.tone, sign.hasAttribute("data-live")]; };
  const said = [["", "run", true], ["", "run", true], ["", "done", false], ["", "run", true], ["待答复", "ask", false], ["未成功", "bad", false], ["已停止", "off", false], ["", "done", false]];
  assert.deepEqual(all.map((who) => state(o.desk(who))), said);
  // A meeting has the same column, and says on hover and to a screen reader who is at their answer.
  const meets = o.el.boss.querySelectorAll(".td-row");
  assert.deepEqual(meets.map(state), [["", "run", true], ["待审核", "ask", false], ["", "done", false]]);
  for (const name of ["title", "aria-label"]) assert.match(meets[0].getAttribute(name), /职责 s1 作答中、职责 s2 已作答/, name);
  // A row begins with the plain logo of its model.
  for (const who of all) assert.deepEqual(o.desk(who).querySelector(".finished-face").children.map((n) => n.className), ["model-logo"], who);
  assert.equal(o.el.boss.querySelectorAll(".gear, .frame, .trim").length + o.el.desks.querySelectorAll(".gear, .frame, .trim").length, 0);
  // Back at rest it stands still; the hive's own signs only explain and never turn.
  o.draw(chat(people.map((d) => (d.key === "solo" ? desk("solo", "idle") : d)), { rooms }));
  assert.deepEqual(state(o.desk("solo")), ["", "done", false]);
  assert.equal(o.page.run('OfficeLook.sign(document.createElement("i"), "run")').hasAttribute("data-live"), false);
  assert.match(o.desk("run").getAttribute("aria-label"), /进行中|处理中/);
  const pod = o.pods()[0], talk = pod.querySelector(".pod-talk");
  assert.deepEqual([pod.querySelector(".pod-tally").textContent, talk.textContent, talk.getAttribute("title"), talk.children.length], ["3/5", "", "对话", 1]);
  assert.match(pod.querySelector(".pod-toggle").getAttribute("aria-label"), /1 进行中，3 已结束/);
  pod.querySelector(".pod-toggle").click();
  assert.equal(o.pods()[0].querySelector(".pod-tally").textContent, "3/5", "with the members folded away a team shows ended/total without alarming on member failures");
  // Tide's running sign also animates with its own wave motion (F1), and fan's ring turns.
  for (const theme of ["tide", "fan"]) {
    root.dataset.officeTheme = theme;
    o.draw();
    assert.deepEqual(state(o.desk("run")), ["", "run", true], theme);
  }
  delete root.dataset.officeTheme;
  o.draw();
  assert.deepEqual(state(o.desk("run")), ["", "run", true]);
});

test("linear tells who is who: the supervisor heads the page, every part has its name, a team is a box its lead heads, a meeting begins with its people", () => {
  const o = office(), root = o.document.documentElement;
  o.el.floor.dataset.layout = "linear";
  o.el.direct = o.page.add("section", { id: "direct" });
  o.el.direct.appendChild(o.page.add("div", { class: "pod-grid" }));
  o.el.directCount = o.page.add("span", {});
  const seats = (n, id) => Array.from({ length: n }, (_, i) => desk(id + i, "idle", null, { room: id }));
  const people = [...team(), { ...lead(), key: "other", role: "" }, desk("solo", "running"), desk("rest", "idle"), ...seats(3, "r"), ...seats(8, "q")];
  const rooms = ["r", "q"].map((id) => ({ id, status: "running", title: id, round: { number: 2, order: "serial" }, seats: people.filter((d) => d.room === id).map((d) => ({ seat: d.key, desk: d.key })) }));
  for (const theme of ["clockwork", "tide", "fan"]) {
    root.dataset.officeTheme = theme;
    o.draw(chat(people, { rooms }), theme === "clockwork");
    // The head: the mark of the app, not of a model, and what they are, in words.
    const mark = o.el.boss.querySelector(".boss-logo").children;
    assert.deepEqual([mark.length, mark[0].classList.contains("model-logo"), o.el.boss.querySelector(".zone-name").textContent], [1, false, "主管"]);
    assert.ok(o.el.boss.querySelector(".st").textContent);
    assert.deepEqual([o.el.boss.querySelector(".td-h").textContent, o.el.directCount.textContent, o.el.deskCount.textContent], ["会议2", "4", "2"]);
    assert.deepEqual(o.pods().map((n) => n.querySelector(".pod-toggle").hidden), [false, true], "a lead who has called nobody yet has nothing to count or fold");
    // "Lead" is said of leads alone, right behind the name.
    const leads = [...o.el.desks.querySelectorAll(".desk"), ...o.el.direct.querySelectorAll(".desk")].filter((n) => !n.querySelector(".who .tag-role").hidden);
    assert.deepEqual(leads.map((n) => [n.dataset.key, n.parentNode.className.split(" ")[0]]), [["lead", "pod"], ["other", "pod"]]);
    assert.equal(o.desk("lead").querySelector(".who").children.at(-1).textContent, "组长");
    // The people of a meeting come first in its row, three places at most, and nowhere else in it.
    const rows = o.el.boss.querySelectorAll(".td-row");
    assert.deepEqual(rows.map((n) => [n.children.map((x) => x.className), n.querySelectorAll(".td-head").length, n.querySelector(".td-heads small")?.textContent ?? ""]),
      [3, 2].map((n) => [["td-heads", "td-main", "row-state"], n, n === 2 ? "+6" : ""]));
  }
  const css = require("node:fs").readFileSync(__dirname + "/../chat.css", "utf8");
  assert.match(css, /\.floor\[data-layout="linear"\] :is\(\.pod, \.folded-team\) \{[^}]*border: 1px solid/);
  // Who waits for an answer is said where they are: the lead at the end of their own row, and only of members is there a count.
  const asks = (own, theirs) => {
    o.draw(chat([{ ...lead("running"), swarm: { ...lead().swarm, status: "running", asking: own } }, worker("m", "running", { asking: theirs })]));
    const button = o.pods()[0].querySelector(".pod-ask");
    return [o.desk("lead").querySelector(".row-state").textContent, button.hidden ? "" : button.textContent];
  };
  assert.deepEqual([asks(1, 0), asks(0, 1), asks(1, 1)], [["待答复", ""], ["", "1 待答复"], ["待答复", "1 待答复"]]);
  // Leads answer to the supervisor as much as the others do: both headings say so.
  const page = require("node:fs").readFileSync(__dirname + "/../chat.html", "utf8");
  assert.deepEqual([...page.matchAll(/>(直属[^<]+)<span id="(direct|desks)-count"/g)].map(([, name]) => name), ["直属员工", "直属小组"]);
  // On the canvas nothing of this is said twice.
  o.el.floor.dataset.layout = "orbit";
  o.draw();
  assert.equal(o.el.boss.querySelector(".zone-name").textContent, "主管办公室");
  assert.equal(o.el.desks.querySelectorAll(".who").length, 0);
});

test("the number at work is the same people wherever it is told: whoever waits for an answer is not at work, a seat is while it answers", () => {
  const o = office(), seat = (key, status) => desk(key, status === "running" ? "running" : "idle", null, { room: "r", activities: status && [{ kind: "meeting", room: "r", seat: key, status }] });
  const people = [lead("running"), worker("run", "running"), worker("ask", "running", { asking: 1 }), worker("end", "idle"), desk("solo", "pending"), seat("s1", "running"), seat("s2", "review"), seat("s3", null)];
  o.draw(chat(people, { rooms: [{ id: "r", status: "running", title: "讨论", seats: ["s1", "s2", "s3"].map((key) => ({ seat: key, desk: key })) }] }), true);
  const { context } = o.page, n = { ...context.counts(o.state.chat || context.state.ctx.c, context.state.ctx) };
  assert.deepEqual([n.running, n.asking], [4, 1]);
});

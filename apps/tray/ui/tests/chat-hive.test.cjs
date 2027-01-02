"use strict";
// The hive in the project list: the workspace as a honeycomb, drawn by the real chat-swarm.js.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

function hive({ orbit = false } = {}) {
  const page = createPage({});
  const { context, add, document } = page;
  const createSvg = document.createElementNS;
  document.createElementNS = (...args) => {
    const node = createSvg(...args);
    node.style.setProperty = (key, value) => { node.style[key] = value; };
    return node;
  };
  const proto = Object.getPrototypeOf(document.body);
  Object.defineProperty(proto, "firstChild", { configurable: true, get() { return this.children[0]; } });
  Object.assign(proto, { scrollIntoView(options) { calls.push(["scroll", this.id_ || this.className, options.behavior]); }, focus() { document.activeElement = this; } });
  const calls = [];
  const el = { hive: add("section", { id: "hive" }), floor: add("div", { class: "floor" }), desks: add("div"), boss: Object.assign(add("section"), { id_: "boss" }) };
  const state = { drawer: { kind: "all" }, deskRecs: new Map(), roomRecs: new Map(), bossRec: { st: { textContent: "等 2 个回复" } } };
  Object.assign(context, context.AN, { el, state, deskHash: (key) => key.length, deskName: (d) => d.key,
    channelName: (ctx, lead) => ctx.desks.get(lead)?.role || lead,
    openScope: (scope) => { calls.push(["open", { ...scope }]); state.drawer = scope; },
    ANMotion: { scrollBehavior: () => "smooth" } });
  // The rows of linear have tests of their own (chat-linear.test.cjs).
  context.Linear = { find: ({ kind, key }) => (kind === "all" ? el.boss : state.deskRecs.get(key)?.el) };
  if (orbit) context.Orbit = { on: () => true, wide: () => calls.push(["wide"]) };
  page.load("office-gears.js");
  page.load("office-look.js");
  page.load("chat-swarm.js");
  const swarm = page.run("ChatSwarm");
  const draw = (desks, { rooms = [], group = "ws", asks = [] } = {}) => {
    const ctx = { c: { group, messages: asks.map((desk) => ({ desk, approval: { status: "pending" } })) }, desks: new Map(desks.map((d) => [d.key, d])),
      rooms: new Map(rooms.map((r) => [r.id, r])), fullRooms: new Set(rooms.filter((r) => r.live).map((r) => r.id)), aliases: new Map(desks.flatMap((d) => d.aliases.map((key) => [key, d.key]))) };
    // As renderOffice leaves it: the teams, and whom the canvas has drawn.
    Object.assign(ctx, { teams: swarm.teams(ctx), floor: desks.filter((d) => !d.past) });
    for (const d of desks) if (!d.past) state.deskRecs.set(d.key, { el: Object.assign(state.deskRecs.get(d.key)?.el || add("button"), { id_: d.key }) });
    swarm.drawHive(ctx);
    return ctx;
  };
  const unit = (id) => el.hive.querySelectorAll(".u").find((n) => n.getAttribute("data-unit") === id);
  const centre = (cell) => {
    const points = cell.getAttribute("points").split(" ").map((p) => p.split(",").map(Number));
    return [0, 1].map((axis) => points.reduce((sum, p) => sum + p[axis], 0) / 6);
  };
  const spot = (id) => centre(unit(id).querySelector(".hull"));
  // Everyone who has a cell or a stretch of an edge, as their states.
  const people = (id) => { const u = unit(id); return (u.classList.contains("one") ? [u.querySelector("polygon.c")] : u.querySelectorAll(".seg")).map((n) => n.getAttribute("data-s")); };
  return { ...page, page, el, state, calls, draw, unit, centre, spot, people, cap: () => el.hive.querySelector(".hive-cap").textContent,
    button: (k) => el.hive.querySelector(`.hive-only [data-k="${k}"]`), svg: () => el.hive.querySelector("svg") };
}
const desk = (key, status = "idle", swarm = null, extra = {}) => ({ key, role: `职责 ${key}`, status, swarm, aliases: [], room: null, ...extra });
const done = { lead: null, status: "succeeded", asking: 0 };
const team = (key, ...workers) => [desk(key, "idle", done), ...workers.map((w) => desk(w.key || w, w.status || "idle", { lead: key, status: w.end || "succeeded", asking: 0 }))];
const apart = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const names = (prefix, n) => Array.from({ length: n }, (_, i) => `${prefix}${i}`);

test("one regular comb with the supervisor in it: a cell for each team, meeting and direct report, none over another, all in view", () => {
  for (const teams of [0, 1, 2, 3, 6, 12, 20]) for (const direct of [0, 1, 6, 9, 24]) {
    const o = hive(), what = `${teams} teams, ${direct} direct`;
    const leads = names("lead", teams), sizes = leads.map((_, i) => (i * 5) % 9);
    const desks = [...leads.flatMap((key, i) => team(key, ...names(`${key}-w`, sizes[i]))), ...names("solo", direct).map((key) => desk(key, "running"))];
    o.draw(desks, { rooms: [{ id: "r", title: "评审", live: true, seats: [{ desk: "x" }, { desk: "y" }] }] });
    const units = o.el.hive.querySelectorAll(".u");
    assert.equal(units.length, teams + direct + 2, what);
    leads.forEach((key, i) => assert.equal(o.people(key).length, sizes[i] + 1, "everyone in a team has a stretch of its edge"));
    assert.equal(o.people("room:r").length, 2, "and everyone in a meeting");
    const hulls = units.map((n) => n.querySelector(".hull")), wide = (n) => { const xs = n.getAttribute("points").split(" ").map((p) => Number(p.split(",")[0])); return Math.max(...xs) - Math.min(...xs); };
    const all = hulls.map(o.centre), cell = wide(hulls[0]), [x, y, w, h] = o.svg().getAttribute("viewBox").split(" ").map(Number);
    assert.deepEqual([x, y, w, h], [-104, -66, 208, 132], "drawn in px, whatever is in it");
    assert.ok(cell >= 17.5 && cell <= 33, `${what}: a cell is ${cell} wide`);
    for (const n of hulls) assert.ok(Math.abs(wide(n) - cell) < 0.05, "all of one size");
    all.forEach((a, i) => {
      assert.ok(Math.abs(a[0]) + cell / 2 <= w / 2 + 0.05 && Math.abs(a[1]) + cell / Math.sqrt(3) <= h / 2 + 0.05, `${what}: in view`);
      for (const b of all.slice(i + 1)) assert.ok(apart(a, b) > cell, `${what}: two cells overlap`);
    });
  }
  // One team or two stand beside the supervisor, not in a corner of the comb.
  for (const n of [1, 2, 3, 4, 5, 6]) {
    const o = hive(), keys = names("u", n), next = (o.draw(keys.map((key) => desk(key))), keys.map((key) => apart(o.spot(key), o.spot("@boss"))));
    assert.ok(Math.max(...next) - Math.min(...next) < 0.05, `${n} stand around the supervisor`);
  }
});

test("so many that the cells get small: whoever is done of the direct reports shares one, and nobody else is put away", () => {
  const o = hive(), desks = [...names("busy", 60).map((key) => desk(key, "running")), ...names("over", 60).map((key) => desk(key)), ...team("lead", "w")];
  o.draw(desks);
  assert.equal(o.el.hive.querySelectorAll(".u").length, 60 + 1 + 1 + 1);
  assert.deepEqual([o.unit("@done").querySelector(".n").textContent, o.unit("@done").getAttribute("aria-label")], ["60", "直属 60 人已完成"]);
  assert.equal(o.button("done").textContent, "已结束62", "they are counted all the same");
  o.calls.length = 0;
  o.unit("@done").onclick();
  assert.deepEqual(o.calls[0], ["open", { kind: "all" }]);
  // A large team is one stretch for each state instead of a hair for each member.
  o.draw(team("big", ...names("w", 30), { key: "x", status: "running" }), { group: "other" });
  assert.deepEqual(o.people("big"), ["run", "done"]);
});

const minute = (n) => new Date(Date.UTC(2026, 11, 24, 8, n)).toISOString();
const given = (n, desks) => [desks].flat().map((d) => ({ ...d, last_prompted: minute(n) }));
test("whoever is on the canvas is here in the same order around the supervisor, with meetings above and dispatch order reserved for navigation", () => {
  const turn = ([x, y], [bx, by]) => (Math.atan2(x - bx, by - y) + 2 * Math.PI + 1e-6) % (2 * Math.PI);
  for (let n = 1; n <= 12; n++) {
    const o = hive({ orbit: true }), units = names("u", n);
    // Every third is a team, one is a meeting under way; they arrive in any order.
    const rooms = n > 4 ? [{ id: "r", title: "评审", live: true, seats: [{ desk: "seat" }] }] : [];
    const desks = units.flatMap((key, i) => given(50 - i, i % 3 ? desk(key) : team(key, ...names(`${key}-w`, i + 2)))).reverse();
    const ctx = o.draw([...desks, ...(rooms.length ? given(1, desk("seat", "running", null, { room: "r" })) : [])], { rooms });
    const order = Array.from(o.page.run("ChatSwarm").clock(ctx));
    assert.deepEqual(order, [...units, ...(rooms.length ? ["room:r"] : [])]);
    if (rooms.length) assert.ok(o.spot("room:r")[1] < o.spot("@boss")[1], "the meeting is above the supervisor");
    const at = units.map((id) => turn(o.spot(id), o.spot("@boss")));
    at.forEach((angle, i) => { if (i) assert.ok(angle >= at[i - 1] - 1e-3, `${n}: ${order[i]} comes after ${order[i - 1]}, clockwise`); });
  }
  // Neither follow-up work nor a new key for the same desk should change its place.
  const o = hive(), a = given(3, team("alpha", "a1")), b = given(2, desk("beta")), c = given(1, desk("gamma"));
  o.draw([...a, ...b, ...c]);
  const top = o.spot("alpha"), second = o.spot("beta"), third = o.spot("gamma");
  o.draw([...a, ...b.map((d) => ({ ...d, key: "thread:beta", aliases: ["beta"] })), ...c]);
  assert.deepEqual([o.spot("alpha"), o.spot("thread:beta")], [top, second]);
  o.draw([...a, ...b, ...given(9, desk("gamma"))]);
  assert.deepEqual([o.spot("alpha"), o.spot("beta"), o.spot("gamma")], [top, second, third]);
});

test("whoever the canvas does not show is not here either: no cell, no hour, no number", () => {
  const o = hive(), live = [...given(9, team("lead", "w1", "w2")), ...given(8, desk("solo"))];
  o.draw(live);
  const cells = () => o.el.hive.querySelectorAll(".hull").map(o.centre), was = cells(), numbers = () => ["run", "ask", "done", "bad"].map((k) => o.button(k).textContent), said = [o.cap(), numbers()];
  const past = [...given(30, team("old", "o1")), ...given(31, desk("gone")), ...given(32, desk("left"))].map((d) => ({ ...d, past: true }));
  o.draw([...live, ...past], { rooms: [{ id: "r", title: "旧会", seats: [{ desk: "x" }] }] });
  assert.deepEqual(o.el.hive.querySelectorAll(".u").map((n) => n.getAttribute("data-unit")), ["lead", "solo", "@boss"]);
  assert.deepEqual([cells(), [o.cap(), numbers()]], [was, said]);
  assert.equal(o.cap(), "1 个组 3 人 · 直属 1 人");
  // The room for them grows or shrinks, or one of them gets to work: the hive goes along with the canvas.
  o.draw([...live, ...past.map((d) => ({ ...d, past: d.key !== "gone" }))]);
  assert.deepEqual(o.el.hive.querySelectorAll(".u").map((n) => n.getAttribute("data-unit")), ["gone", "lead", "solo", "@boss"], "the latest given work is first in reading order");
});

test("a cell says what in it is most to be seen to: a question, a lead/direct failure, or how many are at work; member failures stay grey", () => {
  const o = hive(), core = (id) => o.unit(id).querySelector(".n")?.textContent ?? null;
  const desks = [
    ...team("lead", { key: "w", status: "running" }, { key: "v", status: "running" }, { key: "z", status: "failed", end: "failed" }),
    ...team("badlead", "m1").map((d, i) => (i ? d : { ...d, status: "failed", swarm: { ...d.swarm, status: "failed" } })),
    desk("solo", "running"), desk("quiet"), desk("lost", "failed"), ...team("fin", "f"),
    ...team("allbad", { key: "a1", status: "failed", end: "failed" }, { key: "a2", end: "cancelled" }),
  ];
  o.draw(desks, { asks: ["w", "solo"] });
  assert.deepEqual(["lead", "badlead", "solo", "quiet", "lost", "fin", "allbad"].map(core), ["?", "!", "?", null, "!", null, null]);
  assert.deepEqual(o.people("lead"), ["ask", "run", "done", "done"], "failed member z reads as done grey, not bad red");
  assert.deepEqual(o.people("badlead"), ["bad", "done"], "a failed lead itself still shows a bad segment");
  assert.deepEqual(o.people("allbad"), ["done", "done", "done"], "all-failed members render as grey ended with no !");
  assert.equal(o.unit("fin").querySelectorAll(".tick").length, 1, "all done is ticked off");
  assert.equal(o.unit("allbad").querySelectorAll(".tick").length, 1, "team whose members all failed ticks off quietly when lead succeeded");
  o.draw(desks);
  assert.deepEqual(["lead", "badlead", "solo", "lost"].map(core), ["2", "!", null, "!"], "answered, lead shows running count (2), not !");
  o.draw(desks.filter((d) => d.key !== "z"));
  assert.equal(core("lead"), "2");
  assert.equal(o.el.hive.querySelectorAll("polyline").every((n) => n.classList.contains("seg")), true);
  // A meeting whose answers wait asks as one.
  const seats = [desk("s1", "idle", null, { room: "r" })], rooms = (pending_review) => [{ id: "r", title: "评审", live: true, pending_review, seats: [{ desk: "s1" }] }];
  o.draw([...desks, ...seats], { rooms: rooms(0) });
  assert.deepEqual([core("room:r"), o.unit("room:r").querySelectorAll(".talk").length], [null, 1]);
  o.draw([...desks, ...seats], { rooms: rooms(1) });
  assert.equal(core("room:r"), "?");
});

test("hovering or focusing a part names it in the caption, and leaving brings the workspace back", () => {
  const o = hive();
  const desks = [...team("lead", { key: "w1", status: "running" }, "w2", "w3"), ...team("fin", "f1"), ...team("stop", { key: "s1", end: "failed" }).map((d, i) => (i ? d : { ...d, status: "failed" })), desk("solo", "running")];
  o.draw(desks, { rooms: [{ id: "r", title: "配色评审", live: true, seats: [] }] });
  const summary = "3 个组 8 人 · 直属 1 人 · 1 场会";
  assert.equal(o.cap(), summary);
  for (const [id, text] of [["lead", "职责 lead · 2/3 交回"], ["fin", "职责 fin · 已交付"], ["stop", "职责 stop · 未成功"], ["@boss", "主管 · 等 2 个回复"], ["room:r", "会议 · 配色评审"], ["solo", "职责 solo · 进行中"]]) {
    o.unit(id).querySelector(".hull").emit("pointerover");
    assert.equal(o.cap(), text);
    assert.equal(o.unit(id).getAttribute("aria-label"), text);
    o.svg().emit("pointerover");
    assert.equal(o.cap(), summary);
    o.unit(id).emit("focusin");
    assert.equal(o.cap(), text);
    o.unit(id).emit("focusout");
    assert.equal(o.cap(), summary);
  }
  o.unit("lead").emit("pointerover");
  o.draw(desks.map((d) => (d.key === "w1" ? { ...d, status: "idle" } : d)), { rooms: [{ id: "r", title: "配色评审", live: true, seats: [] }] });
  assert.equal(o.cap(), "职责 lead · 已交付", "a poll under the pointer keeps naming it, with its new state");
});

test("a click opens what it stands for: orbit's camera follows, linear scrolls there, the supervisor is the overview", () => {
  const rooms = [{ id: "r", title: "评审", live: true, seats: [] }];
  const desks = [...team("lead", "w"), desk("solo")];
  const o = hive({ orbit: true });
  const press = (id) => { o.calls.length = 0; o.unit(id).onclick(); return o.calls; };
  o.draw(desks, { rooms });
  assert.deepEqual(press("lead"), [["open", { kind: "channel", lead: "lead", key: "lead" }]]);
  assert.deepEqual(press("solo"), [["open", { kind: "channel", lead: null, key: "solo" }]]);
  assert.deepEqual(press("room:r"), [["open", { kind: "room", id: "r" }]]);
  assert.deepEqual(press("@boss"), [["open", { kind: "all" }], ["wide"]]);
  press("solo");
  o.draw(desks, { rooms });
  assert.deepEqual(o.el.hive.querySelectorAll(".cur").map((n) => n.getAttribute("data-unit")), ["solo"], "what is open is marked");
  o.calls.length = 0;
  const event = o.unit("lead").emit("keydown", { key: "Enter" });
  assert.deepEqual([event.defaultPrevented, o.calls[0][1].lead], [true, "lead"], "the keyboard opens it too");

  const line = hive();
  line.draw(desks, { rooms });
  for (const [id, target] of [["lead", "lead"], ["solo", "solo"], ["@boss", "boss"]]) {
    line.calls.length = 0;
    line.unit(id).onclick();
    assert.deepEqual(line.calls[1], ["scroll", target, "smooth"]);
  }
});

test("picking a state dims everyone else in place, on the map and on the floor, and a second press lets go", () => {
  const o = hive();
  // Failed/cancelled members count under "done", while a failed direct report still counts under "bad".
  const desks = [...team("lead", { key: "w1", status: "running" }, { key: "w2", status: "failed", end: "failed" }, { key: "w3", end: "cancelled" }), desk("solo", "running"), desk("broken", "failed")];
  // A seat in a meeting that has nothing to do is nobody's state.
  const seat = desk("seat", "idle", null, { room: "r" }), rooms = [{ id: "r", title: "评审", live: true, seats: [{ desk: "seat" }] }];
  o.draw([...desks, seat], { asks: ["solo"], rooms });
  o.button("done").onclick();
  assert.deepEqual(o.unit("room:r").querySelectorAll(".c").map((n) => [n.getAttribute("data-s"), n.classList.contains("off")]), [["idle", true], ["idle", true]], "neither the seat nor the meeting's own mark");
  o.button("done").onclick();
  o.draw(desks, { asks: ["solo"] });
  assert.deepEqual(["run", "ask", "done", "bad"].map((k) => o.button(k).textContent), ["进行中1", "待答复1", "已结束3", "未成功1"]);
  const svg = o.svg();
  // Whoever is alone in a cell, and each stretch of an edge.
  const lit = () => o.el.hive.querySelectorAll(".u").flatMap((u) => (u.classList.contains("one") ? u.querySelectorAll("polygon.c") : u.querySelectorAll(".seg"))).filter((n) => !n.classList.contains("off")).length;
  const total = lit();
  for (const [k, n] of [["run", 1], ["ask", 1], ["done", 3], ["bad", 1]]) {
    o.button(k).onclick();
    assert.equal(lit(), n, k);
    assert.equal(o.unit("lead").querySelector(".n").classList.contains("off"), k !== "run", "lead's center count belongs to run, not bad");
    assert.equal(o.el.floor.getAttribute("data-only"), k);
    assert.deepEqual(o.el.hive.querySelectorAll(".hive-only button").filter((b) => b.getAttribute("aria-pressed") === "true"), [o.button(k)]);
  }
  // When w1 (a member) fails, it joins done (not bad), so bad filter stays at 1 (the direct report).
  o.draw(desks.map((d) => (d.key === "w1" ? { ...d, status: "failed", swarm: { ...d.swarm, status: "failed" } } : d)), { asks: ["solo"] });
  assert.equal(lit(), 1, "polls keep the choice and member failure does not enter bad");
  o.button("done").onclick();
  assert.equal(lit(), 4, "all four members/lead in the team are now in done");
  o.button("done").onclick();
  assert.deepEqual([lit(), o.el.floor.getAttribute("data-only"), o.button("done").getAttribute("aria-pressed")], [total, null, "false"]);
  const same = o.svg();
  o.button("run").onclick();
  assert.equal(o.svg(), same, "nothing is drawn again for it, so it can fade");
  assert.notEqual(svg, undefined);
  o.draw(desks, { group: "elsewhere" });
  assert.equal(o.el.floor.getAttribute("data-only"), null, "another workspace starts unfiltered");
});

test("the block keeps its height whatever is in it", () => {
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const [, top, side, bottom] = /#hive \{ height: 226px; flex: 0 0 226px; box-sizing: border-box;[^}]*padding: (\d+)px (\d+)px (\d+);[^}]*overflow: hidden/.exec(css);
  const map = Number(/\.hive-map, \.hive-map svg \{[^}]*height: (\d+)px/.exec(css)[1]);
  const [, cap, above, below] = /\.hive-cap \{ height: (\d+)px; margin: (\d+)px 2px (\d+)px/.exec(css);
  assert.match(css, /\.hive-cap \{[^}]*white-space: nowrap; overflow: hidden; text-overflow: ellipsis/);
  const rows = /\.hive-only \{ display: grid; grid-template: (\d+)px (\d+)px/.exec(css).slice(1);
  assert.equal(map, 132);
  assert.ok([top, bottom, map, cap, above, below, ...rows].reduce((sum, n) => sum + Number(n), 2) <= 226, "nothing in it is cut off");
  assert.ok(Number(side) > 0);
  assert.match(css, /\.hive-map \.off \{ opacity: \.18; \}/);
});

test("ended meetings shown on the canvas take a grey hive cell without increasing running counts, while folded meetings stay out of the hive", () => {
  const o = hive();
  const s1 = desk("s1", "idle", null, { room: "ended" });
  const s2 = desk("s2", "idle", null, { room: "ended" });
  const foldSeat = desk("f1", "failed", null, { room: "folded" });
  const rooms = [
    { id: "ended", title: "配色评审", status: "idle", live: true, pending_review: 0, seats: [{ desk: "s1" }, { desk: "s2" }] },
    { id: "folded", title: "旧会议", status: "failed", live: false, pending_review: 0, seats: [{ desk: "f1" }] },
  ];
  o.draw([desk("solo", "running"), s1, s2, foldSeat], { rooms });
  assert.ok(o.unit("room:ended"), "ended meeting shown on canvas gets its own hive cell");
  assert.equal(o.unit("room:folded"), undefined, "folded meeting has no hive cell");
  assert.deepEqual(o.people("room:ended"), ["idle", "idle"], "ended meeting edge segments render grey");
  assert.equal(o.unit("room:ended").querySelector(".talk").getAttribute("data-s"), "idle", "ended meeting center icon renders grey");
  assert.equal(o.button("run").textContent, "进行中1", "ended meeting does not inflate running count");
  assert.equal(o.button("bad").textContent, "未成功0", "folded failed meeting does not inflate failed count");
  assert.equal(o.cap(), "直属 1 人 · 1 场会");
});

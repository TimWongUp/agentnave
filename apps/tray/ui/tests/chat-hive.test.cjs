"use strict";
// The hive in the project list: the workspace as a honeycomb, drawn by the real chat-swarm.js.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

const STEP = Math.sqrt(3); // from one cell to the next
function hive({ orbit = false } = {}) {
  const page = createPage({});
  const { context, add, document } = page;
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
  if (orbit) context.Orbit = { on: () => true, wide: () => calls.push(["wide"]) };
  page.load("chat-swarm.js");
  const swarm = page.run("ChatSwarm");
  const draw = (desks, { rooms = [], group = "ws", asks = [], leads } = {}) => {
    const ctx = { c: { group, messages: asks.map((desk) => ({ desk, approval: { status: "pending" } })) }, desks: new Map(desks.map((d) => [d.key, d])),
      rooms: new Map(rooms.map((r) => [r.id, r])), fullRooms: new Set(), drawn: new Set(desks.filter((d) => !d.past).map((d) => d.key)),
      channels: { leadKeys: new Set(leads || desks.filter((d) => d.swarm && !d.swarm.lead).map((d) => d.key)) } };
    for (const d of desks) if (!d.past) state.deskRecs.set(d.key, { el: Object.assign(state.deskRecs.get(d.key)?.el || add("button"), { id_: d.key }) });
    swarm.drawHive(ctx);
    return ctx;
  };
  const unit = (id) => el.hive.querySelectorAll(".u").find((n) => n.getAttribute("data-unit") === id);
  const centre = (cell) => {
    const points = cell.getAttribute("points").split(" ").map((p) => p.split(",").map(Number));
    return [0, 1].map((axis) => points.reduce((sum, p) => sum + p[axis], 0) / 6);
  };
  const cells = (id) => (id ? unit(id) : el.hive).querySelectorAll(".c").map(centre);
  return { ...page, el, state, calls, draw, unit, centre, cells, cap: () => el.hive.querySelector(".hive-cap").textContent,
    button: (k) => el.hive.querySelector(`.hive-only [data-k="${k}"]`), svg: () => el.hive.querySelector("svg") };
}
const desk = (key, status = "idle", swarm = null, extra = {}) => ({ key, role: `职责 ${key}`, status, swarm, aliases: [], room: null, ...extra });
const done = { lead: null, status: "succeeded", asking: 0 };
const team = (key, ...workers) => [desk(key, "idle", done), ...workers.map((w) => desk(w.key || w, w.status || "idle", { lead: key, status: w.end || "succeeded", asking: 0 }))];
const apart = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const names = (prefix, n) => Array.from({ length: n }, (_, i) => `${prefix}${i}`);

test("cells sit on one honeycomb: the supervisor in the middle, direct reports against them, every team a tight flower of its own", () => {
  for (const teams of [0, 1, 2, 3, 6, 14, 24]) for (const direct of [0, 1, 6, 9]) {
    const o = hive();
    const leads = names("lead", teams);
    const desks = [...leads.flatMap((key, i) => team(key, ...names(`${key}-w`, (i * 5) % 9))), ...names("solo", direct).map((key) => desk(key))];
    o.draw(desks, { rooms: [{ id: "r", title: "评审", seats: [{ desk: "x" }, { desk: "y" }] }] });
    assert.deepEqual(o.cells("@boss")[0].map(Math.round), [0, 0]);
    for (const key of names("solo", Math.min(direct, 6))) assert.ok(Math.abs(apart(o.cells(key)[0], [0, 0]) - STEP) < 0.02, "a direct report touches the supervisor");
    const flowers = o.el.hive.querySelectorAll(".u").filter((n) => n.querySelector(".hull"));
    for (const flower of flowers) {
      const [heart, ...petals] = flower.querySelectorAll(".c").map(o.centre);
      assert.ok(petals.length <= 6);
      for (const petal of petals) assert.ok(Math.abs(apart(heart, petal) - STEP) < 0.02, "petals touch the heart");
      assert.ok(apart(o.centre(flower.querySelector(".hull")), heart) < 0.02);
    }
    const all = o.cells();
    assert.equal(all.length, desks.length + 1 + 3, "everyone has a cell, and a meeting its table and seats");
    all.forEach((a, i) => all.slice(i + 1).forEach((b) => assert.ok(apart(a, b) > STEP - 0.02, `${teams} teams, ${direct} direct: two cells overlap`)));
    const [x, y, w, h] = o.svg().getAttribute("viewBox").split(" ").map(Number);
    assert.ok(Math.abs(x + w / 2) < 0.01 && Math.abs(y + h / 2) < 0.01, "centred on the supervisor");
    assert.ok(all.every(([cx, cy]) => Math.abs(cx) + 1.1 <= w / 2 && Math.abs(cy) + 1.2 <= h / 2), "and all of it in view");
    assert.ok(w >= 25.2 && h >= 15.8, "a small workspace is not blown up");
  }
  const o = hive();
  o.draw(team("lead", ...names("w", 9)));
  assert.equal(o.unit("lead").querySelectorAll(".ld").length, 1, "the lead's cell carries the team's dot");
  assert.equal(o.el.hive.querySelectorAll(".hull").length, 2, "ten people take a second flower");
});

test("a place once given is kept as teams come, grow, go and return, and when a desk's key changes", () => {
  const o = hive();
  const a = team("alpha", "a1"), b = team("beta", "b1", "b2"), solo = desk("solo");
  o.draw([...a, ...b, solo]);
  const before = Object.fromEntries(["alpha", "beta", "solo"].map((key) => [key, o.cells(key)[0]]));
  o.draw([...team("aaa", "n1", "n2", "n3"), ...a, ...b, desk("another"), solo, ...team("zeta")]);
  for (const key of Object.keys(before)) assert.deepEqual(o.cells(key)[0], before[key], key);
  o.draw([...team("alpha", "a1", "a2", "a3"), solo]);
  assert.deepEqual(o.cells("alpha")[0], before.alpha);
  o.draw([...b, ...team("gamma")], { group: "elsewhere" });
  o.draw([...b, { ...solo, key: "thread:solo", aliases: ["solo"] }]);
  assert.deepEqual(o.cells("beta")[0], before.beta, "also after a look at another workspace");
  assert.deepEqual(o.cells("thread:solo")[0], before.solo);
});

test("a question is drawn from whoever asks, through their lead, to the supervisor", () => {
  const o = hive();
  o.draw([...team("lead", { key: "w", status: "running" }), desk("solo", "running"), desk("quiet")], { asks: ["w", "solo"] });
  const lines = o.el.hive.querySelectorAll(".rise");
  assert.deepEqual(lines.map((n) => n.getAttribute("class")), ["rise b", "rise", "rise b", "rise"], "each has its own backing");
  const way = (n) => n.getAttribute("points").split(" ").map((p) => p.split(",").map(Number));
  const near = (line, stops) => { assert.equal(line.length, stops.length); line.forEach((p, i) => assert.ok(apart(p, stops[i]) < 0.02)); };
  near(way(lines[1]), [o.cells("lead")[1], o.cells("lead")[0], [0, 0]]);
  near(way(lines[3]), [o.cells("solo")[0], [0, 0]]);
  assert.deepEqual(o.unit("lead").querySelectorAll(".c").map((n) => n.getAttribute("data-s")), ["done", "ask"]);
  o.draw([...team("lead", { key: "w", status: "running" }), desk("solo", "running"), desk("quiet")]);
  assert.equal(o.el.hive.querySelectorAll(".rise").length, 0, "answered, it is gone");
});

test("hovering or focusing a part names it in the caption, and leaving brings the workspace back", () => {
  const o = hive();
  const desks = [...team("lead", { key: "w1", status: "running" }, "w2", "w3"), ...team("fin", "f1"), ...team("stop", { key: "s1", end: "failed" }).map((d, i) => (i ? d : { ...d, status: "failed" })), desk("solo", "running")];
  o.draw(desks, { rooms: [{ id: "r", title: "配色评审", seats: [] }] });
  const summary = "3 个组 8 人 · 直属 1 人 · 1 场会";
  assert.equal(o.cap(), summary);
  for (const [id, text] of [["lead", "职责 lead · 2/3 交回"], ["fin", "职责 fin · 已交付"], ["stop", "职责 stop · 未成功"], ["@boss", "主管 · 等 2 个回复"], ["room:r", "会议 · 配色评审"], ["solo", "职责 solo · 进行中"]]) {
    o.unit(id).querySelector(".c").emit("pointerover");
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
  o.draw(desks.map((d) => (d.key === "w1" ? { ...d, status: "idle" } : d)), { rooms: [{ id: "r", title: "配色评审", seats: [] }] });
  assert.equal(o.cap(), "职责 lead · 已交付", "a poll under the pointer keeps naming it, with its new state");
});

test("a click opens what it stands for: orbit's camera follows, linear scrolls there, the supervisor is the overview", () => {
  const rooms = [{ id: "r", title: "评审", seats: [] }];
  const desks = [...team("lead", "w"), ...team("past", "p").map((d) => ({ ...d, past: true })), desk("solo")];
  const o = hive({ orbit: true });
  const press = (id) => { o.calls.length = 0; o.unit(id).onclick(); return o.calls; };
  o.draw(desks, { rooms });
  assert.deepEqual(press("lead"), [["open", { kind: "channel", lead: "lead", key: "lead" }]]);
  assert.equal(o.state.optimizedOpen, undefined);
  assert.deepEqual(press("solo"), [["open", { kind: "channel", lead: null, key: "solo" }]]);
  assert.deepEqual(press("room:r"), [["open", { kind: "room", id: "r" }]]);
  assert.deepEqual(press("@boss"), [["open", { kind: "channel", lead: null }], ["wide"]]);
  press("past");
  assert.equal(o.state.optimizedOpen, true, "a finished team is unfolded first");
  o.draw(desks, { rooms });
  assert.deepEqual(o.el.hive.querySelectorAll(".cur").map((n) => n.getAttribute("data-unit")), ["past"], "and what is open is marked");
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
  const desks = [...team("lead", { key: "w1", status: "running" }, { key: "w2", status: "failed", end: "failed" }, { key: "w3", end: "cancelled" }), desk("solo", "running")];
  // The seats of a meeting that is over are nobody's state.
  const seat = desk("seat", "idle", null, { room: "r" }), rooms = [{ id: "r", title: "评审", seats: [{ desk: "seat" }] }];
  o.draw([...desks, seat], { asks: ["solo"], rooms });
  o.button("done").onclick();
  assert.deepEqual(o.unit("room:r").querySelectorAll(".c").map((n) => [n.getAttribute("data-s"), n.classList.contains("off")]), [["none", true], ["idle", true]]);
  o.button("done").onclick();
  o.draw(desks, { asks: ["solo"] });
  assert.deepEqual(["run", "ask", "done", "bad"].map((k) => o.button(k).textContent), ["进行中1", "待答复1", "已完成1", "未成功2"]);
  const svg = o.svg();
  const lit = () => o.el.hive.querySelectorAll(".c").filter((n) => !n.classList.contains("off")).length;
  const total = lit();
  for (const [k, n] of [["run", 1], ["ask", 1], ["done", 1], ["bad", 2]]) {
    o.button(k).onclick();
    assert.equal(lit(), n + 1, `${k} and the supervisor`);
    assert.equal(o.el.floor.getAttribute("data-only"), k);
    assert.deepEqual(o.el.hive.querySelectorAll(".hive-only button").filter((b) => b.getAttribute("aria-pressed") === "true"), [o.button(k)]);
  }
  o.draw(desks.map((d) => (d.key === "w1" ? { ...d, status: "failed", swarm: { ...d.swarm, status: "failed" } } : d)), { asks: ["solo"] });
  assert.equal(lit(), 4, "polls keep the choice");
  o.button("bad").onclick();
  assert.deepEqual([lit(), o.el.floor.getAttribute("data-only"), o.button("bad").getAttribute("aria-pressed")], [total, null, "false"]);
  const same = o.svg();
  o.button("run").onclick();
  assert.equal(o.svg(), same, "nothing is drawn again for it, so it can fade");
  assert.notEqual(svg, undefined);
  o.draw(desks, { group: "elsewhere" });
  assert.equal(o.el.floor.getAttribute("data-only"), null, "another workspace starts unfiltered");
});

test("the block keeps its height whatever is in it, and is drawn in hairlines", () => {
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const [, top, side, bottom] = /#hive \{ height: 226px; flex: 0 0 226px; box-sizing: border-box;[^}]*padding: (\d+)px (\d+)px (\d+);[^}]*overflow: hidden/.exec(css);
  const map = Number(/\.hive-map, \.hive-map svg \{[^}]*height: (\d+)px/.exec(css)[1]);
  const [, cap, above, below] = /\.hive-cap \{ height: (\d+)px; margin: (\d+)px 2px (\d+)px/.exec(css);
  assert.match(css, /\.hive-cap \{[^}]*white-space: nowrap; overflow: hidden; text-overflow: ellipsis/);
  const rows = /\.hive-only \{ display: grid; grid-template: (\d+)px (\d+)px/.exec(css).slice(1);
  assert.equal(map, 132);
  assert.ok([top, bottom, map, cap, above, below, ...rows].reduce((sum, n) => sum + Number(n), 2) <= 226, "nothing in it is cut off");
  assert.ok(Number(side) > 0);
  assert.match(css, /\.hive-map \.c \{[^}]*stroke-width: \.14/);
  assert.match(css, /\.hive-map \.off \{ opacity: \.18; \}/);
});

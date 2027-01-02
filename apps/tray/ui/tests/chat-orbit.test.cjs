"use strict";
// Orbit's floor plan and camera, driven through the real chat-swarm.js and chat-office.js. The page has no
// layout engine, so every block's size is given here; where it goes and what the camera does is the code's.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, readdirSync } = require("node:fs");
const vm = require("node:vm");
const { createPage } = require("./helpers/dom.cjs");

// Rings and teams get their size from the code; the rest is given. The supervisor's block is its ring and what lies under it.
const SIZE = { boss: [500, 574], room: [300, 240], stage: [1020, 1080] };
// `text`: how much of a block's height is text and grows with it. `motion`: the camera glides, and `o.arrive()` ends it;
// blocks swing, and `o.run(ms)` lets that much time pass, frame by frame.
function office({ width = SIZE.stage[0], height = SIZE.stage[1], text = 0, motion = false, theme = "clockwork" } = {}) {
  const page = createPage({});
  const { context, document } = page;
  document.documentElement.dataset.officeTheme = theme;
  const proto = Object.getPrototypeOf(document.body);
  const has = (node, name) => node.classList.contains(name);
  const placed = (node) => ["boss", "pod", "room", "desk"].find((name) => has(node, name));
  const room = { width, height };
  const cell = (name) => parseFloat(floor.style.getPropertyValue(name)) || 0;
  const sizeOf = (node) => {
    if (node.hidden) return [0, 0];
    if (has(node, "office")) return [room.width, room.height];
    if (has(node, "conv")) return [420, 1080];
    if (has(node, "room")) return [parseFloat(node.style.width) || SIZE.room[0], parseFloat(node.style.height) || SIZE.room[1]]; // in tide its content makes it as large as it is
    if (has(node, "pod")) return [parseFloat(node.style.width) || 0, parseFloat(node.style.height) || 0];
    if (has(node, "desk")) { const side = has(node, "worker") ? cell("--face") : 2 * cell("--R"); return [side, side]; }
    const [w, h] = SIZE[placed(node)] || [0, 0], fixed = has(node, "boss") ? 2 * parseFloat(node.style.getPropertyValue("--R")) || 0 : 0; // text only stands under the supervisor's ring
    return [w, Math.round(fixed + (h - fixed) * (1 + text * ((cell("--u") || 1) - 1)))];
  };
  const define = (name, get) => Object.defineProperty(proto, name, { configurable: true, get });
  define("offsetWidth", function () { return sizeOf(this)[0]; });
  define("offsetHeight", function () { return sizeOf(this)[1]; });
  define("clientWidth", function () { return sizeOf(this)[0]; });
  define("clientHeight", function () { return sizeOf(this)[1]; });
  define("offsetLeft", function () { return parseFloat(this.style.left) || 0; });
  define("offsetTop", function () { return parseFloat(this.style.top) || 0; });
  define("clientLeft", () => 0);
  define("clientTop", () => 0);
  define("offsetParent", function () { for (let n = this.parentNode; n; n = n.parentNode) if (placed(n) || has(n, "floor")) return n; return null; });
  define("isConnected", function () { return document.documentElement.contains(this); });
  define("nextSibling", function () { const all = this.parentNode?.children || []; return all[all.indexOf(this) + 1] || null; });
  Object.assign(proto, {
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
    replaceWith(node) { this.parentNode.insertBefore(node, this); this.remove(); },
  });
  const create = document.createElement;
  const styled = (node) => {
    const vars = {};
    Object.assign(node.style, { setProperty: (key, value) => { vars[key] = value; }, getPropertyValue: (key) => vars[key] || "" });
    return node;
  };
  document.createElement = (tag) => styled(create(tag));
  document.createElementNS = (_, tag) => styled(create(tag));
  document.activeElement = document.body;
  const heard = { document: {}, window: {} };
  document.addEventListener = (type, fn) => (heard.document[type] ||= []).push(fn);
  context.window.addEventListener = (type, fn) => (heard.window[type] ||= []).push(fn);

  const zone = (tag, cls, parent = document.body) => page.add(tag, { class: cls }, parent);
  const stage = zone("div", "office"), floor = zone("div", "floor", stage);
  floor.dataset.layout = "orbit";
  const direct = zone("section", "zone", floor);
  zone("div", "pod-grid", direct);
  const corner = zone("div", "corner", stage);
  const cam = zone("div", "cam", stage);
  cam.setAttribute("id", "cam");
  for (const name of ["out", "fit", "in"]) page.add("button", { "data-cam": name }, cam);
  const peek = page.add("div", { id: "peek", hidden: "" }, stage);
  page.add("div", { id: "roster" }, floor);
  const switcher = page.add("div", { id: "floor-layout" });
  for (const layout of ["orbit", "linear"]) page.add("button", { "data-layout": layout }, switcher);
  const el = { office: stage, floor, corner, boss: zone("section", "zone boss", floor), direct, desks: zone("div", "desks", floor), rooms: zone("div", "rooms", floor),
    wires: zone("div", "", floor), head: zone("header", ""), drawer: zone("aside", "conv") };
  const state = { groupsData: [], drawer: { kind: "all" }, ready: true, resumeQuiet: false, bossRec: null, deskRecs: new Map(), roomRecs: new Map(), seatRecs: new Map(), away: new Map(), closing: new Map(), known: new Set() };
  const figure = () => document.createElement("span");
  const opened = [], resized = [], watching = new Set();
  const watcher = () => class { constructor(fn) { this.fn = fn; this.on = new Set(); watching.add(this); } observe(node) { this.on.add(node); if (node === stage) resized.push(this.fn); } unobserve(node) { this.on.delete(node); } disconnect() { this.on.clear(); } };
  Object.assign(context, context.AN, {
    el, state, FIG: 100, DONE_FOR: 8000, HOLD_MS: 0, FOLD_MS: 500, LEAVE_MS: 500, UNKNOWN_MODEL_NOTE: "", deskChar: () => "codex", reduceMotion: { matches: true }, overlay: { matches: false },
    stored: () => null, store() {}, requestAnimationFrame: (fn) => fn(), cancelAnimationFrame() {},
    ART: { ...context.AN.art, character: () => "codex", figure, head: figure, roundHead: figure, lid: figure, url: (p) => p, version: () => 1 },
    Laptop: { create: () => Object.assign(document.createElement("i"), { laptop: { dress() {} } }) },
    ResizeObserver: watcher(), MutationObserver: watcher(),
    getComputedStyle: () => ({ transform: "none", getPropertyValue: () => "", columnGap: "0", gridTemplateColumns: "1fr" }),
  });
  context.setTimeout = (fn, ms) => { const id = setTimeout(fn, ms); id.unref?.(); return id; }; // the clock on the wall would keep the test going
  const glides = [], runs = [], queue = [], rests = [];
  let clock = 1000;
  if (motion) {
    context.requestAnimationFrame = (fn) => queue.push(fn);
    context.reduceMotion.matches = false;
    context.AN.isHidden = () => false;
    context.Element = { prototype: { animate() {} } };
    proto.animate = function (frames, timing) { const run = { node: this, frames, timing, currentTime: 0, playState: "running", finished: Promise.resolve(), play() { run.playState = "running"; }, pause() { run.playState = "paused"; }, cancel() {} }; runs.push(run); return run; };
    proto.cloneNode = function (deep) {
      const copy = document.createElement(this.tagName || "div");
      if (this.className) copy.className = this.className;
      for (const prop of ["left", "top"]) if (this.style?.[prop]) copy.style[prop] = this.style[prop];
      for (const name of ["--tilt", "--sy", "--near"]) { const value = this.style?.getPropertyValue(name); if (value) copy.style.setProperty(name, value); }
      if (deep) copy.append(...this.children.map((child) => child.cloneNode(true)));
      return copy;
    };
    context.setTimeout = (fn, ms) => (ms > 600 && ms < 900 ? glides.push(fn) : ms === 140 ? -rests.push(fn) : 0);
    context.clearTimeout = (id) => { if (id > 0) glides[id - 1] = null; if (id < 0) rests[-id - 1] = null; };
  }
  const resize = (width, height) => { Object.assign(room, { width, height }); for (const fn of resized) fn(); };
  const rest = () => { for (const fn of rests.splice(0)) fn?.(); };
  const arrive = () => { for (const fn of glides.splice(0)) fn?.(); };
  // Lets time pass and says how many frames were asked for in it.
  const run = (ms, step = 1000 / 60) => { let count = 0; for (const end = clock + ms; clock < end; clock += step) for (const fn of queue.splice(0)) { count++; fn(clock); } return count; };
  const draw = (chat = state.chat, newGroup = false) => {
    state.chat = chat;
    const listed = [...chat.desks, ...(chat.optimized?.desks || [])];
    const isFull = typeof context.fullRoom === "function" ? context.fullRoom : (r) => (typeof r.shown === "boolean" ? r.shown : context.AN.urgent(r.status));
    const isLive = typeof context.liveRoom === "function" ? context.liveRoom : (r) => context.AN.urgent(r.status);
    const ctx = state.ctx = { c: chat, desks: new Map(listed.map((d) => [d.key, d])), drawn: new Set(chat.desks.map((d) => d.key)),
      rooms: new Map(chat.rooms.map((r) => [r.id, r])), fullRooms: new Set(chat.rooms.filter(isFull).map((r) => r.id)), liveRooms: new Set(chat.rooms.filter(isLive).map((r) => r.id)), aliases: new Map() };
    context.renderOffice(chat, ctx, { running: chat.desks.filter((d) => d.status === "running").length, review: 0 }, newGroup);
  };
  context.renderAll = draw;
  // chat.js resolves a member to its team's conversation, draws, and then lets the camera follow.
  context.openScope = (scope, opener) => {
    const lead = state.ctx.desks.get(scope.key)?.swarm?.lead ?? (scope.lead || (state.ctx.desks.get(scope.key)?.swarm ? scope.key : null));
    state.drawer = scope.kind === "desk" ? { kind: "channel", lead, key: scope.key } : scope;
    opened.push(state.drawer);
    draw();
    page.run("Orbit").follow(state.drawer, opener);
  };
  page.load("office-gears.js");
  page.load("office-look.js");
  page.load("chat-swarm.js");
  page.load("chat-office.js");
  page.load("chat-linear.js");
  const orbit = page.run("Orbit");
  const fire = (node, type, props = {}) => {
    const event = { type, target: node, button: 0, pointerId: 1, detail: 1, clientX: 0, clientY: 0, stopped: false, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...props };
    if (type === "click") for (const fn of [...(heard.window.click || []), ...(heard.document.click || [])]) if (!event.stopped) fn(event);
    for (let n = node; n && !event.stopped; n = n.parentNode) for (const fn of n.listeners[type] || []) fn(event);
    if (type !== "click") for (const fn of heard.window[type] || []) fn(event);
    return event;
  };
  const take = (node, dx, dy) => {
    fire(node, "pointerdown", { clientX: 500, clientY: 500 });
    fire(node, "pointermove", { clientX: 500 + dx, clientY: 500 + dy });
  };
  const drag = (node, dx, dy) => {
    take(node, dx, dy);
    fire(node, "pointerup", { clientX: 500 + dx, clientY: 500 + dy });
    fire(node, "click");
  };
  const escape = (target = document.body) => heard.document.keydown.forEach((fn) => fn({ key: "Escape", target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } }));
  const node = (key) => state.deskRecs.get(key)?.el;
  // Where a block is on the stage, as the camera shows it.
  const seen = (block) => {
    const c = orbit.camera(), [w, h] = sizeOf(block);
    return { x: block.offsetLeft * c.k + c.x, y: block.offsetTop * c.k + c.y, w: w * c.k, h: h * c.k };
  };
  // Another look, chosen in the settings.
  const look = (name) => { document.documentElement.dataset.officeTheme = name; fire(null, "agentnave:preferences"); };
  return { watching, page, context, el, state, orbit, look, arrive, resize, rest, run, queue, runs, draw, fire, heard, take, drag, escape, node, seen, opened, room, peek, overlay: context.overlay,
    pod: (key) => node(key).closest(".pod"), button: (name) => fire(cam.querySelector(`[data-cam="${name}"]`), "click") };
}
const at = "2026-12-24T00:00:00Z";
const desk = (key, swarm = null, extra = {}) => ({
  key, kind: "task", provider: "codex", model: "m", role: `职责 ${key}`, status: "idle", swarm, aliases: [], room: null,
  identity: { handle: `@${key}`, handle_short: `@${key}`, cli: "Codex" }, activities: [], first_seen: at, last_active: at, ...extra,
});
const team = (lead, ...workers) => [desk(lead, { lead: null, status: "succeeded", asking: 0 }),
  ...workers.map((key) => desk(key, { lead, status: "succeeded", asking: 0 }))];
const chat = (...desks) => ({ group: "ws", host: "pi", label: "Pi", desks: desks.flat(), rooms: [], messages: [], optimized: { count: 0, desks: [] } });
const near = (a, b, message, by = 1) => assert.ok(Math.abs(a - b) <= by, `${message}: ${a} is not ${b}`);

// ---- what stands on the floor, as polygons
const disc = (r, x, y) => Array.from({ length: 28 }, (_, i) => { const turn = (i * Math.PI) / 14; return [x + r * Math.cos(turn), y + r * Math.sin(turn)]; });
const quad = (x, y, w, h) => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
// How deep one convex shape is in the other or, if they are apart, at least how far.
const apart = (a, b) => Math.max(...[[a, b], [b, a]].flatMap(([p, q]) => p.map((v, i) => {
  const w = p[(i + 1) % p.length], long = Math.hypot(w[0] - v[0], w[1] - v[1]);
  return Math.min(...q.map((z) => ((z[0] - v[0]) * (w[1] - v[1]) + (z[1] - v[1]) * (v[0] - w[0])) / long));
})));
// How far exactly: between two corners the above says too little.
const between = (a, b) => Math.min(...[[a, b], [b, a]].flatMap(([p, q]) => p.flatMap(([x, y]) => q.map(([X, Y], i) => {
  const [U, V] = q[(i + 1) % q.length], dx = U - X, dy = V - Y, t = Math.min(1, Math.max(0, ((x - X) * dx + (y - Y) * dy) / (dx * dx + dy * dy)));
  return Math.hypot(X + t * dx - x, Y + t * dy - y);
}))));
const middle = (shape) => { const n = shape.length; let x = 0, y = 0; for (const p of shape) { x += p[0]; y += p[1]; } x /= n; y /= n; return [x, y, Math.max(...shape.map((p) => Math.hypot(p[0] - x, p[1] - y)))]; };
// Two lists of shapes, each with room between it and every one of the other.
const clear = (list, others, room) => list.every(({ shape: a, at: [x, y, r] }) => others.every(({ shape: b, at: [X, Y, R] }) => Math.hypot(x - X, y - Y) - r - R > room || apart(a, b) > room || (apart(a, b) > 0 && between(a, b) > room)));
const sized = (shapes) => shapes.map((shape) => ({ shape, at: middle(shape) }));
const RING = { boss: 232, case: 44, lead: 144 };
// Everyone who stands around the supervisor in the clock's order: their own middle, how far from it their line ends, and
// their shapes, the first of them the one the line comes to.
function standing(o) {
  const px = (node, name) => parseFloat(node.style[name]), { ctx } = o.state, G = o.page.run("OfficeGears"), gears = G;
  // Everyone is a wheel, in either theme; a small one stands in the mesh of the large one, or a tooth's height back from it.
  const wheels = (Z, at, small) => { const { tip } = G.wheel(G.TEETH.member); return [disc(G.wheel(Z).tip, ...at), ...small.flatMap((n) => { const x = px(n, "left") + G.FACE / 2, y = px(n, "top") + G.FACE / 2, base = n.closest(".pod, .room"), [X, Y] = [px(base, "left") + x, px(base, "top") + y], far = Math.hypot(X - at[0], Y - at[1]); near(far, G.apart(Z), "in the mesh", 0.2); return [disc(tip, X, Y), disc(tip, at[0] + ((X - at[0]) * (far + G.OUT)) / far, at[1] + ((Y - at[1]) * (far + G.OUT)) / far)]; })]; };
  return Array.from(o.page.run("ChatSwarm").clock(ctx)).filter((id) => id.startsWith("room:") || ctx.drawn.has(id)).map((id) => {
    if (id.startsWith("room:")) {
      const node = o.state.roomRecs.get(id.slice(5)).el, x = px(node, "left"), y = px(node, "top"), [w, h] = [node.offsetWidth, node.offsetHeight], middle = [x + w / 2, y + h / 2];
      // The line comes to the small wheel right under the table, and everyone sits along the curve: a box for each figure with
      // its word, leaning as the table does there, the title, and the table with its edge, all as far as they swing.
      const { plan } = node.querySelector(".table").bench, X = x + parseFloat(node.style.getPropertyValue("--lx")), Y = y + parseFloat(node.style.getPropertyValue("--ly")), on = (r, a) => [X + r * Math.sin(a), Y + r * Math.cos(a)];
      const at = plan.pin.map((v, i) => v + [X, Y][i]), { title, R } = plan, { tip } = gears.wheel(plan.Z), far = plan.half + gears.SWING;
      const swung = [-gears.SWING, 0, gears.SWING], seats = plan.seats.flatMap(({ a }) => swung.map((by) => [[R, -0.41], [R, 0.41], [R - plan.cut.say + 4, 0.41], [R - plan.cut.say + 4, -0.41]].map(([r, side]) => { const [u, v] = on(r, a + by); return [u + side * plan.cut.size * Math.cos(a + by), v - side * plan.cut.size * Math.sin(a + by)]; })));
      const table = Array.from({ length: 8 }, (_, i) => [[R, i], [tip, i], [tip, i + 1], [R, i + 1]].map(([r, k]) => on(r, far * (k / 4 - 1))));
      return { id, node, at, middle, faces: [], shapes: [disc(gears.wheel(plan.z).tip, ...at), ...table, ...seats, quad(X - title.w / 2, Y + title.y - title.h, title.w, title.h)] };
    }
    const desk = o.node(id), pod = desk.closest(".pod"), node = pod || desk;
    const at = pod ? ["--lx", "--ly"].map((name, i) => px(pod, i ? "top" : "left") + parseFloat(pod.style.getPropertyValue(name))) : [px(desk, "left") + RING.lead, px(desk, "top") + RING.lead];
    const half = G.FACE / 2, faces = pod ? pod.querySelectorAll(".worker").map((n) => [px(pod, "left") + px(n, "left") + half, px(pod, "top") + px(n, "top") + half]) : [];
    return { id, node, at, edge: G.wheel(G.TEETH.lead).tip, faces, shapes: wheels(G.TEETH.lead, at, pod ? pod.querySelectorAll(".worker") : []) };
  });
}
const supervisor = (o) => [disc(RING.boss + RING.case, 0, 0), quad(-250, RING.boss, 500, 110)];
// Desks clockwise in their reserved places, tables above. Check every outline and straight line independently.
function checkFloor(o, what) {
  const all = standing(o).map((one) => ({ ...one, sized: sized(one.shapes) })), boss = sized(supervisor(o)), turn = ([x, y]) => { const a = Math.atan2(x, -y); return a < -1e-6 ? a + 2 * Math.PI : a; };
  all.forEach((one, i) => {
    assert.ok(clear(one.sized, boss, 30), `${what}: ${one.id} keeps clear of the supervisor`);
    for (const other of all.slice(i + 1)) assert.ok(clear(one.sized, other.sized, 18), `${what}: ${one.id} and ${other.id}`);
    // Seven wheels need a little more than half of the way round a lead: the two at the ends stand up to 10 degrees past its middle.
    for (const face of one.faces) assert.ok(Math.hypot(...face) > Math.hypot(...one.at) - 36, `${what}: the lead of ${one.id} is nearer to the supervisor than any member`);
  });
  const { desks, rooms } = o.state.ctx.positions;
  const spot = (key) => all.find((one) => one.id === key).at;
  const angles = desks.filter(Boolean).map((id) => turn(spot(id)));
  angles.forEach((angle, i) => { if (i) assert.ok(angle > angles[i - 1], `${what}: desks clockwise`); });
  if (!rooms.length && desks[0]) near(angles[0], 0, what, 0.01);
  rooms.forEach((id, i) => {
    const [x, y] = spot(id);
    assert.ok(y < 0 && (!i || x > spot(rooms[i - 1])[0]), what);
    near(x, -spot(rooms.at(-1 - i))[0], what, 1);
  });
  const routes = o.page.run("routes"), drawn = o.el.wires.querySelectorAll(".strand").map(lineEnds);
  for (const one of all) {
    // It is drawn from behind the supervisor's dial to the middle of the wheel; what is seen of it lies between the two rims.
    assert.equal(routes.get(one.node), o.el.boss, `${what}: ${one.id} answers to the supervisor`);
    assert.ok(drawn.some(({ from, to }) => off(to, one.at) < 0.6 && Math.abs(from[0] * one.at[1] - from[1] * one.at[0]) / Math.hypot(...one.at) < 1 && Math.hypot(...from) <= RING.boss), `${what}: a line runs straight from the supervisor to the middle of ${one.id}`);
    const long = Math.hypot(...one.at), rim = one.shapes[0].reduce((sum, p) => sum + off(p, one.at) / one.shapes[0].length, 0), [x1, y1, x2, y2] = [RING.boss + RING.case, long - rim].flatMap((r) => one.at.map((v) => (v * r) / long));
    assert.ok(long - rim - RING.boss - RING.case > 20, `${what}: and there is some of it to see`);
    const dot = (x, y) => quad(x - 1, y - 1, 2, 2);
    const line = sized(Array.from({ length: 41 }, (_, i) => dot(x1 + ((x2 - x1) * i) / 40, y1 + ((y2 - y1) * i) / 40)));
    // The line reaches the pinion from below or from the side, clear of the table and its occupants.
    for (const other of all) assert.ok(clear(line, other !== one ? other.sized : one.sized.slice(1), 0), `${what}: the line to ${one.id} runs through ${other.id}`);
  }
  assert.equal(o.el.wires.querySelectorAll(".strand").length, all.length, `${what}: one line to each`);
  return all;
}
// Every line and dot to the supervisor, as drawn.
const lineUp = (o) => o.el.wires.children.map((n) => [n.className, n.style.width, n.style.transform].join());
const dice = (seed) => (low, high) => { seed = (seed * 16807) % 2147483647; return low + (seed % (high - low + 1)); };
const when = (minute) => new Date(Date.parse(at) + minute * 60e3).toISOString();
// `minute`: when someone was last given work.
const later = (minute, desks) => desks.map((d) => ({ ...d, last_prompted: when(minute) }));
const crew = (lead, n) => team(lead, ...Array.from({ length: n }, (_, i) => `${lead}-${i}`));

const talk = (id, n, extra = {}) => ({ id, title: "评审", status: "running", seats: Array.from({ length: n }, (_, i) => ({ seat: `s${i}`, desk: `${id}-${i}` })), round: null, ...extra });

test("meetings hold the north side and a fresh dispatch leaves occupied places alone", () => {
  const o = office(), a = later(4, crew("a", 4)), b = later(3, [desk("b")]), c = later(2, [desk("c")]);
  const ended = talk("done", 3, { shown: true, status: "idle" });
  const draw = (people, rooms) => {
    o.draw({ ...chat(...people), rooms });
    return Object.fromEntries(standing(o).map(({ id, at }) => [id, at]));
  };
  const first = draw([a, b, c], [ended]);
  assert.equal(first["room:done"][0], 0);
  assert.ok(first["room:done"][1] < 0);
  const again = later(20, c);
  assert.deepEqual(draw([again, a, b], [ended]), first);
  const vacant = draw([again, a], [ended]);
  assert.deepEqual([vacant.a, vacant.c], [first.a, first.c]);
  const next = draw([again, a, later(30, [desk("d")])], [ended]);
  assert.deepEqual([next.a, next.d, next.c], [first.a, first.b, first.c]);
  const active = talk("live", 3, { shown: true }), other = { ...ended, id: "other" };
  const three = draw([a, b, c], [ended, active, other]);
  assert.equal(three["room:live"][0], 0);
  checkFloor(o, "three meetings and a team");
  assert.ok(three["room:live"][1] < three["room:done"][1]);
  assert.ok(three["room:done"][0] && three["room:done"][0] === -three["room:other"][0]);
  assert.deepEqual(draw([a, b, c], [ended, { ...active, status: "idle" }, other]), three);
  const two = draw([a, b, c], [ended, active]);
  assert.ok(two["room:done"][0] && two["room:done"][0] === -two["room:live"][0]);
  checkFloor(o, "two meetings and a team");
});

test("no one covers another and no line runs through anyone, however many teams, meetings and desks there are", () => {
  const random = dice(7);
  for (const theme of ["clockwork", "tide", "fan"]) for (const [width, height] of [[1020, 1080], [1460, 1080], [640, 780], [2240, 960]]) for (const teams of [0, 1, 2, 3, 5, 8]) for (const direct of [0, 1, 4, 9]) {
    if (teams + direct > 12 && width !== 1020) continue; // so many take a while to place; once is enough
    const o = office({ width, height, theme });
    const desks = [...Array.from({ length: teams }, (_, i) => later(random(0, 90), crew(`team${i}`, random(0, 9)))), ...Array.from({ length: direct }, (_, i) => later(random(0, 90), [desk(`solo${i}`)]))];
    o.draw({ ...chat(...desks), rooms: direct === 4 ? [talk("r", teams + 1)] : [] }, true);
    assert.equal(checkFloor(o, `${theme}: ${teams} teams, ${direct} desks at ${width}x${height}`).length, teams + direct + Number(direct === 4));
  }
});

test("the same holds as teams and desks come and go, whether or not the reader is looking at something", () => {
  for (let run = 1; run <= 16; run++) {
    const random = dice(run * 7919), theme = run > 12 ? "fan" : run % 3 ? "clockwork" : "tide", o = office({ theme, width: random(640, 2000), height: random(640, 1100) });
    let teams = [], direct = [], next = 0;
    for (let step = 0; step < 12; step++) {
      const what = random(0, 6);
      if (what <= 2 && teams.length < 6) teams = [...teams, later(step, crew(`team${next++}`, random(0, 7)))];
      else if (what === 3) teams = teams.slice(1);
      else if (what === 4 && teams.length) teams = teams.map((one, i) => (i ? one : later(step, one))); // given work again
      else direct = Array.from({ length: random(0, 6) }, (_, i) => later(random(0, step), [desk(`solo${i}`)])).flat();
      const rooms = Array.from({ length: step % 4 }, (_, i) => talk(`r${i}`, 1 + ((step + 3 * i) % 8)));
      o.draw({ ...chat(...teams, direct), rooms }, !step);
      checkFloor(o, `run ${run}, step ${step}`);
      const someone = [...teams, direct].flat()[0];
      if (random(0, 1) && someone) o.fire(o.node(someone.key), "click"); else o.escape();
    }
  }
});

test("the office opens on the whole floor, centred, and shows it larger when the stage grows", () => {
  const o = office();
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), true);
  const c = o.orbit.camera();
  assert.equal(c.view, "all");
  const blocks = [o.el.boss, o.pod("ui"), o.pod("win"), o.node("solo")].map(o.seen);
  const left = Math.min(...blocks.map((r) => r.x)), right = Math.max(...blocks.map((r) => r.x + r.w));
  assert.ok(left >= 21 && right <= 1020 - 21 && blocks.every((r) => r.y >= 11 && r.y + r.h <= 1080 - 53), "all of it, clear of the edges and the camera's buttons");
  assert.ok(Math.min(left - 22, 1020 - 22 - right) >= -1, "the supervisor in the middle as far as uneven sides leave room");
  o.room.width = 1460;
  o.draw();
  assert.ok(o.orbit.camera().k >= c.k);
  assert.equal(o.el.wires.children.length, 3, "one line to each team and direct report");
});

test("without meetings the first dispatch order sets the hours, then assignments keep their places", () => {
  const order = (o) => standing(o).sort((a, b) => {
    const angle = ([x, y]) => (Math.atan2(x, -y) + 2 * Math.PI) % (2 * Math.PI);
    return angle(a.at) - angle(b.at);
  }).map((one) => one.id);
  // Twelve; twelve and six; twelve, four and eight; twelve, three, six and nine; ...
  for (const n of [1, 2, 3, 4, 5, 6, 8]) {
    const o = office(), names = Array.from({ length: n }, (_, i) => `m${i}`);
    // Handed out in any order, and teams between direct reports.
    o.draw(chat(...names.map((key, i) => later(100 - i, i % 2 ? [desk(key)] : crew(key, 3))).reverse()), true);
    const all = checkFloor(o, `${n} around`);
    assert.deepEqual(Array.from(all, (one) => one.id), names);
    all.forEach(({ at: [x, y] }, i) => {
      const dx = x, dy = y, turn = (i / n) * 2 * Math.PI;
      for (const [value, want] of [[dx, Math.sin(turn)], [dy, -Math.cos(turn)]]) assert.ok(Math.abs(want) < 1e-9 ? Math.abs(value) < 1 : Math.sign(value) === Math.sign(want), `${n}: number ${i + 1} is at its hour, ${dx} ${dy}`);
      // Its mirror image across the noon line stands as far away.
      if (i) { const [mx, my] = all[n - i].at; if ((n - i) % 2 === i % 2) assert.ok(Math.abs(mx + x) < 1.1 && Math.abs(my - y) < 1.1, `${n}: ${i} and ${n - i} mirror each other`); }
      // The members' faces fan out evenly to both sides of the way from the supervisor through the lead.
      if (all[i].faces.length) {
        const way = Math.atan2(dy, dx), turns = all[i].faces.map(([fx, fy]) => { const a = Math.atan2(fy - y, fx - x) - way; return Math.atan2(Math.sin(a), Math.cos(a)); });
        assert.ok(turns.every((a) => Math.abs(a) < Math.PI / 2), `${n}: the members of number ${i + 1} are on its far side`);
        near(turns.reduce((a, b) => a + b, 0), 0, `${n}: even to both sides`, 0.03);
      }
    });
  }
  const o = office(), desks = () => [later(30, crew("a", 2)), later(20, [desk("b")]), later(10, crew("c", 1))];
  o.draw(chat(...desks()), true);
  assert.deepEqual(order(o), ["a", "b", "c"]);
  o.draw(chat(...desks(), later(40, [desk("d")])));
  assert.deepEqual(order(o), ["a", "b", "c", "d"], "a newcomer takes the next place");
  const again = desks();
  again[2][1].last_prompted = when(50); // one member of c's team
  o.draw(chat(...again, later(40, [desk("d")])));
  assert.deepEqual(order(o), ["a", "b", "c", "d"], "work for a member leaves the team in place");
  assert.deepEqual(Array.from(o.page.run("ChatSwarm").clock(o.state.ctx)), ["c", "d", "a", "b"], "reading order remains recent first");
  checkFloor(o, "after new work");
  // Words that keep streaming in are not new work: nobody changes places for them.
  const busy = again.map((list) => list.map((one, i) => ({ ...one, last_active: when(60 + i + list.length) })));
  o.draw(chat(...busy, later(40, [desk("d")])));
  assert.deepEqual(order(o), ["a", "b", "c", "d"]);
});

test("a few empty places wait for whoever comes next, but once most have gone those who are left close up", () => {
  const crews = (keys) => chat(...keys.map((key) => later(100 - Number(key.slice(1)), crew(key, 2))));
  const names = (n) => Array.from({ length: n }, (_, i) => `m${i}`), places = (o) => Array.from(o.state.ctx.positions.desks);
  const o = office();
  o.draw(crews(names(12)), true);
  const before = new Map(standing(o).map(({ id, at }) => [id, at]));
  // Four of twelve go: everyone else stays where they are, and the next one takes the first empty place.
  const left = names(12).filter((_, i) => i % 3 !== 1);
  o.draw(crews(left), true);
  assert.deepEqual(places(o), names(12).map((key) => (left.includes(key) ? key : null)));
  for (const { id, at } of standing(o)) assert.deepEqual(at, before.get(id), `${id} stays`);
  o.draw(crews([...left, "m12"]), true);
  assert.equal(places(o)[1], "m12");
  // Down to three no place is empty, and they are as large as if there had never been more, but for the 8% an oval once chosen is kept for.
  for (const [n, meetings] of [[3, 0], [1, 0], [6, 0], [4, 1]]) {
    const some = names(12).filter((_, i) => i % Math.floor(12 / n) === 0).slice(0, n), room = { rooms: meetings ? [talk("r", 3)] : [] };
    const [was, fresh] = [office(), office()];
    was.draw({ ...crews(names(12)), ...room }, true);
    was.draw({ ...crews(some), ...room }, true);
    fresh.draw({ ...crews(some), ...room }, true);
    assert.deepEqual(places(was), some, `${n} left of twelve`);
    assert.ok(1.08 * was.orbit.camera().k >= fresh.orbit.camera().k, `${n} left of twelve: ${was.orbit.camera().k} for ${fresh.orbit.camera().k}`);
    checkFloor(was, `${n} left of twelve`);
  }
});

test("a team is one figure of circles: the members stand around the lead's far side at even steps, seven at most", () => {
  const { page } = office(), G = page.run("OfficeGears"), small = G.wheel(G.TEETH.member).tip;
  for (const [n, more] of [[0], [1], [2], [3], [4], [5], [6], [7], [7, true], [0, true]]) {
    const { Z, cells, parts, half, edge, more: rest } = G.team(n, more), what = `${n} members${more ? " and more" : ""}`, far = G.apart(Z);
    assert.equal(cells.length, n, what);
    assert.equal(edge, G.wheel(Z).tip);
    assert.equal(Boolean(rest), Boolean(more), `${what}: the others are counted behind the last, if there are any`);
    cells.forEach((a, i) => { if (i > 1) assert.ok(Math.abs(a - 2 * cells[i - 1] + cells[i - 2]) < 1e-9, `${what}: even steps`); });
    if (n) assert.ok(Math.abs(cells[0] + cells.at(-1)) < 1e-9 && (!rest || rest[0] > cells.at(-1)), `${what}: as far to either side`);
    // Nobody, the number included, stands on the line to the lead, which comes from the other side.
    for (const [a, r, size] of [...cells.flatMap((a) => [[a, far, small], [a, far + G.OUT, small]]), ...(rest ? [[...rest, 30]] : [])]) assert.ok(Math.cos(a) > 0 || Math.abs(r * Math.sin(a)) - size > 10, `${what}: all of it clear of the line to the lead`);
    // The round parts neighbours keep clear of cover all of it.
    for (const a of cells) assert.ok(parts.some(([x, y, , , by]) => Math.hypot(far * Math.cos(a) - x, far * Math.sin(a) - y) + small <= by + 0.01), what);
  }
  // A name read out along them goes from left to right, or from the top down.
  const o = office();
  o.draw(chat(...[0, 1, 2, 3].map((i) => later(9 - i, crew(`t${i}`, 4)))), true);
  const all = standing(o);
  for (const [i, axis] of [[0, 0], [1, 1], [2, 0], [3, 1]]) all[i].faces.slice(1).forEach((face, j) => assert.ok(face[axis] > all[i].faces[j][axis], `number ${i + 1}`));
});

test("the supervisor is by far the largest, and a figure and its desk fill every ring", () => {
  const { page } = office();
  const [ring, inPlate, foot, hair, texts] = ["RING", "inPlate", "DESK_FOOT", "HAIR", "PLATES"].map((name) => page.run(name));
  assert.deepEqual({ ...ring }, RING);
  assert.ok(ring.boss / ring.lead >= 1.6, `${ring.boss / ring.lead} times as wide as a lead's ring`);
  for (const [u, least] of [[1.3, 0.56], [1.6, 0.56], [2.2, 0.55]]) {
    const lead = inPlate(ring.lead, u, texts.lead), boss = inPlate(ring.boss, u, texts.boss);
    assert.ok(boss.scene / lead.scene >= 1.5, `${u}: and its figure ${(boss.scene / lead.scene).toFixed(2)} times as large`);
    // Boss desk width (0.9424 * scene) must be >= 78% of inner ring diameter (457px) and larger than 7aad5f56 (399.04px).
    const innerD = 2 * (ring.boss - 3.5);
    assert.ok((boss.scene * 0.9424) / innerD >= 0.78, `${u}: boss desk ratio ${((boss.scene * 0.9424) / innerD * 100).toFixed(1)}% < 78%`);
    assert.ok(boss.scene > 399.04, `${u}: boss scene ${boss.scene.toFixed(1)} must exceed 7aad5f56 (399.04)`);
    for (const [R, { scene, top, name }, cfg] of [[ring.lead, lead, texts.lead], [ring.boss, boss, texts.boss]]) {
      const high = scene * (foot - hair), what = `${u}, ring of ${R}`;
      if (R === ring.lead) assert.ok(high / (2 * R) >= least, `${what}: ${(high / 2 / R).toFixed(3)} of the height`);
      // The desk's feet, the hair (below the top arc), and the bottom text all keep inside the ring.
      assert.ok(R - Math.hypot(scene * 0.47, top + foot * scene - R) >= 5, `${what}: ${(R - Math.hypot(scene * 0.47, top + foot * scene - R)).toFixed(1)}px beside the feet`);
      const arcFloor = Math.max(0.082 * 2 * R, cfg.arcTop + 12 * u + cfg.arcGap);
      assert.ok(top + hair * scene >= arcFloor - 0.01 && name + cfg.lines * u <= 2 * R - 10, `${what}: ${top + hair * scene} ${name + cfg.lines * u}`);
      if (R === ring.lead && u < 2) assert.ok(Math.hypot(0.62 * R, name + 17.5 * u - R) <= 0.957 * R, `${what}: the ends of the name`);
    }
  }
});

test("the overview's text keeps a readable size on the stage, however many teams there are, and nothing the camera does changes it", () => {
  for (const [width, height] of [[1020, 1080], [760, 760], [1400, 900]]) for (const teams of [1, 3, 5, 8]) {
    const o = office({ width, height, text: 0.3 });
    const all = Array.from({ length: teams }, (_, i) => team(`lead${i}`, `w${i}`));
    o.draw(chat(...all, desk("solo")), true);
    const size = () => parseFloat(o.el.floor.style.getPropertyValue("--u"));
    const c = o.orbit.camera(), text = size(), compact = o.el.floor.hasAttribute("data-compact-text");
    assert.ok(text >= 1 && text <= 3.5);
    // Names stay >= 13px and status >= 12px; model & effort stay >= 12px or hide cleanly via data-compact-text.
    assert.ok(13 * text * c.k >= 13 || text === 3.5, `${teams} teams at ${width}x${height}: name ${(13 * text * c.k).toFixed(1)}px`);
    assert.ok(compact || 12 * text * c.k >= 12, `${teams} teams at ${width}x${height}: model ${(12 * text * c.k).toFixed(1)}px`);
    if (teams <= 3) assert.ok(12 * text * c.k >= 12, `a few teams read well: ${(12 * text * c.k).toFixed(1)}px`);
    for (let i = 0; i < 3; i++) o.draw();
    assert.deepEqual([o.orbit.camera(), size()], [c, text]);
    o.fire(o.node("lead0"), "click");
    o.draw();
    o.button("in");
    // A window that shrinks meanwhile does not reset the text under the reader's eyes either.
    Object.assign(o.room, { width: 420, height: 420 });
    o.draw();
    assert.equal(size(), text);
    Object.assign(o.room, { width, height });
    o.escape();
    assert.deepEqual([o.orbit.camera(), size()], [c, text]);
  }
});

test("only the team the camera is on shows its members by name; going back leaves their faces", () => {
  const o = office();
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), true);
  const open = () => o.el.floor.querySelectorAll("[data-detail]");
  assert.equal(open().length, 0, "the overview opens with everyone closed");
  for (const back of [() => o.escape(), () => o.button("fit"), () => o.fire(o.el.office, "click")]) {
    o.fire(o.pod("ui").querySelector(".pod-name"), "click");
    assert.deepEqual(open(), [o.pod("ui")]);
    o.draw();
    assert.deepEqual(open(), [o.pod("ui")], "a poll keeps it open");
    o.drag(o.el.office, 80, 20);
    o.button("in");
    assert.deepEqual(open(), [o.pod("ui")], "so does looking around");
    o.fire(o.node("c"), "click");
    assert.deepEqual(open(), [o.pod("win")], "a face goes to its team, and the last one closes");
    back();
    assert.equal(open().length, 0);
  }
  o.button("in");
  assert.equal(open().length, 0, "the zoom buttons alone open nobody");
  o.draw({ ...chat(team("ui", "a")), group: "other" }, true);
  assert.equal(open().length, 0);

  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  assert.ok(css.includes(".stage .pod:not([data-detail]) .worker .label { visibility: hidden; }"));
});

test("colour is state and form is identity, on both levels, and nothing carries a tick", () => {
  const o = office({ theme: "tide" }); // clockwork's wheels: office-gears.test.cjs
  const as = (key, status, end = status, asking = 0) => ({ ...desk(key, { lead: "ui", status: end, asking }), status });
  const people = [["run", "running"], ["ask", "running", "running", 1], ["bad", "failed"], ["done", "idle", "succeeded"], ["off", "idle", "cancelled"]];
  o.draw(chat(team("ui"), people.map((one) => as(...one)), people.map(([key, status]) => ({ ...desk(`solo-${key}`), status: key === "ask" ? "review" : key === "off" ? "unknown" : status }))), true);
  const own = (key, name) => o.node(key).children.filter((n) => (n.className || n.getAttribute("class")) === name);
  for (const [key] of people) {
    const memberTone = key === "bad" || key === "off" ? "done" : key;
    assert.deepEqual([o.node(key).dataset.tone, o.node(`solo-${key}`).dataset.tone], [memberTone, key]);
    // Both have a shore, all of it from the first moment on; a direct report's lies around the whole figure, a member's around the face.
    // Only those who are folded into the number have none.
    const shown = o.node(key).isConnected;
    assert.equal(shown, memberTone === key, key);
    assert.deepEqual([own(`solo-${key}`, "frame").length, own(`solo-${key}`, "gear").length, own(key, "frame").length, own(key, "gear gear-outline").length], [1, 1, 0, shown ? 1 : 0]);
    const drawn = (id) => { const { b } = o.node(id).gear; return ["circle", "path"].map((tag) => b.querySelectorAll(tag).map((n) => n.getAttribute("class"))); };
    const SHORE = (small) => [["edge", "pool", "brim"], ["sand", "grains", "reef", `sw-moat${small}`, "swell s0", "swell s1", "sw-froth", "sky"]];
    assert.deepEqual(drawn(`solo-${key}`), SHORE(""));
    if (shown) assert.deepEqual(drawn(key), SHORE(" small"));
    // There is water round whoever is at work, and round whoever asks as well, but there it lies still.
    const water = (id) => ["data-water", "data-lull"].map((name) => o.node(id).gear.el.hasAttribute(name)), has = { run: [true, false], ask: [true, true] };
    assert.deepEqual(water(`solo-${key}`), has[key] || [false, false], key);
    if (shown) assert.deepEqual(water(key), has[key] || [false, false], key);
    assert.equal(o.node(key).querySelector(".frame").parentNode, o.node(key).querySelector(".finished-face"));
  }
  assert.deepEqual([o.el.boss.querySelectorAll(".boss-ring").length, o.el.boss.querySelectorAll(".frame").length], [1, 0], "the supervisor has one ring, the largest");
  const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8"), css = read("chat.css");
  assert.equal(o.el.office.textContent.includes("✓"), false);
  for (const name of ["chat.css", "chat-office.js", "chat-swarm.js", "chat.html"]) assert.equal(read(name).includes("✓"), false, name);
  for (const [tone, token] of [["run", "--run"], ["ask", "--ask"], ["bad", "--bad"]]) assert.ok(css.includes(`.stage [data-tone="${tone}"] { --state: var(${token}); }`), tone);
  assert.match(css, /\.frame circle \{ fill: none; stroke: var\(--state, var\(--line-strong\)\);/, "a quiet grey for everyone else");
  // In tide a failure lays bare a reef, in clockwork's folded list it breaks the ring; being stopped dashes that.
  const shore = read("office-look.css");
  assert.match(shore, /^\.ground \.reef, \.shore \.reef \{ visibility: hidden; \}$/m);
  assert.match(shore, /^\[data-tone="bad"\] > \.gear \.ground \.reef, \.room\[data-tone="bad"\] \.shore \.reef \{ visibility: visible; fill: var\(--coral\)/m);
  assert.match(shore, /^\[data-tone="bad"\] > \.gear \.ground :is\(\.sand, \.grains\) \{ visibility: hidden; \}$/m);
  // Who is through has a beach, with its outline and its ground; who has not begun, or is away, only dry grains.
  assert.match(shore, /^\.ground \.sand \{ fill: var\(--ebb\); stroke: var\(--ebb-line\)/m);
  assert.match(shore, /^:is\(\[data-tone="off"\], \[data-tone="wait"\], \[data-tone="none"\]\) > \.gear \.ground :is\(\.sand, \.edge\) \{ stroke: none; \}$/m);
  assert.match(shore, /^:is\(\[data-tone="off"\], \[data-tone="wait"\], \[data-tone="none"\]\) > \.gear \.ground \.sand \{ fill: none; \}$/m);
  assert.match(css, /\[data-tone="bad"\] > \.frame \.line \{ stroke-dasharray/);
  assert.match(css, /\[data-tone="off"\] > \.frame \.line \{ stroke-dasharray/);
  // The supervisor's ring is a place and paints nothing: what is seen there is the theme's. In tide the light of their character lies on the
  // sand of their island, whose rim is a line of its own at rest and two swells while they are at work.
  assert.match(css, /^\.stage \.boss-ring \{(?![^}]*(?:background|box-shadow))[^}]*border: 3\.5px solid transparent;/m);
  const look = read("office-look.css"), island = o.el.boss.querySelector(".trim");
  assert.deepEqual([".td-glow", ".td-brim", ".td-swell", ".td-rest"].map((one) => island.querySelectorAll(one).length), [1, 2, 2, 1]);
  const aura = island.querySelectorAll("radialGradient").find((n) => n.getAttribute("id") === "td-aura");
  assert.ok(island.querySelector(".td-glow").getAttribute("fill") === "url(#td-aura)" && aura.children.every((n) => n.getAttribute("class") === "mv-disc"));
  assert.match(look, /^\.td-swell \{ opacity: 0;/m);
  assert.match(look, /^\.boss-zone\[data-mood="working"\] \.td-swell \{ opacity: 1; \} \.boss-zone\[data-mood="working"\] \.td-rest \{ opacity: 0; \}$/m);
  // In clockwork it is the line of enamel around the glass they sit on: green at work and no state's colour otherwise, with their light on the glass.
  assert.match(look, /^\.boss-zone \{ --mood: var\(--idle-line\); \}\n\.boss-zone\[data-mood="working"\] \{ --mood: var\(--run\); \}$/m);
  assert.match(look, /\.mv-enamel \{ stroke: var\(--mood\);/);
  assert.match(look, /\.mv-disc \{ stop-color: color-mix\(in srgb, var\(--disc\) /);
  // Being done is told apart from never having begun, by each theme's own quiet metal and no state's colour.
  assert.ok(css.includes('.stage [data-tone="done"] { --state: var(--faint); }'));
  assert.doesNotMatch(css, /\[data-tone="off"\] \{ --state/);
  // Who someone is never takes the colour of a state: a form of the inner ring, and one violet.
  o.draw(chat(team("ui"), as("run", "running"), { ...as("pro", "running"), bot: "x" }, desk("rev", { lead: "ui", status: "succeeded", asking: 0, review: true }), desk("plain"), { ...desk("artist"), bot: "y" }));
  assert.deepEqual(["ui", "run", "pro", "rev", "plain", "artist"].map((key) => o.node(key).dataset.kind ?? null), ["lead", null, "pro", "review", null, "pro"]);
  const kinds = css.split("\n").filter((l) => /^(\.worker)?\[data-kind="\w+"\].*\.frame/.test(l));
  assert.deepEqual([...new Set(kinds.map((l) => /data-kind="(\w+)"/.exec(l)[1]))].sort(), ["lead", "pro", "review"]);
  for (const line of kinds) assert.doesNotMatch(line, /office-(run|ask|bad)|--state/, line);
  // Turned into a direct report, someone gets the large rim, and back.
  o.draw(chat(team("ui"), { ...as("run", "running"), swarm: null }));
  assert.deepEqual([own("run", "frame").length, own("run", "gear").length, own("run", "gear gear-outline").length], [1, 1, 0]);
  o.draw(chat(team("ui"), as("run", "running")));
  assert.deepEqual([own("run", "frame").length, own("run", "gear").length, own("run", "gear gear-outline").length], [0, 0, 1]);
});

test("the finished wait in the corner, off the canvas: opening, using and closing their list moves nothing on it", () => {
  const o = office();
  const past = [...team("docs", "d1", "d2"), desk("old"), desk("older")];
  const full = () => ({ ...chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), optimized: { count: 9, desks: past } });
  o.draw({ ...full(), optimized: { count: 0, desks: [] } }, true);
  const world = () => JSON.stringify([o.el.floor.style.transform, o.orbit.camera(), o.el.floor.style.getPropertyValue("--u"), lineUp(o), standing(o).map((one) => [one.id, one.shapes])]);
  const still = world(), list = () => o.el.corner.querySelector(".optimized-rows"), button = () => o.el.corner.querySelector(".optimized-h");
  assert.equal(o.el.corner.children.length, 0, "nobody has finished: no button");
  o.draw(full());
  assert.equal(world(), still, "nor does the button itself take any room");
  assert.match(button().textContent, /^已优化9 人/);
  assert.equal(o.el.floor.querySelector(".optimized"), null);
  assert.deepEqual([button().getAttribute("aria-expanded"), list()], ["false", null]);
  o.fire(button(), "click");
  assert.equal(world(), still);
  assert.equal(button().getAttribute("aria-expanded"), "true");
  // By team, with its tally and its members' cells, then the direct reports, then how many are not listed.
  const [docs, direct, rest] = list().children;
  assert.deepEqual([docs.className, docs.querySelector(".folded-head .desk").dataset.key, docs.querySelector(".pod-tally").textContent], ["folded-team", "docs", "2 已结束"]);
  assert.deepEqual(docs.querySelectorAll(".pod-grid .worker").map((n) => [n.dataset.key, Boolean(n.querySelector(".frame"))]).sort(), [["d1", true], ["d2", true]]);
  assert.deepEqual([direct.className, direct.querySelectorAll(".desk").map((n) => n.dataset.key).sort()], ["folded-direct", ["old", "older"]]);
  assert.match(rest.textContent, /4/);
  for (const [key, scope] of [["d1", { kind: "channel", lead: "docs", key: "d1" }], ["docs", { kind: "channel", lead: "docs", key: "docs" }], ["old", { kind: "channel", lead: null, key: "old" }]]) {
    o.fire(list().querySelectorAll(".desk").find((n) => n.dataset.key === key), "click");
    assert.deepEqual({ ...o.opened.at(-1) }, scope);
    assert.equal(world(), still, `${key} is not on the canvas, so the camera stays`);
    assert.ok(list(), "and the list stays open");
  }
  // The wheel over the list scrolls the list.
  assert.equal(o.fire(list(), "wheel", { deltaX: 0, deltaY: 40, deltaMode: 0 }).defaultPrevented, false);
  o.drag(list(), 60, 60);
  assert.equal(world(), still);
  o.escape();
  assert.deepEqual([list(), world()], [null, still]);
  o.fire(button(), "click");
  o.fire(o.el.office, "click");
  assert.deepEqual([list(), world()], [null, still], "a click anywhere else closes it too");
  // Escape has the list first, then the team.
  o.fire(o.node("ui"), "click");
  o.fire(button(), "click");
  o.escape();
  assert.deepEqual([list(), o.orbit.camera().view], [null, "focus"]);
  o.escape();
  assert.equal(world(), still);
  // Linear lists them below the others instead.
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  assert.equal(o.el.corner.children.length, 0);
  assert.match(o.page.document.getElementById("roster").querySelector(".ln-h").textContent, /^更早的 \d+ 人$/);
  orbit.onclick();
  assert.ok(button() && !o.page.document.getElementById("roster").children.length);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8"), html = readFileSync(`${__dirname}/../chat.html`, "utf8");
  assert.ok(html.indexOf('id="corner"') > html.indexOf('id="wires"') && html.indexOf('id="corner"') < html.indexOf('id="peek"'), "beside the world, not in it");
  assert.match(css, /\.stage > \.corner \{ --u: 1px; position: absolute;[^}]*left: 16px; bottom: 14px;/);
  assert.match(css, /\.stage > \.cam \{ position: absolute;[^}]*right: 16px; bottom: 14px;/);
  assert.match(css, /\.corner \.optimized-rows \{ position: absolute;[^}]*bottom: calc\(100% \+ 10px\);[^}]*max-height: min\(440px, 62vh\);[^}]*border: 1px solid/);
  assert.match(css, /\.optimized-rows \{[^}]*overflow-y: auto;/);
});

test("going to a team and back changes no block's size or place, no line and no text: only the camera moves", () => {
  const o = office({ motion: true, text: 0.3 });
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d"), team("ops", "e"), desk("solo")), true);
  o.arrive();
  const blocks = () => [o.el.boss, ...["ui", "win", "docs", "ops"].map(o.pod), o.node("solo")];
  const world = () => JSON.stringify([blocks().map((n) => [n.offsetLeft, n.offsetTop, n.offsetWidth, n.offsetHeight, ...n.querySelectorAll(".worker").map((w) => [w.style.left, w.style.top])]), o.el.floor.style.getPropertyValue("--u"), lineUp(o)]);
  const still = world(), lines = [...o.el.wires.children], camera = o.orbit.camera();
  o.runs.length = 0;
  const check = (what) => {
    assert.equal(world(), still, what);
    assert.ok(o.el.wires.children.length === lines.length && lines.every((n, i) => n === o.el.wires.children[i]), `${what}: the lines are the same nodes`);
    assert.ok(o.runs.every(({ node }) => node === o.el.floor), `${what}: nothing but the camera is animated`);
    assert.equal(o.run(200), 0, `${what}: and no frame is asked for`);
  };
  for (const key of ["ui", "win", "docs", "ops"]) {
    o.fire(o.node(key), "click");
    check(`setting off to ${key}`);
    o.draw();
    check("a poll on the way");
    o.arrive();
    check(`at ${key}`);
    o.escape();
    check("setting off back");
    o.arrive();
    check("back");
    assert.deepEqual(o.orbit.camera(), camera);
  }
  // Up close differs from afar by whether some text can be seen.
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  const near = rules.filter(([name]) => name.includes("data-detail"));
  assert.deepEqual(near.map(([, body]) => body.trim()), ["visibility: hidden;"]);
  const floor = rules.find(([selector]) => selector === ".stage > .floor")[1];
  assert.match(floor, /will-change: transform/);
  assert.doesNotMatch(floor, /transition/);
});

test("the camera rides a damped spring that the compositor plays by itself, and a new way goes on from where it is and how fast", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d")), true);
  const read = ({ transform }) => /^translate3d\((\S+)px, (\S+)px, 0\) scale\((\S+)\)$/.exec(transform).slice(1).map(Number);
  const from = o.orbit.camera();
  assert.equal(o.runs.length, 0, "it opens where it stays");
  o.fire(o.node("win"), "click");
  const [{ frames, timing, node }] = o.runs, way = frames.map(read), to = o.orbit.camera();
  assert.deepEqual([node, timing.easing, timing.duration], [o.el.floor, "linear", 680]);
  assert.ok(frames.length >= 40, "worked out for every frame of a 60Hz screen");
  for (const [at, c] of [[way[0], from], [way.at(-1), to]]) [c.x, c.y, c.k].forEach((v, i) => near(at[i], v, "from here to there", 0.01));
  const part = way.map(([, , k]) => (k - from.k) / (to.k - from.k));
  assert.ok(part.every((v, i) => i === 0 || i > 25 || v > part[i - 1]) && Math.max(...part) < 1.02, "without a jerk, and past the end by a hair at most");
  way.forEach(([x, y], i) => { near(x, from.x + (to.x - from.x) * part[i], "straight", 1.5); near(y, from.y + (to.y - from.y) * part[i], "straight", 1.5); });
  assert.equal(o.el.floor.style.transform, frames.at(-1).transform, "the page already has the end, so nothing jumps when the move is over");
  // Turned back a third of the way: no jump in place, and it still runs on a little.
  o.runs[0].currentTime = 200;
  o.escape();
  const back = o.runs[1].frames.map(read), at = way[Math.round((0.2 / 0.68) * (way.length - 1))];
  back[0].forEach((v, i) => near(v, at[i], "from where it was", [6, 6, 0.01][i]));
  assert.ok(back[1][2] > back[0][2], "with the speed it had");
  // A hand on the floor stops it there.
  o.runs[1].currentTime = 100;
  o.take(o.el.office, 10, 0);
  near(o.orbit.camera().k, back[Math.round((0.1 / 0.68) * (back.length - 1))][2], "caught on the way", 0.01);
  assert.equal(o.runs.length, 2);
});

test("a layout that comes up while the camera is on its way waits until it has arrived, unless someone has no place yet", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  o.arrive();
  const place = () => o.pod("win").style.top; // under the supervisor's buttons
  const before = place();
  o.fire(o.node("ui"), "click");
  SIZE.boss = [500, 700];
  try {
    o.draw();
    assert.equal(place(), before, "on the way");
    o.arrive();
    assert.notEqual(place(), before, "arrived");
    o.arrive();
    o.fire(o.el.office, "click");
    o.draw(chat(team("ui", "a"), team("win", "c"), team("docs", "d")));
    assert.ok(o.pod("docs").style.left && o.pod("docs").style.width, "a newcomer is placed at once");
  } finally { SIZE.boss = [500, 574]; }
});

test("every line is one piece in one colour, its state's, in every theme; in tide it is a channel, and the water in it tells the state", () => {
  const o = office();
  const busy = { status: "running" };
  o.draw(chat(team("rest", "r"), desk("run", { lead: null, status: "succeeded", asking: 0 }), desk("w", { lead: "run", status: "running", asking: 0 }, busy),
    desk("ask", { lead: null, status: "running", asking: 0 }, busy), desk("q", { lead: "ask", status: "running", asking: 1 }, busy), desk("idle"), desk("solo", null, busy)), true);
  const tones = o.el.wires.children.map((n) => n.className.replace("strand ", ""));
  assert.deepEqual([...tones].sort(), ["rest", "rest", "run", "run", "run ask"]);
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rule = (selector) => css.split("\n").filter((line) => line.startsWith(`${selector} {`)).join("");
  // Clockwork's is a chain of two runs in one colour: green at work, amber while someone asks, whoever else is at work there,
  // grey at rest and red, whole and at a standstill, where someone failed. It runs exactly while the wheel it drives turns.
  for (const strand of o.el.wires.children) {
    // It lies in the channel of a bridge, which is metal and never a state's colour, and where the way is long under a strap.
    const [arm, box, strap, ...more] = strand.children;
    assert.deepEqual([arm.getAttribute("class"), box.className, box.children.map((n) => n.className || n.tagName), more.length], ["bridge", "chain", ["goes", "comes"], 0]);
    assert.ok(!strap || strap.getAttribute("class") === "strap");
    assert.equal(strand.querySelectorAll(".chain").length, 1);
    for (const run of box.children) assert.deepEqual(run.querySelectorAll("path").map((n) => n.getAttribute("class")), ["inner", "plate-link", "bead", "rivet"], "links of a chain, and nothing else");
    assert.equal(strand.belt.on, /run/.test(strand.className), strand.className);
  }
  assert.match(rule(".chain path"), /stroke: color-mix\(in srgb, var\(--part\) var\(--links\), var\(--bg\)\)/);
  for (const line of css.split("\n")) if (/\.(bridge|strap|strand-foot)\b/.test(line)) assert.doesNotMatch(line, /--(part|state|run|ask|bad)\b/, line);
  const feet = () => o.el.floor.querySelector(".strand-feet").children;
  assert.deepEqual(feet().map((n) => [n.className, n.children.length]), o.el.wires.children.map(() => ["strand-foot", 1]), "and each is clamped to the supervisor's dial");
  const parts = [["", "idle-line"], [".run", "run"], [".bad", "bad"], [".ask", "ask"]].map(([state, tone]) => { const line = `.strand${state} { --part: var(--${tone}); }`; assert.ok(css.includes(line), line); return css.indexOf(line); });
  assert.deepEqual(parts, [...parts].sort((x, y) => x - y), "a question comes first");
  // Tide's is a channel between two banks, dry but for whoever there is water for, and that runs exactly while there is work.
  const before = o.el.wires.children.map((n) => [n.className, n.belt.on, n.belt.long]), mouths = () => o.el.boss.querySelector(".strand-mouths")?.children ?? [];
  assert.equal(mouths().length, 0);
  o.page.document.documentElement.dataset.officeTheme = "tide";
  o.draw();
  assert.deepEqual(o.el.wires.children.map((n) => [n.className.replace(/ flows$/, ""), n.belt.on, n.belt.long]), before, "the same lines");
  for (const strand of o.el.wires.children) {
    const [box] = strand.children, { className: what } = strand, wet = /run|ask/.test(what), [stream] = box.querySelectorAll(".goes");
    assert.deepEqual([strand.children.length, box.className, box.children.map((n) => n.className || n.getAttribute("class"))], [1, "chain stream", ["line", "goes"]], "it runs one way");
    assert.deepEqual(box.querySelectorAll(".line path").map((n) => n.getAttribute("d")), [1, 2].map(() => `M0 0H${strand.belt.long}`), "a bank on either side");
    assert.deepEqual(stream.querySelectorAll("path").map((n) => n.getAttribute("class")), ["sw-back", "sw-fill", "sw-core", "sw-glint", "sw-froth"], "water, and no links");
    assert.deepEqual([box.hasAttribute("data-water"), / flows$/.test(what)], [wet, strand.belt.on], what);
  }
  assert.equal(feet().length, 0, "water is clamped to nothing");
  assert.deepEqual(mouths().map((n) => [n.className.split(" ")[0], n.children.map((one) => one.className)]), o.el.wires.children.map(() => ["strand-foot", ["sw-mouth"]]), "but each leaves the supervisor's sea by a mouth of its own");
  assert.match(rule('[data-office-theme="tide"] .strand'), /--part: var\(--ebb-line\)/, "sand, whoever it leads to");
  assert.match(rule(".stream .line path"), /stroke: color-mix\(in srgb, var\(--part\) 62%, var\(--bg\)\)/);
  assert.match(rule(".sw-tide"), /visibility: hidden/);
  assert.match(rule(".stream[data-water] .sw-tide"), /visibility: visible/);
  // Water that runs and water that stands are not of one colour.
  assert.match(rule('[data-office-theme="tide"] .strand:not(.flows)'), /--sw-body: var\(--lull\)/);
  // Fan's is a straight line, dotted at rest and whole while there is work or a question, when dots go along it one way.
  o.look("fan");
  assert.equal(mouths().length, 0);
  assert.deepEqual(o.el.wires.children.map((n) => [n.className, n.belt.on, n.belt.long]), before, "and again the same lines");
  for (const strand of o.el.wires.children) {
    const [box] = strand.children;
    assert.deepEqual([strand.children.length, box.className, box.children.map((n) => n.className || n.getAttribute("class"))], [1, "chain fn-wire", ["line", "goes", "comes"]]);
    assert.ok(feet().every((n) => !n.children.length), "it comes out from behind the dial, which is solid");
    assert.match(box.querySelector(".line path").getAttribute("d"), new RegExp(`^M0\\.0 0H${strand.belt.long}$`));
    assert.ok(box.querySelectorAll(".pins, .links").every((n) => /^0\.010 \d/.test(n.getAttribute("stroke-dasharray"))), "dots, not links");
  }
  for (const tone of ["run", "ask", "bad"]) assert.match(rule(`[data-office-theme="fan"] .strand.${tone}`), new RegExp(`--part: var\\(--${tone}\\)`));
  assert.match(rule(".fn-wire .line path"), /stroke: var\(--part\);.*stroke-dasharray: calc/);
  assert.match(rule(".strand:is(.run, .ask) .fn-wire .line path"), /stroke-dasharray: none/);
  assert.match(rule(".fn-wire .links, .fn-wire .pins"), /stroke: var\(--part\);.*opacity: 0;/);
  assert.match(rule(".fn-wire .comes > b:not(.ride)"), /display: none/, "one way");
  o.page.document.documentElement.dataset.officeTheme = "clockwork";
  o.draw();
  assert.deepEqual([mouths().length, feet().length], [0, o.el.wires.children.length], "and back");
});

test("dragging bare floor past 5px pans it and swallows the click it ends with; less is a click", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  const before = o.orbit.camera(), lead = o.node("ui");
  o.drag(o.el.office, 90, -40);
  let c = o.orbit.camera();
  assert.deepEqual([c.view, c.k], ["free", before.k]);
  near(c.x - before.x, 90, "x");
  near(c.y - before.y, -40, "y");
  assert.equal(o.el.office.classList.contains("panning"), false);
  o.drag(lead, 90, -40);
  assert.deepEqual(o.orbit.camera(), c, "a hand on a team moves the team, not the floor");
  assert.equal(o.opened.length, 0, "and does not open it");
  o.fire(lead, "click");
  assert.equal(o.opened.length, 1, "the next click counts again");
  o.drag(lead, 3, 3);
  assert.equal(o.opened.length, 2, "a shaky click is a click");
  o.drag(o.el.office, 90000, 0);
  c = o.orbit.camera();
  assert.ok([o.el.boss, o.pod("ui"), o.pod("win")].some((n) => o.seen(n).x < 1020), "the floor cannot be dragged out of sight");
});

const shift = (node) => /^translate3d\((\S+)px, (\S+)px, 0px\)/.exec(node.style.transform).slice(1).map(Number);
// Where a line begins and ends, as it is drawn. A chain is only ever pressed or drawn out when its slack is used up.
function lineEnds(node) {
  const [x, y, turn, by = 1] = /^translate3d\((\S+)px, (\S+)px, 0px\) rotate\((\S+)rad\)(?: scaleX\((\S+)\))?$/.exec(node.style.transform).slice(1).filter(Boolean).map(Number), long = node.belt.long * by;
  return { from: [x, y], to: [x + long * Math.cos(turn), y + long * Math.sin(turn)], by };
}
const off = ([x, y], [X, Y]) => Math.hypot(x - X, y - Y);
// A line hangs on the middle of its wheel and its other end is behind the supervisor's dial.
function holds(node, boss, block, what) {
  const { from, to, by } = lineEnds(node);
  near(off(to, block), 0, `${what}: hangs on the wheel`, 0.3);
  assert.ok(off(from, boss) <= RING.boss + 0.1, `${what}: and begins behind the supervisor's dial`);
  if (off(from, boss) < RING.boss - 1) assert.equal(by, 1, `${what}: no longer and no shorter than it is`);
}
for (const theme of ["clockwork", "tide", "fan"]) test(`a team drawn aside pulls its neighbours a little, keeps its line, swings back to its hour, and then no frame is asked for (${theme})`, () => {
  const o = office({ motion: true, theme });
  const names = ["a", "b", "c", "d", "e", "f", "g"];
  o.draw(chat(...names.map((key, i) => later(50 - i, crew(key, i % 3)))), true);
  assert.equal(o.run(500), 0, "at rest there is nothing to do");
  const pods = names.map(o.pod), all = standing(o), camera = o.orbit.camera(), html = () => JSON.stringify([pods.map((n) => [n.style.left, n.style.top, n.style.width]), o.el.floor.querySelectorAll("*").length]), laid = html();
  assert.ok(pods.every((n) => shift(n).every((v) => v === 0)));
  // Members, the ring and everything in it belong to the team.
  for (const grip of [o.node("b"), o.node("b-0")]) {
    o.take(grip, 60 * camera.k, 45 * camera.k);
    o.run(700);
    assert.deepEqual(shift(pods[1]), [60, 45], "right under the hand");
    const beside = [0, 2].map((i) => Math.hypot(...shift(pods[i]))), across = Math.hypot(...shift(pods[4]));
    assert.ok(beside.every((v) => v > 3 && v < 30) && across < 3, `the neighbours give a little: ${beside} ${across}`);
    const middleOf = Math.hypot(...shift(o.el.boss));
    assert.ok(middleOf > 2 && middleOf < Math.min(...beside), `and the supervisor, who is heavy, less: ${middleOf}`);
    assert.equal(o.run(300), 0, "a hand that holds still costs nothing");
    holds(o.el.wires.children[1], shift(o.el.boss), [all[1].at[0] + 60, all[1].at[1] + 45], "in the hand");
    o.fire(grip, "pointerup", {});
    o.fire(grip, "click");
    const way = [];
    let frames = 0;
    for (let i = 0; i < 90; i++) { frames += o.run(1000 / 60 - 0.01); way.push(shift(pods[1])[0]); }
    assert.ok(Math.min(...way) < -1 && Math.min(...way) > -15, `past its place by a little: ${Math.min(...way)}`);
    assert.ok(way.findIndex((_, i) => way.slice(i).every((v) => Math.abs(v) < 1)) < 45, "within three quarters of a second");
    assert.ok(frames < 75, `asleep after ${frames} frames`);
    assert.ok([o.el.boss, ...pods].every((n) => shift(n).every((v) => v === 0)), "everyone exactly at their hour");
    assert.equal(o.run(1000), 0, "and not a frame more");
  }
  assert.deepEqual([html(), o.orbit.camera(), o.opened.length], [laid, camera, 0], "nothing was laid out, no node made or moved, the camera stood still");
  // The further it is drawn, the harder it pulls.
  o.take(o.node("b"), 4000, 0);
  o.run(300);
  assert.ok(Math.hypot(...shift(pods[1])) < 245);
  const [dx, dy] = shift(pods[1]);
  holds(o.el.wires.children[1], shift(o.el.boss), [all[1].at[0] + dx, all[1].at[1] + dy], "and the line goes with it");
  // A poll with the team in the hand changes nothing about it.
  o.draw();
  assert.deepEqual(shift(pods[1]), [dx, dy]);
  o.escape();
});

for (const theme of ["clockwork", "tide", "fan"]) test(`the supervisor hangs in the middle on a spring of its own: drawn by the ring it takes everyone along a little, and every line keeps to both ends (${theme})`, () => {
  const o = office({ motion: true, theme }), names = ["a", "b", "c", "d", "e"];
  o.draw(chat(...names.map((key, i) => later(50 - i, crew(key, i % 3)))), true);
  const all = standing(o), camera = o.orbit.camera(), pods = names.map(o.pod);
  const tight = (what) => o.el.wires.children.forEach((node, i) => {
    const [dx, dy] = shift(pods[i]);
    holds(node, shift(o.el.boss), [all[i].at[0] + dx, all[i].at[1] + dy], what);
  });
  tight("at rest");
  const grip = o.el.boss.querySelector(".boss-ring");
  o.take(grip, 70 * camera.k, -50 * camera.k);
  for (let i = 0; i < 40; i++) { o.run(1000 / 60 - 0.01); tight(`on the way, frame ${i}`); }
  assert.deepEqual(shift(o.el.boss), [70, -50], "right under the hand");
  assert.ok(o.el.boss.classList.contains("held"));
  for (const node of pods) { const [dx, dy] = shift(node); assert.ok(dx > 8 && dx < 45 && dy < -6 && dy > -35, `everyone gives way: ${dx} ${dy}`); }
  assert.equal(o.run(300), 0, "a hand that holds still costs nothing");
  o.fire(grip, "pointerup", {});
  o.fire(grip, "click");
  let frames = 0;
  for (let i = 0; i < 90; i++) { frames += o.run(1000 / 60 - 0.01); tight(`on the way back, frame ${i}`); }
  assert.ok(frames > 20 && frames < 75, `asleep after ${frames} frames`);
  assert.ok([o.el.boss, ...pods].every((n) => shift(n).every((v) => v === 0)), "everyone exactly at their place");
  assert.equal(o.run(1000), 0);
  assert.deepEqual([o.orbit.camera(), o.opened.length, o.el.boss.classList.contains("held")], [camera, 0, false], "the camera stood still and nothing was opened");
  // Nothing hangs under the ring: the meetings are listed in the corner. So the floor there is the floor's.
  assert.equal(o.el.boss.querySelector(".boss-side"), null);
  o.drag(o.el.office, 60, 30);
  assert.ok(shift(o.el.boss).every((v) => v === 0));
  near(o.orbit.camera().x - camera.x, 60, "a hand on the floor moves the floor");
});

test("with less motion wanted, the supervisor still comes along with the hand and is back at once", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  const { k } = o.orbit.camera(), ring = o.el.boss.querySelector(".boss-ring");
  o.context.requestAnimationFrame = (fn) => { o.queue.push(fn); return 1; };
  o.take(ring, 40 * k, 0);
  o.run(40);
  assert.deepEqual([shift(o.el.boss)[0], shift(o.pod("ui"))[0]], [40, 0]);
  o.fire(ring, "pointerup", {});
  o.run(40);
  assert.deepEqual(shift(o.el.boss), [0, 0]);
});

test("a bridge stays clamped to the supervisor's dial whoever is drawn aside, and slides: neither part of it gets longer or shorter", () => {
  const o = office({ motion: true }), names = ["a", "b", "c", "d", "e"];
  o.draw(chat(...names.map((key, i) => later(50 - i, crew(key, i % 3)))), true);
  const strands = o.el.wires.children, feet = o.el.floor.querySelector(".strand-feet").children, drawn = () => [...strands, ...feet].map((n) => n.querySelectorAll("path").map((one) => one.getAttribute("d")).join()).join("\n"), made = drawn();
  const rest = strands.map((n) => lineEnds(n)), turned = (n) => { const [, x, y, turn] = /^translate3d\((\S+)px, (\S+)px, 0px\) rotate\((\S+)rad\)$/.exec(n.style.transform).map(Number); return { at: [x, y], turn }; };
  const check = (what) => strands.forEach((strand, i) => {
    const line = turned(strand), foot = turned(feet[i]), boss = shift(o.el.boss), keep = o.node(names[i]).gear.el.keep, way = Math.atan2(rest[i].to[1], rest[i].to[0]);
    near(off(foot.at, boss), 0, `${what}: the foot of ${names[i]} is on the dial`, 0.02);
    assert.equal(foot.turn, line.turn, `${what}: and points the way the arm comes out of it`);
    near(Number(/rotate\((\S+)rad\)/.exec(keep.style.transform)?.[1] || 0), line.turn - way, `${what}: what holds the chain on the wheel goes round with it`, 0.002);
    assert.deepEqual([strand.style.opacity || "", feet[i].style.opacity || ""], ["", ""], `${what}: all of it is there`);
  });
  check("at rest");
  const { k } = o.orbit.camera(), ring = o.el.boss.querySelector(".boss-ring");
  for (const [grip, x, y] of [[ring, 90, -60], [ring, -120, 80], [o.node("b"), 130, 90], [o.node("d"), -4000, 0]]) {
    o.take(grip, x * k, y * k);
    for (let i = 0; i < 30; i++) { o.run(1000 / 60 - 0.01); check(`in the hand, frame ${i}`); }
    o.fire(grip, "pointerup", {});
    o.fire(grip, "click");
    for (let i = 0; i < 90; i++) { o.run(1000 / 60 - 0.01); check(`on the way back, frame ${i}`); }
  }
  assert.equal(drawn(), made, "nothing of it is drawn anew for that");
});

test("while a border is dragged the picture only slides along; it is arranged and aimed again once, when the size rests", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d")), true);
  const before = o.orbit.camera(), pods = ["ui", "win", "docs"].map(o.pod), html = () => JSON.stringify(pods.map((n) => [n.style.left, n.style.top, n.style.width])), laid = html(), plan = o.page.run("ChatSwarm"), ring = plan.ring;
  let solved = 0;
  plan.ring = (...args) => { solved++; return ring(...args); };
  const app = o.el.app = o.page.add("div", { class: "app resizing" });
  o.resize(1020, 1080);
  o.runs.length = solved = 0;
  for (let i = 1; i <= 60; i++) { o.resize(1020 - 4 * i, 1080); assert.equal(o.orbit.camera().k, before.k); }
  near(o.orbit.camera().x - before.x, -120, "the middle of the stage keeps what it showed");
  assert.deepEqual([solved, o.runs.length, html()], [0, 0, laid], "sixty steps: nothing worked out, no move of the camera, nothing laid out");
  app.classList.remove("resizing");
  o.fire(o.el.office, "agentnave:resized");
  assert.ok(o.runs.length === 1 && o.orbit.camera().k < before.k, "let go, the camera glides to the whole floor again");
  // A step, as when a column folds, is followed at once.
  o.arrive();
  o.rest();
  o.runs.length = 0;
  o.resize(1020, 1080);
  assert.equal(o.runs.length, 1);
});

test("someone who joins comes out from behind the supervisor and the others make room, all on springs", () => {
  const o = office({ motion: true });
  o.draw(chat(later(3, crew("a", 2)), later(2, crew("b", 1)), later(1, [desk("c")])), true);
  const before = new Map(standing(o).map(({ id, at }) => [id, at])), seen = (one) => { const [dx, dy] = shift(one.node); return [one.at[0] + dx, one.at[1] + dy]; };
  o.runs.length = 0;
  o.draw(chat(later(9, crew("new", 3)), later(3, crew("a", 2)), later(2, crew("b", 1)), later(1, [desk("c")])));
  let all = standing(o);
  for (const one of all) {
    const from = before.get(one.id) || one.at.map((v) => v * 0.55);
    seen(one).forEach((v, i) => near(v, from[i], `${one.id} sets off from where it was`, 1));
  }
  const frames = o.run(3000);
  assert.ok(frames > 10 && frames < 100, `${frames} frames`);
  assert.ok(all.every((one) => shift(one.node).every((v) => v === 0)));
  assert.equal(o.runs.filter(({ node }) => !node.closest(".gear") && !node.classList.contains("worker")).length, 1, "only the camera has an animation of its own, and the wheels");
  checkFloor(o, "after it joined");
  // Another place while it is still on its way: it goes on from where it is.
  o.arrive();
  o.draw(chat(later(3, crew("a", 2)), later(2, crew("b", 1))));
  o.run(80);
  all = standing(o);
  const way = all.map(seen);
  o.arrive();
  o.draw(chat(later(3, crew("a", 2)), later(2, crew("b", 1)), later(1, [desk("c")])));
  standing(o).filter((one) => one.id !== "c").forEach((one, i) => seen(one).forEach((v, j) => near(v, way[i][j], `${one.id} does not jump`, 1)));
});

test("with less motion wanted, the camera and the blocks go where they belong at once", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  o.fire(o.node("ui"), "click");
  assert.equal(o.runs.length, 0);
  o.escape();
  const scale = o.orbit.camera().k;
  o.take(o.node("win"), 50 * scale, 0);
  assert.deepEqual([shift(o.pod("win")), shift(o.pod("ui"))], [[50, 0], [0, 0]], "a block still follows the hand, alone");
  o.fire(o.node("win"), "pointerup", {});
  assert.deepEqual(shift(o.pod("win")), [0, 0]);
  o.draw(chat(team("ui", "a"), team("win", "c"), desk("new")));
  assert.ok(standing(o).every((one) => shift(one.node).every((v) => v === 0)));
});

test("two fingers pan, a pinch or Ctrl or Cmd with the wheel zooms about the pointer, and zoom has limits", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  const before = o.orbit.camera();
  assert.equal(o.fire(o.el.office, "wheel", { deltaX: 30, deltaY: 50, deltaMode: 0 }).defaultPrevented, true);
  let c = o.orbit.camera();
  near(c.x, before.x - 30, "x");
  near(c.y, before.y - 50, "y");
  assert.equal(c.k, before.k);
  const under = ({ x, y, k }) => [(300 - x) / k, (200 - y) / k];
  const point = under(c);
  for (const key of ["ctrlKey", "metaKey"]) {
    const was = o.orbit.camera().k;
    o.fire(o.el.office, "wheel", { deltaX: 0, deltaY: -20, deltaMode: 0, [key]: true, clientX: 300, clientY: 200 });
    c = o.orbit.camera();
    assert.ok(c.k > was);
    under(c).forEach((value, i) => near(value, point[i], "what is under the pointer stays there"));
  }
  // WebKit's trackpad pinch: the scale counts from where the fingers went down.
  const held = o.orbit.camera().k;
  assert.equal(o.fire(o.el.office, "gesturestart", { scale: 1, clientX: 300, clientY: 200 }).defaultPrevented, true);
  for (const scale of [0.9, 0.8]) o.fire(o.el.office, "gesturechange", { scale, clientX: 300, clientY: 200 });
  c = o.orbit.camera();
  near(c.k, held * 0.8, "pinched", 1e-6);
  under(c).forEach((value, i) => near(value, point[i], "a pinch keeps its point too"));
  for (let i = 0; i < 30; i++) o.button("in");
  near(o.orbit.camera().k, 2.4, "closest", 1e-6);
  for (let i = 0; i < 30; i++) o.button("out");
  near(o.orbit.camera().k, 0.45, "furthest", 1e-6);
});

test("opening a team, a lead, a member, a direct report or a meeting brings it large to the middle", () => {
  const o = office();
  const meeting = { id: "r", title: "评审", status: "running", seats: [], round: null };
  o.draw({ ...chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), rooms: [meeting] }, true);
  const all = o.orbit.camera();
  const middle = (node, width = 1020) => {
    const r = o.seen(node), c = o.orbit.camera();
    assert.equal(c.view, "focus");
    assert.ok(c.k > 1.15 && c.k > all.k, `scale ${c.k}`);
    near(r.x + r.w / 2, width / 2, "x");
    near(r.y + r.h / 2, 540, "y");
    assert.ok(r.x >= 0 && r.x + r.w <= width);
  };
  const cases = [
    [o.pod("win").querySelector(".pod-name"), o.pod("win"), { kind: "channel", lead: "win", key: "win" }],
    [o.node("ui"), o.pod("ui"), { kind: "channel", lead: "ui", key: "ui" }],
    [o.node("c"), o.pod("win"), { kind: "channel", lead: "win", key: "c" }],
    [o.node("solo"), o.node("solo"), { kind: "channel", lead: null, key: "solo" }],
    [o.el.rooms.children[0], o.el.rooms.children[0], { kind: "room", id: "r", key: undefined }],
  ];
  for (const [node, target, scope] of cases) {
    o.fire(node, "click");
    assert.deepEqual({ ...o.opened.at(-1) }, scope);
    middle(target);
  }
  // Where the conversation lies over the stage, the middle is that of the part left free.
  o.overlay.matches = true;
  o.fire(o.node("ui"), "click");
  middle(o.pod("ui"), 1020 - 420);
  // All messages belong to nobody in particular.
  o.context.openScope({ kind: "all" });
  assert.equal(o.orbit.camera().view, "all");
});

for (const theme of ["clockwork", "tide", "fan"]) test(`clicking the supervisor brings their dial large to the middle, and every way back leads to the whole floor (${theme})`, () => {
  const o = office({ theme }), RIM = RING.boss + RING.case;
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), true);
  const all = o.orbit.camera();
  const large = () => {
    const c = o.orbit.camera();
    assert.equal(c.view, "focus");
    assert.ok(c.k > 1.4 * all.k, `${c.k} ${all.k}`);
    near(c.x, 510, "the middle of the dial is the middle of the stage");
    near(c.y, 540, "from above as well");
    assert.ok(RIM * c.k <= 510, "and all of it is seen");
  };
  for (const back of [() => o.escape(), () => o.button("fit"), () => o.fire(o.el.office, "click"), () => o.context.openScope({ kind: "all" })]) {
    o.el.boss.onclick();
    assert.equal(o.opened.at(-1).kind, "all", "with all messages beside it");
    large();
    o.draw();
    large();
    back();
    assert.deepEqual(o.orbit.camera(), all);
  }
  // On to someone else and back, and larger still by hand.
  o.el.boss.onclick();
  o.fire(o.node("ui"), "click");
  assert.ok(Math.abs(o.orbit.camera().x - 510) > 50);
  o.el.boss.onclick();
  large();
  // By the keyboard as anyone else on the canvas.
  o.escape();
  const key = (name) => { const e = { key: name, target: o.el.boss, preventDefault() { this.stopped = true; } }; o.el.boss.onkeydown(e); return e.stopped; };
  o.el.boss.click = () => o.el.boss.onclick();
  assert.deepEqual([o.el.boss.getAttribute("tabindex"), o.el.boss.getAttribute("role")], ["0", "button"]);
  assert.equal(key("a"), undefined);
  for (const name of ["Enter", " "]) { assert.equal(key(name), true); large(); o.escape(); }
});

test("Esc, the overview button and a click on bare floor all go back to the whole floor", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  const all = o.orbit.camera();
  for (const back of [() => o.escape(), () => o.button("fit"), () => o.fire(o.el.office, "click")]) {
    for (const leave of [() => o.fire(o.node("ui"), "click"), () => o.drag(o.el.office, 200, 80), () => o.button("in")]) {
      leave();
      assert.notDeepEqual(o.orbit.camera(), all);
      back();
      assert.deepEqual(o.orbit.camera(), all);
    }
  }
  o.button("in");
  const close = o.orbit.camera();
  o.escape(o.page.add("input"));
  assert.deepEqual(o.orbit.camera(), close, "Escape in a field belongs to the field");
  o.page.add("dialog", { open: "" });
  o.escape();
  assert.deepEqual(o.orbit.camera(), close, "and under a dialog to the dialog");
});

test("polls never take the camera away, also when a team arrives, grows or leaves", () => {
  const o = office();
  const base = () => [...team("ui", "a"), ...team("win", "c")];
  o.draw(chat(base()), true);
  o.drag(o.el.office, 120, 60);
  o.button("in");
  const free = o.orbit.camera(), middle = (key) => { const { at } = standing(o).find((one) => one.id === key), c = o.orbit.camera(); return [at[0] * c.k + c.x, at[1] * c.k + c.y]; };
  o.draw(chat(base()));
  assert.deepEqual(o.orbit.camera(), free);
  // A newcomer moves the hours along. What the reader has in the middle of the view stays under their eyes, at the same scale.
  const nearest = () => [["boss", [free.x, free.y]], ...["ui", "win"].map((key) => [key, middle(key)])].sort((a, b) => Math.hypot(a[1][0] - 510, a[1][1] - 540) - Math.hypot(b[1][0] - 510, b[1][1] - 540))[0][0];
  assert.equal(nearest(), "boss");
  o.draw(chat(later(5, team("docs", "d")), base()));
  assert.deepEqual(o.orbit.camera(), free, "the supervisor never moves, nor does the camera");
  o.escape();
  o.fire(o.node("win"), "click");
  o.drag(o.el.office, 40, 30);
  const [before, scale] = [middle("win"), o.orbit.camera().k];
  o.draw(chat(later(9, [desk("late")]), later(5, team("docs", "d")), base()));
  middle("win").forEach((v, i) => near(v, before[i], "the team under the reader's eyes stays there while the others make room"));
  assert.deepEqual([o.orbit.camera().k, o.orbit.camera().view], [scale, "free"]);
  o.draw(chat(base(), desk("new")));

  o.fire(o.node("win"), "click");
  const focus = o.orbit.camera();
  o.draw(chat(base(), desk("new")));
  o.draw();
  assert.deepEqual(o.orbit.camera(), focus);
  o.draw(chat(team("ui", "a")));
  const c = o.orbit.camera();
  assert.deepEqual([c.view, c.x, c.y, c.k], ["free", focus.x, focus.y, focus.k], "a team that is gone leaves the camera where it was");
  o.draw({ ...chat(team("ui", "a")), group: "other" }, true);
  assert.equal(o.orbit.camera().view, "all", "only another workspace starts over");
});

test("on the canvas a team is always open: there is nothing to fold it with, and its name goes to it", () => {
  const o = office();
  o.draw(chat(team("ui", "a")), true);
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children, toggle = () => o.pod("ui").querySelector(".pod-toggle");
  const open = () => {
    assert.equal(o.pod("ui").querySelector(".pod-caret"), null);
    assert.deepEqual([toggle().children.map((n) => n.className), toggle().getAttribute("aria-expanded")], [["pod-name", "pod-tally"], null]);
    assert.equal(o.pod("ui").classList.contains("shut") || o.pod("ui").querySelector(".pod-grid").hidden, false);
    assert.equal(standing(o)[0].faces.length, 1);
  };
  open();
  for (const detail of [1, 0]) { // the pointer, the keyboard
    o.fire(toggle(), "click", { detail });
    open();
    assert.deepEqual({ ...o.opened.at(-1) }, { kind: "channel", lead: "ui", key: "ui" });
  }
  assert.equal(o.opened.length, 2);
  // Linear folds, and that stays there.
  linear.onclick();
  const fold = () => o.page.document.getElementById("roster").querySelectorAll(".ln-fold").find((n) => !n.hidden);
  assert.equal(fold().getAttribute("aria-expanded"), "false");
  o.fire(fold(), "click");
  assert.equal(fold().getAttribute("aria-expanded"), "true");
  orbit.onclick();
  open();
});

test("polls keep every node: the same people in another order, with another state or a newcomer beside them", () => {
  const o = office({ motion: true });
  const people = (n = 0) => [team("ui", "a", "b", "c"), team("win", "d"), desk("solo"), desk("other")].map((list, i) => [list].flat().map((d) => ({ ...d, last_active: when(n * (i + 1)), last_prompted: at })));
  o.draw(chat(...people()), true);
  o.arrive();
  const nodes = () => [...o.el.floor.querySelectorAll("*")], animated = () => o.runs.filter(({ node }) => node !== o.el.floor).length;
  const all = nodes(), proto = Object.getPrototypeOf(o.page.document.body), { adopt } = proto, moved = [];
  proto.adopt = function (node) { if (node.parentNode && this !== o.el.wires) moved.push(node.className || node.tagName); return adopt.call(this, node); };
  o.runs.length = 0;
  const same = (what) => { const now = nodes(); assert.ok(all.every((n, i) => n === now[i]) , `${what}: the same nodes in the same places`); assert.deepEqual([moved, animated()], [[], 0], `${what}: nothing is taken out, put back or animated`); };
  for (let i = 1; i <= 5; i++) { o.draw(chat(...people(i))); same("a poll"); }
  o.draw(chat(...people(6).reverse())); // the service lists whoever was active last first
  same("another order");
  o.draw(chat(...people(7).map((list) => [...list].reverse())));
  same("another order within a team");
  for (const [detail, act] of [["zoom", () => o.button("in")], ["pan", () => o.drag(o.el.office, 40, 30)], ["back", () => o.escape()]]) { act(); o.draw(chat(...people(8))); o.arrive(); same(detail); }
  // Someone starts to work: only marks on their own nodes change.
  const [ui, ...rest] = people(9);
  o.draw(chat(ui.map((d) => (d.key === "a" ? { ...d, status: "running" } : d)), ...rest));
  assert.equal(o.node("a").dataset.tone, "run");
  assert.deepEqual(moved.filter((name) => !/pod-n|^B$|SPAN/.test(name)), []);
  assert.ok(all.filter((n) => /^(desk|pod|scene|front|frame|line|strand|l-)\b(?!-n)/.test(n.getAttribute("class") || n.className)).every((n) => n.isConnected));
  // A newcomer joins behind the others.
  o.draw(chat(desk("late"), ...people(10)));
  assert.ok(all.filter((n) => /desk|pod |scene|front/.test(n.className)).every((n) => n.isConnected));
  assert.equal(o.node("late").parentNode.children.at(-1), o.node("late"));
});

test("a desk always covers its figure, and the world is made of small layers: it paints nothing itself", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), desk("solo")), true);
  for (const scene of o.el.floor.querySelectorAll(".scene")) {
    const [chair, , front] = scene.querySelector(".boss-portrait") ? scene.children.slice(1) : scene.children;
    assert.deepEqual([chair.className, front.className, scene.children.at(-1)], ["l-chair", "front", front], "the chair, the figure, then the front");
    assert.ok(front.querySelector(".l-desk"));
    assert.equal(scene.querySelectorAll(".l-desk").every((n) => n.parentNode === front), true);
  }
  assert.equal(o.el.floor.querySelectorAll(".scene").length, 3);
  const css = ["chat.css", "office-look.css"].map((name) => readFileSync(`${__dirname}/../${name}`, "utf8")).join("\n").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  const body = (selector) => rules.filter(([name]) => name === selector).map(([, text]) => text).join("");
  const level = (selector) => Number(/z-index: (\d+)/.exec(body(selector))[1]);
  // WebKit gives a video its own layer at all times, and what lies over it only when it notices. So the front asks for one.
  assert.match(body(".front"), /will-change: transform/);
  assert.ok(level(".front") > level(".scene > .fig"));
  // What moves around someone lies over the scene, in layers that are there as long as the state is, and a mark over that.
  // At a meeting the table covers them in the same way; it is the same one in both looks.
  const table = [".stage .bench"];
  assert.match(body(".seat > .fig"), /z-index: var\(--near, 1\)/);
  for (const one of table) assert.ok(level(one) > 20 && /will-change: transform/.test(body(one)), `${one} lies over every figure: --near is 20 at most`);
  const mark = ".stage .desk > .say, .stage .pod .pod-ask", moving = [".mv-part:is(.mv-sun, .mv-carrier, .mv-planet, .mv-hero, .mv-cage, .mv-escape, .mv-lever, .mv-balance, .mv-hair)", ".gear b", ".gear > .keep", ".table b", ".strand-foot"];
  // In tide what goes round on a ring, what of the water is there only on its way, and what the moon takes along on the supervisor's island.
  const sea = [".waves .swells", ".sw-turn", ".sw-tide.cut", ".cut .sw-hold", ".sw-head", ".td-dial > :is(.td-light, .td-gone, .td-surge, .td-moon, .td-swell), .td-come"];
  const sweeps = [".fn-sweep", ':root:not([data-still]) [data-tone="run"] > .gear .fn-run-sweep']; // fan's arcs: the supervisor's, and that of a lead or a direct report
  for (const one of [mark, ...moving, ...sea, ...sweeps]) assert.match(body(one), /will-change: transform/, one);
  // The ground of a small wheel and the front of a table are solid, and layers. A face, a name or a number over them that is a layer only
  // while WebKit notices the overlap is painted under them for as long as the camera moves on its own.
  const over = ".stage > .floor :is(.worker > :is(.finished-face, .label), .seat > :is(.card, .say), .room-more)";
  assert.match(body(over), /^ will-change: transform; $/);
  assert.match(body(":is(.gear, .pinion) .ground"), /fill: var\(--bg\)/, "solid: whatever is under it is gone");
  assert.ok(o.el.floor.querySelectorAll(".worker").every((one) => one.querySelector(".gear .bay .ground") && !one.querySelector(".gear b .ground")), "and every small wheel has that ground");
  const member = o.el.floor.querySelector(".worker");
  for (const name of ["finished-face", "label"]) assert.ok([...member.children].some((node) => node.classList.contains(name)), `the rule reaches a member's ${name}`);
  assert.ok(level(mark) > level(".stage > .floor :is(.scene, .mscene)"));
  assert.match(body(".trim"), /z-index: -1;/, "whoever sits on the dial is over it, in either theme");
  assert.doesNotMatch(body(".trim"), /will-change/, "and it is no layer itself: what moves on it is");
  assert.match(body(".scene"), /isolation: isolate/);
  assert.match(body(".stage > .floor :is(.scene, .mscene)"), /z-index: 6; isolation: isolate/);
  assert.match(body(".stage > .floor .pod .desk"), /isolation: auto; transform: none/);
  for (const [selector, text] of rules) if (/\.stage.*(\.say|\.pod-ask)/.test(selector)) assert.doesNotMatch(text, /animation(?!: none)/, `${selector}: a mark stands still`);
  // A layer of more than some 2000px is cut into tiles, and those out of sight are missing while the camera moves by itself
  // and the page is busy. So every child of the world is a layer of its own, and the world has nothing left to paint.
  const layers = ".stage > .floor :is(.boss-zone, .pod, .room, .zone-empty, #direct .desk, .strand)";
  assert.match(body(layers), /will-change: transform/);
  assert.doesNotMatch(body(".stage > .floor"), /background|border|shadow/);
  assert.match(body(".stage > .floor"), /width: 0; height: 0/);
  assert.match(body(".stage #wires"), /width: 0; height: 0/);
  assert.match(body(".strand-feet"), /width: 0; height: 0/);
  for (const child of o.el.floor.children) assert.ok(["boss", "zone", "desks", "rooms", "strand-feet", ""].some((name) => child.className.split(" ").includes(name)), child.className);
  // However large a team and however many teams, no block comes near that size.
  const crowded = office();
  crowded.draw(chat(...Array.from({ length: 8 }, (_, i) => later(i, crew(`t${i}`, 3 * i)))), true);
  for (const { node } of standing(crowded)) assert.ok(parseFloat(node.style.width) < 1000 && parseFloat(node.style.height) < 1000, `${node.style.width} ${node.style.height}`);
  // One thing is cut to a shape: the stone a failure's mark is written on, as small as that and never moved.
  const stone = '[data-office-theme="tide"] .floor[data-layout="orbit"] :is([data-tone="bad"] > .say, [data-tone="bad"] .room-n):not(:empty)::before';
  assert.match(body(stone), /clip-path: polygon/);
  for (const [selector, text] of rules) {
    if (!/\.stage|\.cam\b|\.corner|\.strand|\.frame|\.trim|\.gear|\.wave|\.stream|\.chain|\.ride|\.pod-more|\.mv-|\.keep|\.strap|\.bridge|\.td-|\.sw-|\.swell|\.cut|\.spout|\.pond|\.fn-|\[data-gone\]|\[data-layout="orbit"\]/.test(selector)) continue;
    assert.doesNotMatch(text, /backdrop-filter/, selector);
    if (selector !== stone) assert.doesNotMatch(text, /clip-path/, selector);
    if (!selector.includes(".corner")) assert.doesNotMatch(text, /(?<![-\w])filter:/, selector);
    if (/will-change: (?!auto)/.test(text)) assert.ok([".stage > .floor", layers, mark, over, ".strap", ...table, ...moving, ...sea, ...sweeps].includes(selector), selector);
  }
});

test("a meeting's wheel is right under its table and has the supervisor's line, whatever the way to it, and every line runs under all else", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    for (const others of [1, 2, 3]) for (let before = 0; before <= others; before++) {
      const o = office({ theme }), seats = Array.from({ length: 3 }, (_, i) => desk(`s${i}`, null, { room: "r", status: "running", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: "running" }] }));
      const solo = Array.from({ length: others }, (_, i) => desk(`d${i}`, null, { last_active: `2026-12-24T00:0${i < before ? 9 - i : 3 - i}:00Z` }));
      const sat = seats.map((d) => ({ ...d, last_active: "2026-12-24T00:04:00Z", last_prompted: "2026-12-24T00:04:00Z" }));
      o.draw({ ...chat(...solo.slice(0, before), ...sat, ...solo.slice(before)), rooms: [{ id: "r", title: "评审", status: "running", round: null, seats: sat.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
      const node = o.el.rooms.querySelector(".room"), { bench } = node.querySelector(".table"), { plan } = bench, G = o.page.run("OfficeGears");
      const x = node.offsetLeft + parseFloat(node.style.getPropertyValue("--lx")), y = node.offsetTop + parseFloat(node.style.getPropertyValue("--ly")) + plan.pin[1];
      assert.ok(x === 0 && y < 0, `${theme}: meeting stays due north regardless of dispatch order`);
      assert.equal(plan.pin[0], 0, `${theme}: right under the middle`);
      assert.ok(plan.pin[1] > plan.R + plan.cut.deep, `${theme}: below the table`);
      // One of the lines goes from behind the supervisor's dial to the middle of that wheel.
      const line = o.el.wires.querySelectorAll(".strand").map(lineEnds).find(({ to }) => off(to, [x, y]) < 1);
      assert.ok(line && off(line.from, [0, 0]) <= RING.boss, `${theme}: the line ends at the wheel`);
    }

  }
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  assert.match(css, /#wires \{[^}]*z-index: -1/);
});

test("three at a meeting are all there; from four on it is three and a number on the wheel under the table, and either way it goes without a jump", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme, motion: true }), G = o.page.run("OfficeGears");
    const draw = (n, busy = [0, 1, 2], first = false) => {
      const seats = Array.from({ length: n }, (_, i) => desk(`s${i}`, null, { room: "r", role: `席${i}`, status: busy.includes(i) ? "running" : "idle", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: busy.includes(i) ? "running" : "succeeded" }] }));
      o.draw({ ...chat(team("ui", "a", "b"), desk("solo"), ...seats), rooms: [{ id: "r", title: "评审", status: "running", round: null, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, first);
    };
    const room = () => o.el.rooms.querySelector(".room"), more = () => o.state.roomRecs.get("r").more, at = (name) => parseFloat(room().style.getPropertyValue(name));
    const seated = () => [...room().querySelectorAll(".seat:not(.seat-ghost)")], who = () => seated().map((n) => n.dataset.desk), tilts = () => seated().map((n) => -parseFloat(n.style.getPropertyValue("--tilt")));
    const where = () => { const { bench } = room().querySelector(".table"); return { bench, at: [room().offsetLeft + at("--lx"), room().offsetTop + at("--ly")].map(Math.round), pin: bench.plan.pin.join(), k: o.orbit.camera().k }; };
    const stand = () => seated().map((n) => [n.style.left, n.style.top, n.style.getPropertyValue("--tilt")].join()), drawn = () => { const shapes = [...room().querySelectorAll(".bench path")]; assert.ok(shapes.length > 3); return shapes.map((path) => path.getAttribute("d")).join(); };
    const base = () => ["left", "top"].map((k, i) => at(["--lx", "--pin-y"][i])).concat(at("--pin-r")); // where the number stands (chat.css, .room-more)
    const even = (places) => { const list = tilts(); assert.equal(list.length, places); assert.ok(Math.abs(list.reduce((sum, a) => sum + a, 0)) < 1e-3, "the same to both sides"); for (let i = 1; i < places; i++) assert.ok(Math.abs(list[i] - list[i - 1] - room().querySelector(".table").bench.plan.cut.seat / room().querySelector(".table").bench.plan.R) < 1e-3, "each as far from the next"); };
    draw(3, [0, 1, 2], true);
    o.arrive?.();
    assert.deepEqual([who(), more().hidden], [["s0", "s1", "s2"], true], `${theme}: three, and no number`);
    even(3);
    const three = where(), swing = three.bench.at(5000).a, stood = stand(), table = drawn(), hub = base();
    assert.ok(Math.abs(hub[1] - at("--ly") - three.bench.plan.pin[1]) < 0.06 && hub[2] >= G.wheel(three.bench.plan.z).tip, `${theme}: right on the wheel, out to its teeth`);
    o.runs.length = 0;
    draw(4);
    assert.deepEqual([who(), more().hidden, more().textContent], [["s0", "s1", "s2"], false, "+1"]);
    even(3);
    const four = where();
    assert.ok(three.bench === four.bench && three.bench.at(5000).a === swing, `${theme}: the table goes on rocking as it was`);
    assert.deepEqual([four.at, four.pin, four.k], [three.at, three.pin, three.k], `${theme}: neither the table nor its wheel moves, and nothing gets smaller`);
    assert.deepEqual([stand(), drawn(), base()], [stood, table, hub], `${theme}: the same three places at the same table, on the same wheel`);
    assert.deepEqual([o.runs.length, room().querySelectorAll(".bench").length, room().querySelectorAll(".seat-ghost").length], [0, 1, 0], `${theme}: nobody goes anywhere, and nothing moves for the number`);
    // It is not of the scene, nor of the wheel, so whichever way they turn it stands still.
    assert.ok(more().parentNode === room() && !more().closest(".mscene, .table"));
    assert.ok(!four.bench.parts.some(({ b }) => more().contains(b)), `${theme}: and nothing has to keep it level`);
    // A poll alone does nothing.
    o.runs.length = 0;
    draw(4);
    assert.deepEqual([who(), o.runs.length], [["s0", "s1", "s2"], 0]);
    o.page.run("state").restOf = `room:${more().dataset.room}`; // and with the list of the others open
    draw(4);
    assert.equal(more().getAttribute("aria-expanded"), "true");
    o.runs.length = 0;
    draw(3);
    even(3);
    const back = where();
    assert.equal(more().getAttribute("aria-expanded"), "false", `${theme}: nor does the wheel look as if its list were open`);
    assert.deepEqual([more().hidden, room().hasAttribute("data-crowd"), o.runs.length, room().querySelectorAll(".room-more").length], [true, false, 0, 1], `${theme}: and it goes as it came`);
    assert.deepEqual([back.bench, back.at, back.k, stand(), drawn()], [three.bench, three.at, three.k, stood, table]);
    draw(12);
    assert.deepEqual([who().length, more().textContent, more().hasAttribute("data-long"), where().k, stand()], [3, "+9", false, three.k, stood]);
    draw(15);
    assert.deepEqual([more().textContent, more().hasAttribute("data-long"), stand()], ["+12", true, stood]);
  }
});

// A window of such a size, with so many groups, and a meeting of so many beside them.
const beside = (theme, [width, height], groups, n) => {
  const o = office({ theme, width: width - 248 - (width > 1400 ? 432 : 320), height: height - 136 });
  const seats = Array.from({ length: n }, (_, i) => desk(`s${i}`, null, { room: "r", role: `席${i}`, status: "running" }));
  o.draw({ ...chat(...Array.from({ length: groups }, (_, i) => (i % 3 ? crew(`u${i}`, 2 + (i % 4)) : desk(`u${i}`))), ...seats), rooms: [{ id: "r", title: "潮汐主题评审", status: "running", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
  return o;
};

test("whoever is at a meeting is as large as a lead in their wheel, in any window and however many there are, and hides nothing of the others", () => {
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8"), share = (rule) => { const [, a, b] = rule.exec(css); return b ? a / b : a / 100; };
  // Both come from the size of the scene in a wheel, and by the same share of it.
  const lead = share(/\n\.scene > \.fig \{[^}]* width: ([\d.]+)%; aspect-ratio: 1;/), seat = share(/\n\.mscene \{ --S: calc\(var\(--scene\) \* (\d+) \/ (\d+)\);/);
  near(lead, seat, "the same share", 1e-5);
  assert.match(css, /\n\.stage :is\(\.desk:not\(\.compact\), \.boss-zone\) \.scene \{[^}]* width: var\(--scene\);/);
  assert.match(css, /\n\.seat \{ position: absolute; width: var\(--S\); height: var\(--S\); \}/);
  assert.match(css, /\n\.seat > \.fig \{[^}]* width: 100%; aspect-ratio: 1;/);
  assert.doesNotMatch(css, /\.(?:seat|mscene)[^{}]*\{[^}]*(?:[^-]scale: |scale\(|zoom: |--scene:)/, "and nothing makes it another size after that");
  const sizes = new Set();
  for (const theme of ["clockwork", "tide", "fan"]) for (const window of [[1920, 1080], [1440, 900], [1280, 800], [1100, 700]]) for (const groups of [1, 3, 6, 9, 11]) for (const n of theme === "clockwork" ? [2, 12] : [4]) {
    const what = `${theme}, ${window.join("x")}, ${groups} groups and ${n} at a meeting`, o = beside(theme, window, groups, n), { style } = o.el.floor, scene = parseFloat(style.getPropertyValue("--scene"));
    const room = o.el.rooms.querySelector(".room"), { plan } = room.querySelector(".table").bench, seats = room.querySelectorAll(".seat");
    sizes.add(scene);
    assert.equal(seats.length, Math.min(n, 3), what);
    near(plan.cut.size, scene * lead, `${what}: their places are made for that size`, 0.1);
    // On the edge of the table with the same part of them wherever they sit.
    seats.forEach((one, i) => near(parseFloat(one.style.top) + 0.65 * scene * lead, parseFloat(room.style.getPropertyValue("--ly")) + plan.seats[i].y, `${what}: at the edge`, 0.2));
    // The title is where its room is, so neither it nor any of the rest is under or over another wheel.
    near(parseFloat(room.style.getPropertyValue("--title-y")), parseFloat(room.style.getPropertyValue("--ly")) + plan.title.y, `${what}: the title`, 0.11);
    assert.ok(plan.title.h >= (17 + 15) * parseFloat(style.getPropertyValue("--u")), `${what}: two lines have room`);
    const all = standing(o), own = sized(all.find((one) => one.id === "room:r").shapes);
    assert.equal(all.length, groups + 1);
    for (const other of all) if (other.id !== "room:r") assert.ok(clear(own, sized(other.shapes), 4), `${what}: clear of ${other.id}`);
    assert.ok(clear(own, sized(supervisor(o)), 4), `${what}: clear of the supervisor`);
  }
  assert.ok(sizes.size >= 8, `seen at ${sizes.size} sizes`);
});

// A meeting of whoever is named: the first `at` of them have been heard, so the others are the ones to be seen.
const meetingOf = (o, people, units = 2) => {
  const seats = people.map(([model, role], i) => desk(`m${i}`, null, { room: "r", role, model, identity: { handle: `@m${i}`, handle_short: `@m${i}`, model_short: model, cli: "Codex" }, status: "running", activities: [{ kind: "meeting", room: "r", seat: `m${i}`, status: i < people.length - 1 ? "running" : "succeeded" }] }));
  o.draw({ ...chat(...Array.from({ length: units }, (_, i) => desk(`u${i}`)), ...seats), rooms: [{ id: "r", title: "评审", status: "running", round: null, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] });
  return o.el.rooms.querySelector(".room");
};
test("a meeting's table is as deep as everyone in it needs, seen or not, and stays so as people come and go", () => {
  const LONG = "Gemini 4 Hydrogen Extended Preview Edition", o = office(), cut = () => o.el.rooms.querySelector(".table").bench.plan.cut;
  const places = (room) => [...room.querySelectorAll(".seat")].map((seat) => [room.offsetLeft + parseFloat(seat.style.left), room.offsetTop + parseFloat(seat.style.top)]);
  const [short, part] = ["", "工程"].map((role) => [["GPT-5.4", role], ["Opus 4.6", ""], ["Kimi K3", ""]]);
  let room = meetingOf(o, short, 8);
  const thin = cut(), before = places(room), { x, y } = o.seen(room);
  assert.equal(thin.lines, 1, "names of one line and no parts");
  room = meetingOf(o, part, 8);
  const deep = cut();
  assert.equal(deep.lines, 2, "somebody has a part");
  assert.ok(deep.deep > thin.deep && deep.size === thin.size, "a deeper table for the same people");
  places(room).forEach((at, i) => at.forEach((v, k) => near(v, before[i][k], "whoever sits there stays where they were", 0.11)));
  assert.deepEqual([o.seen(room).x, o.seen(room).y], [x, y], "and so does the meeting");
  meetingOf(o, short, 8);
  assert.equal(cut(), deep, "it does not change to and fro");
  // Four or more: three are seen, and the others count as well, so it is the same whoever's turn it is.
  const all = office(), folded = meetingOf(all, [["GPT-5.4", ""], ["Opus 4.6", ""], ["Kimi K3", ""], [LONG, ""]]);
  assert.ok([...folded.querySelectorAll(".seat")].every((seat) => !seat.querySelector(".seat-next").textContent), "nobody seen has a name of two lines");
  assert.equal(all.el.rooms.querySelector(".table").bench.plan.cut.lines, 2);
  // A name of two lines and a part: three, where there is room for them, and every line is written.
  const most = office(), three = meetingOf(most, [[LONG, "工程"], ["Opus 4.6", "体验"]]), at = most.el.rooms.querySelector(".table").bench.plan.cut;
  assert.equal(at.lines, 3);
  assert.equal(three.querySelector(".seat").hasAttribute("data-hide-plate"), false);
  assert.deepEqual([...three.querySelector(".seat").querySelectorAll(".card textPath")].map((line) => Boolean(line.textContent)), [true, true, true]);
});

test("a meeting stands as far from the supervisor whatever its table is like, and the line goes on to its small wheel", () => {
  const at = [[["GPT-5.4", ""]], [["GPT-5.4", "工程"]]].map((people) => {
    const o = office(), room = meetingOf(o, people, 8), { plan } = room.querySelector(".table").bench, strand = o.el.wires.children.at(-1);
    return { edge: room.offsetTop + parseFloat(room.style.getPropertyValue("--ly")) + plan.R, wheel: room.offsetTop + parseFloat(room.style.getPropertyValue("--ly")) + plan.pin[1], spare: plan.spare, strand };
  });
  near(at[0].edge, at[1].edge, "the edge they sit at", 1);
  assert.ok(at[0].spare > 0 && at[0].wheel <= at[1].wheel + 1, "a thinner table has its wheel higher up");
  const ring = office().page.run("ChatSwarm").ring, unit = { parts: [[0, 0, 0, 0, 50]], hook: [0, 60] }, solve = (one) => ring([one], [[0, 0, 0, 0, 100]], { w: 800, h: 600 }, { gap: 20, clear: 30 }).spots[0][1];
  near(solve({ ...unit, hook: [0, 40], spare: 20 }), solve(unit), "it is the kept place of the wheel that says how far", 1e-6);
});

test("what people sit at is drawn by the theme: desks, the supervisor's whatever the host, and a meeting's table", () => {
  const o = office(), people = [["GPT-5.4", "工程"], ["Opus 4.6", ""]];
  const kinds = (node) => new Set([...node.querySelectorAll("path")].map((path) => path.getAttribute("class").split(" ")[0]));
  const OWN = { clockwork: ["plate-top", "plate-top"], tide: ["foam", "foam"], fan: ["fn-top", "fn-table-top"] }, FRONT = { clockwork: ["plate-face", "board"], tide: ["board", "board"], fan: ["fn-apron", "board"] }, FEW = { clockwork: 13, tide: 9, fan: 6 }; // a pillar, a bevel and a screw are each in three metals
  for (const theme of ["clockwork", "tide", "fan", "clockwork", "fan", "tide", "clockwork"]) {
    o.look(theme);
    const room = meetingOf(o, people), own = o.node("u0").querySelector(".l-desk"), bench = room.querySelector(".bench");
    for (const [what, node] of [["a desk", own], ["a table", bench]]) {
      const at = node === own ? 0 : 1;
      assert.ok(kinds(node).has(FRONT[theme][at]) && kinds(node).has(OWN[theme][at]), `${theme}: ${what}`);
      for (const other of Object.keys(OWN)) if (other !== theme) assert.ok(!kinds(node).has(OWN[other][at]), `${theme}: nothing of ${other}'s is left on ${what}`);
      assert.ok(node.querySelectorAll("path").length <= (node === own ? FEW[theme] : 9), `${theme}: ${what} takes few shapes`);
    }
    // Asked again and again it is not drawn anew.
    const [desk1, table1] = [own.children[0], bench.children[0]];
    meetingOf(o, people);
    assert.ok(o.node("u0").querySelector(".l-desk").children[0] === desk1 && room.querySelector(".bench").children[0] === table1, theme);
  }
  // The supervisor has the theme's, whatever the host.
  const desk1 = () => o.el.boss.querySelector(".l-desk"), chair1 = () => o.el.boss.querySelector(".l-chair"), SUITE = { clockwork: ["b-plane", "b-hide"], tide: ["t-slab-top", "t-throne"], fan: ["fn-pad", "fn-chair-pad"] };
  for (const theme of ["clockwork", "tide", "fan"]) {
    const others = Object.keys(SUITE).filter((other) => other !== theme);
    o.look(theme);
    for (const host of ["pi", "someone", "codex"]) {
      o.draw({ ...chat(desk("u0")), host });
      const has = [desk1(), chair1()].map(kinds), what = `${theme}, ${host}`;
      assert.deepEqual([desk1().src, chair1().src], [undefined, undefined], what);
      for (const i of [0, 1]) assert.ok(has[i].has(SUITE[theme][i]) && !others.some((other) => has[i].has(SUITE[other][i])), `${what}: ${SUITE[theme][i]}`);
      assert.ok(desk1().querySelectorAll("path").length > o.node("u0").querySelectorAll(".l-desk path").length, `${what}: with a few things on it`);
    }
  }
  assert.ok(![...o.el.floor.querySelectorAll("img")].some(({ src }) => /office\/(?:boss-)?(?:desk|chair)/.test(src)));
});

test("whatever the host, the supervisor sits at the theme's own desk, each time with the host's laptop", () => {
  const o = office(), SETS = o.page.run("BOSS_SET"), worn = [], { create } = o.context.Laptop;
  o.context.Laptop.create = (lid) => { const node = create(lid); node.laptop.dress = (set) => worn.push(set); return node; };
  assert.equal(new Set(Object.values(SETS)).size, 9);
  const scene = () => o.el.boss.querySelector(".scene"), parts = () => [".l-chair", ".l-desk"].map((name) => { const all = scene().querySelectorAll(name); assert.equal(all.length, 1, `one ${name}`); return all[0]; });
  const check = (host, theme) => {
    const [chair, table] = parts(), set = SETS[host], what = `${host}, ${theme}`;
    assert.ok(scene().children.indexOf(chair) < scene().children.indexOf(scene().querySelector(".front")) && table.parentNode.className === "front", `${what}: the chair behind them and the desk before`);
    assert.equal(scene().querySelectorAll(".front").length, 1);
    const [hide, plane] = { clockwork: [".b-hide", ".b-plane"], tide: [".t-throne", ".t-slab-top"], fan: [".fn-chair-pad", ".fn-pad"] }[theme];
    assert.ok(!chair.src && !table.src && chair.querySelector(hide) && table.querySelector(plane), what);
    assert.equal(worn.at(-1), set, `${what}: their laptop`);
  };
  for (const host of Object.keys(SETS)) {
    o.look("clockwork");
    o.draw({ ...chat(desk("u0")), host }, true);
    check(host, "clockwork");
    for (const theme of ["tide", "fan", "clockwork", "fan", "tide"]) { o.look(theme); check(host, theme); }
    // Another host while in tide.
    o.draw({ ...chat(desk("u0")), host: "someone" });
    assert.ok(parts()[0].querySelector(".t-throne") && parts()[1].querySelector(".t-slab-top") && worn.at(-1) === "", "who has nothing of their own, and no laptop either");
  }
});

test("meeting names balance on concentric arcs, keeping words intact and eliding only the last line", () => {
  const o = office();
  const seats = ["DeepSeek V4", "Gemini 4 Hydrogen " + "Extended ".repeat(8), "W".repeat(60)].map((model, i) => desk(`s${i}`, null, { room: "r", role: i ? "" : "工程", identity: { handle: `@s${i}`, handle_short: `@s${i}`, model_short: model, cli: "Codex" }, model, status: "running" }));
  o.draw({ ...chat(...seats), rooms: [{ id: "r", title: "评审", status: "running", round: null, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
  const names = [...o.el.rooms.querySelectorAll(".seat .seat-nm")];
  assert.equal(names.length, 3);
  const paths = names.map((t) => t.closest(".seat").querySelector(".card path"));
  const lines = [...o.el.rooms.querySelectorAll(".seat .seat-next")];
  assert.equal(lines.length, 3);
  const { R, cut } = o.el.rooms.querySelector(".table").bench.plan;
  const font = o.page.run("SEAT_FONT") * cut.text;
  names.forEach((t, i) => {
    assert.equal(t.getAttribute("href"), "#" + paths[i].getAttribute("id"));
    assert.equal(t.getAttribute("startOffset"), "50%");
    assert.match(paths[i].getAttribute("d"), /^M-.*A.* 0 0 0 /);
    const r = Number(paths[i].getAttribute("d").split("A")[1].split(" ")[0]);
    assert.ok(o.page.run("measureArcPx")(t.textContent, font) <= r * cut.seat / R);
  });
  assert.equal(names[0].textContent, "DeepSeek V4");
  assert.match(names[1].textContent, /^Gemini( 4( Hydrogen( Extended)*)?)?$/);
  assert.match(lines[1].textContent, /…$/);
  assert.equal(lines[0].textContent, "");
  assert.equal(lines[2].textContent, "");
  for (const seat of o.el.rooms.querySelectorAll(".seat")) {
    const arcs = seat.querySelectorAll(".card path");
    const radii = [];
    seat.querySelectorAll(".card textPath").forEach((tp, i) => {
      assert.equal(tp.getAttribute("href"), "#" + arcs[i].getAttribute("id"));
      assert.equal(tp.getAttribute("startOffset"), "50%");
      assert.equal(tp.getAttribute("text-anchor"), "middle");
      if (!tp.textContent || (i === 2 && seat.hasAttribute("data-hide-plate"))) return;
      const r = Number(arcs[i].getAttribute("d").split("A")[1].split(" ")[0]);
      assert.ok(o.page.run("seatWidth")(tp.textContent, font) <= r * cut.seat / R);
      radii.push(r);
    });
    near((radii.at(-1) + radii[0]) / 2, R + (cut.lip + cut.deep) / 2 + 0.3 * font, "in the middle of the front, but for what letters have under their line", 0.01);
    for (let i = 1; i < radii.length; i++) near(radii[i] - radii[i - 1], 12 * cut.text, "one line apart", 0.011);
  }
  assert.match(names[2].textContent, /^W+…$/);
  assert.equal(o.page.run("cutArcModel")("GLM-5.3-Flash-Free", 90, 12, /[ -]/g), "GLM-5.3…");
});

test("meeting line breaks keep hyphens, respect both arc lengths and never change the layout", () => {
  const o = office({ width: 821, height: 754 }), split = o.page.run("seatLines");
  const lines = (model, width, lower = width) => [...split(model, 12, width, width, lower)];
  assert.deepEqual(lines("Gemini 4 Hydrogen", 80), ["Gemini 4", "Hydrogen"]);
  assert.deepEqual(lines("GLM-5.3-Flash-Free", 80), ["GLM-5.3-", "Flash-Free"]);
  assert.deepEqual(lines("GPT-6.3-Astra", 60), ["GPT-6.3-", "Astra"]);
  assert.deepEqual(lines("GPT-6-Luna", 80), ["GPT-6-Luna"]);
  assert.deepEqual(lines("Alpha Beta Gamma", 50, 75), ["Alpha", "Beta Gamma"]);
  const r = talk("r", 3);
  const draw = (model) => {
    const seats = r.seats.map(({ desk: key }) => desk(key, null, { room: "r", role: "工程", identity: { model_short: model } }));
    o.draw({ ...chat(team("a", "b"), desk("c"), desk("d"), desk("e"), ...seats), rooms: [r] });
    return o.el.rooms.querySelector(".table").bench.plan;
  };
  const room = () => o.el.rooms.querySelector(".room"), places = () => [room(), ...room().querySelectorAll(".seat")].flatMap((node) => [parseFloat(node.style.left), parseFloat(node.style.top)]);
  const base = draw("GPT"), wires = lineUp(o), camera = o.orbit.camera(), stood = places();
  // A name of two lines over a part makes the table one line deeper, from below: its wheel hangs lower and its own line is that much shorter.
  for (const [model, lines] of [["GPT-6", 2], ["W".repeat(80), 2], ["GLM-5.3-Flash", 3], ["GLM-5.3-Flash-Free", 3], ["GPT", 3]]) {
    const plan = draw(model);
    assert.equal(plan.cut.lines, lines, model);
    if (lines === base.cut.lines) assert.equal(plan, base);
    assert.equal(lineUp(o).filter((one, i) => one !== wires[i]).length, lines === base.cut.lines ? 0 : 1, `${model}: no line to anyone else changes`);
    places().forEach((v, i) => near(v, stood[i], `${model}: everyone stays where they are`, 0.11));
    assert.deepEqual(o.orbit.camera(), camera);
  }
  assert.equal(o.el.rooms.querySelector(".seat-next").textContent, "", "no old second line");
});

test("back from linear a meeting has its size again, and can be brought to the middle", () => {
  const o = office(), seats = [0, 1, 2].map((i) => desk(`s${i}`, null, { room: "r", status: "running", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: "running" }] }));
  const payload = { ...chat(desk("solo"), ...seats), rooms: [{ id: "r", title: "评审", status: "running", round: null, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] };
  o.draw(payload, true);
  const node = o.el.rooms.querySelector(".room"), size = [node.style.width, node.style.height];
  assert.ok(parseFloat(size[0]) > 400);
  o.orbit.reset();
  assert.equal(node.style.width, "");
  o.orbit.place();
  assert.deepEqual([node.style.width, node.style.height], size);
  o.orbit.follow({ kind: "room", id: "r" });
  assert.equal(o.orbit.camera().view, "focus");
});

test("one loop is all there is besides the figures' own: whoever is at work, slowly and evenly", () => {
  const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = (name) => [...read(name).matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  // The figures (chat.css) keep theirs; in every other style of the page nothing goes on for ever.
  const endless = ["chat.css", "chat-timeline.css", "office-look.css"].flatMap((name) => rules(name).filter(([selector, body]) => /infinite/.test(body) && !/\.fig\b|\.fig-[ab]\b/.test(selector)));
  // But for the three dots of someone who is answering at a meeting, which go on as the figures' own do.
  const dots = endless.findIndex(([selector]) => selector === ":root:not([data-still]) .room:not([data-unseen]) .dots i");
  assert.match(endless.splice(dots, 1)[0][1], /animation: dot 1\.2s/);
  // And the small sign of whoever is at work: a gear in clockwork (12s steps(120)), two rings that go out in tide (4s).
  const sign = endless.findIndex(([selector]) => selector === ':root:root:not([data-still], [data-office-theme="tide"]) .sign[data-live]:not([data-unseen]) svg');
  const [, lap, steps] = /animation: turn (\d+)s var\(--t, 0s\) infinite steps\((\d+)\)/.exec(endless.splice(sign, 1)[0][1]).map(Number);
  assert.ok(lap === 12 && (2 * Math.PI * 7.1) / steps < 0.5, `${lap}s, ${steps} steps`);
  const tideSign = endless.findIndex(([selector]) => selector === ":root:not([data-still]) .sign[data-live]:not([data-unseen]) .wave");
  assert.match(endless.splice(tideSign, 1)[0][1], /animation: ripple 4s calc\(var\(--t, 0s\) \+ var\(--i\) \* -4s\) infinite linear/);
  // And the streaming bubble caret (F2): 1s steps(2, start) infinite, stopped on reduced motion.
  const caret = endless.findIndex(([selector]) => /run-text > \.tail::after/.test(selector));
  assert.match(endless.splice(caret, 1)[0][1], /animation: caret 1s steps\(2, start\) infinite/);
  // And in fan the arc on the ring of a lead or a direct report at work, 11s a round. Nothing of the kind is on a member.
  const sweep = endless.findIndex(([selector]) => selector === ':root:not([data-still]) [data-tone="run"] > .gear .fn-run-sweep');
  assert.match(endless.splice(sweep, 1)[0][1], /animation: turn 11s infinite linear;/);
  // Out of sight it stands still, where it is: that rule has to weigh more than the one that sets it going, which says "running" as well.
  const pause = rules("office-look.css").find(([selector, text]) => /\[data-unseen\].*\.fn-run-sweep$/.test(selector) && /^ ?animation-play-state: paused;? ?$/.test(text))?.[0];
  const weight = (selector) => selector.match(/\[[^\]]*\]|\.[\w-]+|:(?!not)[\w-]+/g).length;
  assert.ok(pause && weight(pause) > weight(':root:not([data-still]) [data-tone="run"] > .gear .fn-run-sweep'), pause);
  // Nothing else of it goes on by itself: tide's water is moved by script (the next test), and seen only where there is some.
  assert.deepEqual(endless.map(([selector]) => selector), []);
  assert.match(read("office-look.css"), /^\.waves \{[^}]*visibility: hidden; \}$/m, "where there is no water nothing is drawn");
  for (const shown of [".gear[data-water] .waves", ".table[data-water] .waves", ".stream[data-water] .sw-tide", ".spout[data-water] .drink"]) assert.ok(read("office-look.css").includes(`${shown} { visibility: visible; }`), shown);
  const look = read("office-look.css");
  assert.deepEqual([...look.matchAll(/@keyframes ([\w-]+)/g)].map(([, name]) => name), ["turn", "ripple"]);
  assert.doesNotMatch(look.split("\n").filter((line) => line.startsWith("@keyframes") && !line.startsWith("@keyframes ripple")).join(), /scale|opacity|steps/);
  assert.match(/@keyframes ripple .*/.exec(look)[0], /^@keyframes ripple \{ 0% \{ transform: scale\(1\); opacity: 0; \}.* 100% \{ transform: scale\(var\(--far\)\); opacity: 0; \} \}$/, "it comes and goes unseen");

  // Who turns: whoever is at work. The supervisor's clock goes by itself, and a meeting's gears rock (office-gears.test.cjs).
  const o = office(), busy = { status: "running" };
  const running = desk("a", { lead: "ui", status: "running", asking: 0 }, busy);
  const room = { id: "r", title: "评审", status: "running", seats: [{ seat: "s", desk: "sat" }, { seat: "t", desk: "said" }], round: null };
  const sat = desk("sat", null, { room: "r", status: "running", activities: [{ kind: "meeting", room: "r", seat: "s", status: "running" }] });
  const said = desk("said", null, { room: "r", activities: [{ kind: "meeting", room: "r", seat: "t", status: "succeeded" }] });
  o.draw({ ...chat(team("ui"), running, desk("solo", null, busy), sat, said), rooms: [room] }, true);
  const worn = (node) => node.children.filter((n) => n.classList.contains("trim")).length;
  const seats = o.el.rooms.querySelectorAll(".seat"), all = () => [o.node("solo"), o.node("ui"), o.el.boss, o.node("a"), o.el.rooms.children[0], ...seats].map(worn);
  assert.deepEqual(all(), [0, 0, 1, 0, 0, 0, 0], "the dial is the supervisor's alone: everyone else in clockwork is a wheel, and a meeting has no walls");
  const dial = o.el.boss.children.find((n) => n.classList.contains("trim"));
  const turns = () => Object.fromEntries([...o.el.floor.querySelectorAll(".gear")].map((el) => [el.parentNode.dataset.key, el.parentNode.gear.on])), rocks = () => o.el.rooms.querySelector(".table").bench.on;
  assert.deepEqual(turns(), { solo: true, ui: true, a: true }, "whoever is at work turns, and what they are in the mesh of");
  assert.equal(rocks(), true);
  assert.deepEqual(seats.map((n) => [n.dataset.mood, n.querySelector(".say").textContent, n.querySelectorAll(".dots i").length]), [["speaking", "作答中", 3], ["idle", "已作答", 0]], "a figure each, in its own mood, and what they say");
  o.draw({ ...chat(team("ui"), sat, said), rooms: [{ ...room, status: "review", pending_review: 2 }] });
  assert.equal(rocks(), false, "answers that wait for the supervisor stop it");
  o.draw(chat(team("ui"), desk("solo", { lead: null, status: "running", asking: 1 }, busy), desk("lost", { lead: null, status: "failed", asking: 0 }, { status: "failed" })));
  assert.deepEqual(turns(), { solo: false, ui: false, lost: false }, "whoever waits, is through or failed stands still");
  o.draw(chat(team("ui"), desk("solo")));
  assert.deepEqual([worn(o.el.boss), o.el.boss.children.includes(dial)], [1, true], "the dial stays as it is");
  for (const name of ["tide", "fan", "clockwork"]) {
    const before = o.el.boss.children.find((n) => n.classList.contains("trim"));
    o.look(name);
    assert.deepEqual([worn(o.el.boss), o.el.boss.children.includes(before)], [1, false], `${name} puts its own dial in the place of the other's`);
  }
});

test("in tide the sea goes round only where someone is at work, slowly and evenly, by what the compositor does alone", () => {
  const o = office({ theme: "tide", motion: true }), busy = { status: "running" }, play = o.runs, cancelled = new Set();
  const proto = Object.getPrototypeOf(o.page.document.body), { animate } = proto;
  proto.animate = function (...all) { const run = animate.apply(this, all); run.cancel = () => cancelled.add(run); return run; };
  // What goes on for ever: [what it is, whose, ms], once each.
  const endless = () => play.filter((run) => !cancelled.has(run) && run.timing.iterations === Infinity).map(({ node, timing }) => {
    const host = node.closest(".desk, .strand"), what = ["swells", "td-moon", "td-surge", "td-gone", "td-come", "td-light", "td-swell"].find((name) => node.classList.contains(name));
    return `${what || (host ? "stream" : "?")} ${host?.dataset.key || ""} ${timing.duration}`;
  }).sort();
  const island = ["td-come", "td-gone", "td-light", "td-light", "td-moon", "td-surge", "td-swell", "td-swell"], names = () => endless().filter((one) => one.startsWith("td-")).map((one) => one.split(" ")[0]), rest = () => endless().filter((one) => !one.startsWith("td-"));
  const people = (a, solo, asking = 0) => [...team("ui"), desk("a", { lead: "ui", status: a, asking }, { status: a }), desk("solo", null, { status: solo })];
  o.draw({ ...chat(...people("idle", "idle")), boss: { working: false } }, true);
  assert.deepEqual(rest(), [], "nobody is at work, and nothing moves");
  o.draw(chat(...people("running", "running")));
  const arrive = () => o.page.run("OfficeGears").refresh(); // everyone is where they were going, and the water with them
  arrive();
  // The lead has water for the sake of their member, but is not at work: it stands still round them and only passes by.
  assert.deepEqual(rest().filter((one) => one.startsWith("swells")), ["swells a 18000", "swells solo 18000"]);
  assert.equal(o.node("ui").gear.el.hasAttribute("data-lull") && o.node("ui").gear.el.hasAttribute("data-water"), true);
  assert.deepEqual(rest().filter((one) => one.startsWith("stream")).map((one) => one.split(" ").at(-1)), ["2600", "2600"], "and it runs down to either of them");
  o.draw(chat(...people("idle", "idle")));
  arrive();
  assert.deepEqual(rest(), [], "and when they are through it stands");
  o.draw(chat(...people("running", "idle", 1)));
  arrive();
  assert.deepEqual(rest(), [], "as it does round whoever asks");
  assert.deepEqual([o.node("a").gear.el.hasAttribute("data-water"), o.node("a").gear.el.hasAttribute("data-lull")], [true, true]);
  // The supervisor's sea goes by what they are at themselves.
  assert.deepEqual(names(), []);
  o.el.boss.dataset.mood = "working";
  o.page.run("OfficeLook").tell();
  assert.deepEqual(names(), island);
  for (const { frames } of play) for (const frame of Array.isArray(frames) ? frames : [frames]) for (const key of Object.keys(frame)) assert.ok(["transform", "opacity", "offset", "easing"].includes(key), key);
});

test("gilt, rubies and blue are for the movement and what people sit at, and clockwork comes in one strength", () => {
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  // No state, line or wheel has any of them. `--stone`: what a pivot turns in; the gradients (.s-) are for those parts.
  const own = /^(?:\.s-(?:gold|jewel)(?:-\w+)?|(?::root\[data-theme="light"\] )?\.gold-(?:hi|lo)|\.l-desk \.pillar(?:\.far|-shine)?|:is\(\.l-desk, \.l-chair\) \.b-[\w-]+|\.mv-[\w-]+(?:\.\w+)?)$/, has = [];
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) for (const one of body.split(";").map((text) => text.trim())) if (!one.startsWith("--") && /var\(--(?:gold|stone|mv-gilt|mv-ruby|mv-hand|mv-hair|mv-spring|td-[\w-]+)\b/.test(one)) has.push([selector.trim(), one]);
  assert.ok(has.length > 20);
  for (const [selector, one] of has) assert.match(selector, /var\(--td-/.test(one) ? /^(?:\.boss-zone:not\(\[data-mood="working"\]\) )?\.td-[\w-]+(?:\.\w+)?(?: path)?$/ : own, one); // what the supervisor's island is made of is as much its own
  // A jewel is where something turns in it, and nowhere for show: two in a setting in the movement, and one in a meeting's small wheel.
  const o = office();
  o.draw({ ...chat(team("ui", "a"), desk("solo")), rooms: [talk("r", 2)] }, true);
  assert.deepEqual([o.el.boss.querySelectorAll(".mv-chaton").map((n) => n.closest(".mv-part").className), o.el.floor.querySelectorAll(".chaton").map((n) => Boolean(n.closest(".pinion .arbor")))], [["mv-part mv-planet", "mv-part mv-bridge"], [true]]);
  assert.equal(o.el.boss.querySelectorAll(".l-desk .mv-ruby").length, 1, "on the desk the one of the balance under glass");
  // And one scale: twelve hours and the minutes between them, all ending on one ring, and no chain but between two wheels.
  const minutes = o.el.boss.querySelector(".mv-minutes").getAttribute("d"), hours = o.el.boss.querySelectorAll(".gold-hi, .gold-lo").map((n) => n.getAttribute("d")).join(""), ends = (d) => new Set([...d.matchAll(/(-?[\d.]+) (-?[\d.]+)/g)].map(([, x, y]) => Math.round(Math.hypot(x, y)))), far = (d) => Math.max(...ends(d));
  assert.deepEqual([(minutes.match(/M/g) || []).length, (hours.match(/M/g) || []).length, far(minutes), far(hours)], [48, 24, 265, 265]);
  assert.ok(o.el.floor.querySelectorAll(".chain").every((n) => n.parentNode.classList.contains("strand")));
  for (const name of ["appearance.js", "general-settings.js", "chat.js", "office-look.js", "office-look.css", "preview.js"]) assert.doesNotMatch(readFileSync(`${__dirname}/../${name}`, "utf8"), /officeTone|office-tone/, name);
});

test("in a wheel model+effort sit on the top inner arc a name of its own stands clear of soles and rim, and the boss status sits close under the desk", () => {
  const { page } = office(), [RINGS, PLATES, inPlate, fitArcMeta, underSoles] = ["RING", "PLATES", "inPlate", "fitArcMeta", "underSoles"].map((name) => page.run(name)), G = page.run("OfficeGears");
  const rim = { lead: G.wheel(G.TEETH.lead).root - G.RIM, boss: RINGS.boss - 3.5 };
  // As it was in tide's plain rings, when they had a layout of their own (385f653e): how far under the desk the name began, and the figure.
  const plain = { lead: { scene: { 1.3: 258.82, 1.6: 255.29, 2.2: 247.9 } }, boss: { under: -3.71, scene: { 1.3: 428.13, 1.6: 425.27, 2.2: 419.39 } } };
  for (const who of ["lead", "boss"]) for (const u of [1.3, 1.6, 2.2]) {
    const R = RINGS[who], at = inPlate(R, u, PLATES[who]), was = plain[who], what = `${who} at ${u}`;
    assert.ok(at.scene >= 0.98 * was.scene[u], `${what}: the figure is as large: ${at.scene} ${was.scene[u]}`);
    if (who === "boss") assert.ok(at.name - at.top - at.foot < was.under - 1.6, `${what}: closer than in a plain ring`);
    // [the ink of a line in units of its text: from, to], [how wide each line is]
    const lines = who === "boss" ? PLATES.boss.rows.map((_, i) => at[`line${i + 1}`]) : [4 * 13 * u];
    let y = (who === "boss" ? at.name : underSoles("潮汐重画", u, at, "", (s) => [...s].length * 13 * u).top) - R;
    if (who === "lead") {
      const soles = at.top + 0.668 * at.scene - R, over = y + 1.2 * u - soles, under = rim.lead - (y + 13.1 * u);
      assert.ok(over >= 3.5 * u, `${what}: ${over.toFixed(1)} of air between the soles and the name`);
      assert.ok(over < under && over > 0.3 * (over + under), `${what}: a little above the middle of what is left: ${over.toFixed(1)} over, ${under.toFixed(1)} under`);
    }
    lines.forEach((wide, i) => {
      y += (who === "boss" ? PLATES.boss.rows[i] : 14.2) * u;
      assert.ok(Math.hypot(wide / 2, y - 2 * u) <= rim[who] - (who === "boss" ? 7 : 2 * u), `${what}: line ${i + 1} keeps clear of the rim at its widest`);
      if (who === "boss") assert.ok(wide >= [7.5, 4.5][i] * 10 * u, `${what}: and has room: ${wide}`);
    });
  }
  // The rim says model · effort · fast. Where that is too long fast goes first, then the end of the model, and never the effort.
  const width = page.run("seatWidth");
  assert.equal(fitArcMeta("Opus 5.6", "xhigh · fast", 400, 12), "Opus 5.6 · xhigh · fast");
  assert.equal(fitArcMeta("Opus 5.6", "xhigh · fast", 125, 12), "Opus 5.6 · xhigh");
  assert.equal(fitArcMeta("Gemini 4 Neon", "medium", 155, 12), "Gemini 4… · medium");
  assert.equal(fitArcMeta("Gemini 4 Neon", "medium · fast", 155, 12), "Gemini 4… · medium");
  assert.equal(fitArcMeta("Gemini 3.1 Pro Preview", "", 130, 12), "Gemini 3.1 Pro…");
  // It ends at a word. Where there is only one, or what would be left is too little to tell which model it is, it ends at a letter.
  const roomFor = (text) => width(text, 12) + 0.01;
  for (const [model, room, said] of [["DeepSeek V4 Terminus Pro Preview", "DeepSeek V4 Terminus P…", "DeepSeek V4 Terminus…"], ["Qwen3 Coder 480b A35b Instruct", "Qwen3 Coder 480b A35…", "Qwen3 Coder 480b…"], ["claude-opus-5.6-thinking-extended", "claude-opus-5.6-thinkin…", "claude-opus-5.6…"],
    ["Supercalifragilisticexpialidocious", "Supercalifragilist…", "Supercalifragilist…"], ["claude-opus-5.6-thinking-extended", "claude-op…", "claude-op…"], ["Ox Extraordinarily-long", "Ox Extraordin…", "Ox Extraordin…"]])
    assert.equal(fitArcMeta(model, "xhigh", roomFor(`${room} · xhigh`), 12), `${said} · xhigh`);
  assert.equal(fitArcMeta("Opus 5.6", "fast", 60, 12), "Opus 5.6");
  assert.equal(fitArcMeta("Opus 5.6", "medium", 1, 12), "", "not even the effort");
  for (const [model, effort] of [["Opus 5.6", "xhigh · fast"], ["GPT-6.3-Astra", "medium"], ["Gemini 3.1 Pro Preview", "high"], ["W".repeat(60), "low"]]) for (let most = 90; most < 260; most += 3) {
    const shown = fitArcMeta(model, effort, most, 12), [said, level] = shown.split(" · ");
    assert.ok(width(shown, 12) <= most, `"${shown}" is not cut off at its ends on ${most}`);
    assert.equal(level, effort.split(" · ")[0], `"${shown}" has all of the effort`);
    assert.ok(said === model || (said.endsWith("…") && model.startsWith(said.slice(0, -1))), shown);
    assert.ok(!/\d\.?…$/.test(said) || /[ -]/.test(model[said.length - 1]), `"${shown}" is not another version's name`);
  }
  for (const [kind, u] of [["lead", 2.4], ["boss", 3.5]]) {
    const arc = page.run("arcFrame")(kind), sync = page.run("syncArc");
    const says = (model, effort, size) => { Object.assign(arc, { model, effort }); sync([arc], size); return arc.tp.textContent; };
    assert.equal(says("Opus 5.6", "high · fast", 1), "Opus 5.6 · high · fast");
    assert.match(says("Gemini 4 Hydrogen Extended", "medium · fast", u), /^Gemini.*… · medium$/, kind);
    assert.match(says("W".repeat(50), "low", u), /^W+… · low$/, kind);
    assert.match(says("W".repeat(50), "", u), /^W+…$/, kind);
    assert.equal(says("Opus 5.6", "", u), "Opus 5.6");
    assert.equal(says("", "", u), "");
    assert.equal(arc.node.hasAttribute("data-empty"), true);
    assert.equal(arc.node.querySelectorAll("text").length, 1);
    assert.equal(arc.tp.hasAttribute("textLength"), false, "in its own letters");
  }
  // On an ordinary floor these are there in full at any size of the text: as wide as Chromium and WebKit have them at the largest.
  const [ARC_SPEC, arcRadius, arcReach] = ["ARC_SPEC", "arcRadius", "arcReach"].map((name) => page.run(name));
  for (const [name, wide] of [["Opus 5.6 · low", 177.7], ["GPT-6.3-Astra · medium", 304.8], ["Gemini 4 Neon · medium", 304.4]]) for (const kind of ["", "lead", "review", "pro"])
    assert.ok(wide <= 2 * arcRadius("lead", 2.35, kind) * arcReach("lead", 2.35), `${name} on the rim of ${kind || "a direct report"}`);
  // And whatever is there ends before the mark at three or nine o'clock and the ground around it (chat.css: 16 units and 2).
  assert.match(readFileSync(`${__dirname}/../chat.css`, "utf8"), /\.stage \.desk > \.say, \.stage \.pod \.pod-ask \{ --size: calc\(16 \* var\(--u\)\);[^}]*box-shadow: 0 0 0 calc\(2 \* var\(--u\)\) var\(--bg\)/);
  for (let u = 1; u <= 3.5; u += 0.05) for (const kind of ["", "lead", "review", "pro"]) {
    const reach = arcReach("lead", u), base = arcRadius("lead", u, kind), at = Math.PI / 2 + 0.06, { R } = ARC_SPEC.lead;
    for (const r of [base, base + 9.24 * u]) assert.ok(Math.hypot(R * Math.sin(at) - r * Math.sin(reach), -R * Math.cos(at) + r * Math.cos(reach)) >= 10 * u, `${kind} at ${u.toFixed(2)}`);
  }
  // Each wheel says its own, however long another's is.
  const mixed = office(), wheel = (key, model, effort) => desk(key, null, { role: "工作区交付验收", identity: { provider: "claude", model, model_short: model }, effort });
  const says = (key) => mixed.node(key).querySelector(".arc-meta textPath").textContent;
  mixed.draw(chat(wheel("opus", "Opus 5.6", "high"), wheel("long", "W".repeat(60), "medium"), wheel("bare", "Opus 5.6", "")), true);
  assert.equal(says("opus"), "Opus 5.6 · high");
  assert.match(says("long"), /^W+… · medium$/);
  assert.equal(says("bare"), "Opus 5.6");
  assert.equal(mixed.el.floor.querySelector(".desk-effort"), null, "the effort is on the rim and nowhere else");
  assert.doesNotMatch(readFileSync(`${__dirname}/../chat.css`, "utf8"), /desk-effort/);
  // Static .arc-meta mounts on boss and full layer-2 desks (never inside rotating .gear b), while linear/aria keep full info.
  const o = office(), some = (effort) => desk(`d${effort}`, null, { role: "编排卡点", identity: { provider: "deepseek", model: "m", model_short: "DeepSeek V4" }, effort });
  o.draw(chat(some("xhigh"), some("")), true);
  assert.equal(o.node("dxhigh").querySelector(".arc-meta textPath").textContent, "DeepSeek V4 · xhigh");
  assert.equal(o.node("d").querySelector(".arc-meta textPath").textContent, "DeepSeek V4");
  assert.equal(o.node("dxhigh").querySelector(".gear .arc-meta"), null, "arc text is outside the rotating gear");
  // The supervisor's own arc has model + effort, and their aria-label announces them.
  const said = (model, effort) => { o.draw({ ...chat(some("xhigh")), host: "claude", messages: [{ id: "p", kind: "prompt", time: at, speaker: { role: "manager", provider: "claude", model, effort } }] }); const { arc } = o.state.bossRec; return [arc.model, arc.effort, /Opus 4\.6( · high)?，/.exec(o.el.boss.getAttribute("aria-label"))?.[0]]; };
  assert.deepEqual(said("claude-opus-4-6", "high"), ["Opus 4.6", "high", "Opus 4.6 · high，"]);
  assert.deepEqual(said("claude-opus-4-6", ""), ["Opus 4.6", "", "Opus 4.6，"]);
});

test("the theme moves nobody: every place, size and text is the same in all of them, also when it changes under way", () => {
  const vars = ["name", "top", "scene", "foot", "line1", "line2", "u", "tu", "su", "au", "R", "face"];
  const placed = (o) => [[o.el.floor, o.el.boss].map((node) => vars.map((name) => node.style.getPropertyValue(`--${name}`))), o.el.floor.querySelectorAll(".desk, .room, .seat, .pod, .pod-more, .bench").map((n) => [n.dataset.key, n.style.left, n.style.top, n.style.width, n.style.height, n.style.getPropertyValue("--name"), n.style.getPropertyValue("--lift"), n.textContent]), o.el.floor.querySelectorAll(".hit path, .arc-meta path").map((n) => n.getAttribute("d")), lineUp(o).map((one) => one.replace(/^[^,]*,/, "")), o.orbit.camera().k];
  const people = () => ({ ...chat(team("ui", ...Array.from({ length: 9 }, (_, i) => `w${i}`)), desk("solo"), team("two", "x")), rooms: [talk("r", 5)] });
  const fresh = Object.fromEntries(["clockwork", "tide", "fan"].map((theme) => { const o = office({ theme }); o.draw(people(), true); return [theme, placed(o)]; }));
  assert.ok(fresh.clockwork[1].length > 12);
  for (const theme of ["tide", "fan"]) assert.deepEqual(fresh[theme], fresh.clockwork, theme);
  const made = { clockwork: ".cog, .round", tide: ".edge, .shore, .drop", fan: ".fn-ring, .fn-slice-body, .fn-table-arc, .fn-roller" };
  const o = office({ theme: "clockwork" }), rims = () => o.el.floor.querySelectorAll(".gear b, .rack b, .pinion b").map((b) => Object.keys(made).filter((theme) => b.querySelectorAll(made[theme]).length));
  o.draw(people(), true);
  const nodes = o.el.floor.querySelectorAll(".gear, .table, .bench");
  for (const theme of ["tide", "fan", "clockwork", "fan", "tide"]) {
    o.look(theme);
    assert.ok(rims().length > 8 && rims().every((of) => of.join() === theme), `${theme}: every rim is made of it at once, and of nothing else`);
    assert.deepEqual(o.el.floor.querySelectorAll(".gear, .table, .bench"), nodes, `${theme}: and nobody's is another`);
    o.draw();
    assert.deepEqual(placed(o), fresh.clockwork, theme);
  }
});

test("the moon on tide's dial is the one in the sky, and the dial has tonight's", () => {
  const o = office({ theme: "tide" }), { moon, tell } = o.page.run("OfficeLook"), at = (time) => moon(Date.parse(time));
  // New and full moons as published (UTC), among them those of four eclipses.
  for (const time of ["2000-01-06T18:14Z", "2024-04-08T18:21Z", "2025-09-21T19:54Z", "2026-08-12T17:37Z", "2027-08-02T10:05Z"]) assert.ok(Math.min(at(time), 1 - at(time)) < 1 / 360, `${time}: new, ${(at(time) * 360).toFixed(2)} degrees`);
  for (const time of ["2024-03-25T07:00Z", "2025-03-14T06:55Z", "2025-09-07T18:09Z", "2026-08-28T04:18Z"]) assert.ok(Math.abs(at(time) - 0.5) < 1 / 360, `${time}: full, ${(at(time) * 360).toFixed(2)} degrees`);
  // It goes on evenly enough to have a place of its own every night, all the way round.
  const nights = Array.from({ length: 30 }, (_, i) => at(new Date(Date.parse("2026-08-12T18:00Z") + i * 864e5)));
  nights.slice(1).forEach((p, i) => { const by = (p - nights[i] + 1) % 1; assert.ok(by > 0.028 && by < 0.044, `${i}: ${by}`); });
  // Over the island: one, as it is tonight, and told again on another night it has moved on. A day is one of thirty shapes.
  const RealDate = o.context.Date ?? Date;
  let now = 0;
  o.context.Date = class extends RealDate { constructor(...all) { super(...(all.length ? all : [now])); } static now() { return now; } };
  const NEW = Date.parse("2026-08-12T17:37Z"), night = (i) => NEW + i * 29.530588853 * 864e5 / 30;
  now = night(0);
  o.draw(chat(desk("solo")), true);
  const dial = o.el.boss.querySelector(".trim"), on = (i) => { now = night(i); tell(); return { at: dial.moon, dark: dial.querySelector(".td-moon-dark").getAttribute("d"), surge: dial.querySelector(".td-surge").style.transform }; };
  assert.deepEqual([dial.querySelectorAll(".td-moon").length, dial.querySelectorAll(".td-moon-body").length], [1, 1]);
  // What is dark is all of it but for the lit part. Waxing it is lit on the right, waning on the left; a half moon's inner edge is straight, a full one's is the other half.
  const whole = /^M11 0A11 11 0 1 1 -11 0A11 11 0 1 1 11 0Z/, lit = (i) => { const { dark } = on(i); assert.match(dark, whole); return /^M0 -\S+?A\S+ \S+ 0 0 ([01]) 0 \S+?A(\S+) (\S+) 0 0 ([01]) 0/.exec(dark.replace(whole, "")).slice(1).map(Number); };
  assert.deepEqual([on(0).at, on(0).dark.replace(whole, "")], [0, ""], "a new moon is all dark");
  const nightly = Array.from({ length: 30 }, (_, i) => on(i).at);
  assert.ok(nightly.every((at, i) => Math.min(Math.abs(at - i), 30 - Math.abs(at - i)) <= 1) && new Set(nightly).size >= 27, nightly.join());
  assert.deepEqual([3, 12, 18, 27].map((i) => { const [side, , , inner] = lit(i); return [side, inner]; }), [[1, 0], [1, 1], [0, 0], [0, 1]], "crescent, gibbous, gibbous, crescent");
  const full = nightly.indexOf(15), half = [7, 8].find((i) => lit(i)[1] < 0.12 * lit(i)[2]);
  assert.ok(Math.abs(lit(full)[1] - lit(full)[2]) < 0.01 && half);
  // And the sea follows it: it goes furthest at new and full moon, and least halfway between.
  const far = (i) => Math.hypot(...[...on(i).surge.matchAll(/(-?[\d.]+)%/g)].map(([, v]) => Number(v)));
  assert.ok(far(half) > 0 && Math.min(far(0), far(full)) > 1.15 * far(half), [far(0), far(half), far(full)].join());
});

test("clockwork stands on the office's own canvas, and a small wheel is open to it", () => {
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/^:root:root(?!\S*tide)/.test(selector.trim())) assert.doesNotMatch(body, /--(bg|fill|fill-strong|line|line-strong|ink|muted|faint|run|bad|ask|ask-text):/, selector);
  assert.match(css, /\.floor \.worker \.finished-face \.head \{ background-color: var\(--bg\); \}/);
});

test("what a lead and a member say touches no wheel; between the supervisor and a lead it goes along the chain", () => {
  const o = office({ motion: true }), busy = { status: "running" };
  o.draw(chat(team("ui", "w"), desk("w", { lead: "ui", status: "running", asking: 0 }, busy)), true);
  const lead = o.node("ui"), member = o.node("w"), pod = lead.closest(".pod"), drawn = () => [lead, member].map((n) => n.gear.b.querySelectorAll("path").length);
  o.runs.length = 0;
  for (const kind of ["dispatch", "return", "forward", "ask", "failed"]) for (const [from, to] of [[lead, member], [member, lead]]) o.orbit.carry(kind, from, to, 0);
  assert.deepEqual([o.runs.length, drawn()], [0, [1, 1]]);
  o.orbit.carry("dispatch", o.el.boss, pod, 0);
  assert.ok(o.runs.length > 0 && o.runs.every(({ node }) => node.closest(".chain")));
});

test("what colours a wheel's teeth by state or under the pointer leaves the water at a table alone", () => {
  // The bed under it is as wide as the water: with a line's colour it is a solid band.
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, , body]) => /stroke:/.test(body)).flatMap(([, selector]) => selector.replace(/\([^()]*(?:\([^()]*\)[^()]*)*\)/g, (all) => all.replaceAll(",", "\0")).split(",").map((one) => one.replaceAll("\0", ",").trim()));
  const teeth = rules.filter((one) => /\.table\b/.test(one) && !/^\.table(?:\[data-[\w-]+\])* \.(?:shore|waves|sw-pool|drop)\b/.test(one) && !/\.pinion/.test(one));
  assert.equal(teeth.length, 3, teeth.join("\n"));
  for (const one of teeth) assert.match(one, / \.cog$/, one);
  // And no part of tide's table is such a tooth.
  const o = office({ theme: "tide" });
  o.draw({ ...chat(desk("solo")), rooms: [talk("r", 2)] }, true);
  const table = o.el.rooms.querySelector(".table");
  assert.deepEqual([table.querySelectorAll(".cog").length, table.querySelectorAll(".shore path").length > 2], [0, true]);
  // The float under it has a seal off its middle, so that it is seen to roll, and the light on it stays where it is.
  const [float] = table.querySelectorAll(".pinion"), b = float.children.find((n) => n.tagName.toLowerCase() === "b"), all = (node, one) => node.querySelectorAll(one).length;
  assert.deepEqual([all(b, ".drop"), all(b, ".seal"), all(b, ".shine"), all(float, ".shine")], [1, 2, 0, 1]);
  assert.match(b.querySelector(".arbor").getAttribute("transform"), /^translate\(0 -\d+\)$/);
  o.look("clockwork");
  assert.ok(o.el.rooms.querySelector(".table").querySelectorAll(".cog").length >= 2);
  // Nor of fan's, where the line is an arc of its own beside the bed.
  o.look("fan");
  const arc = o.el.rooms.querySelector(".table");
  assert.deepEqual([".cog", ".fn-table-bed path", ".fn-table-arc path", ".fn-roller"].map((one) => arc.querySelectorAll(one).length), [0, 1, 1, 1]);
});

test("a state gives way to the next by one short fade", () => {
  // Someone's rim changes its colour, and stays the same rim.
  const as = (status, asking = 0) => chat(desk("solo", { lead: null, status: "succeeded", asking }, { status }), desk("other")), css = readFileSync(`${__dirname}/../office-look.css`, "utf8");
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ motion: true, theme });
    o.draw(as("running"), true);
    const { gear } = o.node("solo"), [rim] = gear.b.children;
    for (const next of [as("running", 1), as("running"), as("idle")]) { o.draw(next); assert.ok(gear && o.node("solo").gear === gear && gear.b.children[0] === rim, theme); }
  }
  const [, fill, stroke] = /:is\(\.gear, \.rack, \.pinion\) \.cog \{[^}]*transition: fill (\d+)ms ease-out, stroke (\d+)ms/.exec(css).map(Number);
  assert.ok(fill <= 250 && stroke <= 250);
  // Tide's ground dries or gets wet as slowly as its rings used to go; what is on it comes and goes as water does (office-gears.test.cjs).
  const [, sand, mark] = /^\.ground path, \.ground \.edge \{[^}]*transition: fill (\d+)ms ease-out, stroke (\d+)ms ease-out; \}$/m.exec(css).map(Number);
  assert.ok(sand <= 400 && mark <= 400);
  for (const [part, prop] of [[".gear .fn-ring", "stroke"], [".gear-outline .fn-slice-body", "fill"], [".gear-outline .fn-slice-arc", "stroke"], [".fn-state-ring", "stroke"]]) {
    const line = css.split("\n").find((one) => one.startsWith(`${part} {`));
    assert.ok(Number(new RegExp(`transition:[^}]*\\b${prop} (\\d+)ms ease-out`).exec(line)[1]) <= 250, `fan: ${part}`);
  }
  // Only what is tide's alone may take longer than that.
  const TIDE = /data-office-theme="tide"|\.(?:ground|stream|waves|swells?|drop|pond|spout|sw-[\w-]+|td-[\w-]+|t-[\w-]+)\b/;
  for (const [, selector, body] of css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) for (const [, prop, ms] of body.matchAll(/(?<![-\w])(fill|stroke|color|background-color) (\d+)ms/g)) assert.ok(ms <= 250 || (ms <= 400 && TIDE.test(selector)), `${selector.trim()}: ${prop} ${ms}ms`);
});

test("nothing drawn on the canvas has a style attribute, which the tray's own policy (data.rs, CSP) would throw away", () => {
  for (const theme of ["clockwork", "tide", "fan"]) for (const host of ["claude", "someone"]) {
    const o = office({ theme });
    o.draw({ ...chat(team("ui", "a"), desk("solo", null, { status: "running" })), rooms: [talk("r", 5)], host }, true);
    const all = [...o.el.floor.querySelectorAll("*"), ...o.page.document.body.querySelectorAll(".paint *")];
    assert.ok(all.length > 200);
    assert.deepEqual(all.filter((node) => node.hasAttribute("style")).map((node) => node.getAttribute("class")), [], `${theme}, ${host}`);
  }
});

test("envelopes and lines share the world's coordinates, and linear keeps nothing of the canvas", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), desk("solo")), true);
  o.fire(o.node("ui"), "click");
  const routes = o.page.run("routes");
  const before = [...routes.values()].map((r) => r.d);
  assert.equal(before.length, 3, "to the team, to its member and to the direct report");
  o.button("in");
  o.drag(o.el.office, 50, 50);
  assert.deepEqual([...o.page.run("routes").values()].map((r) => r.d), before, "the camera moves the world, never the routes in it");
  assert.match(o.el.floor.style.transform, /^translate3d\(.+px, .+px, 0\) scale\(.+\)$/);
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  assert.equal(o.el.floor.style.transform, "");
  for (const node of [o.el.boss, ...o.el.floor.querySelectorAll(".pod, .desk")]) assert.deepEqual(["left", "top", "width", "height", "transform"].map((name) => node.style[name] || ""), ["", "", "", "", ""], node.className);
  assert.equal(o.el.office.classList.contains("stage"), false);
  assert.equal(o.el.wires.children.length, 0);
  assert.equal(o.fire(o.el.office, "wheel", { deltaX: 0, deltaY: 90, deltaMode: 0 }).defaultPrevented, false, "linear scrolls like a page");
  orbit.onclick();
  assert.equal(o.orbit.camera().view, "all");
  assert.equal(o.el.office.classList.contains("stage"), true);
});

test("rings say state by colour alone, no word for it on either level; the model stands in a lead's ring and never on a member", () => {
  const o = office();
  o.draw(chat(team("ui"), desk("ask", { lead: "ui", status: "running", asking: 1 }, { status: "running" }),
    desk("pro", { lead: "ui", status: "succeeded", asking: 0 }, { bot: "artist" }), desk("bad", { lead: "ui", status: "failed", asking: 0 }, { status: "failed" }), desk("soloBad", null, { status: "failed" })), true);
  for (const key of ["ui", "ask", "pro", "bad", "soloBad"]) assert.equal(o.node(key).querySelector(".row-state"), null, key);
  assert.deepEqual(["ask", "pro", "bad", "soloBad"].map((key) => o.node(key).dataset.tone), ["ask", "done", "done", "bad"]);
  assert.match(o.node("pro").getAttribute("aria-label"), /已完成/, "it is read out all the same");
  // Without a name of its own a team says so there, and has its model on the rim like everyone; a member shows nothing.
  o.draw(chat(team("ui"), [desk("a", { lead: "ui", status: "succeeded", asking: 0 }, { role: null })], [desk("anon", { lead: null, status: "succeeded", asking: 0 }, { role: null }), desk("w", { lead: "anon", status: "succeeded", asking: 0 })]), true);
  assert.deepEqual([o.pod("ui").querySelector(".pod-name").textContent, o.pod("anon").querySelector(".pod-name").textContent, o.node("a").querySelector(".role").textContent], ["职责 ui", "未命名", ""]);
  assert.deepEqual([o.node("ui").dataset.named, o.node("anon").dataset.named], ["", undefined]);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  assert.ok(!rules.some(([selector, body]) => /finished-face\S*::(after|before)/.test(selector) && /content: "[^"]/.test(body)), "nothing is written onto a member's face");
  assert.ok(!rules.some(([selector, body]) => /voice-person\.boss::(after|before)/.test(selector) && /content/.test(body)), "nor onto the supervisor's");
  const rule = (one) => rules.find(([selector]) => selector === one)?.[1];
  assert.ok(!rules.some(([selector]) => /finished-face\S*::(after|before)/.test(selector)), "and nothing shades it");
  assert.equal(rule(".stage > .floor .worker .nm").trim(), "display: none;");
  assert.equal(rule(".stage > .floor .desk:not(.compact) .nm").trim(), "display: none;", "nor does a wheel say its model under the desk, named or not");
  assert.equal(o.node("a").querySelector(".arc-meta"), null, "a member never mounts an upper arc label");
  assert.ok(o.node("ui").querySelector(".arc-meta"), "a lead mounts its model+effort on the upper arc");
  assert.ok(!rules.some(([selector, body]) => /\[data-compact-text\].*\.arc-meta/.test(selector) && /display: none/.test(body)), "compact mode keeps arc model labels visible per disc rather than blanket-hiding them");
  assert.ok(rules.some(([selector, body]) => /\.arc-meta\[data-empty\]/.test(selector) && /display: none/.test(body)), "individual disc hides its own arc only when empty");
  assert.equal(rule(".stage .worker .desk-tags").trim(), "display: none;");
  // A member's own name is one line at one height, under the chin (underChin).
  assert.match(rule(".stage .worker .label"), /left: 0; right: 0; bottom: calc\(50% - 31\.5px\);/);
  assert.match(rule(".stage .worker .role:not(:empty)"), /padding: 0;[^}]*white-space: pre; font-size: var\(--text-xs\); line-height: 13px;/);
  // In the corner's list a lead's mark stands beside the name.
  assert.match(rules.find(([selector]) => selector === ".corner .desk:not(.worker) .desk-tags")[1], /position: static/);
  // In a ring every line has its own place, worked out with the ring (inPlate).
  const at = (selector, name) => rules.filter(([one]) => one === selector).some(([, body]) => body.includes(`top: ${name};`) || body.includes(`top: calc(${name.replace(/^calc\((.*)\)$/, "$1")} + var(--lift, 0px));`));
  for (const [selector, name] of [[".stage :is(.desk:not(.compact), .boss-zone) .scene", "var(--top)"],
    [".stage .desk:not(.compact) .role:not(:empty)", "var(--name)"], [".stage .pod-toggle", "var(--name)"], [".stage .boss-zone .label", "var(--name)"]]) assert.ok(at(selector, name), selector);
  assert.deepEqual([o.el.floor, o.el.boss].map((node) => ["--top", "--foot", "--name"].every((name) => node.style.getPropertyValue(name) !== "")), [true, true]);
  // Over a figure stands nothing but a small mark, and only where someone is needed: a question, or a lead/direct failure (not a member failure).
  assert.deepEqual(["ui", "ask", "pro", "bad", "soloBad"].map((key) => { o.draw(chat(team("ui"), desk("ask", { lead: "ui", status: "running", asking: 1 }, { status: "running" }), desk("pro", { lead: "ui", status: "succeeded", asking: 0 }), desk("bad", { lead: "ui", status: "failed", asking: 0 }, { status: "failed" }), desk("soloBad", null, { status: "failed" }))); return o.node(key).querySelector(".say").textContent; }), ["", "?", "", "", "!"]);
});

test("the hive has whom the canvas has, each at the same hour, and nobody the list in the corner holds", () => {
  const o = office(), hive = (o.el.hive = o.page.add("section", { id: "hive" }));
  Object.assign(o.context, { channelName: (ctx, id) => id, deskHash: () => 0 });
  Object.defineProperty(Object.getPrototypeOf(hive), "firstChild", { configurable: true, get() { return this.children[0]; } });
  const all = [...Array.from({ length: 5 }, (_, i) => later(9 - i, crew(`t${i}`, i))), later(3, [desk("solo")]), later(2, [desk("other")])];
  const turn = ([x, y]) => (Math.atan2(x, -y) + 2 * Math.PI + 0.01) % (2 * Math.PI);
  for (const shown of [1, 3, 7, 6, 2]) {
    const rest = all.slice(shown).flat();
    o.draw({ ...chat(...all.slice(0, shown)), optimized: { count: rest.length, desks: rest } });
    o.page.run("ChatSwarm").drawHive(o.state.ctx);
    const units = hive.querySelectorAll(".u").filter((n) => n.getAttribute("data-unit") !== "@boss");
    const onCanvas = [...o.el.floor.querySelectorAll(".pod"), ...o.el.direct.querySelectorAll(".desk")].map((n) => ({ id: n.dataset.key || n.querySelectorAll(".desk").find((one) => !one.classList.contains("worker")).dataset.key, people: n.querySelectorAll(".worker").length + 1 }));
    const people = Object.fromEntries(onCanvas.map((one) => [one.id, one.people]));
    assert.deepEqual(Object.fromEntries(units.map((n) => [n.getAttribute("data-unit"), n.classList.contains("one") ? 1 : n.querySelectorAll(".seg").length])), people, `${shown} shown`);
    assert.equal(Object.values(people).reduce((a, b) => a + b, 0), all.slice(0, shown).flat().length);
    // Clockwise from twelve both have them in the same order.
    const spot = (n) => { const points = n.querySelector(".hull").getAttribute("points").split(" ").map((p) => p.split(",").map(Number)); return [0, 1].map((axis) => points.reduce((sum, p) => sum + p[axis], 0) / 6); };
    const byHour = units.map((n) => [turn(spot(n)), n.getAttribute("data-unit")]).sort((a, b) => a[0] - b[0]).map(([, id]) => id);
    assert.deepEqual(byHour, all.slice(0, shown).map((desks) => desks[0].key));
  }
});

test("a head in a round frame is a window onto the whole figure, with the ears it wears as anti-aliased art/m img layers", async () => {
  const parts = JSON.parse(readFileSync(`${__dirname}/../art/parts.json`, "utf8")), { readdirSync, existsSync } = require("node:fs");
  const { context } = createPage({ "/art/parts.json": parts });
  await new Promise(setImmediate);
  const { roundHead } = context.AN.art, sizes = new Set();
  for (const name of readdirSync(`${__dirname}/../art/h`)) {
    const node = roundHead(name);
    await new Promise(setImmediate);
    const imgs = node.children.filter((c) => c.tagName === "IMG");
    const files = imgs.map((im) => /\/art\/(m\/[^?"]+)/.exec(im.getAttribute("src") || "")?.[1]).filter(Boolean);
    assert.equal(files[0], `m/${name}/idle.webp`, "the figure lies undermost");
    for (const part of ["ear-l", "ear-r", "lop-l", "lop-r", "tuft", "pendant"]) assert.equal(files.includes(`m/${name}/${part}-idle.webp`), Boolean(parts[name]?.[part]?.idle), `${name}: ${part}`);
    for (const file of files) assert.ok(existsSync(`${__dirname}/../art/${file}`), file);
    const size = parseFloat(imgs[0].style.width);
    assert.ok(size > 140 && size < 225, `${name}: ${size}`);
    assert.equal(node.style.overflow, "hidden");
    sizes.add(size);
  }
  assert.ok(sizes.size >= 12, "each measured by itself");
  // A replacement set has no layers and nobody measured it: more of the figure is shown.
  assert.match(roundHead("@qwen@7").children[0].getAttribute("src"), /^\/character\/qwen\/m\/idle\.webp\?v=7$/);
  // Everywhere the office draws a round face.
  assert.match(readFileSync(`${__dirname}/../chat-office.js`, "utf8"), /const officeFace = \(d\) => ART\.roundHead\(deskChar\(d\)\);/);
});

test("the account is told on the card a resting pointer brings up, and nowhere in the picture itself", () => {
  const o = office(), account = { name: "Hotmail", clean: true };
  o.draw(chat([desk("ui", { lead: null }, { account }), desk("a", { lead: "ui" }, { account }), desk("solo", null, { account })]), true);
  assert.doesNotMatch(o.el.floor.textContent, /Hotmail|干净/, "rings and slices have no words for it");
  o.context.setTimeout = (fn) => { fn(); return 1; };
  for (const key of ["ui", "a", "solo"]) {
    o.fire(o.node(key), "pointerover", { pointerType: "mouse", buttons: 0 });
    assert.equal(o.peek.hidden, false);
    assert.match(o.peek.querySelector("small").textContent, / · Hotmail · 干净 · Codex/, key);
  }
  // A row in linear has no more than the name and the model: the card has the rest, for the keyboard as well.
  const [, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  assert.equal(o.peek.hidden, true);
  o.draw(chat([desk("ui", { lead: null }, { account }), desk("a", { lead: "ui" }, { account, access: "write", bot: "artist" })]), true);
  const roster = o.page.document.getElementById("roster");
  o.fire(roster.querySelectorAll(".ln-fold").find((n) => !n.hidden), "click"); // the members are behind their lead's row
  const row = roster.querySelectorAll(".ln").find((n) => n.dataset.key === "a"), go = row.querySelector(".ln-go");
  go.closest = (selector) => (selector.includes(".ln[data-key]") ? row : null);
  for (const [node, type, over] of [[row, "pointerover", "pointerleave"], [go, "focusin", "focusout"]]) {
    o.fire(node, type, { pointerType: "mouse", buttons: 0 });
    assert.equal(o.peek.hidden, false, type);
    const said = o.peek.querySelectorAll("small").map((n) => n.textContent).join("\n");
    for (const word of ["Hotmail · 干净", "Codex", "专业员工", "可写", "由 ", "首次出现", "最近"]) assert.ok(said.includes(word), `${type}: ${word}`);
    o.fire(o.el.office, over, {});
    assert.equal(o.peek.hidden, true, over);
  }
  assert.doesNotMatch(row.textContent, /Hotmail|可写|专业/);
  assert.match(go.getAttribute("aria-label"), /Hotmail · 干净.*专业.*可写/);
});

test("the supervisor's card is made as anyone else's: who it is, what is known of them in a line, and the last they said", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme }), waits = [], said = (id, role, provider, text, more = {}) => ({ id, kind: "reply", time: at, text, speaker: { role, provider, model: role === "manager" ? "claude-opus-5.6-thinking-extended" : "", effort: role === "manager" ? "high" : "" }, ...more });
    Object.assign(o.context, { isBoss: (m) => m.speaker?.role === "manager", isReport: (m) => m.report, gistOf: (m) => m.text, plain: (text) => text });
    const long = "话".repeat(200), one = { ...chat(team("ui"), desk("solo", null, { status: "running" })), host: "claude", label: "Claude Code" };
    const say = (...messages) => o.draw({ ...one, messages }, true);
    const { setTimeout: later } = o.context;
    o.context.setTimeout = (fn, ms) => (/drawPeek/.test(fn) ? (waits.push(ms), fn(), 1) : later(fn, ms));
    const ring = o.el.boss.querySelector.bind(o.el.boss), over = (node, more = {}) => o.fire(node, "pointerover", { pointerType: "mouse", buttons: 0, ...more }), card = () => o.peek.children.map((n) => [n.tagName.toLowerCase(), n.textContent]);
    say(said("1", "manager", "claude", long, { kind: "prompt" }), said("2", "member", "codex", "组员说的"), said("3", "manager", "claude", "组员交回的", { report: true }), said("4", "manager", "claude", "", { kind: "typing" }), { ...said("5", "member", "codex", "做完了"), desk: "solo" });
    over(ring(".boss-ring"));
    const { arc, st, cli } = o.state.bossRec;
    assert.equal(o.peek.hidden, false, theme);
    assert.deepEqual(card(), [["b", cli.textContent], ["small", [arc.model, arc.effort, "主管", st.textContent].filter(Boolean).join(" · ")], ["p", long.slice(0, 160)]], "all of the model's name, whatever of it there is room for on the dial");
    assert.ok(st.textContent && arc.model && arc.effort);
    o.fire(o.el.office, "pointerleave", {});
    assert.equal(o.peek.hidden, true);
    over(o.node("solo"));
    assert.deepEqual(card().map(([tag]) => tag), ["b", "small", "p"], "an employee's has the same three parts");
    assert.deepEqual(waits, [waits[0], waits[0]], "after the same while");
    // Not while a button is down; and away as soon as one is pressed.
    o.fire(o.el.office, "pointerleave", {});
    over(ring(".boss-ring"), { buttons: 1 });
    assert.equal(o.peek.hidden, true);
    over(o.node("solo")); over(ring(".boss-ring"));
    o.fire(ring(".boss-ring"), "pointerdown", { clientX: 1, clientY: 1 });
    assert.equal(o.peek.hidden, true);
    o.fire(ring(".boss-ring"), "pointerup", {});
    // Who has said nothing has no third part, and what another said before them is not theirs.
    say(said("1", "manager", "codex", "前任说的"));
    over(ring(".boss-ring"));
    assert.ok(!card().some(([, text]) => text === "前任说的"));
    say();
    o.fire(o.el.office, "pointerleave", {}); over(ring(".boss-ring"));
    assert.deepEqual(card().map(([tag]) => tag), ["b", "small"]);
  }
});

test("a scroll writes nothing to the page while nothing about it changes", () => {
  const take = (file, name) => readFileSync(`${__dirname}/../${file}`, "utf8").match(new RegExp(`^ *function ${name}\\(\\) \\{[\\s\\S]*?^ *\\}`, "m"))[0];
  const writes = [], node = (values) => new Proxy(values, { set: (on, key, value) => { writes.push(key); on[key] = value; return true; } });
  const { setText, setHidden, setAttr } = createPage().context.AN, state = { unseen: 0 };
  const el = { jump: node({ hidden: true, textContent: "0 条新消息 ↓", hasAttribute: () => false }) }, menu = node({ hidden: true });
  const page = vm.createContext({ el, menu, state, setText, setHidden, setAttr, L: (zh) => zh, nearBottom: () => false });
  vm.runInContext(`${take("chat.js", "askAway")}\n${take("chat.js", "updateJump")}\n${take("actions.js", "closeMenu")}`, page);
  for (let frame = 0; frame < 5; frame++) vm.runInContext("updateJump(); closeMenu();", page);
  assert.deepEqual(writes, []);
  state.unseen = 2; menu.hidden = false; writes.length = 0;
  vm.runInContext("updateJump(); closeMenu();", page);
  assert.deepEqual([writes, el.jump.textContent, menu.hidden], [["hidden", "textContent", "hidden"], "2 条新消息 ↓", true]);
});

// ---- a team on the canvas: the seven who ran last, everyone else behind a number
const at7 = (minute) => new Date(Date.parse(at) + minute * 60e3).toISOString();
const member = (key, ran, status = "succeeded", asking = 0) => ({ ...desk(key, { lead: "ui", status, asking }, { status: status === "succeeded" ? "idle" : status }), last_prompted: at7(ran), last_active: at7(ran) });
const crewOf = (o) => ({ faces: o.pod("ui").querySelectorAll(".worker").map((n) => n.dataset.key), more: o.pod("ui").querySelector(".pod-more") });
const lead7 = () => desk("ui", { lead: null, status: "running", asking: 0 }, { status: "running" });

test("up to seven members all have a face; of eight the one who ran longest ago is counted, and a newcomer takes that place", () => {
  const o = office(), seven = Array.from({ length: 7 }, (_, i) => member(`w${i}`, i));
  o.draw(chat(lead7(), ...seven), true);
  const first = crewOf(o);
  assert.deepEqual([[...first.faces].sort(), first.more.hidden], [seven.map((d) => d.key), true]);
  // Someone new comes in: the oldest makes room, right there, and nobody else moves.
  o.draw(chat(member("new", 20, "running"), lead7(), ...seven));
  const then = crewOf(o);
  assert.deepEqual(then.faces, first.faces.map((key) => (key === "w0" ? "new" : key)));
  assert.deepEqual([then.more.hidden, then.more.children[0].textContent, then.more.children[1].textContent], [false, "+1", ""]);
  assert.match(then.more.getAttribute("aria-label"), /另有 1 位成员/);
  // The same eight in other states, listed in another order: everyone stays.
  const other = [...seven].reverse().map((d) => (d.key === "w3" ? { ...d, status: "running", swarm: { ...d.swarm, status: "running", asking: 1 } } : d));
  o.draw(chat(lead7(), ...other, { ...member("new", 20), last_active: at7(21) }));
  assert.deepEqual(crewOf(o).faces, then.faces);
  // Everything that counts people counts all of them.
  assert.equal(o.state.ctx.teams.get("ui").workers.length, 8);
  checkFloor(o, "eight");
  // The number opens the others in a list, where they are found like anyone else.
  const list = () => o.el.corner.querySelector(".rest"), camera = o.orbit.camera();
  assert.equal(list(), null);
  o.fire(then.more, "click");
  assert.deepEqual([list().querySelectorAll(".td-name").map((n) => n.textContent), then.more.getAttribute("aria-expanded")], [["职责 w0"], "true"]);
  assert.deepEqual({ ...o.orbit.camera() }, { ...camera }, "opening it moves nothing");
  o.fire(list().querySelector(".td-row"), "click");
  assert.equal(o.opened.at(-1).key, "w0");
  o.escape();
  assert.deepEqual([list(), then.more.getAttribute("aria-expanded")], [null, "false"]);
});

test("whoever is at work or asks comes before whoever is through, the latest given work first; more than seven of them are counted as well", () => {
  const { shown } = office().page.run("ChatSwarm"), places = (list, before) => Array.from(shown(list, before).places), others = (list, before) => Array.from(shown(list, before).others, (d) => d.key);
  const idle = Array.from({ length: 6 }, (_, i) => member(`d${i}`, 50 + i)), busy = Array.from({ length: 9 }, (_, i) => member(`b${i}`, i, "running", i === 8 ? 1 : 0));
  assert.deepEqual(others([...idle, ...busy]), ["b1", "b0", "d5", "d4", "d3", "d2", "d1", "d0"]);
  const before = places([...idle, ...busy]);
  assert.deepEqual([...before].sort(), ["b2", "b3", "b4", "b5", "b6", "b7", "b8"]);
  // What they say meanwhile is no new work: nobody changes places for it.
  assert.deepEqual(places([...idle, ...busy.map((d, i) => ({ ...d, last_active: at7(100 - i) }))], before), before);
  // One through at last is the latest to have run, but whoever still waits for a place is at work.
  const after = places([...idle, ...busy.map((d) => (d.key === "b5" ? { ...member("b5", 5), last_active: at7(99) } : d))], before);
  assert.deepEqual(after, before.map((key) => (key === "b5" ? "b1" : key)));
});

test("an ended meeting stays in place calmly until displaced by the backend slot limit, then fades out cleanly", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ motion: true, theme }), people = [later(3, team("ui", "a")), desk("one"), desk("two")], where = () => ["ui", "one", "two"].map((key) => { const n = o.node(key).closest(".pod") || o.node(key); return [n.style.left, n.style.top].join(); });
    o.draw({ ...chat(...people), rooms: [talk("r", 3, { shown: true })] }, true);
    const room = o.state.roomRecs.get("r").el, before = where(), place = [room.style.left, room.style.top].join();
    // Ending the meeting keeps it on canvas in place (not closing), turns it quiet grey, clears seat bubbles, and never shifts other desks.
    o.draw({ ...chat(...people), rooms: [talk("r", 3, { status: "idle", shown: true, round: { number: 2, order: "parallel", status: "finished" } })] });
    assert.equal(room.classList.contains("closing"), false, `${theme}: ended room stays on canvas`);
    assert.equal(room.parentNode, o.el.rooms, `${theme}: remains mounted`);
    assert.equal(room.dataset.tone, "done", `${theme}: quiet ended tone`);
    assert.equal(o.state.roomRecs.get("r").state.textContent, "已结束 · 2 轮", `${theme}: ended subtitle`);
    assert.deepEqual([where(), [room.style.left, room.style.top].join()], [before, place], `${theme}: nobody moves when meeting ends`);
    assert.deepEqual(room.querySelectorAll(".say").map((n) => n.textContent), ["", "", ""], `${theme}: no replying/replied bubbles when ended`);
    // Between rounds (waiting for next round) also stays on canvas with waiting copy.
    o.draw({ ...chat(...people), rooms: [talk("r", 3, { status: "idle", shown: true, round: { number: 1, order: "parallel", status: "waiting" } })] });
    assert.equal(room.classList.contains("closing"), false, `${theme}: between-rounds room stays`);
    assert.equal(o.state.roomRecs.get("r").state.textContent, "第 1 轮 · 等待下一轮", `${theme}: between-rounds subtitle`);
    // Once displaced by backend (`shown: false`), it folds and its strand fades with it, then leaves the floor.
    o.runs.length = 0;
    o.draw({ ...chat(...people), rooms: [talk("r", 3, { status: "idle", shown: false, round: { number: 2, order: "parallel", status: "finished" } })] });
    assert.ok(room.classList.contains("closing") && room.parentNode === o.el.rooms, `${theme}: displaced room enters closing`);
    const fades = o.runs.filter(({ timing }) => timing.duration === o.context.FOLD_MS && timing.delay === o.context.HOLD_MS);
    assert.deepEqual(fades.map(({ node }) => ["room", "strand-foot", "strand"].find((name) => node.classList.contains(name))).sort(), theme === "fan" ? ["room", "strand"] : ["room", "strand", "strand-foot"], `${theme}: the room and all of its line fade together`);
    o.state.closing.set("r", 0);
    o.draw({ ...chat(...people), rooms: [talk("r", 3, { status: "idle", shown: false, round: { number: 2, order: "parallel", status: "finished" } })] });
    assert.ok(room.parentNode !== o.el.rooms && where().join() !== before.join(), `${theme}: after fold, others take its place`);
  }
  assert.doesNotMatch(readFileSync(`${__dirname}/../chat.css`, "utf8"), /\.room\.closing \.seat > \.fig \{ opacity: 0; \}/);
});

test("a seat nobody took is an empty chair that says so, and one whose desk is not in the payload is not called absent", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme });
    o.draw({ ...chat(desk("one")), rooms: [talk("r", 0, { seats: [{ seat: "x" }, { seat: "y", desk: "gone" }], status: "review", pending_review: 2 })] }, true);
    const { el, title, state, count } = o.state.roomRecs.get("r");
    assert.deepEqual(el.querySelectorAll(".seat").map((n) => [n.classList.contains("empty"), n.querySelector(".plate").textContent]), [[true, "缺席"], [false, ""]], theme);
    assert.deepEqual([title.textContent, count.textContent, el.dataset.tone], ["评审", "2", "ask"]);
    assert.match(el.getAttribute("aria-label"), /缺席.*查看会议/);
    assert.ok(state.textContent);
  }
});

test("a meeting appears in place by theme fade without warp or 900ms delay, and a participant's desk fades out and back when it ends", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ motion: true, theme });
    const seated = (status) => ({ activities: [{ kind: "meeting", room: "r", seat: "s0", status }] });
    const room = (status, extra = {}) => ({ ...talk("r", 2, { status, shown: true, ...extra }), seats: [{ seat: "s0", desk: "one" }, { seat: "s1", desk: "guest" }] });
    const guest = desk("guest", null, { kind: "seat", room: "r" });
    const waits = [];
    const later = o.context.setTimeout;
    o.context.setTimeout = (fn, ms) => { waits.push(ms); return later(fn, ms); };
    let warpCalls = 0;
    o.context.ART.warp = () => { warpCalls++; };

    o.draw(chat(desk("one")), true);
    assert.equal(o.runs.filter(({ node }) => node.classList.contains("room")).length, 0, `${theme}: no room yet`);
    o.runs.length = 0;
    waits.length = 0;

    // Meeting opens while page is live: fades in directly at its seats (260ms ease-out, <= 500ms total), no warp, no 900ms hop.
    o.draw({ ...chat(desk("one", null, seated("running")), guest), rooms: [room("running")] });
    const one = o.node("one"), seatFig = o.state.seatRecs.get("r|s0").fig, deskFig = o.state.deskRecs.get("one").fig, roomEl = o.state.roomRecs.get("r").el;
    assert.equal(warpCalls, 0, `${theme}: never calls ART.warp`);
    assert.equal(waits.includes(900), false, `${theme}: never waits 900ms`);
    assert.notEqual(seatFig.style.visibility, "hidden", `${theme}: seat figure appears immediately, not hidden`);
    assert.ok(one.classList.contains("away") && one.querySelector(".say").textContent === "去开会了", `${theme}: desk shows away during live meeting`);
    const roomFade = o.runs.find(({ node }) => node === roomEl);
    assert.ok(roomFade && roomFade.timing.duration === 260 && roomFade.timing.easing === "ease-out", `${theme}: room fades in over 260ms`);
    const seatFades = o.runs.filter(({ node }) => node === seatFig || node === o.state.seatRecs.get("r|s1").fig);
    assert.equal(seatFades.length, 2, `${theme}: both seat figures fade in`);
    for (const run of seatFades) {
      assert.equal(run.timing.duration, 260);
      assert.ok((run.timing.delay || 0) + run.timing.duration <= 500, `${theme}: total entrance <= 500ms`);
      assert.equal("transform" in run.frames[0], false, `${theme}: no bounce/scale transform on seat fade`);
    }
    const deskOut = o.runs.find(({ node }) => node === deskFig);
    assert.ok(deskOut && deskOut.frames[0].opacity === 1 && deskOut.frames[1].opacity === 0 && deskOut.timing.duration === 260, `${theme}: participant desk fades out`);

    // Meeting ends while staying on canvas (`shown: true`): participant desk returns cleanly, no longer marked "去开会了", counts drop to 0 running.
    o.runs.length = 0;
    const beforeOne = [one.style.left, one.style.top].join(), beforeRoom = [roomEl.style.left, roomEl.style.top].join();
    o.draw({ ...chat(desk("one"), guest), rooms: [room("idle", { round: { number: 2, order: "parallel", status: "finished" } })] });
    assert.equal(warpCalls, 0, `${theme}: still never calls ART.warp`);
    assert.equal(one.classList.contains("away"), false, `${theme}: desk no longer away when meeting ends`);
    assert.notEqual(one.querySelector(".say").textContent, "去开会了", `${theme}: no longer says 去开会了`);
    assert.equal(roomEl.parentNode, o.el.rooms, `${theme}: ended room stays on canvas`);
    assert.deepEqual([[one.style.left, one.style.top].join(), [roomEl.style.left, roomEl.style.top].join()], [beforeOne, beforeRoom], `${theme}: no position jump on end`);
    const deskIn = o.runs.find(({ node }) => node === deskFig);
    assert.ok(deskIn && deskIn.frames[0].opacity === 0 && deskIn.frames[1].opacity === 1 && deskIn.timing.duration === 260, `${theme}: desk figure fades back in`);
    assert.equal(o.context.counts(o.state.chat, o.state.ctx).running, 0, `${theme}: ended meeting adds 0 running`);

    // Review -> next round (running again) keeps attendees in place without replaying room entrance.
    o.runs.length = 0;
    o.draw({ ...chat(desk("one", null, seated("review")), guest), rooms: [room("review", { pending_review: 2, round: { number: 2, order: "parallel", status: "review" } })] });
    assert.equal(o.runs.filter(({ node }) => node === roomEl).length, 0, `${theme}: transitioning to review never replays room entrance`);
    o.runs.length = 0;
    o.draw({ ...chat(desk("one", null, seated("running")), guest), rooms: [room("running", { round: { number: 3, order: "parallel", status: "running" } })] });
    assert.equal(o.runs.filter(({ node }) => node === roomEl).length, 0, `${theme}: starting a new round never replays room entrance`);
    assert.equal(o.runs.filter(({ node }) => node === seatFig).length, 0, `${theme}: seat figure stays in place across rounds`);

    // Initial open AND workspace switch (`newGroup = true`) with motion ENABLED never replay room entrance animation.
    o.runs.length = 0;
    o.draw({ ...chat(desk("one"), guest), rooms: [room("running")] }, true);
    const initRoom = o.state.roomRecs.get("r").el;
    assert.equal(o.runs.filter(({ node }) => node === initRoom).length, 0, `${theme}: workspace switch / initial open with motion=true never plays entrance`);
  }
  // Reduced-motion switches directly without entrance animation.
  const quiet = office({ motion: false });
  quiet.draw({ ...chat(desk("one")), rooms: [talk("r", 2, { shown: true })] }, true);
  assert.equal(quiet.runs.length, 0, "no entrance animation on initial open / reduced motion");
  quiet.draw({ ...chat(desk("one")), rooms: [talk("r", 2, { shown: true }), talk("r2", 2, { shown: true })] });
  assert.equal(quiet.runs.length, 0, "reduced motion switches directly without entrance animation");
  // Verify common.js no longer exposes ART.warp or WARP.
  const commonSrc = readFileSync(`${__dirname}/../common.js`, "utf8");
  assert.doesNotMatch(commonSrc, /\bconst WARP\b|\bfunction warp\b|\bcanWarp\b/);
});

test("B1 & B2: non-running rooms entering live canvas never throw in Clockwork/Tide, and returning from background/blur suppresses replayed entrance", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    // B1: folded ended room promoted to shown, brand-new ended/failed/review room entering live canvas.
    const o = office({ motion: true, theme });
    o.draw({ ...chat(desk("one")), rooms: [talk("r-folded", 2, { status: "idle", shown: false })] }, true);
    assert.equal(o.el.rooms.children.length, 0, `${theme}: folded room starts off canvas`);
    assert.doesNotThrow(() => {
      o.draw({
        ...chat(desk("one")),
        rooms: [
          talk("r-folded", 2, { status: "idle", shown: true, round: { number: 2, order: "parallel", status: "finished" } }),
          talk("r-ended", 2, { status: "idle", shown: true, round: { number: 1, order: "parallel", status: "finished" } }),
          talk("r-failed", 2, { status: "failed", shown: true, round: { number: 1, order: "parallel", status: "failed" } }),
          talk("r-review", 2, { status: "review", shown: true, pending_review: 2, round: { number: 1, order: "parallel", status: "review" } }),
        ],
      });
    }, `${theme}: non-running rooms entering live canvas never throw`);
    assert.equal(o.el.rooms.children.length, 4, `${theme}: all 4 non-running rooms mount cleanly`);

    // B2: returning from background (`visibilitychange` hidden -> visible) or blur (`agentnave:pause`) never replays entrance or attend desk fade.
    const bg = office({ motion: true, theme });
    const seated = { activities: [{ kind: "meeting", room: "r-bg", seat: "s0", status: "running" }] };
    const bgRoom = { ...talk("r-bg", 2, { status: "running", shown: true }), seats: [{ seat: "s0", desk: "one" }, { seat: "s1", desk: "guest" }] };
    bg.draw(chat(desk("one")), true);
    // Simulate window hidden -> background -> window visible again.
    bg.context.AN.isHidden = () => true;
    for (const fn of bg.heard.document.visibilitychange || []) fn();
    assert.equal(bg.state.resumeQuiet, true, `${theme}: hiding marks resumeQuiet`);
    bg.context.AN.isHidden = () => false;
    bg.runs.length = 0;
    bg.draw({ ...chat(desk("one", null, seated), desk("guest", null, { kind: "seat", room: "r-bg" })), rooms: [bgRoom] });
    const bgRoomEl = bg.state.roomRecs.get("r-bg").el;
    assert.equal(bg.runs.filter(({ node }) => node === bgRoomEl).length, 0, `${theme}: no entrance animation on first render after background return`);
    assert.equal(bg.runs.filter(({ node }) => node === bg.state.deskRecs.get("one").fig).length, 0, `${theme}: no desk fade on first render after background return`);
    assert.equal(bg.state.resumeQuiet, false, `${theme}: resumeQuiet clears after visible render`);

    // Next live meeting while visible and focused DOES play entrance animation.
    bg.runs.length = 0;
    bg.draw({ ...chat(desk("one", null, seated), desk("guest", null, { kind: "seat", room: "r-bg" })), rooms: [bgRoom, talk("r-live2", 2, { status: "running", shown: true })] });
    const live2El = bg.state.roomRecs.get("r-live2").el;
    assert.equal(bg.runs.filter(({ node }) => node === live2El).length, 1, `${theme}: subsequent live meeting animates normally`);

    // Blur -> focus (`agentnave:pause`) and overlay dismissal (`agentnave:office-shown`) also suppress entrance on return.
    bg.page.document.documentElement.classList.add("blurred");
    for (const fn of bg.heard.window["agentnave:pause"] || []) fn();
    assert.equal(bg.state.resumeQuiet, true, `${theme}: blurring marks resumeQuiet`);
    bg.page.document.documentElement.classList.remove("blurred");
    bg.runs.length = 0;
    bg.draw({ ...chat(desk("one", null, seated), desk("guest", null, { kind: "seat", room: "r-bg" })), rooms: [bgRoom, talk("r-live2", 2, { status: "running", shown: true }), talk("r-blur", 2, { status: "running", shown: true })] });
    assert.equal(bg.runs.filter(({ node }) => node === bg.state.roomRecs.get("r-blur").el).length, 0, `${theme}: no entrance animation on return from blur`);

    for (const fn of bg.heard.window["agentnave:office-shown"] || []) fn();
    assert.equal(bg.state.resumeQuiet, true, `${theme}: office-shown marks resumeQuiet`);
    bg.runs.length = 0;
    bg.draw({ ...chat(desk("one", null, seated), desk("guest", null, { kind: "seat", room: "r-bg" })), rooms: [bgRoom, talk("r-live2", 2, { status: "running", shown: true }), talk("r-blur", 2, { status: "running", shown: true }), talk("r-ovl", 2, { status: "running", shown: true })] });
    assert.equal(bg.runs.filter(({ node }) => node === bg.state.roomRecs.get("r-ovl").el).length, 0, `${theme}: no entrance animation on return from settings overlay`);

    // Tray-driven hide (`agentnave:visibility` / `data-window-hidden` without blur) also suppresses entrance on return (R1).
    bg.context.AN.isHidden = () => true;
    for (const fn of bg.heard.window["agentnave:visibility"] || []) fn();
    assert.equal(bg.state.resumeQuiet, true, `${theme}: tray agentnave:visibility marks resumeQuiet`);
    bg.context.AN.isHidden = () => false;
    bg.runs.length = 0;
    bg.draw({ ...chat(desk("one", null, seated), desk("guest", null, { kind: "seat", room: "r-bg" })), rooms: [bgRoom, talk("r-live2", 2, { status: "running", shown: true }), talk("r-blur", 2, { status: "running", shown: true }), talk("r-ovl", 2, { status: "running", shown: true }), talk("r-tray", 2, { status: "running", shown: true })] });
    assert.equal(bg.runs.filter(({ node }) => node === bg.state.roomRecs.get("r-tray").el).length, 0, `${theme}: no entrance animation on return from tray hide`);
  }
});

// A run on something without a box more than doubles what the whole page costs in WebKit.
test("what is said at a meeting is shown and kept level at any distance, in step with the table", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ motion: true, theme, width: 520, height: 420 }), live = new Set();
    Object.getPrototypeOf(o.page.document.body).animate = function (frames, timing) {
      const run = { node: this, timing, currentTime: 0, finished: { then() {} }, play() {}, pause() {}, cancel() { live.delete(run); } };
      if (timing.iterations === Infinity) live.add(run);
      return run;
    };
    const seats = [0, 1, 2].map((i) => desk(`s${i}`, null, { room: "r", status: "running", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: "running" }] }));
    o.draw({ ...chat(team("a", "w1", "w2", "w3"), team("b", "w4", "w5", "w6"), ...["d1", "d2", "d3", "d4", "d5", "d6"].map((key) => desk(key)), ...seats), rooms: [{ id: "r", title: "评审", status: "running", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
    const room = o.el.rooms.querySelector(".room"), of = (name) => [...live].filter(({ node }) => node.classList.contains(name));
    const [table] = of("mscene");
    assert.ok(table && room.querySelectorAll(".say").length === 3, theme);
    const check = () => {
      assert.deepEqual([of("mscene").length, of("say").length], [1, 3], theme);
      for (const { startTime, timing } of of("say")) assert.deepEqual([startTime, timing.duration], [table.startTime, table.timing.duration], theme);
    };
    check();
    for (const by of [5, 0.1]) { o.orbit.zoom(by, 100, 100, true); check(); }
  }
});

test("whoever is fading out at a meeting stays level to the last, and once they are gone nothing turns them any more", async () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ motion: true, theme }), live = new Set(), ends = [];
    Object.getPrototypeOf(o.page.document.body).animate = function (frames, timing) {
      const endless = timing.iterations === Infinity, run = { node: this, timing, currentTime: 0, finished: endless ? { then() {} } : new Promise((done) => ends.push(done)), play() {}, pause() {}, cancel() { live.delete(run); } };
      if (endless) live.add(run);
      return run;
    };
    const seats = [0, 1, 2, 3, 4, 5].map((i) => desk(`s${i}`, null, { room: "r", status: "running", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: "running" }] }));
    const meet = (n) => o.draw({ ...chat(...seats.slice(0, n)), rooms: [{ id: "r", title: "评审", status: "running", round: { number: 1, order: "parallel" }, seats: seats.slice(0, n).map((d) => ({ seat: d.key, desk: d.key })) }] });
    const scene = () => o.el.rooms.querySelector(".mscene"), level = () => [...live].map(({ node }) => node).filter((node) => node.classList.contains("say") || node.classList.contains("n"));
    meet(6);
    meet(2);
    const ghosts = scene().querySelectorAll(".seat-ghost");
    assert.ok(ghosts.length > 0, theme);
    assert.ok([...ghosts].some((ghost) => level().some((node) => ghost.contains(node))), `${theme}: level as it fades`);
    for (const done of ends.splice(0)) done();
    await new Promise((done) => setImmediate(done));
    assert.equal(scene().querySelectorAll(".seat-ghost").length, 0);
    assert.equal(level().length, 2, theme);
    assert.ok(level().every((node) => scene().contains(node)), `${theme}: nobody who is gone is still turned`);
  }
});

test("a meeting that comes while the camera moves has its bubbles right away, as level as the table", () => {
  const o = office({ motion: true, width: 520, height: 420 }), others = [team("a", "w1", "w2", "w3"), team("b", "w4", "w5", "w6"), ...["d1", "d2", "d3", "d4", "d5", "d6"].map((key) => desk(key))];
  const seats = (id) => [0, 1, 2].map((i) => desk(`${id}${i}`, null, { room: id, status: "running", activities: [{ kind: "meeting", room: id, seat: `${id}${i}`, status: "running" }] }));
  const room = (id) => ({ id, title: "评审", status: "running", round: { number: 1, order: "parallel" }, seats: seats(id).map((d) => ({ seat: d.key, desk: d.key })) });
  o.draw({ ...chat(...others, ...seats("r")), rooms: [room("r")] }, true);
  o.runs.length = 0;
  o.draw({ ...chat(...others, ...seats("r"), ...seats("q")), rooms: [room("r"), room("q")] });
  assert.ok(o.runs.some(({ node }) => node === o.el.floor), "the camera is on its way");
  const rooms = [...o.el.rooms.querySelectorAll(".room")];
  assert.equal(rooms.length, 2);
  // By the move the table sets out with; its loop follows when that ends.
  const level = o.runs.filter(({ frames }) => String(frames[0]?.transform).startsWith("rotate(")).map(({ node }) => node);
  for (const say of rooms[1].querySelectorAll(".seat .say")) assert.ok(level.includes(say), rooms[1].dataset.room);
});

test("whoever leaves the canvas takes what turned their wheel along", () => {
  const o = office({ motion: true }), live = new Set(), busy = { status: "running", activities: [{ kind: "private", status: "running" }] };
  Object.getPrototypeOf(o.page.document.body).animate = function (frames, timing) {
    const run = { node: this, timing, currentTime: 0, finished: { then() {} }, play() {}, pause() {}, cancel() { live.delete(run); } };
    if (timing.iterations === Infinity) live.add(run);
    return run;
  };
  const people = (n, from = 0) => { const all = team("ui", ...Array.from({ length: n }, (_, i) => `w${i + from}`)); return all.map((d) => ({ ...d, ...busy })); };
  const stray = () => [...live].filter(({ node }) => !o.el.floor.contains(node) && !o.el.wires.contains(node)).length;
  const meet = { id: "r", title: "r", status: "running", round: { number: 1 }, pending_review: 0, seats: ["a", "b"].map((seat) => ({ seat, desk: seat, identity: {} })) };
  const full = { ...chat(people(3), { ...desk("solo"), ...busy }), rooms: [meet] };
  o.draw(full, true);
  const many = live.size;
  assert.ok(many > 6, `wheels, a table and chains turn: ${many}`);
  assert.equal(stray(), 0);
  // The same workspace opened again and again.
  for (let i = 0; i < 3; i++) { o.draw(full, true); assert.deepEqual([live.size, stray()], [many, 0], `opened ${i + 2} times`); }
  // Newer members take the places of older ones, a meeting is over, a team is gone.
  o.draw(chat(people(7), { ...desk("solo"), ...busy }));
  assert.equal(stray(), 0, "the meeting is over");
  o.draw(chat(people(12), { ...desk("solo"), ...busy }));
  assert.equal(stray(), 0, "more than are drawn");
  o.draw(chat({ ...desk("solo"), ...busy }));
  assert.equal(stray(), 0, "the team is gone");
  o.draw(full);
  // In tide no rim turns: only the swells go round on them, and the streams run. In fan only what is on the lines does, and in the list nothing.
  o.look("tide");
  o.arrive(); // nobody is laid out anew while the camera is on its way
  const rings = [...live].filter(({ node }) => node.closest(".gear")), working = [...o.el.floor.querySelectorAll(".gear[data-water]")].filter((n) => !n.hasAttribute("data-lull"));
  assert.ok(working.length > 3 && rings.every(({ node }) => node.classList.contains("swells")), "tide has no wheels");
  assert.deepEqual([stray(), rings.length], [0, working.length], "and one sea to each of them");
  assert.ok([...live].some(({ node }) => node.closest(".stream")), "but the streams run on");
  assert.equal(o.el.floor.querySelectorAll(".comes").length, 0, "and only one way");
  o.look("fan");
  o.arrive();
  assert.deepEqual([stray(), [...live].filter(({ node }) => node.closest(".gear")).length], [0, 0], "nor has fan");
  assert.ok([...live].some(({ node }) => node.closest(".fn-wire")) && ![...live].some(({ node }) => node.closest(".fn-wire") && node.closest(".comes")), "and its dots go the one way that is seen");
  o.look("clockwork");
  o.draw(full, true);
  assert.equal(live.size, many);
  o.el.floor.dataset.layout = "linear";
  o.draw();
  assert.equal(live.size, 0, "the list has none");
});

// The supervisor's dial with a clock the test winds: `now` is the time of day, `ran` what the page's own animations go by. They are the
// same until the machine sleeps or its clock is set.
function timed() {
  const o = office(), runs = [], times = { now: 0, ran: 0 }, timers = new Map(), rest = o.page.run("OfficeLook").tell;
  let id = 0;
  o.context.Date = class extends Date { constructor(...at) { super(...(at.length ? at : [times.now])); } static now() { return times.now; } };
  o.context.setTimeout = (fn, ms) => (timers.set(++id, { fn, ms, due: times.ran + ms }), id);
  o.context.clearTimeout = (one) => timers.delete(one);
  Object.getPrototypeOf(o.page.document.body).animate = function (frames, timing) {
    let from = 0, since = times.ran, rate = 1;
    const run = { node: this, frames, timing, playState: "running", finished: { then() {} }, get currentTime() { return this.playState === "running" ? from + (times.ran - since) * rate : from; }, set currentTime(v) { from = v; since = times.ran; }, get playbackRate() { return rate; }, set playbackRate(v) { from = this.currentTime; since = times.ran; rate = v; },
      pause() { from = this.currentTime; this.playState = "paused"; }, play() { if (this.playState !== "running") since = times.ran; this.playState = "running"; }, cancel() { if (runs.includes(run)) runs.splice(runs.indexOf(run), 1); } };
    runs.push(run);
    return run;
  };
  // Time passes, and whatever is due is done.
  const pass = (ms) => { const end = times.ran + ms; for (let next; (next = [...timers].sort((a, b) => a[1].due - b[1].due)[0]) && next[1].due <= end;) { const [one, { fn, due }] = next; times.now += due - times.ran; times.ran = due; timers.delete(one); fn(); } times.now += end - times.ran; times.ran = end; };
  const dial = () => o.el.boss.querySelector(".trim"), part = (name) => dial().querySelector(name), train = () => [".mv-carrier", ".mv-sun", ".mv-hero", ".mv-cage"].map(part).concat(dial().querySelectorAll(".mv-planet")).flatMap((node) => runs.filter((run) => run.node === node));
  // Where the tourbillon is, which is the second hand, in degrees. All of the train has to be at one time, or a wheel is out of its mesh.
  const second = () => { const all = train(); assert.equal(all.length, 6); assert.equal(new Set(all.map((run) => `${run.currentTime} ${run.playbackRate} ${run.playState}`)).size, 1, "every wheel in mesh"); return ((all[0].currentTime % 60000) * 360) / 60000; };
  const hands = () => [".hour", ".minute"].map((name) => part(name).getAttribute("transform")), due = () => [...timers.values()].find(({ fn }) => fn === rest)?.ms ?? null;
  const going = () => runs.filter((run) => run.playState === "running" && run.node.closest?.(".trim")).length;
  return { o, times, runs, going, pass, rest, dial, train, second, hands, due, beats: () => runs.filter((run) => run.node.closest?.(".trim") && !train().includes(run)), root: o.page.document.documentElement };
}
const busy = { status: "running", activities: [{ kind: "private", status: "running" }] };
test("the supervisor's clock is right: by the second, after the page was hidden, and when the clock itself is changed", () => {
  const { o, times, runs, going, pass, rest, dial, train, second, hands, due, beats, root } = timed(), at = (...time) => new Date(2026, 0, 5, ...time).getTime();
  times.now = at(10, 9, 36, 250);
  o.draw(chat(desk("one", null, busy)), true);
  const worn = dial();
  assert.deepEqual([hands(), second()], [["rotate(304.5)", "rotate(54)"], 217.5]);
  assert.equal(due(), 750, "it is told with the second");
  pass(750);
  assert.deepEqual([due(), second()], [1000, 222]);
  pass(1000);
  assert.equal(second(), 228, "and goes evenly between them");
  // The machine slept, or it is an hour later all of a sudden: the hands are right the next time it is told, and the wheels are there soon after.
  times.now += 65 * 60e3 + 2000;
  pass(1000);
  assert.deepEqual(hands(), ["rotate(337)", "rotate(84)"]);
  assert.ok(train()[0].playbackRate > 1, "in mesh all the way, by the shorter way round");
  pass(2000);
  assert.deepEqual([second(), train()[0].playbackRate], [(times.now % 60000) * 0.006, 1]);
  // Out of sight it stops, all of it, and is right before it is seen.
  root.classList.add("paused");
  rest();
  assert.deepEqual([due(), going()], [null, 0]);
  times.now = at(15, 30, 0);
  root.classList.remove("paused");
  rest();
  assert.deepEqual([hands(), second(), train()[0].playbackRate], [["rotate(105)", "rotate(180)"], 0, 1]);
  // Without the focus it can still be read: the movement stops, the hands stay right, and the focus sets it going again.
  root.classList.add("blurred");
  times.now += 60e3 + 5000;
  rest();
  assert.deepEqual([hands(), second(), due() <= 10000, going()], [["rotate(105.5)", "rotate(186)"], 0, true, 0]);
  root.classList.remove("blurred");
  rest();
  assert.equal(due(), 1000);
  // Left again while it catches up, and back: it has its own pace once it is there.
  pass(500);
  root.classList.add("blurred"); rest(); root.classList.remove("blurred"); rest();
  pass(3000);
  assert.deepEqual([second(), train()[0].playbackRate], [(times.now % 60000) * 0.006, 1]);
  // At work it goes, and the balance beats; at rest it stops on the next full second, the balance swings out, and only the hands go on.
  assert.deepEqual([beats().length, beats().every((run) => run.timing.iterations === Infinity)], [4, true]);
  pass(400);
  o.draw(chat(desk("one")));
  assert.equal(dial(), worn, "it is the same dial");
  assert.equal(train()[0].playState, "running", "not between two seconds");
  pass(1000 - (times.now % 1000));
  const stood = second();
  assert.deepEqual([train()[0].playState, stood % 6, beats().map((run) => run.timing.iterations)], ["paused", 0, [1, 1]]);
  pass(60e3);
  assert.deepEqual([second(), hands(), due() <= 10000], [stood, ["rotate(106)", "rotate(192)"], true]);
  // Back at work it catches up with the time.
  o.draw(chat(desk("one", null, busy)));
  pass(3000);
  assert.ok(Math.abs(second() - (times.now % 60000) * 0.006) < 0.4);
  // With less motion wanted nothing of it runs, and the two hands go on.
  root.toggleAttribute("data-still", true);
  rest();
  assert.ok(!runs.some((run) => run.node.closest?.(".trim")) && /rotate/.test(dial().querySelector(".mv-carrier").style.transform));
  const before = hands();
  pass(60e3);
  assert.notDeepEqual(hands(), before);
  assert.ok(!runs.some((run) => run.node.closest?.(".trim")));
});

test("the supervisor's glass is the ground under what is written, below from side to side however long it is, and clear along the rest of its edge, under the model's name too", () => {
  const o = office(), boss = o.el.boss, flat = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height });
  o.draw(chat(desk("one")), true);
  const lines = boss.querySelector(".label").children, all = Object.getPrototypeOf(boss).querySelectorAll;
  boss.querySelectorAll = (what) => (what === ".label > *" ? lines : all.call(boss, what));
  // The ring is 464 px wide here, so what is measured is in the movement's own px, from its middle.
  boss.querySelector(".boss-ring").getBoundingClientRect = () => flat(0, 0, 464, 464);
  const worn = (arc, name, state) => {
    for (const [i, text, wide, y, high] of [[0, "n", name, 90, 36], [1, state ? "s" : "", state, 134, 24]]) { lines[i].textContent = text; lines[i].getBoundingClientRect = () => flat(232 - wide / 2, 232 + y, wide, high); }
    boss.querySelector(".arc-meta text").getComputedTextLength = () => arc;
    o.page.run("OfficeLook").tell();
    // What lies on the glass and is of the colour of the ground: how much of what is behind it does not show at a place.
    const num = (node, name) => Number(node.getAttribute(name));
    const grounds = boss.querySelectorAll("radialGradient").filter((one) => one.querySelectorAll("stop").every((stop) => stop.classList.contains("mv-bg")) && boss.querySelectorAll(".mv-glass").some((node) => node.getAttribute("fill") === `url(#${one.id || one.getAttribute("id")})`));
    assert.equal(grounds.length, 3);
    // As it is now: the nodes are drawn anew for the next.
    const drawn = grounds.map((one) => ({ r: num(one, "r"), cx: num(one, "cx"), cy: num(one, "cy"), stops: one.querySelectorAll("stop").map((stop) => [num(stop, "offset"), num(stop, "stop-opacity")]) }));
    return (x, y) => 1 - drawn.reduce((through, { r, cx, cy, stops }) => {
      const at = r ? Math.hypot(x - cx, y - cy) / r : Infinity, next = stops.findIndex(([offset]) => offset > at);
      if (next <= 0) return through * (1 - stops.at(next).at(1));
      const [[a, from], [b, to]] = [stops[next - 1], stops[next]];
      return through * (1 - (from + ((to - from) * (at - a)) / (b - a)));
    }, 1);
  };
  const bare = worn(0, 150, 0), on = (r, deg) => [r * Math.sin((deg * Math.PI) / 180), -r * Math.cos((deg * Math.PI) / 180)];
  for (const r of [176, 182, 188, 192]) assert.ok(bare(...on(r, 0)) < 0.9 && bare(...on(r, 90)) < 0.9, "without a name the edge is clear above as it is at the sides");
  for (const arc of [0, 60, 140, 260, 420, 520]) for (const name of [60, 150, 300]) for (const state of [0, 30, 110, 260]) {
    const ground = worn(arc, name, state), what = `a name of ${arc}, ${name} and ${state} below`;
    for (let y = 92; y <= 190; y += 7) for (let x = 0; Math.hypot(x, y) < 192; x += 6) for (const way of [1, -1]) assert.ok(ground(way * x, y) > 0.99, `${what}: ${way * x} ${y}`);
    for (let deg = 0; deg <= (arc / 2 / 208) * (180 / Math.PI); deg += 2) for (let r = arc ? 196 : 999; r < 226; r += 3) for (const way of [1, -1]) assert.ok(ground(...on(r, way * deg)) > 0.98, `${what}: above, ${way * deg} ${r}`);
    // From one side over the top to the other it is one edge, as clear at every place.
    for (let deg = -104; deg <= 104; deg += 4) for (const r of [170, 176, 184, 192]) assert.ok(Math.abs(ground(...on(r, deg)) - bare(...on(r, 90))) < 0.01, `${what}: clear along the edge, ${deg} ${r}`);
  }
});

test("whenever the work ends, the movement comes to stand on a full second, and what nobody sees is not shown later", () => {
  const { o, times, going, pass, rest, train, second, due, beats, root } = timed(), at = (...time) => new Date(2026, 0, 5, ...time).getTime();
  // The page tells the movement at once when what the supervisor is at changes (a MutationObserver), which this one has not.
  const work = () => { o.draw(chat(desk("one", null, busy))); rest(); }, end = () => { o.draw(chat(desk("one"))); rest(); }, see = (on, how = "paused") => { root.classList.toggle(how, !on); rest(); }, late = () => { const off = Math.abs(second() - (times.now % 60000) * 0.006); return Math.min(off, 360 - off); }, swings = () => beats().filter((run) => run.timing.iterations === 1).length;
  times.now = at(10, 9, 36, 250);
  o.draw(chat(desk("one", null, busy)), true);
  // While it is on its way to the time after a rest: it gets there first.
  end(); pass(1000); pass(20300);
  work(); pass(300);
  assert.ok(train()[0].playbackRate > 1);
  end(); pass(700);
  assert.equal(train()[0].playState, "running", "not half way to the time");
  pass(2000);
  assert.deepEqual([going() - swings(), second() % 6, swings()], [0, 0, 2]);
  assert.ok(late() < 18, "it stood when it was right");
  // While nobody sees it: it stands on the second it is seen in, at once and without a last swing.
  work(); pass(3000);
  see(false); end(); times.now += 20345;
  see(true);
  assert.deepEqual([going(), swings(), second() % 6, due() <= 10000], [0, 0, 0, true]);
  assert.ok(late() <= 3);
  // It has been seen standing since, so at work again it goes to the time and does not jump there.
  pass(15e3);
  work();
  assert.ok(train()[0].playbackRate > 1);
  pass(3000);
  assert.ok(late() < 0.4);
  // Without the focus it stands between two seconds; if that is where the work ends, it goes no further than to the nearest one.
  pass(437);
  see(false, "blurred");
  const stood = second();
  end(); times.now += 9000;
  see(true, "blurred");
  assert.deepEqual([going(), second() % 6], [0, 0]);
  assert.ok(Math.abs(second() - stood) <= 3);
  // The focus goes while the balance swings out: that goes on when it is back.
  work(); pass(3000); end(); pass(1000);
  assert.equal(swings(), 2);
  see(false, "blurred");
  assert.equal(going(), 0);
  see(true, "blurred");
  assert.equal(going(), 2);
});

test("what is taken off the supervisor is let go: by another conversation, in linear, in the other theme", () => {
  const { o, runs } = timed(), dials = () => o.el.boss.querySelectorAll(".trim"), one = () => chat(desk("one", null, busy)), kept = () => [...o.watching].flatMap(({ on }) => [...on]), gone = (node) => !o.page.document.documentElement.contains(node);
  o.draw(one(), true);
  const many = kept().length;
  assert.ok(many > 2);
  const clean = (what) => {
    assert.deepEqual(kept().filter(gone), [], `${what}: nothing that is gone is watched`);
    assert.deepEqual(runs.filter((run) => run.playState === "running" && gone(run.node)).length, 0, `${what}: nor runs`);
  };
  for (let i = 0; i < 3; i++) { o.draw(one(), true); clean(`conversation ${i}`); assert.deepEqual([kept().length, dials().length], [many, 1]); }
  for (const theme of ["tide", "fan", "clockwork"]) { o.look(theme); clean(theme); assert.equal(dials().length, 1); }
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  clean("linear");
  assert.deepEqual([dials().length, kept().includes(o.el.boss)], [0, false]);
  orbit.onclick();
  clean("and back");
  assert.deepEqual([kept().length, dials().length, kept().includes(o.el.boss)], [many, 1, true]);
});

test("the supervisor's movement is one train of wheels: what they turn by fits their teeth, and it comes round to where it began", () => {
  const { o, times, train } = timed(), TEETH = { ring: 180, sun: 120, planet: 30 };
  times.now = Date.parse(at);
  o.draw(chat(desk("one", null, busy)), true);
  // How far something turns in all while the first planet goes round once, in itself and with what carries it.
  const turns = (run) => { const [a, b] = run.frames.map(({ transform }) => [...transform.matchAll(/rotate\((\S+)deg\)/g)].reduce((sum, [, v]) => sum + Number(v), 0)); return (b - a) / 360; };
  const [carrier, sun, hero, cage, ...planets] = train().map(turns);
  assert.deepEqual([carrier, hero], [1, 0], "the carrier goes round once a minute, and what bears the tourbillon stays upright");
  for (const planet of [hero + cage, ...planets]) {
    near((planet - carrier) * TEETH.planet, -carrier * TEETH.ring, "rolls in the ring that stands still", 1e-9);
    near((planet - carrier) * TEETH.planet, -(sun - carrier) * TEETH.sun, "and is driven by the sun", 1e-9);
  }
  assert.equal(TEETH.ring, TEETH.sun + 2 * TEETH.planet, "of one size of tooth");
  assert.ok(Number.isInteger(sun * 10) && planets.every(Number.isInteger) && Number.isInteger(cage), "no jump where the minute is over");
  for (const run of train()) for (const frame of run.frames) assert.deepEqual(Object.keys(frame), ["transform"]);
});

test("failed, blocked or stopped members never occupy the seven faces and fold into +N without a red badge; rerunning brings them back and an all-failed team still lays out cleanly", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme });
    // Even with fewer than 7 total members, failed/blocked/cancelled members do not occupy faces.
    o.draw(chat(lead7(), member("ok", 1), member("bad", 5, "failed"), member("blk", 6, "blocked"), member("stop", 7, "cancelled")), true);
    let { faces, more } = crewOf(o);
    assert.deepEqual(faces, ["ok"], `${theme}: only succeeded/active members take face slots`);
    assert.deepEqual([more.hidden, more.dataset.tone, more.children[0].textContent, more.children[1].textContent], [false, undefined, "+3", ""], `${theme}: +N carries no ! or bad tone`);
    assert.doesNotMatch(more.getAttribute("aria-label"), /未成功/);
    // The strand to the lead does not turn red for member failures.
    const strand = o.el.wires.querySelector(".strand");
    assert.equal(strand.classList.contains("bad"), false, `${theme}: strand stays non-bad`);
    // Opening "+N" still reveals each member's real failed/blocked/cancelled state.
    o.fire(more, "click");
    const rows = o.el.corner.querySelectorAll(".rest .td-row");
    assert.deepEqual(rows.map((r) => [r.dataset.tone, r.querySelector(".td-name").textContent]), [["off", "职责 stop"], ["bad", "职责 blk"], ["bad", "职责 bad"]], theme);
    o.escape();
    // Rerunning a failed member brings it right back onto the canvas.
    o.draw(chat(lead7(), member("ok", 1), member("bad", 20, "running"), member("blk", 6, "blocked"), member("stop", 7, "cancelled")));
    ({ faces, more } = crewOf(o));
    assert.deepEqual([...faces].sort(), ["bad", "ok"], `${theme}: rerun member returns to canvas`);
    assert.equal(more.children[0].textContent, "+2");
    // Only a question among the others puts "?" on +N.
    const busy = Array.from({ length: 7 }, (_, i) => member(`b${i}`, 10 + i, "running"));
    o.draw(chat(lead7(), member("bad", 1, "failed"), member("q", 0, "running", 1), ...busy));
    ({ more } = crewOf(o));
    assert.deepEqual([more.dataset.tone, more.children[1].textContent], ["ask", "?"], theme);
    assert.match(more.getAttribute("aria-label"), /1 位待答复/);
    assert.doesNotMatch(more.getAttribute("aria-label"), /未成功/);
    // When every member of a team fails, 0 faces are drawn, +N is positioned cleanly outside the lead, and floor geometry holds.
    o.draw(chat(lead7(), member("f1", 1, "failed"), member("f2", 2, "blocked"), desk("solo", null, { status: "failed" })));
    ({ faces, more } = crewOf(o));
    assert.deepEqual([faces.length, more.hidden, more.children[0].textContent, more.children[1].textContent], [0, false, "+2", ""], `${theme}: all-failed team`);
    assert.ok(Number.isFinite(parseFloat(more.style.left)) && Number.isFinite(parseFloat(more.style.top)), `${theme}: +N has valid coordinates`);
    assert.equal(o.node("solo").dataset.tone, "bad", `${theme}: direct report failure still alerts`);
    checkFloor(o, `${theme} all-failed`);
  }
});

test("supervisor and layer-2 figures exceed 7aad5f56 size while top arc and bottom name+status stay strictly inside the inner ring", () => {
  const { page } = office();
  const [RINGS, PLATES, COMPACT_PLATES, ARC_SPEC, ARC_ASCENDER, arcRadius, inPlate, underSoles, NAME, G] = ["RING", "PLATES", "COMPACT_PLATES", "ARC_SPEC", "ARC_ASCENDER", "arcRadius", "inPlate", "underSoles", "NAME", "OfficeGears"].map((name) => page.run(name));
  const R = RINGS.boss, inner = R - 3.5, innerD = 2 * inner, HAIR = 0.028;
  // 7aad5f56 baselines: boss scene was 399.04px across all u; lead scene was 259.2 (u=1.3), 244.9 (u=2.0), 232.9 (u=2.2).
  for (const [name, atOf, list, hasArc] of [
    ["both", (u) => inPlate(R, u, PLATES.boss), [1.0, 1.3, 1.6, 1.9, 2.2, 2.35], true],
    ["compact", (u) => inPlate(R, u, COMPACT_PLATES.boss), [2.5, 3.0, 3.5], false],
  ]) {
    for (const u of list) {
      const at = atOf(u);
      // Boss desk width (0.9424 * scene) >= 78% of inner ring diameter AND strictly bigger than 7aad5f56 (399.04).
      const deskPct = (at.scene * 0.9424) / innerD;
      assert.ok(deskPct >= 0.78, `${name} u=${u}: boss desk ${(deskPct * 100).toFixed(1)}% must be >= 78%`);
      assert.ok(at.scene > 399.04, `${name} u=${u}: boss scene ${at.scene.toFixed(1)} must exceed 7aad5f56 (399.04)`);
      // Top arc text clears inner ring by >= 2px on screen (2-3px target) and sits above the figure's hair.
      if (hasArc) {
        const arcTop = R - ARC_SPEC.boss.outer;
        assert.ok(ARC_SPEC.boss.outer <= inner - 4, `${name} u=${u}: arc outer radius stays >= 4px inside inner ring`);
        assert.ok(arcTop + 12 * u <= at.top + HAIR * at.scene + 0.01, `${name} u=${u}: arc bottom clears hair`);
      }
      // Bottom name (20u) + status (16u) stay strictly inside the inner ring with >= 4px clearance.
      const bottomY = at.name + 36 * u;
      assert.ok(bottomY <= R + inner - 4, `${name} u=${u}: name+status bottom (${bottomY.toFixed(1)}) stays inside inner ring`);
    }
  }
  // Independently derive the true innermost visible rim from .frame SVG geometry (r=94.2 in clockwork; 96.9 in
  // tide, whose frame is 4px in on every side), the rim's inner edge (a wheel's hole, tide's fine line; boss inner white ring 229.2) rather than reading ARC_SPEC back,
  // and verify ascender-to-rim screen gap stays within 2-3px for plain, lead/review, dotted pro, and boss discs.
  const chatCssSrc = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const lookCssSrc = readFileSync(`${__dirname}/../office-look.css`, "utf8");
  const clockMarkR = Number(/\.frame \.mark \{[^}]*r:\s*([\d.]+)px/.exec(lookCssSrc)[1]);
  const proStroke = Number(/\[data-kind="pro"\] \.frame \.mark \{[^}]*stroke-width:\s*([\d.]+)/.exec(chatCssSrc)[1]);
  const leadStroke = Number(/\[data-kind="lead"\] > \.frame \.mark \{[^}]*stroke-width:\s*([\d.]+)/.exec(chatCssSrc)[1]);
  const [, inset] = /data-office-theme="tide"\] \.stage \.desk:not\(\.compact\) > \.frame \{ inset: (\d+)px; width: calc\(100% - 8px\); height: calc\(100% - 8px\); \}/.exec(lookCssSrc).map(Number);
  const tideMarkR = Number(/data-office-theme="tide"\] \.stage \.desk:not\(\.compact\) > \.frame \.mark \{ r: ([\d.]+)px/.exec(lookCssSrc)[1]);
  const fanMarkR = Number(/data-office-theme="fan"\] \.stage \.desk:not\(\.compact\) > \.frame \.mark \{ r: ([\d.]+)px/.exec(lookCssSrc)[1]);
  assert.match(lookCssSrc, new RegExp(`data-office-theme="fan"\\] \\.stage \\.desk:not\\(\\.compact\\) > \\.frame \\{ inset: ${inset}px;`), "fan's frame is as far in as tide's");
  const scaleLead = RINGS.lead / 100, scaleTide = (RINGS.lead - inset) / 100, tideLine = G.wheel(G.TEETH.lead).root - G.RIM - 1;
  const realRims = [
    ["clockwork", "lead", "", 137.0],
    ["clockwork", "lead", "lead", (clockMarkR - leadStroke / 2) * scaleLead],
    ["clockwork", "lead", "pro", (clockMarkR - proStroke / 2) * scaleLead],
    ["tide", "lead", "", tideLine],
    ["tide", "lead", "lead", (tideMarkR - leadStroke / 2) * scaleTide],
    ["tide", "lead", "pro", (tideMarkR - proStroke / 2) * scaleTide],
    ["clockwork", "boss", "", RINGS.boss - 2.8],
    ["tide", "boss", "", RINGS.boss - 2.8],
    ["fan", "lead", "pro", (fanMarkR - proStroke / 2) * scaleTide],
  ];
  // Fan's own circles are further out than a wheel's hole, and the supervisor's has a hairline within it. So there is no upper bound
  // there: the text keeps 2px from the circle as elsewhere, and does not touch the hairline.
  for (const [kind, circle, hair] of [["lead", 144 - 2.6 / 2, 140 - 0.9 / 2], ["boss", 232 - 2.3 / 2, 227.5 - 0.9 / 2]]) for (const u of [1, 1.3, 1.6, 1.9, 2.2, 2.35, 2.6, 3, 3.5]) {
    const top = arcRadius(kind, u, "") + ARC_ASCENDER * 12 * u, k = 1.01 / u;
    assert.ok((circle - top) * k >= 2 && hair > top, `fan ${kind} u=${u}: ${((circle - top) * k).toFixed(2)}px from the circle, ${((hair - top) * k).toFixed(2)}px from the hairline`);
  }
  for (const [label, kind, markKind, trueInnerRim] of realRims) {
    for (const u of [1, 1.3, 1.6, 1.9, 2.2, 2.35, 2.6, 3, 3.5]) {
      const k = 1.01 / u; // the overview, where that text is as large as it has to be to read
      const rimGapScreenPx = (trueInnerRim - (arcRadius(kind, u, markKind) + ARC_ASCENDER * 12 * u)) * k;
      assert.ok(rimGapScreenPx >= 2.0 && rimGapScreenPx <= 3.0, `${label} ${kind}/${markKind || "plain"} u=${u}: arc-to-rim screen gap ${rimGapScreenPx.toFixed(2)}px must stay within 2-3px`);
    }
  }
  // Layer-2 figure size vs 7aad5f56: normal stays >= 7aad5f56 (no shrink); compact stays identical to dc75822e through u<=3.05,
  // and under the unified continuous rule (a->b->c->d) shrinks continuously at most 12% only at ultra-dense u.
  for (const [u, base7] of [[1.3, 259.2], [2.0, 244.9], [2.2, 232.9]]) {
    const lead = inPlate(RINGS.lead, u, PLATES.lead);
    assert.ok(lead.scene >= base7, `lead u=${u}: ${lead.scene.toFixed(1)} must be >= 7aad5f56 ${base7}`);
  }
  for (const u of [2.5, 2.85, 3.05, 3.35, 3.5]) {
    const bc = inPlate(RINGS.boss, u, COMPACT_PLATES.boss);
    assert.ok(bc.line2 >= 12 * u * 5.8, `u=${u}: boss line2 (${bc.line2.toFixed(1)}) fits 等 14 个回复 without truncation`);
  }
  // All four layer-2 disc kinds (plain direct, lead, pro dotted ring, review) share one line-height
  // (NAME.row; no higher-specificity Clockwork override clobbering it), and .pod-h must NOT create a stacking context
  // that traps z-index:9 .pod-ask ("?"/"1") beneath z-index:7 .gear.
  assert.doesNotMatch(
    lookCssSrc,
    /\.desk:not\(\.compact\) \.role:not\(:empty\)\s*\{[^}]*line-height:/,
    "office-look.css must not override .role line-height",
  );
  assert.doesNotMatch(
    lookCssSrc,
    /\.desk:not\(\.compact, \[data-named\]\) \.nm\s*\{[^}]*line-height:/,
    "office-look.css must not override unnamed .nm line-height",
  );
  assert.equal(NAME.row, 14.2);
  assert.match(chatCssSrc, /\.stage \.desk:not\(\.compact\) \.role:not\(:empty\) \{[^}]*line-height:\s*calc\(14\.2 \* var\(--u\)\)/);
  assert.match(chatCssSrc, /\.stage \.pod-name \{[^}]*line-height:\s*calc\(14\.2 \* var\(--u\)\)/);
  assert.match(chatCssSrc, /\.stage > \.floor :is\(\.pod-name, \.desk:not\(\.compact\) \.role:not\(:empty\)\) \{ line-height: calc\(var\(--row, 14\.2\) \* var\(--u\)\)/, "a wheel's title has one line height, given a name or not");
  const podHRule = /\.stage \.pod-h \{[^}]*\}/.exec(chatCssSrc)?.[0] || "";
  const podToggleRule = /\.stage \.pod-toggle \{[^}]*\}/.exec(chatCssSrc)?.[0] || "";
  const podAskRule = /\.stage \.desk > \.say, \.stage \.pod \.pod-ask \{[^}]*\}/.exec(chatCssSrc)?.[0] || "";
  const gearRule = /\.gear \{[^}]*\}/.exec(lookCssSrc)?.[0] || "";
  assert.doesNotMatch(podHRule, /z-index:/, ".stage .pod-h must not set z-index (would trap .pod-ask inside a z-index:7 stacking context)");
  const toggleZ = Number(/z-index:\s*(\d+)/.exec(podToggleRule)?.[1] || 0);
  const askZ = Number(/z-index:\s*(\d+)/.exec(podAskRule)?.[1] || 0);
  const gearZ = Number(/z-index:\s*(\d+)/.exec(gearRule)?.[1] || 0);
  assert.ok(toggleZ > 6, `.stage .pod-toggle z-index (${toggleZ}) must sit above .scene (6)`);
  assert.ok(askZ > gearZ && askZ > toggleZ, `.pod-ask z-index (${askZ}) must sit strictly above .gear (${gearZ}) and .pod-toggle (${toggleZ})`);

  // Unified continuous sweep u = 1.30 .. 3.50 step 0.05 across all 4 disc kinds (both run & done tones) and 4/6/8-char
  // + mixed CN/EN names. Where the soles are (0.668), where the ink of a line is and glyph widths (13*u CJK / 7.5*u Latin) are
  // independent of implementation constants, all measured from rendered pixels.
  const INDEP_SOLE = 0.668, INDEP_LEGS = [0.425, 0.708], INK = [1.2, 13.1];
  const bottomRims = [
    ["clockwork", "plain", 137.0],
    ["clockwork", "lead", (clockMarkR - leadStroke / 2) * scaleLead],
    ["clockwork", "pro", (clockMarkR - proStroke / 2) * scaleLead],
    ["clockwork", "review", (clockMarkR - leadStroke / 2) * scaleLead],
    ["tide", "plain", tideLine],
    ["tide", "lead", (tideMarkR - leadStroke / 2) * scaleTide],
    ["tide", "pro", (tideMarkR - proStroke / 2) * scaleTide],
    ["tide", "review", (tideMarkR - leadStroke / 2) * scaleTide],
    ["fan", "plain", 140 - 0.9 / 2], // its hairline
    ["fan", "lead", 140 - 0.9 / 2],
    ["fan", "pro", (fanMarkR - proStroke / 2) * scaleTide],
    ["fan", "review", (fanMarkR - leadStroke / 2) * scaleTide],
  ];
  // Independent dc75822e baseline scene calculator (never reads current spec fields) so figure shrink is checked against true dc75822e.
  const dc75822eScene = (u) => {
    const compact = u >= 2.4, R = 144, wide = 288, rSafe = R - 5.2, hair = 0.028, foot = 0.708;
    const arcTop = compact ? 7.5 : 5.2;
    const arcGap = compact ? 8.5 : 5.5;
    const arcSlope = compact ? 16.0 : 17.8;
    const arcMaxU = compact ? 3.15 : 3.35;
    const lines = compact ? 19.3 : 24.0;
    const linesMaxU = compact ? 2.85 : 99;
    const end = compact ? 0.945 : 0.946;
    const least = Math.max(0.082 * wide, arcTop + arcSlope * Math.min(u, arcMaxU) + arcGap);
    const room = end * wide - least - lines * Math.min(u, linesMaxU);
    const a = 0.47 * 0.47 + (foot - hair) ** 2, dy = least - R, b = 2 * (foot - hair) * dy, c = dy * dy - rSafe * rSafe;
    const fitC = b * b - 4 * a * c > 0 ? (-b + Math.sqrt(b * b - 4 * a * c)) / (2 * a) : Infinity;
    return Math.min(0.92 * wide, room / (foot - hair), fitC);
  };
  const sampleNames = [
    "视觉设计",
    "办公室界面六",
    "运行卡片最小原型",
    "跨平台超时排查组",
    "Windows 托盘",
    "MCP 协议核对员",
    "Codex 会话恢复",
    "修复 Provider",
    "重构 Settings",
    "调查·启动耗时",
    "失败组员收起",
  ];
  for (const [label, discKind, trueInnerRim] of bottomRims) {
    for (const tone of ["run", "done"]) {
      let prevScene = Infinity;
      for (let ui = 130; ui <= 350; ui += 5) {
        const u = ui / 100;
        const compact = u >= 2.4;
        const at = inPlate(RINGS.lead, u, compact ? COMPACT_PLATES.lead : PLATES.lead);
        const k = Math.min(1.01 / u, 1);
        const dcScene = dc75822eScene(u);
        const shrinkVsDc = 1 - at.scene / dcScene;
        assert.ok(shrinkVsDc <= 0.1201, `${label} ${discKind} ${tone} u=${u}: shrink vs dc75822e ${(shrinkVsDc * 100).toFixed(2)}% exceeds 12% cap`);
        if (u <= 3.05) {
          assert.ok(shrinkVsDc <= 0.0001, `${label} ${discKind} ${tone} u=${u}: general screen must not shrink vs dc75822e (got ${(shrinkVsDc * 100).toFixed(2)}%)`);
        }
        if (compact && u > 2.4) {
          assert.ok(at.scene <= prevScene + 0.01, `${label} ${discKind} u=${u}: figure size must vary continuously without jumping up`);
        }
        prevScene = at.scene;
        // Arc-to-hair clearance (using independent GPT horn coordinates x=0.16*scene, y=top+0.056*scene vs arc bottom incl. descender margin)
        const rArcBot = arcRadius("lead", u, discKind === "plain" ? "" : discKind) - 0.08 * 12 * u;
        const xHorn = 0.16 * at.scene;
        const yArcAtHorn = RINGS.lead - Math.sqrt(Math.max(0, rArcBot * rArcBot - xHorn * xHorn));
        const yHorn = at.top + 0.056 * at.scene;
        const arcToHornPx = (yHorn - yArcAtHorn) * k;
        // Whoever is not lifted has their model above them, and stands clear of it.
        assert.ok(arcToHornPx >= 3.0, `${label} ${discKind} u=${u}: arc-to-horn screen gap ${arcToHornPx.toFixed(2)}px < 3px`);
        // Font size >= 13px, line-height >= 1.05x (13.65)
        assert.ok(13 * u * k >= 13.0, `${label} ${discKind} u=${u}: screen font size ${(13 * u * k).toFixed(2)}px < 13px`);
        assert.ok(NAME.row >= 13.65, `line-height ratio ${(NAME.row / 13).toFixed(3)} tighter than 1.05`);
        const indepW = (s) => [...s].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 13 * u : 7.5 * u), 0);
        const measU = (s) => indepW(s) * 1.001;
        for (const nm of sampleNames) {
          const { lines: parts, top, lift } = underSoles(nm, u, at, discKind === "plain" ? "" : discKind, measU), split = { text: parts.join("\n") };
          assert.ok(!split.text.includes("…"), `${label} ${discKind} ${tone} u=${u} "${nm}": must not truncate (${parts.join("/")})`);
          assert.equal(parts.join("").replace(/\s+/g, ""), nm.replace(/\s+/g, ""), `${label} ${discKind} u=${u} "${nm}": no characters dropped`);
          assert.ok(parts.length <= 2, `${label} ${discKind} u=${u} "${nm}": at most 2 lines`);
          if (u <= 2.60 && (nm === "修复 Provider" || nm === "重构 Settings")) {
            assert.ok([nm, nm.replace(" ", "\n")].includes(split.text), `${label} u=${u} "${nm}": stays single-line or whole-word split on general screens (got ${JSON.stringify(split.text)})`);
          }
          // The name and the figure over it never meet, however large the text is for the wheel: at least 2px of air from the soles.
          // One wide enough to reach the legs of the desk stands under those.
          const soles = at.top + (indepW(parts[0]) / 2 > INDEP_LEGS[0] * at.scene ? INDEP_LEGS[1] : INDEP_SOLE) * at.scene - lift - RINGS.lead, y = top - RINGS.lead, air = (y + INK[0] * u - soles) * k;
          assert.ok(air >= 1.99, `${label} ${discKind} ${tone} u=${u} "${nm}" (${parts.join("/")}): ${air.toFixed(2)}px between the soles and the name`);
          parts.forEach((part, i) => {
            const gap = (trueInnerRim - Math.hypot(indepW(part) / 2, y + (i * NAME.row + 12.2) * u)) * k;
            assert.ok(gap >= 2.0, `${label} ${discKind} ${tone} u=${u} "${nm}" (${parts.join("/")}): rim gap ${gap.toFixed(2)}px < 2px in line ${i + 1}`);
          });
          // Who is lifted goes no further up than the rim lets horns and ears, and only where the text is large.
          assert.ok(lift === 0 || u > 1.9, `${label} ${discKind} u=${u} "${nm}": nobody is lifted where there is room`);
          assert.ok((trueInnerRim - Math.hypot(xHorn, yHorn - lift - RINGS.lead)) * k >= 2.2, `${label} ${discKind} u=${u} "${nm}": lifted by ${lift.toFixed(1)}, the horns stay within the rim`);
          // A line ends where a word does.
          if (nm === "调查·启动耗时") assert.ok(["调查·启动耗时", "调查·\n启动耗时", "调查·启动\n耗时"].includes(split.text), `u=${u}: ${split.text}`);
          if (nm === "失败组员收起") assert.ok(["失败组员收起", "失败组员\n收起"].includes(split.text), `u=${u}: ${split.text}`);
        }
      }
    }
  }
});

test("E & 6 & 7: overview screen font sizes meet floors, 3->12 seat meetings keep scale within 3%, and real names never truncate", () => {
  const stages = [
    ["1440x900", 1440 - 248 - 432, 900 - 136],
    ["1512x982", 1512 - 248 - 440, 982 - 136],
  ];
  for (const theme of ["clockwork", "tide", "fan"]) {
    for (const [win, width, height] of stages) {
      for (const count of [1, 5, 9, 12]) {
        const o = office({ width, height, theme });
        const units = Array.from({ length: count }, (_, i) => (i % 3 === 0 ? team(`lead${i}`, `m${i}a`, `m${i}b`) : [desk(`solo${i}`)]));
        const payload = chat(...units);
        o.draw(payload, true);
        const k = o.orbit.camera().k, u = parseFloat(o.el.floor.style.getPropertyValue("--u"));
        const compact = o.el.floor.hasAttribute("data-compact-text");
        const namePx = 13 * u * k, modelPx = 12 * u * k, statusPx = 12 * u * k, meetBubblePx = 12 * u * k, meetNamePx = o.page.run("SEAT_FONT") * u * k;
        const tag = `${theme} ${win} n=${count} (k=${k.toFixed(3)}, u=${u}, compact=${compact})`;
        assert.ok(namePx >= 13, `${tag}: name ${namePx.toFixed(2)}px < 13px`);
        assert.ok(statusPx >= 12, `${tag}: boss status ${statusPx.toFixed(2)}px < 12px`);
        assert.ok(meetBubblePx >= 12, `${tag}: meeting bubble ${meetBubblePx.toFixed(2)}px < 12px`);
        assert.ok(meetNamePx >= 11, `${tag}: meeting name ${meetNamePx.toFixed(2)}px < 11px`);
        assert.ok(compact || modelPx >= 12, `${tag}: arc model/effort ${modelPx.toFixed(2)}px < 12px while visible`);
        if (compact) {
          let uWrites = 0;
          const origSet = o.el.floor.style.setProperty.bind(o.el.floor.style);
          o.el.floor.style.setProperty = (prop, val) => {
            if (prop === "--u") uWrites += 1;
            return origSet(prop, val);
          };
          o.draw(payload);
          assert.equal(uWrites, 0, `${tag}: unchanged crowded poll must not rewrite --u`);
        }
      }
      // 5+ seat meetings show at most 3 working full figures + "+N" at the right end with fixed footprint across 5..14 seats and 0..12 active.
      const makeMeetingScene = (seatCounts, activeCount = 2) => {
        const m = office({ width, height, theme });
        const allSeats = [], rooms = [];
        seatCounts.forEach((n, ri) => {
          const id = `r${ri}`;
          const seats = Array.from({ length: n }, (_, i) => desk(`${id}s${i}`, null, {
            room: id, role: `席${i}`, status: i < activeCount ? "running" : "idle",
            activities: [{ kind: "meeting", room: id, seat: `${id}s${i}`, status: i < activeCount ? "running" : "succeeded" }],
          }));
          allSeats.push(...seats);
          rooms.push({ id, title: `配色评审${ri + 1}`, status: activeCount > 0 ? "running" : "review", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) });
        });
        const baseTeams = [team("l1", "w1", "w2"), team("l2", "w3"), desk("d1"), desk("d2")];
        m.draw({ ...chat(...baseTeams, ...allSeats), rooms }, true);
        return m;
      };
      // Up to three are all there, along the same curved table in both looks, each leaning as it does at their place.
      const m3 = makeMeetingScene([3], 2), three = [...m3.el.rooms.querySelectorAll(".seat")], { plan: plan3 } = m3.el.rooms.querySelector(".table").bench;
      assert.equal(m3.el.rooms.querySelector(".room").hasAttribute("data-crowd"), false);
      assert.deepEqual(three.map((seat) => seat.style.getPropertyValue("--tilt")), [...plan3.seats].map(({ a }) => `${-a.toFixed(4)}rad`), `${theme} ${win}: three of them, upright on the table`);
      // Restore 3->12 seat meeting scale invariance (<= 3%) for both single and dual meetings!
      const kSingle3 = makeMeetingScene([3], 3).orbit.camera().k;
      const kSingle12 = makeMeetingScene([12], 12).orbit.camera().k;
      const singleDiff = Math.abs(kSingle12 - kSingle3) / kSingle3;
      assert.ok(singleDiff <= 0.03, `${theme} ${win}: single meeting 3->12 scale diff ${(singleDiff * 100).toFixed(2)}% > 3%`);
      const kDual3 = makeMeetingScene([3, 3], 3).orbit.camera().k;
      const kDual12 = makeMeetingScene([12, 12], 12).orbit.camera().k;
      const dualDiff = Math.abs(kDual12 - kDual3) / kDual3;
      assert.ok(dualDiff <= 0.03, `${theme} ${win}: dual meeting 3->12 scale diff ${(dualDiff * 100).toFixed(2)}% > 3%`);

      // 12-person meeting with 12 active -> at most 3 working full figures + "+9", all 12 reachable from table + "+N" roster.
      const m12All = makeMeetingScene([12], 12);
      const room12 = m12All.el.rooms.querySelector(".room");
      assert.equal(room12.hasAttribute("data-crowd"), true);
      assert.equal(room12.querySelectorAll(".seat").length, 3, `${theme} ${win}: 12 active caps at 3 full figures`);
      assert.equal(room12.querySelectorAll(".seat").every((s) => s.dataset.tone === "run"), true, "all shown seats are working");
      const more12 = room12.querySelector(".room-more");
      assert.equal(more12.hidden, false);
      assert.equal(more12.textContent, "+9");
      assert.match(more12.getAttribute("aria-label"), /^其余 9 位参会者，全部 12 人：/);
      assert.match(room12.querySelector(".r").textContent, /\/12$/, "the title says how many there are in all");
      assert.doesNotMatch(more12.getAttribute("title"), /共 12 人/);
      // Clicking +N opens the folded roster (same .rest popover as layer-3 +N) so all 12 attendees are reachable.
      m12All.fire(more12, "click");
      const restRows = m12All.el.corner.querySelectorAll(".rest .td-row");
      assert.equal(more12.getAttribute("aria-expanded"), "true");
      assert.equal(restRows.length, 9, `${theme} ${win}: +9 roster lists all 9 folded attendees`);
      // Ending the meeting while +N is open must immediately close the dangling .rest popover.
      const endedChat = { ...m12All.state.chat, rooms: m12All.state.chat.rooms.map((r) => ({ ...r, status: "idle" })) };
      m12All.draw(endedChat);
      assert.equal(m12All.state.restOf, null, `${theme} ${win}: ended meeting clears state.restOf`);
      assert.equal(m12All.el.corner.querySelector(".rest"), null, `${theme} ${win}: ended meeting closes open +N roster`);
      const visibleKeys = new Set([...room12.querySelectorAll(".seat")].map((s) => s.dataset.desk));
      const allFound = new Set([...visibleKeys]);
      for (const line of more12.getAttribute("title").split("\n")) {
        const hit = /席(\d+)/.exec(line);
        if (hit) allFound.add(`r0s${hit[1]}`);
      }
      assert.equal(allFound.size, 12, `${theme} ${win}: all 12 attendees are listed on table or +N roster`);
      // 12-person meeting with 2 active -> shows those 2 and, beside them, 1 who has answered + "+9", header shows 已作答 10/12.
      const m12Two = makeMeetingScene([12], 2);
      const r12Two = m12Two.el.rooms.querySelector(".room");
      assert.deepEqual([...r12Two.querySelectorAll(".seat")].map((s) => s.dataset.tone), ["run", "run", "done"], `${theme} ${win}: always 3 full figures, whoever is working among them`);
      assert.equal(r12Two.querySelector(".room-more .n").textContent, "+9");
      assert.match(r12Two.querySelector(".r").textContent, /第 1 轮 · 已作答 10\/12/);
      // 12-person meeting with 0 active (between rounds) -> shows 3 recently replied ("已作答"), never empty table.
      const m12Idle = makeMeetingScene([12], 0);
      const r12Idle = m12Idle.el.rooms.querySelector(".room");
      if (!/\/12$/.test(r12Idle.querySelector(".r").textContent)) assert.match(r12Idle.querySelector(".room-more").getAttribute("title"), /^共 12 人\n/, "where the title does not, the number does");
      assert.equal(r12Idle.querySelectorAll(".seat").length, 3, `${theme} ${win}: 0 active keeps 3 replied figures (never empty table)`);
      assert.equal(r12Idle.querySelectorAll(".seat").every((s) => s.querySelector(".say").textContent === "已作答"), true);
      // 6-person meeting with 2 working, 1 asking + 1 failed folded -> asking comes right after whoever is working, folded failed noted in hover tooltip.
      const revSeats = Array.from({ length: 6 }, (_, i) => desk(`rev${i}`, null, {
        room: "rrev", role: `席${i}`, status: i === 4 ? "failed" : i === 0 || i === 1 ? "running" : "idle",
        swarm: i === 5 ? { lead: "l0", asking: true, status: "running" } : undefined,
        activities: [{ kind: "meeting", room: "rrev", seat: `rev${i}`, status: i === 5 ? "waiting" : i === 4 ? "failed" : i < 2 ? "running" : "succeeded" }],
      }));
      const mRev = office({ width, height, theme });
      mRev.draw({ ...chat(desk("d1"), ...revSeats), rooms: [{ id: "rrev", title: "审阅会议", status: "running", round: { number: 1, order: "parallel" }, seats: revSeats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
      const revSeatEls = [...mRev.el.rooms.querySelectorAll(".seat")];
      assert.deepEqual(revSeatEls.map((s) => s.dataset.desk), ["rev0", "rev1", "rev5"], `${theme}: whoever is working, then who waits for a reply, each as they are listed`);
      assert.equal(revSeatEls[2].querySelector(".say").textContent, "等待答复");
      assert.match(mRev.el.rooms.querySelector(".r").textContent, /已作答 2\/6/, `${theme}: waiting-for-reply seat is NOT counted as replied`);
      assert.match(mRev.el.rooms.querySelector(".room-more").getAttribute("title"), /席4 · 未成功/, "folded failed attendee is explicitly noted in +N tooltip");
      // Stable in-place slot replacement & invariant footprint across 4..12 attendees and 12/3/1/0 active.
      const mLive = makeMeetingScene([3], 3);
      const roomNode = mLive.el.rooms.querySelector(".room");
      assert.equal(mLive.page.run("OfficeGears").CROWD_AT, 4);
      assert.equal(mLive.page.run("OfficeGears").CROWD_SEATS, 3);
      assert.equal(roomNode.hasAttribute("data-crowd"), false);
      const baseTeams = [team("l1", "w1", "w2"), team("l2", "w3"), desk("d1"), desk("d2")];
      const drawCrowd = (n, activeSet) => {
        const seats = Array.from({ length: n }, (_, i) => desk(`r0s${i}`, null, {
          room: "r0", role: `席${i}`, status: activeSet.has(i) ? "running" : "idle",
          activities: [{ kind: "meeting", room: "r0", seat: `r0s${i}`, status: activeSet.has(i) ? "running" : "succeeded" }],
        }));
        mLive.draw({ ...chat(...baseTeams, ...seats), rooms: [{ id: "r0", title: "配色评审1", status: activeSet.size ? "running" : "review", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] });
      };
      drawCrowd(4, new Set([0, 1, 2]));
      assert.equal(mLive.el.rooms.querySelector(".room"), roomNode, `${theme} ${win}: 3->4 keeps the same room node`);
      assert.equal(roomNode.hasAttribute("data-crowd"), true);
      const k4 = mLive.orbit.camera().k;
      const beforeOrder = [...roomNode.querySelectorAll(".seat")].map((s) => s.dataset.desk);
      assert.deepEqual(beforeOrder, ["r0s0", "r0s1", "r0s2"]);
      const slot1Before = roomNode.querySelectorAll(".seat")[1];
      const slot1Pos = [slot1Before.style.left, slot1Before.style.top];
      // Middle seat r0s1 finishes; r0s3 takes slot 1 in-place while the others stay put with exact slot geometry!
      drawCrowd(4, new Set([0, 2, 3]));
      const afterSeats = [...roomNode.querySelectorAll(".seat")];
      assert.deepEqual(afterSeats.map((s) => s.dataset.desk), ["r0s0", "r0s3", "r0s2"], `${theme} ${win}: in-place replacement keeps the other slots unchanged`);
      const slot1AfterPos = [afterSeats[1].style.left, afterSeats[1].style.top];
      assert.deepEqual(slot1AfterPos, slot1Pos, `${theme} ${win}: arriving seat inherits exact slot coordinates immediately`);
      assert.equal(mLive.orbit.camera().k, k4, `${theme} ${win}: replacement keeps exact same floor scale`);
      // Grow to 12 attendees with 1 active, then 0 active -> exact same floor scale (footprint invariant).
      drawCrowd(12, new Set([5]));
      assert.equal(roomNode.querySelectorAll(".seat").length, 3);
      assert.ok([...roomNode.querySelectorAll(".seat")].some((s) => s.dataset.desk === "r0s5"), "whoever is working is there");
      assert.equal(mLive.orbit.camera().k, k4, `${theme} ${win}: 4->12 with 1 active keeps exact same floor scale`);
      drawCrowd(12, new Set());
      assert.equal(roomNode.querySelectorAll(".seat").length, 3);
      assert.equal(mLive.orbit.camera().k, k4, `${theme} ${win}: 12 with 0 active keeps exact same floor scale`);
      // Motion enabled: in-place replacement clones a fading .seat-ghost BEFORE reconcile and runs fade-out + fade-in animations;
      // while a newcomer starting to run cannot evict someone who is still seated and running.
      const mAnim = office({ width, height, theme, motion: true });
      const drawAnim = (activeSet) => {
        const seats = Array.from({ length: 6 }, (_, i) => desk(`a${i}`, null, {
          room: "ra", role: `席${i}`, status: activeSet.has(i) ? "running" : "idle",
          activities: [{ kind: "meeting", room: "ra", seat: `a${i}`, status: activeSet.has(i) ? "running" : "succeeded" }],
        }));
        mAnim.draw({ ...chat(desk("d1"), ...seats), rooms: [{ id: "ra", title: "换位动效", status: "running", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] });
      };
      drawAnim(new Set([1, 2, 3]));
      assert.deepEqual([...mAnim.el.rooms.querySelectorAll(".seat:not(.seat-ghost)")].map((s) => s.dataset.desk), ["a1", "a2", "a3"]);
      // Earlier-roster a0 starts running while a1..a3 are still working -> a3 must NOT be evicted!
      drawAnim(new Set([0, 1, 2, 3]));
      assert.deepEqual([...mAnim.el.rooms.querySelectorAll(".seat:not(.seat-ghost)")].map((s) => s.dataset.desk), ["a1", "a2", "a3"], `${theme} ${win}: newcomer running never evicts still-working seated attendees`);
      // Now a2 finishes -> a0 replaces a2 in-place in slot 1 with a real fade-out ghost + fade-in animation!
      const beforeAnimSeats = [...mAnim.el.rooms.querySelectorAll(".seat:not(.seat-ghost)")];
      const beforeNeighbors = [0, 2].map((idx) => [beforeAnimSeats[idx].style.left, beforeAnimSeats[idx].style.top, beforeAnimSeats[idx].style.getPropertyValue("--x")]);
      const leavingCoords = [beforeAnimSeats[1].style.left, beforeAnimSeats[1].style.top];
      mAnim.runs.length = 0;
      drawAnim(new Set([0, 1, 3]));
      const swappedSeats = [...mAnim.el.rooms.querySelectorAll(".seat:not(.seat-ghost)")];
      assert.deepEqual(swappedSeats.map((s) => s.dataset.desk), ["a1", "a0", "a3"], `${theme} ${win}: a0 takes slot 1 in-place`);
      const afterNeighbors = [0, 2].map((idx) => [swappedSeats[idx].style.left, swappedSeats[idx].style.top, swappedSeats[idx].style.getPropertyValue("--x")]);
      assert.deepEqual(afterNeighbors, beforeNeighbors, `${theme} ${win}: the other seats do not move during swap`);
      const ghosts = mAnim.el.rooms.querySelectorAll(".seat-ghost");
      assert.equal(ghosts.length, 1, `${theme} ${win}: swapFade appends fading ghost when motion is enabled`);
      assert.deepEqual([ghosts[0].style.left, ghosts[0].style.top], leavingCoords, `${theme} ${win}: fading ghost stays pinned at exact leaving slot`);
      // Part by part: a seat that fades as a whole leaves the layers of the scene, and its name goes behind the table.
      const fades = (seat, from) => [...seat.children].every((part) => mAnim.runs.some((r) => r.node === part && r.frames[0]?.opacity === from && r.frames[1]?.opacity === 1 - from));
      assert.ok(!mAnim.runs.some((r) => r.node === ghosts[0] || r.node === swappedSeats[1]));
      assert.ok(fades(ghosts[0], 1) && fades(swappedSeats[1], 0), `${theme} ${win}: swapFade runs both ghost fade-out and arriving fade-in Web Animations`);
      assert.match(readFileSync(`${__dirname}/../chat.css`, "utf8"), /\n\.seat \.card \{ position: absolute; z-index: 23;/, "whoever fades keeps their place in the layers");
    }
  }
  // Item 7: 12 layer-2 units + 12-person meeting at 1440x900 still leaves ample 2-line width for real names and never ellipsizes meeting bubbles.
  const crowded = office({ width: 1440 - 248 - 432, height: 900 - 136, theme: "clockwork" });
  const cSeats = Array.from({ length: 12 }, (_, i) => desk(`cs${i}`, null, { room: "rc", role: `席${i}`, status: "running" }));
  const named = ["视觉设计", "办公室界面", "Windows 托盘"].map((role, i) => desk(`n${i}`, null, { role }));
  const fillers = Array.from({ length: 9 }, (_, i) => desk(`f${i}`, null, { role: `小组${i}` }));
  crowded.draw({
    ...chat(...named, ...fillers, ...cSeats),
    host: "claude",
    label: "Claude Code",
    boss_effort: "high",
    boss_messages: [{ id: "b1", kind: "prompt", time: "2026-01-01T00:00:00Z", text: "go", speaker: { role: "manager", provider: "claude", model: "Opus 4.6", effort: "high" } }],
    rooms: [{ id: "rc", title: "全员评审", status: "running", round: { number: 1, order: "parallel" }, seats: cSeats.map((d) => ({ seat: d.key, desk: d.key })) }],
  }, true);
  const cu = parseFloat(crowded.el.floor.style.getPropertyValue("--u"));
  for (const [i, name] of ["视觉设计", "办公室界面", "Windows 托盘"].entries()) assert.equal(crowded.node(`n${i}`).querySelector(".role").textContent.replace("\n", name.includes(" ") ? " " : ""), name, `${name} is there without truncation`);
  const bossLine1 = parseFloat(crowded.el.boss.style.getPropertyValue("--line1"));
  assert.ok(bossLine1 >= 15 * cu * 6.2, `boss line1 ${bossLine1.toFixed(1)} fits Claude Code without truncation`);

  // A meeting of three beside so many others.
  const office_ = (width, height = 900, units = 2, theme = "clockwork") => {
    const o = office({ width: width - 248 - (width > 1400 ? 432 : 320), height: height - 136, theme }), at = [0, 1, 2].map((i) => desk(`at${i}`, null, { room: "ro", role: `席${i}`, status: "running" }));
    o.draw({ ...chat(...Array.from({ length: units }, (_, i) => (i % 3 ? team(`u${i}`, `u${i}a`, `u${i}b`, `u${i}c`) : desk(`u${i}`))), ...at), rooms: [{ id: "ro", title: "配色评审", status: "running", round: { number: 1, order: "parallel" }, seats: at.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
    return o;
  };
  const chatCss = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const lookCss = readFileSync(`${__dirname}/../office-look.css`, "utf8");
  // One table for both looks: everyone has a place along its edge, and no row of boxes lays them out.
  assert.match(chatCss, /\.mscene \{ --S: calc\(var\(--scene\) \* 2 \/ 3\); --head: calc\(\.65 \* var\(--S\)\); transform-origin: var\(--lx\) var\(--ly\); \}/);
  assert.doesNotMatch(chatCss, /\.mscene \{[^}]*(?:gap|flex|grid)/);
  assert.match(chatCss, /\.seat \{ position: absolute; width: var\(--S\); height: var\(--S\); \}/);
  assert.match(chatCss, /\n\.seat \.card \{[^}]*top: var\(--head\);[^}]*rotate: var\(--tilt\); transform-origin: 0 0;/);
  const cutOf = (o) => o.el.rooms.querySelector(".table").bench.plan.cut;
  for (const o of [crowded, office_(1440), office_(1920)]) {
    const { lip, deep, text, lines } = cutOf(o), paths = o.el.rooms.querySelectorAll(".seat .card path");
    assert.ok(paths.length >= 2);
    const [model, role] = paths.map((p) => Number(p.getAttribute("d").split("A")[1].split(" ")[0]));
    assert.ok(Math.abs(role - model - 12 * text) < 0.011 && 12 * lines * text <= deep - lip - 4, "as many concentric lines as are written fit the front");
  }
  assert.doesNotMatch(chatCss, /\.stage \.seat \.say \{[^}]*text-overflow:\s*ellipsis/, "meeting bubbles never truncate to ellipses");
  assert.doesNotMatch(chatCss, /data-hide-say|data-hide-arc|data-near|data-far/, "nothing on the canvas comes or goes with the distance");
  assert.doesNotMatch(chatCss, /crowd-face|crowd-strip|crowd-bob/, "old two-row avatar CSS and keyframes are completely removed");
  assert.doesNotMatch(chatCss, /min\(max-content/, "no invalid CSS min(max-content, ...)");
  assert.match(chatCss, /\.stage \.desk > \.say, \.stage \.pod \.pod-ask \{[^}]*left:\s*var\(--mx, 99%\);\s*top:\s*var\(--my, 52%\);/, "second-layer status badges default to 3 o'clock with single 9 o'clock fallback");
  assert.match(chatCss, /\.stage \.seat\[data-hide-plate\] \.plate \{ display: none; \}/, "overflowing role plate can hide cleanly while model stays inside bench");
  assert.match(chatCss, /\.stage \.arc-meta text \{[^}]*font-size: calc\(12 \* var\(--u\)\)/);
  const seatSize = Number(/\.stage \.seat \.card text \{ font-size: calc\((\d+) \* var\(--u\)\)/.exec(chatCss)[1]);
  assert.equal(seatSize, 11);
  assert.equal(crowded.page.run("SEAT_FONT"), seatSize, "SVG wrapping and CSS use the same seat font");
  assert.match(chatCss, /\.stage \.arc-meta text, \.stage \.seat \.card text \{ font-weight: var\(--fw-regular\); letter-spacing: \.01em; text-rendering: geometricPrecision;/);
  assert.doesNotMatch(chatCss, /data-long-word|\.seat \.seat-nm \{/);
  assert.match(lookCss, /\[data-compact-text\] \.seat \.plate \{ display: none; \}/);
  assert.match(chatCss, /\.stage \.seat \.say \{[^}]*font-size:\s*calc\(12 \* var\(--su\)\)/, "meeting bubbles are set in their room's own unit --su");
  assert.match(lookCss, /\.stage \.room \.zone-h \{[^}]*bottom:\s*calc\(100% - var\(--title-y\)\);/, "it stands where its room was made, and is never moved from there onto a neighbour");
  assert.match(chatCss, /\.stage \.seat \.say \{ --out: calc\(var\(--head\) \+ 17 \* var\(--su\)\)[^}]*top: var\(--head\); translate: calc\(-50% \+ var\(--say-x, 0\) \* var\(--out\)\) calc\(-50% \+ var\(--sy, -1\) \* var\(--out\)\);[^}]*height:\s*calc\(19 \* var\(--su\)\)/, "17*su to its middle less half of 19*su: seat bubbles sit >= 7*su above the figure, so they never touch horns/hair");
  // Compact floor still displays boss and layer-2 arc model labels independently (per disc arc length), never blanket-hiding them.
  assert.equal(crowded.el.floor.hasAttribute("data-compact-text"), true, "12-unit + 12-seat floor enters compact mode");
  assert.ok(crowded.el.boss.querySelector(".arc-meta textPath").textContent.length > 0, "boss keeps arc label visible in compact mode");
  const compactLeadArcs = [...crowded.el.direct.querySelectorAll(".desk .arc-meta textPath")].map((tp) => tp.textContent.trim()).filter(Boolean);
  assert.ok(compactLeadArcs.length >= 6, `compact layer-2 discs keep arc labels visible per disc (got ${compactLeadArcs.length})`);
  // Bubbles keep >= 4px screen spacing even with +8% wider Windows CJK fonts, in any window and however full it is.
  let said = 0;
  for (const [width, height] of [[1920, 1080], [1440, 900], [1280, 800], [1100, 700]]) for (const units of [0, 1, 2, 3, 6, 9, 11]) {
    const o = office_(width, height, units), room = o.el.rooms.querySelector(".room"), { say } = room.querySelector(".table").bench.plan, { k } = o.orbit.camera(), su = parseFloat(room.style.getPropertyValue("--su"));
    if (su < parseFloat(o.el.floor.style.getPropertyValue("--u"))) continue; // the fullest floor has room for small ones only, to be read from nearer
    said++;
    const tight = room.hasAttribute("data-tight-say"), gap = (say * 0.94 - (tight ? 38 : 50) * su * 1.08) * k;
    assert.ok(gap >= 4, `${width}x${height}, ${units}: tight=${tight}, Windows +8% bubble gap ${gap.toFixed(1)}px must be >= 4px`);
    assert.ok(12 * su * k >= 10.8, `${width}x${height}, ${units}: what is said is large enough to read`);
  }
  assert.ok(said >= 15, `they are shown wherever there is room: ${said} of 28`);
  // Tide 1280x800 compact overview: boss keeps its arc.
  const tide1280 = office({ width: 1280 - 248 - 432, height: 800 - 136, theme: "tide" });
  const t1280Seats = [0, 1, 2].map((i) => desk(`t1280s${i}`, null, { room: "rt1280", role: `席${i}`, status: "running" }));
  tide1280.draw({
    ...chat(team("tl1", "tw1", "tw2"), team("tl2", "tw3"), ...Array.from({ length: 6 }, (_, i) => desk(`td${i}`)), ...t1280Seats),
    host: "claude",
    label: "Claude Code",
    boss_effort: "high",
    boss_messages: [{ id: "tb1", kind: "prompt", time: "2026-01-01T00:00:00Z", text: "go", speaker: { role: "manager", provider: "claude", model: "Opus 4.6", effort: "high" } }],
    rooms: [{ id: "rt1280", title: "配色评审", status: "running", round: { number: 1, order: "parallel" }, seats: t1280Seats.map((d) => ({ seat: d.key, desk: d.key })) }],
  }, true);
  assert.ok(tide1280.el.boss.querySelector(".arc-meta textPath").textContent.includes("Opus 4.6"), "Tide 1280x800 keeps boss arc label visible");
  const tideAu = parseFloat(tide1280.el.floor.style.getPropertyValue("--u"));
  assert.ok(12 * tideAu * tide1280.orbit.camera().k >= 11.5, `Tide 1280x800 boss arc screen size ${(12 * tideAu * tide1280.orbit.camera().k).toFixed(2)}px: the largest text a floor is set in`);
  // Nameless desks (role=null) preserve .nm's [model, effort] children across redraws and Tide resizes without throwing or leaking effort separator.
  for (const theme of ["tide", "fan", "clockwork"]) {
    const nameless = office({ width: 1280 - 248 - 432, height: 800 - 136, theme });
    const d1 = desk("nm1", null, { role: null, identity: { provider: "deepseek", model: "deepseek-v4", model_short: "DeepSeek V4" }, effort: "high" });
    const d2 = desk("nm2", null, { role: "", identity: { provider: "gemini", model: "gemini-3.1-pro", model_short: "Gemini 3.1 Pro" }, effort: "" });
    nameless.draw(chat(d1, d2, team("nml", "nmw1")), true);
    nameless.resize(1440 - 248 - 432, 900 - 136);
    nameless.draw(chat({ ...d1, identity: { provider: "deepseek", model: "deepseek-v4-chat", model_short: "DeepSeek V4 Chat" } }, d2, team("nml", "nmw1")));
    const nmEl = nameless.node("nm1").querySelector(".nm");
    assert.equal(nmEl.children.length, 2, `${theme} nameless desk keeps [model, effort] children intact`);
    assert.equal(nmEl.children[0].textContent.replace(/\n/g, " "), "DeepSeek V4 Chat", `${theme} nameless desk updates model span cleanly`);
    assert.equal(nmEl.children[1].className, "eff", `${theme} nameless desk preserves .eff child`);
  }
  // Two-line balancing never leaves a single orphan character (prefers space splits, else balanced halves, including +8% Windows width).
  const nameBreaks = crowded.page.run("nameBreaks");
  const winMeasure = (s) => crowded.page.run("measureArcPx")(s, 28) * 1.08;
  const broken = (raw, wide1, wide2) => nameBreaks(raw, winMeasure).find(({ widths: [a, b] }) => a <= wide1 && b <= wide2).lines.join("\n");
  assert.equal(broken("Windows 托盘", winMeasure("Windows 托") + 2, 160), "Windows\n托盘", "Windows 托盘 splits at space, never leaving orphan 盘");
  assert.equal(broken("办公室界面", winMeasure("办公室界") + 2, 160), "办公室\n界面", "办公室界面 balances 3+2, never leaving orphan 面");
  assert.equal(broken("办公室界面布局优化", winMeasure("办公室界面布局"), 200), "办公室界面\n布局优化", "9-char CJK balances 5+4 without orphan");
  // What reads as one character is never taken apart, neither between two lines nor where a name is cut short.
  const coder = "\u{1F469}\u200D\u{1F4BB}", pieces = (text) => text.split(coder).join("").replace(/[^\u{1F469}\u200D\u{1F4BB}]/gu, "");
  for (const { lines } of nameBreaks(coder.repeat(4), winMeasure)) assert.equal(lines.map(pieces).join(""), "");
  const [ring, spec, within, stood] = ["RING", "PLATES", "inPlate", "underSoles"].map((name) => crowded.page.run(name));
  for (const u of [1, 1.15, 1.3, 1.6, 1.9]) for (const long of ["深浅色主题与状态配色方案第三次复核以及窗口缩放时的表现记录", "Supercalifragilisticexpialidocious".repeat(2), coder.repeat(30)]) {
    const at = within(ring.lead, u, spec.lead), wide = (s) => [...s].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 13 : 7.5) * u, 0), { lines, top, lift } = stood(long, u, at, "", wide);
    const under = wide(lines[0]) / 2 > 0.425 * at.scene ? 0.708 : 0.668;
    assert.ok(top + 1.2 * u - (at.top + under * at.scene - lift) >= 1.99 * u, `u=${u} "${lines.join("/")}": cut short, it keeps clear of soles and legs as well`);
    assert.equal(lines.map(pieces).join(""), "", `u=${u}: ${lines.join("/")}`);
  }
  // First after a dot, else between two words, 组员 and 办公室 among them, and within one only if nothing else will do.
  for (const [raw, wide, want] of [["调查·启动耗时", [6, 6], "调查·\n启动耗时"], ["调查·启动耗时", [6, 3], "调查·启动\n耗时"], ["失败组员收起", [5, 5], "失败组员\n收起"], ["评审·办公室标题间距", [7, 5], "评审·办公室\n标题间距"], ["MCP 协议核对员", [9, 9], "MCP\n协议核对员"], ["Provider", [5, 5], "Prov\nider"],
    ["PR #768", [4, 4], "PR\n#768"], ["复核 PR #768 的修复", [7, 7], "复核 PR #768\n的修复"], ["复核PR #768的缩放修复", [8, 7], "复核PR #768\n的缩放修复"], ["收尾 PR #768", [6, 6], "收尾\nPR #768"]])
    assert.equal(broken(raw, ...wide.map((n) => winMeasure("字".repeat(n)))), want, `${raw} in ${wide}`);
  // A number stays in one piece: neither parted from its # or within, nor cut short to what would be another's.
  for (const raw of ["PR #768", "评审#768", "复核 PR #768 与 #1024 的缩放", "合并 PR #830 前核对 issue #12"]) {
    for (const { lines } of nameBreaks(raw, winMeasure)) assert.deepEqual(lines.join(" ").match(/#\d+/g), raw.match(/#\d+/g), lines.join("|"));
    for (const u of [1, 1.3, 1.9]) for (let n = 0; n < 24; n++) {
      const { lines } = stood(`${"字".repeat(n)}${raw}`, u, within(ring.lead, u, spec.lead), "", (s) => [...s].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 13 : 7.5) * u, 0));
      for (const number of lines.join("\n").match(/#\d*/g) || []) assert.ok(raw.match(/#\d+/g).includes(number), `u=${u} n=${n} ${lines.join("|")}`);
    }
  }
  assert.doesNotMatch(lookCss, /\[data-compact-text\] \.desk:not\(\.compact\) \.role/, "compact text mode never widens layer-2 names beyond --line1 chord");
  assert.match(lookCss, /\.stage > \.floor \.worker \.frame \{ display: none; \}/, "Clockwork Layer-3 gears hide inner .frame circle (inside .finished-face) so only the outer gear contour shows");
  assert.doesNotMatch(lookCss, /\.seat \.plate \{[^}]*font-size/, "roles inherit the 11u seat font");
  for (const o of [crowded, office_(1440), office_(1920, 1080, 6)]) { const { lip, deep, text, lines } = cutOf(o), compact = o.el.floor.hasAttribute("data-compact-text"); assert.equal(lines, compact ? 1 : 2, "a name, and the part under it where that is shown"); assert.ok(deep - lip >= 12 * lines * text + 4, `the front of the curved table, ${(deep - lip).toFixed(0)}, holds them`); }
  // Verify 3-seat meeting bubbles are at least 12px on the screen in the overview and drop their dots when tight, and that the camera changes
  // nothing about a role plate, which is shown where it fits as the floor is arranged.
  const m3vis = office({ width: 1512 - 248 - 432, height: 945 - 136, theme: "clockwork" });
  const m3Seats = [0, 1, 2].map((i) => desk(`ms${i}`, null, {
    room: "rm3v", role: ["体验", "工程", "无障碍"][i], status: i === 0 ? "running" : "idle",
    activities: [{ kind: "meeting", room: "rm3v", seat: `ms${i}`, status: i === 0 ? "running" : "succeeded" }],
  }));
  const m3Units = [team("l1", "w1", "w2", "w3", "w4"), team("l2", "w5", "w6", "w7"), desk("d1"), desk("d2"), desk("d3"), desk("d4"), desk("d5")];
  m3vis.draw({ ...chat(...m3Units, ...m3Seats), rooms: [{ id: "rm3v", title: "配色评审", status: "running", round: { number: 1, order: "parallel" }, seats: m3Seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
  const rm3v = m3vis.el.rooms.querySelector(".room");
  const su3 = parseFloat(rm3v.style.getPropertyValue("--su"));
  const k3v = m3vis.orbit.camera().k;
  assert.ok(12 * su3 * k3v >= 12, `3-seat bubble screen font size ${(12 * su3 * k3v).toFixed(2)}px must be at least 12px`);
  assert.equal(rm3v.querySelectorAll(".seat")[2].getAttribute("title"), null, "non-crowded seat avoids native title duplicating the hover peek card");
  // Verify Layer-3 .worker .frame actually matches the .frame nested inside .finished-face.
  const sampleWorker = m3vis.el.desks.querySelector(".worker");
  assert.ok(sampleWorker && sampleWorker.querySelector(".frame"), "Layer-3 worker owns a nested .frame matched by descendant selector .worker .frame");
  assert.equal(sampleWorker.children.includes(sampleWorker.querySelector(".frame")), false, ".frame lives inside .finished-face, requiring descendant selector .worker .frame");
  // Whether the plate fits is measured when its words or their size are others, and never for the camera or a poll with nothing new:
  // that would lay out and paint every seat, every time.
  const seat2 = rm3v.querySelectorAll(".seat")[2];
  let read = 0, height = 54;
  Object.defineProperty(seat2.querySelector(".card"), "offsetHeight", { get: () => { read++; return height; }, configurable: true });
  assert.equal(seat2.hasAttribute("data-hide-plate"), false);
  height = 86;
  for (const by of [1.8, 0.6, 3, 0.1]) { m3vis.orbit.zoom(by, 200, 200, true); m3vis.orbit.place(true); }
  assert.deepEqual([read, seat2.hasAttribute("data-hide-plate")], [0, false]);
  // In a small window bubbles never overlap the meeting title: they are set no larger than there is room for, and below that the title
  // stands off (geometry in office-gears.test.cjs).
  const tinyTide = office({ width: 1100 - 248 - 320, height: 700 - 136, theme: "tide" });
  tinyTide.draw({ ...chat(...m3Units, ...m3Seats, desk("d6"), desk("d7"), desk("d8"), desk("d9")), rooms: [{ id: "rm3v", title: "深浅色主题与状态配色方案第三次评审会", status: "running", round: { number: 1, order: "parallel" }, seats: m3Seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
  assert.ok(cutOf(tinyTide).aloud < parseFloat(tinyTide.el.floor.style.getPropertyValue("--u")));
  near(parseFloat(tinyTide.el.rooms.querySelector(".room").style.getPropertyValue("--su")), cutOf(tinyTide).aloud, "a small window", 1e-6);
  for (const [width, height, units] of [[1920, 1080, 1], [1440, 900, 6], [1440, 900, 11], [1280, 800, 6], [1100, 700, 1]]) {
    const o = office_(width, height, units, "tide"), room = o.el.rooms.querySelector(".room");
    assert.ok(parseFloat(room.style.getPropertyValue("--su")) <= cutOf(o).aloud * 1.01, "and they are no larger than the title makes room for");
  }
  // Every second-layer badge angle is strictly 3 o'clock (~99.9%) or 9 o'clock (~0.1%), never 7:30.
  for (const node of [...m3vis.el.desks.querySelectorAll(".pod"), ...m3vis.el.direct.querySelectorAll(".desk")]) {
    const mx = parseFloat(node.style.getPropertyValue("--mx"));
    const my = parseFloat(node.style.getPropertyValue("--my"));
    assert.ok(mx > 95 || mx < 5, `badge --mx=${mx}% must be strictly 3 o'clock or 9 o'clock`);
    assert.ok(my >= 48 && my <= 58, `badge --my=${my}% must sit at horizontal midline`);
  }
  // Small window (1100x700, 12 busy) still gives boss status line enough --line2 chord width for "等 14 个回复".
  const smallBoss = office({ width: 1100 - 248 - 320, height: 700 - 136, theme: "clockwork" });
  const busy12 = Array.from({ length: 12 }, (_, i) => desk(`sb${i}`, null, { role: `任务${i}`, status: "running" }));
  smallBoss.draw(chat(...busy12), true);
  const bossLine2Small = parseFloat(smallBoss.el.boss.style.getPropertyValue("--line2"));
  const smallU = parseFloat(smallBoss.el.floor.style.getPropertyValue("--u"));
  assert.ok(bossLine2Small >= 12 * smallU * 5.8, `small window boss --line2 (${bossLine2Small.toFixed(1)}) fits 等 14 个回复 without truncation`);
  // Everyone's name stands under their soles with air between, in a crowd as well; whoever has to make room for it goes up, and
  // stays there however near the camera is.
  const stands = (o, what) => {
    const px = (node, name) => parseFloat(node.style.getPropertyValue(name)), u = px(o.el.floor, "--u"), soles = px(o.el.floor, "--top") + 0.668 * px(o.el.floor, "--scene");
    const all = [...o.el.desks.querySelectorAll(".pod"), ...o.el.direct.querySelectorAll(".desk")];
    assert.ok(all.length > 0);
    for (const node of all) {
      const air = (px(node, "--name") + 1.2 * u - soles + px(node, "--lift")) / u;
      assert.ok(air >= 1.99, `${what}: ${air.toFixed(2)} of air`);
      assert.equal(node.hasAttribute("data-lifted"), px(node, "--lift") > 0, what);
    }
    return all.filter((node) => node.hasAttribute("data-lifted")).length;
  };
  const lifted = stands(crowded, "a crowd");
  assert.ok(lifted > 0);
  stands(smallBoss, "a small window");
  const direct0 = crowded.el.direct.querySelector(".desk");
  assert.equal(direct0.querySelector(".role").dataset.shown, direct0.querySelector(".role").textContent, "a direct report's name is .role, not the hidden .nm");
  crowded.orbit.zoom(3, 200, 200, true);
  assert.equal(stands(crowded, "nearer"), lifted);
  crowded.orbit.place(true);
  assert.equal(stands(crowded, "nearer still"), lifted);
  // A team whose lead was given no name has the opening of its brief there, which is broken and stands like any name.
  const anon = office({ width: 1100, height: 700, theme: "clockwork", motion: true });
  anon.draw(chat(...Array.from({ length: 10 }, (_, i) => [desk(`t${i}`, { lead: null }, { role: null, brief: "核对设置页在窄窗口下的排版" }), desk(`t${i}w`, { lead: `t${i}` })])), true);
  const [of] = anon.el.desks.querySelectorAll(".pod"), shown = of.querySelector(".pod-name");
  assert.equal(shown.dataset.fullName, "核对设置页在窄窗口下的排版");
  assert.ok(shown.textContent && shown.dataset.shown === shown.textContent && parseFloat(of.style.getPropertyValue("--name")) > 0, "the title is what is measured");
  stands(anon, "teams without a name");
  // Whether a model is shown is up to the floor, never to one wheel that makes room for its name.
  assert.match(chatCss, /\.stage > \.floor\[data-hide-models\] \.desk \.arc-meta \{ opacity: 0; \}/);
  assert.doesNotMatch(chatCss, /data-lifted[^{}]*\.arc-meta/);
  const emptyOffice = office({ width: 760, height: 764, theme: "clockwork", motion: true });
  emptyOffice.draw(chat(), true);
  emptyOffice.arrive();
  assert.doesNotThrow(() => { emptyOffice.orbit.zoom(1.2); emptyOffice.arrive(); }, "zooming in an empty office does not throw in standName");
  crowded.orbit.reset();
  assert.equal(crowded.el.floor.style.getPropertyValue("--u"), "", "reset clears --u");
});

test("the wheels of a floor all show their model or none does, and no name meets the figure over it", () => {
  const [RINGS, G, ASCENDER] = ["RING", "OfficeGears", "ARC_ASCENDER"].map((name) => office().page.run(name)), R = RINGS.lead;
  const names = ["运行卡片最小原型交付组长", "主 AGN 重复加载探索组长", "界面字号", "Accessibility-first contrast palette", "修复 Provider reload 与 MCP 探测", "消息列表收尾", "调查·启动耗时", "Windows 托盘", "会议桌滚动评审", "AgentNave", "评审"];
  const models = ["Opus 5.6", "GPT-6.1 Sol", "Gemini 3.1 Pro Preview", "DeepSeek V4 Chat", "GLM-5.1", "Qwen 4 Max"];
  const px = (node, name) => parseFloat(node.style.getPropertyValue(name));
  const crew = (n) => Array.from({ length: n }, (_, i) => {
    const own = { role: names[i % names.length], identity: { provider: "claude", model: models[i % models.length], model_short: models[i % models.length] }, effort: i % 2 ? "high" : "xhigh", status: "running" };
    return i % 3 ? [desk(`t${i}`, { lead: null }, own), desk(`t${i}w`, { lead: `t${i}` })] : [desk(`t${i}`, null, { ...own, bot: i % 2 ? "pro" : undefined })];
  });
  // What a reader sees, from what is on the page alone: true if every wheel shows its model, false if none does.
  const seen = (o, what) => {
    const { floor } = o.el, wheels = [...o.el.desks.querySelectorAll(".pod"), ...o.el.direct.querySelectorAll(".desk")]; // and as large as in the overview
    const u = px(floor, "--u"), k = 1.01 / u, scene = px(floor, "--scene"), top = px(floor, "--top") - R, off = floor.hasAttribute("data-hide-models");
    assert.ok(wheels.length > 0, what);
    const shown = wheels.map((node) => {
      const lead = node.classList.contains("pod") ? node.querySelector(".desk:not(.worker)") : node, arc = lead.querySelector(".arc-meta"), label = node === lead ? lead.querySelector(".role") : node.querySelector(".pod-name");
      const lines = label.textContent.split("\n"), lift = px(node, "--lift"), row = px(node, "--row"), close = 14.2 - row, wide = (line) => [...line].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 0.98 : 0.56), 0) * 13 * u, at = `${what}, ${lines.join("/")}`;
      const soles = top + (wide(lines[0]) / 2 > 0.425 * scene ? 0.708 : 0.668) * scene - lift, y = px(node, "--name") - R;
      // Its lines come closer to each other and to the soles only for a name that has no room else, and by a hair.
      assert.ok(close > -0.01 && close < 1.01, at);
      assert.ok((y + (1.2 - close / 2) * u - soles) / u >= 1.99 - close, `${at}: air between the soles and the name`);
      lines.forEach((line, i) => assert.ok(Math.hypot(wide(line) / 2, y + (i * row + 12.2 - close / 2) * u) <= G.wheel(G.TEETH.lead).root - G.RIM - 2 * u + 0.1, `${at}: line ${i + 1} stays in the wheel`));
      // A name is whole, or cut short at its end; and what is cut short is whole where one hovers.
      const said = lines.join("").replace(/\s/g, ""), full = label.dataset.fullName.replace(/\s/g, "");
      assert.ok(said === full || (said.endsWith("…") && full.startsWith(said.slice(0, -1)) && said.length > 3), at);
      const model = arc.querySelector("textPath").textContent;
      if (!off) assert.match(model, /[^ ] · (xhigh|high)$/, at);
      if (off || !model) return false;
      const r = Number(/A([\d.]+) /.exec(arc.querySelector("path").getAttribute("d"))[1]) - 0.08 * 12 * u;
      for (const [x, h] of [[0.08, 0.028], [0.16, 0.056]]) assert.ok((r - Math.hypot(x * scene, top + h * scene - lift)) * k >= 1.6, `${at}: hair, ears and horns keep clear of ${model}`);
      assert.ok((R - r - ASCENDER * 12 * u) * k > 2, `${at}: and the model of the rim`);
      return true;
    });
    assert.ok(shown.every((one) => one === shown[0]), `${what}: all of them or none, not ${shown}`);
    return shown[0];
  };
  // [the window, the stage in it]
  const windows = [["1920x1080", 1232, 956], ["1512x889", 824, 765], ["1440x900", 760, 776], ["1280x800", 648, 676], ["1100x700", 662, 576]];
  for (const theme of ["clockwork", "tide", "fan"]) for (const n of [6, 11]) for (const [win, width, height] of windows) {
    const o = office({ width, height, theme }), what = `${theme} ${win}, ${n}`;
    o.draw(chat(...crew(n)), true);
    assert.equal(seen(o, what), true, `${what}: everyone's model is there to read`);
    assert.equal(o.node("t2").querySelector(".role").textContent.includes("…") || o.node("t2").closest(".pod").querySelector(".pod-name").textContent.includes("…"), false, `${what}: four characters always fit`);
  }
  // Where there really is no room for both, nobody shows it, and the names have that room.
  const small = office({ width: 520, height: 420 });
  small.draw(chat(...crew(11)), true);
  assert.equal(seen(small, "a very small window"), false);
  // And it is back once there is room again; another office starts anew.
  small.resize(824, 765);
  assert.equal(seen(small, "larger again"), true);
  small.orbit.reset();
  assert.equal(small.el.floor.hasAttribute("data-hide-models"), false);
});

test("a name has both its lines filled before it is cut short, and they come closer together only for that", () => {
  const units = ["运行卡片最小原型交付组长", "主 AGN 重复加载探索组长", "消息列表收尾", "会议桌滚动评审", "Windows 托盘", "界面字号"].map((role, i) => [desk(`t${i}`, { lead: null }, { role }), desk(`t${i}w`, { lead: `t${i}` })]);
  const names = (width, height, theme) => {
    const o = office({ width, height, theme });
    o.draw(chat(...units), true);
    assert.equal(o.el.floor.hasAttribute("data-hide-models"), false);
    return [...o.el.desks.querySelectorAll(".pod")].map((pod) => ({ said: pod.querySelector(".pod-name").textContent, row: pod.style.getPropertyValue("--row") }));
  };
  for (const theme of ["clockwork", "tide", "fan"]) {
    for (const [width, height] of [[824, 765], [760, 776]]) {
      const all = names(width, height, theme);
      assert.deepEqual(all.slice(0, 3).map((one) => one.said), ["运行卡片最小\n原型交付", "主 AGN 重复\n加载探索", "消息列表收尾"], `${width}x${height}`);
      assert.ok(all.every((one) => !one.said.includes("…")));
      assert.ok(Number(all[0].row) < 14.2);
      assert.deepEqual([all[2].row, all[5].row], ["14.20", "14.20"], "with room enough nothing is any closer");
    }
    // At the camera of 1280x800 (0.406), which this page without a layout of its own has on a stage some pixels larger.
    assert.deepEqual(names(655, 683, theme).slice(2).map((one) => one.said), ["消息列表\n收尾", "会议桌滚动\n评审", "Windows\n托盘", "界面字号"], "in a small window six characters have two lines");
  }
  assert.match(readFileSync(`${__dirname}/../chat.css`, "utf8"), /:is\(\.pod-name, [^{]*\{ line-height: calc\(var\(--row, 14\.2\) \* /, "and the page sets them so");
});

test("a team's wheel leaves out that it is a lead's, and nothing else does", () => {
  const o = office({ width: 1232, height: 956 });
  o.draw(chat([desk("lead", { lead: null }, { role: "界面核对组长" }), desk("w", { lead: "lead" }, { role: "截图组长" })], [desk("bare", { lead: null }, { role: "组长" }), desk("b", { lead: "bare" })], [desk("solo", null, { role: "独立调研组长" })]), true);
  const pod = (key) => o.node(key).closest(".pod"), said = (node) => node.textContent.replace("\n", "");
  assert.equal(said(pod("lead").querySelector(".pod-name")), "界面核对");
  assert.equal(pod("lead").querySelector(".pod-name").dataset.fullName, "界面核对");
  assert.equal(said(pod("bare").querySelector(".pod-name")), "组长", "there is nothing else to say");
  assert.equal(said(o.node("solo").querySelector(".role")), "独立调研组长", "who leads nobody");
  assert.equal(o.node("w").querySelector(".role").textContent, "截图组长", "nor a member");
  assert.match(o.node("lead").getAttribute("aria-label"), /界面核对组长/);
  assert.match(pod("lead").querySelector(".pod-toggle").getAttribute("title"), /^界面核对组长/);
});

test("every wheel has its model on the rim and a title under the desk, whether it was given a name or not", () => {
  const o = office({ width: 1232, height: 956 }), neon = (ordinal, numbered = true) => ({ handle: `@Neon #${ordinal}`, handle_short: `@Neon #${ordinal}`, cli: "Antigravity", provider: "antigravity", model: "gemini-4-neon", model_short: "gemini-4-neon", model_source: "native", ordinal, numbered });
  const lead = (key, more) => [desk(key, { lead: null }, { identity: neon(99), effort: "high", ...more }), desk(`${key}-w`, { lead: key }, { role: null, identity: neon(3), brief: "组员的简报" })];
  const cases = {
    named: [{ role: "消息列表组长" }, "消息列表"],
    line: [{ role: null, brief: "核对设置页排版" }, "核对设置页排版"],
    opening: [{ role: null, brief: "## 你是设置页的组长，负责改成两列" }, "负责改成两列"],
    quoted: [{ role: null, brief: "> - **修复** Codex 在 Windows 11 上的 `reconnect`" }, "修复 Codex 在 Windows 11 上的 reconnect"],
    english: [{ role: null, brief: "You are the lead for v1.2 work. Fix the release notes" }, "Fix the release notes"],
    bare: [{ role: null, brief: "# 你是组长。" }, "你是组长。"],
    asks: [{ role: null, brief: "你是否能打开日志，看一眼" }, "你是否能打开日志，看一眼"],
    none: [{ role: null, brief: null }, "未命名 #99"],
    old: [{ role: null }, "未命名 #99"],
    only: [{ role: null, identity: neon(1, false) }, "未命名"],
  };
  const title = (key) => o.node(key).closest(".pod")?.querySelector(".pod-name") || o.node(key).querySelector(".role");
  const { setTimeout: later } = o.context;
  for (const alone of [false, true]) for (const [key, [more, expected]] of Object.entries(cases)) {
    o.draw(chat(alone ? desk(key, null, { identity: neon(99), effort: "high", ...more }) : lead(key, more)), true);
    const node = o.node(key), said = more.role && alone ? more.role : expected, full = more.role || expected;
    assert.equal(title(key).dataset.fullName, said, `${key}: under the desk`);
    assert.equal(node.querySelector(".arc-meta textPath").textContent, "Gemini 4 Neon · high", `${key}: along the rim, without its number`);
    // The whole of it is there for a resting pointer and for a screen reader, the number as well.
    o.context.setTimeout = (fn) => { fn(); return 1; };
    o.fire(node, "pointerover", { pointerType: "mouse", buttons: 0 });
    o.context.setTimeout = later;
    assert.equal(o.peek.querySelector("b").textContent, full, key);
    const model = key === "only" ? "Gemini 4 Neon · high" : "Gemini 4 Neon #99 · high";
    assert.ok(o.peek.querySelector("small").textContent.startsWith(model), key);
    for (const part of [model, full]) assert.ok(node.getAttribute("aria-label").includes(part), `${key}: ${part}`);
    if (!alone) assert.ok(node.closest(".pod").querySelector(".pod-toggle").getAttribute("aria-label").includes(full), key);
    o.fire(o.el.office, "pointerleave", {});
  }
  // On a full floor in a small window the number is in one piece or left out, from near as well.
  const full = office({ width: 660, height: 560 }), crowd = Array.from({ length: 10 }, (_, i) => lead(`n${i}`, { role: null, identity: neon(100 + i) }));
  full.draw(chat(...crowd), true);
  const shown = () => crowd.map(([{ key }]) => full.node(key).closest(".pod").querySelector(".pod-name").textContent.replace("\u200b", "")), first = shown();
  assert.ok(first.includes("未命名"), "there is not always room for it");
  for (const [i, one] of first.entries()) assert.ok(one === "未命名" || one.endsWith(`#${100 + i}`), one);
  full.orbit.zoom(3, 200, 200, true);
  assert.deepEqual(shown(), first);
  // Someone whose number is gone while it was left out does not get it back when there is room for it again.
  const gone = first.indexOf("未命名");
  crowd[gone][0] = { ...crowd[gone][0], identity: neon(1, false) };
  full.draw(chat(...crowd), true);
  full.resize(1600, 1300); full.rest(); full.arrive();
  for (const [i, one] of shown().entries()) assert.ok(i === gone ? one === "未命名" : one.endsWith(`#${100 + i}`), `${i}: ${one}`);
  // A member's face says what it said before. A row of linear has the title and, in a column of its own, the model with its number.
  o.draw(chat(lead("line", cases.line[0])), true);
  assert.equal(o.node("line-w").querySelector(".role").textContent, "");
  assert.doesNotMatch(o.node("line-w").getAttribute("aria-label"), /简报/);
  o.page.document.getElementById("floor-layout").children[1].onclick();
  o.draw(chat(lead("line", cases.line[0])), true);
  const row = o.page.document.getElementById("roster").querySelectorAll(".ln").find((n) => n.dataset.key === "line");
  assert.equal(row.querySelector(".ln-name").children[0].textContent, "核对设置页排版");
  assert.match(row.querySelector(".ln-side").textContent, /^Gemini 4 Neon #99/);
});

// Everything of the canvas that says how its words are set: how large, broken where, standing where, shown or not.
const setting = (o) => [o.el.floor, ...o.el.floor.querySelectorAll("*")].map((node) => [node.hidden, node.children.length ? "" : node.textContent, node.getAttribute("d"),
  ...["--u", "--k", "--tu", "--su", "--au", "--name", "--lift", "--row", "--line1", "--line2", "--title-y"].map((name) => node.style.getPropertyValue(name)),
  ...["data-hide-models", "data-compact-text", "data-lifted", "data-tight-say", "data-hide-plate"].map((name) => node.hasAttribute(name))].join("|"));

test("the canvas is one picture: however the camera moves, no word is set in another size, broken elsewhere, moved, shown or hidden", () => {
  for (const [width, height, teams] of [[1232, 956, 2], [824, 765, 6], [520, 420, 11]]) for (const theme of ["clockwork", "tide", "fan"]) {
    const what = `${theme} ${width}x${height}, ${teams} teams`, o = office({ width, height, theme, motion: true });
    const seats = [0, 1, 2].map((i) => desk(`s${i}`, null, { room: "r", role: "无障碍评审", status: "running", activities: [{ kind: "meeting", room: "r", seat: `s${i}`, status: "running" }] }));
    const all = Array.from({ length: teams }, (_, i) => [desk(`t${i}`, { lead: null }, { role: i % 2 ? "运行卡片最小原型交付组长" : "深浅色主题与状态配色方案第三次复核" }), ...["甲", "Accessibility-first contrast", "独立评审"].map((role, n) => desk(`t${i}w${n}`, { lead: `t${i}`, status: "running", asking: 0 }, { role, status: "running" }))]);
    o.draw({ ...chat(...all, ...seats), rooms: [{ id: "r", title: "深浅色主题与状态配色方案第三次评审会", status: "running", round: { number: 1, order: "parallel" }, seats: seats.map((d) => ({ seat: d.key, desk: d.key })) }] }, true);
    o.arrive();
    const still = setting(o), same = (by) => assert.deepEqual(setting(o), still, `${what}: ${by}`), unit = parseFloat(o.el.floor.style.getPropertyValue("--u"));
    assert.ok(still.length > 60 && unit >= 1);
    o.runs.length = 0;
    // The buttons to either end of the range, and further.
    for (let i = 0; i < 12; i++) { o.button("in"); same("in"); }
    near(o.orbit.camera().k, 2.4, "as near as it goes", 1e-6);
    for (let i = 0; i < 16; i++) { o.button("out"); same("out"); }
    o.button("fit"); same("the overview");
    // Going to a team, caught halfway, on by the fingers and the wheel, and back.
    o.fire(o.node("t0"), "click"); same("on the way to a team");
    o.runs.findLast(({ node }) => node === o.el.floor).currentTime = 300;
    o.fire(o.el.office, "gesturestart"); same("caught");
    o.fire(o.el.office, "gesturechange", { scale: 1.7, clientX: 90, clientY: 200 }); same("by the fingers");
    o.fire(o.el.office, "wheel", { deltaX: 0, deltaY: 40, deltaMode: 0, ctrlKey: true, clientX: 90, clientY: 200 }); same("by the wheel");
    o.rest(); same("at rest");
    o.escape(); o.arrive(); same("back");
    // On its way the transform is all that changes: what else did, a browser would have to lay out in step with the compositor.
    const flights = o.runs.filter(({ node }) => node === o.el.floor);
    assert.ok(flights.length > 10);
    for (const { frames } of flights) for (const frame of frames) assert.deepEqual(Object.keys(frame), ["transform"], what);
  }
});

// Where the chin of each character ends, in percent of art/m/<name>/idle.webp from the top, its outline included. Read off the pictures.
const CHIN = { claude: 45.9, codex: 47.8, deepseek: 48.7, default: 48.8, doubao: 58.5, gemini: 48.6, glm: 48.5, grok: 49.4, hunyuan: 46.9, kimi: 43, minimax: 45, muse: 46.7, qwen: 48.3 };
test("a member's name is one line under the chin of every character, all of it within their round, and is only shown where the camera has gone", () => {
  const o = office(), underChin = o.page.run("underChin"), gears = o.page.run("OfficeGears"), R = gears.wheel(gears.TEETH.member).root - 2.5, face = gears.FACE;
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8"), one = (pattern) => Number(css.match(pattern)[1]);
  // The ink ends 1px over the bottom of its line and is 11px high; the outline goes 1.75px further.
  const low = one(/\.stage \.worker \.label \{[^}]*bottom: calc\(50% - ([\d.]+)px\)/) - 1, over = low - 11 - one(/\.stage \.worker \.role:not\(:empty\) \{[^}]*text-stroke: ([\d.]+)px/) / 2;
  assert.equal(low, o.page.run("UNDER_CHIN").low, "it is cut for the height it stands at");
  const [, scale, up] = css.match(/\.stage \.pod \.worker \.head img \{ scale: ([\d.]+); translate: 0 calc\(var\(--face\) \* -([\d.]+)\); \}/).map(Number);
  assert.doesNotMatch(css, /\[data-detail\][^{]*(?:\.head|\.finished-face)/, "a head is the same near and far");
  assert.deepEqual(readdirSync(`${__dirname}/../art/m`).filter((name) => !name.startsWith(".")).sort(), Object.keys(CHIN).sort(), "every character is measured");
  for (const [name, chin] of Object.entries(CHIN)) {
    const img = o.context.AN.art.roundHead(name).querySelector("img"), size = parseFloat(img.style.width) / 100, top = parseFloat(img.style.top) / 100, middle = parseFloat(img.style.transformOrigin.split(" ")[1]) / 100;
    near(top + middle * size, 0.5, `${name}: it is made smaller about the middle of the round`, 1e-3);
    const at = ((chin / 100 - middle) * size * scale - up) * face;
    assert.ok(at <= over + 0.05, `${name}: the chin ends ${at.toFixed(1)} below the middle, the name begins at ${over}`);
  }
  assert.ok(up <= (1 - scale) / 2 + 1e-9, "and nothing of a head that was in the round is moved out of it");
  const wide = (text) => [...text].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 127 ? 12 : 7), 0);
  for (const name of ["甲", "评审", "独立评审", "长标题适配", "评审微信样式消息气泡", "复核托盘统一配色与字号", "Accessibility-first contrast palette", "Supercalifragilisticexpialidocious", "修复 Provider reload", "复核 PR #768 的修复"]) {
    const line = underChin(name, wide);
    assert.ok(line === name || (line.endsWith("…") && name.startsWith(line.slice(0, -1)) && [...line].length >= 5), `${name}: ${line}`);
    assert.ok(Math.hypot(wide(line) / 2, low) <= R, `${name}: ${line} reaches ${Math.hypot(wide(line) / 2, low).toFixed(1)} of ${R}`);
  }
  assert.notEqual(underChin("评审微信样式消息气泡", wide), underChin("评审托盘统一配色", wide));
  // It is measured afresh when the name is another, and drawn again it is not cut a second time.
  const draw = (role) => { o.draw(chat([desk("a", { lead: null }), desk("w", { lead: "a", status: "running", asking: 0 }, { role, status: "running" })]), true); return o.node("w").querySelector(".role"); };
  const shown = [];
  for (const role of ["Accessibility-first contrast palette", "Accessibility-first contrast palette", "评审"]) { const label = draw(role); assert.equal(label.dataset.fullName, role); shown.push(label.textContent); }
  assert.ok(shown[0].endsWith("…"), shown[0]);
  assert.deepEqual(shown.slice(1), [shown[0], "评审"]);
});

test("a floor laid out anew while a hand moves it goes on from where it is", () => {
  const o = office({ motion: true }), rest = [team("win", "c"), team("docs", "d")];
  o.draw(chat(team("ui", "a", "b"), ...rest), true);
  o.arrive(); o.rest();
  o.fire(o.node("ui"), "click"); o.arrive(); o.rest(); // the supervisor never moves, a team does
  o.take(o.el.office, 40, 30);
  // The middle of the wheel, not of the block round it, which is as large as its members need.
  const c = o.orbit.camera(), middle = (node) => { const r = o.seen(node), [x, y] = ["--lx", "--ly"].map((name) => parseFloat(node.style.getPropertyValue(name)) * c.k); return node === o.el.boss ? [r.x + r.w / 2, r.y + r.h / 2] : [r.x + x, r.y + y]; }, off = (node) => Math.hypot(middle(node)[0] - 510, middle(node)[1] - 540);
  const held = [o.el.boss, ...["ui", "win", "docs"].map(o.pod)].sort((a, b) => off(a) - off(b))[0], before = middle(held), stood = held.style.left + held.style.top;
  o.draw(chat(team("ui", "a", "b"), ...rest, team("ops", "e"), team("qa", "f")));
  assert.notEqual(held.style.left + held.style.top, stood, "it has another place on the floor");
  const now = middle(held);
  near(now[0], before[0], "across", 0.6); near(now[1], before[1], "down", 0.6);
  o.fire(o.el.office, "pointermove", { clientX: 550, clientY: 535 });
  const then = middle(held);
  near(then[0] - now[0], 10, "the next move is only as far as the hand went", 0.01); near(then[1] - now[1], 5, "and down", 0.01);
  assert.equal(o.orbit.camera().k, c.k);
});

test("a block in sight of a near camera is painted as large as it is seen, in the same place, and nothing else is", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d"), team("ops", "e")), true);
  o.arrive(); o.rest();
  const blocks = [o.el.boss, ...["ui", "win", "docs", "ops"].map(o.pod)], dense = () => blocks.map((node) => Number(node.style.zoom || 1)), k = () => o.orbit.camera().k;
  assert.deepEqual(dense(), [1, 1, 1, 1, 1], "in the overview nobody is");
  o.fire(o.node("ui"), "click");
  assert.ok(k() > 1);
  near(dense()[1], k(), "before it sets out", 1e-3);
  o.arrive();
  near(dense()[1], k(), "and as it stays", 1e-3);
  // Shown as much smaller again, about where it is itself: it neither grows nor moves.
  for (const node of blocks) {
    const by = Number(node.style.zoom || 1);
    near(by * Number(node.style.scale || 1), 1, "its size", 1e-3);
    if (by === 1) assert.deepEqual([node.style.scale || "", node.style.translate || ""], ["", ""]);
    else if (node !== o.el.boss) { const [x, y] = node.style.translate.split(" ").map(parseFloat); near(x, ((node.offsetLeft + node.offsetWidth / 2) * (1 - by)) / by, "across", 0.1); near(y, (node.offsetTop * (1 - by)) / by, "down", 0.1); }
  }
  // By the fingers it waits for them to rest; out of sight, or far off again, it is given up.
  o.fire(o.el.office, "gesturestart");
  o.fire(o.el.office, "gesturechange", { scale: 1.6, clientX: 400, clientY: 300 });
  assert.ok(dense()[1] < k() - 0.1);
  o.rest();
  const seen = blocks.map((node) => { const r = o.seen(node); return r.x < 1020 && r.x + r.w > 0 && r.y < 1080 && r.y + r.h > 0; });
  assert.ok(seen.includes(false), "some are out of sight");
  dense().forEach((by, i) => near(by, seen[i] ? k() : 1, `${i}`, 1e-3));
  o.button("fit");
  assert.ok(dense()[1] > 1, "on the way back it stays as it is");
  o.arrive();
  assert.deepEqual(dense(), [1, 1, 1, 1, 1]);
  o.fire(o.node("ui"), "click"); o.arrive();
  o.orbit.reset();
  for (const node of blocks) for (const name of ["zoom", "scale", "translate"]) assert.equal(node.style[name] || "", "", name);
});

test("near by, a block that gets another place is seen there at once", () => {
  const o = office({ motion: true }), units = [team("ui", "a", "b"), team("win", "c"), team("docs", "d"), team("ops", "e")];
  o.draw(chat(...units), true);
  o.arrive(); o.rest();
  o.button("in"); o.button("in"); o.button("in"); o.arrive(); o.rest();
  const blocks = ["ui", "win", "docs", "ops"].map(o.pod), was = blocks.map((node) => node.style.left), { k } = o.orbit.camera();
  o.draw(chat(...units, team("qa", "f"), team("law", "g")));
  const near1 = blocks.filter((node, i) => Number(node.style.zoom || 1) > 1 && node.style.left !== was[i]);
  assert.ok(near1.length && o.orbit.camera().k === k, "some are painted large and have moved, and the camera is as near as it was");
  for (const node of near1) {
    const by = Number(node.style.zoom), [x, y] = node.style.translate.split(" ").map(parseFloat);
    near(x, ((node.offsetLeft + node.offsetWidth / 2) * (1 - by)) / by, "across", 0.1); near(y, (node.offsetTop * (1 - by)) / by, "down", 0.1);
  }
});

test("someone placed by themselves who becomes a lead leaves nothing of that place, or of its size up close, on the desk in their team", () => {
  const o = office({ motion: true }), others = [team("win", "c"), team("docs", "d")];
  o.draw(chat(desk("solo"), ...others), true);
  o.arrive(); o.rest();
  o.fire(o.node("solo"), "click"); o.button("in"); o.arrive(); o.rest();
  const node = o.node("solo"), NAMES = ["left", "top", "width", "height", "transform", "zoom", "scale", "translate", "--lx", "--ly", "--mx", "--my"], left = () => NAMES.map((name) => (name.startsWith("--") ? node.style.getPropertyValue(name) : node.style[name]) || "");
  assert.ok(!node.closest(".pod") && Number(node.style.zoom) > 1, "it was painted large");
  o.draw(chat(team("solo", "m"), ...others));
  o.arrive(); o.rest();
  assert.equal(o.node("solo"), node);
  assert.ok(node.closest(".pod"));
  assert.deepEqual(left(), NAMES.map(() => ""));
  // And back: they are on their own again, painted for where they stand now.
  o.draw(chat(desk("solo"), ...others));
  o.arrive(); o.rest();
  const { k } = o.orbit.camera(), r = o.seen(node);
  assert.ok(!node.closest(".pod") && ["left", "top", "width", "height"].every((name) => node.style[name]) && node.style.getPropertyValue("--lx"));
  near(Number(node.style.zoom || 1), k > 1 && r.x < 1020 && r.x + r.w > 0 && r.y < 1080 && r.y + r.h > 0 ? k : 1, "its size", 1e-3);
});

test("someone placed by themselves who joins a team stands where the team has them, near and far", () => {
  for (const near of [false, true]) {
    const o = office({ motion: true }), others = [team("win", "c"), team("docs", "d")];
    o.draw(chat(desk("solo"), team("ui", "a"), ...others), true);
    o.arrive(); o.rest();
    if (near) { o.fire(o.node("solo"), "click"); o.button("in"); o.arrive(); o.rest(); }
    const node = o.node("solo");
    o.draw(chat(team("ui", "a", "solo"), ...others));
    o.arrive(); o.rest();
    assert.ok(o.node("solo") === node && node.closest(".pod") === o.pod("ui"));
    for (const { host, th } of o.pod("ui").mesh) {
      const far = Math.hypot(parseFloat(host.style.left) + 40 - parseFloat(o.pod("ui").style.getPropertyValue("--lx")), parseFloat(host.style.top) + 40 - parseFloat(o.pod("ui").style.getPropertyValue("--ly")));
      assert.ok(Number.isFinite(far) && far > 100, `${host.dataset.key} at ${th}: ${host.style.left}, ${host.style.top}`);
    }
    // A small wheel is moved a little by the one it runs on (office-gears.js), and by nothing else.
    assert.deepEqual(["zoom", "scale", "translate", "width", "height"].map((name) => node.style[name] || ""), Array(5).fill(""));
    assert.doesNotMatch(node.style.transform || "", /translate3d/);
  }
});

test("a hand that takes hold on the way keeps the camera, and the end of its range changes nothing", () => {
  const o = office({ motion: true }), units = [team("ui", "a", "b"), team("win", "c"), team("docs", "d")];
  o.draw(chat(...units), true);
  o.arrive(); o.rest();
  // At the end of the range another press moves nothing, so the overview is still the overview.
  o.fire(o.el.office, "wheel", { deltaX: 0, deltaY: 1e4, deltaMode: 0, ctrlKey: true, clientX: 0, clientY: 0 });
  o.button("fit"); o.arrive();
  const fit = o.orbit.camera();
  if (fit.k <= 0.45) { o.button("out"); assert.deepEqual(o.orbit.camera(), fit); }
  for (let i = 0; i < 12; i++) o.button("in");
  o.arrive(); o.rest();
  const most = o.orbit.camera();
  o.runs.length = 0;
  o.button("in");
  assert.deepEqual([o.orbit.camera(), o.runs.length], [most, 0]);
  // Two fingers laid down on the way: no poll takes the camera on to where it was going.
  o.button("fit"); o.arrive();
  o.fire(o.node("ui"), "click");
  o.runs.findLast(({ node }) => node === o.el.floor).currentTime = 200;
  o.fire(o.el.office, "gesturestart");
  const held = o.orbit.camera();
  assert.equal(held.view, "free");
  o.draw(chat(...units));
  assert.deepEqual(o.orbit.camera(), held);
  // Someone who left while it was on its way: the floor is laid out once the hand rests, without waiting for another poll.
  o.button("fit"); o.arrive(); o.rest();
  o.fire(o.node("ui"), "click");
  const wide = o.pod("ui").offsetWidth;
  o.draw(chat(team("ui", "a", "b", "e", "f", "g"), ...units.slice(1)));
  assert.equal(o.pod("ui").offsetWidth, wide, "it waits for the camera");
  o.fire(o.el.office, "gesturestart");
  o.rest();
  assert.ok(o.pod("ui").offsetWidth !== wide || o.pod("ui").querySelectorAll(".worker").every((node) => node.style.left), "and is there when it rests");
});

test("the list of a team's others lies right beside their number, however near the camera is", () => {
  const o = office();
  o.draw(chat(team("ui", ..."123456789"), team("win", "c")), true);
  const more = o.pod("ui").querySelector(".pod-more"), pod = o.pod("ui"), px = (node, name) => parseFloat(node.style[name]);
  Object.defineProperties(more, { offsetWidth: { value: 72 }, offsetHeight: { value: 72 } });
  o.fire(more, "click");
  const opened = () => Object.defineProperties(o.el.corner.querySelector(".rest"), { offsetWidth: { value: 300 }, offsetHeight: { value: 80 } });
  let list = opened();
  for (const by of [1.01, 1.6, 1.4]) {
    o.orbit.zoom(by, 510, 400, true);
    // Its place is where its middle is: it is put about that by a transform (chat.css).
    const { x, y, k } = o.orbit.camera(), at = [(pod.offsetLeft + more.offsetLeft) * k + x, (pod.offsetTop + more.offsetTop) * k + y], half = 36 * k;
    const gap = (from, size, to) => Math.max(0, from - to - half, to - half - from - size), dx = gap(px(list, "left") + o.el.corner.offsetLeft, 300, at[0]), dy = gap(px(list, "top") + o.el.corner.offsetTop, 80, at[1]);
    near(Math.hypot(dx, dy), 8, `at ${k.toFixed(2)}`, 1.5);
  }
  // The corner it hangs on goes with the lower border of the window: step by step the list stays where the number is.
  Object.defineProperty(o.el.corner, "offsetTop", { get: () => o.room.height - 46 });
  o.el.app = o.page.add("div", { class: "app resizing" });
  for (const view of ["free", "all"]) {
    if (view === "all") { o.button("fit"); o.fire(more, "click"); list = opened(); }
    o.resize(1020, 1080);
    const apart = () => { const { x, y, k } = o.orbit.camera(); return [px(list, "left") + o.el.corner.offsetLeft - (pod.offsetLeft + more.offsetLeft) * k - x, px(list, "top") + o.el.corner.offsetTop - (pod.offsetTop + more.offsetTop) * k - y]; }, was = apart();
    assert.equal(o.orbit.camera().view, view);
    for (const high of [1070, 1050, 1020]) { o.resize(1020, high); const [x, y] = apart(), low = px(list, "top") + o.el.corner.offsetTop + 80; near(x, was[0], `${view}: ${high}, across`, 1.1); assert.ok(Math.abs(y - was[1]) <= 1.1 || Math.abs(low - (high - 10)) <= 1, `${view}: ${high}, down, or held by the border`); }
  }
});

test("a card that is due while the camera moves waits until it has arrived", () => {
  const o = office({ motion: true }), due = [], { setTimeout: later } = o.context;
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  o.arrive();
  // By what it does, not by its delay: the dial tells the time as well, after what is left of the second.
  o.context.setTimeout = (fn, ms) => (/drawPeek/.test(fn) ? (due.push(fn), 0) : later(fn, ms));
  o.fire(o.node("win"), "pointerover", { pointerType: "mouse", buttons: 0 });
  o.orbit.zoom(1.25);
  // Moving hid it; the pointer comes to rest on another while it is still on its way.
  o.fire(o.node("ui"), "pointerover", { pointerType: "mouse", buttons: 0 });
  due.splice(0).at(-1)();
  assert.equal(o.peek.hidden, true, "not where they were halfway");
  o.arrive();
  due.splice(0).at(-1)();
  assert.equal(o.peek.hidden, false);
});

test("a model too long for its place at a table is cut short there, at a word if it can be, and never run off its end", () => {
  const run = office().page.run, [cut, width] = ["cutArcModel", "seatWidth"].map(run);
  assert.equal(cut("Gemini 3.1 Pro Preview", 114, 12, / /g), "Gemini 3.1 Pro…");
  assert.equal(cut("Supercalifragilistic", 61, 12, / /g), "Superca…");
  assert.equal(cut("Opus 5.6", 1, 12, / /g), "", "not even one letter");
  for (const room of [40, 60, 80, 110]) assert.ok(width(cut("Gemini 3.1 Pro Preview", room, 12, / /g), 12) <= room);
});

test("the numbers and labels of the canvas are set in the floor's one unit, large enough to read in the overview", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ width: 760, height: 764, theme });
    o.draw(chat(...Array.from({ length: 6 }, (_, i) => (i ? team(`lead${i}`, `m${i}a`, `m${i}b`) : team("lead0", ..."123456789")))), true);
    assert.ok(12 * o.orbit.unit() * o.orbit.camera().k >= 12, theme);
    assert.equal(o.el.floor.style.getPropertyValue("--u"), `${o.orbit.unit()}px`);
    assert.ok(o.pod("lead0").querySelector(".pod-more .gear-more"), theme);
  }
  const chatCss = readFileSync(`${__dirname}/../chat.css`, "utf8");
  for (const [selector, size] of [["\\.pod-more", 12], ["\\.stage \\.room \\.zone-h", 13], ["\\.stage \\.room-at", 12]]) assert.match(chatCss, new RegExp(`${selector} \\{[^}]*font-size:\\s*calc\\(${size} \\* var\\(--u\\)\\);`));
  assert.doesNotMatch(chatCss, /@property --(?:k|u|tu|su|au)\b/, "nothing animates a size of text");
});

test("boss effort renders from speaker.effort or existing-session boss_effort fallback, and workspace usage lives in the header", () => {
  const o = office();
  const c = { ...chat(desk("solo")), host: "claude", boss_effort: "high" };
  c.messages = [{ id: "p1", kind: "prompt", time: at, speaker: { role: "manager", provider: "claude", model: "claude-opus-4-6" } }];
  o.draw(c, true);
  assert.deepEqual([o.state.bossRec.arc.model, o.state.bossRec.arc.effort], ["Opus 4.6", "high"]);
  // Message-level speaker.effort takes precedence over fallback.
  c.messages[0].speaker.effort = "medium";
  o.draw(c);
  assert.deepEqual([o.state.bossRec.arc.model, o.state.bossRec.arc.effort], ["Opus 4.6", "medium"]);
  // Usage is no longer mounted inside #boss in either orbit or linear.
  assert.equal(o.el.boss.querySelector(".boss-usage"), null);
  o.el.floor.dataset.layout = "linear";
  o.draw(c);
  assert.equal(o.el.floor.querySelector(".boss-usage"), null);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  assert.match(css, /\.fh-sum \.boss-usage \{[^}]*font-size: var\(--text-xs\)/);
  assert.match(css, /@container \(max-width: 720px\) \{\s*\.boss-usage-detail \{ display: none; \}/);
  assert.match(css, /\.fh-sum \.boss-usage \{ display: none; \}/);
});

test("legacy payloads without shown fall back to live rooms", () => {
  const o = office();
  // Legacy payload without `shown`: only urgent (running/review) rooms appear on canvas.
  o.draw({ ...chat(desk("one")), rooms: [talk("r-live", 2, { status: "running" }), talk("r-old", 2, { status: "idle" })] }, true);
  assert.deepEqual(o.el.rooms.children.map((n) => n.querySelector(".zone-title").textContent), ["评审"]);
  assert.equal(o.el.rooms.children.length, 1);
});

test("compact disc labels stay balanced during camera flight, clear the desk/figure, and meeting chairs fade in lockstep with figures", () => {
  const o = office({ width: 880, height: 740, theme: "clockwork", motion: true });
  const winLead = { ...desk("win", null, { status: "running" }), role: "Windows 托盘", swarm: { lead: null, status: "running", asking: 1 } };
  const w1 = { ...desk("w1", null, { status: "running" }), swarm: { lead: "win", status: "running", asking: 0 } };
  const others = Array.from({ length: 4 }, (_, i) => ({ ...desk(`d${i}`, null, { status: "idle" }), role: `任务面板${i}` }));
  o.draw(chat(winLead, w1, ...others), true);
  // Adding a new running meeting triggers a camera flight AND compact layout:
  // standName must still break "Windows 托盘" immediately (never leave raw text to orphan-wrap mid-flight),
  // and each occupied meeting seat must animate its chair with the exact same delay as its figure.
  o.runs.length = 0;
  o.draw({ ...chat(winLead, w1, ...others), rooms: [talk("r-new", 3, { status: "running", shown: true })] });
  const podName = o.pod("win").querySelector(".pod-name");
  assert.ok(["Windows 托盘", "Windows\n托盘"].includes(podName.textContent), `during camera flight Windows 托盘 stays cleanly split (got ${JSON.stringify(podName.textContent)})`);
  const seatNodes = [...o.el.rooms.children[0].querySelectorAll(".seat")];
  assert.equal(seatNodes.length, 3);
  seatNodes.forEach((seat, i) => {
    const chairAnim = o.runs.find(({ node }) => node === seat.querySelector(".l-chair"));
    const fig = seat.querySelector(".fig") || o.state.seatRecs.get(seat.dataset.key)?.fig;
    const figAnim = o.runs.find(({ node }) => node === fig);
    assert.ok(chairAnim && figAnim, `seat ${i}: both chair and figure animate`);
    assert.equal(chairAnim.timing.delay, figAnim.timing.delay, `seat ${i}: chair fades in lockstep with figure`);
    assert.equal(chairAnim.timing.duration, figAnim.timing.duration);
  });
  // Verify compact inPlate at u=2.6 keeps laptop clear above name, and labels stack above .scene (z-index: 7 > 6).
  const [RINGS, COMPACT_PLATES, inPlate] = ["RING", "COMPACT_PLATES", "inPlate"].map((n) => o.page.run(n));
  const at26 = inPlate(RINGS.lead, 2.6, COMPACT_PLATES.lead);
  const lapBot = at26.top + 0.329 * (at26.foot + 3) + 0.46 * 0.75 * at26.scene;
  assert.ok(at26.name - lapBot >= 8, `u=2.6 name (${at26.name.toFixed(1)}) stays cleanly below laptop (${lapBot.toFixed(1)})`);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  // Each line of text is lifted by itself; the team's head makes no layer, or its mark could not lie over the members.
  assert.match(css, /\.stage \.desk:not\(\.compact\) \.role:not\(:empty\) \{[^}]*z-index: 7;/);
  assert.match(css, /\.stage \.desk:not\(\.compact\) \.nm \{[^}]*z-index: 7;/);
  assert.match(css, /\.stage \.pod-toggle \{[^}]*z-index: 7;/);
  assert.doesNotMatch(/\.stage \.pod-h \{[^}]*\}/.exec(css)[0], /z-index/);
});

// ---- the pointer: what of a shape is asked for it, worked out from the path itself.
// Every piece of a path as points; arcs are cut into short lines.
function outlines(d) {
  const all = [], t = d.match(/[a-zA-Z]|-?[\d.]+/g) || [];
  let i = 0, x = 0, y = 0, op;
  const num = () => Number(t[i++]), to = (X, Y) => all.at(-1).push([(x = X), (y = Y)]);
  while (i < t.length) {
    if (/[a-zA-Z]/.test(t[i])) op = t[i++];
    if (op === "M") { all.push([]); to(num(), num()); op = "L"; }
    else if (op === "L") to(num(), num());
    else if (op === "l") to(x + num(), y + num());
    else if (op === "H") to(num(), y);
    else if (op === "V") to(x, num());
    else if (op === "Z") [x, y] = all.at(-1)[0];
    else if (op === "A" || op === "a") {
      const r = num(), [, , large, sweep] = [num(), num(), num(), num()], [x0, y0] = [x, y], X = num() + (op === "a" ? x0 : 0), Y = num() + (op === "a" ? y0 : 0);
      const long = Math.hypot(X - x0, Y - y0), up = Math.sqrt(Math.max(0, r * r - (long * long) / 4)) * (large === sweep ? -1 : 1), cx = (x0 + X) / 2 - (up * (Y - y0)) / long, cy = (y0 + Y) / 2 + (up * (X - x0)) / long;
      const from = Math.atan2(y0 - cy, x0 - cx); let by = Math.atan2(Y - cy, X - cx) - from;
      if (sweep && by <= 0) by += 2 * Math.PI; else if (!sweep && by >= 0) by -= 2 * Math.PI;
      for (let k = 1; k <= 64; k++) to(cx + r * Math.cos(from + (by * k) / 64), cy + r * Math.sin(from + (by * k) / 64));
    } else assert.fail(`${op} in ${d}`);
  }
  return all;
}
// Whether the pointer is on a `.hit`: in what its shapes fill, by the nonzero rule, or on the band's stroke.
function reach(area) {
  const [whole, band, ends] = area.children, fills = [whole, ends].filter((n) => n?.getAttribute("d")).map((n) => outlines(n.getAttribute("d")));
  const line = band?.getAttribute("d") ? outlines(band.getAttribute("d"))[0] : [], wide = Number(band?.getAttribute("stroke-width")) / 2;
  const [left, top, w, h] = area.getAttribute("viewBox").split(" ").map(Number);
  const wound = (paths, x, y) => { let n = 0; for (const p of paths) p.forEach(([ax, ay], i) => { const [bx, by] = p[(i + 1) % p.length]; if (ay <= y !== by <= y && x < ax + ((y - ay) / (by - ay)) * (bx - ax)) n += by > ay ? 1 : -1; }); return n !== 0; };
  const on = (x, y) => line.some(([ax, ay], i) => { const [bx, by] = line[i + 1] || [ax, ay], l = (bx - ax) ** 2 + (by - ay) ** 2, k = l ? Math.min(1, Math.max(0, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / l)) : 0; return Math.hypot(x - ax - k * (bx - ax), y - ay - k * (by - ay)) <= wide; });
  return { box: [left, top, w, h], has: (x, y) => x >= left && x <= left + w && y >= top && y <= top + h && (fills.some((one) => wound(one, x, y)) || on(x, y)) };
}
// Along every line across it the pointer changes going in and coming out, and never for a few pixels between.
function noGaps({ box: [left, top, w, h], has }, what) {
  for (let y = top + 1; y < top + h; y += 7) {
    let out = null, seen = false;
    for (let x = left; x <= left + w; x += 4) {
      if (!has(x, y)) { if (seen) out ??= x; continue; }
      if (out !== null) assert.ok(x - out >= 32, `${what}: at ${y.toFixed(0)} the pointer changes for ${x - out}px, from ${out.toFixed(0)}`);
      [seen, out] = [true, null];
    }
  }
}

test("each of them has one still shape for the pointer, out to the tips of their teeth and with no gap in it, in every theme", () => {
  for (const theme of ["clockwork", "tide", "fan"]) for (const n of [1, 2, 3, 5, 7, 9]) {
    const o = office({ theme }), G = o.page.run("OfficeGears"), what = `${theme}, ${n}`;
    const people = (minute) => [crew("t", n), crew("u", 2), [desk("solo")]].map((list, i) => list.map((d) => ({ ...d, last_prompted: when(i), last_active: when(minute) })));
    o.draw(chat(...people(0)), true);
    const area = o.node("t").querySelector(".hit"), at = reach(area), shape = () => area.children.map((c) => c.getAttribute("d")).join();
    noGaps(at, what);
    noGaps(reach(o.node("solo").querySelector(".hit")), `${what}, on their own`);
    const pod = o.pod("t"), [cx, cy] = ["--lx", "--ly"].map((k) => parseFloat(pod.style.getPropertyValue(k))), small = G.wheel(G.TEETH.member).tip;
    if (theme === "clockwork") {
      const tips = G.wheel(G.TEETH.lead).tip;
      for (let a = 0; a < 6.28; a += 0.1) assert.ok(at.has(tips * Math.cos(a), tips * Math.sin(a)), `${what}: the lead's own teeth`);
      for (const node of [...pod.querySelectorAll(".worker"), pod.querySelector(".pod-more")].filter((one) => one && !one.hidden && one.style.left)) for (let a = 0; a < 6.28; a += 0.2) {
        const [r, half] = node.className.includes("pod-more") ? [G.wheel(G.TEETH.count).tip, 0] : [small, G.FACE / 2], x = parseFloat(node.style.left) + half - cx + r * Math.cos(a), y = parseFloat(node.style.top) + half - cy + r * Math.sin(a);
        assert.ok(at.has(x, y), `${what}: ${node.dataset.key || "+N"} lies on the team's shape`);
      }
    }
    // While they stand where they stood a poll leaves it alone, whatever they did meanwhile.
    const was = shape();
    const place = () => ["left", "top"].map((k) => o.node("t-0").style[k]).join(), stood = place();
    o.draw(chat(...people(9)));
    assert.equal(place(), stood, `${what}: nobody moved`);
    assert.deepEqual([o.node("t").querySelector(".hit") === area, shape() === was], [true, true], `${what}: the same shape`);
  }
});

test("a meeting's shape for the pointer holds the table as far as it goes, everyone at it, and the pinion", () => {
  const o = office(), G = o.page.run("OfficeGears"), svg = (tag, attrs, ...children) => { const n = o.page.document.createElementNS("", tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...children); return n; };
  const plans = [1, 2, 3, 4, 12].flatMap((n) => [[175, 1], [175, 1.3], [165, 2.45], [132.4, 3.5]].map((cut) => [`${n} seats of ${cut}`, G.meeting(n, ...cut)]));
  for (const [what, plan] of plans) {
    const wheel = G.wheel(plan.Z), pinion = G.wheel(plan.z), ends = (k) => plan.parts.map((p) => [p[k] - p[k + 2] - p[4], p[k] + p[k + 2] + p[4]]).flat(), [xs, ys] = [ends(0), ends(1)];
    const [left, top] = [Math.min(...xs) - 20, Math.min(...ys) - 20];
    const zone = reach(svg("svg", { viewBox: [left, top, Math.max(...xs) + 20 - left, Math.max(...ys) + 20 - top].join(" ") }, svg("path", { d: G.zone(plan) })));
    noGaps(zone, what);
    for (let a = 0; a < 6.28; a += 0.2) assert.ok(zone.has(plan.pin[0] + pinion.tip * Math.cos(a), plan.pin[1] + pinion.tip * Math.sin(a)), `${what}: the pinion's teeth`);
    assert.ok(G.pinned(plan.z) >= pinion.tip);
    for (let a = 0; a < 6.28; a += 0.2) assert.ok(zone.has(plan.pin[0] + (G.pinned(plan.z) - 0.5) * Math.cos(a), plan.pin[1] + (G.pinned(plan.z) - 0.5) * Math.sin(a)), `${what}: and all of where the number is clicked`);
    for (let a = -plan.half; a <= plan.half; a += plan.half / 20) assert.ok(zone.has(wheel.tip * Math.sin(a), wheel.tip * Math.cos(a)), `${what}: the table's teeth at ${a}`);
    // What each place has of its own (office-look.css, ::before) leans as they do, and lies within that wherever the table swings: at its edge nothing changes.
    for (const { a } of plan.seats) for (const by of [-G.SWING, 0, G.SWING]) for (let i = 0; i <= 13; i++) for (const side of [-plan.cut.seat / 2, plan.cut.seat / 2]) {
      const up = 8 - plan.cut.deep + (i / 13) * (plan.cut.deep + plan.cut.head + 16);
      const r = plan.R - up, t = a + by;
      assert.ok(zone.has(r * Math.sin(t) + side * Math.cos(t), r * Math.cos(t) - side * Math.sin(t)), `${what}: the place at ${a}, ${up} up, as it swings by ${by}`);
    }
  }
});

test("the pointer's shape goes with the theme, and a team of nobody but a number has one as well", () => {
  const o = office(), root = o.page.document.documentElement, shape = () => o.state.roomRecs.get("r").el.querySelector(".hit").children[0].getAttribute("d");
  o.draw({ ...chat(desk("solo")), rooms: [talk("r", 3)] }, true);
  const table = shape();
  assert.ok(table, "the table's own");
  for (const theme of ["tide", "fan", "clockwork"]) {
    root.dataset.officeTheme = theme;
    o.draw();
    assert.equal(shape(), table, `${theme}: it is the same table in every look`);
  }
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme });
    o.draw(chat(crew("t", 3).map((d) => (d.key === "t" ? d : { ...d, status: "failed" })), desk("solo")), true);
    const pod = o.pod("t"), more = pod.querySelector(".pod-more"), at = reach(o.node("t").querySelector(".hit"));
    assert.ok(!more.hidden && !pod.querySelectorAll(".worker").some((n) => n.isConnected && !n.hidden), `${theme}: a number and no face`);
    noGaps(at, `${theme}, only a number`);
    assert.ok(at.has(...["left", "top"].map((k, i) => parseFloat(more.style[k]) - parseFloat(pod.style.getPropertyValue(["--lx", "--ly"][i])))), `${theme}: the number is on it`);
  }
});

test("teeth, water, figures and text let the pointer through; only still shapes and what has a click of its own take it", () => {
  const css = ["chat.css", "office-look.css"].map((name) => readFileSync(`${__dirname}/../${name}`, "utf8")).join("\n").replace(/\/\*[\s\S]*?\*\//g, "");
  const takes = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, , body]) => /pointer-events: (?!none)/.test(body)).map(([, selector]) => selector.trim()).filter((s) => /\.stage|\.hit|\.desk|\.worker|\.room|\.bench|\.seat/.test(s));
  for (const selector of takes) assert.doesNotMatch(selector, /path|\.bench|\.gear|\.trim|\.fig|\.part|\.finished-face|\.label|\.st\b|\.cli|\.frame|\.chain|\.stream|\.wave/, `${selector} moves or has no plain edge`);
  assert.ok(takes.includes(".hit :is(.whole, .ends)") && takes.includes(".hit .band"));
  assert.match(css, /\.stage :is\(\.room \.mscene, \.pod-more\) \* \{ pointer-events: none; \}/);
  // A leaf of the fan goes beyond the round its member stands on, and all of it is theirs: what is beside it would be the lead's, or nobody's.
  assert.match(readFileSync(`${__dirname}/../office-look.css`, "utf8"), /\n\.gear-outline \.fn-slice-body \{ pointer-events: all; /);
  assert.match(css, /\.stage > \.floor \.desk \{ pointer-events: none; \}/);
  // `*` is no pseudo-element, and seats and numbers are held by theirs: a room on its way out has to say both, and not within :is(), which drops it.
  assert.match(css, /\.stage \.room\.closing \*, \.stage \.room\.closing \*::before \{ pointer-events: none !important; \}/);
});

// ---- fan: the members of a team are the leaves of one (chat-office.js, leaves). Measured from where they are drawn, not from their springs.
const FRAME = 1000 / 60;
// Everyone in a team as they are drawn now, by key: where they point from their lead, half their width, and whether they have left.
const fanOf = (o, lead) => {
  const pod = o.pod(lead), [cx, cy] = ["--lx", "--ly"].map((name) => parseFloat(pod.style.getPropertyValue(name))), half = o.page.run("OfficeGears").FACE / 2;
  return Object.fromEntries(pod.querySelectorAll(".worker").filter((n) => n.gear).map((n) => {
    const [dx, dy] = (n.style.translate || "0px 0px").split(" ").map(parseFloat);
    return [n.dataset.key, { a: Math.atan2(parseFloat(n.style.top) + half + dy - cy, parseFloat(n.style.left) + half + dx - cx), half: n.gear.halfStep, size: n.style.scale ? Number(n.style.scale) : 1, hidden: n.style.visibility === "hidden", gone: n.hasAttribute("data-gone"), node: n }];
  }));
};
const swept = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
// What the motion leaves on a node: nothing, once it is over. A desk on its own is a block, which the camera gives a size (translate, scale).
const traces = (o) => o.el.floor.querySelectorAll(".desk, .pod-more, .gear, .gear b").filter((n) => (!(n.classList.contains("desk") && !n.closest(".pod")) && (n.style.translate || n.style.scale)) || n.style.rotate || n.style.visibility || n.hasAttribute("data-gone") || n.inert);
const crewed = (keys) => chat(team("t", ...keys).map((d) => ({ ...d, last_prompted: when(d.key === "t" ? 0 : Number(d.key.slice(1))) })), desk("solo"));
const fanned = (keys) => { const o = office({ theme: "fan", motion: true }); o.draw(crewed(keys), true); o.run(1500); assert.deepEqual(traces(o), []); return o; };
// Lets a team move frame by frame until it is still, and says how it was in each of them. No one is further from where they were than a
// quick hand of a fan: a leap of half a place would be 0.15.
function film(o, { ms = 2000, before = fanOf(o, "t"), what = "" } = {}) {
  const seen = [before];
  for (let t = 0; t < ms && o.queue.length; t += FRAME) {
    o.run(FRAME * 0.9);
    const now = fanOf(o, "t"), last = seen.at(-1);
    for (const key of Object.keys(now)) if (last[key] && !now[key].hidden && !last[key].hidden) {
      assert.ok(swept(now[key].a, last[key].a) < 0.11, `${what}: ${key} leaps by ${swept(now[key].a, last[key].a).toFixed(3)} at ${Math.round(t)}ms`);
      assert.ok(Math.abs(now[key].half - last[key].half) < 0.09, `${what}: ${key} is ${last[key].half.toFixed(3)} and then ${now[key].half.toFixed(3)} wide at ${Math.round(t)}ms`);
    }
    seen.push(now);
  }
  assert.equal(o.queue.length, 0, `${what}: and then no frame is asked for`);
  assert.deepEqual(traces(o).map((n) => n.className), [], `${what}: nothing of it is left`);
  return seen;
}
// They end where a team of the same people stands that never moved. Who of them has which place is decided elsewhere.
const settled = (o, keys, what) => {
  const [now, then] = [o, fanned(keys)].map((one) => fanOf(one, "t")), rest = Object.values(now);
  assert.deepEqual(Object.keys(now).sort(), [...keys].sort(), what);
  for (const one of Object.values(then)) {
    const i = rest.findIndex(({ a, half }) => swept(a, one.a) < 1e-3 && Math.abs(half - one.half) < 1e-3);
    assert.ok(i >= 0, `${what}: somebody at ${one.a.toFixed(3)}, ${one.half.toFixed(3)} wide`);
    rest.splice(i, 1);
  }
};

test("in fan whoever joins opens out of the others like a leaf of a fan, a little too far and back, and they make room as it does", () => {
  const o = fanned(["w1", "w2", "w3"]), before = fanOf(o, "t");
  o.draw(crewed(["w1", "w2", "w3", "w4"]));
  const first = fanOf(o, "t");
  assert.ok(first.w4.hidden || first.w4.size < 0.1, "not there before it opens");
  for (const key of ["w1", "w2", "w3"]) assert.ok(swept(first[key].a, before[key].a) < 1e-3, `${key} has not moved yet`);
  const seen = film(o, { before: first, what: "joins" }), end = seen.at(-1), wide = seen.map(({ w4 }) => w4.half / end.w4.half);
  assert.ok(seen.length * FRAME > 400 && seen.length * FRAME < 1400, `${Math.round(seen.length * FRAME)}ms`);
  assert.ok(Math.max(...wide) > 1.04 && Math.max(...wide) < 1.3, `goes ${Math.max(...wide).toFixed(2)} as wide as it is`);
  assert.ok(wide.findIndex((w) => w > 0.9) * FRAME < 350, "and is nearly open soon");
  // The gaps are the same at any moment: each is as far from the next as both are wide.
  for (const frame of seen.slice(1)) {
    const row = Object.values(frame).filter(({ hidden }) => !hidden).sort((p, q) => p.a - q.a).sort((p, q) => Math.sin(p.a - frame.w2.a) - Math.sin(q.a - frame.w2.a));
    row.slice(1).forEach((one, i) => assert.ok(Math.abs(swept(one.a, row[i].a) - one.half - row[i].half) < 2e-3, "no gap and no overlap between two of them"));
  }
  settled(o, ["w1", "w2", "w3", "w4"], "joined");
});

test("in fan whoever leaves closes where they stood, out of everyone's reach, and then is gone and the others have closed up", () => {
  const o = fanned(["w1", "w2", "w3", "w4"]), before = fanOf(o, "t"), left = before.w2.node;
  o.draw(crewed(["w1", "w3", "w4"]));
  const first = fanOf(o, "t");
  assert.ok(first.w2?.node === left && first.w2.gone && left.inert === true, "seen, but neither clicked nor reached by the keyboard or a screen reader");
  for (const key of Object.keys(before)) assert.ok(swept(first[key].a, before[key].a) < 1e-3, `${key} has not moved yet`);
  const seen = film(o, { before: first, what: "leaves" }), sizes = seen.map(({ w2 }) => w2?.half ?? 0);
  assert.ok(sizes.every((half, i) => !i || half <= sizes[i - 1] + 1e-3), "it only closes");
  assert.ok(!left.parentNode && !left.gear && left.inert === false, "gone, and its wheel with it");
  settled(o, ["w1", "w3", "w4"], "left");
  // Whoever is counted instead of seen closes in the same way, as does the number.
  const many = fanned(Array.from({ length: 9 }, (_, i) => `w${i + 1}`)), more = many.pod("t").querySelector(".pod-more");
  assert.equal(more.textContent, "+2");
  many.draw(crewed(Array.from({ length: 7 }, (_, i) => `w${i + 3}`)));
  assert.ok(more.hasAttribute("data-gone") && more.textContent === "+2", "it says what it said until it has closed");
  film(many, { what: "number" });
  assert.ok(more.hidden && !more.hasAttribute("data-gone"));
});

test("another theme while a team in fan moves and the camera is on its way: what comes and goes is settled at once, and no wheel of the other theme is drawn as a leaf", () => {
  const drawing = (o) => o.pod("t").querySelectorAll(".worker").map((n) => n.gear.b.querySelectorAll("path").map((path) => path.getAttribute("d")));
  for (const theme of ["clockwork", "tide"]) for (const away of [false, true]) {
    const o = fanned(["w1", "w2", "w3", "w4"]), then = office({ theme, motion: true });
    o.draw(crewed(["w1", "w3", "w4", "w5"]));
    o.fire(o.node("t"), "click");
    o.run(FRAME * 2);
    assert.ok(traces(o).length && o.el.floor.querySelectorAll("[data-gone]").length, `${theme}: on the way`);
    if (away) Object.defineProperty(o.el.office, "clientWidth", { value: 0, configurable: true }); // another page lies where the floor was
    o.look(theme);
    if (away) { o.run(FRAME * 20); delete o.el.office.clientWidth; o.draw(); }
    assert.deepEqual(traces(o).map((n) => n.className), [], `${theme}: at once`);
    o.run(FRAME * 20);
    then.draw(crewed(["w1", "w3", "w4", "w5"]), true);
    assert.deepEqual(drawing(o).map((paths) => paths.length), drawing(then).map((paths) => paths.length), theme);
    assert.deepEqual(new Set(drawing(o).flat()), new Set(drawing(then).flat()), `${theme}: everyone's wheel is as on a page that opens in it`);
  }
});

test("in fan whoever is still closing has no say any more in what the line to their team tells", () => {
  const o = office({ theme: "fan", motion: true }), at = (keys, busy) => { const c = crewed(keys); return { ...c, desks: c.desks.map((d) => ({ ...d, asking: 0, status: d.key === busy ? "running" : "idle" })) }; }, line = () => o.el.wires.children.map((n) => n.className).filter((name) => /run/.test(name)).length;
  o.draw(at(["w1", "w2", "w3"], "w3"), true);
  o.run(1500);
  assert.equal(line(), 1);
  o.draw(at(["w1", "w2"]));
  assert.ok(fanOf(o, "t").w3.gone && line() === 0, "the one at work has left");
  o.run(2000);
  assert.equal(line(), 0);
});

test("in tide whoever goes is taken back by the water, whether they are only put away behind the number or not in the conversation any more", () => {
  const keys = (n, from = 1) => Array.from({ length: n }, (_, i) => `w${i + from}`), images = (o) => o.pod("t").querySelectorAll(".gone").length;
  const o = office({ theme: "tide", motion: true });
  o.page.document.timeline = { currentTime: 0 };
  o.draw(crewed(keys(4)), true);
  o.page.document.timeline.currentTime = 3000;
  o.draw(crewed(keys(3)));
  assert.deepEqual([images(o), Boolean(o.state.deskRecs.get("w4"))], [1, false], "not there any more");
  const many = office({ theme: "tide", motion: true });
  many.page.document.timeline = { currentTime: 0 };
  many.draw(crewed(keys(7)), true);
  many.page.document.timeline.currentTime = 3000;
  const more = crewed(keys(8));
  many.draw({ ...more, desks: more.desks.map((d) => (d.key === "w8" ? { ...d, status: "running", last_prompted: when(9) } : d)) });
  assert.ok(images(many) === 1 && many.state.deskRecs.size > 8, "behind the number");
});

test("a message that is nobody's on the canvas, while the number of the others goes: it is passed over, and what else came is told", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const o = office({ theme, motion: true }), people = crewed(["w1", "w2"]), as = (status) => ({ ...people, desks: people.desks.map((d) => (d.key === "w2" ? { ...d, status, swarm: { ...d.swarm, status }, last_prompted: when(9) } : d)) });
    o.page.document.timeline = { currentTime: 0 };
    Object.assign(o.context, { MAX_FLIGHTS: 8, eventText: (m) => ({ text: m.text }), plain: (text) => text, isReport: () => false, isSender: () => false });
    o.state.ready = true;
    o.page.add("div", { id: "announce" });
    o.draw(as("failed"), true);
    assert.equal(o.pod("t").querySelector(".pod-more").hidden, false, `${theme}: one behind the number`);
    o.page.document.timeline.currentTime = 3000;
    o.runs.length = 0;
    const messages = [{ id: "handoff", kind: "notice", desk: null, text: "交接" }, { id: "other", kind: "reply", desk: "not drawn", text: "别处" }, { id: "said", kind: "reply", desk: "solo", text: "好了" }];
    const next = { ...as("running"), messages };
    o.draw(next);
    assert.equal(o.pod("t").querySelector(".pod-more").hidden, true, theme);
    if (theme === "tide") assert.equal(o.pod("t").querySelectorAll(".pod-more.gone").length, 1, "its image is on its way out");
    o.context.ingest(next, o.state.ctx, false); // as chat.js does once all is drawn
    assert.ok(o.runs.some(({ node }) => /\b(ride|say|cargo)\b/.test(node.className) || node.closest?.(".chain")), `${theme}: what the third of them said is on its way`);
  }
});

test("in fan the number of the others has its place at once, also while the camera is on its way", () => {
  const o = fanned(["w1", "w2", "w3"]), people = crewed(["w1", "w2", "w3", "w4"]), more = () => o.pod("t").querySelector(".pod-more");
  o.fire(o.node("t"), "click");
  o.draw({ ...people, desks: people.desks.map((d) => (d.key === "w4" ? { ...d, status: "failed", swarm: { ...d.swarm, status: "failed" } } : d)) });
  assert.deepEqual([more().hidden, Boolean(more().style.left && more().style.top)], [false, true]);
  o.run(2000);
  o.arrive();
  settled(o, ["w1", "w2", "w3"], "and nobody else has gone anywhere");
});

test("another theme and less motion in one go: everyone is there in the new theme and stands still", () => {
  const themes = ["clockwork", "tide", "fan"], people = crewed(["w1", "w2"]), half = { ...people, desks: people.desks.map((d) => (d.key === "w1" ? { ...d, status: "running" } : d)) };
  for (const from of themes) for (const to of themes.filter((one) => one !== from)) for (const floor of [people, half]) {
    const o = office({ theme: from, motion: true }), still = o.context.reduceMotion, drawn = (one) => one.pod("t").querySelectorAll(".worker").map((n) => n.gear.b.querySelectorAll("path").length);
    o.context.ANAppearance = { uiReducedMotion: still };
    o.draw(floor, true);
    o.run(1500);
    still.matches = true;
    o.look(to);
    o.run(FRAME * 3);
    const then = office({ theme: to, motion: true });
    then.draw(floor, true);
    assert.deepEqual([traces(o).length, drawn(o), o.page.document.documentElement.hasAttribute("data-still")], [0, drawn(then), true], `${from} to ${to}`);
    still.matches = false;
    o.look(from);
    then.look(from);
    assert.deepEqual(drawn(o), drawn(then), `${to} back to ${from}`);
  }
});

test("in fan several who join open one after the other", () => {
  const o = fanned(["w1"]);
  o.draw(crewed(["w1", "w2", "w3", "w4"]));
  const seen = film(o, { before: fanOf(o, "t"), what: "several" }), open = ["w2", "w3", "w4"].map((key) => seen.findIndex((frame) => frame[key].half > 0.15) * FRAME).sort((a, b) => a - b);
  assert.ok(open[0] > 0 && open[1] - open[0] >= FRAME && open[2] - open[1] >= FRAME, open.map(Math.round).join());
  assert.ok(open[2] - open[0] < 250, "only just");
  settled(o, ["w1", "w2", "w3", "w4"], "several");
});

test("in fan whoever comes or goes on the way, or a hand that draws the team, goes on from where everyone is and as fast as they are", () => {
  for (const [what, next] of [["another joins", ["w1", "w2", "w3", "w4", "w5"]], ["another leaves", ["w2", "w3", "w4"]], ["the same leaves again", ["w1", "w2", "w3"]], ["one goes and one comes", ["w1", "w3", "w4", "w5"]]]) for (const ms of [60, 140, 260]) {
    const o = fanned(["w1", "w2", "w3"]);
    o.draw(crewed(["w1", "w2", "w3", "w4"]));
    o.run(ms);
    const was = fanOf(o, "t");
    o.run(FRAME * 0.9);
    const now = fanOf(o, "t");
    o.draw(crewed(next));
    const same = fanOf(o, "t");
    for (const key of Object.keys(now)) assert.ok(swept(same[key].a, now[key].a) < 2e-3 && Math.abs(same[key].half - now[key].half) < 2e-3, `${what} after ${ms}ms: ${key} stays where it is`);
    o.run(FRAME * 0.9);
    const then = fanOf(o, "t");
    for (const key of Object.keys(now)) if (then[key] && !now[key].hidden) assert.ok(Math.abs(swept(then[key].a, same[key].a) - swept(now[key].a, was[key].a)) < 0.03, `${what} after ${ms}ms: ${key} goes on as fast`);
    film(o, { before: then, what });
    settled(o, next, what);
  }
  const o = fanned(["w1", "w2", "w3"]), pod = o.pod("t");
  o.draw(crewed(["w1", "w2", "w3", "w4"]));
  o.run(100);
  const now = fanOf(o, "t");
  o.take(o.node("t"), 30, 20);
  const held = fanOf(o, "t");
  for (const key of Object.keys(now)) assert.ok(swept(held[key].a, now[key].a) < 1e-3, `${key} is not disturbed by a hand`);
  o.run(600);
  assert.ok(pod.style.transform.includes("translate3d(") && !pod.style.transform.startsWith("translate3d(0.00px, 0.00px"), "it is drawn aside");
  assert.ok(Object.values(fanOf(o, "t")).every(({ hidden, size }) => !hidden && size > 0.9), "and has opened meanwhile");
  o.fire(o.node("t"), "pointerup", { clientX: 530, clientY: 520 });
  o.run(4000);
  assert.deepEqual([traces(o), o.queue.length], [[], 0]);
  settled(o, ["w1", "w2", "w3", "w4"], "drawn");
});

test("in fan nothing is played for a page that opens, a poll, another theme or another view", () => {
  const keys = ["w1", "w2", "w3", "w4"], o = office({ theme: "fan", motion: true }), people = crewed(keys), calm = (what) => { assert.deepEqual(traces(o).map((n) => n.className), [], what); return fanOf(o, "t"); };
  o.draw(people, true);
  const first = calm("opened");
  o.run(FRAME * 2);
  const same = (what) => { const now = calm(what); for (const key of keys) assert.ok(now[key].a === first[key].a && now[key].half === first[key].half, `${what}: ${key}`); };
  same("a frame later");
  for (const status of ["running", "idle"]) { o.draw({ ...people, desks: people.desks.map((d) => ({ ...d, status, last_active: when(9) })) }); same(`polled, ${status}`); }
  for (const theme of ["clockwork", "fan", "tide", "fan"]) { o.look(theme); if (theme === "fan") same("back in fan"); else calm(theme); }
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  assert.deepEqual(traces(o).map((n) => n.className), [], "linear");
  orbit.onclick();
  same("back from linear");
});

test("with less motion wanted a team in fan is at once as it will be", () => {
  const o = office({ theme: "fan", motion: true });
  o.draw(crewed(["w1", "w2", "w3"]), true);
  o.run(1500);
  o.context.reduceMotion.matches = true;
  for (const keys of [["w1", "w2", "w3", "w4", "w5"], ["w2", "w5"], ["w1", "w2", "w3"]]) {
    o.draw(crewed(keys));
    assert.deepEqual(traces(o).map((n) => n.className), [], keys.join());
    settled(o, keys, keys.join());
  }
  // Also when it is asked for on the way.
  o.context.reduceMotion.matches = false;
  o.draw(crewed(["w1", "w2", "w3", "w4"]));
  o.run(80);
  assert.ok(traces(o).length);
  o.context.reduceMotion.matches = true;
  o.run(FRAME * 2);
  assert.deepEqual(traces(o).map((n) => n.className), []);
  settled(o, ["w1", "w2", "w3", "w4"], "on the way");
});

test("in fan whoever is still closing is let go by another theme, the list, another conversation or the end of the team", () => {
  const ways = {
    clockwork: (o) => o.look("clockwork"), tide: (o) => o.look("tide"),
    linear: (o) => o.page.document.getElementById("floor-layout").children[1].onclick(),
    conversation: (o) => o.draw(chat(desk("else")), true), "the team": (o) => o.draw(chat(desk("solo"))),
  };
  for (const [what, leave] of Object.entries(ways)) {
    const o = fanned(["w1", "w2", "w3", "w4"]), { node } = fanOf(o, "t").w2;
    o.draw(crewed(["w1", "w3", "w4", "w5"]));
    o.run(70);
    assert.ok(node.parentNode && traces(o).length, `${what}: on the way`);
    leave(o);
    o.run(3000);
    assert.deepEqual([traces(o).map((n) => n.className), o.queue.length], [[], 0], what);
    assert.ok(!o.el.floor.contains(node) && !node.gear && !node.inert, `${what}: nobody is kept`);
  }
});

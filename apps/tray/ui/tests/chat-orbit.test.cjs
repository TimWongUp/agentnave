"use strict";
// Orbit's floor plan and camera, driven through the real chat-swarm.js and chat-office.js. The page has no
// layout engine, so every block's size is given here; where it goes and what the camera does is the code's.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

// Cells and teams get their size from the code; the rest is given.
const SIZE = { boss: [350, 420], room: [300, 240], scene: [252, 212], stage: [1020, 1080] };
// `text`: how much of a block's height is text and grows with it. `motion`: the camera glides, and `o.arrive()` ends it.
function office({ width = SIZE.stage[0], height = SIZE.stage[1], text = 0, motion = false } = {}) {
  const page = createPage({});
  const { context, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  const has = (node, name) => node.classList.contains(name);
  const placed = (node) => ["boss", "pod", "room", "desk"].find((name) => has(node, name));
  const room = { width, height };
  const cell = (name) => parseFloat(floor.style.getPropertyValue(name)) || 0;
  const sizeOf = (node) => {
    if (node.hidden) return [0, 0];
    if (has(node, "office")) return [room.width, room.height];
    if (has(node, "conv")) return [420, 1080];
    if (has(node, "pod")) return [parseFloat(node.style.width) || 0, parseFloat(node.style.height) || 0];
    if (has(node, "desk")) { const side = cell(has(node, "worker") ? "--r" : "--R"); return [2 * side, Math.sqrt(3) * side]; }
    const [w, h] = SIZE[has(node, "scene") ? "scene" : placed(node)] || [0, 0];
    return [w, Math.round(h * (1 + text * ((parseFloat(floor.style.getPropertyValue("--u")) || 1) - 1)))];
  };
  const define = (name, get) => Object.defineProperty(proto, name, { configurable: true, get });
  define("offsetWidth", function () { return sizeOf(this)[0]; });
  define("offsetHeight", function () { return sizeOf(this)[1]; });
  define("clientWidth", function () { return sizeOf(this)[0]; });
  define("clientHeight", function () { return sizeOf(this)[1]; });
  define("offsetLeft", function () { return parseFloat(this.style.left) || 0; });
  define("offsetTop", function () { return has(this, "boss-actions") ? 330 : parseFloat(this.style.top) || 0; });
  define("clientLeft", () => 0);
  define("clientTop", () => 0);
  define("offsetParent", function () { for (let n = this.parentNode; n; n = n.parentNode) if (placed(n) || has(n, "floor")) return n; return null; });
  define("isConnected", function () { return document.documentElement.contains(this); });
  define("nextSibling", function () { const all = this.parentNode?.children || []; return all[all.indexOf(this) + 1] || null; });
  Object.assign(proto, {
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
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
  const switcher = page.add("div", { id: "floor-layout" });
  for (const layout of ["orbit", "linear"]) page.add("button", { "data-layout": layout }, switcher);
  const el = { office: stage, floor, corner, boss: zone("section", "zone boss", floor), direct, desks: zone("div", "desks", floor), rooms: zone("div", "rooms", floor),
    wires: zone("svg", "", floor), fx: zone("div", "fx", floor), deskCount: zone("span", ""), head: zone("header", ""), drawer: zone("aside", "conv") };
  const state = { groupsData: [], drawer: { kind: "all" }, ready: true, bossRec: null, deskRecs: new Map(), roomRecs: new Map(), seatRecs: new Map(), closing: new Map(), known: new Set() };
  const figure = () => document.createElement("span");
  const opened = [];
  Object.assign(context, context.AN, {
    el, state, FIG: 100, DONE_FOR: 8000, UNKNOWN_MODEL_NOTE: "", deskChar: () => "codex", reduceMotion: { matches: true }, overlay: { matches: false },
    stored: () => null, store() {}, requestAnimationFrame: (fn) => fn(),
    ART: { ...context.AN.art, character: () => "codex", figure, head: figure, lid: figure, url: (p) => p, version: () => 1 },
    Laptop: { create: () => Object.assign(document.createElement("i"), { laptop: { dress() {} } }) },
    ResizeObserver: class { observe() {} unobserve() {} },
    getComputedStyle: () => ({ transform: "none", getPropertyValue: (name) => ({ "--dur-camera": "620ms", "--ease-camera": " ease" })[name] || "", columnGap: "0", gridTemplateColumns: "1fr" }),
  });
  const glides = [], runs = [];
  if (motion) {
    context.reduceMotion.matches = false;
    context.AN.isHidden = () => false;
    context.Element = { prototype: { animate() {} } };
    proto.animate = function (frames, timing) { const run = { node: this, frames, timing, finished: Promise.resolve(), cancel() {} }; runs.push(run); return run; };
    context.setTimeout = (fn, ms) => (ms > 600 && ms < 700 ? glides.push(fn) : 0);
    context.clearTimeout = (id) => { if (id) glides[id - 1] = null; };
  }
  const arrive = () => { for (const fn of glides.splice(0)) fn?.(); };
  const draw = (chat = state.chat, newGroup = false) => {
    state.chat = chat;
    const listed = [...chat.desks, ...(chat.optimized?.desks || [])];
    const ctx = state.ctx = { c: chat, desks: new Map(listed.map((d) => [d.key, d])), drawn: new Set(chat.desks.map((d) => d.key)),
      rooms: new Map(chat.rooms.map((r) => [r.id, r])), fullRooms: new Set(chat.rooms.map((r) => r.id)), aliases: new Map() };
    context.renderOffice(chat, ctx, { running: 0, review: 0 }, newGroup);
  };
  context.renderAll = draw;
  // chat.js resolves a member to its team's conversation, draws, and then lets the camera follow.
  context.openScope = (scope) => {
    const lead = state.ctx.desks.get(scope.key)?.swarm?.lead ?? (scope.lead || (state.ctx.desks.get(scope.key)?.swarm ? scope.key : null));
    state.drawer = scope.kind === "desk" ? { kind: "channel", lead, key: scope.key } : scope;
    opened.push(state.drawer);
    draw();
    page.run("Orbit").follow(state.drawer);
  };
  page.load("chat-swarm.js");
  page.load("chat-office.js");
  const orbit = page.run("Orbit");
  const fire = (node, type, props = {}) => {
    const event = { type, target: node, button: 0, pointerId: 1, detail: 1, clientX: 0, clientY: 0, stopped: false, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...props };
    if (type === "click") for (const fn of [...(heard.window.click || []), ...(heard.document.click || [])]) if (!event.stopped) fn(event);
    for (let n = node; n && !event.stopped; n = n.parentNode) for (const fn of n.listeners[type] || []) fn(event);
    if (type !== "click") for (const fn of heard.window[type] || []) fn(event);
    return event;
  };
  const drag = (node, dx, dy) => {
    fire(node, "pointerdown", { clientX: 500, clientY: 500 });
    fire(node, "pointermove", { clientX: 500 + dx, clientY: 500 + dy });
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
  return { page, context, el, state, orbit, arrive, runs, draw, fire, drag, escape, node, seen, opened, room, overlay: context.overlay,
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
const hexagon = (r, x, y) => Array.from({ length: 6 }, (_, i) => { const turn = (i * Math.PI) / 3; return [x + r * Math.cos(turn), y + r * Math.sin(turn)]; });
const quad = (x, y, w, h) => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
// How far two convex shapes are apart, or how deep one is in the other.
const apart = (a, b) => Math.max(...[[a, b], [b, a]].flatMap(([p, q]) => p.map((v, i) => {
  const w = p[(i + 1) % p.length], long = Math.hypot(w[0] - v[0], w[1] - v[1]);
  return Math.min(...q.map((z) => ((z[0] - v[0]) * (w[1] - v[1]) + (z[1] - v[1]) * (v[0] - w[0])) / long));
})));
const middle = (shape) => { const n = shape.length; let x = 0, y = 0; for (const p of shape) { x += p[0]; y += p[1]; } x /= n; y /= n; return [x, y, Math.max(...shape.map((p) => Math.hypot(p[0] - x, p[1] - y)))]; };
// Two lists of shapes, each with room between it and every one of the other.
const clear = (list, others, room) => list.every(({ shape: a, at: [x, y, r] }) => others.every(({ shape: b, at: [X, Y, R] }) => Math.hypot(x - X, y - Y) - r - R > room || apart(a, b) > room));
const sized = (shapes) => shapes.map((shape) => ({ shape, at: middle(shape) }));
const EYE = SIZE.scene[1] * 0.42; // the supervisor's figure looks out from here
// Everyone who stands around the supervisor in the clock's order: their own middle and their shapes.
function standing(o) {
  const size = (name) => parseFloat(o.el.floor.style.getPropertyValue(name)), px = (node, name) => parseFloat(node.style[name]);
  const { ctx } = o.state;
  return Array.from(o.page.run("ChatSwarm").clock(ctx)).filter((id) => id.startsWith("room:") || ctx.drawn.has(id)).map((id) => {
    if (id.startsWith("room:")) {
      const node = o.state.roomRecs.get(id.slice(5)).el, [w, h] = SIZE.room, x = px(node, "left"), y = px(node, "top");
      return { id, node, at: [x + w / 2, y + h / 2], cells: [], shapes: [quad(x, y, w, h)] };
    }
    const desk = o.node(id), pod = desk.closest(".pod"), node = pod || desk;
    const at = pod ? ["--lx", "--ly"].map((name, i) => px(pod, i ? "top" : "left") + parseFloat(pod.style.getPropertyValue(name))) : [px(desk, "left") + size("--R"), px(desk, "top") + (Math.sqrt(3) / 2) * size("--R")];
    const cells = pod ? pod.querySelectorAll(".worker").map((n) => [px(pod, "left") + px(n, "left") + size("--r"), px(pod, "top") + px(n, "top") + (Math.sqrt(3) / 2) * size("--r")]) : [];
    return { id, node, at, cells, shapes: [hexagon(size("--R"), ...at), ...cells.map((c) => hexagon(size("--r"), ...c))] };
  });
}
const SUPERVISOR = [quad(-126, 0, 252, 212), quad(-160, 212, 320, 118), quad(-175, 330, 350, 90)];
// The latest at twelve, the others clockwise, nobody on anybody else, and one straight line to each that touches no one else.
function checkFloor(o, what) {
  const all = standing(o).map((one) => ({ ...one, sized: sized(one.shapes) })), boss = sized(SUPERVISOR), turn = ([x, y]) => { const a = Math.atan2(x, EYE - y); return a < -1e-6 ? a + 2 * Math.PI : a; };
  all.forEach((one, i) => {
    assert.ok(clear(one.sized, boss, 10), `${what}: ${one.id} keeps clear of the supervisor`);
    for (const other of all.slice(i + 1)) assert.ok(clear(one.sized, other.sized, 5), `${what}: ${one.id} and ${other.id}`);
    if (i) assert.ok(turn(one.at) > (i > 1 ? turn(all[i - 1].at) : 0), `${what}: ${one.id} comes after ${all[i - 1].id}, clockwise`);
    for (const cell of one.cells) assert.ok(Math.hypot(cell[0], cell[1] - EYE) > Math.hypot(one.at[0], one.at[1] - EYE), `${what}: the lead of ${one.id} is nearer to the supervisor than any member`);
  });
  if (all.length) assert.ok(Math.abs(all[0].at[0]) < 1 && all[0].at[1] < 0, `${what}: the latest is right above`);
  const routes = o.page.run("routes");
  for (const one of all) {
    const [x1, y1, x2, y2] = /^M(\S+) (\S+) L(\S+) (\S+)$/.exec(routes.get(one.node).d).slice(1).map(Number);
    const long = Math.hypot(one.at[0], one.at[1] - EYE), off = ([x, y]) => Math.abs(x * (one.at[1] - EYE) - (y - EYE) * one.at[0]) / long;
    assert.ok(off([x1, y1]) < 1 && off([x2, y2]) < 1, `${what}: the line to ${one.id} runs straight from the supervisor to its middle`);
    assert.ok(Math.hypot(x2, y2 - EYE) - Math.hypot(x1, y1 - EYE) > 5, `${what}: and there is some of it to see`);
    const dot = (x, y) => quad(x - 1, y - 1, 2, 2);
    assert.ok(Math.abs(apart(one.shapes[0], dot(x2, y2))) < 2.5, `${what}: it ends at the edge of ${one.id}`);
    const line = sized(Array.from({ length: 41 }, (_, i) => dot(x1 + ((x2 - x1) * i) / 40, y1 + ((y2 - y1) * i) / 40)));
    for (const other of all) if (other !== one) assert.ok(clear(line, other.sized, 0), `${what}: the line to ${one.id} runs through ${other.id}`);
  }
  assert.equal(o.el.wires.querySelectorAll("path").length, all.length, `${what}: one line to each`);
  return all;
}
// Every line and dot to the supervisor, as drawn.
const lineUp = (o) => o.el.wires.children.map((n) => ["d", "cx", "cy", "class"].map((name) => n.getAttribute(name)).join());
const dice = (seed) => (low, high) => { seed = (seed * 16807) % 2147483647; return low + (seed % (high - low + 1)); };
const when = (minute) => new Date(Date.parse(at) + minute * 60e3).toISOString();
// `minute`: when someone was last given work.
const later = (minute, desks) => desks.map((d) => ({ ...d, last_prompted: when(minute) }));
const crew = (lead, n) => team(lead, ...Array.from({ length: n }, (_, i) => `${lead}-${i}`));

test("no one covers another and no line runs through anyone, however many teams, meetings and desks there are", () => {
  const random = dice(7), rooms = [{ id: "r", title: "评审", status: "running", seats: [], round: null }];
  for (const [width, height] of [[1020, 1080], [1460, 1080], [640, 780], [2240, 960]]) for (const teams of [0, 1, 2, 3, 5, 8]) for (const direct of [0, 1, 4, 9]) {
    if (teams + direct > 12 && width !== 1020) continue; // so many take a while to place; once is enough
    const o = office({ width, height });
    const desks = [...Array.from({ length: teams }, (_, i) => later(random(0, 90), crew(`team${i}`, random(0, 9)))), ...Array.from({ length: direct }, (_, i) => later(random(0, 90), [desk(`solo${i}`)]))];
    o.draw({ ...chat(...desks), rooms: direct === 4 ? rooms : [] }, true);
    assert.equal(checkFloor(o, `${teams} teams, ${direct} desks at ${width}x${height}`).length, teams + direct + Number(direct === 4));
  }
});

test("the same holds as teams and desks come and go, whether or not the reader is looking at something", () => {
  for (let run = 1; run <= 12; run++) {
    const random = dice(run * 7919), o = office({ width: random(640, 2000), height: random(640, 1100) });
    let teams = [], direct = [], next = 0;
    for (let step = 0; step < 12; step++) {
      const what = random(0, 6);
      if (what <= 2 && teams.length < 6) teams = [...teams, later(step, crew(`team${next++}`, random(0, 7)))];
      else if (what === 3) teams = teams.slice(1);
      else if (what === 4 && teams.length) teams = teams.map((one, i) => (i ? one : later(step, one))); // given work again
      else direct = Array.from({ length: random(0, 6) }, (_, i) => later(random(0, step), [desk(`solo${i}`)])).flat();
      o.draw(chat(...teams, direct), !step);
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
  assert.equal(o.el.wires.querySelectorAll("path").length, 3, "one line to each team and direct report");
});

test("the latest given work is at twelve, the others follow clockwise at even hours, and new work moves someone to the top", () => {
  const order = (o) => Array.from(standing(o), (one) => one.id);
  // Twelve; twelve and six; twelve, four and eight; twelve, three, six and nine; ...
  for (const n of [1, 2, 3, 4, 5, 6, 8]) {
    const o = office(), names = Array.from({ length: n }, (_, i) => `m${i}`);
    // Handed out in any order, and teams between direct reports.
    o.draw(chat(...names.map((key, i) => later(100 - i, i % 2 ? [desk(key)] : crew(key, 3))).reverse()), true);
    const all = checkFloor(o, `${n} around`);
    assert.deepEqual(Array.from(all, (one) => one.id), names);
    all.forEach(({ at: [x, y] }, i) => {
      const dx = x, dy = y - EYE, turn = (i / n) * 2 * Math.PI;
      for (const [value, want] of [[dx, Math.sin(turn)], [dy, -Math.cos(turn)]]) assert.ok(Math.abs(want) < 1e-9 ? Math.abs(value) < 1 : Math.sign(value) === Math.sign(want), `${n}: number ${i + 1} is at its hour, ${dx} ${dy}`);
      // Its mirror image across the noon line stands as far away.
      if (i) { const [mx, my] = all[n - i].at; if ((n - i) % 2 === i % 2) assert.ok(Math.abs(mx + x) < 1.1 && Math.abs(my - y) < 1.1, `${n}: ${i} and ${n - i} mirror each other`); }
      // To the left of the supervisor the lead is on the right of their members, to the right on the left, above below them and below above.
      const beyond = Math.abs(dx) > Math.abs(dy) * 1.12 ? ([cx]) => (cx - x) * dx > 0 : Math.abs(dy) > Math.abs(dx) * 1.12 ? ([, cy]) => (cy - y) * dy > 0 : null;
      if (beyond) assert.ok(all[i].cells.every(beyond), `${n}: the members of number ${i + 1} are on its far side`);
    });
  }
  const o = office(), desks = () => [later(30, crew("a", 2)), later(20, [desk("b")]), later(10, crew("c", 1))];
  o.draw(chat(...desks()), true);
  assert.deepEqual(order(o), ["a", "b", "c"]);
  o.draw(chat(...desks(), later(40, [desk("d")])));
  assert.deepEqual(order(o), ["d", "a", "b", "c"], "a newcomer takes twelve");
  const again = desks();
  again[2][1].last_prompted = when(50); // one member of c's team
  o.draw(chat(...again, later(40, [desk("d")])));
  assert.deepEqual(order(o), ["c", "d", "a", "b"], "work for a member brings the whole team up");
  checkFloor(o, "after new work");
  // Words that keep streaming in are not new work: nobody changes places for them.
  const busy = again.map((list) => list.map((one, i) => ({ ...one, last_active: when(60 + i + list.length) })));
  o.draw(chat(...busy, later(40, [desk("d")])));
  assert.deepEqual(order(o), ["c", "d", "a", "b"]);
});

test("large and small cells share one honeycomb: three small sides to a large one, flat against it, and nobody moves when another joins", () => {
  const { page } = office();
  const comb = page.run("comb"), cellSizes = page.run("cellSizes"), root = Math.sqrt(3), open = 6; // the line left open between two cells
  for (const u of [1.3, 1.6, 2.2]) for (const side of ["L", "R", "T", "D"]) for (let n = 0; n <= 24; n++) {
    const size = cellSizes(u), { cells, boxes } = comb(n, side, size), what = `${n} members ${side} at ${u}`;
    const lead = hexagon(size.R, 0, 0), s = size.side, step = root * s;
    assert.equal(cells.length, n, what);
    near(size.R + open / root, 3 * s, `${what}: three to one`, 1e-6);
    near(size.r + open / root, s, `${what}: the same open line all around`, 1e-6);
    for (const [x, y] of cells) {
      // Of the lattice that has the lead's middle on one of its cells.
      const q = x / (1.5 * s), p = y / step - q / 2;
      assert.ok(Math.abs(q - Math.round(q)) < 1e-6 && Math.abs(p - Math.round(p)) < 1e-6, `${what}: on the lattice`);
      const out = { L: -x, R: x, T: -y, D: y }[side];
      assert.ok(out > 0, `${what}: beyond the lead`);
      assert.ok(apart(hexagon(size.r, x, y), lead) > open - 1e-6, `${what}: not on the lead`);
      assert.ok(boxes.some(([l, t, r, b]) => x - size.r > l - 1e-6 && x + size.r < r + 1e-6 && y - size.r * 0.866 > t - 1e-6 && y + size.r * 0.866 < b + 1e-6), `${what}: inside the room it asks for`);
    }
    cells.forEach((a, i) => cells.slice(i + 1).forEach((b) => assert.ok(Math.hypot(a[0] - b[0], a[1] - b[1]) > step - 1e-6, `${what}: a cell each`)));
    if (!n) continue;
    // The first lies flat against the lead's edge, and everyone after touches the lead or someone before them.
    cells.forEach((c, i) => assert.ok(apart(hexagon(size.r, ...c), lead) < open + 1e-6 || cells.slice(0, i).some((d) => Math.hypot(c[0] - d[0], c[1] - d[1]) < step * 1.01), `${what}: number ${i + 1} floats`));
    near(apart(hexagon(size.r, ...cells[0]), lead), open, `${what}: edge to edge`, 1e-6);
    assert.deepEqual(comb(n - 1, side, size).cells, cells.slice(0, -1), `${what}: the others stay where they were`);
    const mirror = ([x, y]) => (side === "L" || side === "R" ? [x, -y] : [-x, y]);
    const alone = cells.filter((c) => { const [x, y] = mirror(c); return !cells.some((d) => Math.hypot(d[0] - x, d[1] - y) < 1); });
    assert.ok(alone.length <= 1, `${what}: at most one of them has no counterpart on the other side`);
  }
});

test("a figure and its desk fill their cell, and the supervisor's stay a little larger", () => {
  const { page } = office();
  const [wide, foot, cellSizes] = ["DESK_W", "DESK_FOOT", "cellSizes"].map((name) => page.run(name));
  // From the top of the hair, 12% down a figure two thirds as wide as the scene, to the end of the desk's legs.
  const high = wide * (foot - 0.12 * page.run("FIG_SHARE")), across = wide * 0.94;
  for (const [u, least] of [[1.3, 0.56], [1.45, 0.54], [2.2, 0.44]]) {
    const { R, high: cell } = cellSizes(u);
    assert.ok(high / cell >= least, `${u}: ${(high / cell).toFixed(3)} of the height`);
    // The desk's feet are its widest part low down in the cell; they keep clear of the slanting edges.
    const low = 7 + 20 * u - 8 + foot * wide - cell / 2;
    assert.ok(R - low / Math.sqrt(3) - across / 2 >= 6, `${u}: ${(R - low / Math.sqrt(3) - across / 2).toFixed(1)}px beside the feet`);
  }
  const share = 1 / page.run("BOSS_ORBIT");
  assert.ok(share >= 0.88 && share < 1, `${share}`);
});

test("the overview's text keeps a readable size on the stage, however many teams there are, and nothing the camera does changes it", () => {
  for (const [width, height] of [[1020, 1080], [760, 760], [1400, 900]]) for (const teams of [1, 3, 5, 8]) {
    const o = office({ width, height, text: 0.3 });
    const all = Array.from({ length: teams }, (_, i) => team(`lead${i}`, `w${i}`));
    o.draw(chat(...all, desk("solo")), true);
    const size = () => parseFloat(o.el.floor.style.getPropertyValue("--u"));
    const c = o.orbit.camera(), text = size();
    assert.ok(text >= 1.3 && text <= 2.2);
    // 12px is the smallest text of a team's card. The limit gives way only on a floor too full for it.
    assert.ok(12 * text * c.k >= 12 || text === 2.2, `${teams} teams at ${width}x${height}: ${(12 * text * c.k).toFixed(1)}px`);
    if (teams <= 3) assert.ok(12 * text * c.k >= 11.5, `a few teams read well: ${(12 * text * c.k).toFixed(1)}px`);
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
  assert.ok(css.includes(".stage .pod:not([data-detail]) .worker :is(.label, .desk-tags), .stage .pod:not([data-detail]) .worker .finished-face::after { visibility: hidden; }"));
});

test("everyone's state is the line around their cell, on both levels, and nothing carries a tick", () => {
  const o = office();
  const as = (key, status, end = status, asking = 0) => ({ ...desk(key, { lead: "ui", status: end, asking }), status });
  const people = [["run", "running"], ["ask", "running", "running", 1], ["bad", "failed"], ["done", "idle", "succeeded"], ["off", "idle", "cancelled"]];
  o.draw(chat(team("ui"), people.map((one) => as(...one)), people.map(([key, status]) => ({ ...desk(`solo-${key}`), status: key === "ask" ? "review" : key === "off" ? "unknown" : status }))), true);
  const frame = (key) => o.node(key).querySelector(".frame"), corners = (n) => n.querySelector(".line").getAttribute("points").split(" ").map((p) => p.split(",").map(Number));
  for (const [key] of people) {
    assert.deepEqual([o.node(key).dataset.tone, o.node(`solo-${key}`).dataset.tone], [key, key]);
    // The same cell around a member's face and around a direct report's whole figure: one line, lying flat.
    const small = corners(frame(key)), large = corners(frame(`solo-${key}`));
    assert.deepEqual([small.length, frame(key).children.length, frame(`solo-${key}`).children.length], [6, 1, 1]);
    assert.deepEqual(small, large);
    assert.ok(small.some(([, y]) => y === 0));
    assert.equal(frame(key).parentNode, o.node(key).querySelector(".finished-face"));
    assert.equal(frame(`solo-${key}`).parentNode, o.node(`solo-${key}`));
  }
  assert.ok(o.node("ui").querySelector(".frame") && !o.el.boss.querySelector(".frame"), "a lead has one, the supervisor none");
  const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8"), css = read("chat.css");
  assert.equal(o.el.office.textContent.includes("✓"), false);
  for (const name of ["chat.css", "chat-office.js", "chat-swarm.js", "chat.html"]) assert.equal(read(name).includes("✓"), false, name);
  for (const [tone, token] of [["run", "--office-run-line"], ["ask", "--office-ask"], ["bad", "--office-bad-line"]]) assert.ok(css.includes(`.stage [data-tone="${tone}"] { --state: var(${token}); }`), tone);
  assert.match(css, /\.frame polygon \{ fill: none; stroke: var\(--state, var\(--office-cell\)\);/, "a quiet grey for everyone else");
  assert.doesNotMatch(css, /\[data-tone="(done|off)"\] \{ --state/);
  for (const line of css.split("\n").filter((l) => /\.(frame|line)\b/.test(l))) assert.doesNotMatch(line, /dasharray|animation/, "the line is solid and still");
  assert.match(css, /\.stage \.finished-face \.head \{[^}]*border-radius: 0;[^}]*clip-path: var\(--cell\)/, "the face is cut to the same cell");
  // Turned into a direct report, someone gets the large cell, and back.
  const [a] = [as("run", "running")];
  o.draw(chat(team("ui"), { ...a, swarm: null }));
  assert.equal(frame("run").parentNode, o.node("run"));
  o.draw(chat(team("ui"), a));
  assert.equal(o.node("run").querySelectorAll(".frame").length, 1);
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
  assert.deepEqual([docs.className, docs.querySelector(".folded-head .desk").dataset.key, docs.querySelector(".pod-tally").textContent], ["folded-team", "docs", "2 完成"]);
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
  // Linear lists them under its tree instead.
  const [orbit, linear] = o.page.document.getElementById("floor-layout").children;
  linear.onclick();
  assert.equal(o.el.corner.children.length, 0);
  assert.ok(o.el.desks.querySelector(".optimized-h"));
  orbit.onclick();
  assert.ok(button() && !o.el.desks.querySelector(".optimized-h"));
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8"), html = readFileSync(`${__dirname}/../chat.html`, "utf8");
  assert.ok(html.indexOf('id="corner"') > html.indexOf('id="fx"') && html.indexOf('id="corner"') < html.indexOf('id="peek"'), "beside the world, not in it");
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
    assert.equal(o.runs.length, 0, `${what}: nothing but the camera is animated`);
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
  assert.match(floor, /transition: transform var\(--dur-camera\) var\(--ease-camera\)/);
  assert.match(readFileSync(`${__dirname}/../theme.css`, "utf8"), /--ease-camera: cubic-bezier\(0\.22, 1, 0\.36, 1\)/);
});

test("a layout that comes up while the camera is on its way waits until it has arrived, unless someone has no place yet", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  o.arrive();
  const place = () => o.pod("win").style.top; // below the supervisor
  const before = place();
  o.fire(o.node("ui"), "click");
  SIZE.boss = [350, 500];
  try {
    o.draw();
    assert.equal(place(), before, "on the way");
    o.arrive();
    assert.notEqual(place(), before, "arrived");
    o.arrive();
    o.fire(o.el.office, "click");
    o.draw(chat(team("ui", "a"), team("win", "c"), team("docs", "d")));
    assert.ok(o.pod("docs").style.left && o.pod("docs").style.width, "a newcomer is placed at once");
  } finally { SIZE.boss = [350, 340]; }
});

test("a line is solid while there is work on it and dotted at rest", () => {
  const o = office();
  const busy = { status: "running" };
  o.draw(chat(team("rest", "r"), desk("run", { lead: null, status: "succeeded", asking: 0 }), desk("w", { lead: "run", status: "running", asking: 0 }, busy),
    desk("ask", { lead: null, status: "running", asking: 0 }, busy), desk("q", { lead: "ask", status: "running", asking: 1 }, busy), desk("idle"), desk("solo", null, busy)), true);
  const tones = o.el.wires.querySelectorAll("path").map((n) => n.getAttribute("class"));
  assert.deepEqual([...tones].sort(), ["ask", "rest", "rest", "run", "run"]);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const rule = (selector) => css.split("\n").filter((line) => line.startsWith(`${selector} {`)).join("");
  for (const selector of ["#wires path", "#wires path.ask", "#wires .ask", "#wires path.run"]) assert.doesNotMatch(rule(selector), /dasharray/);
  assert.match(rule("#wires path.rest"), /stroke-dasharray: \.1px calc\(6 \* var\(--u\)\); opacity: \.6/);
});

test("dragging past 5px pans the floor and swallows the click it ends with; less is a click", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  const before = o.orbit.camera(), lead = o.node("ui");
  o.drag(lead, 90, -40);
  let c = o.orbit.camera();
  assert.deepEqual([c.view, c.k], ["free", before.k]);
  near(c.x - before.x, 90, "x");
  near(c.y - before.y, -40, "y");
  assert.equal(o.opened.length, 0, "the desk under the hand is not opened");
  assert.equal(o.el.office.classList.contains("panning"), false);
  o.fire(lead, "click");
  assert.equal(o.opened.length, 1, "the next click counts again");
  const click = o.orbit.camera();
  o.drag(lead, 3, 3);
  assert.equal(o.opened.length, 2);
  near(o.orbit.camera().x, click.x, "a shaky click does not pan");
  o.drag(lead, 90000, 0);
  c = o.orbit.camera();
  assert.ok(c.x < 1020 - 100 + 2000 && [o.el.boss, o.pod("ui"), o.pod("win")].some((n) => o.seen(n).x < 1020), "the floor cannot be dragged out of sight");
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
  const nearest = () => [["boss", [free.x, EYE * free.k + free.y]], ...["ui", "win"].map((key) => [key, middle(key)])].sort((a, b) => Math.hypot(a[1][0] - 510, a[1][1] - 540) - Math.hypot(b[1][0] - 510, b[1][1] - 540))[0][0];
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
    assert.equal(standing(o)[0].cells.length, 1);
  };
  open();
  for (const detail of [1, 0]) { // the pointer, the keyboard
    o.fire(toggle(), "click", { detail });
    open();
    assert.deepEqual({ ...o.opened.at(-1) }, { kind: "channel", lead: "ui", key: "ui" });
  }
  assert.equal(o.opened.length, 2);
  // Linear still folds, and that stays there.
  linear.onclick();
  o.fire(toggle(), "click");
  assert.deepEqual([o.pod("ui").querySelector(".pod-grid").hidden, toggle().getAttribute("aria-expanded")], [true, "false"]);
  orbit.onclick();
  open();
});

test("polls keep every node: the same people in another order, with another state or a newcomer beside them", () => {
  const o = office({ motion: true });
  const people = (n = 0) => [team("ui", "a", "b", "c"), team("win", "d"), desk("solo"), desk("other")].map((list, i) => [list].flat().map((d) => ({ ...d, last_active: when(n * (i + 1)), last_prompted: at })));
  o.draw(chat(...people()), true);
  o.arrive();
  const nodes = () => [...o.el.floor.querySelectorAll("*")].filter((n) => !n.closest(".fx"));
  const all = nodes(), proto = Object.getPrototypeOf(o.page.document.body), { adopt } = proto, moved = [];
  proto.adopt = function (node) { if (node.parentNode && this !== o.el.fx) moved.push(node.className || node.tagName); return adopt.call(this, node); };
  o.runs.length = 0;
  const same = (what) => { const now = nodes(); assert.ok(all.every((n, i) => n === now[i]) , `${what}: the same nodes in the same places`); assert.deepEqual([moved, o.runs.length], [[], 0], `${what}: nothing is taken out, put back or animated`); };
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
  assert.ok(all.filter((n) => /^(desk|pod|scene|front|frame|line|l-)\b(?!-n)/.test(n.getAttribute("class") || n.className)).every((n) => n.isConnected));
  // A newcomer joins behind the others.
  o.draw(chat(desk("late"), ...people(10)));
  assert.ok(all.filter((n) => /desk|pod |scene|front/.test(n.className)).every((n) => n.isConnected));
  assert.equal(o.node("late").parentNode.children.at(-1), o.node("late"));
});

test("a desk always covers its figure, and nothing else on the canvas has a layer of its own", () => {
  const o = office();
  o.draw(chat(team("ui", "a"), desk("solo")), true);
  for (const scene of o.el.floor.querySelectorAll(".scene")) {
    const [chair, , front] = scene.querySelector(".boss-portrait") ? scene.children.slice(1) : scene.children;
    assert.deepEqual([chair.className, front.className, scene.children.at(-1)], ["l-chair", "front", front], "the chair, the figure, then the front");
    assert.ok(front.querySelector(".l-desk"));
    assert.equal(scene.querySelectorAll(".l-desk").every((n) => n.parentNode === front), true);
  }
  assert.equal(o.el.floor.querySelectorAll(".scene").length, 3);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  const body = (selector) => rules.filter(([name]) => name === selector).map(([, text]) => text).join("");
  const level = (selector) => Number(/z-index: (\d+)/.exec(body(selector))[1]);
  // WebKit gives a video its own layer at all times, and what lies over it only when it notices. So the front asks for one.
  assert.match(body(".front"), /will-change: transform/);
  assert.match(body(".seat::after"), /will-change: transform/);
  assert.ok(level(".front") > level(".scene > .fig") && level(".seat::after") > level(".seat > .fig"));
  assert.match(body(".scene"), /isolation: isolate/);
  assert.match(body(".stage > .floor :is(.scene, .mscene)"), /z-index: 6; isolation: isolate/);
  assert.match(body(".stage > .floor :is(.pod, .desk, .desk:active)"), /isolation: auto; transform: none/);
  assert.match(body(".stage > .floor .say :is(.dots i, .zz)"), /animation: none/);
  for (const [selector, text] of rules) {
    if (!/\.stage|\.cam\b|\.corner/.test(selector)) continue;
    assert.doesNotMatch(text, /backdrop-filter/, selector);
    if (!selector.includes(".corner")) assert.doesNotMatch(text, /(?<![-\w])filter:/, selector);
    if (/clip-path/.test(text)) assert.match(selector, /\.head$|::(before|after)$/, `${selector}: only pictures are cut, never a block that holds a figure`);
    if (/will-change/.test(text)) assert.equal(selector, ".stage > .floor");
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
  for (const node of [o.el.boss, ...o.el.floor.querySelectorAll(".pod, .desk")]) assert.deepEqual(["left", "top", "width", "height"].map((name) => node.style[name] || ""), ["", "", "", ""], node.className);
  assert.equal(o.el.office.classList.contains("stage"), false);
  assert.equal(o.el.wires.children.length, 0);
  assert.equal(o.fire(o.el.office, "wheel", { deltaX: 0, deltaY: 90, deltaMode: 0 }).defaultPrevented, false, "linear scrolls like a page");
  orbit.onclick();
  assert.equal(o.orbit.camera().view, "all");
  assert.equal(o.el.office.classList.contains("stage"), true);
});

test("marks of role and state are lines of text, never pinned to a ring, a face or an edge", () => {
  const o = office();
  o.draw(chat(team("ui"), desk("ask", { lead: "ui", status: "running", asking: 1 }, { status: "running" }),
    desk("pro", { lead: "ui", status: "succeeded", asking: 0 }, { bot: "artist" }), desk("bad", { lead: "ui", status: "failed", asking: 0 }, { status: "failed" })), true);
  const words = (key) => o.node(key).querySelectorAll(".desk-tags > span, .desk-tags span").filter((n) => !n.hidden).map((n) => n.textContent);
  assert.deepEqual([...new Set(words("ask"))], ["待答复"]);
  assert.deepEqual([...new Set(words("pro"))], ["专业"]);
  assert.deepEqual([...new Set(words("bad"))], ["未成功"]);
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  assert.ok(!rules.some(([selector, body]) => /finished-face\S*::(after|before)/.test(selector) && /content: "[^"]/.test(body)), "nothing is written onto a member's face");
  assert.ok(!rules.some(([selector, body]) => /voice-person\.boss::(after|before)/.test(selector) && /content/.test(body)), "nor onto the supervisor's");
  const status = rules.find(([selector]) => selector.startsWith(".stage :is(.desk:not(.compact) > .say"));
  assert.match(status[1], /position: static/);
  assert.ok(Number(/margin: 0 0 calc\((\d+)px \+ 4 \* var\(--u\)\)/.exec(status[1])[1]) + 4 - 5 >= 8, "8px left after the ring's own reach above the supervisor's scene");
  // Over a lead or a direct report the state reaches 8px into the scene, whose first 12% of the figure are empty: the hair stays clear of it.
  const over = -Number(/margin-bottom: (-\d+)px/.exec(rules.find(([selector]) => selector === ".stage .desk:not(.compact) > .say")[1])[1]), hair = o.page.run("DESK_W") * o.page.run("FIG_SHARE") * 0.12;
  assert.ok(hair - over >= 8, `${hair - over}px`);
  const tags = rules.filter(([selector]) => /\.stage \.desk-tags$/.test(selector));
  assert.ok(tags.length >= 1 && tags.every(([, body]) => /position: static/.test(body)));
  // Up close a member's name and mark stand inside the cell, over a shade of their own.
  assert.match(rules.find(([selector]) => selector === ".stage .worker .finished-face::after")[1], /linear-gradient/);
  // What a lead's cell holds, one under the other, leaves room above its lower edge at every size of the text.
  for (const u of [1.3, 1.6, 2.2]) {
    const { high } = o.page.run("cellSizes")(u), text = 7 + 20 * u - 8 + o.page.run("DESK_W") * o.page.run("DESK_FOOT") + 3 + (18 + 17 + 16) * u;
    assert.ok(high - text >= 5, `${high - text}px`);
  }
});

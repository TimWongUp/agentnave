"use strict";
// Orbit's floor plan and camera, driven through the real chat-swarm.js and chat-office.js. The page has no
// layout engine, so every block's size is given here; where it goes and what the camera does is the code's.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

// A team is one size beside the supervisor (`pod`) and another above or below (`upright`).
const SIZE = { boss: [350, 340], pod: [390, 300], upright: [320, 420], room: [300, 240], desk: [196, 250], optimized: [140, 30], scene: [168, 132], stage: [1020, 1080] };
// `text`: how much of a block's height is text and grows with it. `motion`: the camera glides, and `o.arrive()` ends it.
function office({ width = SIZE.stage[0], height = SIZE.stage[1], text = 0, motion = false } = {}) {
  const page = createPage({});
  const { context, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  const has = (node, name) => node.classList.contains(name);
  const placed = (node) => ["boss", "pod", "room", "desk", "optimized"].find((name) => has(node, name));
  const room = { width, height };
  const upright = (node) => ["T", "D"].includes(node.dataset.side);
  const sizeOf = (node) => {
    if (node.hidden) return [0, 0];
    if (has(node, "office")) return [room.width, room.height];
    if (has(node, "conv")) return [420, 1080];
    const [w, h] = SIZE[has(node, "scene") ? "scene" : placed(node) === "pod" && upright(node) ? "upright" : placed(node)] || [0, 0];
    return [w, Math.round(h * (1 + text * ((parseFloat(floor.style.getPropertyValue("--u")) || 1) - 1)))];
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
  const cam = zone("div", "cam", stage);
  cam.setAttribute("id", "cam");
  for (const name of ["out", "fit", "in"]) page.add("button", { "data-cam": name }, cam);
  const switcher = page.add("div", { id: "floor-layout" });
  for (const layout of ["orbit", "linear"]) page.add("button", { "data-layout": layout }, switcher);
  const el = { office: stage, floor, boss: zone("section", "zone boss", floor), direct, desks: zone("div", "desks", floor), rooms: zone("div", "rooms", floor),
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
    if (type === "click") for (const fn of heard.window.click || []) fn(event);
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
  const escape = (target = document.body) => heard.document.keydown.forEach((fn) => fn({ key: "Escape", target, defaultPrevented: false }));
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

// Everyone stands somewhere, nobody on anybody else, and no line runs through a block that is not its own.
function checkPlan(plan, ids, what) {
  const blocks = [...plan.at];
  assert.deepEqual(blocks.map(([id]) => id).sort(), ["boss", ...ids].sort(), what);
  const boss = plan.at.get("boss");
  assert.deepEqual([boss.x, boss.y, boss.w, boss.h], [-168, 0, 336, 330], `${what}: the supervisor is where the world begins`);
  blocks.forEach(([a, r], i) => blocks.slice(i + 1).forEach(([b, q]) =>
    assert.ok(r.x + r.w <= q.x || q.x + q.w <= r.x || r.y + r.h <= q.y || q.y + q.h <= r.y, `${what}: ${a} covers ${b}`)));
  assert.deepEqual([...plan.lines].map((line) => line.to).sort(), [...ids].sort(), `${what}: one line to each`);
  for (const { to, pts } of plan.lines) pts.slice(1).forEach(([x2, y2], i) => {
    const [x1, y1] = pts[i];
    for (const [id, r] of blocks) {
      // Beside the supervisor a line starts at the desk, inside the block its name and buttons widen.
      if (id === "boss") continue;
      if (id === to) {
        // It ends at the edge that faces the supervisor, in the middle of a team above or below.
        const [x, y] = pts.at(-1), side = r.side;
        if (side === "L") near(x, r.x + r.w, `${what}: ${to} is reached from the right`);
        if (side === "R") near(x, r.x, `${what}: ${to} is reached from the left`);
        if (side === "T") near(y, r.y + r.h, `${what}: ${to} is reached from below`);
        if (side === "D") near(y, r.y, `${what}: ${to} is reached from above`, 40);
        if (side === "T" || side === "D") near(x, r.x + r.w / 2, `${what}: ${to} is reached in the middle`);
        else assert.ok(y > r.y && y < r.y + r.h);
        assert.ok({ L: r.x + r.w < -100, R: r.x > 100, T: r.y + r.h < 0, D: r.y > 330 }[side], `${what}: ${to} stands on its side`);
        continue;
      }
      const through = Math.max(x1, x2) > r.x + 1 && Math.min(x1, x2) < r.x + r.w - 1 && Math.max(y1, y2) > r.y + 1 && Math.min(y1, y2) < r.y + r.h - 1;
      assert.ok(!through, `${what}: the line to ${to} runs through ${id}`);
    }
  });
}
const BOSS = { id: "boss", w: 336, h: 330, eye: 118, eyeHalf: 108, waist: 250 };
const solo = (i) => ({ id: `desk ${i}`, w: 196, h: 250, gate: 26 });
const cellOf = (id, random) => {
  const across = { w: random(290, 520), h: random(90, 380) };
  return { id, w: 1, h: 1, across: { ...across, eye: Math.round(across.h * random(4, 7) / 10) }, upright: { w: random(240, 440), h: random(90, 560) } };
};
const dice = (seed) => (low, high) => { seed = (seed * 16807) % 2147483647; return low + (seed % (high - low + 1)); };

test("no block covers another and no line runs through one, however many teams, meetings and desks there are", () => {
  const { context } = office(), random = dice(7);
  for (let teams = 0; teams <= 7; teams++) for (let direct = 0; direct <= 9; direct++) {
    const cells = Array.from({ length: teams }, (_, i) => cellOf(`team ${i}`, random));
    const solos = Array.from({ length: direct }, (_, i) => solo(i));
    const ids = [...cells, ...solos].map((item) => item.id);
    for (const [w, h] of [[964, 1010], [1400, 1010], [600, 700], [2200, 900]])
      checkPlan(context.choosePlan({ boss: BOSS, cells, solos, rest: null }, { w, h }, null, false), ids, `${teams} teams, ${direct} desks at ${w}x${h}`);
  }
});

test("the same holds as teams and desks come and go, whether or not the reader is looking at something", () => {
  const { context } = office();
  for (let run = 1; run <= 24; run++) {
    const random = dice(run * 7919), room = { w: random(600, 2000), h: random(600, 1100) };
    let cells = [], direct = 0, kept = null, next = 0;
    for (let step = 0; step < 14; step++) {
      const what = random(0, 5);
      if (what <= 2 && cells.length < 6) cells = [...cells, cellOf(`team ${next++}`, random)];
      else if (what === 3) cells = cells.filter((_, i) => i !== 0);
      else direct = random(0, 7);
      const solos = Array.from({ length: direct }, (_, i) => solo(i));
      const plan = context.choosePlan({ boss: BOSS, cells, solos, rest: null }, room, kept, Boolean(random(0, 1)));
      kept = plan;
      checkPlan(plan, [...cells, ...solos].map((item) => item.id), `run ${run}, step ${step}`);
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
  near(left, 1020 - right, "as much room on the left as on the right");
  o.room.width = 1460;
  o.draw();
  assert.ok(o.orbit.camera().k >= c.k);
  assert.equal(o.el.wires.querySelectorAll("path").length, 3, "one line to each team and direct report");
});

test("teams stand evenly around the supervisor: two left and right, a third above, a fourth below", () => {
  const { context } = office();
  const cells = (n) => Array.from({ length: n }, (_, i) => ({ id: i, w: 1, h: 1, across: { w: 390, h: 300, eye: 175 }, upright: { w: 320, h: 420 } }));
  const count = (plan) => ["L", "R", "T", "D"].map((side) => [...plan.sides.values()].filter((s) => s === side).length).join("");
  for (const [w, h] of [[980, 1010], [760, 720], [1400, 800]]) {
    const plan = (n, direct = 0) => context.choosePlan({ boss: BOSS, cells: cells(n), solos: Array.from({ length: direct }, (_, i) => solo(i)), rest: null }, { w, h }, null, false);
    assert.deepEqual([1, 2, 3, 4].map((n) => count(plan(n))), ["0010", "1100", "1110", "1111"], `${w}x${h}`);
    for (const n of [5, 6, 7, 8]) { const [l, r, t, d] = [...count(plan(n))].map(Number); assert.ok(l === r && Math.max(l, r, t, d) <= 3, `${n} teams at ${w}x${h}: ${count(plan(n))}`); }
    // The lines to the two beside the supervisor are straight, at the height of the figures.
    const two = plan(2, 1);
    for (const { to, pts } of two.lines.filter((line) => typeof line.to === "number")) assert.ok(pts.every(([, y]) => y === BOSS.eye), `${to}: ${pts}`);
    near(two.at.get(0).x + two.at.get(0).w, -two.at.get(1).x, "as far on the left as on the right");
    assert.ok(two.at.get("desk 0").side === "T" && two.at.get("desk 0").x === -98, "a direct report has a side of its own, clear of those lines");
    assert.equal(plan(3, 3).front, "D");
  }
});

test("each team turns to the supervisor, and only its place decides which way", () => {
  const o = office();
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d"), team("ops", "e")), true);
  const sides = ["ui", "win", "docs", "ops"].map((key) => o.pod(key).dataset.side);
  assert.deepEqual([...sides].sort(), ["D", "L", "R", "T"]);
  const place = (key) => { const n = o.pod(key); return { x: parseFloat(n.style.left), y: parseFloat(n.style.top) }; };
  ["ui", "win", "docs", "ops"].forEach((key, i) => {
    const { x, y } = place(key);
    assert.ok({ L: x < -300, R: x > 100, T: y < -400, D: y > 340 }[sides[i]], `${key} ${sides[i]} ${x} ${y}`);
  });
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  // Beside: the lead in the first column, next to the supervisor on the right; the left is its mirror image.
  assert.match(css, /\.pod:is\(\[data-side="L"\], \[data-side="R"\]\) \.pod-grid > \.desk:not\(\.worker\) \{ grid-area: 1 \/ 1 \/ -1 \/ 2;/);
  assert.match(css, /\.pod\[data-side="L"\] \.pod-grid \{ direction: rtl; \}/);
  // Above: the members first and the lead last, nearest the supervisor; below: the lead first.
  assert.match(css, /\.pod\[data-side="T"\] \.worker\.desk \{ order: 0; \}/);
  assert.match(css, /\.pod\[data-side="T"\] \.pod-grid > \.desk:not\(\.worker\) \{ order: 2; \}/);
});

test("a lead and a direct report stand about four fifths as large as the supervisor", () => {
  const { page } = office();
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const desk = Number(/\.stage \.desk > \.scene \{ width: (\d+)px/.exec(css)[1]);
  assert.equal(page.run("DESK_W"), desk, "the script and the stylesheet agree");
  const share = 1 / page.run("BOSS_ORBIT");
  assert.ok(share >= 0.78 && share <= 0.85, `${share}`);
});

test("the overview's text keeps a readable size on the stage, however many teams there are, and nothing the camera does changes it", () => {
  for (const [width, height] of [[1020, 1080], [760, 760], [1400, 900]]) for (const teams of [1, 3, 5, 8]) {
    const o = office({ width, height, text: 0.3 });
    const all = Array.from({ length: teams }, (_, i) => team(`lead${i}`, `w${i}`));
    o.draw(chat(...all, desk("solo")), true);
    const size = () => parseFloat(o.el.floor.style.getPropertyValue("--u"));
    const c = o.orbit.camera(), text = size();
    assert.ok(text >= 1.2 && text <= 2);
    // 12px is the smallest text of a team's card. The limit gives way only on a floor too full for it.
    assert.ok(12 * text * c.k >= 12 || text === 2, `${teams} teams at ${width}x${height}: ${(12 * text * c.k).toFixed(1)}px`);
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
  const past = team("docs", "d").map((d) => ({ ...d }));
  o.draw({ ...chat(team("ui", "a", "b"), team("win", "c"), desk("solo")), optimized: { count: 2, desks: past } }, true);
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
  o.state.optimizedOpen = true;
  o.draw();
  o.fire(o.el.desks.querySelector(".optimized .desk"), "click");
  assert.deepEqual(open().map((n) => n.className), ["folded-team"], "a team that has finished opens the same way");
  o.draw({ ...chat(team("ui", "a")), group: "other" }, true);
  assert.equal(open().length, 0);

  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  assert.match(css, /\.stage \.worker :is\(\.label, \.desk-tags\) \{ opacity: var\(--near\);/, "names and marks fade");
  assert.match(css, /\.stage \.worker\.finished::after \{ content: "✓"; \}/, "who is done has a tick below the face, not on it");
});

test("going to a team and back changes no block's size or place, no line and no text: only the camera moves", () => {
  const o = office({ motion: true, text: 0.3 });
  o.draw(chat(team("ui", "a", "b"), team("win", "c"), team("docs", "d"), team("ops", "e"), desk("solo")), true);
  o.arrive();
  const blocks = () => [o.el.boss, ...["ui", "win", "docs", "ops"].map(o.pod), o.node("solo")];
  const world = () => JSON.stringify([blocks().map((n) => [n.offsetLeft, n.offsetTop, n.offsetWidth, n.offsetHeight, n.dataset.side]), o.el.floor.style.getPropertyValue("--u"), o.el.wires.dataset.key]);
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
  // Up close differs from afar by one number, which only opacity and transform read.
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
  for (const [selector, body] of rules.filter(([name]) => name.includes("data-detail")))
    assert.ok(body.split(";").map((part) => part.split(":")[0].trim()).filter(Boolean).every((name) => ["--near", "background", "filter"].includes(name)), `${selector} {${body}}`);
  for (const [selector, body] of rules) for (const part of body.split(";")) if (part.includes("var(--near)")) assert.match(part, /^\s*(opacity|transform):/, selector);
  const floor = rules.find(([selector]) => selector === ".stage > .floor")[1];
  assert.match(floor, /will-change: transform/);
  assert.match(floor, /transition: transform var\(--dur-camera\) var\(--ease-camera\)/);
  assert.match(readFileSync(`${__dirname}/../theme.css`, "utf8"), /--ease-camera: cubic-bezier\(0\.22, 1, 0\.36, 1\)/);
});

test("a layout that comes up while the camera is on its way waits until it has arrived, unless someone has no place yet", () => {
  const o = office({ motion: true });
  o.draw(chat(team("ui", "a"), team("win", "c")), true);
  o.arrive();
  const left = () => o.pod("ui").style.left;
  const before = left();
  o.fire(o.node("ui"), "click");
  SIZE.boss = [500, 340];
  try {
    o.draw();
    assert.equal(left(), before, "on the way");
    o.arrive();
    assert.notEqual(left(), before, "arrived");
    o.arrive();
    o.fire(o.el.office, "click");
    o.draw(chat(team("ui", "a"), team("win", "c"), team("docs", "d")));
    assert.ok(o.pod("docs").style.left && o.pod("docs").dataset.side, "a newcomer is placed at once");
  } finally { SIZE.boss = [350, 340]; }
});

test("a line is solid while there is work on it and dotted at rest", () => {
  const o = office();
  const busy = { status: "running" };
  o.draw(chat(team("rest", "r"), desk("run", { lead: null, status: "succeeded", asking: 0 }), desk("w", { lead: "run", status: "running", asking: 0 }, busy),
    desk("ask", { lead: null, status: "running", asking: 0 }, busy), desk("q", { lead: "ask", status: "running", asking: 1 }, busy), desk("idle"), desk("solo", null, busy)), true);
  const tones = o.el.wires.querySelectorAll("path").map((n) => n.getAttribute("class"));
  assert.deepEqual(tones, ["rest", "rest", "run", "run", "ask"], "resting lines lie below working ones, a question over all");
  const css = readFileSync(`${__dirname}/../chat.css`, "utf8");
  const rule = (selector) => css.split("\n").filter((line) => line.startsWith(`${selector} {`)).join("");
  for (const selector of ["#wires path", "#wires path.ask", "#wires .ask", "#wires path.run"]) assert.doesNotMatch(rule(selector), /dasharray/);
  assert.match(rule("#wires path.rest"), /stroke-dasharray: \.1 8\.4; opacity: \.42/);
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
  const free = o.orbit.camera(), spot = o.seen(o.pod("ui"));
  o.draw(chat(base()));
  assert.deepEqual(o.orbit.camera(), free);
  o.draw(chat(team("docs", "d"), base()));
  assert.deepEqual(o.orbit.camera(), free);
  assert.deepEqual(o.seen(o.pod("ui")), spot, "a newcomer does not push the others around while the reader looks");
  o.draw(chat(base(), desk("new")));
  assert.deepEqual(o.orbit.camera(), free);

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

test("a click folds a team by its caret only; anywhere else on it goes there, and the keyboard still folds", () => {
  const o = office();
  o.draw(chat(team("ui", "a")), true);
  const pod = () => o.pod("ui"), shut = () => pod().classList.contains("shut");
  o.fire(pod().querySelector(".pod-caret"), "click");
  assert.deepEqual([shut(), o.opened.length], [true, 0]);
  o.fire(pod().querySelector(".pod-tally"), "click");
  assert.deepEqual([shut(), o.opened.length], [false, 1], "going to a folded team opens it");
  o.fire(pod().querySelector(".pod-toggle"), "click", { detail: 0 });
  assert.deepEqual([shut(), o.opened.length], [true, 1]);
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
  assert.equal(o.el.boss.style.left, "");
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
  assert.ok(!rules.some(([selector, body]) => /finished-face\S*::(after|before)/.test(selector) && /content/.test(body)), "nothing is drawn onto a member's face");
  assert.ok(!rules.some(([selector, body]) => /voice-person\.boss::(after|before)/.test(selector) && /content/.test(body)), "nor onto the supervisor's");
  const status = rules.find(([selector]) => selector.startsWith(".stage :is(.desk:not(.compact) > .say"));
  assert.match(status[1], /position: static/);
  assert.ok(Number(/margin: 0 0 calc\((\d+)px \+ 4 \* var\(--u\)\)/.exec(status[1])[1]) + 4 - 5 >= 8, "8px left after the ring's own reach above the scene");
  const tags = rules.filter(([selector]) => /\.stage \.desk-tags$|\.worker \.desk-tags$/.test(selector));
  assert.ok(tags.length >= 2 && tags.every(([, body]) => !/position: absolute/.test(body)) && tags.some(([, body]) => /position: static/.test(body)));
  const padding = /padding: (?:(\d+)px|calc\((\d+)px \+ (\d+) \* var\(--u\)\)) (?:(\d+)px|calc\((\d+)px \+ (\d+) \* var\(--u\)\))/;
  for (const cls of ["pod", "room", "folded-team, .folded-direct"]) {
    const card = rules.find(([selector, body]) => selector.includes(`.stage`) && selector.includes(cls) && padding.test(body) && /border/.test(body));
    const size = padding.exec(card[1]).slice(1).map((v) => Number(v) || 0), y = size[0] + size[1] + size[2], x = size[3] + size[4] + size[5]; // --u is never below 1px
    assert.ok(y >= 8 && x >= 8, `${cls} keeps its marks off its edge`);
  }
});

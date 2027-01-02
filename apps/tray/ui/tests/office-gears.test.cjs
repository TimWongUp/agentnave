"use strict";
// Clockwork's wheels: the geometry on its own, and then how they start, stop and change places, on a clock the test winds.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

const TAU = 2 * Math.PI, mod = (a, step) => a - step * Math.round(a / step);
const near = (a, b, by, what) => assert.ok(Math.abs(a - b) <= by, `${what}: ${a} is not ${b}`);
// A page whose clock only moves by `at`. Every animation asked for is kept.
function gears() {
  const page = createPage({}), { context, document } = page, runs = [];
  document.timeline = { currentTime: 0 };
  document.createElementNS = (_, tag) => document.createElement(tag);
  Object.getPrototypeOf(document.body).animate = function (frames, timing) {
    const ends = [], run = { node: this, frames, timing, playing: true, finished: { then: (fn) => ends.push(fn) }, finish() { for (const fn of ends) fn(); }, set startTime(v) { this.from = v; this.playing = true; }, set currentTime(v) { this.held = v; }, pause() { this.playing = false; }, cancel() { if (runs.includes(run)) runs.splice(runs.indexOf(run), 1); } };
    runs.push(run);
    return run;
  };
  page.load("office-gears.js");
  const G = page.run("OfficeGears"), host = (name) => page.add("div", { class: name });
  return { page, G, runs, host, root: document.documentElement, at: (ms) => { document.timeline.currentTime = ms; } };
}
// What a line is told about tide's water, as chat-office.js does: there is some, and it runs, exactly while there is work.
const water = (on, more = {}) => ({ level: on ? 2 : 0, still: !on, at: Math.PI, small: [], ...more });
// How deep the teeth of a small wheel at (x, y), turned by `s`, stand in those of a large one at 0,0, turned by `b`; below 0: clear.
function depth(G, Z, b, z, x, y, s) {
  const big = G.wheel(Z), small = G.wheel(z), inside = (wheel, at, X, Y) => {
    const r = Math.hypot(X, Y);
    return r >= wheel.tip ? -Infinity : r <= wheel.root ? wheel.root - r : (G.tooth(wheel.z, r) - Math.abs(mod(Math.atan2(Y, X) - at, wheel.step))) * r;
  };
  let deep = -Infinity;
  const each = (wheel, at, fn) => { for (let i = 0; i < wheel.z; i++) for (let k = 0; k <= 12; k++) for (const side of [-1, 1]) { const r = wheel.root + ((wheel.tip - wheel.root) * k) / 12, a = at + i * wheel.step + side * G.tooth(wheel.z, r); fn(r * Math.cos(a), r * Math.sin(a)); } };
  each(small, s, (X, Y) => { deep = Math.max(deep, inside(big, b, X + x, Y + y)); });
  each(big, b, (X, Y) => { deep = Math.max(deep, inside(small, s, X - x, Y - y)); });
  return deep;
}

test("large and small wheels have teeth of one size, and stand a pitch radius of each apart", () => {
  const { G } = gears();
  const m = G.TEETH.member, Z = G.TEETH.lead;
  for (const z of [m, Z, G.TEETH.pinion, G.meeting(6).Z]) {
    const { pitch, tip, root, step } = G.wheel(z);
    assert.ok(tip - root <= 0.8 * G.RIM, `${z}: a tooth is lower than the rim is deep`);
    near(pitch * step, Math.PI * G.M, 1e-9, `${z}: the way from one tooth to the next`);
    near(tip - root, G.wheel(G.TEETH.member).tip - G.wheel(G.TEETH.member).root, 1e-9, `${z}: the height of a tooth`);
    near(pitch / G.wheel(G.TEETH.member).pitch, z / m, 1e-9, `${z}: teeth are to teeth as radius to radius`);
    // A tooth is wide enough to be seen as one all the way up, and gets narrower.
    let last = Infinity;
    for (let r = root; r <= tip; r += 1) { const wide = 2 * r * G.tooth(z, r); assert.ok(wide > 2.5 && wide <= last + 1.2, `${z}: ${wide} at ${r}`); last = wide; }
  }
  // Up to the bottom of the other's gap, but not into it.
  for (const Z of [G.TEETH.lead, 60]) {
    near(G.apart(Z), G.wheel(Z).pitch + G.wheel(G.TEETH.member).pitch, 1e-9, "apart");
    const air = G.apart(Z) - G.wheel(Z).tip - G.wheel(G.TEETH.member).root;
    assert.ok(air > 0 && air < 2.5, `${air}`);
  }
  assert.ok(G.wheel(Z).root >= 144 && G.wheel(m).root - 2 >= G.FACE / 2, "the teeth stand outside whoever is in the wheel, and the outer-only small gear leaves uniform clearance around the enlarged 80px face");
  // Drawn alike: the same rim, and teeth as high.
  const rim = (z) => { const d = G.outline(z), hole = Number(/ZM(\S+) 0A/.exec(d)[1]); return [G.wheel(z).root - hole, Math.max(...[...d.matchAll(/[LQ]([-\d.]+) ([-\d.]+)/g)].map(([, x, y]) => Math.hypot(x, y))) - hole]; };
  rim(m).forEach((v, i) => near(v, rim(Z)[i], 0.03, "rim and tooth"));
});

test("one to seven small wheels are in the mesh of the large one at any time: no tooth in another, and hardly any play", () => {
  const { G } = gears();
  for (const [n, more] of [[1], [2], [3], [4], [5], [6], [7], [7, true]]) {
    const { Z, cells } = G.team(n, more), D = G.apart(Z);
    for (const turn of [0, 1.3, -2.2]) for (const t of [0, 137, 4321, 29999, 60000, 7654321]) for (const cell of cells) {
      const th = turn + cell, s = G.mesh(G.TEETH.member, Z, th, t), b = G.drive(t), x = D * Math.cos(th), y = D * Math.sin(th);
      const deep = depth(G, Z, b, G.TEETH.member, x, y, s);
      assert.ok(deep <= 0.02, `${n} at ${t}: ${deep} into each other`);
      // Turned by a little more than the play either way, they would touch.
      for (const off of [-1, 1]) assert.ok(depth(G, Z, b, G.TEETH.member, x, y, s + (off * 1.4) / G.wheel(G.TEETH.member).pitch) > 0, `${n} at ${t}: they are in touch`);
    }
  }
  // The other way round, and as much faster as there are fewer teeth.
  const rate = (at) => (at(1000) - at(0)) / 1000;
  near(rate((t) => G.mesh(G.TEETH.member, G.TEETH.lead, 0.4, t)) / rate(G.drive), -G.TEETH.lead / G.TEETH.member, 1e-9, "the ratio");
  near(G.drive(G.TURN), TAU, 1e-9, "one turn");
  assert.ok(G.TURN >= 60000);
});

test("neighbours never touch, in the mesh or back from it, and everyone stays within the parts others keep clear of", () => {
  const { G } = gears(), { tip } = G.wheel(G.TEETH.member);
  const spots = (Z, a) => [0, G.OUT].map((out) => [(G.apart(Z) + out) * Math.cos(a), (G.apart(Z) + out) * Math.sin(a)]);
  for (const [n, more] of [[0], [0, true], [1], [2], [3], [4], [5], [6], [7], [7, true]]) {
    const { Z, cells, parts, more: count, half } = G.team(n, more), what = `${n}${more ? " and more" : ""}`;
    assert.deepEqual([cells.length, Boolean(count)], [n, Boolean(more)]);
    near(cells.reduce((a, b) => a + b, 0), 0, 1e-9, `${what}: even to both sides`);
    const held = (x, y, r) => parts.some(([X, Y, , , R]) => Math.hypot(X - x, Y - y) + r <= R + 1e-6);
    assert.ok(held(0, 0, G.wheel(Z).tip), what);
    cells.forEach((a, i) => {
      for (const [x, y] of spots(Z, a)) {
        assert.ok(held(x, y, tip), `${what}: inside`);
        assert.ok(Math.abs(Math.atan2(y, x)) + Math.asin(tip / G.apart(Z)) <= half + 1e-9, `${what}: inside the angle`);
        if (i) for (const [X, Y] of spots(Z, cells[i - 1])) assert.ok(Math.hypot(X - x, Y - y) - 2 * tip >= 4, `${what}: air between ${i - 1} and ${i}`);
        if (count) assert.ok(Math.hypot(count[1] * Math.cos(count[0]) - x, count[1] * Math.sin(count[0]) - y) - tip >= 19, `${what}: the number is clear of ${i}`);
      }
    });
    assert.ok(half < Math.PI - 0.6, `${what}: the way to the supervisor is open`);
  }
  assert.ok(G.apart(G.TEETH.lead) + G.OUT - tip > G.wheel(G.TEETH.lead).tip, "back from the mesh the teeth are apart");
});

// How large a figure and how large the text is on the floor: roomy, crowded, and as full as it gets.
const CUTS = [[175, 1.3], [174, 1.9], [165, 2.45], [153, 2.95], [150, 3.05], [132.4, 3.5]];

test("a meeting's table rolls on a wheel right under its middle: everyone with the same room, upright on it, and no tooth ever in another", () => {
  const { G } = gears(), { tip, pitch: small } = G.wheel(G.TEETH.pinion), swung = [0, G.SWING, -G.SWING, 0.37 * G.SWING, -0.61 * G.SWING];
  const holds = (parts, x, y) => parts.some(([X, Y, w, h, r]) => Math.hypot(Math.max(0, Math.abs(X - x) - w), Math.max(0, Math.abs(Y - y) - h)) <= r + 5); // others keep further off than that
  const on = (r, a) => [r * Math.sin(a), r * Math.cos(a)];
  for (const [size, text] of CUTS) for (const lines of [1, 2, 3]) for (const n of [1, 2, 3]) {
    const what = `${n} of ${size} with ${lines} lines of ${text}`, plan = G.meeting(n, size, text, lines), full = G.meeting(3, size, text, lines), { cut } = plan, half1 = size * 0.41;
    const { Z, z, seats, end, half, pin, title, parts, R } = plan, { step, pitch, root } = G.wheel(Z), top = R - cut.say + 4;
    assert.equal(seats.length, n);
    near(seats.reduce((sum, { x }) => sum + x, 0), 0, 1e-6, `${what}: the same to both sides`);
    for (let i = 1; i < seats.length; i++) near((seats[i].a - seats[i - 1].a) * R, cut.seat, 1e-6, `${what}: as far apart as any two`);
    for (const { a, x, y } of seats) { near(Math.hypot(x, y), R, 1e-6, `${what}: their feet are at the edge of the table`); near(Math.atan2(x, y), a, 1e-9, `${what}: and they lean as it does there`); }
    assert.ok((end - seats.at(-1).a) * R >= cut.seat / 2 - 1e-6, `${what}: the table reaches past the last one`);
    assert.ok(cut.seat >= size, `${what}: nobody is over their neighbour`);
    if (n > 1) assert.ok(end > G.meeting(n - 1, size, text, lines).end, "the more there are, the longer it is");
    assert.deepEqual([Z, R, pin], [full.Z, full.R, full.pin], `${what}: a piece of the same round, on the same wheel`);
    assert.ok(R + cut.deep > root - G.RIM && R + cut.deep < root, `${what}: the teeth stand out from under the table`);
    assert.equal(pin[0], 0, `${what}: the wheel is right under the middle`);
    near(pin[1], pitch + small, 1e-9, `${what}: and they mesh`);
    assert.ok(pin[1] - tip > R + cut.deep, `${what}: the wheel is clear of whatever is on the table`);
    for (const by of swung) {
      // Nothing is said over the title, and whoever sits there, the table, the wheel and the number are within what others keep clear of.
      for (const { a } of seats) {
        // What they say is level, straight over the head whichever way that leans, and no larger than there is room for (chat.css, .say; chat-office.js, fitSays).
        for (const u of [0.6, 1.2, cut.aloud]) assert.ok((R - cut.head - 17 * u) * Math.cos(a + by) - 9.5 * u >= title.y + 2, `${what} at ${by}, text of ${u}: the title is clear of what they say`);
        for (const [r, side] of [[R, -half1], [R, half1], [top, -half1], [top, half1]]) { const [x, y] = on(r, a + by); assert.ok(holds(parts, x + side * Math.cos(a + by), y - side * Math.sin(a + by)), `${what} at ${by}: their room`); }
      }
      for (const a of [-half, -half / 2, 0, half / 2, half]) for (const r of [R, G.wheel(Z).tip]) assert.ok(holds(parts, ...on(r, a + by)), `${what} at ${by}: the table's room`);
      assert.ok(Math.abs(by) + step <= half, `${what}: there are teeth where the wheel is`);
      // It goes round by as much as the table goes on: neither slips.
      near((G.pinion(plan, by) - G.pinion(plan, 0)) * small, -by * pitch, 1e-9, `${what}: as far along the one as along the other`);
      assert.ok(depth(G, Z, Math.PI / 2 - by, z, pin[0], pin[1], G.pinion(plan, -by)) <= 0.02, `${what} at ${by}: no tooth in another`);
      for (const off of [-1, 1]) assert.ok(depth(G, Z, Math.PI / 2 - by, z, pin[0], pin[1], G.pinion(plan, -by) + (off * 1.4) / small) > 0, `${what} at ${by}: they are in touch`);
    }
  }
  near((G.SWING * 180) / Math.PI, 4, 0.01, "a little");
  assert.ok(Math.max(...Array.from({ length: 999 }, (_, i) => Math.abs(G.rock(i * 37)))) <= G.SWING && G.ROCK >= 6000 && G.ROCK <= 8000, "and slowly");
  // From four on it is the table of three, and its wheel has room for how many more there are: two digits as well, at the
  // largest their text gets (chat.css, .room-more), within the teeth and in tide within the glint.
  for (const cut of CUTS) for (const n of [4, 5, 12, 40]) assert.equal(G.meeting(n, ...cut), G.meeting(G.CROWD_SEATS, ...cut));
  // The widths are what a browser measures of "+9" and "+12", in ems.
  const { root: inner } = G.wheel(G.meeting(4).z), css = readFileSync(`${__dirname}/../chat.css`, "utf8"), set = (rule) => Number(rule.exec(css)[1]);
  for (const [size, em] of [[set(/\.room-more > \.n \{ font-size: calc\((\d+) \*/), 1.25], [set(/\.room-more\[data-long\] > \.n \{ font-size: calc\((\d+) \*/), 1.83]]) {
    assert.ok(size >= 12, "never smaller than any other text there");
    assert.ok(Math.hypot(em, 0.72) * size * 3.5 / 2 < inner - 3, `${size}: ${Math.hypot(em, 0.72) * size * 3.5 / 2} within ${inner}`);
  }
  // Up to three take the room of that, so nobody on the canvas moves or gets smaller as others join.
  const room = ({ parts }) => [[0, -1], [1, -1], [0, 1], [1, 1]].map(([k, sign]) => Math.round(sign * Math.max(...parts.map((p) => sign * p[k] + p[k + 2] + p[4]))));
  for (const cut of CUTS) for (const n of [1, 2, 3]) assert.deepEqual(room(G.meeting(n, ...cut)), room(G.meeting(4, ...cut)));
  // What there is to set is in one place.
  assert.deepEqual([G.TABLE.swing, G.TABLE.rock, G.SWING, G.ROCK, G.SETTLE], [4, 7000, (4 * Math.PI) / 180, G.TABLE.rock, G.TABLE.settle]);
});

test("a meeting's table is as deep as what is written on it, and gets deeper from below: nobody at it or around it moves for that", () => {
  const { G } = gears(), tip = G.wheel(G.TEETH.pinion).tip;
  const sides = ({ parts, R }) => [[0, -1], [1, -1], [0, 1], [1, 1]].map(([k, sign]) => sign * Math.max(...parts.map((p) => sign * p[k] + p[k + 2] + p[4])) - (k ? R : 0));
  for (const [size, text] of CUTS) for (const n of [1, 2, 3]) {
    const [one, two, three] = [1, 2, 3].map((lines) => G.meeting(n, size, text, lines)), what = `${n} of ${size} with text of ${text}`;
    for (const { cut, pin, spare, R } of [one, two, three]) {
      near(cut.head, 0.65 * size, 1e-9, `${what}: they sit behind it, and not on it`);
      near(cut.lip, 0.12 * size, 1e-9, `${what}: the plane before them`);
      assert.ok(cut.deep - cut.lip - 4 >= 12 * cut.lines * text, `${what}: ${cut.lines} lines have room on its front`);
      assert.ok(cut.deep >= 0.37 * size - 1e-9, `${what}: it hides what is under its edge`);
      assert.ok(spare >= -1e-9, `${what}: it stays within the room it keeps`);
      near(pin[1] + spare - R, two.pin[1] + two.spare - two.R, 1e-6, `${what}: the place kept for its wheel, from the edge they sit at`);
    }
    assert.deepEqual([one.cut.lines, two.cut.lines], [1, 2], what);
    assert.ok(one.cut.deep <= two.cut.deep && two.cut.deep <= three.cut.deep, what);
    if (three.cut.lines < 3) assert.equal(three, two, `${what}: no more lines than there is room for, and then it is that table`);
    for (const plan of [one, three]) sides(plan).forEach((v, i) => near(v, sides(two)[i], 1e-6, `${what}: the same room, side ${i}`));
    for (const plan of [one, three]) { near(plan.R, two.R, 1e-6, `${what}: on the same curve`); plan.seats.forEach(({ a }, i) => near(a, two.seats[i].a, 1e-9, `${what}: in the same places`)); }
    // The small wheel hangs right under the front, not where the deepest table would have it.
    for (const { cut, pin, R } of [one, two, three]) assert.ok(pin[1] - tip - R - cut.deep < 14, `${what}: ${pin[1] - tip - R - cut.deep} under it`);
  }
  assert.ok(CUTS.some((cut) => G.meeting(3, ...cut, 3).cut.lines === 3) && G.meeting(3, ...CUTS[0], 1).cut.deep < 0.4 * CUTS[0][0], "a thin table for one line, a deeper one where it takes three");
});

test("a meeting's table starts, stops and comes to rest without a jump, whoever sits at it goes with it, and what they say stays level", () => {
  const { G, at, runs, host, root, page } = gears(), table = host("table"), scene = host("mscene"), plan = G.meeting(3), turn = (t) => table.bench.at(t).a;
  scene.innerHTML = "";
  const seat = page.document.createElement("div"), say = page.document.createElement("span");
  seat.className = "seat";
  say.className = "say";
  seat.append(say);
  scene.append(seat);
  const smooth = (from, to, what) => { for (let t = from; t < to; t += 8) assert.ok(Math.abs(turn(t + 8) - turn(t)) < 0.0012, `${what} at ${t}: ${turn(t + 8) - turn(t)}`); };
  const endless = () => runs.filter(({ timing }) => timing.iterations === Infinity);
  G.bench(table, plan, { on: true, scene, calm: true });
  assert.ok(endless().length === runs.length && runs.every(({ timing }) => timing.duration === G.ROCK), "one loop, in one time");
  assert.deepEqual(runs.map(({ node }) => node), [...table.querySelectorAll("b"), scene, say], "the table, its wheel, whoever sits there, and what they say");
  // Only transforms: nothing is laid out anew as it goes.
  for (const { frames } of runs) for (const frame of frames) assert.deepEqual(Object.keys(frame).filter((key) => !["offset", "easing"].includes(key)).length, 1);
  near(turn(5000), G.rock(5000), 1e-9, "by the clock");
  at(5000);
  const count = runs.length;
  G.bench(table, plan, { on: true, scene });
  assert.equal(runs.length, count, "asked again, nothing plays");
  G.bench(table, plan, { on: false, scene });
  smooth(4900, 5000 + G.SETTLE + 100, "stopping");
  near(turn(5000 + G.SETTLE), 0, 1e-9, "it comes to rest level");
  assert.equal(endless().length, 0);
  at(9000);
  G.bench(table, plan, { on: true, scene });
  smooth(8900, 14000, "starting");
  assert.ok(Math.max(...Array.from({ length: 900 }, (_, i) => Math.abs(turn(9000 + 10 * i)))) <= G.SWING + 1e-9, "never further than it may");
  // Stopped on its way it goes back from there, and on again from there.
  at(11000);
  G.bench(table, plan, { on: false, scene });
  at(11600);
  G.bench(table, plan, { on: true, scene });
  smooth(10900, 15000, "stopped and started again on its way");
  // As others join the table gets longer on its way: it is the same one, and nothing of its move starts anew.
  at(15300);
  const before = turn(15300), going = [...endless()];
  G.bench(table, G.meeting(5), { on: true, scene });
  assert.deepEqual(endless(), going);
  near(turn(15300), before, 1e-9, "a longer table");
  assert.ok(Math.abs(before) > 0.005);
  smooth(15300, 21000, "a longer table");
  const rocking = () => runs.filter(({ timing }) => timing.duration !== 260); // but for the end of the table that comes in
  G.hold(true);
  assert.ok(rocking().length && rocking().every(({ playing }) => !playing));
  G.hold(false);
  root.toggleAttribute("data-still", true);
  G.refresh();
  assert.equal(rocking().length, 0);
  G.clear(table);
  assert.equal(table.children.length, 0);
});

test("the hands of the clock, at any time of the day", () => {
  const { G } = gears(), hands = (...time) => { const { hour, minute, second } = G.hands(new Date(2026, 5, 1, ...time)); return [hour, minute, second]; };
  assert.deepEqual(hands(0, 0, 0), [0, 0, 0]);
  assert.deepEqual(hands(12, 0, 0), [0, 0, 0]);
  assert.deepEqual(hands(3, 30, 0), [105, 180, 0]);
  assert.deepEqual(hands(15, 30, 0), [105, 180, 0]);
  assert.deepEqual(hands(11, 59, 59), [359.5, 354, 354]);
  // The second hand goes round as a large wheel does.
  near((G.drive(1000) * 360) / TAU, hands(0, 0, 1)[2], 1e-9, "in step with the wheels");
});

// ---- in motion
const spec = (G, hosts, n, on, { more = false, busy = false } = {}) => ({ Z: G.TEETH.lead, on: busy || on.length > 0, small: G.team(n, more).cells.map((th, i) => ({ host: hosts[i], th, on: on.includes(i) })) });
// Everything at time t: no tooth in another, neighbours apart. Says who is in the mesh.
function check(G, lead, hosts, t, what) {
  const b = lead.gear.at(t).a, all = hosts.filter((h) => h.gear).map((h) => ({ ...h.gear.at(t) })).map((one) => ({ ...one, x: (G.apart(G.TEETH.lead) + one.out) * Math.cos(one.th), y: (G.apart(G.TEETH.lead) + one.out) * Math.sin(one.th) }));
  all.forEach((one, i) => {
    const deep = depth(G, G.TEETH.lead, b, G.TEETH.member, one.x, one.y, one.a);
    assert.ok(deep <= 0.05, `${what}, ${t}: ${i} is ${deep} in the other's teeth`);
    if (i) assert.ok(Math.hypot(one.x - all[i - 1].x, one.y - all[i - 1].y) - 2 * G.wheel(G.TEETH.member).tip > 1, `${what}, ${t}: ${i - 1} and ${i} touch`);
  });
  return all.map(({ mesh }) => Boolean(mesh));
}

test("a move stays at its end until it is dropped there, so its last frame never shows where it began", () => {
  const { G, runs, host, at } = gears(), lead = host("lead"), member = host("member");
  const set = (on, calm) => G.set(lead, { Z: G.TEETH.lead, on, small: [{ host: member, th: 0, on }], calm });
  set(false, true);
  at(1000);
  set(true);
  const moves = runs.filter((run) => run.timing.iterations !== Infinity);
  assert.equal(moves.length, 3);
  assert.ok(moves.every((run) => run.timing.fill === "forwards"));
  for (const run of moves) run.finish();
  assert.ok(runs.length === 2 && runs.every((run) => run.timing.iterations === Infinity && !run.timing.fill), "only the even loops go on");
});

test("coming and going, starting and stopping, no tooth ever jumps or stands in another", () => {
  const { G, host, at } = gears(), lead = host("lead"), hosts = Array.from({ length: 7 }, (_, i) => host(`m${i}`));
  let t = 1000, last = null;
  at(t);
  G.set(lead, { ...spec(G, hosts, 1, [0]), calm: true });
  // One comes after another until there are seven; some are through, ask or fail, go on, and in the end nobody is at work.
  const steps = [[1, [0]], [2, [0, 1]], [3, [0, 1, 2]], [4, [0, 1, 2, 3]], [5, [1, 2, 3, 4]], [6, [1, 3, 4, 5], [2]], [7, [1, 3, 4, 5, 6], [2]], [7, [0, 1, 3, 5], [2]], [7, [5], [2]], [7, [], [2]], [7, [2, 6]], [7, []], [7, [0, 1, 2, 3, 4, 5, 6]], [5, [0, 4]]];
  // Slowly, so each has settled, and then so fast that every change comes in the middle of the one before.
  for (const wait of [2400, 400, 130]) for (const [n, on, bad] of steps) {
    at(t);
    G.set(lead, spec(G, hosts, n, on, { bad }));
    for (const one of hosts.slice(n)) G.bare(one);
    const what = `every ${wait}, ${n} with ${on}`;
    for (const end = t + wait; t < end; t += 10) {
      if (t % 40 === 0) check(G, lead, hosts.slice(0, n), t, what);
      const now = [lead, ...hosts.slice(0, n)].map((h) => ({ h, gear: h.gear, ...h.gear.at(t) }));
      for (const one of now) {
        const was = last?.find(({ gear }) => gear === one.gear);
        // Between two moments 10 ms apart, nothing goes further than it can be seen to go. In the mesh a wheel turns as far as it rolls.
        const rolls = was?.mesh && one.mesh ? (one.th - was.th) * (1 + G.TEETH.lead / G.TEETH.member) : 0;
        if (was) assert.ok(Math.abs(mod(one.a - was.a - rolls, G.wheel(one.gear.z).step)) * G.wheel(one.gear.z).pitch < (was.mesh && one.mesh ? 1.2 : 4), `${what}, ${t}: a wheel jumps`);
        if (was?.th !== undefined) assert.ok(Math.hypot(one.out - was.out, 200 * (one.th - was.th)) < 6, `${what}, ${t}: somebody jumps`);
      }
      last = now;
    }
    if (wait === 2400) {
      assert.deepEqual(check(G, lead, hosts.slice(0, n), t, what), Array.from({ length: n }, (_, i) => on.includes(i)), `${what}: whoever is at work is in the mesh`);
      const still = (h) => h.gear.at(t).a === h.gear.at(t + 500).a;
      assert.deepEqual([lead, ...hosts.slice(0, n)].map(still), [!on.length, ...Array.from({ length: n }, (_, i) => !on.includes(i))], `${what}: and nobody else turns`);
      for (const [i, h] of hosts.slice(0, n).entries()) assert.equal(h.gear.at(t).out, on.includes(i) ? 0 : G.OUT);
    }
  }
});

// The speed of `at` from t on, a share of what it is when it has settled.
const speeds = (at, t, span = 2600) => { const usual = (at(t + 9000) - at(t + 8000)) / 1000; return Array.from({ length: span / 10 }, (_, i) => (at(t + 10 * i + 10) - at(t + 10 * i)) / 10 / usual); };
const evenly = (at, t, what) => { const all = speeds(at, t), low = Math.min(...all), high = Math.max(...all); assert.ok(low > -0.01 && high < 1.35, `${what}: from ${low.toFixed(2)} to ${high.toFixed(2)} of its speed`); };
test("whoever starts gathers speed evenly, wherever their teeth are: nothing jerks back or races ahead before it is in step", () => {
  let longest = 0;
  for (let k = 0; k < 24; k++) {
    const { G, host, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b"), host("c")], strand = host("strand"), t = 3000 + 91 * k; // over two teeth
    const chain = (on, calm) => G.belt(strand, { long: 600, from: 254, to: 148.5, u: 1.6, on, calm });
    // At work, through a while ago or only just, and at work again.
    at(1000);
    G.set(lead, { ...spec(G, hosts, 2, [0]), calm: true });
    chain(true, true);
    at(1500);
    G.set(lead, spec(G, hosts, 2, []));
    chain(false);
    at(t);
    G.set(lead, spec(G, hosts, 2, [0]));
    chain(true);
    evenly((time) => lead.gear.at(time).a, t, `${k}: the large wheel`);
    evenly((time) => hosts[0].gear.at(time).a, t, `${k}: a small one from rest`);
    evenly((time) => strand.belt.at(time).a, t, `${k}: the chain`);
    for (let ms = 0; ms < 3000; ms += 20) if (hosts[0].gear.at(t + ms).out === 0) { longest = Math.max(longest, ms); break; } else assert.ok(ms < 2900, `${k}: never in the mesh`);
    // Someone new, for whom the others make room, and one of those goes to work in the same moment.
    at(t + 3000);
    G.set(lead, spec(G, hosts, 3, [0, 1, 2]));
    for (const i of [0, 1, 2]) evenly((time) => hosts[i].gear.at(time).a, t + 3000, `${k}: ${i}, in the mesh, at rest or new, as the others make room`);
    if (k % 6 === 0) for (let ms = 0; ms < 2400; ms += 60) check(G, lead, hosts, t + 3000 + ms, `${k}`);
  }
  assert.ok(longest <= 2100, `in the mesh after ${longest} ms at most`);
});

test("who is on the way to a place and gets another goes on from the speed they have", () => {
  const { G, host, at } = gears(), lead = host("lead"), hosts = Array.from({ length: 5 }, (_, i) => host(`m${i}`)), one = hosts[0];
  at(1000);
  G.set(lead, { ...spec(G, hosts, 2, [0, 1]), calm: true });
  for (const [t, n] of [[2000, 3], [2300, 4], [2550, 5]]) {
    const pace = (time) => one.gear.at(time + 1).th - one.gear.at(time).th, before = t > 2000 ? pace(t) : 0;
    at(t);
    G.set(lead, spec(G, hosts, n, [0, 1]));
    near(pace(t), before, 1e-5, `${n}: its pace`);
  }
});

test("another theme while someone goes into the mesh or comes out of it: they are there, and not left halfway", () => {
  for (const ms of [100, 600, 1100, 1700]) {
    const { G, host, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b")];
    at(1000);
    G.set(lead, { ...spec(G, hosts, 2, [0]), calm: true });
    at(2000);
    G.set(lead, spec(G, hosts, 2, [1]));
    at(2000 + ms);
    G.recut();
    assert.deepEqual([hosts.map((h) => h.gear.at(2000 + ms).out), hosts.map((h) => Boolean(h.style.transform))], [[G.OUT, 0], [true, false]], `after ${ms}`);
    check(G, lead, hosts, 5000, `after ${ms}`);
  }
});

// WebKit shows a loop late, by as long as the move took, once a move over it is dropped. Nothing the page can read tells, so it must not come to that.
test("no element ever has a loop and a move at once: the loop goes on as the move ends, on its clock, and held if nobody sees it", () => {
  const { G, runs, host, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b")], strand = host("strand"), table = host("table"), scene = host("mscene");
  const all = (on) => {
    G.set(lead, spec(G, hosts, 2, on ? [0, 1] : []));
    G.belt(strand, { long: 600, from: 254, to: 148.5, u: 1.6, on, calm: false });
    G.bench(table, G.meeting(3), { on, scene });
  };
  const alone = (what) => assert.equal(new Set(runs.map(({ node }) => node)).size, runs.length, what);
  const loops = () => runs.filter(({ timing }) => timing.iterations === Infinity);
  at(1000);
  all(false);
  at(5000);
  all(true);
  alone("on their way");
  assert.equal(loops().length, 0);
  strand.toggleAttribute("data-unseen", true);
  at(9000);
  for (const run of [...runs]) run.finish();
  alone("there");
  assert.deepEqual([loops().length, runs.length], [8, 8], "three wheels, two runs of the chain, and the table's three parts");
  assert.ok([lead, ...hosts].every(({ gear }) => gear.loop.from === 0 && gear.loop.run.from === 0), "by the clock");
  assert.ok(strand.belt.loops.length === 2 && strand.belt.loops.every(({ run }) => !run.playing), "out of sight");
  all(false);
  alone("stopping");
  // Stopped before they got there: what would have followed does not.
  for (const run of [...runs]) run.finish();
  at(20000);
  all(true);
  const old = [...runs];
  at(20100);
  all(false);
  for (const run of old) run.finish();
  assert.equal(loops().length, 0);
});

test("whoever stops while making room and goes to work again at once comes out of the mesh first all the same", () => {
  for (const [first, then] of [[2, 3], [3, 2]]) for (const ms of [20, 50, 150, 290]) {
    const { G, host, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b"), host("c")], one = hosts[0];
    const set = (t, n, on) => { at(t); G.set(lead, spec(G, hosts, n, on)); for (const gone of hosts.slice(n)) G.bare(gone); };
    at(1000);
    G.set(lead, { ...spec(G, hosts, first, [0, 1]), calm: true });
    set(4000, then, [1]);
    for (let t = 4000; t < 4000 + ms; t += 10) check(G, lead, hosts.slice(0, then), t, `${then}, before ${ms}`);
    set(4000 + ms, then, [0, 1]);
    evenly((time) => one.gear.at(time).a, 4000 + ms, `${first} to ${then}, again after ${ms}`);
    for (let t = 4000 + ms; t < 7500; t += 10) check(G, lead, hosts.slice(0, then), t, `${then}, after ${ms}`);
    assert.equal(one.gear.at(7500).out, 0);
  }
});

test("whoever stops on the way to a place still gets there, whoever else comes and goes meanwhile", () => {
  const { G, runs, host, at } = gears(), lead = host("lead"), [a, b, c, d] = ["a", "b", "c", "d"].map(host), three = G.team(3).cells;
  at(1000);
  G.set(lead, { ...spec(G, [a, b], 2, [1]), calm: true });
  at(4000);
  G.set(lead, spec(G, [a, b, c], 3, [0, 1]));
  at(4050);
  G.bare(b);
  G.set(lead, spec(G, [a, d, c], 3, [])); // someone else has the place of the one everybody waited for
  const far = G.apart(G.TEETH.lead), rests = `translate(${(G.OUT * Math.cos(three[0])).toFixed(2)}px, ${(G.OUT * Math.sin(three[0])).toFixed(2)}px)`;
  near(a.gear.at(9000).th, three[0], 1e-9, "its place");
  assert.equal(a.style.transform, rests, `where it is left, ${far} from the middle`);
  assert.equal(runs.find(({ node }) => node === a).frames.at(-1).transform, rests, "and where its move ends");
});

test("whoever was put in their place at once, at rest or calmly, comes out of the mesh as slowly as anyone", () => {
  for (const calm of [true, false]) {
    const { G, host, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b"), host("c")], [one] = hosts;
    at(1000);
    G.set(lead, { ...spec(G, hosts, 2, [0, 1]), calm: true });
    at(4000);
    if (!calm) G.hold(true);
    G.set(lead, { ...spec(G, hosts, 3, [0, 1]), calm });
    if (!calm) G.hold(false);
    assert.equal(one.gear.at(4000).out, 0);
    at(4290);
    G.set(lead, spec(G, hosts, 3, [1]));
    for (let t = 4290; t < 4600; t += 10) assert.ok(one.gear.at(t + 10).out - one.gear.at(t).out < 0.6, `${calm ? "calm" : "at rest"}, ${t}`);
    assert.equal(one.gear.at(4590).out, G.OUT);
  }
});

test("a wheel is turned by one even loop each, moves are played frame by frame before it, and asking again plays nothing", () => {
  const { G, host, runs, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b")];
  at(5000);
  G.set(lead, { ...spec(G, hosts, 2, [0, 1]), calm: true });
  const loops = () => runs.filter((r) => r.timing.iterations === Infinity);
  assert.deepEqual(runs.map((r) => [r.node === lead.gear.b, r.timing.iterations, Math.round(r.timing.duration)]), [[true, Infinity, 60000], [false, Infinity, Math.round((60000 * G.TEETH.member) / G.TEETH.lead)], [false, Infinity, Math.round((60000 * G.TEETH.member) / G.TEETH.lead)]], "there at once");
  assert.ok(loops().every((r) => r.from === 0 && r.frames.length === 2 && !r.timing.easing), "all on one clock, evenly");
  const before = [...runs];
  G.set(lead, spec(G, hosts, 2, [0, 1]));
  assert.deepEqual(runs, before);
  // One is through: it comes out, once, and its loop is gone. Only transforms are ever played.
  G.set(lead, spec(G, hosts, 2, [1]));
  const moves = runs.filter((r) => r.timing.iterations !== Infinity);
  assert.deepEqual([loops().length, moves.map((r) => r.node === hosts[0] || r.node === hosts[0].gear.b), moves.every((r) => r.timing.duration < 800 && r.from === 5000)], [2, [true, true], true]);
  for (const r of runs) for (const frame of r.frames) assert.deepEqual(Object.keys(frame), ["transform"]);
  assert.match(hosts[0].style.transform, /^translate\(/);
  assert.equal(hosts[1].style.transform, "");
  // Whoever stands in the wheel is outside of what turns.
  assert.deepEqual([lead.gear.el.parentNode === lead, lead.gear.b.parentNode === lead.gear.el, lead.gear.el.getAttribute("aria-hidden")], [true, true, "true"]);
  G.bare(lead);
  G.bare(hosts[1]);
  G.bare(hosts[0]);
  assert.deepEqual([runs.length, hosts[0].style.transform, lead.gear], [0, "", null]);
});

test("while the page rests every wheel is held, and all go on from there together", () => {
  const { G, host, runs, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b")];
  G.set(lead, { ...spec(G, hosts, 2, [0]), calm: true });
  at(7000);
  G.hold(true);
  assert.deepEqual(runs.map((r) => [r.playing, r.held]), [[false, 7000], [false, 7000]]);
  at(90000);
  G.set(lead, spec(G, hosts, 2, [0, 1])); // somebody starts meanwhile: there at once, and held as well
  assert.deepEqual([runs.length, runs.every((r) => !r.playing && r.held === 7000), hosts[1].gear.at(7000).out], [3, true, 0]);
  G.hold(false);
  assert.ok(runs.every((r) => r.playing && r.from === 83000));
  check(G, lead, hosts, 7000, "after the rest");
});

test("with less motion wanted nothing turns, and whoever is at work is in the mesh all the same", () => {
  const { G, host, runs, root, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b"), host("c")];
  const angle = (node) => (Number(/rotate\((\S+)deg\)/.exec(node.style.transform)[1]) * Math.PI) / 180;
  const drawn = (what) => hosts.forEach((h, i) => {
    if (h.style.transform) return;
    const th = h.gear.th, D = G.apart(G.TEETH.lead);
    assert.ok(depth(G, G.TEETH.lead, angle(lead.gear.b), G.TEETH.member, D * Math.cos(th), D * Math.sin(th), angle(h.gear.b)) <= 0.05, `${what}: ${i}`);
  });
  G.set(lead, { ...spec(G, hosts, 3, [0]), calm: true });
  at(3210);
  G.set(lead, spec(G, hosts, 3, []));
  at(9000);
  root.setAttribute("data-still", "");
  G.refresh();
  assert.equal(runs.length, 0);
  G.set(lead, spec(G, hosts, 3, [0, 2]));
  assert.deepEqual([runs.length, hosts.map((h) => Boolean(h.style.transform))], [0, [false, true, false]], "in and out of the mesh without a move");
  drawn("still");
  root.removeAttribute("data-still");
  G.refresh();
  assert.equal(runs.length, 3);
  drawn("under the loops");
});

test("whatever became of someone their wheel has all its teeth, and the state is its colour", () => {
  const { G, host } = gears(), lead = host("lead"), hosts = [host("a"), host("b")], cogs = (h) => h.gear.b.querySelectorAll(".cog"), drawn = (h) => cogs(h)[0].getAttribute("d");
  // All of the outline is there, tooth for tooth; what comes after it is cut out of the inside.
  const whole = () => { for (const [h, outline] of [[hosts[0], G.outerOutline(G.TEETH.member)], [hosts[1], G.outerOutline(G.TEETH.member)], [lead, G.outline(G.TEETH.lead)]]) assert.ok(cogs(h).length === 1 && drawn(h).startsWith(outline), "all its teeth, in one piece"); };
  G.set(lead, { ...spec(G, hosts, 2, [0]), calm: true });
  whole();
  assert.equal(hosts[0].gear.el.className, "gear gear-outline");
  // A small one is open only behind the face, and there is solid ground under all of it, so no rim shows inside the face and nothing through it.
  const [, hole] = /^M(\S+) 0A\S+ \S+ 0 1 0 -\1 0A\S+ \S+ 0 1 0 \1 0Z$/.exec(drawn(hosts[0]).slice(G.outerOutline(G.TEETH.member).length)), ground = hosts[0].gear.el.querySelector(".bay .ground");
  assert.ok(Number(hole) > G.FACE / 2 && Number(hole) < G.wheel(G.TEETH.member).root - 2, `the hole is hidden by the face: ${hole}`);
  assert.ok(ground && !ground.closest("b") && Number(ground.getAttribute("r")) > Number(hole), "and the ground reaches under the rim");
  // A large one is crossed out within its rim: no cut comes near a tooth, or near whoever stands in it.
  const cuts = drawn(lead).slice(G.outline(G.TEETH.lead).length), radii = [...cuts.matchAll(/A(\S+) \1 0 0 [01]/g)].map(([, r]) => Number(r)).filter((r) => r > 20), { root } = G.wheel(G.TEETH.lead);
  assert.equal((cuts.match(/Z/g) || []).length, 12);
  assert.ok(Math.min(...radii) > root - G.RIM + 2 && Math.max(...radii) < root - 2, `${Math.min(...radii)} ${Math.max(...radii)}`);
  assert.equal((G.outerOutline(G.TEETH.member).match(/Z/g) || []).length, 1, "outerOutline is a single closed contour");
  assert.equal(G.FACE, 80);
  G.set(lead, { ...spec(G, hosts, 2, []), calm: true });
  whole();
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8");
  assert.match(css, /:is\(\.gear, \.rack, \.pinion\) \.cog \{ --part: var\(--state, var\(--faint\)\);/);
  assert.match(css, /:is\(\.gear, \.pinion\) \.ground \{ fill: var\(--bg\); \}/);
});

test("from four on three are seen: whoever is at their answer, who waits for a reply, who answered last, and nobody moves for less", () => {
  const { G } = gears();
  assert.deepEqual([G.CROWD_AT, G.CROWD_SEATS], [4, 3]);
  const mk = (key, extra = {}) => ({ key, ask: false, run: false, done: false, lastAt: 0, ...extra }), run = { run: true }, ask = { ask: true }, done = (lastAt = 0) => ({ done: true, lastAt });
  const pick = (list, prev) => { const { slots, hidden } = G.crowdPick(list.map(([key, extra]) => mk(key, extra)), prev); return [slots.join(""), hidden]; };
  assert.deepEqual(pick([["a", run], ["b", done()], ["c", ask]]), ["abc", 0], "up to three everyone is there, as listed");
  assert.deepEqual(pick([["a", done(9)], ["b", ask], ["c", run], ["d", run], ["e", ask]]), ["bcd", 2], "at work before waiting, and among equals as listed");
  assert.deepEqual(pick([["a", ask], ["b", run], ["c", run], ["d", run]]), ["bcd", 1], "nor does who waits come before one at work");
  assert.deepEqual(pick([["a", done(1)], ["b", run], ["c", done(3)], ["d", done(2)]]), ["bcd", 1], "the places left go to who answered last");
  assert.deepEqual(pick([["a", done(100)], ["b", done(500)], ["c", done(300)], ["d", done(400)], ["e", done(200)]]), ["bcd", 2]);
  assert.deepEqual(pick([["a"], ["b", done()], ["c"], ["d", done()], ["e", done()]]), ["bde", 2], "who has not been asked yet comes last");
  // A poll that brings nothing new, and a later answer of someone else, move nobody.
  const idle = [["a", done(100)], ["b", done(500)], ["c", done(300)], ["d", done(400)], ["e", done(900)]];
  assert.deepEqual(pick(idle, ["a", "b", "c"]), ["abc", 2]);
  // Someone sets to work: they get the place of who comes last by now, and the others keep theirs.
  assert.deepEqual(pick([["a", run], ["b", done(5)], ["c", run], ["d", run]], ["a", "b", "c"]), ["adc", 1]);
  assert.deepEqual(pick([["a", run], ["b", run], ["c", run], ["d", run]], ["b", "c", "d"]), ["bcd", 1], "nobody at work makes way for another");
  assert.deepEqual(pick([["a", ask], ["b", run], ["c", run], ["d", run]], ["b", "c", "d"]), ["bcd", 1], "nor for one who waits");
  assert.deepEqual(pick([["a", ask], ["b", run], ["c", done(9)], ["d", run]], ["b", "c", "d"]), ["bad", 1], "one who has answered does");
  // Someone leaves the meeting, or joins it.
  assert.deepEqual(pick([["a", run], ["c", run], ["d", done()]], ["a", "b", "c"]), ["adc", 0]);
  assert.deepEqual(pick([["a", run], ["c", run]], ["a", "b", "c"]), ["ac", 0]);
  assert.deepEqual(pick([["x", run], ["a", run], ["b", run]], ["a", "b"]), ["abx", 0]);
});

// ---- the chain
const shiftOf = (node) => Number(/translateX\((\S+)px\)/.exec(node.style.transform)?.[1] || 0);
test("a chain reaches from under one plate to under the other, in whole links, and a message goes all of that way", () => {
  const { G } = gears();
  for (const u of [1.3, 1.6, 2.2]) for (const long of [430, 460, 612.5, 900]) {
    const from = 254, to = 148.5, { step, way, out, back, apart } = G.chain({ long, from, to, u }), what = `${long} at ${u}`;
    near(way / step, Math.round(way / step), 1e-9, `${what}: a whole number of links`);
    assert.ok(out + step / 2 < from && out + way - step / 2 > long - to, `${what}: out of sight before and after`);
    assert.ok(back - step / 2 > long - to && back - way + step / 2 < from, `${what}: and on the way back`);
    assert.ok(apart > step && apart < 2 * step, what);
    near(G.pace(step)(G.LAP), step, 1e-9, `${what}: one link in a lap`);
  }
});

test("the chain walks while its wheel turns, loses its speed when that stops, and starts again from where it lies", () => {
  const { G, host, runs, at } = gears(), node = host("strand"), spec = (on, more = {}) => ({ long: 600, from: 254, to: 148.5, u: 1.6, on, ...more });
  at(1000);
  G.belt(node, spec(true, { calm: true }));
  const loops = () => runs.filter((r) => r.timing.iterations === Infinity), step = G.chain(spec(true)).step;
  assert.deepEqual(loops().map((r) => [r.from, r.timing.duration, Array.from(r.frames, (f) => f.transform)]), [[0, G.LAP, ["translateX(0.00px)", `translateX(${step.toFixed(2)}px)`]], [0, G.LAP, ["translateX(0.00px)", `translateX(${(-step).toFixed(2)}px)`]]], "one run goes out, the other comes back");
  const before = [...runs];
  G.belt(node, spec(true));
  assert.deepEqual(runs, before, "asked again it plays nothing");
  // No link ever jumps: what a run is off by, up to whole links, only creeps.
  let t = 3777, last = node.belt.at(t).a;
  for (const on of [false, true, false, true, true, false]) {
    at(t);
    G.belt(node, spec(on));
    for (const end = t + (on ? 900 : 250); t < end; t += 10) { const { a } = node.belt.at(t); assert.ok(Math.abs(mod(a - last, step)) < 0.5, `${on} at ${t}: ${a - last}`); last = a; }
  }
  at(t + 2000);
  assert.deepEqual([loops().length, node.belt.at(t + 1000).a === node.belt.at(t + 2000).a], [0, true], "and then it lies still");
  near(shiftOf(node.belt.runs[0].children[0]), node.belt.at(t + 2000).a - step * Math.floor(node.belt.at(t + 2000).a / step), 0.01, "where it stopped");
  for (const r of runs) for (const frame of r.frames) assert.deepEqual(Object.keys(frame), ["transform"]);
  G.slack(node);
  assert.deepEqual([runs.length, node.belt, node.children.length], [0, null, 0]);
});

// The next link at either end, which is not drawn any more, would be under a plate.
const whole = (from, to, step, long) => from - step <= 254 && to + step >= long - 36;
// Whether both runs reach all the way from under one plate to under the other wherever they are between two links, and how far.
const strips = (node) => [".goes path", ".comes path"].map((one) => { const [, x, w] = /^M(\S+) 0h(\S+)$/.exec(node.querySelector(one).getAttribute("d")).map(Number); return [x, x + w]; });
const covers = (node, far, step, long = 600) => strips(node).every(([from, to], i) => [0, far].every((by) => { const x = i ? -by : by; return whole(from + x, to + x, step, long); }));
const seen = (node, step, long = 600) => covers(node, step, step, long) && strips(node).every(([from, to], i) => to + (i ? 0 : step) <= long + 0.16 * step && from - (i ? step : 0) >= -232);
test("both meeting runs follow the pinion pitch circle through a swing, a stop and a restart", () => {
  const { G, host, runs, at, root } = gears(), table = host("table"), scene = host("mscene"), node = host("strand");
  for (const [t, on, n] of [[0, true, 3], [1250, false, 2], [1700, true, 4]]) {
    at(t);
    const plan = G.meeting(n);
    G.bench(table, plan, { on, scene, calm: !t });
    G.belt(node, { long: 620, from: 254, to: 46, u: 1.3, on, bench: table.bench, water: water(on, { bench: table.bench }) });
    const pin = runs.find((r) => r.node === table.bench.parts[1].b);
    for (const [i, strip] of node.belt.runs.entries()) {
      const chain = runs.find((r) => r.node === strip.children[0]);
      assert.deepEqual([chain.from, chain.timing.duration, chain.frames.length], [pin.from, pin.timing.duration, pin.frames.length]);
      pin.frames.forEach(({ transform }, k) => {
        const angle = Number(/rotate\((.+)deg/.exec(transform)[1]) * Math.PI / 180;
        const travel = Number(/translateX\((.+)px/.exec(chain.frames[k].transform)[1]);
        near(travel, (i ? -1 : 1) * G.wheel(plan.z).pitch * (angle - G.pinion(plan, 0)), 0.006, `run ${i}, frame ${k}`);
      });
    }
  }
  G.send(node, "reply", true);
  assert.equal(node.belt.rides.size, 1);
  const [ride] = node.belt.rides;
  assert.deepEqual(Array.from(ride.run.run.frames, (f) => f.opacity), [1, 1], "override the hidden .ride for the whole trip");
  assert.ok(runs.every((r) => !node.belt.runs.includes(r.node)), "only the message speeds up");
  at(1900);
  const before = table.bench.at(1900).a;
  // In fan the dots go one way on a line of their own, and the table does as before.
  root.dataset.officeTheme = "fan";
  G.recut();
  assert.equal(node.belt.strips.length, 1);
  near(table.bench.at(1900).a, before, 1e-9, "changing theme during startup keeps the angle");
  root.dataset.officeTheme = "tide";
  G.recut();
  // Water runs one way, whatever it leads to: nothing of it goes to and fro with the table any more, and the table does as before.
  assert.deepEqual([node.belt.strips, node.belt.runs.length, table.bench.parts.length, node.belt.on], [undefined, 1, 3, true]);
  near(table.bench.at(1900).a, before, 1e-9, "changing theme during startup keeps the angle");
  root.setAttribute("data-still", "");
  G.refresh();
  at(3500);
  near(table.bench.at(3500).a, before, 1e-9, "frozen in place");
  root.removeAttribute("data-still");
  G.refresh();
  near(table.bench.at(3500).a, before, 1e-9, "starts again from there");
  G.slack(node);
  G.clear(table);
  assert.deepEqual(runs.map((r) => r.timing.duration), [260, 260], "only the two table resize fades remain");
  assert.ok(!["data-water", "data-met", "data-lull", "data-settles"].some((name) => table.hasAttribute(name)), "and no water under it");
});

test("a chain that only walks is never cut, as a cut costs a surface on every frame, and yet nothing of it is past the wheel", () => {
  for (const theme of ["clockwork", "tide", "fan"]) for (const u of [1, 1.6, 2.2, 3]) for (const long of [430.5, 600, 733.3]) {
    const { G, host, runs, root, at } = gears(), node = host("strand"), what = `${theme}, ${long} at ${u}`, tide = theme === "tide";
    root.dataset.officeTheme = theme;
    const spec = { long, from: 254, to: 148.5, u }, cut = () => node.querySelector(".chain").classList.contains("hurries");
    // In tide there is one run, whose middle is a line as long as all of it, and it goes on for a step under whoever it leads to: whole as far as
    // that, and never out on the other side of them.
    const current = () => { const [, x, end] = /^M(\S+) 0\.00H(\S+)$/.exec(node.querySelector(".goes .sw-core").getAttribute("d")).map(Number); return [x, end]; };
    const flows = (step, far) => [0, step].every((by) => whole(current()[0] + by, current()[1] + by, step, far)) && current()[1] + step <= far + G.wheel(G.TEETH.lead).root - G.RIM && current()[0] >= -232;
    const shown = (step, far) => (tide ? flows(step, far) : seen(node, step, far));
    G.belt(node, { ...spec, on: true, calm: true, water: water(true) });
    const step = tide ? node.belt.plan.step : 2 * strips(node)[1][1] - strips(node)[0][1] - strips(node)[1][1];
    assert.ok(step > 4.9 * u && !cut() && shown(step, long), what);
    // Losing its speed or finding it again takes it further: longer, and cut off until it is there.
    for (const [on, time] of [[false, 9000], [true, 18000]]) {
      at(time);
      runs.length = 0;
      G.belt(node, { ...spec, on, water: water(on) });
      const finds = runs.filter((r) => r.timing.duration < 1000 && r.timing.iterations !== Infinity && node.belt.runs.some((run) => run.querySelector("b") === r.node));
      assert.ok(finds.length && cut(), `${what}: ${on}`);
      for (const { node: b, frames } of finds) {
        const back = b.parentNode.className === "comes", [from, to] = tide ? current() : strips(node)[back ? 1 : 0];
        for (const { transform } of frames) { const x = Number(/X\((\S+)px/.exec(transform)[1]); assert.ok(whole(from + x, to + x, step, long), `${what}: whole on its way, ${x}`); }
      }
      // And where the water itself ends somewhere on the way it is cut off there, as long as that moves and no longer.
      const edge = () => node.querySelector(".sw-tide")?.classList.contains("cut") ?? false;
      assert.equal(edge(), tide, `${what}: ${on}, on its way`);
      for (const run of [...runs]) if (run.timing.iterations !== Infinity) run.finish();
      assert.ok(!cut() && !edge() && shown(step, long), `${what}: ${on}, and then it is not`);
    }
    // Another place of the wheel: it still ends there.
    G.belt(node, { ...spec, on: true, long: long + 41.7, water: water(true) });
    assert.ok(shown(step, long + 41.7), what);
  }
  const css = readFileSync(`${__dirname}/../office-look.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, ""), cuts = new Set();
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/\.(chain|stream|strand|waves|(?:sw|fn)-[\w-]+)\b/.test(selector) && /overflow(-x)?: (?!visible)|clip-path|mask/.test(body)) cuts.add(selector.trim());
  // Tide's are where its edge is on the way, the two halves it comes round a ring in, which are there only meanwhile, and the mouth in the supervisor's sea, in which nothing moves.
  assert.deepEqual([...cuts].sort(), [".chain.hurries", ".sw-half", ".sw-neck", ".sw-tide.cut"]);
});

test("a table that gets shorter and longer again before that is over keeps the edge it has now", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const { G, host, runs, root } = gears(), table = host("table"), scene = host("mscene"), edges = () => [...table.querySelectorAll(".rack b")[0].children];
    root.dataset.officeTheme = theme;
    const seat = (n) => G.bench(table, G.meeting(n), { on: true, scene });
    seat(3);
    const seen = [];
    for (const n of [2, 3, 1, 3]) {
      const before = edges().find((one) => !seen.includes(one) && one === table.bench.rim);
      seat(n);
      assert.ok(before && table.bench.rim !== before && edges().includes(table.bench.rim) && edges().includes(before), `${theme}: to ${n}, the one it had and the one it gets`);
      assert.equal(edges().length, 2, theme);
      seen.push(before);
    }
    for (const run of [...runs]) if (run.timing.duration < 1000) run.finish();
    assert.deepEqual(edges(), [table.bench.rim], `${theme}: and only that is left`);
  }
});

test("a meeting out of sight stands still as a whole, with what is written there as well", () => {
  const seen = [], page = createPage({}), { context, document } = page;
  context.IntersectionObserver = class { constructor(fn) { this.fn = fn; seen.push(this); } observe() {} unobserve() {} };
  document.timeline = { currentTime: 0 };
  document.createElementNS = (_, tag) => document.createElement(tag);
  Object.getPrototypeOf(document.body).animate = () => ({ pause() {}, cancel() {}, finished: { then() {} } });
  page.load("office-gears.js");
  const G = page.run("OfficeGears"), room = page.add("section", { class: "room" }), [table, scene] = ["table", "mscene"].map((name) => { const node = document.createElement("i"); node.className = name; room.append(node); return node; });
  G.bench(table, G.meeting(3), { on: true, scene });
  const look = (isIntersecting) => seen[0].fn([{ target: scene, isIntersecting }]);
  look(false);
  assert.ok(room.hasAttribute("data-unseen") && !table.hasAttribute("data-unseen"));
  look(true);
  assert.equal(room.hasAttribute("data-unseen"), false);
  look(false);
  G.clear(table);
  assert.equal(room.hasAttribute("data-unseen"), false, "and nothing of that is left when the table goes");
});

test("a message is a link of the chain: it lies where a link does, goes with it from end to end, and leaves the chain as it was", () => {
  const { G, host, runs, at } = gears(), spec = { long: 600, from: 254, to: 148.5, u: 1.6, on: true, calm: true }, { step, way } = G.chain(spec);
  for (const on of [true, false]) for (const back of [false, true]) {
    const node = host("strand");
    runs.length = 0;
    at(5000);
    G.belt(node, { ...spec, on });
    // As long as it is seen, and only for a message as much longer as that takes it, and cut off.
    const drawn = () => { const [, x, w] = /^M(\S+) 0h(\S+)$/.exec(node.querySelector(".goes path").getAttribute("d")).map(Number); return [x, x + w]; }, cut = () => node.querySelector(".chain").classList.contains("hurries"), short = drawn();
    assert.ok(seen(node, step) && !cut(), "as far as it is seen, and never past the wheel's middle");
    G.send(node, "dispatch", back);
    assert.ok(covers(node, way + step, step) && cut(), "and all the way under both of them");
    near(mod(drawn()[0] - short[0], step), 0, 0.02, "and the links are where they were");
    const [ride] = node.belt.rides, run = node.belt.runs[back ? 1 : 0], what = `${on ? "running" : "at rest"}, ${back ? "back" : "out"}`;
    assert.ok(run.children.includes(ride.node) && ride.node.className === "ride ride-dispatch", what);
    // The whole chain hurries on by whole links, both runs of it, so nothing jumps when that is over.
    const rush = runs.filter((r) => r.timing.duration === G.RUSH && r.node !== ride.node);
    assert.deepEqual(rush.map((r) => [node.belt.runs.indexOf(r.node), r.frames.at(-1).transform, r.from]), [[0, `translateX(${way.toFixed(2)}px)`, 5000], [1, `translateX(${(-way).toFixed(2)}px)`, 5000]], what);
    // It is on a link at the start, and goes on with the links' own walk.
    const own = runs.find((r) => r.node === ride.node), sign = back ? -1 : 1, a = node.belt.at(5000).a;
    near(mod(ride.x - sign * a, step), 0, 1e-6, `${what}: a link lies there`);
    near(Number(/X\((\S+)px/.exec(own.frames.at(-1).transform)[1]), sign * (node.belt.at(5000 + G.RUSH).a - a), 0.01, `${what}: and stays the same link`);
    const start = ride.x, end = start + sign * (way + node.belt.at(5000 + G.RUSH).a - a), [first, final] = back ? [end, start] : [start, end];
    assert.ok(first + step / 2 <= 254 && final - step / 2 >= 600 - 148.5, `${what}: from under one plate to under the other: ${first} ${final}`);
    // The next one waits for its turn; a wheel with another place takes along what is on its chain.
    G.send(node, "failed", back, 160);
    assert.equal([...node.belt.rides][1].t, 5000 + G.RUSH);
    G.belt(node, { ...spec, on, long: 660 });
    near(ride.x - start, 60, 1e-9, what);
    for (const one of [...node.belt.rides]) { if (one !== ride) one.over(); }
    assert.ok(cut());
    // The clock stops: what is on its way waits as well.
    at(5400); G.hold(true);
    assert.ok(runs.every((r) => !r.playing));
    G.hold(false);
    ride.over();
    assert.ok(!cut() && seen(node, step, 660) && run.children.length === 1, `${what}: and then it is as it was`);
    G.slack(node);
    assert.equal(runs.length, 0, `${what}: nothing is left`);
  }
});

test("with less motion wanted no message moves and the chain lies still", () => {
  const { G, host, runs, root } = gears(), node = host("strand"), on = { long: 600, from: 254, to: 148.5, u: 1.6, on: true, calm: true };
  G.belt(node, on);
  G.send(node, "ask", false);
  root.setAttribute("data-still", "");
  G.refresh();
  assert.deepEqual([runs.length, node.belt.rides.size, ...Array.from(node.belt.runs, (r) => r.children.length)], [0, 0, 1, 1]);
  G.send(node, "ask", false);
  assert.equal(node.belt.rides.size, 0);
  root.removeAttribute("data-still");
  G.refresh();
  assert.equal(runs.length, 2);
});

test("a table of another size is made anew where it is, goes on as it was, and its wheel is under it", () => {
  for (const theme of ["clockwork", "tide", "fan"]) {
    const { G, host, root } = gears(), table = host("table"), scene = host("mscene");
    root.dataset.officeTheme = theme;
    G.bench(table, G.meeting(3, 175, 1.3), { on: true, scene });
    const { bench } = table, { rim } = bench, small = G.meeting(3, 132.4, 3.5), swing = bench.at(5000).a;
    G.bench(table, small, { on: true, scene });
    assert.ok(table.bench === bench && bench.rim !== rim && bench.at(5000).a === swing, theme);
    assert.deepEqual([...table.querySelectorAll(".rack b")[0].children], [bench.rim], `${theme}: one edge, and nothing of the old one`);
    assert.equal(table.querySelector(".pinion").style.top, `${small.pin[1].toFixed(1)}px`, `${theme}: the wheel stands where it does for this table`);
    const [, pin] = bench.parts;
    assert.ok(Math.abs(pin.turn(0.05) - G.pinion(small, 0.05)) < 1e-9, `${theme}: and turns as this table takes it along`);
  }
});

// ---- tide: a lead, whoever is theirs, and the line that brings them their water, as chat-office.js puts them.
function shore({ leadTone = "run" } = {}) {
  const page = gears(), { G, runs, root, at } = page, document = page.page.document, proto = Object.getPrototypeOf(document.body);
  Object.defineProperty(proto, "isConnected", { configurable: true, get() { return root.contains(this); } });
  proto.contains = function (node) { for (; node; node = node.parentNode) if (node === this) return true; return false; };
  proto.cloneNode = function () {
    const copy = document.createElement(this.tagName);
    for (const [name, value] of Object.entries(this.attributes)) copy.setAttribute(name, value);
    copy.className = this.className;
    copy.append(...this.childNodes.map((one) => (one.cloneNode ? one.cloneNode(true) : document.createTextNode(one.text))));
    return copy;
  };
  root.dataset.officeTheme = "tide";
  const make = (cls, parent, ...kids) => { const node = document.createElement("div"); node.className = cls; node.append(...kids.map((kid) => { const one = document.createElement("i"); one.className = kid; return one; })); parent?.append(node); return node; };
  const pod = make("pod", document.body), grid = make("pod-grid", pod), strand = make("strand", document.body), dock = make("strand-foot", document.body), all = new Map(), lead = make("desk", grid);
  lead.dataset.tone = leadTone;
  const member = (key) => { if (!all.has(key)) { const node = make("desk worker", null, "finished-face", "label", "say"); node.dataset.key = key; node.setAttribute("id", key); node.setAttribute("title", key); all.set(key, node); } return all.get(key); };
  const button = make("pod-more", pod), number = document.createElement("span");
  button.append(number);
  button.hidden = true;
  // `who`: [key, tone] of each, at even steps round the ring; `more`: how many others there are.
  const draw = (who, { more = 0, calm = false } = {}) => {
    const tones = Object.fromEntries(who), keys = Object.keys(tones);
    for (const [key, node] of all) if (node.parentNode === grid && !(key in tones)) { G.part(node, pod); node.remove(); }
    for (const key of keys) { member(key).dataset.tone = tones[key]; grid.append(member(key)); }
    number.textContent = `+${more}`;
    button.hidden = !more;
    const small = keys.map((key, i) => ({ host: member(key), th: 0.5 * (i - (keys.length - 1) / 2), on: tones[key] === "run" })), tone = lead.dataset.tone, on = tone === "run" || small.some((one) => one.on);
    G.set(lead, { Z: G.TEETH.lead, on, turn: 0, small, more: more ? { host: button, th: 1.9, r: 190 } : null, calm });
    const wet = ["run", "ask"].includes(tone) || keys.some((key) => ["run", "ask"].includes(tones[key]));
    G.belt(strand, { long: 620, from: 254, to: 148.5, u: 1.6, on, calm, dock, aim: 0, water: { level: wet ? 2 : 0, still: tone !== "run", gear: lead.gear, small, at: Math.PI } });
  };
  // What `node` shows at time t: the numbers in its transform, between two frames of what plays on it, or those it stands at.
  const numbers = (text) => [...(text || "").matchAll(/-?\d+(?:\.\d+)?/g)].map(([v]) => Number(v));
  const seen = (node, t) => {
    const run = runs.findLast((one) => one.node === node && one.timing.iterations !== Infinity && one.frames[0].transform !== undefined);
    if (!run) return numbers(node.style.transform);
    const k = Math.min(1, Math.max(0, (t - run.from) / run.timing.duration)) * (run.frames.length - 1), i = Math.min(run.frames.length - 2, Math.floor(k)), [a, b] = [run.frames[i], run.frames[i + 1]].map((frame) => numbers(frame.transform));
    return a.map((v, n) => v + (b[n] - v) * (k - i));
  };
  // Lets time pass: whatever is over by then ends, in the order it does, and what starts then as well.
  const pass = (t) => { for (let next; (next = runs.filter((one) => one.timing.iterations !== Infinity && one.from + one.timing.duration <= t).sort((a, b) => a.from + a.timing.duration - b.from - b.timing.duration)[0]);) { at(Math.max(document.timeline.currentTime, next.from + next.timing.duration)); const before = runs.length; next.finish(); if (runs.includes(next)) runs.splice(runs.indexOf(next), 1); assert.ok(runs.length <= before + 8); } at(t); };
  const gone = () => pod.querySelectorAll(".gone"), left = () => ["gone", "core", "sw-flood", "sw-head", "sw-soaked", "ride"].filter((name) => document.body.querySelectorAll(`.${name}`).length);
  return { ...page, pod, grid, lead, strand, button, member, draw, seen, pass, gone, left };
}
const moved = (a, b) => Math.max(...a.map((v, i) => Math.abs(v - b[i])));
test("tide: whoever a lead calls in is let out of the water round them, and all of them moves as one", () => {
  const o = shore(), { G, runs, lead, member, draw, seen, pass, at } = o;
  draw([["a", "run"]], { calm: true });
  const a = member("a"), ring = lead.gear.b;
  assert.deepEqual([runs.filter((r) => r.timing.iterations !== Infinity).length, a.gear.grow(0).g, a.gear.el.hasAttribute("data-water")], [0, 1, true], "who was there to begin with just is, with their water");
  at(1000);
  draw([["a", "run"], ["b", "run"]]);
  const b = member("b"), { gear } = b, mine = () => runs.filter((r) => [b, gear.el, gear.spout, ...b.children.slice(0, 3)].includes(r.node) && r.timing.iterations !== Infinity);
  // Everything of them by the same clock, in as many frames: where they are, the drop, its neck, and the figure with what belongs to it.
  const parts = mine();
  assert.equal(parts.length, 6);
  assert.equal(new Set(parts.map((r) => [r.from, r.timing.duration, r.frames.length, r.timing.fill].join())).size, 1);
  for (const { frames } of runs.filter((r) => !r.node.classList.contains("pond"))) for (const frame of frames) assert.ok(Object.keys(frame).every((key) => key === "transform" || key === "easing" || (key === "opacity" || key === "offset") && "opacity" in frame));
  assert.ok(parts.every((r) => r.frames.every((frame) => !("opacity" in frame))), "nobody fades in");
  // The ring of the lead is the same one all along, and has its water.
  assert.ok(lead.gear.b === ring && lead.gear.el.hasAttribute("data-water") && gear.el.querySelector(".core"));
  const from = gear.born, size = (t) => seen(gear.el, t)[1], face = (t) => seen(b.children[0], t)[0];
  assert.ok(from >= 1000 && size(from) < 0.01 && face(from + 150) < 0.02, "first only a bulge");
  assert.ok(size(from + 400) > 0.9 && Math.max(...Array.from({ length: 50 }, (_, i) => size(from + 20 * i))) > 1.02, "then a drop, pulled out a little too far");
  for (let t = from; t < from + 1100; t += 20) { assert.ok(face(t) <= size(t) + 0.3, `${t - from}: the figure is inside the drop`); assert.ok(moved(seen(b, t), seen(b, t + 20)) < 9 && moved(seen(a, t), seen(a, t + 20)) < 9, `${t - from}: nobody jumps`); }
  // Who was there has made room along the ring meanwhile, never off it.
  for (let t = 1000; t < 1700; t += 20) { const [dx, dy] = seen(a, t), far = G.apart(G.TEETH.lead); near(Math.hypot(far * Math.cos(a.gear.th) + dx, far * Math.sin(a.gear.th) + dy), far, 0.3, "on the ring"); }
  // Asked again while it goes on, and after it, nothing is played again.
  at(1500);
  const playing = [...runs];
  draw([["a", "run"], ["b", "run"]]);
  assert.deepEqual(runs, playing, "a poll changes nothing");
  pass(5000);
  assert.deepEqual([b.style.transform, gear.el.style.transform, b.children[0].style.transform, o.left()], ["", "", "", []], "and at the end nothing is left of it");
  const still = [...runs];
  draw([["a", "run"], ["b", "run"]]);
  assert.deepEqual(runs, still);
  assert.ok(runs.every((r) => r.timing.iterations === Infinity), "but what goes round for ever");
});

test("tide: whoever goes is taken back by the water, as an image that nobody can reach, and nothing of it stays", () => {
  for (const tone of ["run", "done"]) {
    const o = shore(), { lead, member, draw, seen, pass, at } = o;
    draw([["a", "run"], ["b", tone]], { calm: true });
    const b = member("b"), { gear } = b;
    at(1000);
    draw([["a", "run"]]);
    const [ghost] = o.gone();
    assert.ok(o.gone().length === 1 && !b.parentNode && !b.gear && ghost.gear === gear, `${tone}: with the ring that was theirs`);
    assert.deepEqual([ghost.inert, ghost.getAttribute("aria-hidden"), ...["data-key", "id", "title", "aria-label"].map((name) => ghost.hasAttribute(name))], [true, "true", false, false, false, false]);
    assert.deepEqual(b.children.map((one) => one.style.transform || ""), ["", "", ""], "who they are goes on elsewhere as they were");
    // Who sits on dry ground is reached by the water first.
    assert.equal(seen(gear.el, 1100)[1] === 1, tone === "done", tone);
    let last = seen(ghost, 1000);
    for (let t = 1020; t < 1760; t += 20) { const next = seen(ghost, t); assert.ok(moved(last, next) < 12, `${tone}: ${t}`); last = next; }
    assert.ok(seen(gear.el, 1000 + (tone === "done" ? 300 : 0) + 440)[1] < 0.35, `${tone}: drawn in`);
    pass(4000);
    assert.deepEqual([o.gone().length, lead.gear.gone.size, o.left(), lead.gear.el.querySelectorAll(".spout").length], [0, 0, [], 1], `${tone}: and then there is nothing left`);
  }
});

test("tide: called back or sent away on the way, they go on from where they are and as fast, and the water never breaks off", () => {
  // [when they are sent away, when they are called back], ms after they are called in; and the speed as the numbers that draw them have it.
  for (const [away, back] of [[260, 420], [700, 860], [3000, 3180]]) {
    const o = shore(), { lead, member, draw, seen, pass, at } = o, what = `${away}, ${back}`;
    draw([["a", "run"]], { calm: true });
    at(1000);
    draw([["a", "run"], ["b", "run"]]);
    const b = member("b"), { gear } = b, neck = gear.spout, speed = (t, one) => (gear.grow(t + 0.5)[one] - gear.grow(t - 0.5)[one]);
    const check = (t, change, now) => {
      pass(t);
      const before = [b.gear ? b : o.gone()[0], gear.el, neck].map((node) => seen(node, t)), v = speed(t - 1, "g");
      change();
      const after = [now(), gear.el, neck].map((node) => seen(node, t));
      before.forEach((one, i) => assert.ok(moved(one, after[i]) < 0.35, `${what}: at ${t}, part ${i}: ${one} ${after[i]}`));
      assert.ok(Math.abs(speed(t + 1, "g") - v) < 7e-4, `${what}: at ${t} ${speed(t + 1, "g")} after ${v}`);
      assert.ok(gear.spout === neck && neck.parentNode === lead.gear.el && lead.gear.el.hasAttribute("data-water"), `${what}: the same neck, and water in it`);
    };
    check(1000 + away, () => draw([["a", "run"]]), () => o.gone()[0]);
    check(1000 + back, () => draw([["a", "run"], ["b", "run"]]), () => b);
    assert.ok(b.gear === gear && !o.gone().length, `${what}: it is them again, and no second one`);
    pass(1000 + back + 3000);
    assert.deepEqual([gear.grow(6000).g, b.style.transform, o.left(), gear.el.hasAttribute("data-water")], [1, "", [], true], what);
  }
});

test("tide: the water comes from the supervisor by way of the lead and leaves the same way, and turns round wherever it is", () => {
  const o = shore({ leadTone: "done" }), { lead, member, strand, draw, pass, at } = o;
  draw([["a", "done"]], { calm: true });
  const a = member("a"), has = (node) => node.gear.el.hasAttribute("data-water");
  assert.deepEqual([has(lead), has(a), strand.belt.sea.to], [false, false, 0]);
  at(1000);
  draw([["a", "run"]]);
  const { sea } = strand.belt, mine = a.gear.sea, when = (one, p) => { for (let t = 1000; t < 9000; t += 10) if (one.at(t) >= p) return t; return Infinity; };
  assert.ok(when(sea, 1) < when(sea, 1.9) && when(mine, 0.02) > when(sea, 1), "down the channel, round the lead, and only then on to their member");
  pass(1400);
  // They are through already: what has come so far goes back from there.
  const far = sea.at(1400);
  assert.ok(far > 0 && far < 2);
  draw([["a", "done"]]);
  near(strand.belt.sea.at(1400), far, 1e-6, "from where it is");
  pass(5000);
  assert.deepEqual([has(lead), has(a), strand.belt.sea.at(5000), o.left()], [false, false, 0, []]);
  draw([["a", "run"]]);
  pass(9000);
  assert.deepEqual([has(lead), lead.gear.el.hasAttribute("data-lull"), has(a), a.gear.el.hasAttribute("data-lull")], [true, true, true, false], "still round the lead, who only waits, and up round who is at work");
  draw([["a", "ask"]]);
  pass(10000);
  assert.deepEqual([has(a), a.gear.el.hasAttribute("data-lull"), a.gear.el.hasAttribute("data-settles")], [true, true, false], "a question calms it, and it stays");
  draw([["a", "done"]]);
  // The member's goes first; the lead's stays until what they report has got to them.
  const mineGone = a.gear.sea.ends, leads = (() => { for (let t = 10000; t < 20000; t += 10) if (strand.belt.sea.at(t) < 2) return t; return Infinity; })();
  assert.ok(mineGone > 10000 && leads > mineGone + 800, `${mineGone} ${leads}`);
  pass(16000);
  assert.deepEqual([has(a), has(lead), o.left()], [false, false, []]);
});

test("tide: the number of the others comes out of the ring and goes back into it, and says to the last how many they were", () => {
  const o = shore(), { lead, button, draw, pass, at, gone } = o;
  draw([["a", "run"]], { calm: true });
  at(1000);
  draw([["a", "run"]], { more: 3 });
  assert.ok(lead.gear.more && o.runs.some((r) => r.node === button && /scale\(0\.0/.test(r.frames[0].transform)));
  pass(4000);
  assert.equal(button.style.transform, "translate(-50%, -50%)");
  draw([["a", "run"]]);
  const [ghost] = gone();
  assert.deepEqual([gone().length, ghost.textContent, ghost.hidden, ghost.inert, lead.gear.more], [1, "+3", false, true, null]);
  pass(6000);
  assert.deepEqual([gone().length, o.left(), lead.gear.el.querySelectorAll(".spout").length], [0, [], 1]);
});

test("tide: what is said floats by, and what it is can be told by its shape", () => {
  const o = shore(), { G, strand, lead, member, draw, pass, at } = o;
  draw([["a", "run"]], { calm: true });
  at(1000);
  const shape = (node) => ["glass", "shell", "buoy", "wood"].filter((one) => node.querySelectorAll(`.${one}`).length).join();
  const SHAPES = { dispatch: "glass", forward: "glass", return: "shell", ask: "buoy", failed: "wood" };
  for (const [i, kind] of Object.keys(SHAPES).entries()) {
    const t = 1000 + i * 4000, back = i > 1, [ring] = [lead.gear.el];
    at(t);
    G.send(strand, kind, back);
    G.pass(member("a"), kind, back);
    const [onLine] = strand.belt.mouth.querySelectorAll(".ride"), onRing = ring.children.find((n) => n.classList.contains("ride"));
    assert.deepEqual([shape(onLine), shape(onRing)], [SHAPES[kind], SHAPES[kind]], kind);
    // Out of the water where it sets off, and under again where it arrives; the other way round when it comes back.
    const { frames } = o.runs.find((r) => r.node === onLine), x = (frame) => Number(/X\((\S+)px/.exec(frame.transform)[1]), much = (frame) => Number(/scale\((\S+)\)/.exec(frame.transform)[1]);
    assert.ok(Math.sign(x(frames.at(-1)) - x(frames[0])) === (back ? -1 : 1) && much(frames[0]) === 0 && much(frames.at(-1)) === 0 && frames.some((frame) => much(frame) === 1), kind);
    pass(t + 3500);
    assert.deepEqual([o.left(), strand.belt.rides.size, lead.gear.passes.size], [[], 0, 0], `${kind}: and is gone`);
  }
});

test("tide: with less motion wanted everyone is there or gone at once, and the water with them", () => {
  const o = shore(), { G, runs, root, lead, member, button, draw, pass, at, gone, left, strand } = o;
  root.setAttribute("data-still", "");
  draw([["a", "run"]]);
  at(1000);
  draw([["a", "run"], ["b", "ask"]], { more: 2 });
  G.send(strand, "dispatch", false);
  G.pass(member("b"), "ask", true);
  const flags = (node) => ["data-water", "data-lull", "data-settles"].map((name) => node.gear.el.hasAttribute(name));
  assert.deepEqual([runs.length, left(), member("b").style.transform, Object.values(member("b").gear.grow(1000)), button.style.transform].map(String), ["0", "", "", "1,1", "translate(-50%, -50%)"]);
  assert.deepEqual([flags(lead), flags(member("a")), flags(member("b"))], [[true, false, false], [true, false, false], [true, true, false]]);
  draw([["a", "done"]]);
  assert.deepEqual([runs.length, gone().length, left(), flags(member("a"))], [0, 0, [], [false, false, false]]);
  // Asked for while things are on their way: they are there.
  root.removeAttribute("data-still");
  G.refresh();
  draw([["a", "run"], ["b", "run"], ["c", "run"]], { more: 2 });
  at(1200);
  draw([["a", "run"], ["c", "run"]]);
  assert.ok(gone().length === 2 && runs.length > 10);
  root.setAttribute("data-still", "");
  G.refresh();
  assert.deepEqual([runs.length, gone().length, left(), flags(member("c")), member("c").style.transform], [0, 0, [], [true, false, false], ""]);
  // The same while the water calms, and while it goes and the ground is still wet.
  for (const [tone, by, has] of [["ask", 100, [true, true, false]], ["done", 300, [false, false, false]], ["done", 1300, [false, false, false]]]) {
    root.setAttribute("data-still", "");
    draw([["a", "run"]]);
    root.removeAttribute("data-still");
    G.refresh();
    at(5000);
    draw([["a", tone]]);
    pass(5000 + by);
    assert.ok(runs.some((r) => r.timing.iterations !== Infinity), `${tone}, ${by}`);
    root.setAttribute("data-still", "");
    G.refresh();
    assert.deepEqual([runs.length, left(), flags(member("a"))], [0, [], has], `${tone}, ${by}`);
  }
});

test("tide: another theme, and whoever is out of sight", () => {
  const o = shore(), { G, runs, root, pod, lead, member, draw, at, gone, left } = o;
  draw([["a", "run"], ["b", "run"]], { calm: true, more: 2 });
  at(1000);
  draw([["a", "run"], ["c", "run"]]);
  assert.ok(gone().length === 2 && left().length);
  // In the middle of all that: clockwork has none of it, and nobody is left halfway.
  root.dataset.officeTheme = "clockwork";
  G.recut();
  assert.deepEqual([gone().length, left(), pod.querySelectorAll(".spout").length, pod.querySelectorAll("[data-water], [data-lull]").length], [0, [], 0, 0]);
  for (const key of ["a", "c"]) assert.deepEqual([member(key).gear.at(5000).mesh, member(key).gear.at(5000).out], [true, 0], key);
  // There whoever goes is just gone, as before, and nobody comes out of anything.
  at(2000);
  draw([["a", "run"]]);
  assert.equal(gone().length, 0);
  root.dataset.officeTheme = "tide";
  G.recut();
  assert.deepEqual([pod.querySelectorAll(".spout").length, lead.gear.el.hasAttribute("data-water"), member("a").gear.el.hasAttribute("data-water"), left()], [1, true, true, []]);
  G.prune();
  assert.deepEqual([pod.querySelectorAll(".gear, .spout").length, runs.filter((r) => pod.contains(r.node)).length], [0, 0], "taken off the canvas they leave nothing");
});

test("a meeting shows as many as it is counted for in the limit of the office", () => {
  const { G } = gears(), rust = readFileSync(`${__dirname}/../../src/stage/group.rs`, "utf8");
  assert.equal(Number(/const MEETING_FIGURES: usize = (\d+);/.exec(rust)[1]), G.CROWD_SEATS);
  assert.equal(Number(/u\.item\.seats\?\.length \|\| 0, 1\), (\d+)\)/.exec(readFileSync(`${__dirname}/../mock.js`, "utf8"))[1]), G.CROWD_SEATS);
});

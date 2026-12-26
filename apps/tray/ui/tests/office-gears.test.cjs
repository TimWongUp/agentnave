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
    const run = { node: this, frames, timing, playing: true, set startTime(v) { this.from = v; this.playing = true; }, set currentTime(v) { this.held = v; }, pause() { this.playing = false; }, cancel() { runs.splice(runs.indexOf(run), 1); } };
    runs.push(run);
    return run;
  };
  page.load("office-gears.js");
  const G = page.run("OfficeGears"), host = (name) => page.add("div", { class: name });
  return { page, G, runs, host, root: document.documentElement, at: (ms) => { document.timeline.currentTime = ms; } };
}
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
  for (const z of [G.TEETH.member, G.TEETH.lead, G.TEETH.table]) {
    const { pitch, tip, root, step } = G.wheel(z);
    near(pitch * step, Math.PI * G.M, 1e-9, `${z}: the way from one tooth to the next`);
    near(tip - root, G.wheel(12).tip - G.wheel(12).root, 1e-9, `${z}: the height of a tooth`);
    near(pitch / G.wheel(12).pitch, z / 12, 1e-9, `${z}: teeth are to teeth as radius to radius`);
    // A tooth is wide enough to be seen as one all the way up, and gets narrower.
    let last = Infinity;
    for (let r = root; r <= tip; r += 1) { const wide = 2 * r * G.tooth(z, r); assert.ok(wide > 3.5 && wide <= last + 1.2, `${z}: ${wide} at ${r}`); last = wide; }
  }
  // Up to the bottom of the other's gap, but not into it.
  for (const Z of [38, 33, 40]) {
    near(G.apart(Z), G.wheel(Z).pitch + G.wheel(12).pitch, 1e-9, "apart");
    const air = G.apart(Z) - G.wheel(Z).tip - G.wheel(12).root;
    assert.ok(air > 0 && air < 2.5, `${air}`);
  }
  assert.ok(G.wheel(38).root >= 144 && G.wheel(12).root > G.FACE / 2, "the teeth stand outside whoever is in the wheel");
});

test("one to seven small wheels are in the mesh of the large one at any time: no tooth in another, and hardly any play", () => {
  const { G } = gears();
  for (const [n, more] of [[1], [2], [3], [4], [5], [6], [7], [7, true]]) {
    const { Z, cells } = G.team(n, more), D = G.apart(Z);
    for (const turn of [0, 1.3, -2.2]) for (const t of [0, 137, 4321, 29999, 60000, 7654321]) for (const cell of cells) {
      const th = turn + cell, s = G.mesh(12, Z, th, t), b = G.drive(t), x = D * Math.cos(th), y = D * Math.sin(th);
      const deep = depth(G, Z, b, 12, x, y, s);
      assert.ok(deep <= 0.02, `${n} at ${t}: ${deep} into each other`);
      // Turned by a little more than the play either way, they would touch.
      for (const off of [-1, 1]) assert.ok(depth(G, Z, b, 12, x, y, s + (off * 1.4) / G.wheel(12).pitch) > 0, `${n} at ${t}: they are in touch`);
    }
  }
  // The other way round, and as much faster as there are fewer teeth.
  const rate = (at) => (at(1000) - at(0)) / 1000;
  near(rate((t) => G.mesh(12, 38, 0.4, t)) / rate(G.drive), -38 / 12, 1e-9, "the ratio");
  near(G.drive(G.TURN), TAU, 1e-9, "one turn");
  assert.ok(G.TURN >= 60000);
});

test("neighbours never touch, in the mesh or back from it, and everyone stays within the parts others keep clear of", () => {
  const { G } = gears(), { tip } = G.wheel(12);
  const spots = (Z, a) => [0, G.OUT].map((out) => [(G.apart(Z) + out) * Math.cos(a), (G.apart(Z) + out) * Math.sin(a)]);
  for (const [n, more] of [[0], [1], [2], [3], [4], [5], [6], [7], [7, true]]) {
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
  assert.ok(G.apart(38) + G.OUT - tip > G.wheel(38).tip, "back from the mesh the teeth are apart");
  // A meeting: the same all the way round, with the way to the supervisor between two seats.
  for (let n = 0; n <= 14; n++) {
    const { Z, cells, parts, edge, table } = G.meeting(n), reach = parts[0][4];
    assert.ok(Z >= G.TEETH.table && Number.isInteger(Z) && table < G.wheel(Z).root && edge === G.wheel(Z).tip);
    for (const a of cells) {
      assert.ok(G.apart(Z) + G.OUT + tip <= reach + 1e-9);
      assert.ok(n < 2 || G.apart(Z) * Math.abs(Math.sin(a)) - tip > 3 || Math.cos(a) < 0, `${n}: the line comes in between them`);
      const t = 12345, s = G.mesh(12, Z, a, t), D = G.apart(Z);
      assert.ok(depth(G, Z, G.drive(t), 12, D * Math.cos(a), D * Math.sin(a), s) <= 0.02, `${n}: in the mesh`);
    }
    if (n > 1) assert.ok(2 * G.apart(Z) * Math.sin(Math.PI / n) - 2 * tip >= 11.9, `${n}: air between two seats`);
  }
});

// ---- in motion
const spec = (G, hosts, n, on, { bad = [], more = false, busy = false } = {}) => ({ Z: 38, on: busy || on.length > 0, small: G.team(n, more).cells.map((th, i) => ({ host: hosts[i], th, on: on.includes(i), gone: bad.includes(i) ? 2 : 0 })) });
// Everything at time t: no tooth in another, neighbours apart. Says who is in the mesh.
function check(G, lead, hosts, t, what) {
  const b = lead.gear.at(t).a, all = hosts.filter((h) => h.gear).map((h) => ({ ...h.gear.at(t) })).map((one) => ({ ...one, x: (G.apart(38) + one.out) * Math.cos(one.th), y: (G.apart(38) + one.out) * Math.sin(one.th) }));
  all.forEach((one, i) => {
    const deep = depth(G, 38, b, 12, one.x, one.y, one.a);
    assert.ok(deep <= 0.05, `${what}, ${t}: ${i} is ${deep} in the other's teeth`);
    if (i) assert.ok(Math.hypot(one.x - all[i - 1].x, one.y - all[i - 1].y) - 2 * G.wheel(12).tip > 1, `${what}, ${t}: ${i - 1} and ${i} touch`);
  });
  return all.map(({ mesh }) => Boolean(mesh));
}

test("coming and going, starting and stopping, no tooth ever jumps or stands in another", () => {
  const { G, host, at } = gears(), lead = host("lead"), hosts = Array.from({ length: 7 }, (_, i) => host(`m${i}`));
  let t = 1000, last = null;
  at(t);
  G.set(lead, { ...spec(G, hosts, 1, [0]), calm: true });
  // One comes after another until there are seven; some are through, ask or fail, go on, and in the end nobody is at work.
  const steps = [[1, [0]], [2, [0, 1]], [3, [0, 1, 2]], [4, [0, 1, 2, 3]], [5, [1, 2, 3, 4]], [6, [1, 3, 4, 5], [2]], [7, [1, 3, 4, 5, 6], [2]], [7, [0, 1, 3, 5], [2]], [7, [5], [2]], [7, [], [2]], [7, [2, 6]], [7, []], [7, [0, 1, 2, 3, 4, 5, 6]], [5, [0, 4]]];
  // Slowly, so each has settled, and then so fast that every change comes in the middle of the one before.
  for (const wait of [1500, 400, 130]) for (const [n, on, bad] of steps) {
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
        const rolls = was?.mesh && one.mesh ? (one.th - was.th) * (1 + 38 / 12) : 0;
        if (was) assert.ok(Math.abs(mod(one.a - was.a - rolls, G.wheel(one.gear.z).step)) * G.wheel(one.gear.z).pitch < (was.mesh && one.mesh ? 1.2 : 4), `${what}, ${t}: a wheel jumps`);
        if (was?.th !== undefined) assert.ok(Math.hypot(one.out - was.out, 200 * (one.th - was.th)) < 6, `${what}, ${t}: somebody jumps`);
      }
      last = now;
    }
    if (wait === 1500) {
      assert.deepEqual(check(G, lead, hosts.slice(0, n), t, what), Array.from({ length: n }, (_, i) => on.includes(i)), `${what}: whoever is at work is in the mesh`);
      const still = (h) => h.gear.at(t).a === h.gear.at(t + 500).a;
      assert.deepEqual([lead, ...hosts.slice(0, n)].map(still), [!on.length, ...Array.from({ length: n }, (_, i) => !on.includes(i))], `${what}: and nobody else turns`);
      for (const [i, h] of hosts.slice(0, n).entries()) assert.equal(h.gear.at(t).out, on.includes(i) ? 0 : G.OUT);
    }
  }
});

test("a wheel is turned by one even loop each, moves are played frame by frame before it, and asking again plays nothing", () => {
  const { G, host, runs, at } = gears(), lead = host("lead"), hosts = [host("a"), host("b")];
  at(5000);
  G.set(lead, { ...spec(G, hosts, 2, [0, 1]), calm: true });
  const loops = () => runs.filter((r) => r.timing.iterations === Infinity);
  assert.deepEqual(runs.map((r) => [r.node === lead.gear.b, r.timing.iterations, Math.round(r.timing.duration)]), [[true, Infinity, 60000], [false, Infinity, Math.round((60000 * 12) / 38)], [false, Infinity, Math.round((60000 * 12) / 38)]], "there at once");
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
    const th = h.gear.th, D = G.apart(38);
    assert.ok(depth(G, 38, angle(lead.gear.b), 12, D * Math.cos(th), D * Math.sin(th), angle(h.gear.b)) <= 0.05, `${what}: ${i}`);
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

test("a failure costs a member two teeth, never a wheel that turns others, and the state is its colour", () => {
  const { G, host } = gears(), lead = host("lead"), hosts = [host("a"), host("b")], teeth = (h) => h.gear.path.getAttribute("d").split("Z")[0].split("L").length;
  G.set(lead, { ...spec(G, hosts, 2, [0], { bad: [1] }), gone: 3, calm: true });
  assert.equal(teeth(hosts[0]) - teeth(hosts[1]), 2 * ((teeth(hosts[0]) - 1) / 12), "two of twelve");
  const whole = teeth(lead);
  G.set(lead, { ...spec(G, hosts, 2, [], { bad: [1] }), gone: 3, calm: true });
  assert.ok(teeth(lead) < whole);
  assert.match(readFileSync(`${__dirname}/../office-look.css`, "utf8"), /\.gear path \{ --edge: var\(--state, var\(--office-rest\)\);/);
});

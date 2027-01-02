"use strict";
// The office's three looks. They are one office: who stands where, how large, and what is written is the same in all, and only
// what the rims, the lines, the supervisor's dial and the sign of whoever is at work are made of differs. Clockwork has gears
// and chains (office-gears.js) and the movement they belong to, which tells the time; tide has an island, and the moon that takes the sea
// round it; fan has thin circles and straight lines, and the members of a team are the leaves of a fan.
// What is here is the dial, what people sit at, and the signs beside text; their colours are in office-look.css.
globalThis.OfficeLook = (() => {
  const root = document.documentElement, listen = globalThis.window?.addEventListener?.bind(window) || (() => {});
  const svg = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...kids);
    return node;
  };
  const point = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
  const ring = (r, cls) => svg("circle", { r, class: cls });
  // n strokes across a circle, from one radius to another, the first at twelve; `skip` leaves out every so many.
  const strokes = (n, from, to, skip) => Array.from({ length: n }, (_, i) => (skip && i % skip === 0 ? "" : `M${point(from, (i / n) * 2 * Math.PI - Math.PI / 2)}L${point(to, (i / n) * 2 * Math.PI - Math.PI / 2)}`)).join("");

  // ---- the moon. How far it is on its way from one new moon (0) to the next (1), 1/2 being full: how far its longitude is ahead of
  // the sun's, by the mean motion of both and the six largest terms of what the moon strays from that (Meeus, Astronomical
  // Algorithms, 48.4). That is right to about a degree, or two hours; the moon is drawn anew for every twelve.
  const wave = (deg) => Math.sin((deg * Math.PI) / 180);
  function moon(time) {
    const T = (time / 864e5 + 2440587.5 - 2451545) / 36525;
    const D = 297.8501921 + 445267.1114034 * T, sun = 357.5291092 + 35999.0502909 * T, own = 134.9633964 + 477198.8675055 * T;
    const ahead = D + 6.289 * wave(own) - 2.1 * wave(sun) + 1.274 * wave(2 * D - own) + 0.658 * wave(2 * D) + 0.214 * wave(2 * own) + 0.11 * wave(D);
    return (((ahead / 360) % 1) + 1) % 1;
  }
  const MOONS = 30, tonight = (time) => Math.round(moon(time) * MOONS) % MOONS;
  // The lit part of a moon of radius r, as it is seen from the north: the half towards the sun, and to that what lies between
  // its straight edge and the edge of the light is added, or taken off again.
  function lit(p, r) {
    const c = Math.cos(2 * Math.PI * p), waxing = p < 0.5;
    return `M0 ${-r}A${r} ${r} 0 0 ${waxing ? 1 : 0} 0 ${r}A${(Math.abs(c) * r).toFixed(3)} ${r} 0 0 ${c > 0 === waxing ? 0 : 1} 0 ${-r}Z`;
  }
  // ---- what people sit at. A desk is drawn in a box of 399 by 200, in the view the rest of the office is painted in: TOP is the plane
  // seen from above, `lip` where its front ends, `foot` and `far` where the legs stand. The supervisor's (`boss`) is a little thicker and
  // has a few things on it. `d`s that look alike are one path: there is a desk for everyone.
  const line = (cls, ...d) => svg("path", { class: cls, d: d.join("") });
  const both = (side) => side((x) => x) + side((x) => 398 - x); // a desk is the same on either side
  const oval = (x, y, rx, ry = rx) => `M${x - rx} ${y}A${rx} ${ry} 0 1 0 ${x + rx} ${y}A${rx} ${ry} 0 1 0 ${x - rx} ${y}Z`;
  const TOP = "M39.5 71H358.5L386 96H12Z", front = (lip) => `M12 96H386V${lip - 2}Q386 ${lip} 384 ${lip}H14Q12 ${lip} 12 ${lip - 2}Z`;
  // Small waves from one place to another, no two of them alike; `at(x, up)` is where that is.
  const surf = (n, high, at) => `M${at(0, 0)}${Array.from({ length: n }, (_, i) => `Q${at((i + 0.5) / n, high * (1 + 0.45 * Math.sin(i * 2.4)))} ${at((i + 1) / n, 0)}`).join("")}`;
  const row = (from, to, y) => (x, up) => `${(from + (to - from) * x).toFixed(1)} ${(y - up).toFixed(1)}`;
  // A meeting's table hangs from the middle of a circle (office-gears.js): the plane goes from R to `lip`, the front from there to `out`,
  // and both `end` to either side of straight down. Nothing drawn leaves those, and what there is to see is on the plane: the front has names on it.
  const on = (r, a) => `${(r * Math.sin(a)).toFixed(1)} ${(r * Math.cos(a)).toFixed(1)}`;
  const arc = (r, end) => `M${on(r, -end)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 0 ${on(r, end)}`;
  const back = (r, end) => `L${on(r, end)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 1 ${on(r, -end)}Z`;

  // ---- the supervisor's movement: an epicyclic train around whoever sits in the middle of it. The barrel's wall carries a ring
  // of teeth that stands still; a sun wheel under the glass drives three planets round inside that, once a minute, so where the first of them
  // is, is the second. That one is a flying tourbillon, the next a centre wheel, the third an open barrel. All are of one module, so they
  // mesh at every moment: RING = SUN + 2 * PLANET, a planet turns RING / PLANET times as it goes round once, and the sun 1 + RING / SUN times.
  // In px of the supervisor's ring (232 of them from its middle), degrees clockwise from twelve.
  const RING = 180, PLANET = 30, SUN = 120, MOD = 254.5 / (RING / 2), ORBIT = (MOD * (RING - PLANET)) / 2, SPAN = 232, PITCH = 36, ZOOM = (MOD * PLANET) / 2 / PITCH; // a planet is drawn with a pitch circle of 36
  const rad = (deg) => (deg * Math.PI) / 180, polar = (r, deg) => `${(r * Math.sin(rad(deg))).toFixed(2)} ${(-r * Math.cos(rad(deg))).toFixed(2)}`;
  const shape = (cls, d, more) => svg("path", { class: cls, d, ...more }), round = (r, way = 1) => `M${r} 0A${r} ${r} 0 1 ${way} ${-r} 0A${r} ${r} 0 1 ${way} ${r} 0Z`;
  const circle = (cls, r, more) => svg("circle", { class: cls, r, ...more }), spin = (deg, ...kids) => svg("g", { transform: `rotate(${deg})` }, ...kids), move = (x, y, ...kids) => svg("g", { transform: `translate(${x} ${y})` }, ...kids);
  const many = (n, make) => Array.from({ length: n }, (_, i) => make((i * 360) / n, i));
  // The outline of a wheel with involute teeth, one of them at twelve. `play`: air between two flanks, taken off this one.
  function toothed(z, up, down, play = 0.5, mod = MOD) {
    const r = (mod * z) / 2, base = r * Math.cos(rad(20)), inv = (at) => { const a = Math.acos(Math.min(1, base / at)); return Math.tan(a) - a; };
    const half = (at) => ((Math.PI / 2 / z + inv(r) - inv(Math.max(base, at)) - play / 2 / r) * 180) / Math.PI, low = r - down * mod, high = r + up * mod, steps = [low, r - down * mod * 0.35, r, r + up * mod * 0.6, high];
    return `M${many(z, (a) => [...steps.map((at) => polar(at, a - half(at))), ...steps.toReversed().map((at) => polar(at, a + half(at)))].join("L")).join("L")}Z`;
  }
  // `n` holes that leave as many arms, each `web` wide, between two radii.
  const crossed = (n, low, high, web) => many(n, (a) => { const from = (r) => a + ((web / 2 / r) * 180) / Math.PI, to = (r) => a + 360 / n - ((web / 2 / r) * 180) / Math.PI; return `M${polar(low, from(low))}L${polar(high, from(high))}A${high} ${high} 0 0 1 ${polar(high, to(high))}L${polar(low, to(low))}A${low} ${low} 0 0 0 ${polar(low, from(low))}Z`; }).join("");
  const sector = (low, high, half) => `M${polar(low, -half)}L${polar(high, -half)}A${high} ${high} 0 0 1 ${polar(high, half)}L${polar(low, half)}A${low} ${low} 0 0 0 ${polar(low, -half)}Z`;
  const coil = (from, to, turns) => { const n = Math.round(turns * 24); return `M${Array.from({ length: n + 1 }, (_, i) => polar(from + ((to - from) * i) / n, (i * 360) / 24)).join("L")}`; };
  const bolt = (x, y, r, slot) => move(x, y, circle("mv-sunk", r + 0.9), circle("mv-bolt", r), shape("mv-slot", `M${-r * 0.8} 0H${r * 0.8}`, { transform: `rotate(${slot})`, "stroke-width": r * 0.34 }));
  const ruby = (x, y, r) => move(x, y, circle("mv-sunk", r * 1.75), circle("mv-chaton", r * 1.55), circle("mv-ruby", r), svg("ellipse", { class: "mv-ruby-hi", cx: -r * 0.3, cy: -r * 0.38, rx: r * 0.42, ry: r * 0.28 }), circle("mv-oil", r * 0.26));
  // The glass the supervisor sits on. It is as round as the movement leaves room for, and goes out as a bridge would where there is something
  // to read: above to the model's name, below to what they are at. `half`: degrees to either side; `high`: how far out.
  const STAGE = 193, CAP = 226, DEEP = 244;
  const lobe = (mid, half, high) => {
    const step = high - STAGE, foot = Math.min(12, step * 0.36), head = Math.min(9, step * 0.28), flare = Math.min(6, step * 0.2), at = (r, deg, way) => polar(r, mid + way * deg), round = 2.6 * (head / 9);
    return [`${at(STAGE, half + flare, -1)}Q${at(STAGE + 1, half + 0.6, -1)} ${at(STAGE + foot, half, -1)}L${at(high - head, half, -1)}Q${at(high, half, -1)} ${at(high, half - round, -1)}A${high} ${high} 0 0 1 ${at(high, half - round, 1)}Q${at(high, half, 1)} ${at(high - head, half, 1)}L${at(STAGE + foot, half, 1)}Q${at(STAGE + 1, half + 0.6, 1)} ${at(STAGE, half + flare, 1)}`, half + flare];
  };
  const pane = ({ top = 0, low = 0, deep = CAP }) => {
    const lobes = [...(top ? [lobe(0, top, CAP)] : []), ...(low ? [lobe(180, low, deep)] : [])];
    if (!lobes.length) return round(STAGE);
    const rest = lobes.length === 1 ? 1 : 0; // the way round to the next of them
    return `M${lobes.map(([d]) => d).join(`A${STAGE} ${STAGE} 0 ${rest} 1 `)}A${STAGE} ${STAGE} 0 ${rest} 1 ${lobes[0][0].split("Q")[0]}Z`;
  };
  const radial = (id, r, stops, more) => svg("radialGradient", { id, gradientUnits: "userSpaceOnUse", cx: 0, cy: 0, r, ...more }, ...stops.map(([offset, cls, opacity]) => svg("stop", { offset, class: cls, ...(opacity !== undefined && { "stop-opacity": opacity }) })));
  const falls = (id, r, stops) => svg("linearGradient", { id, gradientUnits: "userSpaceOnUse", x1: -r * 0.5, y1: -r * 0.866, x2: r * 0.5, y2: r * 0.866 }, ...stops.map(([offset, cls, opacity]) => svg("stop", { offset, class: cls, ...(opacity !== undefined && { "stop-opacity": opacity }) })));

  // Each part that moves is a layer of its own, `half` px to either side of the middle of the dial or of what carries it.
  function part(half, within, cls, ...kids) {
    const node = document.createElement("i"), wide = (100 * half) / within;
    node.className = `mv-part ${cls}`;
    Object.assign(node.style, { left: `${50 - wide / 2}%`, top: `${50 - wide / 2}%`, width: `${wide}%`, height: `${wide}%` });
    if (kids.length) node.append(svg("svg", { viewBox: `${-half} ${-half} ${2 * half} ${2 * half}` }, ...kids));
    return node;
  }
  const away = (half) => `translateY(${((-100 * ORBIT) / (2 * half * ZOOM)).toFixed(4)}%)`; // in parts of itself, so it holds at any zoom

  function movement() {
    const teeth = toothed(PLANET, 0.65, 0.8, 0.5, (2 * PITCH) / PLANET), HALF = 46, stage = pane({ top: 30 }), glass = (cls, more) => shape(`mv-glass ${cls}`, stage, more);
    // ---- what stands still, lowest first: the main plate in its well, then the ring of teeth and the rim
    const pearls = [248, 238.6, 229.2, 219.8, 210.4, 201].map((r, k) => many(Math.round((2 * Math.PI * r) / 9), (a) => { const [x, y] = polar(r, a + k * 1.1).split(" ").map(Number); return [5.6, 3.1].map((q) => `M${(x - q * 0.9).toFixed(1)} ${(y + q * 0.45).toFixed(1)}A${q} ${q} 0 0 1 ${(x + q * 0.6).toFixed(1)} ${(y - q * 0.8).toFixed(1)}`).join(""); }).join("")).join("");
    const floor = part(300, SPAN, "mv-floor",
      svg("defs", {}, radial("mv-well", 262, [[0.66, "mv-deep"], [0.8, "mv-bed"], [0.95, "mv-bed"], [1, "mv-deep"]]), radial("mv-drop", 292, [[0.94, "s-drop"], [1, "s-drop0"]]), radial("mv-glow", 258, [[0.68, "mv-mood", 0.95], [0.84, "mv-mood", 0.28], [1, "mv-mood", 0]])),
      shape("fall", round(292) + round(268, 0), { fill: "url(#mv-drop)", transform: "translate(2.5 5)" }), circle("mv-deep", 268), circle("", 262, { fill: "url(#mv-well)" }), shape("mv-pearls", pearls), circle("mv-lamp", 258, { fill: "url(#mv-glow)" }));
    // ---- the sun, of which the glass shows the teeth
    const sun = part(190, SPAN, "mv-sun", shape("mv-steel", toothed(SUN, 0.65, 0.8) + crossed(10, 138, 157, 7)), circle("mv-steel-hi", 164.5), circle("mv-line", 161));
    // ---- the carrier: a ring and arms under the planets, and between two of them a weight
    const wing = (by) => { const [low, high] = [ORBIT - 15 - by, ORBIT + 19 + by], e = 27 + by * 0.25; return `M${polar(ORBIT - 2.5 - by, -e)}C${polar(ORBIT - 3, -e + 8)} ${polar(low, -e + 6)} ${polar(low, -e + 13)}A${low} ${low} 0 0 1 ${polar(low, e - 13)}C${polar(low, e - 6)} ${polar(ORBIT - 3, e - 8)} ${polar(ORBIT - 2.5 - by, e)}L${polar(ORBIT + 2.5 + by, e)}C${polar(ORBIT + 3, e - 8)} ${polar(high, e - 6)} ${polar(high, e - 13)}A${high} ${high} 0 0 0 ${polar(high, -e + 13)}C${polar(high, -e + 6)} ${polar(ORBIT + 3, -e + 8)} ${polar(ORBIT + 2.5 + by, -e)}Z`; };
    const weight = (a) => spin(a, shape("mv-plate-drop", wing(2)), shape("mv-plate-edge", wing(1.9)), shape("mv-plate", wing(0)), ...Array.from({ length: 9 }, (_, i) => spin(-14 + i * 3.5, shape("mv-stripe", sector(ORBIT - 14.4, ORBIT + 18.4, 0.82)))), shape("mv-line", wing(-2)), ...[-1, 1].map((way) => { const [x, y] = polar(ORBIT + 2, way * 9).split(" "); return bolt(x, y, 3.2, way * 38); }));
    const arm = (a) => spin(a, shape("mv-plate-edge", "M-15-120L-9.6-196V-218H9.6V-196L15-120Z"), shape("mv-plate", "M-13-120L-7.8-196V-218H7.8V-196L13-120Z"));
    const carrier = part(250, SPAN, "mv-carrier", circle("mv-hoop-drop", ORBIT), circle("mv-hoop-edge soft", ORBIT), circle("mv-hoop-edge", ORBIT), circle("mv-hoop soft", ORBIT), circle("mv-hoop", ORBIT), ...[0, 120, 240].map(arm), circle("mv-line", ORBIT - 2.6), circle("mv-line", ORBIT + 2.6), ...[60, 180, 300].map(weight), ...[0, 120, 240].map((a) => spin(a, move(0, -ORBIT, circle("mv-halo far", 52), circle("mv-halo", 47.5)))));
    // ---- the second planet: a gilt centre wheel, its arms bevelled, a steel one of five on the same arbor
    const second = part(HALF, SPAN / ZOOM, "mv-planet", shape("mv-gilt", teeth + crossed(5, 9, 28.4, 4.4), { "fill-rule": "evenodd" }), circle("mv-gilt-hi", 29.3), circle("mv-gilt-lo", 32.4), shape("mv-gilt-ray", many(60, (a) => `M${polar(29.6, a)}L${polar(32.2, a)}`).join("")),
      shape("mv-steel", toothed(10, 0.55, 0.7) + crossed(5, 5.4, 9.6, 2.4), { "fill-rule": "evenodd" }), circle("mv-steel-hi", 11), ruby(0, 0, 3));
    // ---- the third: a barrel without its lid, the spring wound up in it
    const third = part(HALF, SPAN / ZOOM, "mv-planet", shape("mv-steel", teeth + round(30.6, 0), { "fill-rule": "evenodd" }), circle("mv-drum", 30.6), shape("mv-spring-drop", coil(8, 29.4, 8.25)), shape("mv-spring", coil(8, 29.4, 8.25)), shape("mv-spring-hi", coil(8, 29.4, 8.25)), circle("mv-steel-hi", 30.9), circle("mv-steel-lo", 32.6),
      circle("mv-sunk", 9), shape("mv-gilt", `${many(12, (a) => `${polar(8.6, a)}L${polar(6.6, a + 4)}`).join("L").replace(/^/, "M")}Z`), shape("mv-plate", "M-3.4-3.4H3.4V3.4H-3.4Z"), circle("mv-bolt", 1.9));
    // ---- the first: the tourbillon. What carries it stays upright, so its shadow and the light on it stay where the light is; the cage turns
    // in that, and in the cage what beats: the escape wheel, the lever, the balance and its spring.
    const hero = part(HALF, SPAN / ZOOM, "mv-hero", svg("defs", {}, radial("mv-hero-drop", 47, [[0.76, "s-drop"], [1, "s-drop0"]])), circle("", 47, { fill: "url(#mv-hero-drop)", transform: "translate(2 4)" }));
    const cage = part(HALF, HALF, "mv-cage", circle("mv-drum", 31), shape("mv-steel", teeth + round(30.4, 0), { "fill-rule": "evenodd" }), circle("mv-steel-hi", 30.9), circle("mv-steel-lo", 33), ...[90, 210, 330].map((a) => spin(a, shape("mv-steel dull", "M-2.6 0L-1.6-31H1.6L2.6 0Z"))), circle("mv-steel dull", 6), move(0, -21.4, circle("mv-sunk", 2.4)));
    const E = 9, [escY, forkY] = [-20.6, -9.9];
    const escape = part(E, HALF, "mv-escape", shape("mv-gilt", `M${many(15, (a) => `${polar(5.9, a - 9)}L${polar(7.9, a + 2)}L${polar(7.7, a + 4.4)}L${polar(5.9, a + 4)}`).join("L")}Z${crossed(3, 2, 4.9, 1.2)}`, { "fill-rule": "evenodd" }), circle("mv-ruby", 0.9));
    const lever = part(E, HALF, "mv-lever", shape("mv-steel", "M-5.4-4.6L-4.2-5.4L-1.4-1.3L-.8-1.5H.8L1.4-1.3L4.2-5.4L5.4-4.6L1.5 1.1L.8 4.2L1.9 6.2L1.2 6.5L0 5.1L-1.2 6.5L-1.9 6.2L-.8 4.2L-1.5 1.1Z"), shape("mv-ruby", "M-5.9-5L-4-6.3L-3.4-5.4L-5.3-4.1ZM5.9-5L4-6.3L3.4-5.4L5.3-4.1Z"), circle("mv-ruby", 0.9));
    for (const [node, y] of [[escape, escY], [lever, forkY]]) node.style.top = `${50 + (100 * (y - E)) / (2 * HALF)}%`;
    const balance = part(27, HALF, "mv-balance", shape("mv-rim-drop", round(24) + round(19.6, 0)), shape("mv-gilt", round(23.8) + crossed(3, 3.6, 19.4, 2.8), { "fill-rule": "evenodd" }), circle("mv-gilt-hi", 20.2), circle("mv-gilt-lo", 22.6), ...many(12, (a, i) => spin(a, shape(i % 3 ? "mv-gilt-screw" : "mv-bolt", i % 3 ? "M-1.3-23H1.3V-25.7H-1.3Z" : "M-1.7-22.8H1.7V-26.4H-1.7Z"))), circle("mv-steel", 4.4), shape("mv-ruby", "M-.8-3.9H.8V-5.6H-.8Z"));
    const spring = part(16, HALF, "mv-hair", shape("mv-hairspring", coil(3.2, 14.6, 6.4)));
    const top = part(HALF, HALF, "mv-bridge", ...[30, 150, 270].map((a) => spin(a, shape("mv-plate-drop", "M-3.4-4L-2.2-25A3.6 3.6 0 0 0-5-31.6A32 32 0 0 1 5-31.6A3.6 3.6 0 0 0 2.2-25L3.4-4Z"), shape("mv-polish-lo", "M-2.6-4L-1.7-25Q-1.9-28.6-4.6-31.9A32.2 32.2 0 0 1 4.6-31.9Q1.9-28.6 1.7-25L2.6-4Z"), shape("mv-polish", "M0-4V-32.2A32.2 32.2 0 0 0-4.6-31.9Q-1.9-28.6-1.7-25L-2.6-4Z"), bolt(0, -30.2, 1.7, 30 + a))), circle("mv-polish", 5.8), circle("mv-steel-lo", 5.8), ruby(0, 0, 2.7));
    cage.append(escape, lever, balance, spring, top);
    hero.append(cage);
    // ---- over all that moves: the ring it rolls in, the hours, the hands, the glass and what the light does on it
    // The hours are twelve bars of one kind, in two halves to either side of their ridge; one of them is towards the light.
    const bars = (lit) => many(12, (a) => [-1, 1].filter((way) => (Math.sin(rad(a) + 0.52) < 0 === way > 0) === lit).map((way) => { const half = ((way * 2) / 262) * (180 / Math.PI); return `M${polar(257, a)}L${polar(265, a)}L${polar(265, a + half)}L${polar(257, a + half)}Z`; }).join("")).join("");
    const hand = (name, r, hole, w, tip) => { const way = (k) => `M0-150H${k * w * 1.25}L${k * w}${-(r - hole - 1.2)}A${hole + 2.6} ${hole + 2.6} 0 0 ${k > 0 ? 0 : 1} ${k * w * 0.9}${-(r + hole + 2)}L0${-tip}V${-(r + hole)}A${hole} ${hole} 0 0 ${k > 0 ? 1 : 0} 0${-(r - hole)}Z`; return [move(1.6, 3.2, svg("g", { class: `${name} mv-hand-drop` }, shape("", way(1) + way(-1)))), svg("g", { class: name }, shape("mv-hand-rim", way(1) + way(-1)), shape("mv-hand", way(1)), shape("mv-hand-hi", way(-1)))]; };
    const over = part(300, SPAN, "mv-over",
      svg("defs", {}, falls("mv-ring", 262, [[0, "s-hi"], [0.2, "s-mid"], [0.38, "s-lo"], [0.5, "s-mid"], [0.64, "s-lo"], [0.84, "s-hi"], [1, "s-mid"]]), falls("mv-edge", 262, [[0, "s-edge-hi"], [0.5, "s-edge"], [1, "s-edge-lo"]]), falls("mv-edge-in", 262, [[0, "s-edge-lo"], [0.5, "s-edge"], [1, "s-edge-hi"]]), falls("mv-sheen", 255, [[0, "mv-white", 0.2], [0.3, "mv-white", 0], [0.7, "mv-black", 0], [1, "mv-black", 0.26]]),
        radial("mv-wall", 257, [[0.9, "mv-black", 0], [1, "mv-black", 0.55]]), radial("mv-glass", 226, [[0, "mv-bg", 1], [0.62, "mv-bg", 1], [0.75, "mv-bg", 0.76], [0.8, "mv-bg", 0.4], [0.84, "mv-bg", 0.1], [0.862, "mv-bg", 0.985], [1, "mv-bg", 0.985]]), radial("mv-lower", 193, [[0, "mv-bg", 1], [0.74, "mv-bg", 0.96], [0.86, "mv-bg", 0.6], [1, "mv-bg", 0.28]]), radial("mv-aura", 178, [[0.12, "mv-disc", 1], [1, "mv-disc", 0]], { cy: -28 }), radial("mv-below", 0, [1, 0.85, 0.5, 0.15, 0].map((v) => [1, "mv-bg", v]), { class: "mv-below" }),
        svg("clipPath", { id: "mv-pane" }, glass("mv-around", { "clip-rule": "evenodd" })), svg("clipPath", { id: "mv-stage" }, glass(""))),
      glass("mv-dusk mv-around", { "fill-rule": "evenodd" }),
      shape("", round(257) + round(226, 0), { fill: "url(#mv-wall)", transform: "translate(-1 -2)" }),
      // the rim, from 266.9 to 276.3: bare metal, satin between two polished bevels
      circle("mv-rim", 271.5), circle("mv-rim-in", 267.9, { stroke: "url(#mv-edge-in)" }), circle("mv-rim-out", 274.9, { stroke: "url(#mv-edge)" }),
      shape("mv-crown-drop", round(266.6) + toothed(RING, 0.8, 0.65, -0.7), { transform: "translate(1 2.2)", "fill-rule": "evenodd" }), shape("mv-crown", round(266.6) + toothed(RING, 0.8, 0.65, -0.7), { fill: "url(#mv-ring)", stroke: "url(#mv-edge-in)", "fill-rule": "evenodd" }), circle("mv-crown-edge", 266, { stroke: "url(#mv-edge)" }),
      shape("mv-minutes", many(60, (a, i) => (i % 5 ? `M${polar(261.6, a)}L${polar(265, a)}` : "")).join("")), shape("mv-bar-drop", bars(true) + bars(false), { transform: "translate(.7 1.2)" }), shape("gold-hi", bars(true)), shape("gold-lo", bars(false)),
      ...hand("hour", 231, 6.6, 4.6, 255), ...hand("minute", 247, 3.6, 2.7, 267),
      svg("g", { "clip-path": "url(#mv-pane)" }, circle("", 256, { fill: "url(#mv-sheen)" }), shape("mv-gloss", "M-300-40L40-300H96L-300 4ZM-300 22L120-300H134L-300 34Z"), glass("mv-stage-drop far", { transform: "translate(3 7)" }), glass("mv-stage-drop", { transform: "translate(1.6 3.6)" })),
      glass("mv-bezel", { stroke: "url(#mv-edge)" }), glass("mv-groove"), glass("mv-enamel"), glass("mv-groove in"),
      svg("g", { "clip-path": "url(#mv-stage)" }, glass("", { fill: "url(#mv-glass)" }), glass("", { fill: "url(#mv-lower)" }), glass("", { fill: "url(#mv-below)" }), circle("mv-aura", 193, { fill: "url(#mv-aura)" }), glass("mv-rim-light")));
    const dial = part(SPAN, SPAN, "mv-dial");
    dial.append(floor, sun, carrier, second, third, hero, over);
    // Where each is when the first planet stands at `t` degrees: [what, how].
    const rolling = (from) => (t) => `rotate(${(t + from).toFixed(3)}deg) ${away(HALF)} rotate(${(((-(t + from)) * RING) / PLANET).toFixed(3)}deg)`;
    dial.train = [[carrier, (t) => `rotate(${t.toFixed(3)}deg)`], [sun, (t) => `rotate(${(t * (1 + RING / SUN)).toFixed(3)}deg)`], [hero, (t) => `rotate(${t.toFixed(3)}deg) ${away(HALF)} rotate(${(-t).toFixed(3)}deg)`], [cage, (t) => `rotate(${(t * (1 - RING / PLANET)).toFixed(3)}deg)`], [second, rolling(120)], [third, rolling(240)]];
    dial.beats = { balance, spring, lever, escape };
    dial.fit = (room) => glaze(dial, room);
    for (const node of dial.querySelectorAll(".mv-around")) node.setAttribute("d", round(255) + stage);
    return dial;
  }
  // The glass, or the island, goes out to what is written as far as that is long, so as much of the movement, or the sea, is seen as can be. What is below is measured where
  // it stands, in parts of the ring, as its place and size go with the window; `AIR`: what is left clear between it and the line of the state.
  const AIR = 13, ROOM = 4; // and the steps in which the glass is cut, so that it does not change with every digit
  const FADE = 36; // the way the glass takes to become clear
  function cover(dial, host) {
    if (!host?.offsetWidth) return;
    const long = host.querySelector(".arc-meta text")?.getComputedTextLength?.() || 0, frame = host.querySelector(".boss-ring")?.getBoundingClientRect?.();
    const top = long ? Math.min(75, Math.max(20, 2 * Math.ceil((((long / 2 + 15) / 208) * 180) / Math.PI / 2))) : 0;
    let text = SPAN; // where what is below begins
    const corners = [];
    for (const line of frame?.width ? host.querySelectorAll(".label > *") : []) {
      const box = line.getBoundingClientRect(), k = (2 * SPAN) / frame.width, half = (box.width * k) / 2, [from, to] = [box.top, box.bottom].map((y) => (y - frame.top) * k - SPAN);
      if (!half || !line.textContent) continue;
      text = Math.min(text, Math.round(from));
      for (const y of [from, to]) corners.push([Math.hypot(half, y) + AIR, Math.atan2(half, y)]);
    }
    // it goes out where a corner would not fit in the round, and then wide enough for those close to where it begins as well
    const deepest = Math.max(0, ...corners.map(([r]) => r)), low = deepest > STAGE ? ROOM * Math.ceil(Math.max(...corners.map(([r, a]) => (r > STAGE - 8 ? ((a + AIR / r) * 180) / Math.PI : 0))) / ROOM) : 0;
    const deep = Math.min(DEEP, Math.max(STAGE + 17, ROOM * Math.ceil(deepest / ROOM)));
    const cut = [top, low, deep, text].join();
    if (dial.cut === cut) return;
    dial.cut = cut;
    dial.fit({ top, low, deep, text });
  }
  function glaze(dial, { top, low, deep, text }) {
    const d = pane({ top, low, deep });
    for (const node of dial.querySelectorAll(".mv-glass")) node.setAttribute("d", (node.classList.contains("mv-around") ? round(255) : "") + d);
    // The glass is clear all along its edge, under the model's name as at the sides; only the part with that on it is the ground. Down where
    // the supervisor's own name is, all of it is, from side to side and however long the text, and what goes by under it is not seen. That is a
    // circle which meets the edge at a right angle, so it gives way along the edge.
    const half = text < STAGE ? Math.max((Math.acos(text / STAGE) * 180) / Math.PI, low) : 0, full = STAGE * Math.tan(rad(half)), r = half ? full + FADE : 0, below = dial.querySelector(".mv-below");
    setAttr(below, "cy", (STAGE / Math.cos(rad(half))).toFixed(1));
    setAttr(below, "r", r.toFixed(1));
    below.querySelectorAll("stop").forEach((stop, k) => setAttr(stop, "offset", r ? ((full + (FADE * k) / 4) / r).toFixed(4) : 1));
  }

  // ---- what keeps it going. All of the train runs on one time, the second of the minute, so nothing of it ever falls out of mesh: at work it
  // goes round evenly, as a good watch does, and while there is nothing to do it stands, and the balance swings out. It stops on a full second,
  // when the balance is in the middle. It goes round a million times and not for ever, as nothing without an end can be run backwards to the time.
  const MINUTE = 60000, FAR = 10 * MINUTE, CATCH = 1400;
  function pacing(dial) {
    let goes = null, train = [], beats = [], catching = 0, stood = null, away = false; // `goes` is null before it was first told; `away`: nobody saw it since
    const canMove = typeof dial.animate === "function", stand = (t) => { for (const [node, how] of dial.train) node.style.transform = how(t); };
    const second = (now) => now.getTime() % MINUTE;
    const clear = (runs) => { for (const run of runs) run.cancel(); return []; };
    function beat() {
      beats = clear(beats);
      const { balance, spring, lever, escape } = dial.beats, FAR_OUT = 128, sine = ["cubic-bezier(.39, .575, .565, 1)", "cubic-bezier(.37, 0, .63, 1)", "cubic-bezier(.47, 0, .745, .715)"];
      const go = (node, keys, duration, iterations = Infinity) => node.animate(keys, { duration, iterations });
      if (!goes) { // swings out
        const dying = (part) => [0, 70, -42, 24, -11, 4, 0].map((v) => ({ transform: `rotate(${v * part}deg)`, easing: sine[1] }));
        beats = [go(balance, dying(1), 3000, 1), go(spring, dying(0.4), 3000, 1)];
        return;
      }
      const swing = (at) => [[0, 0], [0.25, 1], [0.75, -1], [1, 0]].map(([offset, v], i) => ({ offset, transform: at(v * FAR_OUT), easing: sine[i] }));
      beats = [go(balance, swing((v) => `rotate(${v}deg)`), 1000), go(spring, swing((v) => `rotate(${(v * 0.4).toFixed(2)}deg) scale(${(1 - v * 0.00075).toFixed(4)})`), 1000),
        go(lever, [[0, 0], [0.05, -9], [0.47, -9], [0.53, 9], [0.97, 9], [1, 0]].map(([offset, v]) => ({ offset, transform: `rotate(${v}deg)` })), 1000),
        // a tooth is let go at every other beat: ten of them, and one of its three arms is where the one before it was
        go(escape, Array.from({ length: 10 }, (_, i) => [{ offset: (i + 0.06) / 10, transform: `rotate(${12 * i}deg)` }, { offset: (i + 0.24) / 10, transform: `rotate(${12 * (i + 1)}deg)` }]).flat(), 5000)];
    }
    const halt = (unseen = false) => { clearTimeout(catching); catching = 0; away ||= unseen; for (const run of [...train, ...beats]) if (run.playState === "running") run.pause?.(); };
    return {
      halt,
      drop() { halt(); train = clear(train); beats = clear(beats); goes = stood = null; away = false; },
      // `still`: nothing may move, and it stands where it is best seen. Returns whether it has to be told of every second.
      keep(now, works, still, resting) {
        const at = second(now), fresh = !train.length;
        if (!canMove || still) { this.drop(); stand(222); return false; }
        if (resting) { if (fresh && stood === null) stand(at * 0.006); halt(); return false; }
        const unseen = away;
        away = false;
        if (!works) {
          if (fresh) { if (goes === null) { goes = false; stand((stood = at) * 0.006); } return false; } // nothing is made to run before it does
          if (goes && train[0].playState === "running") {
            if (catching || now.getMilliseconds() >= 90) return true; // on the next full second, and not on the way to it
            goes = false;
            halt(); beat();
            return false;
          }
          if (goes) { // it was stopped already when the work ended: it stands on a full second as well, and nothing swings any more
            goes = false;
            beats = clear(beats);
            const t = FAR + 1000 * Math.round((unseen ? at : train[0].currentTime % MINUTE) / 1000);
            for (const run of train) run.currentTime = t;
          }
          for (const run of beats) if (run.playState === "paused") run.play?.();
          return false;
        }
        const glide = goes !== null && !unseen; // where it can be seen no wheel jumps
        if (!goes) {
          goes = true;
          if (fresh) { stand(at * 0.006); train = dial.train.map(([node, how]) => node.animate([{ transform: how(0) }, { transform: how(360) }], { duration: MINUTE, iterations: 1e6 })); for (const run of train) run.currentTime = FAR + (stood ?? at); stood = null; }
          beat();
        }
        for (const run of beats) if (run.playState === "paused") run.play?.();
        // behind the time after a rest, it goes there by the shorter way, every wheel in mesh as it does
        const off = ((at - (train[0].currentTime % MINUTE) + 1.5 * MINUTE) % MINUTE) - MINUTE / 2;
        if (catching) return true;
        if (Math.abs(off) > 400 && glide) {
          for (const run of train) { run.playbackRate = 1 + off / CATCH; run.play?.(); }
          catching = setTimeout(() => { catching = 0; const t = FAR + second(new Date()); for (const run of train) { run.playbackRate = 1; run.currentTime = t; } }, CATCH);
        } else if (Math.abs(off) > 60 || train[0].playState !== "running") for (const run of train) { run.playbackRate = 1; run.currentTime = FAR + at; run.play?.(); }
        return true;
      },
    };
  }

  // ---- the supervisor in tide: an island, seen from above, and the tide that goes round it, as it does round Iceland: wherever it is high water,
  // it is low water on the other side. The moon takes it along. So nothing of the shore turns: the water's edge as a whole is moved a little
  // away from the moon, whichever way that is by now, and that much further up the beach it is under the moon. How much is
  // tonight's: most at new and full moon (spring tide), least at the quarters (neap tide).
  // All of it follows the coast, which goes out to what is written and comes in where there is nothing. In px of the supervisor's ring as
  // above; `d` is how far out from the coast something is.
  const SEA = 265, MOONWAY = 250, MOONSIZE = 11, HEAD = 228;
  const chance = (a, b) => { const v = Math.sin(a * 127.1 + b * 311.7 + 7.3) * 43758.5453; return v - Math.floor(v); }; // the same every time
  const ease = (x) => { const v = Math.min(1, Math.max(0, x)); return v * v * (3 - 2 * v); };
  const turnBy = (a) => Math.abs(((a % 360) + 540) % 360 - 180); // how far from twelve, in degrees
  // How far out the coast is at each degree: bays and points of its own, and a headland under each text.
  function coast({ top, low, deep }) {
    const head = (half, high, a) => (half ? (high - 199) * ease(1 - (turnBy(a) - half) / 24) : 0);
    return Array.from({ length: 360 }, (_, a) => {
      const t = rad(a), free = 199 + 2.6 * Math.sin(2 * t + 0.7) + 2.2 * Math.sin(3 * t + 2.1) + 1.6 * Math.sin(5 * t + 0.4) + 0.9 * Math.sin(9 * t + 1.2);
      const out = Math.hypot(head(top, HEAD, a), head(low, Math.min(deep + 2, 240), a - 180), 0.01);
      return Math.max(free + out * (1 - (free - 199) / 60), 0);
    });
  }
  // Where the coast goes far out, all that lies before it stands closer, so there is sea left.
  const along = (shore, d) => (a) => { const i = ((a % 360) + 360) % 360, k = Math.floor(i), by = i - k, r = shore[k] * (1 - by) + shore[(k + 1) % 360] * by; return r + d * narrow(r); };
  const narrow = (r) => Math.min(1, Math.max(0.3, (SEA - 6 - r) / 60));
  // A closed line through the middles between points, each of which bends it: no corner of it is sharp.
  const soft = (points) => { const mid = (i) => { const [a, b] = [points[i % points.length], points[(i + 1) % points.length]]; return `${((a[0] + b[0]) / 2).toFixed(1)} ${((a[1] + b[1]) / 2).toFixed(1)}`; }; return `M${mid(points.length - 1)}${points.map((p, i) => `Q${p[0].toFixed(1)} ${p[1].toFixed(1)} ${mid(i)}`).join("")}Z`; };
  const place = (at, a) => [at * Math.sin(rad(a)), -at * Math.cos(rad(a))];
  const loop = (at, n = 180) => soft(Array.from({ length: n }, (_, i) => place(at((i * 360) / n), (i * 360) / n)));
  // A net of cells with threads between them, thick where three meet: what the sun draws on the ground through water, and what is left of foam.
  // `n` cells around and `rows` of them, no two alike; `at(a, v)` is where a point is, `v` in rows, and `open(k, chance)` how much of a cell is a hole.
  function net(n, rows, at, open, seed = 0) {
    const knot = (x, y) => { const i = ((x % (2 * n)) + 2 * n) % (2 * n), j = Math.round(3 * y) + 40 * seed; return at(((x + 0.95 * (chance(i, j) - 0.5)) * 180) / n, y + 0.62 * (chance(j, i + 9) - 0.5)); };
    const cells = [];
    for (let k = 0; k < rows; k++) for (let i = 0; i < n; i++) {
      const x = 2 * i + (k % 2), at6 = [[0, -2], [1, -1], [1, 1], [0, 2], [-1, 1], [-1, -1]].map(([dx, dy]) => knot(x + dx, k + dy / 3)), c = at6.reduce(([a, b], [u, v]) => [a + u / 6, b + v / 6], [0, 0]), much = open(k, chance(i + 3, k + seed + 5), (x * 180) / n);
      if (much > 0.12) cells.push(soft(at6.map(([u, v]) => [c[0] + (u - c[0]) * much, c[1] + (v - c[1]) * much]).toReversed()));
    }
    const last = rows - 1, edge = Array.from({ length: n }, (_, i) => { const x = 2 * i + (last % 2); return [knot(x - 1, last + 1 / 3), knot(x, last + 2 / 3)]; }).flat();
    return [cells.join(""), edge];
  }
  // The line that a wave has come up to: arcs of all sizes, and a cusp where two of them meet.
  const wash = (() => {
    const arcs = []; let from = 0;
    for (let i = 0; from < 352; i++) { const wide = 9 + 16 * chance(i, 1) ** 1.4; arcs.push([from, Math.min(wide, 360 - from), 0.3 * wide + 2.6 * chance(i, 2)]); from += wide; }
    return (a) => { const deg = ((a % 360) + 360) % 360, [at, wide, high] = arcs.findLast(([start]) => start <= deg); return high * Math.sqrt(Math.max(0, 1 - ((2 * (deg - at)) / wide - 1) ** 2)) + 0.7 * Math.sin(rad(29 * deg)) * Math.sin(rad(13 * deg)) + 0.4 * Math.sin(rad(53 * deg)); };
  })();
  const ragged = (a) => 0.8 + 0.36 * Math.sin(rad(3 * a) + 1) * Math.sin(rad(5 * a)) + 0.24 * Math.sin(rad(11 * a) + 2) + 0.12 * Math.sin(rad(23 * a));
  const between = (at, to) => loop(at, 360) + loop(to, 360); // with evenodd
  const evenodd = { "fill-rule": "evenodd" };

  function island() {
    const from = (cls, half, ...kids) => part(half, SPAN, cls, ...kids);
    // what stands still, lowest first: the shadow of it all, the sea, which is as deep as it is far from the coast, and the sand under it
    const shelf = [52, 47, 42, 37.5, 33.5, 29.5, 26, 22.5, 19, 16].map((d, i) => shape(`td-shelf w${i}`, "", { "data-d": d }));
    const floor = from("td-floor", 300, svg("defs", {}, radial("td-deep", SEA, [[0.72, "td-sea1"], [0.9, "td-sea2"], [1, "td-sea3"]]), radial("td-glint", SEA, [[0.8, "td-light-stop", 0.5], [0.89, "td-light-stop", 1], [0.95, "td-light-stop", 0.55], [1, "td-light-stop", 0.1]]), radial("td-drop", 296, [[0.9, "td-cast", 1], [0.95, "td-cast", 0.42], [1, "td-cast", 0]])),
      circle("td-shade", 296, { fill: "url(#td-drop)", transform: "translate(3 7)" }), circle("", SEA + 1, { fill: "url(#td-deep)" }), ...shelf);
    // the light on the ground, in two nets that go past each other
    const light = (cls, n, seed) => { const [cells, edge] = net(n, 5, (a, v) => place(SEA - 2 - 13.5 * (4.6 - v), a), (k, c) => 0.83 + 0.14 * c, seed); return from(`td-light ${cls}`, SEA, shape("", soft(edge) + cells, evenodd)); };
    const lights = [light("l0", 64, 1), light("l1", 52, 2)];
    // the beach, on which that ends
    const beach = from("td-beach", SEA, ...[49, 46, 43, 40, 37, 33, 29].map((d, i) => shape(`td-sand${i === 6 ? " dry" : ""}`, "", { "data-d": d })));
    // the wave before, on its way out, and the sand that is wet from it
    const gone = from("td-gone", 290, ...[44, 39, 34, 28, 21].map((d, i) => shape(`td-wet w${i}`, "", { "data-d": d })), shape("td-lace old", "", evenodd));
    // the wave that comes in: its water, the shadow of its foam on the ground, and the foam
    const surge = from("td-surge", SPAN);
    const come = from("td-come", 290, ...[30, 26, 22.5, 19, 16, 13, 10, 7].map((d, i) => shape(`td-film w${i}`, "", { ...evenodd, "data-d": d })), shape("td-lace-drop far", "", { ...evenodd, transform: "translate(2.6 5.2)" }), shape("td-lace-drop", "", { ...evenodd, transform: "translate(1.2 2.6)" }), shape("td-lace", "", evenodd), shape("td-lip", "", evenodd));
    surge.append(come);
    // the island, where it is dry, over all of that; and where the sea ends, over its edge
    const veil = from("td-veil", SEA, shape("", round(SEA) + round(150, 0), evenodd));
    const land = from("td-land", 290, svg("defs", {}, radial("td-aura", 172, [[0.1, "mv-disc", 0.9], [1, "mv-disc", 0]], { cy: -28 }), radial("td-spill", 276, [[0.957, "td-sea3"], [1, "sw-body"]]), falls("td-brim", SEA, [[0, "td-hi"], [0.3, "td-mid"], [0.62, "td-mid"], [1, "td-lo"]])),
      ...[5, 3.6, 2.4, 1.2, 0].map((d, i) => shape(`td-sand${i === 4 ? " dry" : ""}`, "", { "data-d": d })), shape("td-wrack", ""), shape("td-grains", ""), circle("td-glow", 172, { fill: "url(#td-aura)" }),
      circle("td-brim td-brim-in", SEA - 1.4), circle("td-brim", SEA + 1, { stroke: "url(#td-brim)" }));
    const pearl = from("td-moon", 30, svg("defs", {}, radial("td-pearl", 15, [[0, "td-pearl0"], [0.55, "td-pearl1"], [1, "td-pearl2"]], { cx: -3.4, cy: -4.4 }), radial("td-halo", 29, [[0.2, "td-halo", 0.85], [0.5, "td-halo", 0.26], [1, "td-halo", 0]])),
      circle("td-moon-halo", 29, { fill: "url(#td-halo)" }), shape("td-glade", "M-13-13.4H-6M6-14.8H12M-15 12.2H-8M2 14.6H12M-6 16.8H1"), circle("td-moon-drop", MOONSIZE, { transform: "translate(1.4 3)" }), circle("td-moon-body", MOONSIZE, { fill: "url(#td-pearl)" }), svg("path", { class: "td-moon-dark", ...evenodd }), shape("td-maria", "M-6.6-4.6C-2.6-8 2.6-6.6 3.4-3.6C4 -1.4 1-.6-.6 1.2C-2.2 3.2-5 2.8-6.6.6C-7.8-1.2-7.8-3.4-6.6-4.6ZM3.6 3.4C5.6 2.6 7.2 3.6 6 5.4C4.8 7 2.4 7 2.2 5.6C2 4.6 2.6 3.8 3.6 3.4Z"), circle("td-moon-limb", MOONSIZE - 0.3));
    const ring = (i) => { const n = 28, base = 271.4 + 0.5 * i, points = Array.from({ length: 24 * n }, (_, k) => { const x = k / 24 + i / 2; return polar(base + 2.9 * (Math.cos(2 * Math.PI * x) + 0.29 * Math.cos(4 * Math.PI * x)), (k / 24 / n) * 360); }); return from(`td-swell s${i}`, 278, shape("", `M${points.join("L")}Z${round(SEA - 1, 0)}`, evenodd), ...(i ? [shape("sw-line", `M${points.join("L")}Z`)] : [])); };
    const swells = [ring(0), ring(1)], rest = from("td-rest", 278, circle("", SEA + 3.4), circle("far", SEA + 8.4));
    const dial = from("td-dial", SPAN);
    dial.append(floor, ...lights, beach, gone, surge, veil, land, pearl, rest, ...swells);
    dial.fit = (room) => shoreline(dial, room);
    dial.fit({ top: 30, low: 0, deep: CAP });
    // [what, how it stands at `t` of a tide, how many ms one takes]
    const ride = (node, half, [x, y], late) => [node, (t) => { const a = rad(360 * t - late), by = (v) => `${((100 * v) / (2 * half)).toFixed(3)}%`; return `translate(${by(-x * Math.sin(a))}, ${by(y * Math.cos(a))})`; }, TIDE, 48];
    dial.goes = (range) => [ride(pearl, 30, [-MOONWAY, -MOONWAY], 0), ride(surge, SPAN, range, 14), ride(gone, 290, range.map((much) => 0.8 * much), 62), ...lights.map((node, i) => [node, (t) => `rotate(${(i ? -360 : 360) * t}deg)`, [9, 7][i] * TIDE]), ...swells.map((node, i) => [node, (t) => `rotate(${360 * t}deg)`, i ? 46000 : 31000])];
    dial.comes = come;
    return dial;
  }
  // Lays everything that follows the coast along it.
  function shoreline(dial, room) {
    const shore = coast(room), at = (d) => along(shore, d), low = at(MEAN), line = (a) => low(a) - wash(a) * narrow(low(a) - MEAN);
    // How far it may go, so that high water stays off the coast and low water leaves some sea all round: further to the sides, where nothing
    // is written, than up and down, so the moon takes it round an ellipse.
    const free = shore.map((r, a) => Math.min(line(a) - r - 2.5, SEA - 9 - low(a))), wide = (up) => Math.min(SPRING, ...free.map((much, a) => { const x = Math.abs(Math.sin(rad(a))); return x < 0.02 ? SPRING : Math.sqrt(Math.max(0, much ** 2 - (up * Math.cos(rad(a))) ** 2)) / x; }));
    const ups = Array.from({ length: 2 * SPRING }, (_, i) => i / 2).filter((up) => up <= Math.min(free[0], free[180]));
    dial.room = ups.map((up) => [wide(up), up]).reduce((a, b) => (b[0] + b[1] / 3 > a[0] + a[1] / 3 ? b : a), [0, 0]);
    const most = (v) => Math.min(v, SEA - 1 - Math.max(...dial.room));
    const set = (cls, d) => dial.querySelectorAll(cls).forEach((node, i) => setAttr(node, "d", typeof d === "function" ? d(Number(node.dataset.d), i) : d));
    set(".td-shelf", (d) => loop(at(d)));
    set(".td-wet", (d) => loop(at(d)));
    set(".td-sand", (d) => loop(at(d)));
    set(".td-film", (d) => between(line, (a) => Math.min(SEA + 3 - Math.max(...dial.room), line(a) + d)));
    set(".td-lip", between(line, (a) => line(a) + 1.1 + 1.3 * ragged(a + 40)));
    // dense where the wave breaks, and torn into ever wider holes behind that
    const lace = (from, n, deep, seed, open) => net(n, deep.length - 1, (a, v) => { const k = Math.min(deep.length - 1.001, Math.max(0, v + 0.5)), i = Math.floor(k); return place(most(from(a) + (deep[i] + (deep[i + 1] - deep[i]) * (k - i)) * ragged(a)), a); }, open, seed);
    const [cells, edge] = lace(line, 118, [0, 4, 9, 15.5, 23], 3, (k, c) => (c < [0.3, 0.12, 0, 0][k] ? 0 : [0.42, 0.68, 0.84, 0.91][k] + 0.1 * (c - 0.5))), foam = loop(line, 360) + soft(edge) + cells;
    set(".td-lace:not(.old)", foam);
    set(".td-lace-drop", foam);
    const spent = (a) => at(MEAN + 12)(a) + 1.2 * wash(a + 50), [thin, end] = lace(spent, 76, [0, 8, 17], 6, (k, c) => 0.89 + 0.06 * c);
    set(".td-lace.old", loop((a) => most(spent(a) - 0.8), 240) + soft(end) + thin);
    // how far the last spring tide came: a line of small things it has left; and the grain of the sand, only near the water
    const dots = (n, seed, from, deep) => Array.from({ length: n }, (_, i) => { const a = ((i + chance(i, seed)) * 360) / n, [x, y] = place(at(from)(a) - deep * chance(i, seed + 1) ** 2, a); return `M${x.toFixed(1)} ${y.toFixed(1)}h.01`; }).join("");
    set(".td-wrack", dots(150, 20, 0.5, 2.6));
    set(".td-grains", dots(420, 30, 5, 9));
  }
  const TIDE = 60000, LAPS = 7200, MEAN = 30, SPRING = 24; // ms: once round the island; from one wave to the next. px: how far off the coast the water stands on the whole, and how far it goes up and down at most
  // What keeps it going while there is work. When there is none, the water comes to rest where it is, as it does between tides, and goes on from there.
  function tides(dial) {
    let runs = null, rate = 0, easing = 0, range = null;
    const canMove = typeof dial.animate === "function";
    const stand = () => { for (const [node, how] of dial.goes(range)) node.style.transform = how(0.1); };
    const pace = (to) => { rate = to; for (const run of runs) run.playbackRate = Math.max(to, 0.001); };
    const halt = () => { clearTimeout(easing); easing = 0; for (const run of runs || []) run.pause(); };
    const glide = (to, step = 0) => { // in 24 steps, evenly
      clearTimeout(easing); easing = 0;
      const from = step || rate, next = Math.abs(to - from) < 0.045 ? to : from + Math.sign(to - from) / 24;
      pace(next);
      if (next !== to) easing = setTimeout(() => glide(to), 70);
      else if (!to) for (const run of runs) run.pause();
    };
    return {
      halt,
      drop() { halt(); for (const run of runs || []) run.cancel(); runs = null; rate = 0; },
      keep(works, still, resting, spring) {
        if (String(range) !== String(spring)) { range = spring; this.drop(); stand(); }
        if (!canMove || still) return void this.drop();
        if (resting) return void halt();
        if (!works) { if (runs && rate) glide(0); return; }
        if (!runs) {
          runs = dial.goes(range).map(([node, how, duration, n = 1]) => Object.assign(node.animate(Array.from({ length: n + 1 }, (_, i) => ({ transform: how(i / n) })), { duration, iterations: Infinity }), { currentTime: 0.1 * duration }));
          // a wave runs up the beach fast and back slowly
          runs.push(dial.comes.animate([{ transform: "scale(1.008)", easing: "cubic-bezier(.2, .6, .35, 1)" }, { transform: "scale(.99)", offset: 0.36, easing: "cubic-bezier(.45, 0, .6, 1)" }, { transform: "scale(1.008)" }], { duration: LAPS, iterations: Infinity }));
          pace(0);
        }
        for (const run of runs) if (run.playState !== "running") run.play();
        if (rate !== 1) glide(1);
      },
    };
  }

  // ---- what the supervisor sits at, whatever the host: one more bridge of the movement. Its plate stands inside the glass and its two legs come
  // down along the edge of that as the claws outside go round a wheel, each to an eye with a screw in it, so nothing of it is before the movement.
  // In the box of a desk, where the middle of the glass is at CX CY; the chair is in a box of 266 by 266, where only what its sitter leaves free is seen.
  const CX = 199.5, CY = 75.9, about = (r, deg) => `${(CX + r * Math.sin(rad(deg))).toFixed(2)} ${(CY - r * Math.cos(rad(deg))).toFixed(2)}`;
  function bridgeDesk() {
    const top = "M55 65.5H344Q350 65.5 353.4 69.4L373 92.4Q376.4 97.4 370 98.2Q199.5 104.6 29 98.2Q22.6 97.4 26 92.4L45.6 69.4Q49 65.5 55 65.5Z", brink = "Q376.4 97.4 370 98.2Q199.5 104.6 29 98.2Q22.6 97.4 26 92.4";
    // the yoke: what is seen of the plate from before, and the legs, in one piece
    const R = 175.4, half = (x) => 2 * CX - x, foot = [about(168, 239.2), about(168, 120.8)].map((at) => at.split(" ").map(Number)), yoke = `M24.6 95.4Q199.5 105.4 374.4 95.4L${about(R, 98)}A${R} ${R} 0 0 1 ${about(R, 119)}A7.6 7.6 0 0 1 ${(foot[1][0] - 7.2).toFixed(2)} ${(foot[1][1] - 2.4).toFixed(2)}C${half(66)} 140 ${half(84)} 117.6 ${half(128)} 114.6Q199.5 110.6 128 114.6C84 117.6 66 140 ${(foot[0][0] + 7.2).toFixed(2)} ${(foot[0][1] - 2.4).toFixed(2)}A7.6 7.6 0 0 1 ${about(R, 241)}A${R} ${R} 0 0 1 ${about(R, 262)}Z`;
    const N = 15, far = (i) => 48 + (303 / N) * i, near = (i) => 30 + (339 / N) * i, stripe = (i) => `M${far(i).toFixed(1)} 66H${(far(i) + 10.4).toFixed(1)}L${(near(i) + 11.8).toFixed(1)} 100H${near(i).toFixed(1)}Z`;
    return [
      svg("defs", {}, svg("clipPath", { id: "b-top" }, shape("", top)), svg("clipPath", { id: "b-yoke" }, shape("", yoke)), svg("linearGradient", { id: "b-face", gradientUnits: "userSpaceOnUse", x1: 60, y1: 60, x2: 330, y2: 190 }, ...[[0, "b-s0"], [0.3, "b-s1"], [0.55, "b-s0"], [0.8, "b-s2"], [1, "b-s1"]].map(([offset, cls]) => svg("stop", { offset, class: cls }))), svg("linearGradient", { id: "b-polish", gradientUnits: "userSpaceOnUse", x1: 110, y1: 50, x2: 290, y2: 200 }, ...[[0, "b-p0"], [0.5, "b-p1"], [1, "b-p2"]].map(([offset, cls]) => svg("stop", { offset, class: cls }))), svg("linearGradient", { id: "b-plane", x1: 0, y1: 0, x2: 1, y2: 0.25 }, ...[[0, "b-t0"], [0.45, "b-t1"], [1, "b-t2"]].map(([offset, cls]) => svg("stop", { offset, class: cls })))),
      // the yoke: its shadow on the glass, a polished bevel lit from the upper left, and a satin face with a line cut along it
      shape("b-drop", yoke, { transform: "translate(1.6 3.4)" }), shape("b-bevel-lo", yoke, { transform: "translate(.7 1)" }), shape("b-bevel-hi", yoke, { transform: "translate(-.6 -.8)" }), shape("b-edge", yoke), shape("b-face", yoke, { fill: "url(#b-face)" }),
      svg("g", { "clip-path": "url(#b-yoke)" }, shape("b-grain", Array.from({ length: 34 }, (_, i) => `M${-60 + i * 15} 200L${10 + i * 15} 80`).join("")), shape("b-under", "M20 97.4Q199.5 107.4 379 97.4")), svg("g", { "clip-path": "url(#b-yoke)" }, shape("b-cut", yoke), shape("b-gilt", yoke), shape("b-cut b-cut-in", yoke), shape("b-polish", yoke, { stroke: "url(#b-polish)" })),
      ...foot.map(([x, y], i) => bolt(x, y, 3.5, [34, -52][i])),
      // the plate, striped from back to front
      shape("b-rim", top), shape("b-plane", top, { fill: "url(#b-plane)" }), svg("g", { "clip-path": "url(#b-top)" }, shape("b-stripe", Array.from({ length: N }, (_, i) => stripe(i)).join("")), shape("b-far", "M40 66.3H360")), shape("b-brink-lo", `M373 92.4${brink}`), shape("b-brink", `M373 92.4${brink}`, { transform: "translate(0 -1.1)" }),
      // a pad of strap leather for the laptop
      shape("b-pad-drop", "M137 68.6H262Q264.6 68.6 265.6 70.6L273.4 94Q274.2 97 270.6 97H128.4Q124.8 97 125.6 94L133.4 70.6Q134.4 68.6 137 68.6Z"), shape("b-pad", "M137 67.6H262Q264.6 67.6 265.6 69.6L273.4 93Q274.2 96 270.6 96H128.4Q124.8 96 125.6 93L133.4 69.6Q134.4 67.6 137 67.6Z"), shape("b-stitch", "M137.8 69.8H261.2Q262.8 69.8 263.4 71L270.6 92.4Q271 94 269.4 94H129.6Q128 94 128.4 92.4L135.6 71Q136.2 69.8 137.8 69.8Z"),
      // a steel cup with a knurled foot, and a balance kept under glass
      svg("ellipse", { class: "b-cast", cx: 82, cy: 82.6, rx: 16, ry: 4 }), shape("b-loop", "M88 60.4Q98.6 58.6 97.8 66.4T87.4 74.2"), shape("b-loop b-loop-lit", "M88 60.4Q98.6 58.6 97.8 66.4T87.4 74.2"), shape("b-cup", "M65.6 55.4H89.6L88.4 77.4Q88.2 82.4 82.6 82.4H72.6Q67 82.4 66.8 77.4Z"), shape("b-cup-lit", "M69 57.6L70 76M72.4 58V77"), shape("b-cup-band", "M66.2 73.8Q77.6 76.6 88.8 73.8L88.4 77.4Q88.2 82.4 82.6 82.4H72.6Q67 82.4 66.8 77.4Z"), shape("b-knurl", Array.from({ length: 9 }, (_, i) => `M${69 + i * 2.2} 76.2V81.4`).join("")), svg("ellipse", { class: "b-lip", cx: 77.6, cy: 55.4, rx: 12, ry: 2.9 }), svg("ellipse", { class: "b-tea", cx: 77.6, cy: 55.8, rx: 10, ry: 2.1 }),
      svg("ellipse", { class: "b-cast", cx: 325, cy: 82.6, rx: 21, ry: 4.6 }), shape("b-base", "M304 77V80.4A18 4.6 0 0 0 340 80.4V77Z"), svg("ellipse", { class: "b-base b-base-top", cx: 322, cy: 77, rx: 18, ry: 4.6 }), shape("b-post", "M322 77V50"),
      move(322, 55.6, shape("b-wheel", round(10.4) + crossed(3, 2, 8.2, 1.5), { "fill-rule": "evenodd" }), shape("b-coil", coil(1.8, 6, 3.4)), ...many(9, (a) => spin(a, shape("b-wheel", "M-.8-10.2H.8V-12H-.8Z"))), circle("mv-ruby", 1.4)),
      shape("b-dome", "M307 77V53A15 15 0 0 1 337 53V77A15 3.8 0 0 1 307 77Z"), shape("b-dome-lit", "M310.4 74V54.4Q310.6 47 315.6 43.4"), shape("b-dome-lit b-dome-thin", "M333.6 72V58"), circle("b-knob", 2, { cx: 322, cy: 36.4 }),
    ];
  }
  // A frame of polished steel, and in it the leather of a strap with its stitches; it stands on five arms, as a wheel has them.
  function strapChair() {
    const back = "M84 176C62 158 58 122 67 98C75 77 102 70.6 133 70.6S191 77 199 98C208 122 204 158 182 176Z", pad = "M90 170C72 154 68 124 75.6 102C82 84.6 106 79 133 79S184 84.6 190.4 102C198 124 194 154 176 170Z";
    const legs = [[98, 244.6], [168, 244.6]], near = [[73, 252], [193, 252], [133, 257]];
    const castor = ([x, y], r) => [svg("ellipse", { class: "b-castor", cx: x, cy: y + r * 0.6, rx: r * 0.86, ry: r }), circle("b-hub", r * 0.36, { cx: x, cy: y + r * 0.6 })];
    const limb = ([x, y], w) => { const way = Math.sign(x - 133); return way ? `M133 ${y > 250 ? 227 : 226}Q${133 + way * 34} ${y - 19} ${x + way * 2} ${y - 6}V${y + 1}Q${133 + way * 32} ${y - 9} 133 ${y > 250 ? 240 : 236}Z` : `M${133 - w} 228L${133 - w * 0.8} ${y + 1}H${133 + w * 0.8}L${133 + w} 228Z`; };
    return [
      svg("defs", {}, svg("linearGradient", { id: "b-hide", x1: 0.1, y1: 0, x2: 0.9, y2: 1 }, ...[[0, "b-h0"], [0.5, "b-h1"], [1, "b-h2"]].map(([offset, cls]) => svg("stop", { offset, class: cls })))),
      svg("ellipse", { class: "b-cast", cx: 135, cy: 259.6, rx: 72, ry: 6 }),
      ...legs.flatMap((at) => [shape("b-limb b-limb-far", limb(at, 4)), ...castor(at, 4)]), ...near.flatMap((at) => [shape("b-limb", limb(at, 4.6)), ...castor(at, 5.4)]),
      shape("b-column", "M126 206H140V218H138V231Q138 236 133 236T128 231V218H126Z"), shape("b-column-hi", "M130 207.6V230"),
      // the back, its frame bevelled towards the light
      shape("b-frame-lo", back, { transform: "translate(.8 1.2)" }), shape("b-frame", back), shape("b-frame-hi", back, { transform: "translate(-.6 -.8)" }), shape("b-hide", pad, { fill: "url(#b-hide)" }), shape("b-seam", "M108 82.4Q101 122 106 170M158 82.4Q165 122 160 170"), shape("b-stitch", "M93 166C77 152 73 125 80 104.6C85.6 89 108 83.4 133 83.4S180.4 89 186 104.6C193 125 189 152 173 166"),
      ...[1, -1].map((way) => svg("g", way < 0 ? { transform: "translate(266 0) scale(-1 1)" } : {}, shape("b-limb", "M60 160Q56 182 76 196L82 190Q66 178 68 160Z"), svg("rect", { class: "b-frame", x: 46, y: 147, width: 36, height: 13, rx: 6.5 }), svg("rect", { class: "b-hide", x: 48.4, y: 147.4, width: 31.2, height: 8.6, rx: 4.3, fill: "url(#b-hide)" }))),
      shape("b-frame", "M72 178H194Q206 178 205 192Q204 212 190 212H76Q62 212 61 192Q60 178 72 178Z"), shape("b-hide", "M74 175H192Q202 175 201 190Q200 206.6 188 206.6H78Q66 206.6 65 190Q64 175 74 175Z", { fill: "url(#b-hide)" }), shape("b-stitch", "M71 198Q73 203 80 203H186Q193 203 195 198"),
    ];
  }

  // ---- and in tide: a thick slab of sea glass on two stacks of limestone, each worn to a waist where the tide reaches it, and a scallop behind it. `fan`: one of `n` ribs, from its hinge at x y to `r`, its middle
  // `way` degrees from straight up. Each rib is lit on the side towards the light, and ends round.
  function fan(x, y, r, half, n, { from = 0, bulge = 0.06 } = {}) {
    const each = (2 * half) / n, on = (deg, by) => `${(x + by * Math.sin(rad(deg))).toFixed(1)} ${(y - by * Math.cos(rad(deg))).toFixed(1)}`, reach = (deg) => r * (1 - 0.1 * (deg / half) ** 2), ribs = Array.from({ length: n }, (_, i) => -half + i * each);
    const edge = ribs.map((a) => `Q${on(a + each / 2, reach(a + each / 2) * (1 + bulge))} ${on(a + each, reach(a + each))}`).join("");
    const side = (lit) => ribs.map((a) => { const [p, q] = lit ? [a, a + each * 0.46] : [a + each * 0.62, a + each]; return `M${on(p, from)}L${on(p, reach(p))}Q${on((p + q) / 2, reach((p + q) / 2) * (1 + bulge * 0.45))} ${on(q, reach(q) * (1 + bulge * 0.42))}L${on(q, from)}Z`; }).join("");
    const growth = (k) => `M${on(-half, reach(half) * k)}${ribs.map((a) => `Q${on(a + each / 2, reach(a + each / 2) * k * (1 + bulge))} ${on(a + each, reach(a + each) * k)}`).join("")}`;
    return { whole: `M${on(-half, from)}L${on(-half, reach(half))}${edge}L${on(half, from)}Z`, lit: side(true), dark: side(false), growth };
  }
  const stops = (...list) => list.map(([offset, cls, opacity]) => svg("stop", { offset, class: cls, ...(opacity !== undefined && { "stop-opacity": opacity }) }));
  const shell = (one, id, lines) => [shape("t-shell-edge", one.whole), shape(id, one.whole), shape("t-rib-dark", one.dark), shape("t-rib-lit", one.lit), shape("t-growth", lines.map(one.growth).join(""))];
  function glassDesk() {
    const top = "M62 65.5H337Q350 65.5 356 72L371.4 90Q377.6 98 368 99.4Q199.5 105.6 31 99.4Q21.4 98 27.6 90L43 72Q49 65.5 62 65.5Z", side = "M24.9 94Q21.4 98.4 23.8 103Q26.4 108 34.6 108.8Q199.5 115.4 364.4 108.8Q372.6 108 375.2 103Q377.6 98.4 374.1 94Q373.6 98.7 368 99.4Q199.5 105.6 31 99.4Q25.4 98.7 24.9 94Z";
    const stack = "M36.4 106C60 109.6 98 111 131 111.6C113 115 99.6 121 92.4 130.4C87.2 137.4 85.4 143.6 88.6 150C91.6 155.4 97 158.6 98.4 163.4Q99 167.6 91.6 168.2Q66 170.4 44.6 168Q36.6 167 37.8 161.6C40 154.4 47.4 148.6 48 140C48.4 130 40.4 119 36.4 106Z";
    const beds = ["M30 114.6Q66 121.4 120 115", "M30 123Q60 129.6 106 122.4", "M34 132.4Q66 136.6 98 131", "M40 141.4Q66 144.4 94 141", "M34 150.4Q66 154.6 98 150"], flip = { transform: "translate(399 0) scale(-1 1)" };
    const leg = (i) => svg("g", i ? flip : {}, shape("t-stone-drop", "M34 166.4Q66 160 102 166.4Q110 172 92 173.6Q66 176 42 173.4Q26 171.6 34 166.4Z"), shape("t-stone-edge", stack), shape(`t-stone s${i}`, stack),
      svg("g", { "clip-path": "url(#t-stack)" }, shape("t-beds", beds.join("")), shape("t-beds lit", beds.join(""), { transform: "translate(0 1.3)" }), shape("t-damp", "M30 153Q40 149.6 52 152.4T76 151.4T104 153.4V174H30Z"), shape("t-salt", "M30 153Q40 149.6 52 152.4T76 151.4T104 153.4"), shape("t-eaves", "M20 104Q199.5 117 379 104V112Q199.5 126 20 112Z")));
    const glaze = "M66.1 67.4Q69.6 64.4 73.4 67T80.8 66.6T89.1 66.2L88.5 76.6Q88 82.4 81.8 82.4H73.4Q67.2 82.4 66.7 76.6Z", bottle = "M310.6 79.6V60.4C310.6 53 317.8 52.4 317.8 46V40.4H326.2V46C326.2 52.4 333.4 53 333.4 60.4V79.6Q333.4 83 330 83H314Q310.6 83 310.6 79.6Z";
    return [
      svg("defs", {}, svg("clipPath", { id: "t-stack" }, shape("", stack)), svg("clipPath", { id: "t-slab" }, shape("", top)), ...[0, 1].map((i) => svg("linearGradient", { id: `t-stone${i}`, x1: i, y1: 0, x2: 1 - i, y2: 0.3 }, ...[[0, "t-st0"], [0.45, "t-st1"], [1, "t-st2"]].map(([offset, cls]) => svg("stop", { offset, class: cls })))),
        svg("linearGradient", { id: "t-slab-top", x1: 0, y1: 0, x2: 0.9, y2: 1 }, ...[[0, "t-g0"], [0.4, "t-g1"], [0.72, "t-g2"], [1, "t-g1"]].map(([offset, cls]) => svg("stop", { offset, class: cls }))), svg("linearGradient", { id: "t-slab-side", gradientUnits: "userSpaceOnUse", x1: 0, y1: 98, x2: 0, y2: 114 }, ...[[0, "t-g0"], [0.32, "t-g3"], [0.72, "t-g4"], [1, "t-g2"]].map(([offset, cls]) => svg("stop", { offset, class: cls })))),
      leg(0), leg(1),
      // the slab: its thick side is where the colour is, as in any glass, and light gathers along its lower edge
      shape("t-slab-edge", side), shape("t-slab-side", side), shape("t-gather", "M28 105.6Q32 108 40 108.4Q199.5 114 359 108.4Q367 108 371 105.6"), shape("t-slab-rim", top), shape("t-slab-top", top),
      svg("g", { "clip-path": "url(#t-slab)" }, shape("t-bend", "M20 92C70 84 96 99 150 92S240 84 292 93S352 88 384 84M30 80C74 73 104 84 148 78S236 71 290 79S340 76 372 71"), shape("t-slab-far", "M44 66.4H356")), shape("t-slab-lit", "M29 97.6Q32 98.6 38 98.9Q199.5 104.6 361 98.9Q367 98.6 370 97.6"),
      // a stoneware mug with a wave of glaze, and a letter in a bottle: what goes out from here, and what comes in
      svg("ellipse", { class: "t-cast", cx: 82, cy: 83, rx: 16, ry: 3.8 }), shape("t-loop", "M88 60.4Q98.6 58.6 97.8 66.4T87.4 74.2"), shape("t-loop lit", "M88 60.4Q98.6 58.6 97.8 66.4T87.4 74.2"), shape("t-clay", "M65.6 56H89.6L88.5 76.6Q88 82.4 81.8 82.4H73.4Q67.2 82.4 66.7 76.6Z"), shape("t-glaze", glaze), shape("t-glaze-hi", "M66.1 67.4Q69.6 64.4 73.4 67T80.8 66.6T89.1 66.2"), shape("t-shine", "M69.4 59V75"), svg("ellipse", { class: "t-clay", cx: 77.6, cy: 56, rx: 12, ry: 2.9 }), svg("ellipse", { class: "b-tea", cx: 77.6, cy: 56.4, rx: 10, ry: 2 }),
      svg("ellipse", { class: "t-cast", cx: 326, cy: 83.2, rx: 17, ry: 3.6 }), shape("t-letter", "M316.4 79.4L319.6 57.4Q323 54.6 327 56.6L325.6 80Q320.6 82 316.4 79.4Z"), shape("t-letter-line", "M319.8 58Q323.2 60 326.8 57.4M317.8 69.6Q322 71.6 326.2 69.8"), shape("t-bottle", bottle), shape("t-shine", "M313.8 77V61.4Q314 57.6 317 55.4"), shape("t-shine thin", "M330.6 76V64"), shape("t-cork", "M318.6 41V36.4Q322 35 325.4 36.4V41Z"), shape("t-bottle-lip", "M317.2 41.4H326.8"),
    ];
  }
  function shellChair() {
    const back = fan(133, 204, 146, 47, 11, { from: 12, bulge: 0.05 });
    return [
      svg("defs", {}, svg("linearGradient", { id: "t-throne", x1: 0.05, y1: 0, x2: 0.95, y2: 1 }, ...stops([0, "t-n0"], [0.34, "t-n1"], [0.66, "t-n2"], [1, "t-n3"]))),
      svg("ellipse", { class: "t-cast", cx: 137, cy: 257, rx: 66, ry: 7 }),
      shape("t-stem", "M119 200H147L143 226Q143 240 176 249Q186 256 133 258.6Q80 256 90 249Q123 240 123 226Z"), shape("t-stem-lit", "M126 206L129 228Q128 241 102 250"),
      ...shell(back, "t-throne", [0.56, 0.74, 0.9]),
      shape("t-seat", "M72 182Q133 172 194 182Q205 190 197 204Q188 213 133 213T69 204Q61 190 72 182Z"), shape("t-seat-lit", "M74 185Q133 176 192 185"),
    ];
  }

  // ---- fan's dial: two circles with air between them. The inner one is the supervisor's own, and the outer one is the state's: while they
  // are at work an arc goes round on it. It is solid out to there, so a line that is drawn aside comes out from under its edge.
  const HOOP = 264;
  function fanDial() {
    const dial = part(SPAN, SPAN, "fn-dial");
    dial.sweep = part(276, SPAN, "fn-sweep", shape("fn-sweep-arc", `M${polar(HOOP, -56)}A${HOOP} ${HOOP} 0 0 1 ${polar(HOOP, 0)}`), circle("fn-sweep-dot", 3.2, { cx: 0, cy: -HOOP }));
    dial.append(part(300, SPAN, "fn-base",
      svg("defs", {}, radial("fn-aura", 186, [[0.1, "fn-disc", 1], [1, "fn-disc", 0]], { cy: -24 }), radial("fn-halo", HOOP, [[0.86, "fn-mood", 0], [0.955, "fn-mood", 0.2], [1, "fn-mood", 0]])),
      circle("fn-ground", HOOP), circle("", 220, { fill: "url(#fn-aura)" }), circle("fn-glow", HOOP, { fill: "url(#fn-halo)" }),
      circle("fn-state-ring", HOOP), ...[0, 90, 180, 270].map((deg) => { const [cx, cy] = polar(248, deg).split(" "); return circle("fn-quad", 1.5, { cx, cy }); }),
      circle("fn-main-ring", 232), circle("fn-inner-hair", 227.5)), dial.sweep);
    return dial;
  }
  // What keeps the arc going: at work it goes round, and otherwise it stands where it is, unseen.
  function fanPacing({ sweep }) {
    let goes = null;
    const halt = () => { if (goes?.playState === "running") goes.pause?.(); }, drop = () => { goes?.cancel(); goes = null; };
    return {
      halt, drop,
      keep(works, still, resting) {
        if (typeof sweep.animate !== "function" || still) return drop();
        if (resting || !works) return halt();
        goes ||= sweep.animate([{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }], { duration: 14000, iterations: Infinity });
        if (goes.playState === "paused") goes.play?.();
      },
    };
  }

  // ---- what the supervisor sits at in fan, whatever the host: a plain desk on two legs, with a mat for the laptop, a cup and a lamp, and
  // an office chair. In the same boxes as the bridge and the strap chair, and as large, so whoever sits there and every laptop fit as well.
  const slope = (id, stops, [x1, y1, x2, y2]) => svg("linearGradient", { id, x1, y1, x2, y2 }, ...stops.map(([offset, cls]) => svg("stop", { offset, class: cls })));
  const dot = (cls, cx, cy, rx, ry) => svg("ellipse", { class: cls, cx, cy, rx, ry });
  function fanDesk() {
    const pair = (side) => [-1, 1].map((way) => side((v) => (way < 0 ? v : 399 - v).toFixed(1))).join("");
    return [
      svg("defs", {}, slope("fn-pad", [[0, "fn-p0"], [1, "fn-p1"]], [0, 0, 1, 1]), radial("fn-bulb", 18, [[0, "fn-light", 0.5], [0.55, "fn-light", 0.16], [1, "fn-light", 0]], { cx: 322, cy: 61 })),
      dot("fn-cast", 54.5, 178, 13.5, 2.6), dot("fn-cast", 344.5, 178, 13.5, 2.6),
      shape("fn-leg", pair((x) => `M${x(37)} 102Q${x(42)} 138 ${x(48)} 172.5Q${x(49)} 177.2 ${x(53.5)} 177.2H${x(57.5)}Q${x(61)} 177.2 ${x(60)} 172.5Q${x(56)} 138 ${x(53)} 103.6Z`)),
      shape("fn-ferrule", pair((x) => `M${x(47.2)} 167.2H${x(59.4)}L${x(60)} 172.5Q${x(61)} 177.2 ${x(57.5)} 177.2H${x(53.5)}Q${x(49)} 177.2 ${x(48)} 172.5Z`)),
      // the plate: its front, its top, and the light along its far and near edge
      shape("fn-apron", "M25.6 95.8Q199.5 104 373.4 95.8V105.6Q199.5 113.6 25.6 105.6Z"),
      shape("fn-top", "M52 65.5H347Q353 65.5 356.2 69.4L374 92.2Q377.2 97 371 97.8Q199.5 103.6 28 97.8Q21.8 97 25 92.2L42.8 69.4Q46 65.5 52 65.5Z"),
      shape("fn-top-hi", "M53 66.5H346"), shape("fn-brink", "M28 97Q199.5 103 371 97"),
      shape("fn-pad", "M136 68H263Q265.5 68 266.5 70L274 93Q274.8 95.8 271.2 95.8H127.8Q124.2 95.8 125 93L132.5 70Q133.5 68 136 68Z"),
      // the cup
      dot("fn-cast", 80, 82.6, 13.5, 3.3), shape("fn-mug-handle", "M88 62Q96.5 61 96 67.6T87.4 74.2"), shape("fn-mug", "M68 57.5H88.6L87.8 77.6Q87.5 82 82.8 82H73.8Q69.1 82 68.8 77.6Z"),
      dot("fn-mug-lip", 78.3, 57.5, 10.3, 2.5), dot("fn-coffee", 78.3, 57.9, 8.5, 1.8),
      // the lamp, and its light
      dot("fn-cast", 322, 82.8, 16.5, 3.8), circle("", 18, { cx: 322, cy: 61, fill: "url(#fn-bulb)" }),
      shape("fn-lamp-base", "M309.5 78.5V81A12.5 3.2 0 0 0 334.5 81V78.5Z"), dot("fn-lamp-top", 322, 78.5, 12.5, 3),
      shape("fn-lamp-stem", "M322 78.5V56.5"), shape("fn-lamp-shade", "M308 56.8A14 13.5 0 0 1 336 56.8Z"), shape("fn-lamp-hi", "M312.5 50.8A10.5 10.2 0 0 1 321.5 45.4"),
    ];
  }
  function fanChair() {
    // one arm of its base, from the column to a castor at x y; the one that points here is straight
    const limb = (x, y, w) => {
      const way = Math.sign(x - 133), near = y > 250;
      return way ? `M133 ${near ? 228 : 227}Q${133 + way * 34} ${y - 18} ${x + way * 2} ${y - 6}V${y + 0.5}Q${133 + way * 32} ${y - 9} 133 ${near ? 239 : 235.5}Z` : `M${133 - w} 228L${133 - w * 0.8} ${y + 0.5}H${133 + w * 0.8}L${133 + w} 228Z`;
    };
    const foot = (cls, x, y, w, r) => [shape(cls, limb(x, y, w)), dot("fn-castor", x, y + r * 0.6, r * 0.85, r)];
    return [
      svg("defs", {}, slope("fn-seat", [[0, "fn-c0"], [0.55, "fn-c1"], [1, "fn-c2"]], [0.1, 0, 0.9, 1])),
      dot("fn-cast", 135, 259.6, 70, 5.5),
      ...[98, 168].flatMap((x) => foot("fn-limb far", x, 244.6, 3.8, 3.8)), ...[[73, 252], [193, 252], [133, 257]].flatMap(([x, y]) => foot("fn-limb", x, y, 4.4, 5.2)),
      shape("fn-limb", "M126.5 206H139.5V218H137.5V231Q137.5 235.5 133 235.5T128.5 231V218H126.5Z"),
      // its back
      shape("fn-chair-frame", "M84 176C63 158 58 123 67 98C75 76.5 102 70.6 133 70.6S191 76.5 199 98C208 123 203 158 182 176Z"),
      shape("fn-chair-pad", "M91 169.5C73.5 153.5 69.5 124 76.8 102.5C83 84.5 106 79 133 79S183 84.5 189.2 102.5C196.5 124 192.5 153.5 175 169.5Z"),
      shape("fn-chair-seam", "M110 83Q104 123 108 168M156 83Q162 123 158 168"),
      // its arms
      ...[{}, { transform: "translate(266 0) scale(-1 1)" }].map((side) => svg("g", side, shape("fn-limb", "M60 160Q57 181 76 195L81.5 189.5Q66.5 178 68 160Z"), svg("rect", { class: "fn-chair-arm", x: 47, y: 147.5, width: 34, height: 11.5, rx: 5.7 }))),
      // and its seat
      shape("fn-chair-frame", "M72 178H194Q205 178 204 192Q203 211 190 211H76Q63 211 62 192Q61 178 72 178Z"),
      shape("fn-chair-pad", "M74.5 175.5H191.5Q201 175.5 200 190Q199 206 188 206H78Q67 206 66 190Q65 175.5 74.5 175.5Z"),
    ];
  }

  // ---- a look: `plate` is what the supervisor's dial has on it; `tell` sets that to the time and says in how many ms it has to be
  // told again; `mini` is the sign of whoever is at work beside text, and `live` what is added to it where it moves. `desk` and `table`
  // are what people sit at, and `chair` is the supervisor's.
  const LOOKS = {
    // A desk is a bridge on two turned pillars at either end, as plates have always stood apart; a meeting's table is the bridge over a rack.
    clockwork: {
      plate: movement,
      // The hands are told when the minute has changed, and the movement every second it goes.
      tell(dial, now, still) {
        const at = OfficeGears.hands(now), { plate } = dial;
        for (const name of ["hour", "minute"]) for (const node of dial.querySelectorAll(`.${name}`)) setAttr(node, "transform", `rotate(${at[name]})`);
        cover(plate, dial.parentNode);
        dial.pacing ||= pacing(plate);
        const goes = dial.pacing.keep(now, dial.parentNode?.dataset?.mood === "working", root.hasAttribute("data-still"), still);
        return goes ? 1000 - (now % 1000) : Math.min(10000, MINUTE - (now % MINUTE));
      },
      mini: () => [ring(4.7), svg("path", { class: "teeth", d: strokes(12, 5.2, 7.1) })],
      chair: strapChair,
      desk({ lip, foot, far }, boss) {
        if (boss) return bridgeDesk();
        // the plate: striped from back to front, its edge bevelled all round and polished, its front face in satin
        const N = 11, back = (i) => 42 + (314 / N) * i, near = (i) => 17.5 + (363 / N) * i, face = lip - 1;
        const stripes = Array.from({ length: N }, (_, i) => `M${back(i).toFixed(1)} 72.6H${(back(i) + 13).toFixed(1)}L${(near(i) + 15).toFixed(1)} 93.6H${near(i).toFixed(1)}Z`);
        const pillar = (x, top, bottom, k) => { const y = (v) => (top + (bottom - top) * v).toFixed(1), side = (way) => (w) => (x + way * w * k).toFixed(1), l = side(-1), r = side(1);
          return `M${l(7.4)} ${y(0)}H${r(7.4)}V${y(0.06)}Q${r(7)} ${y(0.11)} ${r(4)} ${y(0.13)}Q${r(2.6)} ${y(0.24)} ${r(3)} ${y(0.33)}Q${r(7.2)} ${y(0.44)} ${r(6)} ${y(0.57)}Q${r(4.2)} ${y(0.64)} ${r(2.8)} ${y(0.68)}H${r(5)}V${y(0.73)}H${r(3)}Q${r(2.8)} ${y(0.84)} ${r(4)} ${y(0.9)}H${r(8)}V${y(1)}H${l(8)}V${y(0.9)}H${l(4)}Q${l(2.8)} ${y(0.84)} ${l(3)} ${y(0.73)}H${l(5)}V${y(0.68)}H${l(2.8)}Q${l(4.2)} ${y(0.64)} ${l(6)} ${y(0.57)}Q${l(7.2)} ${y(0.44)} ${l(3)} ${y(0.33)}Q${l(2.6)} ${y(0.24)} ${l(4)} ${y(0.13)}Q${l(7)} ${y(0.11)} ${l(7.4)} ${y(0.06)}Z`; };
        const shine = (x, top, bottom, k) => `M${x - 2 * k} ${top + (bottom - top) * 0.14}V${top + (bottom - top) * 0.3}M${x - 3.2 * k} ${top + (bottom - top) * 0.4}V${top + (bottom - top) * 0.56}M${x - 2 * k} ${top + (bottom - top) * 0.75}V${top + (bottom - top) * 0.88}`;
        const heads = [30.6, 367.4], y = 89.6, rx = 4.2; // of its two screws
        return [
          line("pillar far", both((x) => pillar(x(47), lip - 2, far, 0.66))), line("pillar", both((x) => pillar(x(25), lip - 2, foot, 1))), line("pillar-shine", shine(25, lip, foot, 1), shine(373, lip, foot, 1)),
          line("plate-edge", TOP, front(lip)), line("plate-top", TOP), line("plate-stripe", ...stripes), line("plate-lit", "M40 72.2H358"), line("plate-bevel", "M13.4 95.4H384.6L386 98.6H12Z"),
          line("plate-face", `M12 98.6H386V${face - 2}Q386 ${face} 384 ${face}H14Q12 ${face} 12 ${face - 2}Z`), line("plate-line", `M15 ${face - 2.6}H383`),
          line("sunk", ...heads.map((x) => oval(x, y, rx + 1.8, (rx + 1.8) * 0.46))), line("screw", ...heads.map((x) => oval(x, y, rx, rx * 0.46))), line("slot", ...heads.map((x) => `M${x - rx * 0.72} ${y + 0.9}L${x + rx * 0.72} ${y - 0.9}`)),
        ];
      },
      table({ R, lip, out, end }) {
        const inset = 0.8 / R, deep = lip - R, n = Math.round((2 * end * R) / 15), each = (2 * end) / n;
        const wedge = (i) => { const a = -end + i * each, b = a + each * 0.46; return `M${on(R + 2.4, a)}L${on(R + 2.4, b)}L${on(lip - 1.6, b)}L${on(lip - 1.6, a)}Z`; };
        const r = Math.min(4, deep * 0.18), at = R + deep * 0.5, a = end - (r + 5.5) / at, [x, y] = [at * Math.sin(a), at * Math.cos(a)];
        const head = (way) => svg("g", { transform: `translate(${(way * x).toFixed(1)} ${y.toFixed(1)})` }, svg("circle", { class: "sunk", r: r + 1.5 }), svg("circle", { class: "screw", r }), svg("path", { class: "slot", d: `M${-r * 0.8} 0H${r * 0.8}`, transform: `rotate(${way * 35})` }));
        return [line("plate-edge", arc(R + 0.8, end - inset), back(out - 0.8, end - inset)), line("plate-top", arc(R + 1.6, end - 2 * inset), back(lip, end - 2 * inset)), line("plate-stripe", ...Array.from({ length: n }, (_, i) => wedge(i))), line("plate-lit", arc(R + 2, end - 2 * inset)),
          line("board", arc(lip, end - 2 * inset), back(out - 1.6, end - 2 * inset)), line("plate-bevel-line", arc(lip, end - 2 * inset)), line("plate-line", arc(out - 3.4, end - 5 / out)), head(-1), head(1)];
      },
    },
    tide: {
      plate: island,
      tell(dial, now, still) {
        const at = tonight(now.getTime()), { plate } = dial;
        if (dial.moon !== at) { // as much of it is dark as there is tonight
          dial.moon = at;
          setAttr(plate.querySelector(".td-moon-dark"), "d", at ? round(MOONSIZE) + lit(at / MOONS, MOONSIZE) : round(MOONSIZE));
        }
        cover(plate, dial.parentNode);
        dial.pacing ||= tides(plate);
        dial.pacing.keep(dial.parentNode?.dataset?.mood === "working", root.hasAttribute("data-still"), still, plate.room.map((much) => much * (0.8 + 0.2 * Math.abs(Math.cos((2 * Math.PI * at) / MOONS)))));
        return 600000;
      },
      mini: () => [ring(1.7, "dot"), ring(4.4, "held h0"), ring(7.1, "held h1")],
      live: () => [0, 1 / 2].map((i) => { const node = layer("wave"); node.style.setProperty("--i", String(i)); return node; }),
      chair: shellChair,
      // Where the tide stops: sand, the water that has come up it as far as its foam, and piles that stand in it, wet below.
      desk({ lip, foot, far }, boss) {
        if (boss) return glassDesk();
        const water = surf(12, 6, row(22.4, 375.6, 86.4));
        return [
          line("pile far", both((x) => `M${x(40)} ${lip - 2}H${x(52)}V${far - 2}Q${x(46)} ${far + 1} ${x(40)} ${far - 2}Z`)), line("pile", both((x) => `M${x(16)} ${lip - 2}H${x(34)}V${foot - 3}Q${x(25)} ${foot + 1.4} ${x(16)} ${foot - 3}Z`)),
          line("soaked", both((x) => `M${x(40.8)} ${far - 18}Q${x(46)} ${far - 15} ${x(51.2)} ${far - 18}V${far - 2.6}Q${x(46)} ${far} ${x(40.8)} ${far - 2.6}ZM${x(16.8)} ${foot - 29}Q${x(25)} ${foot - 24} ${x(33.2)} ${foot - 29}V${foot - 3.4}Q${x(25)} ${foot + 0.4} ${x(16.8)} ${foot - 3.4}Z`)),
          line("sand", TOP), line("sea", water, "L385.4 95.6H12.6Z"),
          line("board", both((x) => `M${x(34)} ${lip}H${x(104)}Q${x(94)} ${lip + 9} ${x(84)} ${lip + 3}Q${x(78)} ${lip + 15} ${x(64)} ${lip + 9}Q${x(58)} ${lip + 23} ${x(44)} ${lip + 17}Q${x(42)} ${lip + 27} ${x(34)} ${lip + 29}Z`), front(lip)),
          line("grain", surf(9, 3.4, row(33, 365, 77.6)), both((x) => `M${x(22)} ${lip + 6}V${foot - 38}M${x(28.4)} ${lip + 14}V${foot - 34}`)), line("foam", water, "M13.6 97.2H384.4", both((x) => `M${x(16.8)} ${foot - 29}Q${x(25)} ${foot - 24} ${x(33.2)} ${foot - 29}`)),
        ];
      },
      table({ R, lip, out, end }) {
        const deep = lip - R, along = (v) => (x, up) => on(R + v * deep - up, (2 * x - 1) * end), waves = (v, wide) => Math.round((2 * end * (R + v * deep)) / wide), water = surf(waves(0.66, 25), 0.44 * deep, along(0.66));
        return [line("sand", arc(R, end), back(lip, end)), line("grain", surf(waves(0.3, 41), 0.22 * deep, along(0.3))), line("sea", water, back(lip, end)), line("board", arc(lip, end), back(out, end)), line("foam", water, arc(lip, end)), line("brink", arc(R + 0.6, end - 0.8 / R), back(out - 0.6, end - 0.8 / R))];
      },
    },
    fan: {
      plate: fanDial,
      tell(dial, now, still) {
        dial.pacing ||= fanPacing(dial.plate);
        dial.pacing.keep(dial.parentNode?.dataset?.mood === "working", root.hasAttribute("data-still"), still);
        return 600000; // it has no time to tell
      },
      mini: () => [svg("path", { class: "fn-mini-track", d: "M0-5.8A5.8 5.8 0 1 1-.01-5.8Z" }), svg("path", { class: "fn-mini-arc", d: "M0-5.8A5.8 5.8 0 1 1-5.8 0" })],
      chair: fanChair,
      desk({ lip, foot, far }, boss) {
        if (boss) return fanDesk();
        const leg = (x0, bottom, w) => `M${(x0 - w).toFixed(1)} ${lip - 2}H${(x0 + w).toFixed(1)}L${(x0 + w * 0.72).toFixed(1)} ${bottom}H${(x0 - w * 0.72).toFixed(1)}Z`;
        return [
          line("fn-leg far", both((x) => leg(x(47), far, 3.8))), line("fn-leg", both((x) => leg(x(26), foot, 5.2))),
          line("fn-apron", front(lip - 1)), line("fn-top", TOP), line("fn-top-hi", "M40.5 72.1H357.5"), line("fn-brink", "M13.5 96H384.5"),
        ];
      },
      table({ R, lip, out, end }) {
        const to = end - 0.8 / R; // its edge is within it
        return [
          line("fn-table-top", arc(R + 0.8, to), back(lip, to)), line("board", arc(lip, to), back(out - 0.8, to)),
          line("fn-table-edge", arc(R + 0.8, to), back(out - 0.8, to)), line("fn-table-lip", arc(lip, to)),
        ];
      },
    },
  };
  const theme = () => (Object.hasOwn(LOOKS, root.dataset.officeTheme || "") ? root.dataset.officeTheme : "clockwork");

  // ---- the signs' clock. It stands still while the page does, so one that is drawn anew goes on where it was.
  const ROUND = 60000; // ms: whole laps of either sign
  let lost = 0, since = 0;
  const time = () => globalThis.performance?.now?.() || 0;
  const resting = () => root.classList.contains("paused") || root.classList.contains("blurred");
  const phase = (node) => node.style.setProperty("--t", `${-Math.round(((since || time()) - lost) % ROUND)}ms`);
  const rest = () => {
    OfficeGears.hold(resting());
    if (resting()) since ||= time();
    else if (since) { lost += time() - since; since = 0; }
    tell();
  };
  const still = () => {
    const on = Boolean(globalThis.ANAppearance?.uiReducedMotion?.matches);
    if (on === root.hasAttribute("data-still")) return;
    root.toggleAttribute("data-still", on);
    OfficeGears.refresh();
    tell();
  };

  // ---- the dial. It goes by the wall clock and not by its own count, so whatever happened meanwhile, a sleep, another time
  // zone, an hour more or less in spring, is right again the next time it is told. Nothing runs while the page is out of
  // sight, and it is told the time before it is seen again. While the page is only at rest it can still be read, so the
  // second hand stops and the others go on, as with less motion.
  let clock = null, ticking = 0;
  function tell() {
    clearTimeout(ticking);
    ticking = 0;
    if (!clock?.isConnected || root.classList.contains("paused") || clock.unseen) return void clock?.pacing?.halt(true);
    ticking = setTimeout(tell, LOOKS[clock.theme].tell(clock, new Date(), root.hasAttribute("data-still") || resting()));
  }
  // Out of sight nothing turns.
  const sight = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting) phase(target);
      target.toggleAttribute("data-unseen", !isIntersecting);
    }
  }, { rootMargin: "60px" }) : null;

  // ---- what the supervisor wears: the dial of the theme, the same in every state.
  const layer = (cls, ...kids) => {
    const node = document.createElement("i");
    node.className = cls;
    node.setAttribute("aria-hidden", "true");
    node.append(...kids);
    return node;
  };
  function wear(host) {
    if (host.lookTrim?.theme === theme()) return;
    const art = LOOKS[theme()], plate = art.plate();
    strip(host);
    clock = host.lookTrim = layer("trim", plate);
    Object.assign(clock, { theme: theme(), plate });
    host.append(clock);
    tell();
    watched?.observe(host, { attributes: true, attributeFilter: ["data-mood", "aria-label"] }); // the label has the model
    seen?.observe(clock);
    for (const text of host.querySelectorAll(".label > *, .arc-meta text")) sized?.observe(text);
  }
  // Text of another length or size, and the glass is cut anew before it is seen.
  const sized = typeof ResizeObserver === "function" ? new ResizeObserver(() => { if (!clock?.plate?.fit) return; cover(clock.plate, clock.parentNode); if (clock.plate.room) tell(); }) : null;
  // What the supervisor is at sets the pace of the movement, and out of sight it stands.
  const watched = typeof MutationObserver === "function" ? new MutationObserver(tell) : null;
  const seen = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => { for (const { target, isIntersecting } of entries) if (target.unseen !== !isIntersecting) { target.unseen = !isIntersecting; if (target === clock) tell(); } }) : null;
  // Takes it off again.
  function strip(host) {
    if (!host.lookTrim) return;
    clearTimeout(ticking);
    host.lookTrim.pacing?.drop();
    seen?.unobserve(host.lookTrim);
    watched?.disconnect();
    sized?.disconnect();
    if (clock === host.lookTrim) clock = null;
    host.lookTrim.remove();
    host.lookTrim = null;
  }

  // Draws what someone sits at, or the table of a meeting, once for each theme and measure of it.
  const DESK = { lip: 107, foot: 174, far: 152 }, BOSS = { lip: 111, foot: 178, far: 157 };
  function draw(node, key, make) {
    if (node.lookKey === key) return;
    node.lookKey = key;
    node.replaceChildren(...make(LOOKS[theme()]));
  }
  // Given the supervisor's `chair` as well, it draws that too.
  const desk = (node, boss = false, chair = null) => {
    draw(node, `${theme()}|${boss}`, (art) => art.desk(boss ? BOSS : DESK, boss));
    if (chair) draw(chair, theme(), (art) => art.chair());
  };
  const table = (node, plan) => draw(node, `${theme()}|${plan.key}`, (art) => art.table({ R: plan.R, lip: plan.R + plan.cut.lip, out: plan.R + plan.cut.deep, end: plan.end }));

  // ---- the small sign of a state, the same everywhere beside text: each has a form of its own, not only a colour.
  const SIGNS = {
    ask: () => [svg("circle", { class: "solid", r: 7 }), svg("path", { class: "ink", d: "M-2.1-1.7a2.2 2.2 0 1 1 3.3 1.9C.4.7 0 1.1 0 1.9M0 4.3v.1" })],
    bad: () => [svg("path", { class: "solid", d: "M0-7.5L7.5 0L0 7.5L-7.5 0Z" }), svg("path", { class: "ink", d: "M0-3.5V.7M0 3.2v.1" })],
    done: () => [svg("circle", { r: 5.8 }), svg("path", { d: "M-2.5.2L-.7 2L2.6-1.7" })],
    off: () => [svg("circle", { r: 5.8, "stroke-dasharray": "2.3 2.26" })],
    lock: () => [svg("rect", { x: -5, y: -1.2, width: 10, height: 7.4, rx: 1.6 }), svg("path", { d: "M-2.9-1.2V-3.4a2.9 2.9 0 0 1 5.8 0V-1.2" })], // only some may read it
  };
  // `turns`: that of whoever is at work animates (the gear turns in clockwork, water goes out in tide, the ring in fan); it stands still wherever it only explains.
  // Beside the linear view it is of no theme: whoever is at work has a dot, and nothing moves.
  const FLAT = { mini: () => [svg("circle", { class: "dot", r: 4.4 })] };
  function sign(node, tone, turns = node.signTurns) {
    const flat = typeof linearOffice === "function" && linearOffice(), art = flat ? FLAT : LOOKS[theme()], on = Boolean(turns && tone === "run" && !flat), key = `${flat ? "flat" : theme()}|${tone}|${on}`;
    node.signTurns = turns;
    if (on !== node.hasAttribute("data-live")) {
      node.toggleAttribute("data-live", on);
      if (on) { phase(node); sight?.observe(node); }
      else { sight?.unobserve(node); node.removeAttribute("data-unseen"); }
    }
    if (node.signKey === key) return node;
    node.signKey = key;
    node.classList.add("sign");
    setAttr(node, "data-tone", tone);
    setAttr(node, "aria-hidden", "true");
    node.replaceChildren(svg("svg", { viewBox: "-8 -8 16 16" }, ...(tone === "run" ? art.mini() : (SIGNS[tone] || SIGNS.off)())), ...((on && art.live?.()) || []));
    return node;
  }

  const resign = () => { for (const node of document.querySelectorAll(".sign")) if (node.signKey) sign(node, node.getAttribute("data-tone")); };

  // Another look: everyone changes at once, whatever they are doing.
  let worn = theme();
  listen("agentnave:preferences", () => {
    const other = worn !== theme();
    if (other) { // first, as whoever is to stand still does so in the theme that is there by now
      worn = theme();
      OfficeGears.recut();
      if (clock?.isConnected) wear(clock.parentNode);
      resign();
    }
    still();
    if (other && state.chat) renderAll(state.chat);
  });
  if (typeof MutationObserver === "function") new MutationObserver(rest).observe(root, { attributes: true, attributeFilter: ["class"] });
  globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.addEventListener?.("change", still);
  still();
  return { theme, wear, strip, desk, table, sign, resign, tell, moon };
})();

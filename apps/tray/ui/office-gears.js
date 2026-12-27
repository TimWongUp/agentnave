"use strict";
// Clockwork's gears. Whoever answers to the supervisor is a large wheel and a lead's members are small ones around it. A
// meeting sits at a sector gear: the part of a very large wheel that is a table's width, rocked to and fro by a pinion. All
// have teeth of one size, so any two mesh. The supervisor drives every large wheel and every pinion by a chain, and what is
// said between them rides on a link of it. The supervisor's own dial shows the time.
// First what is only geometry, in px of the canvas and radians clockwise from +x; then what turns them.
globalThis.OfficeGears = (() => {
  const TAU = 2 * Math.PI, clamp = (v, low, high) => Math.min(Math.max(v, low), high);
  // ---- one wheel. M: the module, px of diameter to a tooth. Large and small are cut alike: short teeth on a rim that is
  // deeper than they are high.
  const M = 5, UP = 0.65 * M, DOWN = 0.8 * M, RIM = 10.5, FLANK = (20 * Math.PI) / 180, PLAY = 0.9; // above and below the pitch circle; the angle they press at; the air between two flanks
  const INK = 2, SOFT = 1; // the width of the outline, which lies inside the tooth; how much of a tooth's corners is rounded off
  const TEETH = { lead: 61, member: 20, pinion: 16 };
  const FACE = 80; // a member's face inside the outer-only small wheel (root dia 92px -> ~4px uniform margin)
  const OUT = UP + DOWN + 3; // how far a wheel at rest stands back from the mesh: a tooth's height, and seen to be apart
  const wheel = (z) => ({ z, pitch: (M * z) / 2, tip: (M * z) / 2 + UP, root: (M * z) / 2 - DOWN, step: TAU / z });
  const inv = (a) => Math.tan(a) - a;
  // Half the angle a tooth takes up at radius r. `inset`: that much of it all round is left to the outline.
  function tooth(z, r, inset = 0) {
    const { pitch } = wheel(z), base = pitch * Math.cos(FLANK);
    return ((Math.PI * M) / 2 - PLAY) / (2 * pitch) + inv(FLANK) - inv(Math.acos(Math.min(1, base / r))) - inset / base;
  }
  // The way over one tooth at angle `a`, up one flank and down the other. It begins and ends at the radius it stands on.
  const spot = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
  function over(z, a, inset) {
    const { pitch, tip, root } = wheel(z), low = root - inset, high = tip - inset, foot = Math.max(low, pitch * Math.cos(FLANK));
    const up = [low, foot, (foot + high) / 2, high - SOFT].map((r) => [r, tooth(z, r, inset)]), end = tooth(z, high, inset);
    const side = (points, way) => points.map(([r, by]) => `L${spot(r, a + way * by)}`).join(""), bend = (way, to) => `Q${spot(high, a + way * end)} ${to}`;
    return `${side(up, -1)}${bend(-1, spot(high, a - end + SOFT / high))}L${spot(high, a + end - SOFT / high)}${bend(1, spot(...((r) => [r, a + tooth(z, r, inset)])(high - SOFT)))}${side(up.toReversed(), 1)}`;
  }
  // Outer toothed perimeter alone (no inner hole): used for layer-3 member gears, meeting pinions, and "+N" gears.
  function outerOutline(z, inset = INK / 2) {
    const { root, step } = wheel(z), low = root - inset, half = tooth(z, low, inset), arc = (a) => `A${low} ${low} 0 0 1 ${spot(low, a)}`;
    const teeth = Array.from({ length: z }, (_, i) => `${i ? arc(i * step - half) : ""}${over(z, i * step, inset)}`).join("");
    return `M${spot(low, -half)}${teeth}${arc(-half)}Z`;
  }
  // The outline, a tooth at angle 0 first. The middle is cut out, so a rim is left (layer-2 large gears).
  function outline(z, inset = INK / 2) {
    const { root } = wheel(z), hole = root - RIM;
    return `${outerOutline(z, inset)}M${hole} 0A${hole} ${hole} 0 1 0 ${-hole} 0A${hole} ${hole} 0 1 0 ${hole} 0Z`;
  }

  // Part of a wheel's rim, pointing down: the teeth up to `half` an angle either side of there.
  function sector(z, half, inset = INK / 2) {
    const { root, step } = wheel(z), low = root - inset, hole = root - RIM, down = Math.PI / 2, n = Math.floor(half / step - 0.5), foot = tooth(z, low, inset);
    const teeth = Array.from({ length: 2 * n + 1 }, (_, i) => { const a = down + (i - n) * step; return `A${low} ${low} 0 0 1 ${spot(low, a - foot)}${over(z, a, inset)}`; }).join("");
    return `M${spot(hole, down - half)}L${spot(low, down - half)}${teeth}A${low} ${low} 0 0 1 ${spot(low, down + half)}L${spot(hole, down + half)}A${hole} ${hole} 0 0 0 ${spot(hole, down - half)}Z`;
  }

  // ---- how they turn. Everything that runs is on one clock (ms): a large wheel has turned by drive(t), and a small one at
  // angle `at` around it, their middles a pitch radius of each apart, the other way and as much faster as it has fewer
  // teeth, set so that a gap of its meets each tooth.
  const TURN = 60000;
  const drive = (t) => (TAU * t) / TURN;
  const mesh = (z, Z, at, t) => at + Math.PI - Math.PI / z + ((at - drive(t)) * Z) / z;

  // ---- the chain from the supervisor to a large wheel, over a sprocket behind either plate: one run goes out, the other comes
  // back, both the same way round as the wheels. `u`: the size of the text, which it keeps to, so it is as fine as that at any
  // distance. A link goes by in LAP while the wheel turns; for a message the whole chain runs on by a whole number of links
  // in RUSH, a wheel's ratchet lets it, so afterwards it lies as before.
  const LINK = 5, APART = 6.4, LAP = 2400, RUSH = 1700;
  // `long`: from middle to middle; `from`, `to`: how far around either middle a plate hides it. `out` and `back` are where a
  // link sets off for the other end, and `way` is how far it goes: from under one plate to under the other.
  function chain({ long, from, to, u }) {
    const step = LINK * u, way = step * Math.ceil(Math.max(0, long - from - to) / step + 3);
    return { step, apart: APART * u, way, out: from - step, back: long - to + step };
  }
  const pace = (step) => (t) => (step * t) / LAP;

  // ---- who stands where. As ChatSwarm.fan and round: `cells` the angles of the small wheels, `parts` the round parts
  // neighbours keep clear of, `more` where the others are counted, `edge` the large wheel's own.
  const between = (Z, gap) => 2 * Math.asin(Math.min(1, (wheel(TEETH.member).tip + gap / 2) / apart(Z)));
  const apart = (Z) => wheel(Z).pitch + wheel(TEETH.member).pitch;
  const COUNT = Math.ceil(wheel(TEETH.pinion).tip); // outer radius of the "+N" outline gear (z=16, matches member tooth module)
  function team(n, more = false) {
    const Z = TEETH.lead, { tip } = wheel(Z), small = wheel(TEETH.member).tip, far = apart(Z), step = between(Z, n < 4 ? 18 : n < 6 ? 11 : 5), parts = [[0, 0, 0, 0, tip]];
    if (!n) {
      if (!more) return { Z, cells: [], parts, more: null, half: 0, edge: tip };
      const r = Math.max(far, tip + COUNT + 4);
      parts.push([r, 0, 0, 0, COUNT + 2]);
      return { Z, cells: [], parts, more: [0, r], half: COUNT / r, edge: tip };
    }
    // The "+N" gear stands on the same orbit as the member gears, clear of the last member whether meshed or resting.
    const r = Math.max(far, tip + COUNT + 4), clear = small + COUNT + 4, tail = more ? Math.max(...[far, far + OUT].map((d) => Math.acos(clamp((d * d + r * r - clear * clear) / (2 * d * r), -1, 1)))) : 0;
    const cells = Array.from({ length: n }, (_, i) => (i - (n - 1) / 2) * step), wide = cells[n - 1] + Math.asin(small / far);
    const count = tail ? [cells[n - 1] + tail, r] : null;
    for (const side of count ? [1, -1] : [1]) { // the row runs either way, so with a number at its end both are kept clear
      for (const a of cells) for (const d of [far, far + OUT]) parts.push([d * Math.cos(a), side * d * Math.sin(a), 0, 0, small]);
      if (count) parts.push([r * Math.cos(count[0]), side * r * Math.sin(count[0]), 0, 0, COUNT + 2]);
    }
    return { Z, cells, parts, more: count, half: count ? Math.max(wide, count[0] + COUNT / r) : wide, edge: tip };
  }
  // A meeting: figures side by side behind a curved table that rolls to and fro on a small wheel, always right under its
  // middle. The table is a piece of a very large wheel whose own middle is above it, so it goes round that, and whoever sits
  // at it goes with it. In px from that middle: `seats` where each figure meets the table and at which angle from straight
  // down, `more` where the others are counted, at the table's right end, `title` where what it is about stands within the
  // curve, and `pin` the small wheel. `parts` is all of it wherever it swings, so nothing on the canvas ever makes way for it.
  const TABLE = { seat: 148, deep: 96, near: 560, bend: 0.95, over: 0.6, head: 96, say: 40, line: 38, pad: 8 };
  const CROWD_AT = 5, CROWD_SEATS = 3; // from so many on it is a crowd, and so many of one are seen
  const SWING = (4 * Math.PI) / 180, ROCK = 7000; // how far it goes either way, and how long to and fro takes
  function table(span, count, crowd) {
    const Z = Math.round((2 / M) * (Math.max(TABLE.near, ((span - 1) * TABLE.seat) / TABLE.bend) + TABLE.deep + RIM + DOWN - 2)), z = TEETH.pinion;
    const { pitch, tip, root, step } = wheel(Z), R = root - RIM - TABLE.deep + 2, each = TABLE.seat / R, last = ((span - 1) / 2) * each, end = last + TABLE.over * each, half = end + step / 4;
    const on = (r, a) => ({ a, x: r * Math.sin(a), y: r * Math.cos(a) });
    const seats = Array.from({ length: count }, (_, i) => on(R, (i - (count - 1) / 2) * each));
    const more = crowd ? { ...on(R + 28, end + (COUNT + 6) / (R + 28)), r: COUNT } : null;
    // Over whatever is said, however far that swings up.
    const title = { w: 2 * Math.max(170, end * R - 10), lines: !crowd && span > 3 ? 2 : 1, y: (R - TABLE.head - TABLE.say + 10) * Math.cos(last + SWING) - 10 - TABLE.pad };
    title.h = (title.lines + 1) * TABLE.line;
    const pin = [0, pitch + wheel(z).pitch], parts = [[0, title.y - title.h / 2, title.w / 2 + 4, title.h / 2, 0], [...pin, 0, 0, wheel(z).tip + 2.5]];
    const swept = (r, to, wide) => { const n = Math.ceil((2 * to * r) / (0.8 * wide)); for (let i = 0; i <= n; i++) { const { x, y } = on(r, to * ((2 * i) / n - 1)); parts.push([x, y, 0, 0, wide]); } };
    swept((tip + R) / 2, half + SWING, (tip - R) / 2);
    for (const to of [-1, 1]) for (const r of [tip - 10, R + 10]) { const { x, y } = on(r, to * (half + SWING - 10 / r)); parts.push([x, y, 0, 0, 10]); } // round shapes leave its corners out
    for (const up of [0.25, 0.75]) swept(R - up * (TABLE.head + TABLE.say), last + SWING, 62);
    if (more) for (const by of [-SWING, 0, SWING]) { const { x, y } = on(R + 28, more.a + by); parts.push([x, y, 0, 0, COUNT + 4]); }
    return { Z, z, R, end, half, pin, seats, more, title, parts, crowd, key: crowd ? "crowd" : String(span) };
  }
  // Up to CROWD_SEATS people keep the room that as many with a number beside them take, so whoever joins moves nobody and
  // makes nothing on the canvas smaller.
  const meeting = (n) => {
    const plan = table(Math.max(1, n), Math.max(1, n), false);
    if (!n) return { ...plan, key: "0" }; // nobody to keep it for
    return n > CROWD_SEATS ? plan : { ...plan, own: plan.parts, parts: [plan.parts[0], ...table(CROWD_SEATS, CROWD_SEATS, true).parts] };
  };
  const sayPitch = (() => { const [a, b] = meeting(2).seats, { R } = meeting(2); return (R - TABLE.head - 17) * (Math.sin(b.a) - Math.sin(a.a)); })(); // how far apart what two neighbours say is
  // For CROWD_AT or more there is always the same table, with CROWD_SEATS places and a number at its right end.
  const crowdTable = (shown) => table(CROWD_SEATS, clamp(Number(shown) || 1, 1, CROWD_SEATS), true);

  // Where the pointer is on a meeting, in one piece: all of the table as far as it swings, everyone at it with what they say,
  // the title over them, the pinion, and at the table's end where the others are counted. What lies in the corners between
  // these is the meeting's as well, or the pointer would change there for a few pixels. All of it winds one way round.
  function zone({ Z, z, R, half, pin, more, title }) {
    const { tip } = wheel(Z), near = R - TABLE.head - TABLE.say, far = tip + 1, small = Math.ceil(wheel(z).tip + 1), from = -half - SWING, to = more ? more.a + SWING : -from;
    const xy = (x, y) => `${x.toFixed(1)} ${y.toFixed(1)}`, on = (r, a, [x, y] = [0, 0]) => xy(x + r * Math.sin(a), y + r * Math.cos(a)), round = (r, x, y) => `M${xy(x + r, y)}a${r} ${r} 0 1 1 ${-2 * r} 0a${r} ${r} 0 1 1 ${2 * r} 0Z`;
    const w = title.w / 2, over = `M${xy(-w, title.y - title.h - 14)}H${w.toFixed(1)}V${R.toFixed(1)}H${(-w).toFixed(1)}Z`;
    // Straight across from the head at one end to that at the other: the hollow between them and the title is no gap either.
    const table = `M${on(near, from)}L${on(near, to)}L${on(far, to)}A${far} ${far} 0 0 1 ${on(far, from)}Z`;
    // The two lines that touch both the rim and the pinion, as far as the table goes.
    const mid = Math.atan2(...pin), lean = Math.acos((far - small) / Math.hypot(...pin)), [a, b] = [Math.max(from, mid - lean), Math.min(to, mid + lean)];
    const neck = `M${on(far, a)}L${on(near, mid)}L${on(far, b)}L${on(small, b, pin)}L${on(0, 0, pin)}L${on(small, a, pin)}Z`;
    const count = more ? [-SWING, 0, SWING].map((by) => { const r = Math.hypot(more.x, more.y), x = r * Math.sin(more.a + by), y = r * Math.cos(more.a + by); return `${round(COUNT + 2, x, y)}M${xy(0, y - COUNT - 2)}H${x.toFixed(1)}V${y.toFixed(1)}H0Z`; }).join("") : "";
    return over + table + neck + round(small, ...pin) + count;
  }

  // ---- what turns them. A wheel is in one of two states, on the clock or at rest, and `at(t)` says where it is at any time:
  // its angle, how far it stands back, its place around the large one, and whether its teeth are between the other's.
  const root = document.documentElement, FIND = 420, SLIP = 300; // ms: to find the clock or lose its speed; to go in or out of the mesh
  const smooth = (x) => { const v = clamp(x, 0, 1); return v * v * (3 - 2 * v); };
  // From one angle and speed to another in `span`.
  const glide = (a, va, b, vb, span) => (t) => {
    const x = clamp(t / span, 0, 1), y = x * x, w = y * x;
    return (2 * w - 3 * y + 1) * a + (w - 2 * y + x) * span * va + (3 * y - 2 * w) * b + (w - y) * span * vb;
  };
  const speed = (at, t) => (at(t + 1).a - at(t - 1).a) / 2;
  // The table's angle, from level. It rolls on the small wheel without slipping: where they touch both go as far, so the small
  // one turns by as much more as it has fewer teeth, the other way, a gap of its own at each tooth.
  const rock = (t) => SWING * Math.sin((TAU * t) / ROCK);
  const pinion = ({ z, Z }, a) => 1.5 * Math.PI - Math.PI / z - (a * Z) / z;

  // ---- the dial: how far each hand has gone round at a time of the day. The hour hand creeps on with the minutes.
  const hands = (time) => {
    const h = time.getHours() % 12, m = time.getMinutes(), s = time.getSeconds();
    return { hour: 30 * h + m / 2, minute: 6 * m, second: 6 * s };
  };
  // From wherever it is into step with `beat` at `from` + FIND: there is always a tooth within half a tooth's way.
  function find(at, beat, from, step) {
    const { a } = at(from), v = speed(at, from), end = beat(from + FIND), w = (beat(from + FIND + 1) - beat(from + FIND - 1)) / 2;
    const target = end - step * Math.round((end - a - ((v + w) / 2) * FIND) / step), run = glide(a, v, target, w, FIND);
    return (t) => (t < from + FIND ? run(t - from) : target + beat(t) - end);
  }
  // Loses its speed from `from` on, and stays.
  function lose(a, v, from) {
    const run = glide(a, v, a + (v * FIND) / 2, 0, FIND);
    return (t) => run(t - from);
  }

  // The page's clock stands still while the page does (`hold`), and every run is tied to it, so what runs never falls out of step.
  const timeline = () => document.timeline?.currentTime ?? 0;
  let origin = 0, held = null;
  const now = () => held ?? timeline() - origin;
  const runs = new Set();
  const tie = (one) => {
    if (held === null && !one.unseen) one.run.startTime = origin + one.from;
    else { one.run.pause?.(); one.run.currentTime = now() - one.from; }
  };
  function play(node, frames, timing, from) {
    // WebKit shows the first frame again within the last moments of a run that ends, so each stays at its end until it is dropped.
    const one = { run: node.animate(frames, timing.iterations ? timing : { fill: "forwards", ...timing }), from, unseen: false }, over = () => drop(one);
    runs.add(one);
    one.run.finished?.then(over, over);
    tie(one);
    return one;
  }
  function hold(on) {
    if (on === (held !== null)) return;
    if (on) held = now();
    else { origin = timeline() - held; held = null; }
    for (const one of runs) tie(one);
  }
  const drop = (one) => { if (one) { runs.delete(one); one.run.cancel(); } };
  const sight = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (target.bench) target.bench.unseen = !isIntersecting;
      for (const loop of target.belt?.loops || target.bench?.parts.map((part) => part.loop) || [target.gear?.loop]) if (loop) { loop.unseen = !isIntersecting; tie(loop); }
    }
  }, { rootMargin: "60px" }) : null;

  const sv = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    node.append(...kids);
    return node;
  };
  const turned = (a) => `rotate(${((a * 360) / TAU).toFixed(3)}deg)`;
  const shapes = new Map(), outerShapes = new Map();
  const shape = (z) => {
    if (!shapes.has(z)) shapes.set(z, outline(z));
    return shapes.get(z);
  };
  const outerShape = (z) => {
    if (!outerShapes.has(z)) outerShapes.set(z, outerOutline(z));
    return outerShapes.get(z);
  };
  // What a table is made of: clockwork cuts teeth into its edge and into the wheel under it. Tide has the same two circles as
  // plain lines that touch, with water between the wood and the line, and a glint in the drop, so that it is seen to roll.
  const wet = () => root.dataset.officeTheme === "tide";
  const bow = (r, half) => `M${(-r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}A${r.toFixed(2)} ${r.toFixed(2)} 0 0 0 ${(r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}`;
  function edge({ Z, half }) {
    if (!wet()) return [sv("svg", {}, sv("path", { d: sector(Z, half) }))];
    const { pitch, root } = wheel(Z), near = root - RIM + 3, far = pitch - INK / 2;
    const line = (cls, r, i = 0) => { const svg = sv("svg", { class: cls }, sv("path", { d: bow(r, half) })); svg.style.setProperty("--i", i); svg.style.setProperty("--far", (far / near).toFixed(5)); return svg; };
    const bed = line("shore bed", (near + far) / 2 - 3); // what is under the water: no line shows through it
    bed.style.setProperty("--wide", `${(far - near + 6).toFixed(1)}px`);
    return [bed, line("shore", far), line("shore still", (near + far) / 2), ...[0, 1 / 2].map((i) => line("shore wave", near, i))];
  }
  function roller({ z }) {
    if (!wet()) return [sv("svg", {}, sv("path", { d: outerShape(z) }), sv("circle", { class: "arbor", r: 5 }))];
    const r = wheel(z).pitch - INK / 2, glint = 0.72 * r, at = (a) => `${(glint * Math.cos(a)).toFixed(2)} ${(glint * Math.sin(a)).toFixed(2)}`;
    return [sv("svg", {}, sv("circle", { class: "drop", r }), sv("path", { class: "glint", d: `M${at(-2.7)}A${glint.toFixed(2)} ${glint.toFixed(2)} 0 0 1 ${at(-1.9)}` }), sv("circle", { class: "arbor", r: 5 }))];
  }
  const hosts = new Set(); // whoever has a wheel, or is a meeting's table
  // The wheel around someone: only it turns, never who stands in it. Layer-3 small wheels draw an outer-only
  // contour over solid canvas fill so enlarged faces read cleanly without inner rim clutter.
  function put(host, z, small) {
    if (host.gear?.z === z && host.gear.small === small) return host.gear;
    bare(host);
    const b = document.createElement("b"), el = document.createElement("i"), side = 2 * Math.ceil(wheel(z).tip + 1);
    const pathAttrs = small ? { d: outerShape(z) } : { d: shape(z), "fill-rule": "evenodd" };
    b.append(sv("svg", { viewBox: `${-side / 2} ${-side / 2} ${side} ${side}` }, sv("path", pathAttrs)));
    el.className = small ? "gear gear-outline" : "gear";
    el.setAttribute("aria-hidden", "true");
    Object.assign(el.style, { width: `${side}px`, height: `${side}px`, margin: `${-side / 2}px 0 0 ${-side / 2}px` });
    el.append(b);
    host.append(el);
    hosts.add(host);
    return (host.gear = { el, b, z, small, on: null, th: null, at: null, loop: null, way: [] });
  }
  // What the "+N" overflow count stands in: a wheel in clockwork, a circle in tide (office-look.css shows the one or the other).
  function moreGear(host, on) {
    if (!host) return;
    let node = host.querySelector?.(".gear-more") || null;
    if (!on) { node?.remove(); return; }
    if (node) return;
    const z = TEETH.pinion, side = 2 * Math.ceil(wheel(z).tip + 1);
    node = document.createElement("i");
    node.className = "gear gear-outline gear-more";
    node.setAttribute("aria-hidden", "true");
    Object.assign(node.style, { width: `${side}px`, height: `${side}px`, margin: `${-side / 2}px 0 0 ${-side / 2}px` });
    node.append(sv("svg", { viewBox: `${-side / 2} ${-side / 2} ${side} ${side}` }, sv("path", { d: outerShape(z) }), sv("circle", { r: wheel(z).pitch })));
    host.append(node);
  }
  function bare(host) {
    const gear = host.gear;
    if (!gear) return;
    stop(gear, host);
    gear.el.remove();
    host.gear = null;
    hosts.delete(host);
    host.style.transform = "";
  }
  function stop(gear, host) {
    for (const one of [gear.loop, ...gear.way]) drop(one);
    if (gear.loop) sight?.unobserve(host);
    gear.loop = null;
    gear.way = [];
  }
  const still = () => root.hasAttribute("data-still");
  // Where a small wheel's middle is, from its place in the mesh at angle `th`.
  const off = ({ far, th }, at) => { const r = far + at.out; return `translate(${(r * Math.cos(at.th) - far * Math.cos(th)).toFixed(2)}px, ${(r * Math.sin(at.th) - far * Math.sin(th)).toFixed(2)}px)`; };
  // Has the wheel do what `at` says from `from` on: `span` ms of it frame by frame, and then the loop, or nothing.
  function run(host, gear, from, span, beat) {
    stop(gear, host);
    const lasts = gear.at(from + span + 1), rest = gear.on ? beat(0) : lasts.a;
    gear.b.style.transform = turned(rest);
    if (gear.small) host.style.transform = lasts.out ? off(gear, lasts) : "";
    if (still() || typeof gear.b.animate !== "function") return;
    if (gear.on) {
      const lap = gear.small ? (-TURN * gear.z) / gear.Z : TURN;
      gear.loop = play(gear.b, [{ transform: turned(rest) }, { transform: turned(rest + Math.sign(lap) * TAU) }], { duration: Math.abs(lap), iterations: Infinity }, 0);
      sight?.observe(host);
    }
    if (!span) return;
    const n = Math.ceil(span / 24), all = Array.from({ length: n + 1 }, (_, i) => gear.at(from + (i / n) * span)), timing = { duration: span };
    gear.way = [play(gear.b, all.map(({ a }) => ({ transform: turned(a) })), timing, from)];
    if (gear.small) gear.way.push(play(host, all.map((at) => ({ transform: off(gear, at) })), timing, from));
  }

  // Puts a wheel on `host` and one on each of `small` around it ({ host, th, on }), and turns them. Asked again and
  // again, it only touches what has changed: whoever goes to work finds the clock first and then goes into the mesh, whoever
  // stops comes out of it and then stands still, and whoever gets another place rolls there. `turn`: which way the whole
  // points. `calm`: they are there at once.
  function set(host, { Z, on, turn = 0, small = [], calm = false }) {
    const t = now(), big = put(host, Z, false), first = calm || still() || held !== null, swung = big.turn === undefined ? 0 : near(turn - big.turn);
    const leaving = small.some(({ host: one, on: runs }) => !runs && one.gear?.on && one.gear.at(t).mesh);
    big.turn = turn;
    if (big.on !== on) {
      const before = big.at, beat = drive, quick = first || !before;
      big.on = on;
      if (on) { const a = quick ? beat : find(before, beat, t, wheel(Z).step); big.at = (time) => ({ a: a(time) }); }
      else if (quick) { const a = before && !still() ? before(t).a : 0; big.at = () => ({ a }); }
      else { const from = t + (leaving ? SLIP : 0), a = lose(before(from).a, speed(before, from), from); big.at = (time) => (time < from ? before(time) : { a: a(time) }); }
      run(host, big, t, quick ? 0 : FIND + SLIP, beat);
    }
    // How far each has to roll. Somebody new comes in beside whoever stands next to them, so the two never touch.
    const roll = small.map(({ host: one, th }) => { const was = !first && one.gear?.small && one.gear.Z === Z && one.gear.at?.(t); return was ? swung + near(th - swung - was.th) : null; });
    const beside = (i) => { for (let by = 1; by < roll.length; by++) for (const j of [i - by, i + by]) if (roll[j] != null) return roll[j]; return 0; };
    small.forEach(({ host: one, th, on: runs }, i) => {
      const gear = put(one, TEETH.member, true);
      if (gear.on === runs && gear.th === th && gear.Z === Z) return;
      const before = gear.Z === Z ? gear.at : null, was = before?.(t), way = roll[i] ?? beside(i), quick = first || (!was && !runs && !way);
      const beat = (time, at = th) => mesh(TEETH.member, Z, at, time);
      // Whoever is on the way to the same place goes on, in step with the others.
      const place = quick ? () => th : was && gear.th === th && !swung ? gear.place : (time) => th - way * (1 - smooth((time - t) / (FIND + SLIP)));
      Object.assign(gear, { on: runs, th, Z, place, far: apart(Z) });
      if (quick) {
        const a = runs ? beat : was && !still() ? () => was.a : () => beat(0);
        gear.at = (time) => ({ a: a(time), out: runs ? 0 : OUT, th, mesh: runs });
      } else if (runs && was?.mesh) gear.at = (time) => ({ a: beat(time, place(time)), out: was.out * (1 - smooth((time - t) / SLIP)), th: place(time), mesh: true });
      else if (runs) {
        // Not yet in it: somebody new starts out turned as they will be.
        const start = before || (() => ({ a: beat(t), out: OUT })), out = start(t).out, a = find(start, (time) => beat(time, place(time)), t, wheel(TEETH.member).step);
        gear.at = (time) => ({ a: a(time), out: (out + (OUT - out) * smooth((time - t) / FIND)) * (1 - smooth((time - t - FIND) / SLIP)), th: place(time), mesh: time >= t + FIND });
      } else if (!was) gear.at = (time) => ({ a: beat(0), out: OUT, th: place(time), mesh: false });
      else {
        const free = t + (was.mesh ? SLIP : 0), rolls = (time) => (was.mesh ? { a: beat(time, place(time)) } : before(time)), a = lose(rolls(free).a, speed(rolls, free), free);
        gear.at = (time) => ({ a: time < free ? rolls(time).a : a(time), out: was.out + (OUT - was.out) * smooth((time - t) / SLIP), th: place(time), mesh: was.mesh && time < free });
      }
      run(one, gear, t, quick ? 0 : FIND + SLIP, beat);
    });
  }
  const near = (a) => a - TAU * Math.round(a / TAU);

  // ---- a meeting's table: its edge and the wheel under it on `host`, whose middle is where the curve's is. The edge, and with it
  // `scene`, where the wood is and everyone sits, goes round that middle; the small wheel turns against it; and what has to be
  // read stays level (`leveled`). `plan`: as from meeting(). It rocks while someone is answering; when nobody is any more it
  // comes back to level, and it sets out from there, or from wherever it has got to.
  const leveled = (scene) => [...scene.querySelectorAll(".say, .seat-more > span")];
  function bench(host, plan, { on, scene, calm = false }) {
    const t = now(), quick = calm || still() || held !== null;
    const last = host.bench?.plan.key !== plan.key ? host.bench : null; // another table takes over where that one is on its way
    if (last) clear(host);
    if (!host.bench) {
      const part = (cls, turn) => { const el = document.createElement("i"), b = document.createElement("b"); el.className = cls; el.setAttribute("aria-hidden", "true"); el.append(b); host.append(el); return { el, b, turn }; };
      const rack = part("rack", (a) => a), pin = part("pinion", (a) => pinion(plan, a));
      Object.assign(pin.el.style, { left: `${plan.pin[0].toFixed(1)}px`, top: `${plan.pin[1].toFixed(1)}px` });
      hosts.add(host);
      host.bench = { plan, scene, on: null, at: last?.at || (() => ({ a: 0 })), since: 0, from: 0, span: 0, parts: [rack, pin, { b: scene, turn: (a) => a }] };
      scene.bench = host.bench;
      sight?.observe(scene);
    }
    const own = host.bench, before = own.at;
    if (own.wet !== wet()) { own.wet = wet(); own.parts[0].b.replaceChildren(...edge(plan)); own.parts[1].b.replaceChildren(...roller(plan)); }
    if (own.on === on) return level(host);
    own.on = on;
    own.from = t;
    if (on) {
      // By a clock of its own, which stands where the table is and on its way.
      const { a } = before(t), v = speed(before, t), at = Math.asin(clamp(a / SWING, -1, 1)), span = quick ? 0 : 2 * FIND;
      own.since = quick ? 0 : t - ((v < -1e-9 ? Math.PI - at : at) / TAU) * ROCK;
      const beat = (time) => rock(time - own.since), run = glide(a, v, beat(t + span), (beat(t + span + 1) - beat(t + span - 1)) / 2, span || 1);
      own.span = span;
      own.at = (time) => ({ a: time < t + span ? run(time - t) : beat(time) });
    } else {
      const run = glide(before(t).a, speed(before, t), 0, 0, SETTLE);
      own.span = quick ? 0 : SETTLE;
      own.at = (time) => ({ a: quick ? 0 : run(time - t) });
    }
    swing(host);
  }
  const SETTLE = 1800; // ms to come back to level
  function swing(host) {
    const own = host.bench;
    for (const part of own.parts) halfway(part);
    level(host, true);
    for (const part of own.parts) sets(own, part);
  }
  // Has one part do what the table does, from the start of its present move on, wherever in that it is by now.
  function sets(own, part) {
    const { from, span, on, since } = own, { b, turn } = part, frames = (n, at) => Array.from({ length: n + 1 }, (_, i) => ({ transform: turned(turn(at(i / n))) }));
    b.style.transform = turned(turn(0));
    if (still() || typeof b.animate !== "function") return;
    if (on) part.loop = play(b, frames(48, (x) => rock(x * ROCK)), { duration: ROCK, iterations: Infinity }, since);
    if (on && own.unseen) { part.loop.unseen = true; tie(part.loop); }
    if (span && now() < from + span) part.way = play(b, frames(Math.ceil(span / 24), (x) => own.at(from + x * span).a), { duration: span }, from);
  }
  const halfway = (part) => { drop(part.loop); drop(part.way); part.loop = part.way = null; };
  // Whoever comes to the table or leaves it has what they say kept level from the first moment on.
  function level(host, anew = false) {
    const own = host?.bench;
    if (!own) return;
    const there = new Set(leveled(own.scene)), gone = own.parts.filter(({ flat, b }) => flat && !there.has(b));
    for (const part of gone) halfway(part);
    own.parts = own.parts.filter((part) => !gone.includes(part));
    for (const { b } of own.parts) there.delete(b);
    for (const b of there) { const part = { b, flat: true, turn: (a) => -a }; own.parts.push(part); if (!anew) sets(own, part); }
  }
  function clear(host) {
    if (!host.bench) return;
    const { scene } = host.bench;
    sight?.unobserve(scene);
    scene.bench = null;
    for (const part of host.bench.parts) { halfway(part); part.el ? part.el.remove() : (part.b.style.transform = ""); }
    host.bench = null;
    hosts.delete(host);
  }
  // Takes the gears off whoever is not within `world`, or off everyone. Whoever was taken out of the page still has theirs, and
  // what turns them would go on for good.
  function prune(world = null, wheels = true) {
    for (const host of [...hosts]) {
      const gone = !world?.contains(host);
      if (gone || !wheels) bare(host);
      if (gone) clear(host);
    }
  }

  // ---- the chain in motion. `node` lies along the way from the supervisor's middle to the wheel's. Each run is a strip of links
  // whose ends are behind the plates: `b` takes it on by one link again and again, `i` around that by a message's whole way. For
  // that the strips are longer and cut off at both middles; a cut across a turned layer costs a surface of its own on every
  // frame, so there is none while the chain only walks.
  const belts = new Set();
  const strip = (kids) => { const i = document.createElement("i"), b = document.createElement("b"); b.append(sv("svg", {}, ...kids)); i.append(b); return i; };
  // `on`: the wheel turns, and so the chain runs. `long` may change while it does; the links stay where they are.
  function belt(node, { long, from, to, u, on, calm = false, enter = false }) {
    const t = now(), first = calm || still() || held !== null;
    let own = node.belt;
    if (own && own.u !== u) { slack(node); own = null; }
    if (!own) {
      const lines = () => ["pins", "links"].map((name) => sv("path", { class: name }));
      own = node.belt = { u, on: null, base: 0, at: null, loops: [], way: [], rides: new Set(), free: 0, runs: [strip(lines()), strip(lines())] };
      own.runs.forEach((run, i) => { run.className = i ? "comes" : "goes"; });
      const box = document.createElement("i");
      box.className = "chain";
      box.append(...own.runs);
      node.replaceChildren(box);
      node.lookKey = "";
      own.box = box;
      belts.add(node);
    }
    const plan = chain({ long, from, to, u }), { step, apart } = plan;
    if (own.long !== long || own.to !== to) {
      // It hangs on the wheel: when that gets another place, what lies on the chain keeps its own.
      const by = own.long === undefined ? 0 : long - own.long;
      own.base += by;
      for (const ride of own.rides) ride.node.style.left = `${(ride.x += by).toFixed(2)}px`;
      Object.assign(own, { long, from, to, plan });
      Object.assign(own.box.style, { width: `${long}px`, height: `${(apart + step).toFixed(2)}px`, marginTop: `${(-(apart + step) / 2).toFixed(2)}px` });
      lay(own);
    }
    if (own.on === on) return;
    const beat = pace(step), before = own.at, quick = first || (!before && !(enter && on));
    own.on = on;
    if (on) { const start = before || (() => ({ a: 0 })), a = quick ? beat : find(start, beat, t, step); own.at = (time) => ({ a: a(time) }); }
    else if (quick) { const a = before && !still() ? before(t).a : 0; own.at = () => ({ a }); }
    else { const a = lose(before(t).a, speed(before, t), t); own.at = (time) => ({ a: a(time) }); }
    walk(node, t, quick ? 0 : FIND);
  }
  // Draws both strips, as long as they have to be now.
  function lay(own) {
    const { step, way } = own.plan, more = own.rides.size ? way : 0, dash = 0.3 * step;
    const start = -more - 2 * step + (own.base - step * Math.floor(own.base / step)), d = `M${(start - dash / 2).toFixed(2)} 0h${(Math.ceil((own.long + 2 * more) / step + 4) * step).toFixed(2)}`;
    own.box.classList.toggle("hurries", Boolean(more));
    for (const run of own.runs) {
      const [pins, links] = run.querySelectorAll("path");
      pins.setAttribute("d", d);
      links.setAttribute("d", d);
      links.setAttribute("stroke-dasharray", `${dash.toFixed(3)} ${(step - dash).toFixed(3)}`);
    }
  }
  const along = (x) => `translateX(${x.toFixed(2)}px)`;
  const halt = (own, node) => { for (const one of [...own.loops, ...own.way]) drop(one); if (own.loops.length) sight?.unobserve(node); own.loops = []; own.way = []; };
  function walk(node, from, span) {
    const own = node.belt, { step } = own.plan, part = (a) => a - step * Math.floor(a / step);
    halt(own, node);
    own.runs.forEach((run, i) => {
      const b = run.children[0], way = i ? -1 : 1, rest = own.on ? 0 : part(own.at(from + span + 1).a);
      b.style.transform = along(way * rest);
      if (still() || typeof b.animate !== "function") return;
      if (own.on) own.loops.push(play(b, [{ transform: along(0) }, { transform: along(way * step) }], { duration: LAP, iterations: Infinity }, 0));
      if (!span) return;
      const n = Math.ceil(span / 24), a = own.at(from).a, whole = a - part(a);
      own.way.push(play(b, Array.from({ length: n + 1 }, (_, k) => ({ transform: along(way * (own.at(from + (k / n) * span).a - whole)) })), { duration: span }, from));
    });
    if (own.loops.length) sight?.observe(node);
    for (const ride of own.rides) { drop(ride.run); carry(own, ride); }
  }
  // A link that carries something goes on with the chain's own slow walk, never back by a link as the loop does.
  function carry(own, ride) {
    const n = Math.ceil(RUSH / 50), a = own.at(ride.t).a;
    ride.run = play(ride.node, Array.from({ length: n + 1 }, (_, k) => ({ opacity: 1, transform: along((ride.back ? -1 : 1) * (own.at(ride.t + (k / n) * RUSH).a - a)) })), { duration: RUSH }, ride.t);
  }
  // Takes `kind` to the wheel, or back from it: one link of the chain has its colour (two, for a word in between), and the
  // chain hurries on until that link is there. The next message waits for its turn.
  function send(node, kind, back, delay = 0) {
    const own = node.belt;
    if (!own?.at || still() || held !== null || typeof node.animate !== "function") return;
    const t = Math.max(now() + delay, own.free), { step, way, out, back: home } = own.plan, sign = back ? -1 : 1, off = own.base + sign * own.at(t).a;
    // The link nearest to where one sets off, and never one that is in sight there.
    const x = off + step * (back ? Math.ceil((home - off) / step) : Math.floor((out - off) / step));
    const mark = document.createElement("b"), ride = { node: mark, x, t, back, run: null };
    mark.className = `ride ride-${kind}`;
    mark.style.left = `${x.toFixed(2)}px`;
    own.free = t + RUSH;
    own.runs[back ? 1 : 0].append(mark);
    own.rides.add(ride);
    if (own.rides.size === 1) lay(own);
    carry(own, ride);
    const rush = own.runs.map((run, i) => play(run, [{ transform: along(0) }, { transform: along(i ? -way : way) }], { duration: RUSH, easing: "cubic-bezier(.35, 0, .65, 1)" }, t));
    ride.over = () => { if (own.rides.delete(ride)) for (const one of [ride.run, ...rush]) drop(one); mark.remove(); if (!own.rides.size) lay(own); };
    rush[0].run.finished?.then(ride.over, ride.over);
  }
  // Takes the chain off.
  function slack(node) {
    const own = node.belt;
    if (!own) return;
    halt(own, node);
    for (const ride of [...own.rides]) ride.over();
    own.box.remove();
    belts.delete(node);
    node.belt = null;
  }

  // Motion was turned off or on again: everyone stands where the clock began, in the mesh, or runs.
  function refresh() {
    for (const node of belts) {
      const own = node.belt;
      if (still()) for (const ride of [...own.rides]) ride.over();
      if (own.on) own.at = ((beat) => (t) => ({ a: beat(t) }))(pace(own.plan.step));
      walk(node, now(), 0);
    }
    for (const el of document.querySelectorAll(".rack")) {
      const host = el.parentNode, own = host.bench;
      if (!own) continue;
      Object.assign(own, { from: now(), span: 0, at: own.on ? (t) => ({ a: rock(t - own.since) }) : () => ({ a: 0 }) });
      swing(host);
    }
    for (const el of document.querySelectorAll(".gear")) {
      const host = el.parentNode, gear = host.gear;
      if (gear) run(host, gear, now(), 0, gear.small ? (time) => mesh(gear.z, gear.Z, gear.th, time) : drive);
    }
  }
  // Shared 5+ attendee crowded-meeting rules (used by both Clockwork and Tide):
  // show only working full figures (up to CROWD_SEATS = 3), with stable in-place slot replacement and "+N" at the right end.
  // Pick up to `max` attendees for a 5+ seat meeting:
  // 1) waiting for user reply (ask) first, then replying (run), preserving roster order within each tier;
  // 2) if fewer than `max` are working, show only those (never pad with replied attendees);
  // 3) if nobody is working (between rounds / just finished), show up to `max` most recently replied (fallback: roster order);
  // 4) keep still-seated attendees in their exact previous slot indices so replacements happen in-place without reshuffling.
  function crowdPick(items, prevKeys = [], max = CROWD_SEATS) {
    const list = Array.isArray(items) ? items : [];
    const byKey = new Map(list.map((item, idx) => [item.key, { item, idx }]));
    const prevList = Array.isArray(prevKeys) ? prevKeys.filter((k) => byKey.has(k)) : [];
    const askingAll = list.map((item, idx) => ({ item, idx })).filter(({ item }) => item.ask);
    const runningAll = list.map((item, idx) => ({ item, idx })).filter(({ item }) => !item.ask && item.run);
    let desired = [];
    const picked = new Set();
    const add = (key) => {
      if (desired.length < max && !picked.has(key)) {
        picked.add(key);
        desired.push(key);
      }
    };
    if (askingAll.length || runningAll.length) {
      // 1) Waiting-for-reply attendees always take priority (keeping already-seated asking ones first).
      for (const k of prevList) if (byKey.get(k).item.ask) add(k);
      for (const { item } of askingAll) add(item.key);
      // 2) Keep still-working seated attendees in place — never evict someone still replying for a newcomer.
      for (const k of prevList) if (!byKey.get(k).item.ask && byKey.get(k).item.run) add(k);
      // 3) Fill remaining open seats with waiting running attendees in roster order.
      for (const { item } of runningAll) add(item.key);
    } else {
      const doneList = list.map((item, idx) => ({ item, idx })).filter(({ item }) => item.done);
      const pool = doneList.length ? doneList : list.map((item, idx) => ({ item, idx }));
      const hasTime = pool.some(({ item }) => (item.lastAt || 0) > 0);
      if (hasTime) pool.sort((a, b) => (b.item.lastAt || 0) - (a.item.lastAt || 0) || a.idx - b.idx);
      desired = pool.slice(0, max).map(({ item }) => item.key);
    }
    const want = new Set(desired);
    const slots = new Array(desired.length).fill(null);
    const placed = new Set();
    if (prevKeys.length && desired.length) {
      if (desired.length < prevKeys.length) {
        // Shrinking (e.g. 3 -> 2): keep survivors in their relative order centered at the table.
        const kept = prevKeys.filter((k) => want.has(k));
        kept.forEach((k, i) => { if (i < slots.length) { slots[i] = k; placed.add(k); } });
      } else {
        // Same size or growing: keep every continuing attendee at their exact previous slot index.
        prevKeys.forEach((k, i) => { if (k && want.has(k) && i < slots.length) { slots[i] = k; placed.add(k); } });
      }
    }
    const incoming = desired.filter((k) => !placed.has(k));
    let ptr = 0;
    for (let i = 0; i < slots.length; i++) if (!slots[i] && ptr < incoming.length) slots[i] = incoming[ptr++];
    return { slots: slots.filter(Boolean), hidden: Math.max(0, list.length - desired.length) };
  }
  return { M, RIM, FACE, OUT, TEETH, TURN, LAP, RUSH, TABLE, SWING, ROCK, SETTLE, CROWD_AT, CROWD_SEATS, wheel, tooth, outline, outerOutline, sector, drive, mesh, apart, team, meeting, zone, sayPitch, crowdPick, crowdTable, rock, pinion, hands, chain, pace, set, bare, moreGear, bench, level, clear, prune, belt, send, slack, hold, refresh };
})();

"use strict";
// Clockwork's gears. Whoever answers to the supervisor is a large wheel and a lead's members are small ones around it. A
// meeting sits at a sector gear: the part of a very large wheel that is a table's width, rocked to and fro by a pinion. All
// have teeth of one size, so any two mesh. The supervisor drives every large wheel and every pinion by a chain, and what is
// said between them rides on a link of it. The supervisor's own dial shows the time.
// In tide the same circles are water; who stands where, how large, and what drives what is the same (`wet`).
// First what is only geometry, in px of the canvas and radians clockwise from +x; then what turns them.
globalThis.OfficeGears = (() => {
  const TAU = 2 * Math.PI, clamp = (v, low, high) => Math.min(Math.max(v, low), high);
  // ---- one wheel. M: the module, px of diameter to a tooth. Large and small are cut alike: short teeth on a rim that is
  // deeper than they are high.
  const M = 5, UP = 0.65 * M, DOWN = 0.8 * M, RIM = 10.5, FLANK = (20 * Math.PI) / 180, PLAY = 0.9; // above and below the pitch circle; the angle they press at; the air between two flanks
  const INK = 2, SOFT = 1; // the width of the outline, which lies inside the tooth; how much of a tooth's corners is rounded off
  const TEETH = { lead: 61, member: 20, pinion: 20, count: 16 }; // the pinion has to hold a number of two digits; `count`: around the number of a team's others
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
  // Outer toothed perimeter alone (no inner hole): used for layer-3 member gears, meeting pinions, and a team's "+N" gear.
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
  // In tide it is a thin line with drops far apart in it, one of which goes by in DRIFT.
  // In fan it is a straight line, and its dots are as far apart as FAN_STEP, one of which goes by in FAN_LAP.
  const LINK = 5, APART = 6.4, LAP = 2400, RUSH = 1700, DROP = 58, DRIFT = 6400, FAN_STEP = 44, FAN_LAP = 2600;
  // `long`: from middle to middle; `from`, `to`: how far around either middle a plate hides it. `out` and `back` are where a
  // link sets off for the other end, and `way` is how far it goes: from under one plate to under the other.
  function chain({ long, from, to, u, link = LINK }) {
    const step = link * u, way = step * Math.ceil(Math.max(0, long - from - to) / step + 3);
    return { step, apart: APART * u, way, out: from - step, back: long - to + step };
  }
  const lap = () => (fan() ? FAN_LAP : wet() ? DRIFT : LAP);
  const pace = (step, since = 0) => (t) => (step * (t - since)) / lap();

  // ---- who stands where, a team pointing along +x, away from the supervisor: `cells` the angles of the small wheels, `parts` the
  // round parts neighbours keep clear of, `more` where the others are counted, `edge` the large wheel's own.
  const between = (Z, gap) => 2 * Math.asin(Math.min(1, (wheel(TEETH.member).tip + gap / 2) / apart(Z)));
  const apart = (Z) => wheel(Z).pitch + wheel(TEETH.member).pitch;
  const COUNT = Math.ceil(wheel(TEETH.count).tip); // outer radius of the "+N" outline gear (z=16, matches member tooth module)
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
  // down, `title` where what it is about stands within the curve, and `pin` the small wheel, which has the number of whoever is
  // not seen at the table on it. `parts` is all of it wherever it swings and however deep it gets, so nothing on the canvas ever
  // makes way for it; `spare` is by how much it could still get deeper, and its small wheel lower.
  // How a meeting is cut, all in one place, from two sizes: that of a figure, which is the one the second level has (chat-office.js),
  // and the text's (--u). So it gets larger and smaller with them, and what stands on it always has its room. In px: `seat` from one
  // to the next along the curve, as wide as a figure or as what is said over it; `near` from the middle of the curve to where people
  // sit; `head` from there up to the top of a figure, with everyone's knees under the edge, `say` where the words over it end; `lip`
  // the board seen from above and `deep` all of the table, with `lines` of text on its front (12 units each) and at least as much as
  // hides whatever of a figure is under it; `room` how deep any may be, and it is less than that by whole teeth of its wheel, so all of one
  // size bend alike and whoever sits there stays where they are; `aloud` the largest text there is room for over a head: on the fullest
  // floors that room goes to everyone's size, and what is said shows up close only; `title` half the width of what stands over them all, and `tall` its height.
  const cut = (size, text, most) => {
    const seat = Math.max(1.125 * size, 52.5 * text), aloud = text > 3 ? 1.2 : text, lip = 0.12 * size, head = 0.65 * size;
    const room = 0.1 * size + Math.max(0.6 * size, 26 * text + lip + 14), lines = Math.min(most, Math.floor((room - lip - 6) / (12 * text)));
    const least = Math.max(0.37 * size, lip + (lines > 1 ? 12 * lines * text + 6 : 14 * text + 5)), deep = room - (M / 2) * Math.floor((2 / M) * (room - least));
    return { size, text, lines, seat, near: 3.9 * seat, head, aloud, say: head + 26.5 * aloud, lip, deep, room, title: Math.max(1.5 * seat - 10, 78 * text), tall: 32 * text, pad: 3 + 2 * text };
  };
  // `lean`: how much of the way a head leans what is said over it goes along, so that two neighbours' words stand further apart
  // than their heads. `over`: how much of a place there is past the last one. `swing`: degrees it goes either way; ms: `rock` to and
  // fro, `settle` back to level.
  const TABLE = { over: 0.5, lean: 0.4, swing: 4, rock: 7000, settle: 1800 };
  const CROWD_SEATS = 3, CROWD_AT = CROWD_SEATS + 1; // so many are seen at most; from one more on the rest are counted on the small wheel
  const SWING = (TABLE.swing * Math.PI) / 180, ROCK = TABLE.rock, SETTLE = TABLE.settle;
  // Every table of one cut is a piece of the same round, so the small wheel stands where it does whoever comes, and one for more
  // `places` only goes on at both ends.
  function table(places, cut) {
    const { size, text, lines, seat, near, head, aloud, say, deep, room } = cut, spare = room - deep, Z = Math.round((2 / M) * (near + deep + RIM + DOWN - 2)), z = TEETH.pinion;
    const { pitch, tip, root, step } = wheel(Z), R = root - RIM - deep + 2, each = seat / R, last = ((places - 1) / 2) * each, end = last + TABLE.over * each, half = end + step / 4;
    const on = (r, a) => ({ a, x: r * Math.sin(a), y: r * Math.cos(a) });
    const seats = Array.from({ length: places }, (_, i) => on(R, i * each - last));
    // Over whatever is said, however far that swings up.
    const title = { w: 2 * cut.title, y: (R - head - 17 * aloud) * Math.cos(last + SWING) - 9.5 * aloud - cut.pad, h: cut.tall };
    const pin = [0, pitch + wheel(z).pitch], parts = [[0, title.y - title.h / 2, title.w / 2 + 4, title.h / 2, 0], ...[0, spare].map((by) => [0, pin[1] + by, 0, 0, wheel(z).tip + 2.5])];
    // Round shapes reach past either end by as much as they are wide. So they begin a little under the edge and end no further out than that does.
    const foot = tip + spare, brow = R + 0.1 * size, side = end + (Math.PI * M) / (4 * R) + SWING, wide = (side * R) / brow; // `side`: with a quarter of a tooth past the end, as `half` has
    const swept = (r, to, wide) => { const n = Math.ceil((2 * to * r) / (0.8 * wide)); for (let i = 0; i <= n; i++) { const { x, y } = on(r, to * ((2 * i) / n - 1)); parts.push([x, y, 0, 0, wide]); } };
    swept((foot + brow) / 2, wide, (foot - brow) / 2);
    for (const to of [-1, 1]) for (const [r, end] of [[foot - 10, wide - 10 / foot], [R + 10, side - 10 / R], [R + 10, side - 30 / R]]) { const { x, y } = on(r, to * end); parts.push([x, y, 0, 0, 10]); } // and leave its corners out
    for (const up of [0.25, 0.75]) swept(brow - up * (say + brow - R), last + SWING, 0.485 * size);
    // How far apart what two neighbours say is, at the end where the table is steepest and with it swung there.
    const pitchOf = (R - TABLE.lean * (head + 17 * aloud)) * (Math.sin(each + SWING) - Math.sin(SWING));
    return { Z, z, R, end, half, pin, spare, seats, title, parts, cut, say: pitchOf, key: `${places}|${size.toFixed(2)}|${text}|${lines}` };
  }
  // More than CROWD_SEATS sit at the table of as many. Fewer keep the room of that one, so whoever joins moves nobody and makes
  // nothing on the canvas smaller. Made once for each size the canvas takes. Of `lines` it has as many as there is room for.
  const cuts = new Map();
  function meeting(n, size = 171, text = 1.3, lines = 2) {
    const key = `${size.toFixed(2)}|${text}|${lines}`;
    if (!cuts.has(key)) cuts.set(key, { cut: cut(size, text, lines), plans: [] });
    const { cut: own, plans } = cuts.get(key);
    if (own.lines < lines) return meeting(n, size, text, own.lines);
    const at = Math.min(n, CROWD_SEATS), full = (plans[CROWD_SEATS] ||= table(CROWD_SEATS, own));
    if (plans[at]) return plans[at];
    const plan = table(Math.max(1, at), own);
    return (plans[at] = at ? { ...plan, own: plan.parts, parts: [plan.parts[0], ...full.parts] } : { ...plan, key: `0|${key}` }); // nobody to keep it for
  }

  const pinned = (z) => Math.ceil(wheel(z).tip + 1); // how far from its middle the small wheel is the pointer's
  // Where the pointer is on a meeting, in one piece: all of the table as far as it swings, everyone at it with what they say,
  // the title over them, and the pinion. What lies in the corners between
  // these is the meeting's as well, or the pointer would change there for a few pixels. All of it winds one way round.
  function zone({ Z, z, R, half, pin, title, seats, cut: { seat, head: high, say } }) {
    const { tip } = wheel(Z), near = R - say, far = tip + 1, small = pinned(z), from = -half - SWING, to = -from, brow = Math.max(near, R - high - 28), head = seats.at(-1).a + SWING + Math.atan2(seat / 2 + 2, brow);
    const xy = (x, y) => `${x.toFixed(1)} ${y.toFixed(1)}`, on = (r, a, [x, y] = [0, 0]) => xy(x + r * Math.sin(a), y + r * Math.cos(a)), round = (r, x, y) => `M${xy(x + r, y)}a${r} ${r} 0 1 1 ${-2 * r} 0a${r} ${r} 0 1 1 ${2 * r} 0Z`;
    const w = title.w / 2, over = `M${xy(-w, title.y - title.h - 14)}H${w.toFixed(1)}V${R.toFixed(1)}H${(-w).toFixed(1)}Z`;
    // Straight across from the head at one end to that at the other: the hollow between them and the title is no gap either.
    const table = `M${on(near, -head)}L${on(near, head)}L${on(brow, head)}L${on(far, to)}A${far} ${far} 0 0 1 ${on(far, from)}L${on(brow, -head)}Z`;
    // The two lines that touch both the rim and the pinion, as far as the table goes.
    const mid = Math.atan2(...pin), lean = Math.acos((far - small) / Math.hypot(...pin)), [a, b] = [Math.max(from, mid - lean), Math.min(to, mid + lean)];
    const neck = `M${on(far, a)}L${on(near, mid)}L${on(far, b)}L${on(small, b, pin)}L${on(0, 0, pin)}L${on(small, a, pin)}Z`;
    return over + table + neck + round(small, ...pin);
  }

  // ---- what turns them. A wheel is in one of two states, on the clock or at rest, and `at(t)` says where it is at any time:
  // its angle, how far it stands back, its place around the large one, and whether its teeth are between the other's.
  const root = document.documentElement, FIND = 420, SLIP = 300; // ms: to find the clock, at least, or lose its speed; to go in or out of the mesh
  const smooth = (x) => { const v = clamp(x, 0, 1); return v * v * (3 - 2 * v); };
  // From one angle and speed to another in `span`.
  const glide = (a, va, b, vb, span) => (t) => {
    const x = clamp(t / span, 0, 1), y = x * x, w = y * x;
    return (2 * w - 3 * y + 1) * a + (w - 2 * y + x) * span * va + (3 * y - 2 * w) * b + (w - y) * span * vb;
  };
  const speed = (at, t, of = "a") => (at(t + 1)[of] - at(t - 1)[of]) / 2;
  // The table's angle, from level. It rolls on the small wheel without slipping: where they touch both go as far, so the small
  // one turns by as much more as it has fewer teeth, the other way, a gap of its own at each tooth.
  const rock = (t) => SWING * Math.sin((TAU * t) / ROCK);
  const pinion = ({ z, Z }, a) => 1.5 * Math.PI - Math.PI / z - (a * Z) / z;

  // ---- the dial: how far each hand has gone round at a time of the day. The hour hand creeps on with the minutes.
  const hands = (time) => {
    const h = time.getHours() % 12, m = time.getMinutes(), s = time.getSeconds();
    return { hour: 30 * h + m / 2, minute: 6 * m, second: 6 * s };
  };
  // Whether a glide from speed `v` to 1, at `mean` on the whole, only ever gathers speed as an eye expects: it never turns back or
  // all but stops on the way, and is never more than a third too fast.
  function even(v, mean) {
    const b = 6 * mean - 4 * v - 2, c = 3 * v + 3 - 6 * mean, x = -b / (2 * c), most = x > 0 && x < 1 ? v + (b * x) / 2 : v;
    return most >= Math.min(v, 0.5) - 1e-6 && most <= Math.max(v, 1) + 1 / 3 + 1e-6;
  }
  // From wherever it is into step with `beat`. The nearest tooth may be half a tooth off either way, and to be there in no time
  // it would have to jerk back or ahead; so it takes as long as it needs to get there evenly, `least` or more. `span`: how long.
  function find(at, beat, from, step, least = FIND) {
    const { a } = at(from), v = speed(at, from);
    for (let span = least; ; span += 20) {
      const end = beat(from + span), w = (beat(from + span + 1) - beat(from + span - 1)) / 2;
      const far = (end - a - ((v + w) / 2) * span) / step, target = [Math.floor(far), Math.ceil(far)].map((n) => end - step * n).find((to) => even(v / w, (to - a) / span / w));
      if (target === undefined) continue;
      const run = glide(a, v, target, w, span);
      return { span, at: (t) => (t < from + span ? run(t - from) : target + beat(t) - end) };
    }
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
  // `then`: what goes on from where it ends. WebKit shows a loop late by as long as a move over it took, from when that is
  // dropped on; so of the two only one is ever on an element, and the loop is made as the move goes.
  function play(node, frames, timing, from, then) {
    // WebKit shows the first frame again within the last moments of a run that ends, so each stays at its end until it is dropped.
    const one = { run: node.animate(frames, timing.iterations ? timing : { fill: "forwards", ...timing }), from, unseen: false }, over = () => { if (!runs.has(one)) return; drop(one); then?.(); };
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
  const unseen = (one, not = true) => { one.unseen = not; tie(one); };
  const drop = (one) => { if (one) { runs.delete(one); one.run.cancel(); } };
  const sightOf = (target) => target.bench?.host.closest(".room") || target.bench?.host || target; // what is said at a table goes on in its room
  const sight = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      sightOf(target).toggleAttribute("data-unseen", !isIntersecting);
      if (target.bench) target.bench.unseen = !isIntersecting;
      for (const loop of target.belt?.loops || target.bench?.parts.map((part) => part.loop) || [target.gear?.loop]) if (loop) unseen(loop, !isIntersecting);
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
  // ---- what the rims are made of. Clockwork cuts teeth. Tide is water, seen from above, on the same circles: a fine line where
  // a rim begins, and rings that go out from it and are gone where the teeth would end; `held` are those of water that stands.
  // They move by CSS (office-look.css), as only whoever is at work has any. Fan has a thin circle around a lead or a direct
  // report, and its members are leaves of a fan (`leaf`). Neither of the two has anything that turns (`flat`).
  const wet = () => root.dataset.officeTheme === "tide", fan = () => root.dataset.officeTheme === "fan", flat = () => wet() || fan();
  const waves = (...kids) => { const box = document.createElement("i"); box.className = "waves"; box.append(...kids); return box; };
  const wave = (node, i, far) => { node.style.setProperty("--i", String(i)); node.style.setProperty("--far", far.toFixed(5)); return node; };
  // ---- clockwork is a movement seen from the back: what is fixed (bridges, recesses, jewels, light) is drawn apart from what
  // turns, so the light stays where it is while the teeth go by under it. Nothing here moves on its own.
  // `paint`: gradients every part shares, once in the page; `LIGHT`: where the light goes, down and a little to the right.
  const LIGHT = [0.5, 0.866];
  const at2 = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
  const ringOf = (r, cls, more = {}) => sv("circle", { r, class: cls, ...more });
  const round = (r, way) => `M${r} 0A${r} ${r} 0 1 ${way} ${-r} 0A${r} ${r} 0 1 ${way} ${r} 0Z`;
  const band = (out, hole, fill) => sv("path", { class: "fall", fill, d: round(out, 0) + round(hole, 1) });
  let painted = null;
  function paint() {
    if (painted?.isConnected || !document.body) return;
    const grad = (id, tag, attrs, stops) => sv(tag, { id, gradientUnits: "userSpaceOnUse", ...attrs }, ...stops.map(([offset, cls]) => sv("stop", { offset, class: cls })));
    const across = (r) => ({ x1: -r * LIGHT[0], y1: -r * LIGHT[1], x2: r * LIGHT[0], y2: r * LIGHT[1] });
    painted = sv("svg", { class: "paint", width: 0, height: 0, "aria-hidden": "true" }, sv("defs", {},
      grad("gear-gleam", "linearGradient", across(146), [[0, "s-gleam"], [0.3, "s-none"], [0.7, "s-none"], [1, "s-dim"]]),
      grad("gear-drop", "radialGradient", { cx: 0, cy: 0, r: 164 }, [[0.9, "s-drop"], [1, "s-drop0"]]),
      grad("gear-drop-s", "radialGradient", { cx: 0, cy: 0, r: 60 }, [[0.82, "s-drop"], [1, "s-drop0"]]),
      grad("gear-gold", "linearGradient", across(8), [[0, "s-gold-hi"], [0.5, "s-gold"], [1, "s-gold-lo"]]),
      grad("gear-steel", "linearGradient", across(7), [[0, "s-screw-hi"], [0.45, "s-screw"], [1, "s-screw-lo"]]),
      grad("gear-jewel", "radialGradient", { cx: -1.4, cy: -2, r: 6.4 }, [[0, "s-jewel-hi"], [1, "s-jewel"]])));
    document.body.append(painted);
  }
  // A steel screw in its countersink, and a jewel in its gold setting, both as seen from above. `slot`: degrees.
  const screw = (x, y, r, slot = 30) => sv("g", { transform: `translate(${x.toFixed(2)} ${y.toFixed(2)})` }, ringOf(r + 1.5, "sunk"), sv("g", { transform: `scale(${(r / 7).toFixed(3)})` }, ringOf(7, "screw", { fill: "url(#gear-steel)" })), sv("path", { class: "slot", d: `M${-r * 0.82} 0H${r * 0.82}`, transform: `rotate(${slot})`, "stroke-width": (r * 0.34).toFixed(2) }));
  const jewel = (x, y, r) => sv("g", { transform: `translate(${x.toFixed(2)} ${y.toFixed(2)}) scale(${(r / 8).toFixed(3)})` }, ringOf(9.4, "sunk"), ringOf(8, "chaton", { fill: "url(#gear-gold)" }), ringOf(5.3, "stone", { fill: "url(#gear-jewel)" }), ringOf(1.5, "pivot"));
  // A rim is crossed out: `n` long holes with round ends between two radii, and a web between each and the next.
  function slots(n, low, high, web, from = 0, to = TAU) {
    const r = (high - low) / 2, mid = (low + high) / 2, each = (to - from) / n, half = each / 2 - (web / 2 + r) / mid;
    return Array.from({ length: n }, (_, i) => { const a = from + (i + 0.5) * each, b = [a - half, a + half]; return `M${at2(low, b[0])}A${low} ${low} 0 0 1 ${at2(low, b[1])}A${r} ${r} 0 0 0 ${at2(high, b[1])}A${high} ${high} 0 0 0 ${at2(high, b[0])}A${r} ${r} 0 0 0 ${at2(low, b[0])}Z`; }).join("");
  }
  // What turns of a wheel: the teeth and a rim that is crossed out, with its inner edge bevelled. What shades it is the same all
  // round, so it may go round with it.
  function cog(z, small) {
    const { root } = wheel(z);
    if (small) { const hole = 41.2; return [sv("path", { class: "cog", "fill-rule": "evenodd", d: `${outerShape(z)}M${hole} 0A${hole} ${hole} 0 1 0 ${-hole} 0A${hole} ${hole} 0 1 0 ${hole} 0Z` }), ringOf(hole + 1.9, "bevel"), ringOf(root - 0.9, "groove")]; }
    return [sv("path", { class: "cog", "fill-rule": "evenodd", d: shape(z) + slots(12, root - RIM + 3.1, root - 3.2, 6) }), ringOf(root - RIM + 1.9, "bevel"), ringOf(root - 1.3, "groove")];
  }
  // What stands still about it, under what turns and over it: its shadow and the recess it runs in, then the light on the rim and,
  // where its chain comes in, a steel keep that the teeth pass under.
  function seat(z, small) {
    paint();
    const { tip, root } = wheel(z), r = Math.ceil(tip + 1), box = (cls, ...kids) => sv("svg", { class: cls, viewBox: `${-r} ${-r} ${2 * r} ${2 * r}` }, ...kids);
    if (small) return { under: box("bay", sv("g", { transform: `translate(${1.6 * LIGHT[0]} ${1.6 * LIGHT[1] + 0.6})` }, band(60, 42, "url(#gear-drop-s)")), ringOf(root + 0.5, "ground")) };
    const keep = (grow) => `M${137.6 - grow} ${-6.5 - grow}Q${137.6 - grow} ${-8.5 - grow} ${139.6} ${-9 - grow}L156 ${-13 - grow}Q${164 + grow} ${-13 - grow} ${164 + grow} ${-6}V6Q${164 + grow} ${13 + grow} 156 ${13 + grow}L139.6 ${9 + grow}Q${137.6 - grow} ${8.5 + grow} ${137.6 - grow} ${6.5 + grow}Z`;
    return {
      under: box("bay", sv("g", { transform: `translate(${2.6 * LIGHT[0]} ${2.6 * LIGHT[1]})` }, band(164, 146, "url(#gear-drop)")), ringOf((root - RIM + root) / 2, "well", { "stroke-width": RIM })),
      over: box("keep", ringOf(root - RIM / 2, "gleam", { stroke: "url(#gear-gleam)", "stroke-width": RIM }), sv("g", { class: "turned" }, sv("path", { class: "cast", d: keep(2.4) }), sv("path", { class: "chamfer", d: keep(1.3) }), sv("path", { class: "top", d: keep(0) }))),
    };
  }
  // Puts both on a wheel; where nothing turns there is neither.
  function fit(gear) {
    const { el, b, z, small } = gear;
    for (const node of [...el.children]) if (node !== b) node.remove();
    b.replaceChildren(...disc(z, small, gear));
    gear.leaf = null; // what of it is drawn (`leaf`)
    el.keep = null;
    if (flat()) return;
    const { under, over } = seat(z, small);
    el.prepend(under);
    if (over) el.append((el.keep = over)); // it goes around the wheel with the arm that comes in under it (chat-office.js, hang)
  }

  // ---- the bridges. Each wheel has one of its own that comes out from under the supervisor's dial, screwed down there, and goes around the
  // near half of it like a claw, so the far half is free for whatever meshes with it. The chain runs in a channel milled along it.
  // Along +x from the supervisor's middle to the wheel's, like the line itself. What the light does to an edge depends on which way all
  // of that points, so `light` is set once that is known: a bevel is the same shape three times, moved a little towards the light, away
  // from it and not at all, and the stripes of all bridges run one way, as if cut in one go.
  let plates = 0;
  const DIAL = 276, FOOT = DIAL + 9, MOUTH = DIAL + 20; // the edge of the supervisor's dial; how far the foot of a bridge comes out from under it, and its jaws
  const REACH = 222; // how far a slide may be out or in before its end, or the chain's, would show beside the supervisor
  const measure = (tip, u) => { const c = 5 * u + 1.2; return { c, w: c + (tip > 100 ? 12 : 8) }; }; // half the channel the chain lies in, and half the bridge
  const on = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
  // One plate: its shadow, its bevels and its striped top, all of one `shape`. `light(turn)` has it lit as it lies.
  function mill(shape, kids) {
    const id = `bridge-${++plates}`, use = (cls, more = {}) => sv("use", { href: `#${id}`, class: cls, ...more });
    const stripes = sv("pattern", { id: `${id}s`, width: 15, height: 15, patternUnits: "userSpaceOnUse" }, sv("rect", { class: "stripe", width: 15, height: 15, fill: `url(#${id}g)` }));
    const wave = sv("linearGradient", { id: `${id}g`, gradientUnits: "userSpaceOnUse", x1: 0, y1: 0, x2: 15, y2: 0 }, ...[[0, "s-cut0"], [0.06, "s-cut1"], [1, "s-cut2"]].map(([offset, cls]) => sv("stop", { offset, class: cls })));
    const far = use("shade far"), near = use("shade"), dark = use("bevel-low"), bright = use("bevel-high");
    const moved = [[far, 6], [near, 3], [dark, 1.2], [bright, -1.2], ...kids.filter((kid) => kid.by).map((kid) => [kid.node, kid.by])];
    const nodes = [sv("defs", {}, sv("g", { id }, ...shape), stripes, wave), far, near, dark, bright, use("bevel-mid"), use("bevel-line"), use("striped", { fill: `url(#${id}s)` }), ...kids.map((kid) => kid.node || kid)];
    const light = (turn) => {
      const [x, y] = [LIGHT[0] * Math.cos(turn) + LIGHT[1] * Math.sin(turn), LIGHT[1] * Math.cos(turn) - LIGHT[0] * Math.sin(turn)];
      for (const [node, by] of moved) node.setAttribute("transform", `translate(${(x * by).toFixed(2)} ${(y * by).toFixed(2)})`);
      stripes.setAttribute("patternTransform", `rotate(${((-turn * 180) / Math.PI + 32).toFixed(1)})`);
    };
    return { nodes, light };
  }
  // It is two parts, one sliding in the other, and neither is ever drawn longer or shorter than it is. The foot is clamped
  // around the supervisor's dial and has two jaws; between those runs the arm, whose claw is around the wheel. Draw the wheel away and the
  // arm's slide comes out of the jaws, push it in and the arm goes through them and under the dial.
  // The foot, in px from the supervisor's middle. `from`: how far in it goes under the dial.
  function foot(tip, u, from = 240) {
    const { c, w } = measure(tip, u), s = w + 4.5, f = 7, b = Math.asin((s + f) / (FOOT + f)), side = b + 12 / FOOT, x = ((FOOT + f) * Math.cos(b)).toFixed(2), k = c + 1.4;
    // two jaws, one over either edge of the arm; between them the chain runs in the open. `y(v)`: that much off the middle, on its side.
    const jaw = (way) => { const y = (v) => (way * v).toFixed(2), turn = way < 0 ? 1 : 0, back = 1 - turn; return `M${from} ${y(k)}L${on(from, way * side)}L${on(FOOT - 5, way * side)}A5 5 0 0 ${turn} ${on(FOOT, way * (side - 5 / FOOT))}A${FOOT} ${FOOT} 0 0 ${turn} ${on(FOOT, way * b)}A${f} ${f} 0 0 ${back} ${x} ${y(s)}H${MOUTH - 4}A4 4 0 0 ${turn} ${MOUTH} ${y(s - 4)}V${y(k + 2)}A2 2 0 0 ${turn} ${MOUTH - 2} ${y(k)}Z`; };
    const heads = [-1, 1].flatMap((way, i) => [screw((FOOT - 5.6) * Math.cos(side - 7.4 / FOOT), way * (FOOT - 5.6) * Math.sin(side - 7.4 / FOOT), 3.1, [20, 70][i])]);
    const { nodes, light } = mill([-1, 1].map((way) => sv("path", { d: jaw(way) })), heads);
    return { node: sv("svg", { class: "bridge" }, ...nodes), light };
  }
  // The arm, in px along the line from where the supervisor's middle is at rest: the slide, narrower than the rest of it and with a scale
  // along its edges, the neck, and the claw with a round eye at either end. Their channel is one from end to end.
  function arm(long, tip, u) {
    const { c, w } = measure(tip, u), big = tip > 100, out = tip + 3.4, deep = big ? 12 : 9, span = big ? 2.02 : 1.72, x0 = MOUTH + 2.6, v = w - 4.5;
    const far = (r, a) => `${(long - r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
    const g = Math.min(26, Math.max(8, (long - out - x0) * 0.6)), a = Math.asin(Math.min(1, (w + g) / (out + g))), xa = long - (out + g) * Math.cos(a), straight = xa > x0 + 1;
    const neck = straight ? `M${x0} ${2 - w}A2 2 0 0 1 ${x0 + 2} ${-w}H${xa.toFixed(2)}A${g} ${g} 0 0 0 ${far(out, -a)}L${far(out, a)}A${g} ${g} 0 0 0 ${xa.toFixed(2)} ${w}H${x0 + 2}A2 2 0 0 1 ${x0} ${w - 2}Z` : `M${x0} ${-w}L${far(out, -a)}L${far(out, a)}L${x0} ${w}Z`;
    const eye = big ? 8.6 : 6.6, hold = tip + (big ? 4.4 : 4.8), slim = out - 1.2, claw = `M${far(out, -a - 0.2)}L${far(out, -a)}A${out} ${out} 0 0 0 ${far(out, a)}A${out} ${out} 0 0 0 ${far(slim, span)}L${far(slim - deep, span)}A${slim - deep} ${slim - deep} 0 ${2 * span > Math.PI ? 1 : 0} 1 ${far(slim - deep, -span)}L${far(slim, -span)}A${out} ${out} 0 0 0 ${far(out, -a)}Z`;
    const eyes = [-1, 1].map((way) => [long - hold * Math.cos(span), way * hold * Math.sin(span)]);
    const end = long - tip + 10, channel = (from, by) => `M${from} ${-c - by}H${(end - c).toFixed(1)}A${c + by} ${c + by} 0 0 1 ${(end - c).toFixed(1)} ${c + by}H${from}Z`;
    const slide = sv("path", { class: "slide" }), edge = sv("path", { class: "slide-edge" }), scale = sv("path", { class: "scale" }), groove = sv("path", { class: "groove" }), lit = sv("path", { class: "groove-lit" }), dark = sv("path", { class: "groove-edge" });
    const { nodes, light } = mill([sv("path", { d: neck }), sv("path", { d: claw }), ...eyes.map(([cx, cy]) => sv("circle", { cx: cx.toFixed(2), cy: cy.toFixed(2), r: eye }))],
      [{ node: lit, by: 1.2 }, { node: dark, by: -1 }, groove, ...eyes.map(([x, y], i) => screw(x, y, big ? 3.9 : 3, [-35, 55][i]))]);
    // `tail`: where its end is. It is behind the supervisor whatever the hand does (REACH); someone on their way from far off needs another.
    const reach = (tail) => {
      const from = (4 + tail).toFixed(1), marks = Array.from({ length: Math.floor((x0 - 4 - tail) / 6) }, (_, i) => { const x = (x0 - 4 - 6 * i).toFixed(1), n = i % 5 ? 2.6 : 4.6; return `M${x} ${(1 - v).toFixed(1)}v${n}M${x} ${(v - 1).toFixed(1)}v${-n}`; });
      for (const node of [slide, edge]) node.setAttribute("d", `M${from} ${-v}H${x0 + 4}V${v}H${from}Z`);
      scale.setAttribute("d", marks.join(""));
      groove.setAttribute("d", channel(from, 0)); lit.setAttribute("d", channel(from, 0)); dark.setAttribute("d", channel(from, 0.9));
    };
    // Where the way is long, the chain goes under a strap half way, so it is held down in its channel.
    const gap = [MOUTH + 10, long - out - 6], x = (gap[0] + gap[1]) / 2, strap = gap[1] - gap[0] > 84 ? sv("svg", { class: "strap" }, sv("rect", { class: "cast", x: x - 6.6, y: -w + 3.8, width: 15.4, height: 2 * w - 5, rx: 4 }), sv("rect", { class: "chamfer", x: x - 7.4, y: -w + 2.6, width: 14.8, height: 2 * w - 5.2, rx: 3.4 }), sv("rect", { class: "top", x: x - 6, y: -w + 4, width: 12, height: 2 * w - 8, rx: 2.4 })) : null;
    return { node: sv("svg", { class: "bridge" }, edge, slide, scale, ...nodes), strap, light, reach };
  }

  // ---- a member in fan: a leaf between two circles around the lead, with a gap to the lead's own and to the next of them, and within
  // where a small wheel would end, so it is as far from everyone else. `th`: where it points. `h`: half its width, which is less while
  // it opens or closes, as is `top`, how far out it goes. Its origin is its middle.
  const FAN_R0 = 152, FAN_R1 = 253, FAN_SLIT = 3, FAN_CORNER = 7.5;
  const fanHalf = (halfStep) => Math.max(0.24, Math.min(0.35, halfStep || 0.295));
  function slice(th, h, top = FAN_R1) {
    const far = (FAN_R0 + top) / 2, cx = far * Math.cos(th), cy = far * Math.sin(th), low = h - FAN_SLIT / FAN_R0, high = h - FAN_SLIT / top;
    if (low < 0.004) return { body: "", arc: "" };
    const corner = Math.min(FAN_CORNER, low * FAN_R0 * 0.8, (top - FAN_R0) / 3), c0 = corner / FAN_R0, c1 = corner / top;
    const pt = (r, a) => `${(r * Math.cos(th + a) - cx).toFixed(2)} ${(r * Math.sin(th + a) - cy).toFixed(2)}`;
    return {
      body: `M${pt(FAN_R0, -low + c0)}A${FAN_R0} ${FAN_R0} 0 0 1 ${pt(FAN_R0, low - c0)}Q${pt(FAN_R0, low)} ${pt(FAN_R0 + corner, low)}L${pt(top - corner, high)}Q${pt(top, high)} ${pt(top, high - c1)}`
        + `A${top} ${top} 0 0 0 ${pt(top, -high + c1)}Q${pt(top, -high)} ${pt(top - corner, -high)}L${pt(FAN_R0 + corner, -low)}Q${pt(FAN_R0, -low)} ${pt(FAN_R0, -low + c0)}Z`,
      arc: `M${pt(top, -high + c1)}A${top} ${top} 0 0 1 ${pt(top, high - c1)}`, // its outer edge, which is the state's
    };
  }
  // A leaf as it is this moment: its place is at `th` and it is at `a`, `half` wide on either side, `open` of the whole.
  // To turn it is a transform; only while it gets wider or narrower is it drawn anew. Whoever is in it stays upright and in
  // proportion, as large as there is room for. At rest nothing of this is left on anyone.
  function leaf(host, { th, a, half, open = 1 }) {
    const { gear } = host, x = clamp(open / 0.8, 0, 1), top = FAN_R0 + (FAN_R1 - FAN_R0) * (0.6 + 0.4 * x * (2 - x)), rests = a === th && open === 1;
    const key = `${th.toFixed(5)}|${half.toFixed(5)}|${top.toFixed(2)}`;
    if (gear.leaf !== key) {
      const { body, arc } = slice(gear.th = th, gear.halfStep = half, top), [one, two] = gear.b.querySelectorAll("path");
      one.setAttribute("d", body);
      two.setAttribute("d", arc);
      gear.leaf = key;
    }
    const size = Math.max(0.02, Math.min(1.5 * open - 0.08, open * (1.6 - 0.6 * open))), r = (FAN_R0 + top) / 2, far = apart(TEETH.lead);
    gear.b.style.rotate = rests ? "" : `${(a - th).toFixed(5)}rad`;
    host.style.translate = rests ? "" : `${(r * Math.cos(a) - far * Math.cos(th)).toFixed(2)}px ${(r * Math.sin(a) - far * Math.sin(th)).toFixed(2)}px`;
    host.style.scale = open === 1 ? "" : size.toFixed(4);
    host.style.visibility = open < 0.06 ? "hidden" : "";
    gear.el.style.scale = open === 1 ? "" : (1 / size).toFixed(4); // the slice has a size of its own
  }
  function unleaf(host) {
    host.style.translate = host.style.scale = host.style.visibility = "";
    if (host.gear) host.gear.el.style.scale = host.gear.b.style.rotate = "";
  }

  function disc(z, small, gear) {
    const r = Math.ceil(wheel(z).tip + 1), box = (...kids) => sv("svg", { viewBox: `${-r} ${-r} ${2 * r} ${2 * r}` }, ...kids);
    if (fan()) {
      if (small) {
        const { body, arc } = slice(gear?.th ?? 0, fanHalf(gear?.halfStep));
        return [box(sv("path", { class: "fn-slice-body", d: body }), sv("path", { class: "fn-slice-arc", d: arc }))];
      }
      const sweep = box(sv("path", { class: "fn-run-arc", d: `M${at2(144, -Math.PI / 2 - 1)}A144 144 0 0 1 ${at2(144, -Math.PI / 2)}` }), sv("circle", { class: "fn-run-dot", cx: 0, cy: -144, r: 2.8 }));
      sweep.setAttribute("class", "fn-run-sweep");
      return [box(sv("circle", { class: "fn-ring-glow", r: 148.5 }), sv("circle", { class: "fn-ring", r: 144, pathLength: 360 }), sv("circle", { class: "fn-ring-in", r: 140 })), sweep];
    }
    if (!wet()) return [box(...cog(z, small))];
    const { tip, root } = wheel(z), edge = small ? root + 1 : root - RIM, line = (cls, at) => sv("circle", { class: cls, r: edge + (tip - edge) * at, pathLength: 360 });
    const ring = (i) => { const node = document.createElement("i"); node.className = "wave"; Object.assign(node.style, { width: `${2 * edge}px`, height: `${2 * edge}px`, margin: `${-edge}px 0 0 ${-edge}px` }); return wave(node, i, tip / edge); };
    return [box(line("edge", 0), ...(small ? [0.72] : [0.42, 0.84]).map((at, i) => line(`held h${i}`, at))), waves(...(small ? [0, 1 / 2] : [0, 1 / 3, 2 / 3]).map(ring))];
  }
  // A table's edge and the wheel under it. In tide the two are lines that touch, with water between the board and the line, and a
  // glint in the drop, so that it is seen to roll. In fan they are an arc and a circle.
  const bow = (r, half) => `M${(-r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}A${r.toFixed(2)} ${r.toFixed(2)} 0 0 0 ${(r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}`;
  function edge({ Z, half }) {
    if (fan()) {
      const { pitch, root } = wheel(Z), near = root - RIM + 3, far = pitch - INK / 2;
      const line = (cls, r) => sv("svg", { class: cls }, sv("path", { d: bow(r, half) }));
      const bed = line("shore bed", (near + far) / 2 - 3);
      bed.style.setProperty("--wide", `${(far - near + 6).toFixed(1)}px`);
      return [bed, line("fn-table-arc", far)];
    }
    if (!wet()) { // the rack of a striking work: a rim crossed out as the wheels are
      const { root, step } = wheel(Z), low = root - RIM + 3.1, high = root - 3.2, mid = (low + high) / 2, n = Math.max(1, Math.round((2 * (half - step)) / (78 / mid))), to = half - step * 0.8;
      return [sv("svg", {}, sv("path", { class: "cog", "fill-rule": "evenodd", d: sector(Z, half) + slots(n, low, high, 6, Math.PI / 2 - to, Math.PI / 2 + to) }), sv("path", { class: "groove", d: bow(root - 1.3, half - 1 / root) }))];
    }
    const { pitch, root } = wheel(Z), near = root - RIM + 3, far = pitch - INK / 2;
    const line = (cls, r) => sv("svg", { class: cls }, sv("path", { d: bow(r, half) }));
    const bed = line("shore bed", (near + far) / 2 - 3); // what is under the water: no line shows through it
    bed.style.setProperty("--wide", `${(far - near + 6).toFixed(1)}px`);
    return [bed, line("shore", far), line("shore still", (near + far) / 2), waves(...[0, 1 / 2].map((i) => wave(line("shore wave", near), i, far / near)))];
  }
  function roller({ z }) {
    if (fan()) {
      const r = wheel(z).pitch - INK / 2, tickR = r - 5, at = (a) => `${(tickR * Math.cos(a)).toFixed(2)} ${(tickR * Math.sin(a)).toFixed(2)}`;
      return [sv("svg", {}, sv("circle", { class: "fn-roller", r }), sv("path", { class: "fn-roller-tick", d: `M${at(-Math.PI / 2 - 0.42)}A${tickR.toFixed(2)} ${tickR.toFixed(2)} 0 0 1 ${at(-Math.PI / 2 + 0.42)}` }), sv("circle", { class: "arbor", r: 3.6 }))];
    }
    if (!wet()) { // crossed out, five arms to a hub with a jewel in it; where a number stands in its middle both give way to that
      paint();
      const { root } = wheel(z), rim = 39.5, hub = 13, arms = Array.from({ length: 5 }, (_, i) => { const a = (i / 5) * TAU, wide = 3.6 / rim, thin = 2.2 / hub; return `M${at2(hub - 1, a - thin)}L${at2(rim + 1, a - wide)}L${at2(rim + 1, a + wide)}L${at2(hub - 1, a + thin)}Z`; }).join("");
      const hole = `M${rim} 0A${rim} ${rim} 0 1 0 ${-rim} 0A${rim} ${rim} 0 1 0 ${rim} 0Z`;
      return [sv("svg", {}, ringOf(root + 0.5, "ground"), sv("g", { class: "arbor" }, sv("path", { class: "cog arms", d: arms }), ringOf(hub, "cog hub"), jewel(0, 0, 8)), sv("path", { class: "cog", "fill-rule": "evenodd", d: outerShape(z) + hole }), ringOf(rim + 1.6, "bevel"), ringOf(root - 0.9, "groove"))];
    }
    const r = wheel(z).pitch - INK / 2, glint = 0.86 * r, at = (a) => `${(glint * Math.cos(a)).toFixed(2)} ${(glint * Math.sin(a)).toFixed(2)}`;
    return [sv("svg", {}, sv("circle", { class: "drop", r }), sv("path", { class: "glint", d: `M${at(-2.7)}A${glint.toFixed(2)} ${glint.toFixed(2)} 0 0 1 ${at(-1.9)}` }), sv("circle", { class: "arbor", r: 5 }))];
  }
  const hosts = new Set(); // whoever has a wheel, or is a meeting's table
  // The wheel around someone: only it turns, never who stands in it. Layer-3 small wheels draw an outer-only
  // contour over solid canvas fill so enlarged faces read cleanly without inner rim clutter.
  function put(host, z, small) {
    if (host.gear?.z === z && host.gear.small === small) return host.gear;
    bare(host);
    const b = document.createElement("b"), el = document.createElement("i"), side = 2 * Math.ceil(wheel(z).tip + 1);
    el.className = small ? "gear gear-outline" : "gear";
    el.setAttribute("aria-hidden", "true");
    Object.assign(el.style, { width: `${side}px`, height: `${side}px`, margin: `${-side / 2}px 0 0 ${-side / 2}px` });
    el.append(b);
    fit({ el, b, z, small });
    host.append(el);
    hosts.add(host);
    return (host.gear = { el, b, z, small, on: null, th: null, at: null, loop: null, way: [], sure: 0, there: 0, free: 0 });
  }
  // What the "+N" overflow count stands in: a wheel in clockwork, a circle in tide (office-look.css shows the one or the other).
  function moreGear(host) {
    if (host.querySelector(".gear-more")) return;
    const z = TEETH.count, side = 2 * Math.ceil(wheel(z).tip + 1), node = document.createElement("i");
    node.className = "gear gear-outline gear-more";
    node.setAttribute("aria-hidden", "true");
    Object.assign(node.style, { width: `${side}px`, height: `${side}px`, margin: `${-side / 2}px 0 0 ${-side / 2}px` });
    node.append(sv("svg", { viewBox: `${-side / 2} ${-side / 2} ${side} ${side}` }, sv("path", { class: "cog", d: outerShape(z) }), ringOf(wheel(z).root - 2.6, "groove"), sv("circle", { class: "round", r: wheel(z).pitch })));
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
    if (gear.seen) sight?.unobserve(host);
    gear.seen = false;
    host.removeAttribute("data-unseen");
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
    gear.b.style.transform = flat() ? "" : turned(rest); // water does not turn, nor does a leaf
    if (gear.small) host.style.transform = fan() ? "" : lasts.out ? off(gear, lasts) : "";
    if (still() || typeof gear.b.animate !== "function") return;
    const goes = () => {
      if (!gear.on || flat()) return;
      const lap = gear.small ? (-TURN * gear.z) / gear.Z : TURN;
      gear.loop = play(gear.b, [{ transform: turned(rest) }, { transform: turned(rest + Math.sign(lap) * TAU) }], { duration: Math.abs(lap), iterations: Infinity }, 0);
      if (host.hasAttribute("data-unseen")) unseen(gear.loop);
    };
    if (gear.on) {
      sight?.observe(host);
      gear.seen = true;
    }
    if (!span) return goes();
    const n = Math.ceil(span / 24), all = Array.from({ length: n + 1 }, (_, i) => gear.at(from + (i / n) * span)), timing = { duration: span };
    if (!flat()) gear.way = [play(gear.b, all.map(({ a }) => ({ transform: turned(a) })), timing, from, goes)];
    if (gear.small && !fan()) gear.way.push(play(host, all.map((at) => ({ transform: off(gear, at) })), timing, from));
  }

  // Puts a wheel on `host` and one on each of `small` around it ({ host, th, on }), and turns them. Asked again and
  // again, it only touches what has changed: whoever goes to work finds the clock first and then goes into the mesh, whoever
  // stops comes out of it and then stands still, and whoever gets another place rolls there. `turn`: which way the whole
  // points. `calm`: they are there at once.
  function set(host, { Z, on, turn = 0, small = [], calm = false }) {
    const t = now(), big = put(host, Z, false), first = calm || still() || held !== null, swung = big.turn === undefined ? 0 : near(turn - big.turn);
    const leaving = small.some(({ host: one, on: runs }) => !runs && one.gear?.on && one.gear.at(t).mesh);
    big.turn = turn;
    big.el.style.setProperty("--turn", `${turn.toFixed(3)}rad`); // a broken ring is whole where its line comes in
    if (big.on !== on) {
      const before = big.at, beat = drive, quick = first || !before;
      let span = quick ? 0 : FIND + SLIP;
      big.on = on;
      if (on) { const own = quick ? { at: beat, span } : find(before, beat, t, wheel(Z).step); big.at = (time) => ({ a: own.at(time) }); big.sure = t + (span = own.span); }
      else if (quick) { const a = before && !still() ? before(t).a : 0; big.at = () => ({ a }); }
      else { const from = t + (leaving ? SLIP : 0), a = lose(before(from).a, speed(before, from), from); big.at = (time) => (time < from ? before(time) : { a: a(time) }); }
      run(host, big, t, span, beat);
    }
    // How far each has to roll, and how fast they do by now. Somebody new comes in beside whoever stands next to them, so the two never touch.
    const roll = small.map(({ host: one, th }) => { const was = !first && one.gear?.small && one.gear.Z === Z && one.gear.at?.(t); return was ? { way: swung + near(th - swung - was.th), v: speed(one.gear.at, t, "th") } : null; });
    const beside = (i) => { for (let by = 1; by < roll.length; by++) for (const j of [i - by, i + by]) if (roll[j]) return roll[j]; return { way: 0, v: 0 }; };
    // Rolling along the teeth turns a wheel several times as fast as it runs, or back. So whoever is in the mesh rolls there only as
    // little as nobody sees; for more they come out first, and everyone waits for that.
    const far = (way) => Math.abs(way) * (1 + TEETH.member / Z) * 1.5 > ((TAU / TURN) * (FIND + SLIP)) / 3;
    const wait = small.some(({ host: one }, i) => roll[i] && far(roll[i].way) && one.gear.at(t).mesh) ? SLIP : 0;
    small.forEach(({ host: one, th, on: runs }, i) => {
      const gear = put(one, TEETH.member, true);
      if (gear.on === runs && gear.th === th && gear.Z === Z) return;
      const before = gear.Z === Z ? gear.at : null, was = before?.(t), { way, v } = roll[i] ?? beside(i), quick = first || (!was && !runs && !way);
      const beat = (time, at = th) => mesh(TEETH.member, Z, at, time);
      // Whoever is on the way to the same place goes on, in step with the others; to another, from the speed they have.
      const stays = was && gear.th === th && !swung, rolls = !quick && !stays && glide(th - way, v, th, 0, FIND + SLIP);
      const place = quick ? () => th : stays ? gear.place : (time) => rolls(time - t - wait);
      // When it is out of the mesh: whoever is on their way out already stays with that, for they set off for their place then.
      const free = !was?.mesh ? t : gear.free > t ? gear.free : t + SLIP;
      let span = quick ? 0 : Math.max(wait + FIND + SLIP, stays ? gear.there - t : 0);
      Object.assign(gear, { on: runs, th, Z, place, far: apart(Z), there: quick ? t : stays ? gear.there : way ? t + wait + FIND + SLIP : t, free: quick ? 0 : free });
      if (quick) {
        const a = runs ? beat : was && !still() ? () => was.a : () => beat(0);
        gear.at = (time) => ({ a: a(time), out: runs ? 0 : OUT, th, mesh: runs });
      } else if (runs && was?.mesh && !far(way)) {
        gear.free = 0;
        gear.at = (time) => ({ a: beat(time, place(time)), out: was.out * (1 - smooth((time - t) / SLIP)), th: place(time), mesh: true });
      } else if (runs) {
        // Not in it yet, or not where they are to be. It gets there first, or it would have to race after the teeth it passes; and the
        // large wheel is in step before it goes in. Somebody new starts out turned so that they only gather speed.
        const least = Math.max(FIND, gear.there - free), start = was?.mesh ? (time) => ({ a: beat(time, was.th) }) : before || (() => ({ a: beat(t + least / 2) }));
        const own = find(start, beat, free, wheel(TEETH.member).step, least), sure = Math.max(free + own.span, big.sure), out = was ? was.out : OUT;
        gear.at = (time) => ({ a: time < free ? start(time).a : own.at(time), out: (out + (OUT - out) * smooth((time - t) / (free - t || SLIP))) * (1 - smooth((time - sure) / SLIP)), th: place(time), mesh: Boolean(was?.mesh && time < free) || time >= sure });
        span = sure - t + SLIP;
      } else if (!was) gear.at = (time) => ({ a: beat(0), out: OUT, th: place(time), mesh: false });
      else {
        const turns = (time) => (was.mesh ? { a: beat(time, place(time)) } : before(time)), a = lose(turns(free).a, speed(turns, free), free);
        gear.at = (time) => ({ a: time < free ? turns(time).a : a(time), out: was.out + (OUT - was.out) * smooth((time - t) / (free - t || SLIP)), th: place(time), mesh: was.mesh && time < free });
      }
      run(one, gear, t, span, beat);
    });
  }
  const near = (a) => a - TAU * Math.round(a / TAU);

  // ---- a meeting's table: its edge and the wheel under it on `host`, whose middle is where the curve's is. The edge, and with it
  // `scene`, where the board is and everyone sits, goes round that middle; the small wheel turns against it; and what has to be
  // read stays level (`leveled`). `plan`: as from meeting(). It rocks while someone is answering; when nobody is any more it
  // comes back to level, and it sets out from there, or from wherever it has got to.
  const STRETCH = 260; // ms: as long as anyone takes to come or go (chat-office.js)
  const leveled = (scene) => [...scene.querySelectorAll(".say")];
  function bench(host, plan, { on, scene, calm = false }) {
    const t = now(), quick = calm || still() || held !== null;
    if (!host.bench) {
      const part = (cls, turn) => { const el = document.createElement("i"), b = document.createElement("b"); el.className = cls; el.setAttribute("aria-hidden", "true"); el.append(b); host.append(el); return { el, b, turn }; };
      const rack = part("rack", (a) => a), pin = part("pinion", (a) => pinion(host.bench.plan, a));
      stand(pin, plan);
      hosts.add(host);
      host.bench = { host, plan, scene, on: null, at: () => ({ a: 0 }), since: 0, from: 0, span: 0, parts: [rack, pin, { b: scene, turn: (a) => a }] };
      scene.bench = host.bench;
      sight?.observe(scene);
    }
    const own = host.bench, before = own.at;
    if (own.plan.cut !== plan.cut) { // of another size: all of it is made anew, and goes on from where it is
      own.plan = plan;
      stand(own.parts[1], plan);
      recast(own);
      if (own.on === on) swing(host); // otherwise below
    } else if (own.plan.key !== plan.key) stretch(own, plan, quick);
    if (own.wet !== wet() || own.fan !== fan()) recast(own);
    if (own.on === on) return level(host);
    own.on = on;
    own.from = t;
    if (still()) {
      const a = before(t).a;
      own.span = 0;
      own.at = () => ({ a });
    } else if (on) {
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
  const stand = ({ el }, { pin }) => Object.assign(el.style, { left: `${pin[0].toFixed(1)}px`, top: `${pin[1].toFixed(1)}px` });
  function recast(own) {
    own.wet = wet();
    own.fan = fan();
    own.parts[0].b.replaceChildren(own.rim = rim(own.plan));
    own.parts[1].b.replaceChildren(...roller(own.plan));
  }
  const rim = (plan) => { const el = document.createElement("i"); el.append(...edge(plan)); return el; };
  // The table gets longer or shorter where it is, on its way or not: of its two edges the longer one comes or goes.
  function stretch(own, plan, quick) {
    const { b } = own.parts[0], old = own.rim, next = own.rim = rim(plan), grows = plan.half > own.plan.half;
    own.plan = plan;
    if (quick || typeof next.animate !== "function") return b.replaceChildren(next);
    b.replaceChildren(...(grows ? [old, next] : [next, old]));
    const run = (grows ? next : old).animate([{ opacity: grows ? 0 : 1 }, { opacity: grows ? 1 : 0 }], { duration: STRETCH, easing: "ease-out", fill: grows ? "none" : "forwards" }), over = () => old.remove();
    run.finished?.then(over, over);
  }
  function swing(host) {
    const own = host.bench;
    for (const part of own.parts) halfway(part);
    level(host, true);
    for (const part of own.parts) sets(own, part);
  }
  // Has one part do what the table does, from the start of its present move on, wherever in that it is by now.
  function sets(own, part) {
    const { from, span, on, since } = own, { b, turn, transform = turned } = part, frames = (n, at) => Array.from({ length: n + 1 }, (_, i) => ({ transform: transform(turn(at(i / n))) }));
    b.style.transform = transform(turn(still() ? own.at(now()).a : 0));
    if (still() || typeof b.animate !== "function") return;
    const goes = () => {
      if (!on) return;
      part.loop = play(b, frames(48, (x) => rock(x * ROCK)), { duration: ROCK, iterations: Infinity }, since);
      if (own.unseen) unseen(part.loop);
    };
    if (span && now() < from + span) part.way = play(b, frames(Math.ceil(span / 24), (x) => own.at(from + x * span).a), { duration: span }, from, goes);
    else goes();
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
    sightOf(scene).removeAttribute("data-unseen");
    scene.bench = null;
    for (const part of host.bench.parts) { halfway(part); part.el ? part.el.remove() : (part.b.style.transform = ""); }
    host.bench = null;
    hosts.delete(host);
  }
  // Takes everything off whoever is not within `world`, or off everyone. Whoever was taken out of the page still has theirs, and
  // what turns them would go on for good.
  function prune(world = null) {
    for (const host of [...hosts]) if (!world?.contains(host)) { bare(host); clear(host); }
  }

  // ---- the chain in motion. `node` lies along the way from the supervisor's middle to the wheel's. Each run is a strip of links
  // whose ends are behind the plates: `b` takes it on by one link again and again, `i` around that by a message's whole way. For
  // that the strips are longer and cut off at both middles; a cut across a turned layer costs a surface of its own on every
  // frame, so there is none while the chain only walks (see `lay`).
  const belts = new Set();
  // A fusee chain: links of two plates like an 8 over the waist of a link of one, with a rivet through both where they meet. Each is a
  // broken line along the whole run: [class, where in a link it begins, what of it there is], in parts of a link.
  const CHAIN = [["inner", 0, null], ["plate-link", -0.19, [0.38, 0.62]], ["bead", -0.19, [0, 0.38, 0, 0.62]], ["rivet", -0.19, [0, 0.38, 0, 0.62]]];
  const strip = (kids) => { const i = document.createElement("i"), b = document.createElement("b"); b.append(sv("svg", {}, ...kids)); i.append(b); return i; };
  // `on`: the wheel turns, and so the chain runs. `long` may change while it does; the links stay where they are.
  function belt(node, { long, from, to, u, on, bench = null, calm = false, enter = false, dock = null, aim = 0, tail = 0 }) {
    const t = now(), first = calm || still() || held !== null;
    let own = node.belt;
    if (own && (own.u !== u || own.wet !== wet() || own.fan !== fan() || own.bench !== bench)) { slack(node); own = null; }
    if (!own) {
      const lines = () => (flat() ? ["pins", "links"] : CHAIN.map(([name]) => name)).map((name) => sv("path", { class: name }));
      own = node.belt = { u, bench, wet: wet(), fan: fan(), flat: flat(), on: null, base: 0, since: 0, at: null, loops: [], way: [], rides: new Set(), free: 0, runs: [strip(lines()), strip(lines())] };
      own.runs.forEach((run, i) => { run.className = i ? "comes" : "goes"; });
      const box = document.createElement("i");
      box.className = `chain${own.flat ? " stream" : ""}${own.fan ? " fn-wire" : ""}`;
      if (own.flat) box.append(sv("svg", { class: "line" }, sv("path", {})));
      box.append(...own.runs);
      node.replaceChildren(box);
      own.box = box;
      own.end = wheel(bench ? bench.plan.z : TEETH.lead).tip;
      belts.add(node);
    }
    const plan = chain({ long, from, to, u, link: own.fan ? FAN_STEP : own.wet ? DROP : LINK }), { step, apart } = plan;
    Object.assign(own, { dock, aim });
    if (own.long !== long || own.to !== to) {
      // It hangs on the wheel: when that gets another place, what lies on the chain keeps its own.
      const by = long - (own.long ?? 0); // one of its links is on the wheel's middle to begin with
      own.base += by;
      for (const ride of own.rides) ride.node.style.left = `${(ride.x += by).toFixed(2)}px`;
      Object.assign(own, { long, from, to, plan, tail });
      Object.assign(own.box.style, { width: `${long}px`, height: `${(apart + step).toFixed(2)}px`, marginTop: `${(-(apart + step) / 2).toFixed(2)}px` });
      lay(own);
      if (!own.flat) {
        for (const part of [own.arm?.node, own.arm?.strap]) part?.remove();
        own.arm = arm(long, own.end, u);
        own.arm.reach(tail);
        own.lit = undefined;
        node.prepend(own.arm.node);
        if (own.arm.strap) node.append(own.arm.strap);
      }
    } else reach(node, tail);
    if (!own.flat && dock && own.foot?.node.parentNode !== dock) { own.foot = foot(own.end, u); own.lit = undefined; dock.replaceChildren(own.foot.node); }
    // The bevels are lit for the way the line points at rest. While a hand draws it aside nothing is drawn anew: a plate that turns takes its grain with it.
    if (!own.flat && own.lit !== aim) for (const part of [own.arm, own.foot]) part?.light(own.lit = aim);
    if (bench) {
      // A pinion turns against the sector. Both pitch circles travel the same distance.
      // Make the strips parts of the bench so start, coast, visibility and loop share its clock.
      own.on = on;
      if (!own.strips) {
        own.strips = own.runs.slice(0, own.flat ? 1 : 2).map((run, i) => ({
          b: run.children[0], transform: along, turn: (a) => (i ? 1 : -1) * wheel(bench.plan.Z).pitch * a,
        }));
        bench.parts.push(...own.strips);
        for (const part of own.strips) sets(bench, part);
      }
      return;
    }
    if (own.on === on) return;
    const before = own.at, quick = first || (!before && !(enter && on));
    own.on = on;
    if (on) {
      // No tooth waits for a link, so it keeps a clock of its own, which is right for where it is once it has gathered speed.
      const w = step / lap(), a = quick || !before ? 0 : before(t).a, v = quick || !before ? 0 : speed(before, t), end = a + ((v + w) / 2) * FIND, run = glide(a, v, end, w, FIND);
      own.since = quick ? 0 : t + FIND - end / w;
      const beat = pace(step, own.since);
      own.at = (time) => ({ a: quick || time >= t + FIND ? beat(time) : run(time - t) });
    }
    else if (quick) { const a = before && !still() ? before(t).a : 0; own.at = () => ({ a }); }
    else { const a = lose(before(t).a, speed(before, t), t); own.at = (time) => ({ a: a(time) }); }
    walk(node, t, quick ? 0 : FIND);
  }
  // Draws both strips, as long as they have to be now. While they only walk no link is ever past the wheel's middle, so none shows
  // beyond a small one and nothing has to be cut off: those that go start a link short of it and end on it, those that come
  // start on it. A message, or finding the clock, takes them further, and until that is over they are longer and cut off.
  function lay(own) {
    const { step, way } = own.plan, dash = 0.01; // of the stream: a drop, drawn by its round ends
    // Both ends of a rocking strip need enough spare links for a full stroke.
    const more = own.bench ? step * (1 + Math.ceil(wheel(own.bench.plan.Z).pitch * SWING / step))
      : own.rides.size ? way : own.way.length ? 2 * step : 0;
    const first = own.base - step * Math.floor(own.base / step) - more + step * Math.round(own.tail / step), whole = Math.round((own.long - first) / step);
    own.box.classList.toggle("hurries", Boolean(more));
    own.box.querySelector(".line path")?.setAttribute("d", `M${own.fan ? Math.min(0, own.tail).toFixed(1) : 0} 0H${own.long}`); // in fan it does not stretch, and reaches back to the dial
    if (!own.flat) return own.runs.forEach((run, i) => {
      const paths = run.querySelectorAll("path"), wide = (whole - (i ? 0 : 1)) * step + more;
      CHAIN.forEach(([, from, dash], k) => {
        paths[k].setAttribute("d", `M${(first + from * step).toFixed(2)} 0h${(wide + (0.15 - from) * step).toFixed(2)}`);
        if (dash) paths[k].setAttribute("stroke-dasharray", dash.map((part, n) => ((part || 0.002) * step - (n && !dash[n - 1] ? 0.002 * step : 0)).toFixed(3)).join(" "));
      });
    });
    own.runs.forEach((run, i) => {
      const [pins, links] = run.querySelectorAll("path"), d = `M${(first - dash / 2).toFixed(2)} 0h${((whole - (i ? 0 : 1)) * step + more + dash).toFixed(2)}`;
      pins.setAttribute("d", d);
      links.setAttribute("d", d);
      for (const path of [pins, links]) path.setAttribute("stroke-dasharray", `${dash.toFixed(3)} ${(step - dash).toFixed(3)}`);
    });
  }
  // Someone on their way to another place, or from it, may be further off than what is hidden behind the supervisor can make up for. Then
  // the near end of their line is taken back, or let out, by `tail` until they are there.
  function reach(node, tail = 0) {
    const own = node.belt;
    if (!own || own.tail === tail) return;
    own.tail = tail;
    lay(own);
    own.arm?.reach(tail);
  }
  const along = (x) => `translateX(${x.toFixed(2)}px)`;
  const halt = (own, node) => { for (const one of [...own.loops, ...own.way]) drop(one); sight?.unobserve(node); node.removeAttribute("data-unseen"); own.loops = []; own.way = []; };
  function walk(node, from, span) {
    const own = node.belt, { step } = own.plan, part = (a) => a - step * Math.floor(a / step);
    halt(own, node);
    own.runs.forEach((run, i) => {
      const b = run.children[0], way = i ? -1 : 1, rest = own.on ? 0 : part(own.at(from + span + 1).a);
      b.style.transform = along(way * rest);
      if (still() || typeof b.animate !== "function" || (own.flat && i)) return; // a stream runs one way; only what is said comes back in it
      const goes = () => {
        if (!own.on) return;
        own.loops.push(play(b, [{ transform: along(0) }, { transform: along(way * step) }], { duration: lap(), iterations: Infinity }, own.since));
        if (node.hasAttribute("data-unseen")) unseen(own.loops.at(-1));
      };
      if (!span) return goes();
      const n = Math.ceil(span / 24), a = own.at(from).a, whole = a - part(a);
      const find = play(b, Array.from({ length: n + 1 }, (_, k) => ({ transform: along(way * (own.at(from + (k / n) * span).a - whole)) })), { duration: span }, from, () => { own.way = own.way.filter((one) => one !== find); goes(); if (!own.way.length) lay(own); });
      own.way.push(find);
    });
    lay(own);
    if (own.on && own.loops.length + own.way.length) sight?.observe(node);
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
    if (!own || still() || held !== null || typeof node.animate !== "function") return;
    const t = Math.max(now() + delay, own.free), { step, way, out, back: home } = own.plan, sign = back ? -1 : 1;
    // On a rocking chain only the message travels end to end. Never accelerate the pinion.
    const off = own.base + sign * (own.bench ? 0 : own.at(t).a);
    // The link nearest to where one sets off, and never one that is in sight there.
    const x = off + step * (back ? Math.ceil((home - off) / step) : Math.floor((out - off) / step));
    const mark = document.createElement("b"), ride = { node: mark, x, t, back, run: null };
    mark.className = `ride ride-${kind}`;
    mark.style.left = `${x.toFixed(2)}px`;
    own.free = t + RUSH;
    own.runs[back ? 1 : 0].append(mark);
    own.rides.add(ride);
    if (own.bench) {
      ride.run = play(mark, [{ opacity: 1, transform: along(0) }, { opacity: 1, transform: along(sign * way) }], { duration: RUSH, easing: "cubic-bezier(.35, 0, .65, 1)" }, t);
      ride.over = () => { if (own.rides.delete(ride)) drop(ride.run); mark.remove(); };
      ride.run.run.finished?.then(ride.over, ride.over);
      return;
    }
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
    if (own.bench) {
      for (const part of own.strips) halfway(part);
      own.bench.parts = own.bench.parts.filter((part) => !own.strips.includes(part));
    }
    for (const ride of [...own.rides]) ride.over();
    own.box.remove();
    own.arm?.node.remove();
    own.arm?.strap?.remove();
    own.foot?.node.remove();
    belts.delete(node);
    node.belt = null;
  }

  // Motion was turned off or on again: everyone stands where the clock began, in the mesh, or runs.
  function refresh(keepSwing = false) {
    for (const node of belts) {
      const own = node.belt;
      if (still()) for (const ride of [...own.rides]) ride.over();
      if (own.bench) continue;
      if (own.on) own.at = ((beat) => (t) => ({ a: beat(t) }))(pace(own.plan.step, own.since));
      walk(node, now(), 0);
    }
    if (!keepSwing) for (const el of document.querySelectorAll(".rack")) {
      const host = el.parentNode, own = host.bench;
      if (!own) continue;
      // Freeze all parts at the same angle. On resume, ease from there even if a reply ended meanwhile.
      const { on, scene } = own;
      own.on = null;
      bench(host, own.plan, { on, scene });
    }
    for (const el of document.querySelectorAll(".gear")) {
      const host = el.parentNode, gear = host.gear;
      if (!gear) continue;
      // Whoever was on the way is there.
      const { th } = gear, beat = gear.small ? (time) => mesh(gear.z, gear.Z, th, time) : drive, end = gear.on ? null : gear.at(Infinity);
      gear.at = gear.on ? (time) => ({ a: beat(time), out: 0, th, mesh: true }) : () => end;
      Object.assign(gear, { place: () => th, sure: 0, there: 0, free: 0 });
      run(host, gear, now(), 0, beat);
    }
  }
  // Another theme: everyone's rim, table and line is made anew where it is, and nobody moves.
  function recut() {
    for (const host of hosts) {
      const { gear, bench } = host;
      if (gear) fit(gear);
      if (bench) recast(bench);
    }
    for (const node of [...belts]) { const { long, from, to, u, on, bench, dock, aim, tail } = node.belt; belt(node, { long, from, to, u, on, bench, calm: true, dock, aim, tail }); }
    refresh(true);
  }
  // Who sits at a meeting, by place, when `max` are seen at most: whoever is at their answer, then who waits for a reply, then who
  // answered last, and among equals as they are listed. Whoever sits there stays, in their place, until someone is there who
  // comes before them: a poll alone moves nobody.
  function crowdPick(items, prev = [], max = CROWD_SEATS) {
    const seated = new Set(prev), rank = ({ ask, run, done }) => (ask ? 1 : run ? 0 : done ? 2 : 3);
    const all = items.map((item, i) => ({ key: item.key, i, rank: rank(item), out: seated.has(item.key) ? 0 : 1, at: item.done ? item.lastAt || 0 : 0 }));
    const pick = [...all].sort((a, b) => a.rank - b.rank || a.out - b.out || b.at - a.at || a.i - b.i).slice(0, max).sort((a, b) => a.i - b.i).map(({ key }) => key), want = new Set(pick);
    const kept = pick.length < prev.length ? prev.filter((key) => want.has(key)) : prev.map((key) => (want.has(key) ? key : null)), stay = new Set(kept), fresh = pick.filter((key) => !stay.has(key));
    const slots = Array.from({ length: pick.length }, (_, i) => kept[i] || fresh.shift());
    return { slots, hidden: items.length - slots.length };
  }
  return { recut, M, RIM, FACE, OUT, TEETH, TURN, LAP, RUSH, TABLE, SWING, ROCK, SETTLE, CROWD_AT, CROWD_SEATS, wheel, tooth, outline, outerOutline, sector, drive, mesh, apart, team, meeting, zone, pinned, crowdPick, rock, pinion, hands, chain, pace, set, leaf, unleaf, fanHalf, bare, moreGear, bench, level, clear, prune, belt, reach, REACH, send, slack, hold, refresh };
})();

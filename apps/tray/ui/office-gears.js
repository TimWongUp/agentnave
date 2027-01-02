"use strict";
// Clockwork's gears. Whoever answers to the supervisor is a large wheel and a lead's members are small ones around it. A
// meeting sits at a sector gear: the part of a very large wheel that is a table's width, rocked to and fro by a pinion. All
// have teeth of one size, so any two mesh. The supervisor drives every large wheel and every pinion by a chain, and what is
// said between them rides on a link of it. The supervisor's own dial shows the time.
// In tide the same circles are water, all of it out of the sea round the supervisor's island: it runs down a channel to whoever
// is at work and round them, and when they are done it goes back (`wet`). In fan they are thin circles and straight lines, and a
// lead's members are the leaves of a fan (`fan`). Who stands where and how large is the same in all three.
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
  // In tide it is a channel, and the current in it has a swell every CREST, one of which goes by in DRIFT. In fan it is a straight
  // line, and its dots are as far apart as FAN_STEP, one of which goes by in FAN_LAP.
  const LINK = 5, APART = 6.4, LAP = 2400, RUSH = 1700, CREST = 24, DRIFT = 2600, FAN_STEP = 44, FAN_LAP = 2600;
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

  // A spring let go `a` from its rest with speed `v`: where it is after `t`, and how fast. All that hangs on one goes by this: who comes
  // and goes in tide and in fan, the blocks, and the camera (chat-office.js, whose times are in seconds).
  function sprung(a, v, t, { pull, drag }) {
    const z = drag / 2, w = Math.sqrt(pull - z * z), b = (v + z * a) / w, e = Math.exp(-z * t), c = Math.cos(w * t), s = Math.sin(w * t);
    return [e * (a * c + b * s), e * ((b * w - z * a) * c - (a * w + z * b) * s)];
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
      for (const loop of target.belt?.loops || target.bench?.parts.map((part) => part.loop) || [target.gear?.loop, target.gear?.swells]) if (loop) unseen(loop, !isIntersecting);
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
  // ---- what the rims are made of. Clockwork cuts teeth. Tide is a shallow channel on the same circles: the ground of it, and around
  // whoever is at work the water that fills it, with two swells on it, one behind the other, that end where the teeth would (`flow` has
  // it come and go). Fan has a thin circle around a lead or a direct report, and its members are leaves of a fan (`leaf`). Neither of
  // the two has anything that turns (`flat`).
  const wet = () => root.dataset.officeTheme === "tide", fan = () => root.dataset.officeTheme === "fan", flat = () => wet() || fan();
  const waves = (...kids) => { const box = document.createElement("i"); box.className = "waves"; box.append(...kids); return box; };
  // How high a swell is, from -1.3 to 1.3, `x` of the way from one crest to the next: crests are narrower than the troughs between them.
  const crest = (x) => Math.cos(TAU * x) + 0.29 * Math.cos(2 * TAU * x);
  // A ring of `n` swells, `high` above and below `base`, with a round hole.
  const swell = (hole, base, high, n, from = 0) => `M${Array.from({ length: 24 * n }, (_, i) => spot(base + high * crest(i / 24 + from), (i / 24 / n) * TAU)).join("L")}Z${round(hole, 0)}`;
  // [how many, where between crest and trough, how high, how deep the channel goes in] and ms for all of them to go round once
  const SWELLS = { lead: [15, 147.5, 2.6, 138], member: [8, 48.1, 1.4, 42.4] }, ROUND = 18000;
  // The ground under it, as far as the water goes: [how high the last wave has left its mark on it, how uneven that is, grains, stones].
  const GROUND = { lead: [148.6, 1.5, 120, 19], member: [48.4, 0.9, 42, 9] };
  const any = (i, k) => { const x = Math.sin(i * 127.1 + k * 311.7) * 43758.5453; return x - Math.floor(x); }; // the same each time
  const grains = (n, low, high, from = 0, to = TAU) => Array.from({ length: n }, (_, i) => `M${spot(low + (high - low) * (0.14 + 0.72 * any(i, 1)), from + ((i + 0.8 * any(i, 2)) / n) * (to - from))}h.01`).join("");
  // A reef: rocks of all sizes between two radii, none with a smooth side, and gaps between them that no water could be led through.
  function reef(n, low, high, from = 0, to = TAU) {
    const size = Array.from({ length: n }, (_, i) => 0.5 + 1.5 * any(i, 11) ** 1.4), all = size.reduce((sum, one) => sum + one, 0);
    let a = from;
    return size.map((one, i) => {
      const wide = (one / all) * (to - from), b = a + wide * (0.72 + 0.14 * any(i, 4)), tall = (high - low) * (0.72 + 0.34 * any(i, 12)), many = one > 1.2 ? 5 : 3, at = (k) => a + (b - a) * k, rim = [];
      for (let j = 0; j <= many; j++) rim.push(spot(low + tall * (j && j < many ? 0.72 + 0.3 * any(i, 20 + j) : 0.46), at((j + (j && j < many ? 0.5 * any(i, 30 + j) - 0.25 : 0)) / many)));
      for (let j = 2; j >= 0; j--) rim.push(spot(low + tall * (0.04 + 0.2 * any(i, 40 + j)), at(0.06 + 0.44 * j)));
      a += wide;
      return `M${rim.join("L")}Z`;
    }).join("");
  }
  const breaks = (n, base, high, from = 0, to = n) => Array.from({ length: to - from }, (_, i) => { const a = ((i + from) / n) * TAU, by = 1.05 / n; return `M${spot(base + high * 0.2 - 2.2, a - by)}Q${spot(base + high * 1.1 - 1.3, a)} ${spot(base + high * 0.2 - 2.2, a + by)}`; }).join("");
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
    const grad = (id, tag, attrs, stops) => sv(tag, { id, gradientUnits: "userSpaceOnUse", ...attrs }, ...stops.map(([offset, cls, much = 1]) => sv("stop", { offset, class: cls, "stop-opacity": much })));
    const across = (r) => ({ x1: -r * LIGHT[0], y1: -r * LIGHT[1], x2: r * LIGHT[0], y2: r * LIGHT[1] });
    painted = sv("svg", { class: "paint", width: 0, height: 0, "aria-hidden": "true" }, sv("defs", {},
      grad("gear-gleam", "linearGradient", across(146), [[0, "s-gleam"], [0.3, "s-none"], [0.7, "s-none"], [1, "s-dim"]]),
      grad("gear-drop", "radialGradient", { cx: 0, cy: 0, r: 164 }, [[0.9, "s-drop"], [1, "s-drop0"]]),
      grad("gear-drop-s", "radialGradient", { cx: 0, cy: 0, r: 60 }, [[0.82, "s-drop"], [1, "s-drop0"]]),
      grad("gear-gold", "linearGradient", across(8), [[0, "s-gold-hi"], [0.5, "s-gold"], [1, "s-gold-lo"]]),
      grad("gear-steel", "linearGradient", across(7), [[0, "s-screw-hi"], [0.45, "s-screw"], [1, "s-screw-lo"]]),
      grad("moat-lead", "radialGradient", { cx: 0, cy: 0, r: 150 }, [[0.918, "sw-shoal"], [0.945, "sw-body"]]),
      grad("moat-member", "radialGradient", { cx: 0, cy: 0, r: 50 }, [[0.846, "sw-shoal"], [0.9, "sw-body"]]),
      ...Object.entries({ live: "sw-edge", lull: "s-lull-line", ask: "s-ask-line", sand: "s-sand-line" }).map(([name, cls]) => grad(`neck-${name}`, "linearGradient", { x1: 145.4, y1: 0, x2: 157.4, y2: 0 }, [[0, cls, 0], [0.24, cls], [0.76, cls], [1, cls, 0]])),
      grad("neck-up", "linearGradient", { x1: 145, y1: 0, x2: 158, y2: 0 }, [[0, "s-lull"], [1, "sw-body"]]), grad("neck-down", "linearGradient", { x1: 145, y1: 0, x2: 158, y2: 0 }, [[0, "sw-body"], [1, "s-lull"]]),
      ...[["lead", 172, 0.895], ["member", 62, 0.93]].flatMap(([name, r, from]) => Object.entries({ body: "sw-body", edge: "sw-edge", lull: "s-lull", line: "s-lull-line" }).map(([part, cls]) => grad(`inlet-${name}-${part}`, "radialGradient", { cx: 0, cy: 0, r }, [[from, cls], [1, cls, 0]]))),
      grad("float-glass", "radialGradient", { cx: 9, cy: 15, r: 64 }, [[0, "s-float-hi"], [0.55, "s-float"], [1, "s-float-lo"]]),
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

  const moat = (out, hole, small) => sv("path", { class: `sw-moat${small ? " small" : ""}`, d: round(out, 0) + round(hole, 1) });
  // Tide: on the ground lies the water, and both are there all the time; which of them is seen, and how, is a matter of the state (office-look.css).
  // `pond` is the same water when nothing moves in it: flat to its edge, with the sky on it.
  const sky = (low, high, n, from = 0, to = TAU) => Array.from({ length: n }, (_, i) => { const r = low + (high - low) * [0.3, 0.68, 0.46][i % 3], a = from + ((i + 0.15 + 0.5 * any(i, 7)) / n) * (to - from), by = (9 + 9 * any(i, 8)) / r; return `M${spot(r, a)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 1 ${spot(r, a + by)}`; }).join("");
  function disc(z, small, gear) {
    const r = Math.ceil(wheel(z).tip + 1), box = (cls, ...kids) => sv("svg", { ...(cls && { class: cls }), viewBox: `${-r} ${-r} ${2 * r} ${2 * r}` }, ...kids);
    if (fan()) {
      if (small) {
        const { body, arc } = slice(gear?.th ?? 0, fanHalf(gear?.halfStep));
        return [box("", sv("path", { class: "fn-slice-body", d: body }), sv("path", { class: "fn-slice-arc", d: arc }))];
      }
      const sweep = box("fn-run-sweep", sv("path", { class: "fn-run-arc", d: `M${at2(144, -Math.PI / 2 - 1)}A144 144 0 0 1 ${at2(144, -Math.PI / 2)}` }), sv("circle", { class: "fn-run-dot", cx: 0, cy: -144, r: 2.8 }));
      return [box("", sv("circle", { class: "fn-ring-glow", r: 148.5 }), sv("circle", { class: "fn-ring", r: 144, pathLength: 360 }), sv("circle", { class: "fn-ring-in", r: 140 })), sweep];
    }
    if (!wet()) return [box("", ...cog(z, small))];
    const size = small ? "member" : "lead", [n, base, high, hole] = SWELLS[size], [top, rough, many, rocks] = GROUND[size], out = base + high * 1.3 + 0.3;
    const ground = box("ground", ringOf(hole, "edge"), sv("path", { class: "sand", "fill-rule": "evenodd", d: swell(hole, top, rough, n, 0.25) }), sv("path", { class: "grains", d: grains(many, hole, top) }), sv("path", { class: "reef", d: reef(rocks, hole, top + rough) }));
    const swells = box("swells", ...[0.5, 0].map((from, i) => sv("path", { class: `swell s${i}`, "fill-rule": "evenodd", d: swell(base - 4, base + 0.35 - 0.7 * i, high, n, from) })), sv("path", { class: "sw-froth", d: breaks(n, base, high) }));
    return [ground, waves(box("", moat(base - 2, hole, small)), swells, box("pond", ringOf((hole + out) / 2, "pool", { "stroke-width": (out - hole).toFixed(1) }), sv("path", { class: "sky", d: sky(hole, out, small ? 5 : 11) }), ringOf(out - 0.6, "brim")))];
  }
  // A table's edge and the wheel under it. In tide the table floats: under it is water, which swells while someone is at their answer,
  // and that lies on a glass float, as fishing nets have them. Its seal is off the middle, so it is seen to roll. In fan they
  // are an arc and a circle.
  const bow = (r, half) => `M${(-r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}A${r.toFixed(2)} ${r.toFixed(2)} 0 0 0 ${(r * Math.sin(half)).toFixed(2)} ${(r * Math.cos(half)).toFixed(2)}`;
  function edge({ Z, half }) {
    if (fan()) {
      const { pitch, root } = wheel(Z), near = root - RIM + 3, far = pitch - INK / 2;
      const line = (cls, r) => sv("svg", { class: cls }, sv("path", { d: bow(r, half) }));
      const bed = line("fn-table-bed", (near + far) / 2 - 3);
      bed.style.setProperty("--wide", `${(far - near + 6).toFixed(1)}px`);
      return [bed, line("fn-table-arc", far)];
    }
    if (!wet()) { // the rack of a striking work: a rim crossed out as the wheels are
      const { root, step } = wheel(Z), low = root - RIM + 3.1, high = root - 3.2, mid = (low + high) / 2, n = Math.max(1, Math.round((2 * (half - step)) / (78 / mid))), to = half - step * 0.8;
      return [sv("svg", {}, sv("path", { class: "cog", "fill-rule": "evenodd", d: sector(Z, half) + slots(n, low, high, 6, Math.PI / 2 - to, Math.PI / 2 + to) }), sv("path", { class: "groove", d: bow(root - 1.3, half - 1 / root) }))];
    }
    const { pitch, root } = wheel(Z), near = root - RIM + 3, far = pitch - INK / 2;
    const line = (cls, r, more) => sv("path", { class: cls, d: bow(r, half), ...more }), mid = (near + far) / 2, wide = { "stroke-width": (far - near).toFixed(1) }, ends = [Math.PI / 2 - half, Math.PI / 2 + half], many = half * far; // it points down
    const n = Math.round((2 * half * far) / 30), high = 1.9, steps = 16 * n, at = (r, i) => { const a = half - (2 * half * i) / steps; return `${(r * Math.sin(a)).toFixed(2)} ${(r * Math.cos(a)).toFixed(2)}`; };
    const sea = (from, i) => sv("path", { class: `swell s${i}`, d: `${bow(near - 1, half)}L${Array.from({ length: steps + 1 }, (_, k) => at(far - 1.3 * high + high * crest(k / 16 + from), k)).join("L")}Z` });
    const mark = `M${Array.from({ length: steps + 1 }, (_, k) => at(far - 1.4 + 1.1 * crest(k / 16 + 0.25), k)).join("L")}`;
    return [sv("svg", { class: "shore" }, line("bed", mid, wide), sv("path", { class: "mark", d: mark }), sv("path", { class: "grains", d: grains(Math.round(many / 4), near, far, ...ends) }), sv("path", { class: "reef", d: reef(Math.max(3, Math.round(many / 27)), near + 1, far + 1, ...ends) })),
      waves(sv("svg", { class: "swells" }, sea(0.5, 0), sea(0, 1), line("shoal", near + 0.6)), sv("svg", { class: "pond" }, line("pool", mid, wide), sv("path", { class: "sky", d: sky(near, far, Math.max(3, Math.round(many / 42)), ...ends) }), line("brim", far)))];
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
    paint();
    const r = wheel(z).pitch - INK / 2, seal = sv("g", { class: "arbor", transform: "translate(0 -21)" }, ringOf(7.6, "seal"), ringOf(4.2, "seal in"));
    return [sv("svg", {}, ringOf(r, "drop", { fill: "url(#float-glass)" }), seal)];
  }
  // The light on it, which stays where it is while it rolls.
  const shine = ({ z }) => { const r = wheel(z).pitch - INK / 2, arc = (k, a, b) => `M${at2(k * r, a)}A${(k * r).toFixed(1)} ${(k * r).toFixed(1)} 0 0 1 ${at2(k * r, b)}`; return sv("svg", { class: "shine" }, sv("path", { class: "window", d: arc(0.78, -2.75, -1.95) }), sv("path", { class: "through", d: arc(0.84, 0.35, 1.6) })); };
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
    dry(gear);
    gear.el.remove();
    gear.spout?.remove();
    for (const one of gear.passes || []) one.drop();
    for (const ghost of gear.gone?.values() || []) bare(ghost);
    gear.uncounted?.over();
    if (gear.more) uncount(gear, true);
    host.gear = null;
    hosts.delete(host);
    host.style.transform = "";
    if (host.classList.contains("gone")) host.remove();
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
  function set(host, { Z, on, turn = 0, small = [], more = null, calm = false }) {
    const t = now(), big = put(host, Z, false), first = calm || still() || held !== null, swung = big.turn === undefined ? 0 : near(turn - big.turn);
    const leaving = !wet() && small.some(({ host: one, on: runs }) => !runs && one.gear?.on && one.gear.at(t).mesh);
    big.turn = turn;
    big.rest = more;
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
    if (wet()) return gather(host, { Z, small, more, first, swung });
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

  // ---- in tide: whoever a lead calls in is a drop out of the water round that lead. The ring bulges, the bulge swells to a drop and pulls
  // out as far as its neck lets it, which draws it back; the drop opens, and there they are. Who goes is taken back the same way.
  // All of that is two numbers and a place: `th` where on the lead's ring, `g` how large (past 1: how far it is pulled out) and `f` how far
  // open. Drop, neck and figure are drawn from the same ones at the same times, so nothing comes apart, and whatever is decided
  // meanwhile goes on from where they are and as fast as they are.
  const DROP = 48, FORM = 1100, AFTER = 210, SHIFT = 640, LAG = 110, GONE = 460, WASH = 300; // px: how large one is; ms: until it is at rest; the figure after the drop; a move; one drop after another; to go; and to be reached by the water before that
  const GROW = [0.0072, 0.5, FORM], OPEN = [0.0115, 0.62, FORM - AFTER], SLIDE = [0.0105, 0.74, SHIFT]; // how quick (1/ms), how soon it is calm, and when at the latest (ms)
  // From a place and a speed to another place the way water does: a little past it and back.
  const spring = (from, v, to, [w, z, span]) => { const by = { pull: w * w, drag: 2 * z * w }; return (t) => (t <= 0 ? from : t >= span ? to : to + (1 - smooth(4 * (t / span) - 3)) * sprung(from - to, v, t, by)[0]); };
  const NECK_AT = 147.5; // where on the lead's ring a neck begins: that end of it stays
  // Between two rings, from x = 142 on the one to 160 on the other, in px from the lead's middle.
  // Water begins inside the lead's ring, sand only at its shore, so it never lies on water.
  const SAND_D = "M146.7 -15Q151.6 -5.5 156 -12.5L160.6 -10.5A43.2 43.2 0 0 0 160.6 10.5L156 12.5Q151.6 5.5 146.7 15A147.5 147.5 0 0 0 146.7 -15Z";
  const NECK_D = "M141.3 -14L146.7 -15Q151.6 -5.5 156 -12.5L160.6 -10.5A43.2 43.2 0 0 0 160.6 10.5L156 12.5Q151.6 5.5 146.7 15L141.3 14A142 142 0 0 0 141.3 -14Z", BANK_D = "M146.7 -15Q151.6 -5.5 156 -12.5M146.7 15Q151.6 5.5 156 12.5";
  function spout(big, gear) {
    if (gear.spout?.parentNode === big.el) return;
    gear.spout?.remove();
    const part = (cls, d = NECK_D) => sv("svg", { class: cls }, sv("path", { class: "body", d }), sv("path", { class: "bank", d: BANK_D }));
    gear.spout = box("spout", part("dry", SAND_D), ...(gear.b ? [(gear.drink = box("drink", part("")))] : []));
    big.el.append(gear.spout);
  }
  // How everything of one stands. `far`: where its middle is at rest, `R`: how large it is.
  function pose({ th: rest, far, R }, { th, g, f }) {
    const s = clamp(g, 0, 1), deep = g < 0.3 ? 13 * (1 - g / 0.3) ** 2 : 0, r = far + R * (g - 1) - deep, pull = g < 1 ? 0.34 * g * (1 - g) : 0.55 * (g - 1);
    const long = (far - R - 1.5 + Math.max(0, g - 1) * R - NECK_AT) / 7, wide = clamp(0.3 + 1.7 * g, 0, 1) * (g > 1 ? 1 - 1.5 * (g - 1) : 1) * (R < DROP ? 0.8 : 1);
    return {
      at: `translate(${(r * Math.cos(th) - far * Math.cos(rest)).toFixed(2)}px, ${(r * Math.sin(th) - far * Math.sin(rest)).toFixed(2)}px)`,
      drop: `${turned(th)} scale(${(s * (1 + pull)).toFixed(4)}, ${(s * (1 - pull)).toFixed(4)}) ${turned(-th)}`,
      face: `scale(${Math.min(f, 0.02 + s).toFixed(4)})`,
      neck: `${turned(th)} translateX(${NECK_AT}px) scale(${(long * clamp(g / 0.14, 0, 1)).toFixed(4)}, ${wide.toFixed(4)}) translateX(${-NECK_AT}px)`,
    };
  }
  const facesOf = (host) => [...host.querySelectorAll(":scope > :is(.finished-face, .label, .say)")];
  const whole = () => ({ g: 1, f: 1 });
  const placeOf = (one, time) => ({ th: one.slide(time), ...one.grow(time) });
  // It is where it belongs, and nothing of it moves any more.
  function settled(one) {
    one.way = [];
    one.ends = 0;
    one.core?.remove();
    one.core = null;
    if (one.spout) one.spout.style.transform = pose(one, { th: one.th, g: 1, f: 1 }).neck;
    one.host.style.transform = one.b ? "" : "translate(-50%, -50%)";
    if (!one.b) return;
    one.el.style.transform = "";
    for (const face of facesOf(one.host)) face.style.transform = "";
  }
  // Has everything of it do what its numbers say, from now until `ends`.
  function act(one, over = null) {
    const t = now(), span = one.ends - t, n = Math.ceil(span / 20);
    for (const run of one.way) drop(run);
    if (span <= 0 || still() || typeof one.host.animate !== "function") { settled(one); return over?.(); }
    const all = Array.from({ length: n + 1 }, (_, i) => { const put = placeOf(one, t + (i / n) * span); return { put, ...pose(one, put) }; }), timing = { duration: span, fill: "both" };
    const go = (node, how, then) => play(node, all.map((at) => ({ transform: how(at) })), timing, t, then), ready = () => { settled(one); over?.(); };
    one.way = [go(one.spout, ({ neck }) => neck)];
    if (!one.b) { one.way.push(go(one.host, ({ at, put: { g } }) => `translate(-50%, -50%) ${at} scale(${clamp(g, 0, 1).toFixed(4)})`, ready)); return; }
    if (all.some(({ put }) => put.g !== 1 || put.f !== 1)) {
      one.way.push(go(one.el, ({ drop: how }) => how), ...facesOf(one.host).map((face) => go(face, ({ face: how }) => how)));
      // Inside the ring there is water as well until the figure has opened it.
      if (!one.core && (over || all[0].put.f < 1)) one.el.append((one.core = disk(Math.ceil(wheel(one.z).tip + 1), "core", ringOf(SWELLS.member[3] + 0.5, "drop"), sv("path", { class: "sky", d: "M-25 -19A32 32 0 0 1 -6 -31" }))));
      if (one.core) { const open = all.findIndex(({ put }) => put.f > 1.05), shut = (i) => (over ? all[i].put.f > 0.99 : open >= 0 && i >= open); one.way.push(play(one.core, steps(all.map((_, i) => shown(!shut(i)))), timing, t)); }
    }
    one.way.push(go(one.host, ({ at }) => at, ready));
  }
  // Puts a lead's members along that lead's ring. Who is there already goes round on it to make room, and who is new waits to be let out of it
  // until the water is there (`fill`). `more`: where the number of the others stands.
  function gather(host, { Z, small, more, first, swung }) {
    const t = now(), big = host.gear;
    big.gone ||= new Map();
    const move = (one, th) => {
      if (one.th === th) return false;
      const was = one.slide ? one.slide(t) : null;
      const from = was === null ? th : th - swung - near(th - swung - was), v = was === null ? 0 : (one.slide(t + 1) - one.slide(t - 1)) / 2, goes = spring(from, v, th, SLIDE);
      const quick = first || was === null || Math.abs(from - th) < 1e-4;
      one.th = th;
      one.slide = quick ? () => th : (time) => goes(time - t);
      if (!quick) one.ends = Math.max(one.ends, t + SHIFT);
      return true;
    };
    const born = (one) => { // not there yet: `fill` says from when on
      one.born = Infinity;
      one.grow = (time) => { const x = time - one.born; return { g: GREW(x), f: OPENED(x - AFTER) }; };
    };
    let late = 0;
    for (const { host: one, th, on } of small) {
      const ghost = big.gone.get(one.dataset.key);
      if (ghost && !one.gear) regain(big, ghost, one);
      const gear = put(one, TEETH.member, true), fresh = !gear.grow || gear.Z !== Z;
      Object.assign(gear, { host: one, Z, on, lead: big, far: apart(Z), R: DROP, ends: gear.ends || 0, way: gear.way || [] });
      spout(big, gear);
      const moved = move(gear, th);
      if (fresh && !first) { born(gear); gear.late = LAG * late++; gear.ends = Infinity; }
      else if (fresh) gear.grow = whole;
      if (moved || fresh) gear.due = true;
      if (first) { gear.ends = 0; gear.grow = whole; }
    }
    rest(big, first, move, born);
    for (const one of big.passes || []) one.go(); // whoever it is for is somewhere else by now
  }
  // The number of the others stands on the same shore.
  function rest(big, first, move, born) {
    const had = big.more, more = big.rest;
    if (!more) return had && uncount(big, first);
    const one = had || (big.more = { way: [], ends: 0, grow: whole, R: wheel(TEETH.count).pitch });
    Object.assign(one, { host: more.host, far: more.r, says: more.host.firstElementChild?.textContent });
    spout(big, one);
    const moved = move(one, more.th);
    if (!had && !first) { born(one); one.born = now() + LAG; one.ends = one.born + FORM; }
    if (first) one.ends = 0;
    if (moved || !had || first) act(one);
  }
  // Nobody is left to count: it goes as whoever is taken off does, and only its image, for the button is hidden by now.
  function uncount(big, quick) {
    const one = big.more, { host, spout } = one, t = now(), was = one.grow(t).g, v = (one.grow(t + 1).g - one.grow(t - 1).g) / 2, into = host.closest(".pod");
    for (const run of one.way) drop(run);
    host.style.transform = "";
    big.more = null;
    if (quick || still() || !into || typeof host.animate !== "function") return spout.remove();
    const ghost = host.cloneNode(true), back = glide(was, v, 0, -1.6 / GONE, GONE);
    ghost.hidden = false;
    if (ghost.firstElementChild) ghost.firstElementChild.textContent = one.says; // it says 0 by now
    ghost.inert = true;
    ghost.classList.add("gone");
    ghost.setAttribute("aria-hidden", "true");
    into.append(ghost);
    act(Object.assign(one, { host: ghost, ends: t + GONE, grow: (time) => ({ g: clamp(back(time - t), 0, 1.3), f: 1 }) }), (one.over = () => { for (const run of one.way) drop(run); ghost.remove(); spout.remove(); big.uncounted = null; }));
    big.uncounted = one;
  }
  const GREW = spring(0, 0, 1, GROW), OPENED = spring(0, 0, 1, OPEN);
  // Someone is taken off the canvas (ChatSwarm.stand): their place in the page is another's by now, so what is taken back is their image, with the
  // water that was theirs. `into`: the team's own element.
  function part(host, into) {
    const gear = host?.gear, big = gear?.lead;
    if (!wet() || !gear?.small || !big?.el.isConnected || still() || held !== null || typeof host.animate !== "function") return;
    const t = now(), ghost = host.cloneNode(true), key = host.dataset.key, before = gear.grow, was = before(t), v = { g: (before(t + 1).g - before(t - 1).g) / 2, f: (before(t + 1).f - before(t - 1).f) / 2 };
    for (const run of gear.way) drop(run);
    settledFaces(host);
    for (const node of [...ghost.children]) if (node.classList.contains("gear")) node.remove();
    for (const name of ["data-key", "id", "title", "aria-label"]) ghost.removeAttribute(name);
    ghost.classList.add("gone");
    ghost.classList.remove("sel");
    ghost.inert = true;
    ghost.setAttribute("aria-hidden", "true");
    hand(gear, host, ghost);
    Object.assign(ghost.style, { left: `calc(var(--lx) + ${(gear.far * Math.cos(gear.th) - FACE / 2).toFixed(1)}px)`, top: `calc(var(--ly) + ${(gear.far * Math.sin(gear.th) - FACE / 2).toFixed(1)}px)`, transform: "" });
    into.append(ghost);
    ghost.from = host;
    host.ghost = ghost;
    big.gone.set(key, ghost);
    // Who sits on dry ground is fetched by the water first, if there is any.
    const dryUp = !gear.sea || gear.sea.to === 0, wait = dryUp && big.el.hasAttribute("data-water") && was.g > 0.5 ? WASH : 0;
    if (wait) drink(gear, true, { span: WASH });
    const shut = glide(was.f, v.f, 0, 0, 0.5 * GONE), back = glide(was.g, v.g, 0, -1.6 / GONE, GONE);
    gear.grow = (time) => { const x = time - t - wait; return x <= 0 ? before(Math.min(time, t + wait)) : { g: clamp(back(x), 0, 1.3), f: Math.max(0, shut(x)) }; };
    gear.ends = t + wait + GONE;
    act(gear, () => { if (big.gone.get(key) === ghost) big.gone.delete(key); bare(ghost); });
  }
  const settledFaces = (host) => { for (const face of facesOf(host)) face.style.transform = ""; host.style.transform = ""; };
  // What is someone's own goes to another element: their image, or from that back to them.
  function hand(gear, from, to) {
    if (gear.seen) { sight?.unobserve(from); sight?.observe(to); }
    from.gear = null;
    hosts.delete(from);
    to.append(gear.el);
    to.gear = gear;
    gear.host = to;
    hosts.add(to);
  }
  // Called in again before they were gone: they come back from as far as that had got.
  function regain(big, ghost, host) {
    const gear = ghost.gear, t = now(), was = gear.grow(t), v = (gear.grow(t + 1).g - gear.grow(t - 1).g) / 2, goes = spring(was.g, v, 1, GROW), open = spring(was.f, 0, 1, OPEN);
    for (const run of gear.way) drop(run);
    hand(gear, ghost, host);
    big.gone.delete(host.dataset.key);
    ghost.remove();
    gear.grow = (time) => ({ g: Math.max(0, goes(time - t)), f: Math.max(0, open(time - t)) });
    gear.ends = t + FORM;
    gear.due = true;
  }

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
    for (const node of [own.shine, own.pool]) node?.remove();
    if (!own.wet) return;
    own.parts[1].el.append((own.shine = shine(own.plan)));
    own.parts[1].el.prepend((own.pool = pool(own.plan)));
  }
  // The water it floats in, out of the channel on one side and on to what is under the table.
  const pool = ({ z, Z }) => { const r = wheel(z).pitch + 5.5, up = wheel(z).pitch - INK / 2, side = 0.62, x = (r * Math.sin(side)).toFixed(1), y = (-r * Math.cos(side)).toFixed(1), wide = (r * Math.sin(side) + 15).toFixed(1); return sv("svg", { class: "sw-pool" }, ringOf(r, "sw-line"), sv("path", { class: "sw-fill", d: `M-${wide} ${-up - 3}Q-${x} ${-up + 1} -${x} ${y}A${r} ${r} 0 1 0 ${x} ${y}Q${x} ${-up + 1} ${wide} ${-up - 3}Z` })); };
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
  // In tide `water` says how far it comes, and who has it there (see `flow`).
  function belt(node, { long, from, to, u, on, bench = null, calm = false, enter = false, dock = null, aim = 0, tail = 0, water = null }) {
    const t = now(), first = calm || still() || held !== null, z = bench ? bench.plan.z : TEETH.lead, whose = bench;
    if (wet()) bench = null; // a stream runs one way, whatever it leads to
    let own = node.belt;
    if (own && (own.u !== u || own.wet !== wet() || own.fan !== fan() || own.bench !== bench)) { slack(node); own = null; }
    if (!own) {
      const lines = () => (wet() ? ["sw-back", "sw-fill", "sw-core", "sw-glint", "sw-froth"] : fan() ? ["pins", "links"] : CHAIN.map(([name]) => name)).map((name) => sv("path", { class: name }));
      own = node.belt = { u, bench, wet: wet(), fan: fan(), flat: flat(), on: null, base: 0, since: 0, at: null, loops: [], way: [], rides: new Set(), free: 0, runs: Array.from({ length: wet() ? 1 : 2 }, () => strip(lines())) };
      own.runs.forEach((run, i) => { run.className = i ? "comes" : "goes"; });
      const box = document.createElement("i");
      box.className = `chain${own.wet ? " stream" : own.fan ? " fn-wire" : ""}`;
      if (own.flat) box.append(sv("svg", { class: "line" }, sv("path", {}), ...(own.wet ? [sv("path", {})] : []))); // in tide its banks, and the water between them
      box.append(...own.runs);
      node.replaceChildren(box);
      own.box = box;
      own.sea = pond();
      own.end = wheel(z).tip;
      if (own.wet) channel(own);
      belts.add(node);
    }
    const plan = chain({ long, from, to, u, link: own.fan ? FAN_STEP : own.wet ? CREST : LINK }), { step, apart } = plan;
    Object.assign(own, { dock, aim, whose, water, drives: on });
    if (own.long !== long || own.to !== to) {
      // It hangs on the wheel: when that gets another place, what lies on the chain keeps its own.
      const by = long - (own.long ?? 0); // one of its links is on the wheel's middle to begin with
      own.base += by;
      for (const ride of own.rides) ride.node.style.left = `${(ride.x += by).toFixed(2)}px`;
      Object.assign(own, { long, from, to, plan, tail });
      if (own.wet) { own.tide.style.width = `${long}px`; if (own.sea.runs.length) own.sea.to = null; } // what is on its way goes on from where it is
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
          b: strand(run), transform: along, turn: (a) => (i ? 1 : -1) * wheel(bench.plan.Z).pitch * a,
        }));
        bench.parts.push(...own.strips);
        for (const part of own.strips) sets(bench, part);
      }
      return;
    }
    if (own.wet) {
      if (dock && own.mouth.parentNode !== dock) dock.replaceChildren(own.mouth);
      fill(node, first);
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
    const { step, way } = own.plan;
    // Both ends of a rocking strip need enough spare links for a full stroke.
    const more = own.bench ? step * (1 + Math.ceil(wheel(own.bench.plan.Z).pitch * SWING / step))
      : own.rides.size ? way : own.way.length ? 2 * step : 0;
    const first = own.base - step * Math.floor(own.base / step) - more + step * Math.round(own.tail / step), whole = Math.round((own.long - first) / step);
    own.box.classList.toggle("hurries", Boolean(more));
    for (const path of own.box.querySelectorAll(".line path")) path.setAttribute("d", `M${own.fan ? Math.min(0, own.tail).toFixed(1) : 0} 0H${own.long}`); // in fan it does not stretch, and reaches back to the dial
    if (!own.flat) return own.runs.forEach((run, i) => {
      const paths = run.querySelectorAll("path"), wide = (whole - (i ? 0 : 1)) * step + more;
      CHAIN.forEach(([, from, dash], k) => {
        paths[k].setAttribute("d", `M${(first + from * step).toFixed(2)} 0h${(wide + (0.15 - from) * step).toFixed(2)}`);
        if (dash) paths[k].setAttribute("stroke-dasharray", dash.map((part, n) => ((part || 0.002) * step - (n && !dash[n - 1] ? 0.002 * step : 0)).toFixed(3)).join(" "));
      });
    });
    // Fan's are dots: each a stroke of next to no length, which its round ends draw.
    if (own.fan) return own.runs.forEach((run, i) => {
      const dot = 0.01, d = `M${(first - dot / 2).toFixed(2)} 0h${((whole - (i ? 0 : 1)) * step + more + dot).toFixed(2)}`;
      for (const path of run.querySelectorAll("path")) { path.setAttribute("d", d); path.setAttribute("stroke-dasharray", `${dot.toFixed(3)} ${(step - dot).toFixed(3)}`); }
    });
    // The current: a swell behind and one before it, deeper in the middle, and what it takes along, drawn out the way it runs. It ends
    // under whoever it leads to, however far it has run, and on the other side of no one.
    const u = own.u, [pins, links, core, glint, froth] = own.runs[0].querySelectorAll("path"), count = whole + Math.round(more / step), xy = (x, y) => `${(first + x * step).toFixed(2)} ${(y * u).toFixed(2)}`;
    const body = (wide, high, from) => { const n = 12 * count, side = (way) => Array.from({ length: n + 1 }, (_, i) => { const k = way < 0 ? i : n - i; return xy(k / 12, way * (wide + high * crest(k / 12 + from + (way > 0 ? 0.5 : 0)))); }).join("L"); return `M${side(-1)}L${side(1)}Z`; };
    const streaks = (list) => Array.from({ length: count }, (_, i) => list.map(([at, y, tail, wide]) => { const x = i + at; return `M${xy(x - tail, y)}Q${xy(x - 0.3 * tail, y - wide)} ${xy(x, y - 0.6 * wide)}Q${xy(x + 0.05, y)} ${xy(x, y + 0.6 * wide)}Q${xy(x - 0.3 * tail, y + wide)} ${xy(x - tail, y)}Z`; }).join("")).join("");
    pins.setAttribute("d", body(WIDE, 0.62, 0.5));
    links.setAttribute("d", body(WIDE - 0.5, 0.62, 0));
    core.setAttribute("d", `M${xy(0, 0)}H${(first + count * step).toFixed(2)}`);
    glint.setAttribute("d", streaks([[0.32, 2.3, 0.5, 0.5], [0.95, -0.2, 0.62, 0.55]]));
    froth.setAttribute("d", streaks([[0.5, -1.7, 0.42, 0.62], [0.8, 1.5, 0.3, 0.5]]));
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
  const along = (x) => `translateX(${x.toFixed(2)}px)`, strand = (run) => run.querySelector("b");
  const halt = (own, node) => { for (const one of [...own.loops, ...own.way]) drop(one); sight?.unobserve(node); node.removeAttribute("data-unseen"); own.loops = []; own.way = []; };
  function walk(node, from, span) {
    const own = node.belt, { step } = own.plan, part = (a) => a - step * Math.floor(a / step);
    halt(own, node);
    own.runs.forEach((run, i) => {
      const b = strand(run), way = i ? -1 : 1, rest = own.on ? 0 : part(own.at(from + span + 1).a);
      b.style.transform = along(way * rest);
      if (still() || typeof b.animate !== "function" || (own.fan && i)) return; // in fan they run one way; only what is said comes back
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
    if (!own.wet) for (const ride of own.rides) { drop(ride.run); carry(own, ride); }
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
    const t = Math.max(now() + delay, own.free), sign = back ? -1 : 1;
    if (own.wet) return float(own, kind, sign, t);
    const { step, way, out, back: home } = own.plan;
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
  // On water it floats. What it is can be told by its shape: what is asked of someone goes out in a bottle, as the one on the supervisor's desk; what
  // they found comes back as a shell; a question is a float, like the one that then stands at whoever asks; and what failed is a piece of a wreck.
  const CARGO = {
    bottle: () => [sv("path", { class: "glass", d: "M-8.6 -3.9H2.6C5 -3.9 5.6 -1.9 7.4 -1.8H10V1.8H7.4C5.6 1.9 5 3.9 2.6 3.9H-8.6C-10.2 3.9 -10.8 2.9 -10.8 0S-10.2 -3.9 -8.6 -3.9Z" }), sv("path", { class: "letter", d: "M-7.6 -1.9H1.6V1.9H-7.6Z" }), sv("path", { class: "cork", d: "M9.8 -1.5H12.6V1.5H9.8Z" })],
    shell: () => [sv("path", { class: "shell", d: "M-5.6 -1.7L-7.4 -2.9V2.9L-5.6 1.7C-3.4 5.6 1 7.6 4 6.4C5.2 5.9 5 4.6 5.9 3.9C7 3.1 6.5 1.6 7.1 0C6.5 -1.6 7 -3.1 5.9 -3.9C5 -4.6 5.2 -5.9 4 -6.4C1 -7.6 -3.4 -5.6 -5.6 -1.7Z" }), sv("path", { class: "ribs", d: "M-5 0H5.4M-4.6 -1L3.9 -3.9M-4.6 1L3.9 3.9" })],
    buoy: () => [ringOf(6, "buoy"), sv("path", { class: "belt", d: "M-5.7 1.8Q0 4.8 5.7 1.8" }), sv("path", { class: "gleam", d: "M-3.5 -1.8A4 4 0 0 1 -.7 -3.9" })],
    wreck: () => [sv("path", { class: "wood", d: "M-10 -2.9L-3 -3.4L1.4 -2.7L8.8 -3.3L6.4 -1L9.6 .5L7 3L-1 2.6L-8.4 3.2L-7 .7L-9.4 -.6Z" }), sv("path", { class: "crack", d: "M-5.4 -.6L-1 -.1L1.6 -1M1 1.2L5 .8" })],
  };
  const SENT = { dispatch: "bottle", forward: "bottle", return: "shell", ask: "buoy", failed: "wreck" };
  const cargo = (kind, back) => { // a bottle is the longest of them; the others are as wide
    const node = document.createElement("b"), what = SENT[kind] || "bottle";
    node.className = `ride ride-${kind}`;
    node.append(sv("svg", { viewBox: what === "bottle" ? "-14 -8 28 16" : "-10.5 -6 21 12", class: back ? "back" : "" }, ...CARGO[what]()));
    return node;
  };
  const SAIL = (x) => 0.35 * x + 0.65 * smooth(x), rocks = (x) => `rotate(${(7 * Math.sin(x * 11)).toFixed(1)}deg)`;
  function float(own, kind, sign, t) {
    const ends = [DEEP, own.long - own.end + 9], [from, to] = sign < 0 ? ends.toReversed() : ends, node = cargo(kind, sign < 0);
    own.mouth.append(node);
    own.free = t + RUSH;
    const ride = { node, t, run: null, at: (time) => from + (to - from) * SAIL(clamp((time - t) / RUSH, 0, 1)), over() { if (own.rides.delete(ride)) drop(ride.run); node.remove(); } };
    own.rides.add(ride);
    sail(own, ride);
  }
  // It keeps to the water: behind the front of what comes, and before that of what goes. It rises where it sets off and sinks where it arrives.
  function sail(own, ride) {
    const t = Math.max(now(), ride.t), span = ride.t + RUSH - t, n = Math.ceil(span / 30), far = own.long - own.end + 9;
    if (span <= 0) return;
    drop(ride.run);
    ride.run = play(ride.node, Array.from({ length: n + 1 }, (_, i) => {
      const time = t + (i / n) * span, p = own.sea.at ? own.sea.at(time) : 0, x = Math.min(ride.at(time), p < 1 ? front(own, p) - 12 : Infinity);
      return { transform: `${along(x)} ${rocks((time - ride.t) / RUSH)} ${shown(clamp(Math.min(x - DEEP, far - x) / 13, 0, 1))}` };
    }), { duration: span, fill: "both" }, t, () => ride.over());
  }
  // Between a lead and a member there is only the neck: it drifts along the lead's ring to that and on into the member's, or the same way back.
  const PASS = 1150;
  function pass(host, kind, back, delay = 0) {
    const gear = host.gear || host.ghost?.gear, big = gear?.lead, t0 = now();
    if (!wet() || !gear?.small || !big || still() || held !== null || !big.el.hasAttribute("data-water") && !big.el.hasAttribute("data-met")) return;
    const t = Math.max(t0 + delay, gear.said || 0, gear.born > t0 - FORM && Number.isFinite(gear.born) ? gear.born + 0.3 * FORM : 0), node = cargo(kind, false), side = near(big.turn + Math.PI - gear.th) < 0 ? -1 : 1, turnAt = 0.66;
    gear.said = t + PASS + 200;
    // Where it is at x of the way out to the member: round to their neck, and through that.
    const spotAt = (x) => { const a = side * 0.62 * (1 - clamp(x / turnAt, 0, 1)) ** 1.15, r = 144.4 + 13.4 * smooth((x - turnAt + 0.16) / (1.16 - turnAt)); return [r * Math.cos(a), r * Math.sin(a)]; };
    const one = { run: null, drop() { drop(one.run); node.remove(); big.passes.delete(one); }, go() {
      const from = Math.max(now(), t), span = t + PASS - from, n = Math.ceil(span / 30);
      if (span <= 0) return;
      drop(one.run);
      one.run = play(node, Array.from({ length: n + 1 }, (_, i) => {
        const time = from + (i / n) * span, k = (time - t) / PASS, x = back ? 1 - k : k, [px, py] = spotAt(x), [ax, ay] = spotAt(Math.min(1, x + 0.01)), [bx, by] = spotAt(Math.max(0, x - 0.01)), dir = Math.atan2(ay - by, ax - bx) + (back ? Math.PI : 0);
        return { transform: `${turned(gear.slide(time))} translate(${px.toFixed(2)}px, ${py.toFixed(2)}px) ${turned(dir)} ${rocks(k)} ${shown(clamp(Math.min(x, 1 - x) / 0.12, 0, 1))}` };
      }), { duration: span, fill: "both" }, from, one.drop);
    } };
    big.el.append(node);
    (big.passes ||= new Set()).add(one);
    one.go();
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
    if (own.wet) { ebbed(own.sea); own.mouth.remove(); if (own.water.bench) { setFlag(own.water.bench.host, "data-water", false); met(own.water.bench.host, own.water.bench.pool, false); } }
    own.box.remove();
    own.arm?.node.remove();
    own.arm?.strap?.remove();
    own.foot?.node.remove();
    belts.delete(node);
    node.belt = null;
  }

  // ---- in tide: how the water comes and goes. It is one body, from the sea by way of the channel round whoever is there, so there is one number
  // for how far it has got: 0 nowhere, 1 to the end of the channel, 2 all round them. Everything is drawn from that, and whatever is
  // decided meanwhile goes on from where it is. What only moves with its edge is there only while it does.
  const WIDE = 4.5, POUR = 1150, EBB = 1000, SOAK = 900, SWEEP = 430; // half a channel, in sizes of the text; ms: in, and out again, for all of the way; until the ground is dry; round a small one
  const DEEP = 262, SEEN = DIAL - 22, NECK = 344; // where the sea is that it comes from, from where on the channel can be seen, and how far the mouth goes into it
  const box = (cls, ...kids) => { const node = document.createElement("i"); node.className = cls; node.append(...kids); return node; };
  const disk = (r, cls, ...kids) => sv("svg", { class: cls, viewBox: `${-r} ${-r} ${2 * r} ${2 * r}` }, ...kids);
  let mouths = 0;
  // The stream of a line: `tide` ends where the water does, and `hold` keeps what is in it in its place. And where it leaves the sea: a
  // mouth, over the edge of the dial, whose colours are those of the sea around that, by how far out they are.
  function channel(own) {
    const run = own.runs[0], b = strand(run);
    own.hold = box("sw-hold", b);
    own.tide = box("sw-tide", own.hold);
    run.prepend(own.tide);
    const h = WIDE * own.u, core = (2.2 * own.u).toFixed(1), id = `mouth-${++mouths}`, R = NECK, s = h + 13, xy = (x, y) => `${x.toFixed(1)} ${y.toFixed(1)}`, from = (r) => Math.sqrt(r ** 2 - s ** 2), side = (way) => `${xy(from(274), way * s)}Q${xy(279, way * (h + 1))} ${xy(303, way * h)}`;
    const grade = (name, ...list) => sv("radialGradient", { id: id + name, gradientUnits: "userSpaceOnUse", cx: 0, cy: 0, r: R }, ...list.map(([r, cls, much = 1]) => sv("stop", { offset: (r / R).toFixed(4), class: cls, "stop-opacity": much })));
    own.neck = box("sw-hold", sv("svg", {}, sv("defs", {}, grade("a", [DEEP, "td-sea3", 0], [DEEP + 3, "td-sea3"], [276, "sw-body"], [300, "sw-out"], [R, "sw-out", 0]), grade("b", [269, "sw-edge", 0], [275, "sw-edge"], [303, "sw-edge"], [326, "sw-edge", 0]), grade("c", [270, "sw-deep", 0], [286, "sw-deep", 0.34], [306, "sw-deep", 0.34], [R, "sw-deep", 0])),
      sv("path", { fill: `url(#${id}a)`, d: `M${xy(from(DEEP), -s)}L${side(-1)}H${R}V${h.toFixed(1)}H303Q${xy(279, h + 1)} ${xy(from(274), s)}L${xy(from(DEEP), s)}Z` }), sv("path", { fill: `url(#${id}c)`, d: `M268 ${(-h - 5).toFixed(1)}Q276 ${-core} 300 ${-core}H${R}V${core}H300Q276 ${core} 268 ${(h + 5).toFixed(1)}Z` }),
      sv("path", { class: "sw-bank", stroke: `url(#${id}b)`, d: [-1, 1].map((way) => `M${side(way)}H330`).join("") })));
    own.mouth = box("sw-mouth", box("sw-neck", own.neck));
  }
  // Where it comes in to a ring: over the swells there, from one bank to the other. `r`: of the ring, `h`: half of what comes in, `out`: how far off that is.
  function inlet(r, h, flare, out, size) {
    const a = Math.asin((h + flare) / r), x = r + out, corner = (way) => at2(r, way * a), bend = (way) => `${(r + out * 0.3).toFixed(1)} ${(way * (h + flare * 0.06)).toFixed(1)}`, end = (way) => `${x.toFixed(1)} ${(way * h).toFixed(1)}`;
    return [sv("path", { fill: `url(#inlet-${size}-body)`, d: `M${at2(r - 5, -a)}L${corner(-1)}Q${bend(-1)} ${end(-1)}L${end(1)}Q${bend(1)} ${corner(1)}L${at2(r - 5, a)}Z` }), sv("path", { class: "sw-bank", stroke: `url(#inlet-${size}-edge)`, d: [-1, 1].map((way) => `M${corner(way)}Q${bend(way)} ${end(way)}`).join("") })];
  }
  // One of the two halves it comes round a ring in, or along under a table: what goes round is cut off at the line between them, so as it turns
  // it comes out from there. `way`: 1 clockwise; `phase`: where a crest is at the end, so it is the swell that runs there from then on.
  function half(way, small, phase, foam, flat) {
    const [n, root, rise, hole] = SWELLS[small ? "member" : "lead"], base = flat ? root + rise * 1.3 : root, high = flat ? 0 : rise, r = Math.ceil(wheel(small ? TEETH.member : TEETH.lead).tip + 1), steps = 180, over = 0.02, mid = (hole + base) / 2, deep = (base - hole) / 2;
    const line = (up, from) => Array.from({ length: steps + 1 }, (_, i) => { const a = way * (-over + ((Math.PI + 2 * over) * i) / steps); return [a, base + up + high * crest(((a - phase) / TAU) * n + from)]; });
    const ring = (up, from, low) => { const all = line(up, from), end = all.at(-1)[0], tip = end + (way * (deep * 1.3)) / mid; return `M${all.map(([a, at]) => spot(at, a)).join("L")}Q${spot(base + 1, tip)} ${spot(mid, tip)}Q${spot(hole, tip)} ${spot(low, end)}${all.toReversed().map(([a]) => `L${spot(low, a)}`).join("")}Z`; };
    const edge = `M${line(-0.35, 0).map(([a, at]) => spot(at, a)).join("L")}`, head = way * (Math.PI + over + (deep * 0.9) / mid), blob = (r, by, size) => { const [x, y] = [r * Math.cos(head - (way * by) / mid), r * Math.sin(head - (way * by) / mid)]; return bead(x, y, size); };
    const k = deep / 5, kids = [sv("path", { class: "swell s0", d: ring(0.35, 0.5, hole) }), sv("path", { class: `sw-moat${small ? " small" : ""}`, d: ring(-0.35, 0, hole) }), sv("path", { class: "sw-line", d: edge })];
    if (foam) kids.push(sv("path", { class: "sw-surf", d: [[mid + 4.4 * k, 1, 2.9], [mid + 1.5 * k, -2, 3.4], [mid - 1.8 * k, -1.4, 3.1], [mid - 4 * k, 1.5, 2.4], [mid + 2.4 * k, 4.5, 2.2], [mid - 1.6 * k, 5.4, 1.9], [mid + 4 * k, 8.5, 1.5], [mid - 3.4 * k, 10, 1.3]].map(([at, by, size]) => blob(at, by * k, size * k)).join("") }));
    const turn = box("sw-turn", disk(r, "", ...kids)), cut = box("sw-half", turn), at = way > 0 ? r - 0.5 : 0;
    Object.assign(cut.style, { top: `${at}px`, height: `${r + 0.5}px` });
    Object.assign(turn.style, { top: `${-at}px`, height: `${2 * r}px` });
    return { cut, turn, goes: (p) => `${turned(way * (clamp(p - 1, 0, 1) - 1) * Math.PI)} ${shown(p > 1)}` };
  }
  // The same under a table: along its edge, from over the float to either end.
  function reachOut(plan, way, foam, flat) {
    const { pitch, root } = wheel(plan.Z), near = root - RIM + 3, far = pitch - INK / 2, high = flat ? 0 : 1.9, n = Math.round((2 * plan.half * far) / 30), steps = 8 * n, side = plan.half + 0.004, p = (r, a) => `${(way * r * Math.sin(a)).toFixed(2)} ${(r * Math.cos(a)).toFixed(2)}`;
    const top = (from) => Array.from({ length: steps + 1 }, (_, i) => { const a = -0.002 + (side * i) / steps; return p(far - 1.3 * high + high * crest((((plan.half - way * a) / (2 * plan.half)) * n + from) % 1), a); });
    const shut = `L${p(near - 1, side - 0.002)}A${near - 1} ${near - 1} 0 0 ${way > 0 ? 1 : 0} ${p(near - 1, -0.002)}Z`, W = far * Math.sin(plan.half) + 14, from = near * Math.cos(plan.half) - 12, tall = far + 8 - from, a = side - 0.004, k = (far - near) / 10;
    const kids = [sv("path", { class: "swell s0", d: `M${top(0.5).join("L")}${shut}` }), sv("path", { class: "swell s1", d: `M${top(0).join("L")}${shut}` })];
    if (foam) kids.push(sv("path", { class: "sw-surf", d: [[2, 0, 3.2], [5, -2, 3.6], [8.4, 0.5, 3], [4, 5, 2.2], [7.6, 6.4, 1.8]].map(([up, by, size]) => { const [x, y] = p(near + up * k, a - (by * k) / far).split(" ").map(Number); return bead(x, y, size * k); }).join("") }));
    const turn = box("sw-turn", sv("svg", {}, ...kids)), cut = box("sw-half", turn), x = way > 0 ? -0.5 : -W;
    Object.assign(cut.style, { left: `${x}px`, top: `${from}px`, width: `${W + 0.5}px`, height: `${tall}px` });
    Object.assign(turn.style, { left: `${-x}px`, top: `${-from}px` });
    return { cut, turn, goes: (p) => `${turned(way * (1 - clamp(p - 1, 0, 1)) * plan.half)} ${shown(p > 1)}` };
  }
  // Has `sea` go to `to`, `wait` ms from now: `lengths` of both parts of its way (px), `parts(rising, end)` what moves with it until then,
  // [node, how it stands at p], and `rest(p)` how everything is once it is there. Nothing in it fades: headless
  // WebKit, for one, does not paint that.
  function flow(sea, to, { quick, lengths: [a, b], wait = 0, span: most = null, parts, rest }) {
    const t = now(), from = sea.at ? sea.at(t) : 0;
    if (sea.to === to && !(quick && sea.runs.length)) return;
    sea.to = to;
    ebbed(sea);
    const far = (p) => (p < 1 ? p * a : a + (p - 1) * b), back = (s) => (s < a ? s / a : 1 + (s - a) / b), way = far(to) - far(from), rising = way > 0;
    if (quick || Math.abs(way) < 0.5) { sea.at = () => to; return rest(to); }
    // Out of the sea at a rush, and slower as there is more of it to fill.
    const all = most ?? (rising ? POUR : EBB), span = all * Math.sqrt(clamp(Math.abs(way) / (a + b), 0.12, 1)), ease = (x) => (rising ? 0.45 * x + 0.55 * smooth(x) : smooth(x));
    sea.at = (time) => { const x = clamp((time - t - wait) / span, 0, 1); return x === 1 ? to : clamp(back(far(from) + way * ease(x)), 0, 2); };
    sea.ends = t + wait + span;
    sea.temps = [];
    const n = Math.ceil(span / 30), moving = parts(rising, sea);
    let left = moving.length;
    for (const [node, goes] of moving) {
      node.style.transform = goes(to);
      const one = play(node, steps(Array.from({ length: n + 1 }, (_, i) => goes(sea.at(t + wait + (i / n) * span)))), { duration: span, fill: "both" }, t + wait, () => { sea.runs = sea.runs.filter((run) => run !== one); if (!--left) { const { temps } = sea; rest(to); leave(sea, temps); } });
      sea.runs.push(one);
    }
  }
  // Whoever a line leads to moves it along as they go. The mouth stays with the sea, but its water ends where that of the line does.
  const drift = ({ belt: own }, off) => { const by = own.sea.runs.length ? `${off.toFixed(2)}px` : "0px"; if (own.off !== by) own.mouth.style.setProperty("--off", (own.off = by)); };
  const pond = () => ({ at: null, to: 0, runs: [], temps: [], ends: 0 });
  function ebbed(sea) { for (const one of sea.runs) drop(one); for (const node of sea.temps) node.remove(); sea.runs = []; sea.temps = []; }
  // What is seen for a while after that, fades and is gone.
  const fading = new Map(), gone = (node) => { drop(fading.get(node)); fading.delete(node); node.remove(); };
  const fades = (node, duration, offset = 0) => { fading.set(node, play(node, [{ opacity: 1 }, ...(offset ? [{ opacity: 1, offset }] : []), { opacity: 0 }], { duration }, now(), () => gone(node))); };
  // What showed its edge goes, over what stays.
  function leave(sea, nodes) {
    for (const node of nodes) if (sea.to === 0 || node.className === "sw-head") node.remove(); else fades(node, 260);
  }
  // The ground it has been on is dark for a while.
  const soaked = (node, before, span) => { before.prepend(node); fades(node, span + SOAK, span / (span + SOAK)); };
  const dry = (gear) => { if (gear.sea) ebbed(gear.sea); drop(gear.swells); drop(gear.fading); if (gear.el.door) met(gear.el, gear.el.door, false); for (const name of ["data-water", "data-lull", "data-settles"]) setFlag(gear.el, name, false); gear.swells = gear.sea = gear.keepOf = gear.fading = gear.fade = null; gear.lull = false; };
  // How a ring is at p of its water: all of it, or none; the swells go round on the clock, so what has come round fits on to them.
  function ring(host, gear, full) {
    setFlag(gear.el, "data-water", full);
    swells(host, gear, full && !gear.lull);
  }
  function swells(host, gear, on) {
    if (on && gear.swells && !still()) return;
    drop(gear.swells);
    gear.swells = null;
    const el = gear.b.querySelector(".swells");
    if (!on || !el || still() || typeof el.animate !== "function") return;
    if (!gear.seen) { sight?.observe(host); gear.seen = true; }
    gear.swells = play(el, [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }], { duration: ROUND, iterations: Infinity }, 0);
    if (host.hasAttribute("data-unseen")) unseen(gear.swells);
  }
  // The same water with nobody at work in it: its swells lie down, and it is flat and pale. `one`: whose it is; `el` has the mark of it, `over` what it
  // does to what runs there.
  const LULL = 620;
  function lull(one, el, on, quick, over = () => {}) {
    if (Boolean(one.lull) === on && !(quick && one.fading)) return;
    const pond = el.querySelector(".pond"), t = now(), from = one.fade ? one.fade(t) : on ? 0 : 1, to = on ? 1 : 0, span = LULL * Math.abs(to - from);
    one.lull = on;
    drop(one.fading);
    one.fading = one.fade = null;
    for (const node of [el, one.spout]) if (node) setFlag(node, "data-lull", on);
    setFlag(el, "data-settles", false);
    if (!on) over(true);
    if (quick || !pond || !span || still() || !el.hasAttribute("data-water") || typeof pond.animate !== "function") return over(!on);
    one.fade = (time) => from + (to - from) * clamp((time - t) / span, 0, 1);
    setFlag(el, "data-settles", true);
    one.fading = play(pond, [{ opacity: from }, { opacity: to }], { duration: span }, t, () => { one.fading = one.fade = null; setFlag(el, "data-settles", false); over(!on); });
  }
  // Where it comes in to a ring is open as long as there is any water in there.
  const met = (host, node, on) => { setFlag(host, "data-met", on); if (node) node.style.transform = ""; };
  const door = (host, node, opens = (k) => `scaleY(${k})`) => { setFlag(host, "data-met", true); return [node, (p) => opens(+clamp((p - 1) * 12, 0, 1).toFixed(3))]; };
  const bead = (x, y, r) => `M${(x + r).toFixed(1)} ${y.toFixed(1)}a${r.toFixed(2)} ${r.toFixed(2)} 0 1 0 ${(-2 * r).toFixed(2)} 0a${r.toFixed(2)} ${r.toFixed(2)} 0 1 0 ${(2 * r).toFixed(2)} 0Z`;
  // What is not there yet, or no longer, is so from one frame to the next, and does not grow out of its middle.
  const none = (at) => at.endsWith("scale(0)"), steps = (list) => list.map((transform, i) => ({ transform, easing: none(transform) !== none(list[i + 1] ?? transform) ? "step-end" : "linear" }));
  const shown = (k) => `scale(${+Number(k).toFixed(3)})`;
  const setFlag = (node, name, on) => { if (node.hasAttribute(name) !== Boolean(on)) node.toggleAttribute(name, Boolean(on)); };
  // The halves of a ring whose water comes in at angle `at`, as parts of what goes on.
  function around(gear, at, rising, sea, t) {
    const whirl = (TAU * ((rising ? sea.ends : t) % ROUND)) / ROUND, halves = [1, -1].map((way) => half(way, gear.small, whirl - at, rising, gear.lull)), r = Math.ceil(wheel(gear.z).tip + 1), flood = box(`sw-flood${gear.lull ? " lull" : ""}`, ...halves.map(({ cut }) => cut));
    flood.style.transform = turned(at);
    gear.b.after(flood);
    sea.temps.push(flood);
    if (!rising) { const [, base, , hole] = SWELLS[gear.small ? "member" : "lead"]; soaked(box("sw-soaked", disk(r, "", sv("path", { class: "sw-damp", "fill-rule": "evenodd", d: round(base, 0) + round(hole, 1) }))), gear.el, sea.ends - t); }
    return halves.map(({ turn, goes }) => [turn, goes]);
  }
  // The water round a member, out of the lead's ring by way of the neck between the two: 1 is as far as through that, 2 all round.
  function drink(one, on, { wait = 0, span = SWEEP, quick = false }) {
    const pool = (one.sea ||= pond()), { host } = one, at = one.th + Math.PI, t = now();
    flow(pool, on ? 2 : 0, {
      quick, wait, span, lengths: [34, Math.PI * 47],
      rest(p) { setFlag(one.spout, "data-water", p > 0); one.drink.style.transform = ""; ring(host, one, p > 1); if (p > 1) lull(one, one.el, one.calm, quick, (live) => swells(host, one, live)); },
      parts(rising, sea) { setFlag(one.spout, "data-water", true); ring(host, one, false); return [...around(one, at, rising, sea, t), [one.drink, (p) => `scaleX(${clamp(p, 0, 1).toFixed(4)})`]]; },
    });
    if (one.sea.to === 2 && !one.sea.runs.length) lull(one, one.el, one.calm, quick, (live) => swells(host, one, live));
  }
  function fill(node, quick) {
    const own = node.belt, { water, sea } = own, { level, still: calm = false, gear = null, bench = null, small = [] } = water, { u, long } = own, t = now(), end = own.end - 5;
    paint();
    if (gear && gear.keepOf !== own) { // made for this channel
      gear.keepOf = own;
      gear.el.keep?.remove();
      gear.el.door = disk(Math.ceil(wheel(gear.z).tip + 1), "sw-inlet", ...inlet(147.2, WIDE * u - 0.4, 11, 25, "lead"), sv("path", { class: "sw-froth", d: `M${at2(139.6, -0.13)}A139.6 139.6 0 0 1 ${at2(139.6, 0.13)}L${at2(141.4, 0.06)}Q${at2(140.4, 0)} ${at2(141.8, -0.05)}Z` }));
      gear.el.append((gear.el.keep = box("keep", box("turned", gear.el.door))));
    }
    if (bench && bench.doorOf !== own) {
      bench.doorOf = own;
      bench.door?.remove();
      bench.pool.append((bench.door = sv("g", {}, sv("g", {}, ...inlet(wheel(bench.plan.z).pitch + 5.5, WIDE * u - 0.4, 7, 12, "member")))));
    }
    if (bench) bench.door.firstChild.style.transform = turned(water.at); // the outer one goes along as somebody draws the line aside
    // Theirs comes in from the lead's as that goes by, and is gone again before the lead's is, which then still carries what they report.
    const falls = level < 2 && sea.at?.(t) > 1, members = (from) => {
      let last = 0;
      for (const { host } of small) {
        const one = host.gear;
        if (!one?.spout) continue;
        const tone = host.dataset.tone, on = tone === "run" || tone === "ask", turn = Math.abs(near(one.th - water.at)) / Math.PI;
        one.calm = tone === "ask";
        let wait = 0;
        if (from && level === 2 && !quick) while (wait < POUR && sea.at(t + wait) < 1 + 0.96 * turn) wait += 30;
        if (one.born === Infinity) { // a new one: let out as soon as there is anything to let it out of
          if (quick) { one.ends = 0; one.grow = whole; } else one.ends = (one.born = t + wait + one.late) + FORM;
          one.due = true;
          if (on || (level === 2 && !quick)) drink(one, true, { quick: true });
        }
        const busy = Math.max(0, one.ends - t - 0.35 * FORM); // who is through with it all before they are quite there gets there first
        drink(one, on, { quick, wait: on ? wait : busy });
        if (one.sea.runs.length) last = Math.max(last, one.sea.ends - t);
        if (one.due) { one.due = false; act(one); }
      }
      return last;
    };
    const theirs = falls ? members(false) : 0, after = theirs && theirs + PASS - 150, lengths = [Math.max(210, long - SEEN - end), bench ? Math.max(60, bench.plan.half * wheel(bench.plan.Z).pitch) : Math.PI * 146];
    const calms = (now) => { if (gear) lull(gear, gear.el, calm, now, (live) => swells(gear.el.parentNode, gear, live)); if (bench) lull(bench, bench.host, calm, now); };
    flow(sea, level, {
      quick, lengths, wait: Math.max(0, after - 60),
      rest(p) {
        setFlag(own.box, "data-water", p);
        setFlag(own.mouth, "data-open", p);
        drift(node, 0);
        own.tide.classList.remove("cut");
        for (const node of [own.tide, own.hold, own.neck, own.neck.parentNode]) node.style.transform = "";
        if (gear) { ring(gear.el.parentNode, gear, p > 1); met(gear.el, gear.el.door, p > 1); }
        if (bench) { setFlag(bench.host, "data-water", p > 1); met(bench.host, bench.pool, p > 1); }
        if (p > 1) calms(quick);
      },
      parts(rising, sea) {
        const short = (p) => (p < 1 ? end + (1 - p) * (long - SEEN - end) : 0), all = [], past = rising ? sea.at(t) >= 1 : level >= 1;
        setFlag(own.mouth, "data-open", true);
        setFlag(own.box, "data-water", true);
        if (!past) {
          own.tide.classList.add("cut");
          const neck = (p) => Math.max(0, NECK - long + short(p));
          all.push([own.tide, (p) => along(-short(p))], [own.hold, (p) => along(short(p))], [own.neck.parentNode, (p) => along(-neck(p))], [own.neck, (p) => along(neck(p))]);
          const h = WIDE * u;
          // Its end is round, and foams while it is on its way out.
          const head = box("sw-head", sv("svg", {}, sv("path", { class: "sw-fill", d: `M-1.5 ${-h}Q${(1.3 * h).toFixed(1)} ${(-0.9 * h).toFixed(1)} ${(1.3 * h).toFixed(1)} 0T-1.5 ${h}Z` }), sv("path", { class: "sw-line", d: `M-1.5 ${-h}Q${(1.3 * h).toFixed(1)} ${(-0.9 * h).toFixed(1)} ${(1.3 * h).toFixed(1)} 0T-1.5 ${h}` }),
            ...(rising ? [sv("path", { class: "sw-surf", d: [[0.9, -0.75, 0.42], [1.5, -0.1, 0.5], [1, 0.62, 0.46], [0.1, -0.35, 0.36], [0.35, 0.2, 0.4], [-0.8, 0.5, 0.26], [-1.1, -0.45, 0.22], [-1.9, 0.1, 0.18]].map(([x, y, k]) => bead(x * h, y * h, k * h)).join("") })] : [])));
          own.mouth.append(head);
          sea.temps.push(head);
          all.push([head, (p) => `${along(front(own, p))} ${shown(p < 1 && clamp((front(own, p) - DEEP - 4) / 14, 0, 1))}`]);
          if (!rising) {
            const bed = sv("svg", { class: "line sw-soaked" }, sv("path", { class: "sw-damp", "stroke-width": 2 * h - 1, d: `M${SEEN} 0H${long}` }));
            own.box.prepend(bed);
            fades(bed, 2 * (sea.ends - t), 0.5);
          }
        }
        if (rising ? level < 2 : sea.at(t) <= 1) return all;
        if (gear) { ring(gear.el.parentNode, gear, false); all.push(...around(gear, water.at, rising, sea, t), door(gear.el, gear.el.door)); }
        if (bench) {
          setFlag(bench.host, "data-water", false);
          const halves = [1, -1].map((way) => reachOut(bench.plan, way, rising, bench.lull)), flood = box(`sw-flood under${bench.lull ? " lull" : ""}`, ...halves.map(({ cut }) => cut));
          bench.parts[0].b.append(flood);
          sea.temps.push(flood);
          all.push(...halves.map(({ turn, goes }) => [turn, goes]), door(bench.host, bench.pool, (k) => `scale(${0.8 + 0.2 * k})`)); // from under the float
        }
        return all;
      },
    });
    if (level === 2 && !sea.runs.length) calms(quick);
    if (!falls) members(true);
    for (const ride of own.rides) sail(own, ride);
  }
  // Where the water ends on a line, in px from the supervisor's middle, at p of it.
  const front = ({ long, end }, p) => long - end + 5 - (1 - Math.min(p, 1)) * (long - SEEN - end + 5);

  // Motion was turned off or on again: everyone stands where the clock began, in the mesh, or runs.
  function refresh(keepSwing = false) {
    if (still()) for (const node of [...fading.keys()]) gone(node);
    for (const node of belts) {
      const own = node.belt;
      if (still()) for (const ride of [...own.rides]) ride.over();
      if (own.bench) continue;
      if (own.wet) { own.sea.to = null; for (const { host } of own.water.small || []) if (host.gear?.sea) host.gear.sea.to = null; fill(node, true); }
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
      const host = el.parentNode, gear = host?.gear;
      if (!gear) continue;
      gear.uncounted?.over();
      if (wet() && gear.small) {
        if (host.classList.contains("gone")) { gear.lead?.gone.clear(); bare(host); }
        else if (gear.grow) act(Object.assign(gear, { slide: ((th) => () => th)(gear.th), grow: whole, born: 0, ends: 0 }));
        continue;
      }
      if (gear.more) act(Object.assign(gear.more, { ends: 0, grow: whole, slide: ((th) => () => th)(gear.more.th) }));
      if (still()) for (const one of gear.passes || []) one.drop();
      // Whoever was on the way is there.
      const { th } = gear, beat = gear.small ? (time) => mesh(gear.z, gear.Z, th, time) : drive, end = gear.on ? null : gear.at(Infinity);
      gear.at = gear.on ? (time) => ({ a: beat(time), out: 0, th, mesh: true }) : () => end;
      Object.assign(gear, { place: () => th, sure: 0, there: 0, free: 0 });
      run(host, gear, now(), 0, beat);
    }
  }
  // A small wheel stands in the mesh or back from it, in tide always at the neck, which is there in tide only.
  function shore(host, gear) {
    const { th, on, Z } = gear, big = host.closest(".pod")?.querySelector(".desk:not(.worker)")?.gear;
    stop(gear, host);
    if (!wet()) Object.assign(gear, { spout: null, slide: null, grow: null, at: () => ({ a: 0, out: on ? 0 : OUT, th, mesh: on }) });
    else if (big) { Object.assign(gear, { host, lead: big, far: apart(Z), R: DROP, grow: whole, slide: () => th, born: 0, ends: 0 }); spout(big, gear); }
  }
  // Another theme: everyone's rim, table and line is made anew where it is, and nobody moves.
  function recut() {
    for (const host of [...hosts]) {
      const { gear, bench } = host;
      if (host.classList.contains("gone")) { gear.lead.gone.clear(); bare(host); continue; }
      if (gear) { for (const one of gear.passes || []) one.drop(); dry(gear); fit(gear); }
      if (bench) recast(bench);
    }
    for (const host of hosts) {
      const { gear } = host;
      if (gear?.small) shore(host, gear);
      else if (gear) {
        gear.uncounted?.over();
        if (gear.more) uncount(gear, true);
        gear.gone ||= new Map();
        if (wet()) rest(gear, true, (one, th) => { one.th = th; one.slide = () => th; return true; });
      }
    }
    for (const node of [...belts]) { const { long, from, to, u, drives, whose, dock, aim, tail, water } = node.belt; belt(node, { long, from, to, u, on: drives, bench: whose, calm: true, dock, aim, tail, water }); }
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
  return { wet, fan, flat, sprung, drift, recut, part, pass, M, RIM, FACE, OUT, TEETH, TURN, LAP, RUSH, TABLE, SWING, ROCK, SETTLE, CROWD_AT, CROWD_SEATS, wheel, tooth, outline, outerOutline, sector, drive, mesh, apart, team, meeting, zone, pinned, crowdPick, rock, pinion, hands, chain, pace, set, leaf, unleaf, fanHalf, bare, moreGear, bench, level, clear, prune, belt, reach, REACH, send, slack, hold, refresh };
})();

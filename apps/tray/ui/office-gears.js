"use strict";
// Clockwork's gears. Whoever answers to the supervisor is a large wheel, a lead's members are small ones around it, and so
// are the seats around a meeting's table. All have teeth of one size, so any small wheel meshes with any large one. The
// supervisor drives every large wheel by a chain, and what is said between the two rides on a link of it.
// First what is only geometry, in px of the canvas and radians clockwise from +x; then what turns them.
globalThis.OfficeGears = (() => {
  const TAU = 2 * Math.PI, clamp = (v, low, high) => Math.min(Math.max(v, low), high);
  // ---- one wheel. M: the module, px of diameter to a tooth. Large and small are cut alike: short teeth on a rim that is
  // deeper than they are high.
  const M = 5, UP = 0.65 * M, DOWN = 0.8 * M, RIM = 10.5, FLANK = (20 * Math.PI) / 180, PLAY = 0.9; // above and below the pitch circle; the angle they press at; the air between two flanks
  const INK = 2, SOFT = 1; // the width of the outline, which lies inside the tooth; how much of a tooth's corners is rounded off
  const TEETH = { lead: 61, member: 20, table: 53 };
  const FACE = 72; // a member's face, in the middle of a small wheel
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
  // The outline, a tooth at angle 0 first; `gone` teeth are missing from number `first` on. The middle is cut out, so a rim is left.
  function outline(z, { gone = 0, first = 0, inset = INK / 2 } = {}) {
    const { root, step } = wheel(z), low = root - inset, half = tooth(z, low, inset), hole = root - RIM, arc = (a) => `A${low} ${low} 0 0 1 ${spot(low, a)}`;
    const teeth = Array.from({ length: z }, (_, i) => `${i ? arc(i * step - half) : ""}${(i - first + z) % z >= gone ? over(z, i * step, inset) : ""}`).join("");
    return `M${spot(low, -half)}${teeth}${arc(-half)}ZM${hole} 0A${hole} ${hole} 0 1 0 ${-hole} 0A${hole} ${hole} 0 1 0 ${hole} 0Z`;
  }
  // `n` teeth next to one another with the rim under them, number `first` the first.
  function part(z, first, n, inset = INK / 2) {
    const { root, step } = wheel(z), low = root - inset, half = tooth(z, low, inset), deep = root - RIM + inset, [a, b] = [first * step - half, (first + n - 1) * step + half];
    const teeth = Array.from({ length: n }, (_, i) => `${i ? `A${low} ${low} 0 0 1 ${spot(low, (first + i) * step - half)}` : ""}${over(z, (first + i) * step, inset)}`).join("");
    return `M${spot(low, a)}${teeth}L${spot(deep, b)}A${deep} ${deep} 0 0 0 ${spot(deep, a)}Z`;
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
    return { step, apart: APART * u, way, out: from - step, back: long - to + step, middle: (from + long - to) / 2 };
  }
  const pace = (step) => (t) => (step * t) / LAP;

  // ---- who stands where. As ChatSwarm.fan and round: `cells` the angles of the small wheels, `parts` the round parts
  // neighbours keep clear of, `more` where the others are counted, `edge` the large wheel's own.
  const between = (Z, gap) => 2 * Math.asin(Math.min(1, (wheel(TEETH.member).tip + gap / 2) / apart(Z)));
  const apart = (Z) => wheel(Z).pitch + wheel(TEETH.member).pitch;
  const COUNT = 19; // half the size of the number of the others
  function team(n, more = false) {
    const Z = TEETH.lead, { tip } = wheel(Z), small = wheel(TEETH.member).tip, far = apart(Z), step = between(Z, n < 4 ? 18 : n < 6 ? 11 : 5), parts = [[0, 0, 0, 0, tip]];
    if (!n) return { Z, cells: [], parts, more: null, half: 0, edge: tip };
    // The number stands close to the large wheel, clear of the last small one whether that is in the mesh or not.
    const r = tip + COUNT + 7, clear = small + COUNT + 4, tail = more ? Math.max(...[far, far + OUT].map((d) => Math.acos(clamp((d * d + r * r - clear * clear) / (2 * d * r), -1, 1)))) : 0;
    const cells = Array.from({ length: n }, (_, i) => (i - (n - 1) / 2) * step), wide = cells[n - 1] + Math.asin(small / far);
    const count = tail ? [cells[n - 1] + tail, r] : null;
    for (const side of count ? [1, -1] : [1]) { // the row runs either way, so with a number at its end both are kept clear
      for (const a of cells) for (const d of [far, far + OUT]) parts.push([d * Math.cos(a), side * d * Math.sin(a), 0, 0, small]);
      if (count) parts.push([r * Math.cos(count[0]), side * r * Math.sin(count[0]), 0, 0, COUNT + 4]);
    }
    return { Z, cells, parts, more: count, half: count ? Math.max(wide, count[0] + COUNT / r) : wide, edge: tip };
  }
  // A meeting's table has as many teeth as its seats need to stand clear of one another all the way round. They leave the way
  // to the supervisor open, which is where the line comes in.
  function meeting(n) {
    let Z = TEETH.table;
    while (n > 1 && between(Z, 12) > TAU / n) Z++;
    const step = TAU / Math.max(1, n), edge = wheel(Z).tip, reach = apart(Z) + OUT + wheel(TEETH.member).tip;
    return { Z, cells: Array.from({ length: n }, (_, i) => (i + 0.5) * step), parts: [[0, 0, 0, 0, n ? reach : edge]], more: null, edge, table: wheel(Z).root - 2 };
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
    for (const { target, isIntersecting } of entries) for (const loop of target.belt?.loops || [target.gear?.loop]) if (loop) { loop.unseen = !isIntersecting; tie(loop); }
  }, { rootMargin: "60px" }) : null;

  const sv = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    node.append(...kids);
    return node;
  };
  const turned = (a) => `rotate(${((a * 360) / TAU).toFixed(3)}deg)`;
  const shapes = new Map();
  const shape = (z, gone, first) => {
    const key = `${z}|${gone}|${first}`;
    if (!shapes.has(key)) shapes.set(key, outline(z, { gone, first }));
    return shapes.get(key);
  };
  // The wheel around someone: only it turns, never who stands in it.
  function put(host, z, small) {
    if (host.gear?.z === z && host.gear.small === small) return host.gear;
    bare(host);
    const b = document.createElement("b"), el = document.createElement("i"), side = 2 * Math.ceil(wheel(z).tip + 1), path = sv("path", { "fill-rule": "evenodd" });
    b.append(sv("svg", { viewBox: `${-side / 2} ${-side / 2} ${side} ${side}` }, path));
    el.className = "gear";
    el.setAttribute("aria-hidden", "true");
    Object.assign(el.style, { width: `${side}px`, height: `${side}px`, margin: `${-side / 2}px 0 0 ${-side / 2}px` });
    el.append(b);
    host.append(el);
    return (host.gear = { el, b, path, z, small, on: null, th: null, gone: null, at: null, loop: null, way: [] });
  }
  function bare(host) {
    const gear = host.gear;
    if (!gear) return;
    stop(gear, host);
    gear.el.remove();
    host.gear = null;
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

  // Puts a wheel on `host` and one on each of `small` around it ({ host, th, on, gone }), and turns them. Asked again and
  // again, it only touches what has changed: whoever goes to work finds the clock first and then goes into the mesh, whoever
  // stops comes out of it and then stands still, and whoever gets another place rolls there. `turn`: which way the whole
  // points. `calm`: they are there at once.
  function set(host, { Z, on, gone = 0, turn = 0, small = [], calm = false }) {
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
    draw(big, on ? 0 : gone, t); // a wheel that turns others has all its teeth
    // How far each has to roll. Somebody new comes in beside whoever stands next to them, so the two never touch.
    const roll = small.map(({ host: one, th }) => { const was = !first && one.gear?.small && one.gear.Z === Z && one.gear.at?.(t); return was ? swung + near(th - swung - was.th) : null; });
    const beside = (i) => { for (let by = 1; by < roll.length; by++) for (const j of [i - by, i + by]) if (roll[j] != null) return roll[j]; return 0; };
    small.forEach(({ host: one, th, on: runs, gone: lost = 0 }, i) => {
      const gear = put(one, TEETH.member, true);
      if (gear.on === runs && gear.th === th && gear.Z === Z) {
        draw(gear, lost, t);
        return;
      }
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
      draw(gear, lost, t);
    });
  }
  const near = (a) => a - TAU * Math.round(a / TAU);
  // What is missing of it is at the lower left, where no mark hides it.
  function draw(gear, gone, t) {
    if (gear.gone === gone) return;
    const { step } = wheel(gear.z), first = gone && Math.round(((3 * Math.PI) / 4 - gear.at(t + FIND + SLIP).a) / step - gone / 2);
    gear.gone = gone;
    gear.path.setAttribute("d", shape(gear.z, gone, ((first % gear.z) + gear.z) % gear.z));
  }

  // ---- the chain in motion. `node` lies along the way from the supervisor's middle to the wheel's. Each run is a strip of links
  // whose ends are behind the plates: `b` takes it on by one link again and again, `i` around that by a message's whole way. For
  // that the strips are longer and cut off at both middles; a cut across a turned layer costs a surface of its own on every
  // frame, so there is none while the chain only walks.
  const belts = new Set();
  const strip = (kids) => { const i = document.createElement("i"), b = document.createElement("b"); b.append(sv("svg", {}, ...kids)); i.append(b); return i; };
  // `on`: the wheel turns, and so the chain runs. `long` may change while it does; the links stay where they are.
  function belt(node, { long, from, to, u, on, calm = false }) {
    const t = now(), first = calm || still() || held !== null;
    let own = node.belt;
    if (own && own.u !== u) { slack(node); own = null; }
    if (!own) {
      const lines = () => ["pins", "links"].map((name) => sv("path", { class: name }));
      own = node.belt = { u, on: null, base: 0, at: null, loops: [], way: [], rides: new Set(), free: 0, runs: [strip(lines()), strip(lines())], gap: document.createElement("u") };
      own.runs.forEach((run, i) => { run.className = i ? "comes" : "goes"; });
      const box = document.createElement("i");
      box.className = "chain";
      box.append(...own.runs, own.gap);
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
      own.gap.style.left = `${(plan.middle - step).toFixed(2)}px`;
      lay(own);
    }
    if (own.on === on) return;
    const beat = pace(step), before = own.at, quick = first || !before;
    own.on = on;
    if (on) { const a = quick ? beat : find(before, beat, t, step); own.at = (time) => ({ a: a(time) }); }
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

  // Between a lead and a member there is no chain, their teeth meet: the ones that do so take the colour of what is said, first
  // on the wheel it comes from and then on the other.
  const LIGHT = 620;
  function pass(lead, member, kind, back, delay = 0) {
    if (!lead.gear?.at || !member.gear?.at || still() || held !== null || typeof lead.animate !== "function") return;
    const t = now() + delay, order = back ? [member, lead] : [lead, member];
    order.forEach((host, i) => {
      const { gear } = host, { step } = wheel(gear.z), from = t + i * LIGHT * 0.55, first = Math.round((member.gear.th + (gear.small ? Math.PI : 0) - gear.at(from + LIGHT / 2).a) / step) - 1;
      const lit = sv("path", { class: `lit ride-${kind}`, d: part(gear.z, first, 3) });
      gear.path.parentNode.append(lit);
      const { run } = play(lit, [{ opacity: 0 }, { opacity: 1, offset: 0.25 }, { opacity: 1, offset: 0.6 }, { opacity: 0 }], { duration: LIGHT }, from), over = () => lit.remove();
      run.finished?.then(over, over);
    });
  }

  // Motion was turned off or on again: everyone stands where the clock began, in the mesh, or runs.
  function refresh() {
    for (const node of belts) {
      const own = node.belt;
      if (still()) for (const ride of [...own.rides]) ride.over();
      if (own.on) own.at = ((beat) => (t) => ({ a: beat(t) }))(pace(own.plan.step));
      walk(node, now(), 0);
    }
    for (const el of document.querySelectorAll(".gear")) {
      const host = el.parentNode, gear = host.gear;
      if (gear) run(host, gear, now(), 0, gear.small ? (time) => mesh(gear.z, gear.Z, gear.th, time) : drive);
    }
  }
  return { M, RIM, FACE, OUT, TEETH, TURN, LAP, RUSH, wheel, tooth, outline, drive, mesh, apart, team, meeting, chain, pace, set, bare, belt, send, slack, pass, hold, refresh };
})();

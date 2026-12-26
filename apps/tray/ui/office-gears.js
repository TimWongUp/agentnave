"use strict";
// Clockwork's gears. Whoever answers to the supervisor is a large wheel, a lead's members are small ones around it, and so
// are the seats around a meeting's table. All have teeth of one size, so any small wheel meshes with any large one.
// First what is only geometry, in px of the canvas and radians clockwise from +x; then what turns them.
globalThis.OfficeGears = (() => {
  const TAU = 2 * Math.PI, clamp = (v, low, high) => Math.min(Math.max(v, low), high);
  // ---- one wheel. M: the module, px of diameter to a tooth. Short teeth, so that twelve of them are not
  // undercut, and a small wheel's are a little stouter than a large one's.
  const M = 8, UP = 0.72 * M, DOWN = 0.9 * M, FLANK = (20 * Math.PI) / 180, PLAY = 1; // above and below the pitch circle; the angle they press at; the air between two flanks
  const STOUT = 1.1;
  const INK = 2; // the width of the outline, which lies inside the tooth
  const TEETH = { lead: 38, member: 12, table: 33 };
  const FACE = 72; // a member's face, in the middle of a small wheel
  const OUT = UP + DOWN + 2.5; // how far a wheel at rest stands back from the mesh: a tooth's height, and seen to be apart
  const wheel = (z) => ({ z, pitch: (M * z) / 2, tip: (M * z) / 2 + UP, root: (M * z) / 2 - DOWN, step: TAU / z });
  const inv = (a) => Math.tan(a) - a;
  // Half the angle a tooth takes up at radius r. `inset`: that much of it all round is left to the outline.
  function tooth(z, r, inset = 0) {
    const { pitch } = wheel(z), base = pitch * Math.cos(FLANK);
    return ((Math.PI * M) / 2 - PLAY + (z === TEETH.member ? STOUT : -STOUT)) / (2 * pitch) + inv(FLANK) - inv(Math.acos(Math.min(1, base / r))) - inset / base;
  }
  // The outline, a tooth at angle 0 first; `gone` teeth are missing from number `first` on. `hole` cuts the middle out.
  function outline(z, { gone = 0, first = 0, inset = INK / 2, hole = 0 } = {}) {
    const { tip, root, step } = wheel(z), low = root - inset, high = tip - inset, foot = Math.max(low, wheel(z).pitch * Math.cos(FLANK));
    const at = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`, arc = (a) => `A${low} ${low} 0 0 1 ${at(low, a)}`;
    const rise = [low, foot, (foot + high) / 2, high].map((r) => [r, tooth(z, r, inset)]);
    let d = `M${at(low, -rise[0][1])}`;
    for (let i = 0; i < z; i++) {
      const a = i * step;
      if (i) d += arc(a - rise[0][1]);
      if ((i - first + z) % z >= gone) d += `${rise.map(([r, by]) => `L${at(r, a - by)}`).join("")}${rise.toReversed().map(([r, by]) => `L${at(r, a + by)}`).join("")}`;
    }
    return `${d}${arc(-rise[0][1])}Z${hole ? `M${hole} 0A${hole} ${hole} 0 1 0 ${-hole} 0A${hole} ${hole} 0 1 0 ${hole} 0Z` : ""}`;
  }

  // ---- how they turn. Everything that runs is on one clock (ms): a large wheel has turned by drive(t), and a small one at
  // angle `at` around it, their middles a pitch radius of each apart, the other way and as much faster as it has fewer
  // teeth, set so that a gap of its meets each tooth.
  const TURN = 60000;
  const drive = (t) => (TAU * t) / TURN;
  const mesh = (z, Z, at, t) => at + Math.PI - Math.PI / z + ((at - drive(t)) * Z) / z;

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
    const one = { run: node.animate(frames, timing), from, unseen: false }, over = () => runs.delete(one);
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
    for (const { target, isIntersecting } of entries) if (target.gear?.loop) { target.gear.loop.unseen = !isIntersecting; tie(target.gear.loop); }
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
    if (!shapes.has(key)) shapes.set(key, outline(z, { gone, first, hole: z === TEETH.member ? FACE / 2 - 0.5 : wheel(z).root - 6.5 }));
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
  // Motion was turned off or on again: everyone stands where the clock began, in the mesh, or runs.
  function refresh() {
    for (const el of document.querySelectorAll(".gear")) {
      const host = el.parentNode, gear = host.gear;
      if (gear) run(host, gear, now(), 0, gear.small ? (time) => mesh(gear.z, gear.Z, gear.th, time) : drive);
    }
  }
  return { M, FACE, OUT, TEETH, TURN, wheel, tooth, outline, drive, mesh, apart, team, meeting, set, bare, hold, refresh };
})();

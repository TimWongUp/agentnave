"use strict";
// A prototype that never ships: other desks for the seats and tables for the meetings, drawn over the ones the office has, each
// theme with its own. preview.js loads it; `&desk=dial` in clockwork, `&desk=glade|shore|ripple` in tide or a press in the preview's bar
// picks one, and the other theme then has the one proposed for it. Without either it is the office as it is.
// Nothing of the App knows of it: it only watches what chat-office.js makes and dresses that.
// Every desk has the outline of art/office/desk.webp (399 × 200) and every table the length OfficeGears gives it, so
// nobody else moves. The middle of a desk ends at its edge: the App's plate with an effort hangs there (.desk-effort).
(() => {
  const root = document.documentElement;
  const THEMES = { clockwork: { dial: "表盘" }, tide: { glade: "月径", shore: "潮岸", ripple: "涟漪" } }, BEST = { clockwork: "dial", tide: "glade" };
  const theme = () => (root.dataset.officeTheme === "tide" ? "tide" : "clockwork");
  const sv = (tag, attrs = {}, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    // chat.css has a .front and a .back of its own, so every class here is written with a prefix.
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, name === "class" ? value.split(" ").filter(Boolean).map((one) => `pd-${one}`).join(" ") : value);
    node.append(...kids);
    return node;
  };
  const p = (cls, d, more) => sv("path", { class: cls, d, ...more });
  const g = (cls, ...kids) => sv("g", { class: cls }, ...kids);
  const both = (make) => [null, "matrix(-1 0 0 1 398 0)"].map((transform) => sv("g", { transform }, ...make())); // a desk is the same on either side
  const oval = (x, y, rx, ry) => `M${x - rx} ${y}A${rx} ${ry} 0 1 0 ${x + rx} ${y}A${rx} ${ry} 0 1 0 ${x - rx} ${y}Z`;
  const glint = ([x, y, w, h]) => `M${x - w} ${y}Q${x} ${y - h} ${x + w} ${y}Q${x} ${y + h} ${x - w} ${y}Z`; // light on water: broad in the middle, nothing at its ends

  // ---- a desk. TOP is the plane seen from above and `board` its front edge, in the outline of desk.webp or, for a supervisor whose
  // host has no desk of its own, of boss-desk.webp: that is a little thicker and stands a little lower.
  const TOP = "M39.5 71H358.5L386 96H12Z", SEAT = { lip: 107, foot: 174, far: 152 }, BOSS = { lip: 111, foot: 178, far: 157, boss: true };
  const board = (lip) => `M12 96H386V${lip - 2}Q386 ${lip} 384 ${lip}H14Q12 ${lip} 12 ${lip - 2}Z`;
  const DESKS = {
    // What the supervisor's dial is: its ground in its case, its marks along the edge, and legs that are a line each.
    dial: ({ lip, foot, far }) => [
      ...both(() => [p("wire far", `M44.5 ${lip}V${far - 1}M39.5 ${far - 1}H49.5`), p("wire", `M24.5 ${lip}V${foot - 2}M17 ${foot - 2}H32`)]),
      p("top line", TOP), p("front line", "M12 96H386V104.6Q386 106 384.6 106H13.4Q12 106 12 104.6Z"),
      p("marks", Array.from({ length: 23 }, (_, i) => (i % 6 === 5 ? "" : `M${(31 + 14.609 * i).toFixed(1)} 98.6V103.4`)).join("")),
      p("marks strong", [5, 11, 17].map((i) => `M${(31 + 14.609 * i).toFixed(1)} 97.6V104.4`).join("")),
    ],
    // The moon's path on night water: one sheet of it that falls over either end to the floor, and the light broken on it.
    glade: ({ lip, foot }) => [
      ...both(() => [
        p("dark line", `M50 ${lip - 2}H62V${foot - 16}L50 ${foot - 3}Z`),
        p("fall line", `M12 98H50V${foot - 5}Q50 ${foot} 45 ${foot}H17Q12 ${foot} 12 ${foot - 5}Z`),
        p("light soft", [[20.5, 128, 25], [30, 139, 33], [40.5, 124, 21]].map(([x, y, h]) => `M${x} ${y - h}Q${x + 2.6} ${y} ${x} ${y + h}Q${x - 2.6} ${y} ${x} ${y - h}Z`).join("")),
        p("light", `M12.8 ${foot - 7}Q18 ${foot - 11} 22 ${foot - 6.4}T31.4 ${foot - 6.4}T40.6 ${foot - 6.4}T49.2 ${foot - 7}V${foot - 5}Q49.2 ${foot - 0.8} 45 ${foot - 0.8}H17Q12.8 ${foot - 0.8} 12.8 ${foot - 5}Z`)]),
      p("top line", TOP),
      p("light", [[66, 77.5, 15, 1.8], [118, 75.6, 20, 1.7], [199, 76.4, 46, 2.4], [276, 75.6, 17, 1.7], [331, 77.6, 16, 1.8], [52, 85, 13, 2.2], [94, 83.4, 21, 2.4], [152, 84.8, 17, 2.2], [243, 84.4, 21, 2.2], [306, 83.6, 22, 2.4], [350, 85.4, 12, 2.2], [38, 91.6, 10, 2.2], [76, 91, 19, 2.8], [322, 91.2, 20, 2.8], [364, 91.8, 9, 2.2]].map(glint).join("")),
      p("front line", board(lip)), p("gleam", `M12.8 95.4H385.2V99.4H12.8Z`),
    ],
    // Where the tide stops: sand, the water that has come up it as far as its foam, and piles that stand in it, wet below.
    shore: ({ lip, foot, far }) => {
      const scallops = (from, to, y, n, deep) => { const w = (to - from) / n; return Array.from({ length: n }, (_, i) => `Q${(from + (i + 0.5) * w).toFixed(1)} ${(y - deep * (1 + 0.45 * Math.sin(i * 2.4))).toFixed(1)} ${(from + (i + 1) * w).toFixed(1)} ${y}`).join(""); };
      return [
        ...both(() => [
          p("back line", `M40 ${lip - 2}H52V${far - 2}Q46 ${far + 1} 40 ${far - 2}Z`), p("wet", `M40.8 ${far - 18}Q46 ${far - 15} 51.2 ${far - 18}V${far - 2.6}Q46 ${far} 40.8 ${far - 2.6}Z`),
          p("pile line", `M16 ${lip - 2}H34V${foot - 3}Q25 ${foot + 1.4} 16 ${foot - 3}Z`), p("wet", `M16.8 ${foot - 29}Q25 ${foot - 24} 33.2 ${foot - 29}V${foot - 3.4}Q25 ${foot + 0.4} 16.8 ${foot - 3.4}Z`),
          p("foam", `M16.8 ${foot - 29}Q25 ${foot - 24} 33.2 ${foot - 29}`), p("grain", `M22 ${lip + 6}V${foot - 38}M28.4 ${lip + 14}V${foot - 34}`),
          p("front line", `M34 ${lip - 1}H104Q94 ${lip + 9} 84 ${lip + 3}Q78 ${lip + 15} 64 ${lip + 9}Q58 ${lip + 23} 44 ${lip + 17}Q42 ${lip + 27} 34 ${lip + 29}Z`)]),
        p("top line", TOP), p("mark", `M33 77.6${scallops(33, 365, 77.6, 9, 3.4)}`),
        p("sea", `M22.4 86.4${scallops(22.4, 375.6, 86.4, 12, 6)}L385.4 95.6H12.6Z`), p("foam", `M22.4 86.4${scallops(22.4, 375.6, 86.4, 12, 6)}`),
        p("front line", board(lip)), p("foam", "M13.6 97.2H384.4"),
      ];
    },
    // A sheet of moonstone on four thin legs that stand in still water: rings go out in it from its middle, and on the floor from every foot.
    ripple: ({ lip, foot, far }) => {
      const ring = (r) => { const [cx, cy, half] = [199, 83.6, 11.4], ry = 0.24 * r, at = Math.asin(Math.min(1, half / ry)), [x, y] = [r * Math.cos(at), ry * Math.sin(at)]; return ry <= half ? oval(cx, cy, r, ry) : [1, -1].map((to) => `M${(cx + to * x).toFixed(1)} ${(cy - y).toFixed(1)}A${r} ${ry.toFixed(1)} 0 0 ${to > 0 ? 1 : 0} ${(cx + to * x).toFixed(1)} ${(cy + y).toFixed(1)}`).join(""); };
      return [
        ...both(() => [
          p("rings faint", oval(46, far - 2, 15, 3.6)), p("rings", oval(24.6, foot - 5, 13, 3.2)), p("rings faint", oval(24.6, foot - 5, 21.6, 5.4)),
          p("back line", `M42.6 ${lip - 2}H50L48.2 ${far - 2}H44.4Z`), p("leg line", `M18.6 ${lip - 2}H30.6L27.6 ${foot - 5}Q24.6 ${foot - 3} 21.6 ${foot - 5}Z`),
          p("lit", `M20.4 ${lip}H23.4L24 ${foot - 8}H22.8Z`),
          p("curl", `M29.6 ${lip + 17}A17 17 0 0 0 47 ${lip}M28.8 ${lip + 31}A31 31 0 0 0 61 ${lip}`)]),
        p("top line", TOP), p("rings", [22, 43, 70, 101, 136].map(ring).join("")),
        p("front line", board(lip)), p("lit", "M12.8 96H385.2V99H12.8Z"),
        ...both(() => [sv("circle", { class: "dark line", cx: 24.6, cy: lip - 1, r: 9 }), p("moon", `M27 ${lip - 9}A8.2 8.2 0 1 0 27 ${lip + 7}A9.8 9.8 0 0 1 27 ${lip - 9}Z`)]),
      ];
    },
  };
  // What stands on the desk of a supervisor whose host has none of its own: a moon to work by, a mug, and one thing from the shore.
  const LAMP = () => [p("metal line", "M37 80Q37 75 52 75T67 80Q67 83 52 83T37 80Z"), p("arm rim", "M52 77C44 52 50 30 78 30"), p("arm", "M52 77C44 52 50 30 78 30"),
    sv("circle", { class: "moon line", cx: 83, cy: 41, r: 13.4 }), p("maria", "M77 36.4A3.6 3.6 0 1 0 77 43.6A3.6 3.6 0 1 0 77 36.4ZM87.6 44.4A2.7 2.7 0 1 0 87.6 49.8A2.7 2.7 0 1 0 87.6 44.4ZM86.4 32.8A2 2 0 1 0 86.4 36.8A2 2 0 1 0 86.4 32.8Z"), p("metal line", "M75 29Q83 23 91 29L88.6 31.4H77.4Z")];
  const MUG = () => [p("arm rim", "M108 71.6Q115 71 114 77T107 81.4"), p("arm", "M108 71.6Q115 71 114 77T107 81.4"), p("metal line", "M90 68.4H109V80Q109 86 103 86H96Q90 86 90 80Z"), p("dark", "M90.8 69.2H108.2V72H90.8Z")];
  const THING = {
    // a sail
    glade: () => [p("metal line", "M341 30V74"), p("moon line", "M343 33Q366 48 367 68H343Z"), p("fall line", "M338 40Q326 54 323 68H338Z"), p("front line", "M317 72H371Q366 84 354 84H333Q322 84 317 72Z"), p("light", "M320.4 73.4H367.6L366.4 76H321.8Z")],
    // a scallop, and two pebbles
    shore: () => [p("wet line", "M313 80Q313 72.6 322 72.6T331 80Q331 84 322 84T313 80Z"), p("moon line", "M351 82Q343 81 341 77Q325 68 327.6 53Q332 36 351 35Q370 36 374.4 53Q377 68 361 77Q359 81 351 82Z"), p("mark", "M351 78V40M348 77Q339 62 338.6 44M354 77Q363 62 363.4 44M345.4 76.4Q334 67 330.6 54.6M356.6 76.4Q368 67 371.4 54.6"), p("metal line", "M341.6 77H360.4L357 84H345Z")],
    // the moon as it goes by, on a stand
    ripple: () => [p("leg line", "M329 82Q329 76.6 347 76.6T365 82Q365 85 347 85T329 82Z"), p("leg line", "M344.8 64H349.2V79H344.8Z"), sv("circle", { class: "arm rim", cx: 347, cy: 48, r: 20 }), sv("circle", { class: "arm", cx: 347, cy: 48, r: 20 }), p("moon line", "M352 34.4A14.4 14.4 0 1 0 352 61.6A17 17 0 0 1 352 34.4Z")],
  };

  // ---- a table, in the place of OfficeGears' own three paths: the plane from R to `lip`, the front from there to `out`, and
  // both `end` to either side of straight down. Nothing of it goes past those, so the names, figures and teeth keep their room.
  const on = (r, a) => `${(r * Math.sin(a)).toFixed(1)} ${(r * Math.cos(a)).toFixed(1)}`;
  const arc = (r, from, to) => `M${on(r, from)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 0 ${on(r, to)}`;
  const band = (a, b, from, to) => `${arc(a, from, to)}L${on(b, to)}A${b.toFixed(1)} ${b.toFixed(1)} 0 0 1 ${on(b, from)}Z`;
  const rows = (r, end, gap, make) => { const n = Math.floor((end * r) / gap); return Array.from({ length: 2 * n + 1 }, (_, i) => make(((i - n) * gap) / r, i - n)); };
  const lens = (r, from, to, t) => { const mid = (from + to) / 2; return `M${on(r, from)}Q${on(r - t, mid)} ${on(r, to)}Q${on(r + t, mid)} ${on(r, from)}Z`; };
  // A name may go to within a pixel or so of either end, and to near both edges of the front: what a table has to show is on its plane.
  const TABLES = {
    dial({ R, lip, out, end }) {
      const far = lip - 2.2, near = R + 2.6, side = end - 9 / R;
      return [p("front line", band(R + 0.8, out - 0.8, -end + 0.8 / R, end - 0.8 / R)), p("line hair", arc(lip, -end, end)),
        p("marks", rows(R, side, 7, (a, i) => (i % 5 ? `M${on(far - 2.6, a)}L${on(far, a)}` : "")).join("")),
        p("marks strong", rows(R, side, 7, (a, i) => (i % 5 ? "" : `M${on(near, a)}L${on(far, a)}`)).join(""))];
    },
    glade({ R, lip, out, end }) {
      const deep = lip - R, rim = 0.8 / R, light = [[0.2, 26, 1.5, 0], [0.5, 33, 2.1, 0.5], [0.8, 41, 2.6, 0.2]].flatMap(([v, gap, t, shift]) => {
        const r = R + v * deep, n = Math.ceil((end * r) / gap);
        return Array.from({ length: 2 * n + 1 }, (_, i) => { const k = i - n + shift, a = (k * gap) / r, off = Math.abs(a / end), half = ((0.3 + 0.17 * Math.sin(k * 2.3 + 9 * v)) * gap * (1.45 - 1.1 * off)) / r; return Math.abs(a) + half < end - 5 / R && (off < 0.55 || Math.sin(k * 5.1 + 7 * v) > -0.2) ? lens(r, a - half, a + half, t * (1.15 - 0.5 * off)) : ""; });
      });
      return [p("fall", band(R, lip, -end, end)), p("far", band(R, R + 0.34 * deep, -end, end)), p("light", light.join("")), p("front", band(lip, out, -end, end)),
        p("gleam", band(lip - 1, lip + 1.6, -end, end)), p("rim", `${band(R + 0.6, out - 0.6, -end + rim, end - rim)}`)];
    },
    shore({ R, lip, out, end }) {
      const deep = lip - R, rim = 0.8 / R, edge = (v, w, h) => { const r = R + v * deep, n = Math.round((2 * end * r) / w), step = (2 * end) / n; return `M${on(r, -end)}${Array.from({ length: n }, (_, i) => `Q${on(r - h * (1 + 0.45 * Math.sin(i * 2.4)), -end + (i + 0.5) * step)} ${on(r, -end + (i + 1) * step)}`).join("")}`; };
      const foam = edge(0.66, 25, 0.44 * deep);
      return [p("top", band(R, lip, -end, end)), p("mark", edge(0.3, 41, 0.22 * deep)), p("sea", `${foam}L${on(lip, end)}A${lip.toFixed(1)} ${lip.toFixed(1)} 0 0 1 ${on(lip, -end)}Z`), p("foam", foam),
        p("front", band(lip, out, -end, end)), p("foam", arc(lip, -end, end)), p("rim", band(R + 0.6, out - 0.6, -end + rim, end - rim))];
    },
    ripple({ R, lip, out, end }) {
      const deep = lip - R, rim = 0.8 / R, r = Math.min(4.4, 0.26 * deep), rings = [], mid = R + 0.5 * deep; // rings go out from the middle of the plane, seen as flat as the desks are, and end where it does
      for (let x = 11, k = 0; x / mid < end - 15 / R; x += 13 + 2.6 * k++) {
        const ry = 0.3 * x, half = 0.38 * deep, at = Math.asin(Math.min(1, half / ry)), side = (to) => { const pts = Array.from({ length: 7 }, (_, i) => { const v = -at + (2 * at * i) / 6; return on(mid + ry * Math.sin(v), (to * x * Math.cos(v)) / mid); }); return `M${pts.join("L")}`; };
        rings.push(side(1), side(-1));
      }
      return [p("top", band(R, lip, -end, end)), p("rings", rings.join("")), p("front", band(lip, out, -end, end)), p("lit", band(lip - 0.4, lip + 1.8, -end, end)), p("rim", band(R + 0.6, out - 0.6, -end + rim, end - rim)),
        ...[-1, 1].flatMap((to) => { const [cx, cy] = on(mid, to * (end - 8 / R)).split(" "); return [sv("circle", { class: "moon", cx, cy, r })]; })];
    },
  };

  // ---- how high a table is: in the place of OfficeGears.meeting, whose length, curve, places and teeth it keeps. `head`: how far down
  // a figure the table's edge is (chat.css, .mscene); every knee begins at 0.65 or a little under it, so whoever sits there is behind
  // the table. `lip`: the plane before them. The front the names are on is no deeper than its lines need, one or two (12 units each,
  // chat-office.js, fitSeatCards), but all of a table hides whatever of a figure is under its edge.
  const CUT = { head: 0.65, lip: 0.12 }, AIR = { 1: [14, 5], 2: [24, 6] };
  const G = globalThis.OfficeGears, own = G.meeting, DOWN = 0.8 * G.M;
  const made = new Map();
  function cutOf(was, { head, lip }, lines) {
    const { size, text, aloud } = was, board = lip * size, [by, air] = AIR[lines];
    return { ...was, lip: board, deep: Math.max(board + by * text + air, board + 0.24 * size, (1.02 - head) * size), head: head * size, say: head * size + 26.5 * aloud };
  }
  // As OfficeGears' `table`, of another cut. Whoever sits there stays where they were and the table gets thinner from below, so its small
  // wheel comes up to it and the chain is longer. The room it keeps on the canvas is the one it had (`parts`), so nobody else moves.
  function lower(was, cut, lines) {
    const { size, text, seat, near, head, aloud, deep } = cut, Z = Math.round((2 / G.M) * (near + deep + G.RIM + DOWN - 2)), z = was.z;
    const { pitch, root, step } = G.wheel(Z), R = root - G.RIM - deep + 2, each = seat / R, places = was.seats.length, last = ((places - 1) / 2) * each, end = last + G.TABLE.over * each;
    const seats = Array.from({ length: places }, (_, i) => { const a = i * each - last; return { a, x: R * Math.sin(a), y: R * Math.cos(a) }; });
    const title = { ...was.title, y: (R - head - 17 * aloud) * Math.cos(last + G.SWING) - 9.5 * aloud - cut.pad }, pin = [0, pitch + G.wheel(z).pitch], by = R - head - (was.R - was.cut.head);
    const down = (parts) => parts?.map(([x, y, ...rest]) => [x, y + by, ...rest]);
    return { ...was, Z, R, end, half: end + step / 4, pin, seats, title, cut, parts: down(was.parts), own: down(was.own), up: was.pin[1] + by - pin[1], key: `${was.key}|${lines}` };
  }
  // How many lines a meeting's names take, by whoever has been at it: once two, two it stays as people come and go, until the window is
  // of another size. As narrow as the thinner table is, so what fits there fits on both and neither makes the other. The App would
  // take the names from the meeting itself; here they are read off the seats once they are written, so the first drawing is with two.
  let kind = ""; // which is drawn now
  const rooms = new WeakMap(), ruler = document.createElement("canvas").getContext("2d");
  let counted = null; // the room chat-office.js is asking for: it counts its seats first
  const SEATS = ".seat:not(.seat-ghost)";
  function watch(room) {
    if (rooms.has(room)) return;
    rooms.set(room, { lines: 0, at: "", drawn: 0 });
    room.querySelectorAll = (what) => { if (what === SEATS) counted = room; return Element.prototype.querySelectorAll.call(room, what); };
  }
  function linesOf(room, { seat, text, near }) {
    const one = rooms.get(room), at = `${innerWidth}x${innerHeight}`, compact = Boolean(room.closest("[data-compact-text]")), font = 11 * text;
    if (one.at !== at) Object.assign(one, { at, lines: 0 });
    const wide = (seat * (near + 0.5 * font)) / near - 2.5 * text;
    for (const card of Element.prototype.querySelectorAll.call(room, `${SEATS} .card`)) {
      const [first, next, role] = [".seat-nm", ".seat-next", ".plate"].map((part) => card.querySelector(part)?.textContent || "");
      if (!first) continue;
      const { fontWeight, fontFamily } = getComputedStyle(card.querySelector("text")), name = next ? `${first}${first.endsWith("-") ? "" : " "}${next}` : first;
      ruler.font = `${fontWeight} 100px ${fontFamily}`;
      const long = (ruler.measureText(name).width / 100 + 0.01 * name.length) * font > wide;
      one.lines = Math.max(one.lines, long || (role && !compact) ? 2 : 1);
    }
    return one.lines || 2;
  }
  G.meeting = (...of) => {
    const was = own(...of);
    if (!kind) return was;
    const lines = counted ? linesOf(counted, was.cut) : 2;
    if (counted) rooms.get(counted).drawn = lines;
    if (!made.has(was.cut)) made.set(was.cut, new Map());
    const cuts = made.get(was.cut);
    if (!cuts.has(lines)) cuts.set(lines, { cut: cutOf(was.cut, CUT, lines), plans: new Map() });
    const { cut, plans } = cuts.get(lines);
    if (!plans.has(was)) plans.set(was, lower(was, cut, lines));
    return plans.get(was);
  };
  // The floor plan sets a lone meeting by its small wheel, which has come up: it is told where that was, or the whole table with
  // whoever sits there would go out as far.
  const ring = ChatSwarm.ring;
  ChatSwarm.ring = (units, ...rest) => ring(units.map((unit) => (unit.plan?.up ? { ...unit, hook: [unit.hook[0], unit.hook[1] + unit.plan.up] } : unit)), ...rest);
  // Someone new, or a name written: whether the table is still as deep as they need.
  function reread() {
    if (!kind) return;
    let other = false;
    for (const room of document.querySelectorAll(".stage .room")) {
      const plan = room.querySelector(".table")?.bench?.plan, isNew = !rooms.has(room);
      watch(room);
      if (plan && (isNew || linesOf(room, plan.cut) !== rooms.get(room).drawn)) other = true;
    }
    if (other) dispatchEvent(new Event("agentnave:resized"));
  }

  // ---- what they all draw with, once for the page.
  const fade = (id, across, ...stops) => sv("linearGradient", { id, x1: 0, y1: 0, x2: across ? 1 : 0, y2: across ? 0 : 1 }, ...stops.map(([cls, offset]) => sv("stop", { class: cls, offset })));
  const defs = sv("svg", { id: "proto-defs", width: 0, height: 0, "aria-hidden": "true" }, sv("defs", {},
    fade("proto-top", false, ["back", 0], ["fore", 1]), fade("proto-fall", false, ["fore", 0], ["deep", 1]), fade("proto-gleam", true, ["dim", 0], ["moonlit", 0.5], ["dim", 1])));

  const DESK = '.l-desk:is([src*="/desk.webp"], [src*="/boss-desk.webp"])';
  function dressDesk(img) {
    const old = img.previousElementSibling?.matches(".pd-desk") ? img.previousElementSibling : null, boss = img.getAttribute("src").includes("/boss-desk.webp");
    const key = boss && !THING[kind] ? "" : kind && `${kind}${boss ? " boss" : ""}`; // clockwork's supervisor keeps the desk it has
    if ((old?.dataset.key || "") === key) return;
    old?.remove();
    img.style.visibility = key ? "hidden" : "";
    if (!key) return;
    const node = sv("svg", { class: `desk make ${key}`, viewBox: "0 0 399 200", "aria-hidden": "true" }, ...DESKS[kind](boss ? BOSS : SEAT), ...(boss ? [...LAMP(), ...MUG(), ...THING[kind]()] : []));
    node.dataset.key = key;
    img.before(node);
  }
  // Its measures are in the paths the office has given it: two arcs of the plane, and the outer one of the front.
  function dressTable(bench) {
    const plane = bench.querySelector(":scope > .top")?.getAttribute("d"), front = bench.querySelector(":scope > .front")?.getAttribute("d");
    if (!plane || !front) return;
    const key = kind && `${kind}|${plane}|${front}`, old = bench.querySelector(":scope > .pd-make");
    if ((old?.dataset.key || "") === key) return;
    old?.remove();
    for (const part of bench.children) part.style.display = kind ? "none" : "";
    if (!kind) return;
    const num = (d) => d.match(/-?[\d.]+/g).map(Number), [x, y, R] = num(plane), [, , lip] = num(front), [out] = num(front.split("L")[1].split("A")[1]);
    const node = g(`make ${kind}`, ...TABLES[kind]({ R, lip, out, end: Math.atan2(-x, y) }));
    node.dataset.key = key;
    bench.append(node);
  }
  function dressAll() {
    for (const img of document.querySelectorAll(`${DESK}, .pd-desk + .l-desk`)) if (img.matches(DESK)) dressDesk(img); else { img.previousElementSibling.remove(); img.style.visibility = ""; } // a host with a desk of its own has come
    for (const bench of document.querySelectorAll(".bench")) dressTable(bench);
  }
  // Which each theme has: "" is the office as it is, in both.
  const picked = { clockwork: "", tide: "" };
  function show() {
    const was = kind;
    kind = picked[theme()];
    if (kind) root.dataset.protoDesk = kind; else delete root.dataset.protoDesk;
    if (Boolean(was) !== Boolean(kind)) {
      root.style.setProperty("--pd-head", kind ? CUT.head : 0.75);
      root.style.setProperty("--pd-rise", kind ? 0.6 : 0);
      dispatchEvent(new Event("agentnave:resized"));
      reread();
    }
    dressAll();
    dispatchEvent(new Event("proto-desks"));
  }
  function pick(next) {
    const of = Object.keys(THEMES).find((one) => THEMES[one][next]);
    for (const one of Object.keys(THEMES)) picked[one] = !of ? "" : one === of ? next : picked[one] || BEST[one];
    show();
  }
  const sheet = document.createElement("link");
  Object.assign(sheet, { rel: "stylesheet", href: "prototypes/desks.css" });
  document.head.append(sheet);
  document.body.append(defs);
  new MutationObserver((records) => { if (kind && records.some(({ type, target, addedNodes }) => (type === "attributes" ? target.matches?.(".l-desk") || target.parentNode?.matches?.(".bench") : [...addedNodes].some((node) => node.nodeType === 1 && !node.closest(".pd-make"))))) dressAll(); })
    .observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["d", "src"] });
  let due = 0;
  new MutationObserver((records) => { if (kind && !due && records.some(({ target }) => (target.nodeType === 1 ? target : target.parentNode)?.closest?.(".room, .rooms"))) due = requestAnimationFrame(() => { due = 0; reread(); }); })
    .observe(document.body, { subtree: true, childList: true, characterData: true });
  new MutationObserver(() => { if (kind !== picked[theme()]) show(); }).observe(root, { attributes: true, attributeFilter: ["data-office-theme"] });
  globalThis.ProtoDesks = { THEMES, BEST, theme, pick, now: () => kind };
  pick(new URLSearchParams(location.search).get("desk"));
})();

"use strict";
// A prototype that never ships: three other makes of the seats' desks and the meetings' tables, drawn over the ones the office
// has. preview.js loads it; `&desk=walnut|steel|dial` or a press in the preview's bar picks one, `&low=0|1|2` how the tables stand to those at them, and without either it is the
// office as it is. Nothing of the App knows of it: it only watches what chat-office.js makes and dresses that.
// Every desk has the outline of art/office/desk.webp (399 × 200) and every table the length OfficeGears gives it, so
// nobody else moves. What differs between clockwork and tide is in desks.css, by colour or by which of two marks is seen.
(() => {
  const root = document.documentElement, KINDS = ["walnut", "steel", "dial"];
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

  // ---- a desk. TOP and BOARD are the wood's outline in desk.webp: the plane seen from above, and its front edge.
  const TOP = "M39.5 71H358.5L386 96H12Z", BOARD = "M12 96H386V104.6Q386 106 384.6 106H13.4Q12 106 12 104.6Z";
  const cog = (x, y, r, n = 10) => {
    const at = (radius, a) => `${(x + radius * Math.cos(a)).toFixed(2)} ${(y + radius * Math.sin(a)).toFixed(2)}`, step = (2 * Math.PI) / n;
    return `M${Array.from({ length: n }, (_, i) => [[r - 1.9, -0.32], [r, -0.17], [r, 0.17], [r - 1.9, 0.32]].map(([radius, a]) => at(radius, (i + a) * step)).join("L")).join("L")}Z`;
  };
  const DESKS = {
    // A cabinet-maker's: tapering legs in ferrules, a line let into the top, and one small wheel (in tide a moon) at its middle.
    walnut: () => [
      ...both(() => [p("dark", "M40 105H50.5L48.6 152.4H41.6Z"), p("trim", "M41.4 146H49V152.4H41.7Z"),
        p("front line", "M16.6 105H32V117L29.4 174H19.2L16.6 117Z"), p("shade", "M27 105H32V117L29.4 174H25.4Z"),
        p("trim", "M16.4 113H32.2V117.2H16.4ZM18.7 163.4H29.9L29.4 174H19.2Z"), p("dark", "M32 105.5H47Q34 107 32 121Z")]),
      p("top line", TOP), p("grain", "M58 78.4C120 76.4 170 80 232 78.2S330 77 350 78.6M44 84.6C100 86.4 150 82.8 214 85S320 86 358 84.2M34 90C90 88.4 180 91.6 250 89.8S340 89 368 90.4"),
      p("inlay", "M46.6 74.8H351.4L370.6 92.4H27.4Z"),
      p("front line", BOARD), p("trim", "M12 95.6H386V98H12Z"), p("shade", "M12.4 103H385.6V104.6Q385.6 106 384.2 106H13.8Q12.4 106 12.4 104.6Z"),
      p("trim line in-clockwork", cog(199, 102, 7.4)), sv("circle", { class: "dark in-clockwork", cx: 199, cy: 102, r: 2.2 }),
      sv("circle", { class: "trim line in-tide", cx: 199, cy: 102, r: 6 }), p("dark in-tide", "M199 96A6 6 0 0 0 199 108A8.4 8.4 0 0 1 199 96Z"),
    ],
    // A bridge of a movement: plane and legs are cut from one plate, bevelled, striped as such a plate is, and screwed down.
    steel: () => [
      ...both(() => [
        p("dark line", "M39 105H50V149.4Q50 152 47.4 152H41.6Q39 152 39 149.4Z"),
        p("front line", "M12.6 104H60Q32 105.6 32 130V170.4Q32 174 28.4 174H20.6Q17 174 17 170.4V112Z M21.8 134V160Q21.8 162.6 24.5 162.6T27.2 160V134Q27.2 131.4 24.5 131.4T21.8 134Z", { "fill-rule": "evenodd" }),
        p("bevel thin", "M60 104.8Q32 106.4 32 130V170.4Q32 174 28.4 174"),
        sv("circle", { class: "trim", cx: 24.5, cy: 117, r: 4.6 }), p("slot", "M21.6 119.2L27.4 114.8")]),
      p("top line", TOP), p("stripes", TOP), p("lit", "M39.5 71H358.5L361 73.3H37Z"),
      p("front line", BOARD), p("bevel", "M12.6 97.2H385.4"),
    ],
    // What the supervisor's dial is: its ground in its case, its marks along the edge, and legs that are a line each.
    dial: () => [
      ...both(() => [p("wire far", "M44.5 107V151M39.5 151H49.5"), p("wire", "M24.5 107V172M17 172H32")]),
      p("top line", TOP), p("front line", BOARD),
      p("marks in-clockwork", Array.from({ length: 23 }, (_, i) => (i % 6 === 5 ? "" : `M${(31 + 14.609 * i).toFixed(1)} 98.6V103.4`)).join("")),
      p("marks strong in-clockwork", [5, 11, 17].map((i) => `M${(31 + 14.609 * i).toFixed(1)} 97.6V104.4`).join("")),
      g("in-tide", ...Array.from({ length: 13 }, (_, i) => sv("circle", { class: "night", cx: (43 + 26 * i).toFixed(1), cy: 101, r: 3 })), ...Array.from({ length: 13 }, (_, i) => p("moon", lit((i + 1) / 14, 3), { transform: `translate(${(43 + 26 * i).toFixed(1)} 101)` }))),
    ],
  };
  // The lit part of a moon, as OfficeLook draws it.
  function lit(at, r) {
    const c = Math.cos(2 * Math.PI * at), waxing = at < 0.5;
    return `M0 ${-r}A${r} ${r} 0 0 ${waxing ? 1 : 0} 0 ${r}A${(Math.abs(c) * r).toFixed(3)} ${r} 0 0 ${c > 0 === waxing ? 0 : 1} 0 ${-r}Z`;
  }

  // ---- a table, in the place of OfficeGears' own three paths: the plane from R to `lip`, the front from there to `out`, and
  // both `end` to either side of straight down. Nothing of it goes past those, so the names, figures and teeth keep their room.
  const on = (r, a) => `${(r * Math.sin(a)).toFixed(1)} ${(r * Math.cos(a)).toFixed(1)}`;
  const arc = (r, from, to) => `M${on(r, from)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 0 ${on(r, to)}`;
  const band = (a, b, from, to) => `${arc(a, from, to)}L${on(b, to)}A${b.toFixed(1)} ${b.toFixed(1)} 0 0 1 ${on(b, from)}Z`;
  const rows = (r, end, gap, make) => { const n = Math.floor((end * r) / gap); return Array.from({ length: 2 * n + 1 }, (_, i) => make(((i - n) * gap) / r, i - n)); };
  const TABLES = {
    // A name may go to within a pixel or so of either end and two lines of it to near the lower edge, so what holds a table together
    // is a hair's width there, and its screws and pins are on the plane, where nothing is written.
    walnut({ R, lip, out, end }) {
      const side = 1.6 / R, pins = [-1, 1].map((to) => { const [cx, cy] = on((R + lip) / 2, to * (end - 6 / R)).split(" "); return sv("circle", { class: "trim", cx, cy, r: 1.7 }); });
      return [p("top", band(R, lip, -end, end)), p("grain", [0.36, 0.68].map((v, i) => arc(R + v * (lip - R), -end * (0.86 - 0.3 * i), end * (0.56 + 0.3 * i))).join("")),
        p("front", band(lip, out, -end, end)), p("edge", band(lip, lip + 4, -end, end)), p("shade", band(lip + 4, lip + 5.2, -end, end)),
        p("trim", band(lip - 0.8, lip + 0.8, -end, end) + band(out - 1.4, out, -end, end) + band(lip, out, -end, -end + side) + band(lip, out, end - side, end)), ...pins];
    },
    steel({ R, lip, out, end }) {
      const hair = 0.8 / R, screws = [-1, 1].flatMap((to) => { const [x, y] = on((R + lip) / 2, to * (end - 8 / R)).split(" ").map(Number); return [sv("circle", { class: "trim", cx: x, cy: y, r: 2.6 }), p("slot", `M${(x - 1.7).toFixed(1)} ${(y + 1.1).toFixed(1)}L${(x + 1.7).toFixed(1)} ${(y - 1.1).toFixed(1)}`)]; });
      return [p("top", band(R, lip, -end, end)), p("lit", band(R, R + 1.2, -end, end)), p("front", band(lip, out, -end, end)), p("stripes", band(lip, out, -end, end)),
        p("bevel", arc(lip, -end, end)), p("bevel thin", `M${on(lip, -end + hair)}L${on(out, -end + hair)}M${on(lip, end - hair)}L${on(out, end - hair)}`), ...screws];
    },
    dial({ R, lip, out, end }) {
      const far = lip - 2.2, near = R + 2.6, mid = (R + lip) / 2, r = Math.min(3.2, 0.3 * (lip - R)), side = end - 9 / R;
      const n = 2 * Math.floor((side * R) / 22) + 1, moons = Array.from({ length: n }, (_, i) => (n > 1 ? -side + (2 * side * i) / (n - 1) : 0));
      return [p("front line", band(R + 0.8, out - 0.8, -end + 0.8 / R, end - 0.8 / R)), p("line hair", arc(lip, -end, end)),
        p("marks in-clockwork", rows(R, side, 7, (a, i) => (i % 5 ? `M${on(far - 2.6, a)}L${on(far, a)}` : "")).join("")),
        p("marks strong in-clockwork", rows(R, side, 7, (a, i) => (i % 5 ? "" : `M${on(near, a)}L${on(far, a)}`)).join("")),
        g("in-tide", ...moons.flatMap((a, i) => { const at = { transform: `translate(${on(mid, a)}) rotate(${((-a * 180) / Math.PI).toFixed(1)})` }; return [sv("circle", { class: "night", r, ...at }), p("moon", lit((i + 1) / (n + 1), r), at)]; }))];
    },
  };

  // ---- how high a table is: in the place of OfficeGears.meeting, whose length, curve, places and teeth it keeps. LOWS[0] is the
  // office's own. `head`: how far down a figure the table's edge is (chat.css, .mscene); every knee begins at 0.65 or a little under
  // it, so whoever sits there is behind the table. `lip`: the plane before them. The front the names are on is no deeper than its
  // lines need, one or two (12 units each, chat-office.js, fitSeatCards), but all of a table hides whatever of a figure is under its edge.
  const LOWS = [null, { head: 0.65, lip: 0.16 }, { head: 0.59, lip: 0.16 }], BEST = 1, AIR = { 1: [14, 5], 2: [24, 6] };
  const G = globalThis.OfficeGears, own = G.meeting, DOWN = 0.8 * G.M;
  let low = 0;
  const made = new Map();
  function cutOf(was, { head, lip }, lines) {
    const { size, text, aloud } = was, board = lip * size, [by, air] = AIR[lines];
    return { ...was, lip: board, deep: Math.max(board + by * text + air, board + 0.24 * size, (1.02 - head) * size), head: head * size, say: head * size + 26.5 * aloud };
  }
  // As OfficeGears' `table`, of another cut. The small wheel stays where it was and the table comes down to it, so the room it keeps on
  // the canvas is the one it had (`parts`) and nobody else moves. Neighbours' words are within a hundredth as far apart (`say`).
  function lower(was, cut, at) {
    const { size, text, seat, near, head, aloud, deep } = cut, Z = Math.round((2 / G.M) * (near + deep + G.RIM + DOWN - 2)), z = was.z;
    const { pitch, root, step } = G.wheel(Z), R = root - G.RIM - deep + 2, each = seat / R, places = was.seats.length, last = ((places - 1) / 2) * each, end = last + G.TABLE.over * each;
    const seats = Array.from({ length: places }, (_, i) => { const a = i * each - last; return { a, x: R * Math.sin(a), y: R * Math.cos(a) }; });
    const title = { ...was.title, y: (R - head - 17 * aloud) * Math.cos(last + G.SWING) - 9.5 * aloud - cut.pad }, pin = [0, pitch + G.wheel(z).pitch], by = pin[1] - was.pin[1];
    const down = (parts) => parts?.map(([x, y, ...rest]) => [x, y + by, ...rest]);
    return { ...was, Z, R, end, half: end + step / 4, pin, seats, title, cut, parts: down(was.parts), own: down(was.own), key: `${was.key}|low${at}` };
  }
  // How many lines a meeting's names take, by whoever has been at it: once two, two it stays as people come and go, until the window is
  // of another size. As narrow as the thinner table is, so what fits there fits on both and neither makes the other. The App would
  // take the names from the meeting itself; here they are read off the seats once they are written, so the first drawing is with two.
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
    if (!low) return was;
    const lines = counted ? linesOf(counted, was.cut) : 2, key = `${low}|${lines}`;
    if (counted) rooms.get(counted).drawn = lines;
    if (!made.has(was.cut)) made.set(was.cut, new Map());
    const cuts = made.get(was.cut);
    if (!cuts.has(key)) cuts.set(key, { cut: cutOf(was.cut, LOWS[low], lines), plans: new Map() });
    const { cut, plans } = cuts.get(key);
    if (!plans.has(was)) plans.set(was, lower(was, cut, key));
    return plans.get(was);
  };
  // Someone new, or a name written: whether the table is still as deep as they need.
  function reread() {
    if (!low) return;
    let other = false;
    for (const room of document.querySelectorAll(".stage .room")) {
      const plan = room.querySelector(".table")?.bench?.plan, isNew = !rooms.has(room);
      watch(room);
      if (plan && (isNew || linesOf(room, plan.cut) !== rooms.get(room).drawn)) other = true;
    }
    if (other) dispatchEvent(new Event("agentnave:resized"));
  }
  function sink(next) {
    low = LOWS[next] ? +next : 0;
    root.style.setProperty("--pd-head", LOWS[low]?.head ?? 0.75);
    root.style.setProperty("--pd-rise", low ? 0.6 : 0);
    dispatchEvent(new Event("agentnave:resized"));
    reread();
  }

  // ---- what both draw with, once for the page: the stripes are one fill, however many there are.
  const defs = sv("svg", { id: "proto-defs", width: 0, height: 0, "aria-hidden": "true" }, sv("defs", {},
    sv("linearGradient", { id: "proto-stripes", gradientUnits: "userSpaceOnUse", x1: 0, y1: 0, x2: 13, y2: 5, spreadMethod: "repeat" },
      sv("stop", { class: "from", offset: 0 }), sv("stop", { class: "to", offset: 1 })),
    sv("linearGradient", { id: "proto-top", x1: 0, y1: 0, x2: 0, y2: 1 }, sv("stop", { class: "back", offset: 0 }), sv("stop", { class: "fore", offset: 1 }))));

  let kind = "";
  function dressDesk(img) {
    const own = img.previousElementSibling?.matches(".pd-desk") ? img.previousElementSibling : null;
    if (own?.dataset.kind === kind) return;
    own?.remove();
    img.style.visibility = kind ? "hidden" : "";
    if (!kind) return;
    const node = sv("svg", { class: `desk make ${kind}`, viewBox: "0 0 399 200", "aria-hidden": "true" }, ...DESKS[kind]());
    node.dataset.kind = kind;
    img.before(node);
  }
  // Its measures are in the paths the office has given it: two arcs of the plane, and the outer one of the front.
  function dressTable(bench) {
    const plane = bench.querySelector(":scope > .top")?.getAttribute("d"), front = bench.querySelector(":scope > .front")?.getAttribute("d");
    if (!plane || !front) return;
    const key = kind && `${kind}|${plane}|${front}`, own = bench.querySelector(":scope > .pd-make");
    if ((own?.dataset.key || "") === key) return;
    own?.remove();
    for (const part of bench.children) part.style.display = kind ? "none" : "";
    if (!kind) return;
    const num = (d) => d.match(/-?[\d.]+/g).map(Number), [x, y, R] = num(plane), [, , lip] = num(front), [out] = num(front.split("L")[1].split("A")[1]);
    const node = g(`make ${kind}`, ...TABLES[kind]({ R, lip, out, end: Math.atan2(-x, y) }));
    node.dataset.key = key;
    bench.append(node);
  }
  const DESK = '.l-desk[src*="/desk.webp"]';
  function dressAll() {
    for (const img of document.querySelectorAll(DESK)) dressDesk(img);
    for (const bench of document.querySelectorAll(".bench")) dressTable(bench);
  }
  function pick(next) {
    const first = !kind;
    kind = KINDS.includes(next) ? next : "";
    if (!kind) sink(0); else if (first) sink(BEST); // the office as it is, or a make at the height proposed
    if (kind) root.dataset.protoDesk = kind; else delete root.dataset.protoDesk;
    dressAll();
  }
  const sheet = document.createElement("link");
  Object.assign(sheet, { rel: "stylesheet", href: "prototypes/desks.css" });
  document.head.append(sheet);
  document.body.append(defs);
  new MutationObserver((records) => { if (kind && records.some(({ type, target, addedNodes }) => (type === "attributes" ? target.parentNode?.matches?.(".bench") : [...addedNodes].some((node) => node.nodeType === 1 && !node.closest(".pd-make"))))) dressAll(); })
    .observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["d"] });
  let due = 0;
  new MutationObserver((records) => { if (low && !due && records.some(({ target }) => (target.nodeType === 1 ? target : target.parentNode)?.closest?.(".room, .rooms"))) due = requestAnimationFrame(() => { due = 0; reread(); }); })
    .observe(document.body, { subtree: true, childList: true, characterData: true });
  globalThis.ProtoDesks = { KINDS, LOWS, BEST, pick, sink };
  const asked = new URLSearchParams(location.search);
  pick(asked.get("desk"));
  if (asked.has("low")) sink(asked.get("low"));
})();

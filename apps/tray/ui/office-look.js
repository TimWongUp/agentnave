"use strict";
// The office's two looks. They are one office: who stands where, how large, and what is written is the same in both, and only
// what the rims, the lines, the supervisor's dial and the sign of whoever is at work are made of differs. Clockwork has gears
// and chains (office-gears.js) and a dial that is a clock; tide has water, and a dial with the moon as it is today.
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
  const disc = (...kids) => svg("svg", { viewBox: "-100 -100 200 200" }, ...kids);
  const ring = (r, cls) => svg("circle", { r, class: cls });
  // n strokes across a circle, from one radius to another, the first at twelve; `skip` leaves out every so many.
  const strokes = (n, from, to, skip) => Array.from({ length: n }, (_, i) => (skip && i % skip === 0 ? "" : `M${point(from, (i / n) * 2 * Math.PI - Math.PI / 2)}L${point(to, (i / n) * 2 * Math.PI - Math.PI / 2)}`)).join("");

  // ---- the moon. How far it is on its way from one new moon (0) to the next (1), 1/2 being full: how far its longitude is ahead of
  // the sun's, by the mean motion of both and the six largest terms of what the moon strays from that (Meeus, Astronomical
  // Algorithms, 48.4). That is right to about a degree, or two hours; the dial has a moon to every twelve.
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
  // All of them around the supervisor, the new moon at twelve; tonight's is larger and has the hand.
  const moons = (now) => disc(...Array.from({ length: MOONS }, (_, i) => {
    const a = (i / MOONS) * 2 * Math.PI, r = i === now ? 6.2 : 4.4;
    return svg("g", { class: i === now ? "moon today" : "moon", transform: `translate(${(111.1 * Math.sin(a)).toFixed(2)} ${(-111.1 * Math.cos(a)).toFixed(2)})` }, ring(r, "dark"), ...(i ? [svg("path", { class: "lit", d: lit(i / MOONS, r) })] : []), ring(r, "limb"));
  }), svg("path", { class: "today-hand", d: "M0-103.2L2.7-93.4L0-90.6L-2.7-93.4Z", transform: `rotate(${now * (360 / MOONS)})` }));

  // ---- what people sit at. A desk is drawn in the box of the pictures a supervisor's own furniture is (art/office/boss-desk-*.webp,
  // 399 by 200) and in the same view: TOP is the plane seen from above, `lip` where its front ends, `foot` and `far` where the legs
  // stand. What the host has nothing for (`boss`) is a little thicker and has a few things on it. The middle of a desk ends at its
  // front, for an effort may hang there (.desk-effort). `d`s that look alike are one path: there is a desk for everyone.
  const line = (cls, ...d) => svg("path", { class: cls, d: d.join("") });
  const both = (side) => side((x) => x) + side((x) => 398 - x); // a desk is the same on either side
  const oval = (x, y, rx, ry = rx) => `M${x - rx} ${y}A${rx} ${ry} 0 1 0 ${x + rx} ${y}A${rx} ${ry} 0 1 0 ${x - rx} ${y}Z`;
  const TOP = "M39.5 71H358.5L386 96H12Z", front = (lip) => `M12 96H386V${lip - 2}Q386 ${lip} 384 ${lip}H14Q12 ${lip} 12 ${lip - 2}Z`;
  const MUG = "M90 68.4H109V80Q109 86 103 86H96Q90 86 90 80Z", HANDLE = "M108 71.6Q115 71 114 77T107 81.4";
  // Small waves from one place to another, no two of them alike; `at(x, up)` is where that is.
  const surf = (n, high, at) => `M${at(0, 0)}${Array.from({ length: n }, (_, i) => `Q${at((i + 0.5) / n, high * (1 + 0.45 * Math.sin(i * 2.4)))} ${at((i + 1) / n, 0)}`).join("")}`;
  const row = (from, to, y) => (x, up) => `${(from + (to - from) * x).toFixed(1)} ${(y - up).toFixed(1)}`;
  // A meeting's table hangs from the middle of a circle (office-gears.js): the plane goes from R to `lip`, the front from there to `out`,
  // and both `end` to either side of straight down. Nothing drawn leaves those, and what there is to see is on the plane: the front has names on it.
  const on = (r, a) => `${(r * Math.sin(a)).toFixed(1)} ${(r * Math.cos(a)).toFixed(1)}`;
  const arc = (r, end) => `M${on(r, -end)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 0 ${on(r, end)}`;
  const back = (r, end) => `L${on(r, end)}A${r.toFixed(1)} ${r.toFixed(1)} 0 0 1 ${on(r, -end)}Z`;

  // ---- a look: `plate` is what the supervisor's dial has on it and `hand` what goes round on that; `tell` sets the dial to the
  // time and says in how many ms it has to be told again; `mini` is the sign of whoever is at work beside text, and `live` what
  // is added to it where it moves. `desk` and `table` are what people sit at.
  const LOOKS = {
    clockwork: {
      hand: () => disc(svg("path", { class: "second", d: "M0-104.6V-117.4" })),
      plate: () => disc(svg("path", { class: "minutes", d: strokes(60, 114, 116.4, 5) }), svg("path", { class: "hours", d: strokes(12, 110.6, 116.4, 3) }), svg("path", { class: "quarters", d: strokes(4, 107.6, 116.4) }),
        svg("path", { class: "hour", d: "M0-92.5L5.4-99L0-112L-5.4-99Z" }), svg("path", { class: "minute", d: "M0-92.5L2.4-98L0-117.6L-2.4-98Z" })),
      // The second hand goes a step a second, as a large wheel goes round once a minute; the others move when the minute does.
      tell(dial, now, still) {
        const at = OfficeGears.hands(now);
        for (const name of ["hour", "minute"]) setAttr(dial.querySelector(`.${name}`), "transform", `rotate(${at[name]})`);
        if (!still) dial.querySelector("b").style.transform = `rotate(${at.second}deg)`;
        return still ? Math.min(10000, 60000 - (now % 60000)) : 1000 - (now % 1000);
      },
      mini: () => [ring(4.7), svg("path", { class: "teeth", d: strokes(12, 5.2, 7.1) })],
      // What the supervisor's dial is: its ground in its case, its marks along the edge, and legs that are a line each.
      desk({ lip, foot, far }, boss) {
        const mid = (95 + lip) / 2, marks = (half, which) => Array.from({ length: 23 }, (_, i) => (which(i % 6 === 5) ? `M${(31 + 14.609 * i).toFixed(1)} ${mid - half}V${mid + half}` : "")).join("");
        return [
          line("wire far", both((x) => `M${x(44.5)} ${lip}V${far - 1}M${x(39.5)} ${far - 1}H${x(49.5)}`)), line("wire", both((x) => `M${x(24.5)} ${lip}V${foot - 2}M${x(17)} ${foot - 2}H${x(32)}`)),
          line("board", TOP, front(lip - 1)), line("ticks", marks(2.4, (hour) => !hour)), line("ticks hour", marks(3.4, (hour) => hour)),
          // a lamp to work by, a mug, and a glass of sand
          ...(boss ? [line("wire thin", "M52 77L43 53L64 38", HANDLE, "M338 36V79M356 36V79"), line("board thin", "M34 80Q34 75.6 52 75.6T70 80Q70 84 52 84T34 80Z", "M57 56Q51 36 67 29Q85 25 91 43Z", MUG, "M331 31H363V37H331ZM331 78H363V84H331Z", "M340 37C340 50 345.4 53 345.4 57.5C345.4 62 340 65 340 78H354C354 65 348.6 62 348.6 57.5C348.6 53 354 50 354 37Z"),
            line("brass", oval(43, 53, 3.6), "M60 56.6Q76 57 89.6 45.4Q81 47 74.6 49T60 56.6Z", "M341.6 46Q347 48 352.4 46Q350.6 51.6 347 55.4Q343.4 51.6 341.6 46ZM341.6 77Q342.6 70 347 67.4Q351.4 70 352.4 77Z")] : []),
        ];
      },
      table({ R, lip, out, end }) {
        const n = Math.floor((end * R - 9) / 7), marks = (which, from) => Array.from({ length: 2 * n + 1 }, (_, i) => (which((i - n) % 5 === 0) ? `M${on(from, (7 * (i - n)) / R)}L${on(lip - 2.2, (7 * (i - n)) / R)}` : "")).join("");
        return [line("board", arc(R + 0.8, end - 0.8 / R), back(out - 0.8, end - 0.8 / R)), line("fold", arc(lip, end)), line("ticks", marks((hour) => !hour, lip - 4.8)), line("ticks hour", marks((hour) => hour, R + 2.6))];
      },
    },
    tide: {
      plate: () => moons(tonight(Date.now())),
      tell(dial, now) {
        const at = tonight(now.getTime());
        if (dial.moon !== undefined && dial.moon !== at) dial.querySelector("svg").replaceWith(moons(at));
        dial.moon = at;
        return 600000;
      },
      mini: () => [ring(1.7, "dot"), ring(4.4, "held h0"), ring(7.1, "held h1")],
      live: () => [0, 1 / 2].map((i) => { const node = layer("wave"); node.style.setProperty("--i", String(i)); return node; }),
      // Where the tide stops: sand, the water that has come up it as far as its foam, and piles that stand in it, wet below.
      desk({ lip, foot, far }, boss) {
        const water = surf(12, 6, row(22.4, 375.6, 86.4));
        return [
          line("pile far", both((x) => `M${x(40)} ${lip - 2}H${x(52)}V${far - 2}Q${x(46)} ${far + 1} ${x(40)} ${far - 2}Z`)), line("pile", both((x) => `M${x(16)} ${lip - 2}H${x(34)}V${foot - 3}Q${x(25)} ${foot + 1.4} ${x(16)} ${foot - 3}Z`)),
          line("soaked", both((x) => `M${x(40.8)} ${far - 18}Q${x(46)} ${far - 15} ${x(51.2)} ${far - 18}V${far - 2.6}Q${x(46)} ${far} ${x(40.8)} ${far - 2.6}ZM${x(16.8)} ${foot - 29}Q${x(25)} ${foot - 24} ${x(33.2)} ${foot - 29}V${foot - 3.4}Q${x(25)} ${foot + 0.4} ${x(16.8)} ${foot - 3.4}Z`)),
          line("sand", TOP), line("sea", water, "L385.4 95.6H12.6Z"),
          line("board", both((x) => `M${x(34)} ${lip}H${x(104)}Q${x(94)} ${lip + 9} ${x(84)} ${lip + 3}Q${x(78)} ${lip + 15} ${x(64)} ${lip + 9}Q${x(58)} ${lip + 23} ${x(44)} ${lip + 17}Q${x(42)} ${lip + 27} ${x(34)} ${lip + 29}Z`), front(lip)),
          line("grain", surf(9, 3.4, row(33, 365, 77.6)), both((x) => `M${x(22)} ${lip + 6}V${foot - 38}M${x(28.4)} ${lip + 14}V${foot - 34}`)), line("foam", water, "M13.6 97.2H384.4", both((x) => `M${x(16.8)} ${foot - 29}Q${x(25)} ${foot - 24} ${x(33.2)} ${foot - 29}`)),
          // a moon to work by, a mug, a scallop, and a pebble
          ...(boss ? [line("arm", "M52 77C44 52 50 30 78 30", HANDLE), line("arm lit", "M52 77C44 52 50 30 78 30", HANDLE), line("shell", oval(83, 41, 13.4), "M351 82Q343 81 341 77Q325 68 327.6 53Q332 36 351 35Q370 36 374.4 53Q377 68 361 77Q359 81 351 82Z"),
            line("metal", "M37 80Q37 75 52 75T67 80Q67 83 52 83T37 80Z", "M75 29Q83 23 91 29L88.6 31.4H77.4Z", MUG, "M341.6 77H360.4L357 84H345Z"), line("soaked", "M90.8 69.2H108.2V72H90.8Z"), line("soaked stone", "M313 80Q313 72.6 322 72.6T331 80Q331 84 322 84T313 80Z"),
            line("maria", oval(77, 40, 3.6), oval(87.6, 47.1, 2.7), oval(86.4, 34.8, 2)), line("grain", "M351 78V40M348 77Q339 62 338.6 44M354 77Q363 62 363.4 44M345.4 76.4Q334 67 330.6 54.6M356.6 76.4Q368 67 371.4 54.6")] : []),
        ];
      },
      table({ R, lip, out, end }) {
        const deep = lip - R, along = (v) => (x, up) => on(R + v * deep - up, (2 * x - 1) * end), waves = (v, wide) => Math.round((2 * end * (R + v * deep)) / wide), water = surf(waves(0.66, 25), 0.44 * deep, along(0.66));
        return [line("sand", arc(R, end), back(lip, end)), line("grain", surf(waves(0.3, 41), 0.22 * deep, along(0.3))), line("sea", water, back(lip, end)), line("board", arc(lip, end), back(out, end)), line("foam", water, arc(lip, end)), line("brink", arc(R + 0.6, end - 0.8 / R), back(out - 0.6, end - 0.8 / R))];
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
    if (!clock?.isConnected || root.classList.contains("paused")) return;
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
    const art = LOOKS[theme()], b = document.createElement("b");
    b.append(...[art.hand?.()].filter(Boolean));
    host.lookTrim?.remove();
    clock = host.lookTrim = layer("trim", art.plate(), b);
    clock.theme = theme();
    host.append(clock);
    tell();
  }
  // Takes it off again.
  function strip(host) {
    host.lookTrim?.remove();
    host.lookTrim = null;
  }

  // Draws what someone sits at, or the table of a meeting, once for each theme and measure of it.
  const DESK = { lip: 107, foot: 174, far: 152 }, BOSS = { lip: 111, foot: 178, far: 157 };
  function draw(node, key, make) {
    if (node.lookKey === key) return;
    node.lookKey = key;
    node.replaceChildren(...make(LOOKS[theme()]));
  }
  const desk = (node, boss = false) => draw(node, `${theme()}|${boss}`, (art) => art.desk(boss ? BOSS : DESK, boss));
  const table = (node, plan) => draw(node, `${theme()}|${plan.key}`, (art) => art.table({ R: plan.R, lip: plan.R + plan.cut.lip, out: plan.R + plan.cut.deep, end: plan.end }));

  // ---- the small sign of a state, the same everywhere beside text: each has a form of its own, not only a colour.
  const SIGNS = {
    ask: () => [svg("circle", { class: "solid", r: 7 }), svg("path", { class: "ink", d: "M-2.1-1.7a2.2 2.2 0 1 1 3.3 1.9C.4.7 0 1.1 0 1.9M0 4.3v.1" })],
    bad: () => [svg("path", { class: "solid", d: "M0-7.5L7.5 0L0 7.5L-7.5 0Z" }), svg("path", { class: "ink", d: "M0-3.5V.7M0 3.2v.1" })],
    done: () => [svg("circle", { r: 5.8 }), svg("path", { d: "M-2.5.2L-.7 2L2.6-1.7" })],
    off: () => [svg("circle", { r: 5.8, "stroke-dasharray": "2.3 2.26" })],
    lock: () => [svg("rect", { x: -5, y: -1.2, width: 10, height: 7.4, rx: 1.6 }), svg("path", { d: "M-2.9-1.2V-3.4a2.9 2.9 0 0 1 5.8 0V-1.2" })], // only some may read it
  };
  // `turns`: that of whoever is at work animates (the gear turns in clockwork, water goes out in tide); it stands still wherever it only explains.
  function sign(node, tone, turns = node.signTurns) {
    const art = LOOKS[theme()], on = Boolean(turns && tone === "run"), key = `${theme()}|${tone}|${on}`;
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

  // Another look: everyone changes at once, whatever they are doing.
  let worn = theme();
  listen("agentnave:preferences", () => {
    still();
    if (worn === theme()) return;
    worn = theme();
    OfficeGears.recut();
    if (clock?.isConnected) wear(clock.parentNode);
    for (const node of document.querySelectorAll(".sign")) if (node.signKey) sign(node, node.getAttribute("data-tone"));
    if (state.chat) renderAll(state.chat);
  });
  if (typeof MutationObserver === "function") new MutationObserver(rest).observe(root, { attributes: true, attributeFilter: ["class"] });
  globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.addEventListener?.("change", still);
  still();
  return { theme, wear, strip, desk, table, sign, tell, moon };
})();

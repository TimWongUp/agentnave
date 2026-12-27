"use strict";
// The office's two looks. They are one office: who stands where, how large, and what is written is the same in both, and only
// what the rims, the lines, the supervisor's dial and the sign of whoever is at work are made of differs. Clockwork has gears
// and chains (office-gears.js) and a dial that is a clock; tide has water, and a dial with the moon as it is today.
// What is here is the dial, the signs beside text and the edge of a bubble; their colours are in office-look.css.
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

  // ---- a look: `plate` is what the supervisor's dial has on it and `hand` what goes round on that; `tell` sets the dial to the
  // time and says in how many ms it has to be told again; `mini` is the sign of whoever is at work beside text, `live` what is
  // added to it where it moves, and `bub` the edge of the bubble someone is writing in.
  const PITCH = 30; // from one swell on that edge to the next; they lean the way they run
  const swells = (n) => `M0 0${Array.from({ length: n }, (_, i) => { const x = (v) => i * PITCH + v; return `C${x(9)} 0 ${x(13)}-4.4 ${x(17)}-4.4S${x(20)} 3.2 ${x(24)} 3.2S${x(27)} 0 ${x(30)} 0`; }).join("")}`;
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
      bub: () => svg("svg", {}, svg("path", { d: swells(Math.ceil(900 / PITCH)) })),
    },
  };
  const theme = () => (Object.hasOwn(LOOKS, root.dataset.officeTheme || "") ? root.dataset.officeTheme : "clockwork");

  // ---- the signs' clock. It stands still while the page does, so one that is drawn anew goes on where it was.
  const FADE = 220, ROUND = 60000; // ms: as in office-look.css; whole laps of either sign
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

  // ---- what the supervisor wears, and in tide a bubble. `look` on the element: { kind, tone }.
  const layer = (cls, ...kids) => {
    const node = document.createElement("i");
    node.className = cls;
    node.setAttribute("aria-hidden", "true");
    node.append(...kids);
    return node;
  };
  function mark(kind, tone) {
    const art = LOOKS[theme()], b = document.createElement("b"), dial = kind === "boss";
    b.append(...[dial ? art.hand?.() : art.bub()].filter(Boolean));
    const node = layer("trim", ...(dial ? [art.plate()] : []), b);
    setAttr(node, "data-kind", kind);
    setAttr(node, "data-tone", tone);
    node.theme = theme();
    return node;
  }
  // Puts on what belongs to the state and takes off the rest; asked again and again, it only touches what has changed.
  function wear(host, look) {
    const { kind, tone } = Object.assign((host.look ||= {}), look), dial = kind === "boss";
    const turned = host.lookTone !== undefined && host.lookTone !== tone, old = host.lookTrim;
    const shape = dial ? theme() : LOOKS[theme()].bub && ["run", "ask"].includes(tone) ? `${theme()}|${tone}` : null; // the dial is the same in every state
    host.lookTone = tone;
    if ((old?.shape ?? null) === shape) { if (old) old.dataset.tone = tone; return; }
    const next = shape && mark(kind, tone);
    if (next) { next.shape = shape; host.append(next); }
    host.lookTrim = next;
    // From one state to the next the one mark goes as the other comes, once.
    if (old && !(turned && fade(old, [1, 0]))) old.remove();
    if (next && turned) fade(next, [0, 1]);
    if (dial) { clock = next; tell(); }
  }
  // Takes everything off again.
  function strip(host) {
    host.lookTrim?.remove();
    host.lookTrim = null;
    host.lookTone = undefined;
  }
  // Says whether it plays; what has gone is taken off by the clock, so also when the page came to rest meanwhile.
  function fade(node, opacity) {
    if (typeof node.animate !== "function" || root.hasAttribute("data-still") || resting() || document.hidden) return false;
    node.animate({ opacity }, { duration: FADE, easing: "ease-out", fill: "both" });
    if (!opacity[1]) setTimeout(() => node.remove(), FADE);
    return true;
  }

  // ---- the small sign of a state, the same everywhere beside text: each has a form of its own, not only a colour.
  const SIGNS = {
    ask: () => [svg("circle", { class: "solid", r: 7 }), svg("path", { class: "ink", d: "M-2.1-1.7a2.2 2.2 0 1 1 3.3 1.9C.4.7 0 1.1 0 1.9M0 4.3v.1" })],
    bad: () => [svg("path", { class: "solid", d: "M0-7.5L7.5 0L0 7.5L-7.5 0Z" }), svg("path", { class: "ink", d: "M0-3.5V.7M0 3.2v.1" })],
    done: () => [svg("circle", { r: 5.8 }), svg("path", { d: "M-2.5.2L-.7 2L2.6-1.7" })],
    off: () => [svg("circle", { r: 5.8, "stroke-dasharray": "2.3 2.26" })],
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
    for (const node of document.querySelectorAll("#boss, .msg .bub")) if (node.look) wear(node);
    for (const node of document.querySelectorAll(".sign")) if (node.signKey) sign(node, node.getAttribute("data-tone"));
    if (state.chat) renderAll(state.chat);
  });
  if (typeof MutationObserver === "function") new MutationObserver(rest).observe(root, { attributes: true, attributeFilter: ["class"] });
  globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.addEventListener?.("change", still);
  still();
  return { theme, wear, strip, sign, tell, moon };
})();

"use strict";
// The office's two looks. Clockwork is a movement: teeth, one common beat, steps that rest. Tide is water: layers, long
// swells, nothing that ever stops short. Both say the same things in the same places, so all of that is here once: who
// wears a mark, when it moves and when it rests. A look only draws: its colours and its motion are in office-look.css.
//   state   run moves · ask stands and calls · bad is a broken ring · done and rest are plain and quiet
//   effort  0 to 5, drawn at rest as well: five steps of teeth, or one to five layers of water
globalThis.OfficeLook = (() => {
  const root = document.documentElement, listen = globalThis.window?.addEventListener?.bind(window) || (() => {});
  const svg = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...kids);
    return node;
  };
  const rad = Math.PI / 180, STEPS = 5;
  const point = (r, a, [x, y] = [0, 0]) => `${(x + r * Math.cos(a)).toFixed(2)} ${(y + r * Math.sin(a)).toFixed(2)}`;
  // Part of a circle, from one angle on to the other.
  const arc = (r, a, b, middle) => `M${point(r, a, middle)}A${r.toFixed(2)} ${r.toFixed(2)} 0 ${b - a > Math.PI ? 1 : 0} 1 ${point(r, b, middle)}`;
  const ring = (r, cls, dash) => svg("circle", { r, class: cls, pathLength: dash && 360, "stroke-dasharray": dash });
  // A circle that rises and falls k times on its way round.
  const swell = (r, k, a) => `${Array.from({ length: k * 12 }, (_, i) => `${i ? "L" : "M"}${point(r + a * Math.sin((i / 12) * 2 * Math.PI), (i / k / 6) * Math.PI)}`).join("")}Z`;
  const disc = (...kids) => svg("svg", { viewBox: "-100 -100 200 200" }, ...kids);
  const times = (n, draw) => Array.from({ length: n }, (_, i) => draw(i));
  // Which way along a member's edge reads from left to right, or down.
  const reads = (turn) => (Math.abs(Math.sin(turn)) > 0.35 ? Math.sin(turn) < 0 : Math.cos(turn) > 0) ? 1 : -1;

  // ---- a look: `gauge` and `edge` are the effort in a ring and along a member's piece, `glyph` the same beside text;
  // `ring`, `hand`, `mini` and `flow` are what moves, one list entry for each layer.
  const LOOKS = {
    clockwork: {
      period: 14400, // ms, after which every loop is where it began; nobody is out of step
      skew: () => 0,
      gauge: (level) => times(level && STEPS, (i) => {
        const a = (-90 + (i - 2) * 33) * rad, on = i < level;
        return svg("path", { class: on ? "on" : "off", d: arc(on ? 87.5 : 91, a - 14 * rad, a + 14 * rad), pathLength: 29, "stroke-dasharray": on ? "5 3" : null });
      }),
      edge: (level, { cx, cy, r, turn, span }) => {
        if (!level) return [];
        const way = reads(turn), step = (2 * span) / STEPS, half = step / 2 - 1.6 / r;
        return times(STEPS, (i) => {
          const a = turn + way * (i - 2) * step, on = i < level;
          return svg("path", { class: on ? "on" : "off", d: arc(on ? r - 9.5 : r - 7, a - half, a + half, [cx, cy]) });
        });
      },
      glyph: (level) => times(STEPS, (i) => svg("path", { class: i < level ? "on" : "off", d: `M${2 + i * 4} 12V${i < level ? 2 : 9}` })),
      ring: (kind) => [disc(ring(kind === "boss" ? 106.7 : 102.1, "teeth", kind === "boss" ? "1.2 1.8" : "2.4 3.6"), ring(kind === "boss" ? 106.7 : 102.6, "hours", kind === "boss" ? "1.8 13.2" : "3.4 26.6"))],
      mini: () => svg("g", { class: "turn" }, svg("circle", { r: 3.9 }), svg("circle", { class: "teeth", r: 6.4, pathLength: 80, "stroke-dasharray": "5 5" })),
      hand: ({ cx, cy, r, turn }) => [svg("svg", {}, svg("path", { class: "hand", d: `M${point(r - 13, turn, [cx, cy])}L${point(r + 2.5, turn, [cx, cy])}` }))],
      flow: { pitch: 15, draw: (n, u) => times(n, (i) => `M${((i * 15 + 4) * u).toFixed(1)} ${(-3 * u).toFixed(1)}l${(3.6 * u).toFixed(1)} ${(3 * u).toFixed(1)}l${(-3.6 * u).toFixed(1)} ${(3 * u).toFixed(1)}`).join("") },
    },
    tide: {
      period: 60000,
      skew: () => Math.random() * 60000, // no two waters rise together
      gauge: (level) => times(level, (i) => svg("path", { class: "on", d: arc(90 - i * 5.4, (-186 + i * 7) * rad, (6 - i * 7) * rad) })),
      edge: (level, { cx, cy, r, turn, span }) => times(level, (i) => {
        const half = span * (0.94 - i * 0.1);
        return svg("path", { class: "on", d: arc(r - 6.5 - i * 3.7, turn - half, turn + half, [cx, cy]) });
      }),
      glyph: (level) => times(STEPS, (i) => svg("path", { class: i < level ? "on" : "off", d: arc(3 + i * 2.7, -142 * rad, -38 * rad, [11, 15.5]) })),
      ring: (kind) => {
        const [r, k, a] = kind === "boss" ? [106.7, 36, 1.9] : [101.6, 16, 2.4];
        const wave = (cls, k, a) => disc(svg("path", { class: cls, d: swell(r, k, a) }));
        return [wave("wave", k, a), wave("wave under", k - 5, a * 1.25), disc(ring(r, "swell"))];
      },
      mini: () => svg("g", { class: "turn" }, svg("path", { d: swell(5.6, 6, 1.1) }), svg("circle", { r: 1.6, class: "dot" })),
      hand: ({ cx, cy, r, turn, span }) => [svg("svg", {}, svg("path", { class: "hand", d: arc(r, turn - span * 0.34, turn + span * 0.34, [cx, cy]) }))],
      // Swells that lean the way they run.
      flow: { pitch: 30, draw: (n, u) => `M0 0${times(n, (i) => { const x = (v) => ((i * 30 + v) * u).toFixed(1), y = (v) => (v * u).toFixed(1); return `C${x(9)} ${y(0)} ${x(13)} ${y(-4.4)} ${x(17)} ${y(-4.4)}S${x(20)} ${y(3.2)} ${x(24)} ${y(3.2)}S${x(27)} ${y(0)} ${x(30)} ${y(0)}`; }).join("")}` },
    },
  };
  const theme = () => (Object.hasOwn(LOOKS, root.dataset.officeTheme || "") ? root.dataset.officeTheme : "clockwork");

  // ---- one clock for every loop. It stands still while the page does, so whoever joins later is still in step.
  let lost = 0, since = 0;
  const time = () => globalThis.performance?.now?.() || 0;
  const resting = () => root.classList.contains("paused") || root.classList.contains("blurred");
  const phase = (node) => node.style.setProperty("--t", `${-Math.round(((since || time()) - lost + (node.skew ??= LOOKS[theme()].skew())) % LOOKS[theme()].period)}ms`);
  const rest = () => {
    if (resting()) since ||= time();
    else if (since) { lost += time() - since; since = 0; }
  };
  const still = () => root.toggleAttribute("data-still", Boolean(globalThis.ANAppearance?.uiReducedMotion?.matches));
  // Out of sight nothing runs; back in sight it falls in with the others.
  const sight = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting) for (const node of target.matches(".strand") ? [target] : target.querySelectorAll(":scope > .trim")) phase(node);
      target.toggleAttribute("data-unseen", !isIntersecting);
    }
  }, { rootMargin: "60px" }) : null;

  // ---- what someone wears. `look` on the element: { kind, tone, level, arc }; kind: boss, ring, arc or bub.
  const layer = (cls, kids) => {
    const node = document.createElement("i");
    node.className = cls;
    node.setAttribute("aria-hidden", "true");
    node.append(...kids.map((kid) => { const b = document.createElement("b"); b.append(kid); return b; }));
    return node;
  };
  function moving(cls, { kind, arc: piece }) {
    const art = LOOKS[theme()];
    const node = layer(cls, kind === "bub" ? [svg("svg", {}, svg("path", { d: art.flow.draw(Math.ceil(900 / art.flow.pitch), 1) }))] : kind === "arc" ? art.hand(piece) : art.ring(kind));
    if (kind === "bub") node.style.setProperty("--pitch", `${art.flow.pitch}px`);
    node.setAttribute("data-kind", kind);
    if (kind === "arc") for (const [name, value] of [["--cx", `${piece.cx.toFixed(1)}px`], ["--cy", `${piece.cy.toFixed(1)}px`], ["--sweep", `${((piece.span * 0.8) / rad).toFixed(2)}deg`]]) node.style.setProperty(name, value);
    phase(node);
    return node;
  }
  const MOVES = new Set(["run", "ask"]), ENDS = new Set(["done", "bad"]);
  // Puts on what belongs to the state and takes off the rest; asked again and again, it only touches what has changed.
  function wear(host, look) {
    const { kind, tone, level = 0, arc: piece } = Object.assign((host.look ||= {}), look);
    if (!kind) return strip(host);
    if (kind === "arc" && !piece) return;
    const shape = `${theme()}|${kind}|${(kind === "arc" && piece.key) || ""}`;
    if (kind !== "bub") {
      const drawn = `${shape}|${level}`;
      if (host.lookGauge !== drawn) {
        host.lookGauge = drawn;
        const art = LOOKS[theme()];
        host.querySelector(".effort")?.replaceChildren(...(kind === "arc" ? art.edge(level, piece) : art.gauge(level)));
      }
    }
    let trim = host.lookTrim;
    if (trim && (!MOVES.has(tone) || trim.shape !== shape)) { trim.remove(); trim = host.lookTrim = null; }
    if (MOVES.has(tone) && !trim) {
      trim = host.lookTrim = moving("trim", host.look);
      trim.shape = shape;
      host.append(trim);
    }
    if (trim) setAttr(trim, "data-tone", tone);
    if (Boolean(trim) !== Boolean(host.lookSeen)) { host.lookSeen = Boolean(trim); trim ? sight?.observe(host) : (sight?.unobserve(host), host.removeAttribute("data-unseen")); }
    const was = host.lookTone;
    host.lookTone = tone;
    if (was === undefined || was === tone || kind === "bub") return;
    if (tone === "run" && was !== "ask") pass(host, "run");
    else if (MOVES.has(was) && ENDS.has(tone)) pass(host, tone);
  }
  // Takes everything off again: someone who is drawn anew, or in another form that wears nothing.
  function strip(host) {
    host.lookTrim?.remove();
    if (host.lookSeen) sight?.unobserve(host);
    host.lookTrim = null;
    host.lookSeen = false;
    host.lookGauge = "";
    host.lookTone = undefined;
  }
  // A short passage from one state to the next: put on, played once, taken off, also when it could not play.
  function pass(host, tone) {
    if (typeof host.animate !== "function" || root.hasAttribute("data-still") || resting() || document.hidden) return;
    const node = moving("pass", host.look);
    node.setAttribute("data-tone", tone);
    host.append(node);
    setTimeout(() => node.remove(), 800);
  }

  // ---- the small sign of a state, the same everywhere beside text: each has a form of its own, not only a colour.
  const SIGNS = {
    ask: () => [svg("circle", { class: "solid", r: 7 }), svg("path", { class: "ink", d: "M-2.1-1.7a2.2 2.2 0 1 1 3.3 1.9C.4.7 0 1.1 0 1.9M0 4.3v.1" })],
    bad: () => [svg("path", { class: "solid", d: "M0-7.5L7.5 0L0 7.5L-7.5 0Z" }), svg("path", { class: "ink", d: "M0-3.5V.7M0 3.2v.1" })],
    done: () => [svg("circle", { r: 5.8 }), svg("path", { d: "M-2.5.2L-.7 2L2.6-1.7" })],
    off: () => [svg("circle", { r: 5.8, "stroke-dasharray": "2.3 2.26" })],
  };
  function sign(node, tone) {
    const key = `${theme()}|${tone}`;
    if (node.signKey === key) return node;
    node.signKey = key;
    node.classList.add("sign");
    setAttr(node, "data-tone", tone);
    setAttr(node, "aria-hidden", "true");
    const b = document.createElement("b");
    b.append(svg("svg", { viewBox: "-8 -8 16 16" }, ...(tone === "run" ? [LOOKS[theme()].mini()] : (SIGNS[tone] || SIGNS.off)())));
    node.replaceChildren(b);
    phase(node);
    return node;
  }

  // The line from the supervisor to a block: a rail, what runs along it, and a joint at either end. `from` and `to`: the
  // part of it that is seen. A question in the team marks the team's end alone; the work beside it runs on.
  function flow(strand, { from, to, u }) {
    const key = `${theme()}|${from}|${to}|${u}`;
    if (strand.lookKey === key) return;
    strand.lookKey = key;
    from += 5 * u;
    to -= 6 + 4.5 * u; // its joints stand clear of both rings and of what turns around them
    const { pitch, draw } = LOOKS[theme()].flow, long = Math.max(0, to - from), tail = Math.min(long / 2, 46 * u);
    const lane = (cls, x, width) => {
      const node = layer(cls, [svg("svg", {}, svg("path", { d: draw(Math.ceil(width / (pitch * u)) + 2, u) }))]);
      Object.assign(node.style, { left: `${x}px`, width: `${width}px` });
      node.style.setProperty("--pitch", `${pitch * u}px`);
      return node;
    };
    const plain = (cls, x) => { const node = layer(cls, []); node.style.left = `${x}px`; return node; };
    const rail = plain("rail", from);
    rail.style.width = `${long}px`;
    strand.replaceChildren(rail, lane("lane", from, long), lane("lane tail", to - tail, tail), plain("joint near", from), plain("joint far", to));
    if (!strand.lookSeen) { strand.lookSeen = true; sight?.observe(strand); }
    phase(strand);
  }

  // Effort. Every CLI names its own levels, so the names it reports are put on one ladder of five; a name that is not on
  // it, or none, draws nothing. The name itself is always told as it came.
  const LADDER = { minimal: 1, low: 1, medium: 2, high: 3, xhigh: 4, max: 5, ultra: 5 };
  const level = (name) => LADDER[String(name || "").toLowerCase()] || 0;
  const glyph = (name) => { const n = level(name); return n ? svg("svg", { class: "effort-glyph", viewBox: "0 0 22 14", "aria-hidden": "true" }, ...LOOKS[theme()].glyph(n)) : null; };

  // Another look: everyone changes at once, whatever they are doing.
  let worn = theme();
  listen("agentnave:preferences", () => {
    still();
    if (worn === theme()) return;
    worn = theme();
    for (const node of document.querySelectorAll("#floor .strand, #floor .desk, #floor .seat, #floor .table, #boss, .msg .bub")) {
      if (node.lookKey) node.lookKey = "";
      if (node.look) { node.lookGauge = ""; wear(node); }
    }
    for (const node of document.querySelectorAll(".sign")) if (node.signKey) sign(node, node.getAttribute("data-tone"));
    if (state.chat) renderAll(state.chat);
  });
  if (typeof MutationObserver === "function") new MutationObserver(rest).observe(root, { attributes: true, attributeFilter: ["class"] });
  globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.addEventListener?.("change", still);
  still();
  return { theme, wear, strip, sign, flow, level, glyph };
})();

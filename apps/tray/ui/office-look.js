"use strict";
// The office's two looks. In clockwork everyone is a wheel (office-gears.js) and the supervisor's dial is a clock that is right.
// Tide is water: layers and long swells. Who wears a mark, when it moves and when it rests is here once; a look only draws.
// Their colours are in office-look.css.
//   state   run turns, slowly, and nothing else ever does · ask, bad, done and rest stand still
globalThis.OfficeLook = (() => {
  const root = document.documentElement, listen = globalThis.window?.addEventListener?.bind(window) || (() => {});
  const svg = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) if (value != null) node.setAttribute(name, value);
    node.append(...kids);
    return node;
  };
  const rad = Math.PI / 180;
  const point = (r, a, [x, y] = [0, 0]) => `${(x + r * Math.cos(a)).toFixed(2)} ${(y + r * Math.sin(a)).toFixed(2)}`;
  // Part of a circle, from one angle on to the other.
  const arc = (r, a, b, middle) => `M${point(r, a, middle)}A${r.toFixed(2)} ${r.toFixed(2)} 0 ${b - a > Math.PI ? 1 : 0} 1 ${point(r, b, middle)}`;
  // A circle that rises and falls k times on its way round.
  const swell = (r, k, a) => `${Array.from({ length: k * 12 }, (_, i) => `${i ? "L" : "M"}${point(r + a * Math.sin((i / 12) * 2 * Math.PI), (i / k / 6) * Math.PI)}`).join("")}Z`;
  const disc = (...kids) => svg("svg", { viewBox: "-100 -100 200 200" }, ...kids);

  const ring = (r, cls, dash, whole) => svg("circle", { r, class: cls, pathLength: whole, "stroke-dasharray": dash });
  // n strokes across a circle, from one radius to another, the first at twelve; `skip` leaves out every so many.
  const strokes = (n, from, to, skip) => Array.from({ length: n }, (_, i) => (skip && i % skip === 0 ? "" : `M${point(from, (i / n) * 2 * Math.PI - Math.PI / 2)}L${point(to, (i / n) * 2 * Math.PI - Math.PI / 2)}`)).join("");

  // The walls of a room, w by h with corners of radius r, rising and falling by `a` about every `each` px.
  function walls({ w, h, r }, each, a) {
    const [x, y, q] = [w / 2 - r, h / 2 - r, (Math.PI / 2) * r], long = 4 * (x + y + q), k = Math.round(long / each), n = k * 8;
    // from the middle of the right wall on: half that wall, a corner, a whole one ...
    const at = (s) => {
      for (const [i, straight] of [2 * y, 2 * x, 2 * y, 2 * x, 2 * y].entries()) {
        const turn = (i * Math.PI) / 2, [cx, cy] = [[x, y], [-x, y], [-x, -y], [x, -y], [x, y]][i], back = i ? straight : y;
        if (s < back) { const left = back - s; return [cx + left * Math.sin(turn), cy - left * Math.cos(turn), turn]; }
        if ((s -= back) < q) return [cx, cy, turn + s / r];
        s -= q;
      }
    };
    return `${Array.from({ length: n }, (_, i) => { const [cx, cy, turn] = at((i / n) * long), out = r - 1 + a * Math.sin((i / 8) * 2 * Math.PI); return `${i ? "L" : "M"}${(w / 2 + cx + out * Math.cos(turn)).toFixed(1)} ${(h / 2 + cy + out * Math.sin(turn)).toFixed(1)}`; }).join("")}Z`;
  }

  // ---- a look: `turn` is how long the mark of whoever is at work takes to go round, `turns` whose mark does and how, `marks`
  // who wears one and in which state, `mark` draws it, `plate` what stands still beneath it, `steady` whose is the same in every
  // state, and `mini` the sign beside text. A plate with `.hour` and `.minute` is a clock, whose mark is the second hand.
  // With `gears` whoever else is on the canvas stands in a wheel, a team's in the mesh of its lead's.
  // Its lines are chains; a look without draws them itself, by `flow`.
  const swells = (n, u) => `M0 0${Array.from({ length: n }, (_, i) => { const x = (v) => ((i * PITCH + v) * u).toFixed(1), y = (v) => (v * u).toFixed(1); return `C${x(9)} ${y(0)} ${x(13)} ${y(-4.4)} ${x(17)} ${y(-4.4)}S${x(20)} ${y(3.2)} ${x(24)} ${y(3.2)}S${x(27)} ${y(0)} ${x(30)} ${y(0)}`; }).join("")}`;
  const PITCH = 30; // from one swell on a line to the next; they lean the way they run
  const LOOKS = {
    clockwork: {
      turn: 60000,
      gears: true,
      turns: {},
      marks: (kind) => kind === "boss",
      steady: (kind) => kind === "boss",
      mark: () => disc(svg("path", { class: "second", d: "M0-104.6V-117.4" })),
      plate: () => disc(svg("path", { class: "minutes", d: strokes(60, 114, 116.4, 5) }), svg("path", { class: "hours", d: strokes(12, 110.6, 116.4, 3) }), svg("path", { class: "quarters", d: strokes(4, 107.6, 116.4) }),
        svg("path", { class: "hour", d: "M0-92.5L5.4-99L0-112L-5.4-99Z" }), svg("path", { class: "minute", d: "M0-92.5L2.4-98L0-117.6L-2.4-98Z" })),
      mini: () => [ring(4.7), svg("path", { class: "teeth", d: strokes(12, 5.2, 7.1) })],
    },
    tide: {
      turn: 80000,
      turns: { ring: "round", arc: "along" },
      marks: (kind, tone) => tone === "run" || (tone === "ask" && kind !== "room"),
      mark: (kind, tone, piece) => {
        if (kind === "room") return svg("svg", {}, svg("path", { class: "wave", d: walls(piece, 34, 2.2) }));
        if (kind === "bub") return svg("svg", {}, svg("path", { d: swells(Math.ceil(900 / PITCH), 1) }));
        if (kind === "arc") return svg("svg", {}, svg("path", { class: "hand", d: arc(piece.r, piece.turn - piece.span * 0.34, piece.turn + piece.span * 0.34, [piece.cx, piece.cy]) }));
        const [r, k, a] = kind === "boss" ? [106.7, 36, 1.9] : [101.6, 16, 2.4];
        // Whoever waits is still water: the swell lies down to a plain ring.
        return disc(...(tone === "ask" ? [svg("circle", { r, class: "swell" })] : [svg("path", { class: "wave", d: swell(r, k, a) }), svg("path", { class: "wave under", d: swell(r, k - 5, a * 1.25) })]));
      },
      mini: () => [svg("path", { d: swell(5.6, 6, 1.1) }), svg("circle", { r: 1.6, class: "dot" })],
      // The water and its end, where somebody asks, with a joint at either end that stands clear of both rings.
      flow: ({ from, to, u }) => {
        from += 5 * u;
        to -= 6 + 4.5 * u;
        const long = Math.max(0, to - from), tail = Math.min(long / 2, 46 * u), step = PITCH * u;
        const at = (node, x, width) => { Object.assign(node.style, { left: `${x}px` }, width != null && { width: `${width}px` }); return node; };
        const lane = (cls, x, width) => {
          const off = (x - from) % step; // the end goes on where the rest of the line stops
          return at(layer(cls, svg("svg", {}, svg("path", { d: swells(Math.ceil((width + off) / step), u), transform: `translate(${(-off).toFixed(2)} 0)` }))), x, width);
        };
        return [at(layer("rail"), from, long), lane("lane", from, long), lane("lane tail", to - tail, tail), at(layer("joint near"), from), at(layer("joint far"), to)];
      },
    },
  };
  const theme = () => (Object.hasOwn(LOOKS, root.dataset.officeTheme || "") ? root.dataset.officeTheme : "clockwork");

  // ---- the one loop there is: whoever is at work has their mark go round. Its clock stands still while the page
  // does, so a mark that is drawn anew goes on where it was.
  const FADE = 220; // ms, as in office-look.css
  let lost = 0, since = 0;
  const time = () => globalThis.performance?.now?.() || 0;
  const resting = () => root.classList.contains("paused") || root.classList.contains("blurred");
  const phase = (node) => node.style.setProperty("--t", `${-Math.round(((since || time()) - lost) % LOOKS[theme()].turn)}ms`);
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

  // ---- the clock. It goes by the wall clock and not by its own count, so whatever happened meanwhile, a sleep, another time
  // zone, an hour more or less in spring, is right again with the next second. The second hand goes a step a second, as a large
  // wheel goes round once a minute; the others move when the minute does. Nothing runs while the page is out of sight, and it is
  // told the time before it is seen again. While the page is only at rest it can still be read, so the second hand stops and the
  // others go on, as with less motion.
  let clock = null, ticking = 0;
  function tell() {
    clearTimeout(ticking);
    ticking = 0;
    if (!clock?.isConnected || root.classList.contains("paused")) return;
    const now = new Date(), at = OfficeGears.hands(now), still = root.hasAttribute("data-still") || resting();
    for (const name of ["hour", "minute"]) setAttr(clock.querySelector(`.${name}`), "transform", `rotate(${at[name]})`);
    if (!still) clock.querySelector("b").style.transform = `rotate(${at.second}deg)`;
    ticking = setTimeout(tell, still ? Math.min(10000, 60000 - (now % 60000)) : 1000 - (now % 1000));
  }
  // Out of sight nothing turns.
  const sight = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting) phase(target.lookTrim || target);
      target.toggleAttribute("data-unseen", !isIntersecting);
    }
  }, { rootMargin: "60px" }) : null;

  // ---- what someone wears. `look` on the element: { kind, tone, arc }; kind: a ring around a figure, an arc for whoever has a
  // piece of a round, the supervisor, a meeting's room, a bubble.
  const layer = (cls, ...kids) => {
    const node = document.createElement("i");
    node.className = cls;
    node.setAttribute("aria-hidden", "true");
    node.append(...kids);
    return node;
  };
  function mark(kind, tone, piece) {
    const b = document.createElement("b");
    const art = LOOKS[theme()], plate = art.plate?.(kind, tone);
    b.append(art.mark(kind, tone, piece));
    const node = layer("trim", ...(plate ? [plate] : []), b);
    setAttr(node, "data-kind", kind);
    setAttr(node, "data-tone", tone);
    setAttr(node, "data-turns", (tone === "run" && art.turns[kind]) || null);
    if (kind === "arc") for (const [name, value] of [["--cx", `${piece.cx.toFixed(1)}px`], ["--cy", `${piece.cy.toFixed(1)}px`], ["--sweep", `${((piece.span * 0.5) / rad).toFixed(2)}deg`]]) node.style.setProperty(name, value);
    phase(node);
    return node;
  }
  // Puts on what belongs to the state and takes off the rest; asked again and again, it only touches what has changed.
  function wear(host, look) {
    const art = LOOKS[theme()], { kind, tone, arc: piece } = Object.assign((host.look ||= {}), look);
    if (!kind) return strip(host);
    if ((kind === "arc" || kind === "room") && !piece) return;
    const turned = host.lookTone !== undefined && host.lookTone !== tone, old = host.lookTrim;
    const shape = art.marks(kind, tone) ? `${theme()}|${kind}|${piece?.key || ""}|${art.steady?.(kind) ? "" : tone}` : null;
    host.lookTone = tone;
    if ((old?.shape ?? null) === shape) { if (old) old.dataset.tone = tone; return; }
    const next = shape && mark(kind, tone, piece);
    if (next) { next.shape = shape; host.append(next); }
    host.lookTrim = next;
    // From one state to the next the one mark goes as the other comes, once.
    if (old && !(turned && fade(old, [1, 0]))) old.remove();
    if (next && turned) fade(next, [0, 1]);
    if (next?.querySelector(".hour")) { clock = next; tell(); }
    const turns = Boolean(next) && tone === "run" && kind in art.turns;
    if (turns !== Boolean(host.lookSeen)) { host.lookSeen = turns; turns ? sight?.observe(host) : (sight?.unobserve(host), host.removeAttribute("data-unseen")); }
  }
  // Takes everything off again: someone who is drawn anew, or in another form that wears nothing.
  function strip(host) {
    host.lookTrim?.remove();
    if (host.lookSeen) sight?.unobserve(host);
    host.lookTrim = null;
    host.lookSeen = false;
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
  // `turns`: that of whoever is at work goes round, in a look with gears; it stands still wherever it only explains.
  function sign(node, tone, turns = node.signTurns) {
    const key = `${theme()}|${tone}`, on = Boolean(turns && tone === "run" && LOOKS[theme()].gears);
    node.signTurns = turns;
    if (node.signKey === key) return node;
    if (on !== node.hasAttribute("data-live")) {
      node.toggleAttribute("data-live", on);
      if (on) { phase(node); sight?.observe(node); }
      else { sight?.unobserve(node); node.removeAttribute("data-unseen"); }
    }
    node.signKey = key;
    node.classList.add("sign");
    setAttr(node, "data-tone", tone);
    setAttr(node, "aria-hidden", "true");
    node.replaceChildren(svg("svg", { viewBox: "-8 -8 16 16" }, ...(tone === "run" ? LOOKS[theme()].mini() : (SIGNS[tone] || SIGNS.off)())));
    return node;
  }

  // The line from the supervisor to a block, for a look without gears. The strand it is drawn on reaches from one ring to the
  // other (chat-office.js). `from` and `to`: where the rings are.
  function flow(strand, ends) {
    const key = JSON.stringify(ends);
    if (strand.lookKey === key) return;
    strand.lookKey = key;
    strand.replaceChildren(...LOOKS[theme()].flow(ends));
  }

  // Another look: everyone changes at once, whatever they are doing.
  let worn = theme();
  listen("agentnave:preferences", () => {
    still();
    if (worn === theme()) return;
    worn = theme();
    for (const node of document.querySelectorAll("#floor .strand, #floor .desk, #floor .room, #boss, .msg .bub")) {
      if (node.lookKey) node.lookKey = "";
      if (node.look) wear(node);
    }
    for (const node of document.querySelectorAll(".sign")) if (node.signKey) sign(node, node.getAttribute("data-tone"));
    if (state.chat) renderAll(state.chat);
  });
  if (typeof MutationObserver === "function") new MutationObserver(rest).observe(root, { attributes: true, attributeFilter: ["class"] });
  globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.addEventListener?.("change", still);
  still();
  return { theme, geared: () => Boolean(LOOKS[theme()].gears), wear, strip, sign, flow, tell };
})();

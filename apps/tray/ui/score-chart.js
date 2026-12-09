"use strict";
// The score histogram, drawn as plain SVG like the usage charts; no chart library.
window.ScoreChart = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const W = 320, H = 128, LEFT = 30, RIGHT = 8, TOP = 10, BASE = 106;
  const el = (tag, attrs, ...kids) => {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs || {})) if (value != null && value !== false) node.setAttribute(key, String(value));
    node.append(...kids.filter(kid => kid != null && kid !== false));
    return node;
  };
  const fmt = value => String(Number(value.toFixed(2)));

  // `hist` comes from ScoreLogic.histogram; bars from a bin at or above `threshold` use the accent.
  function histogram(hist, threshold) {
    const peak = Math.max(1, ...hist.bins.map(bin => bin.count));
    const slot = (W - LEFT - RIGHT) / hist.bins.length;
    const y = count => BASE - (count / peak) * (BASE - TOP);
    const span = hist.max - hist.min;
    const x = value => LEFT + (span > 0 ? ((value - hist.min) / span) * (W - LEFT - RIGHT) : (W - LEFT - RIGHT) / 2);
    const nodes = [
      el("line", { class: "s-gridline", x1: LEFT, x2: W - RIGHT, y1: y(peak), y2: y(peak) }),
      el("text", { class: "s-axis", x: LEFT - 5, y: y(peak) + 3.5, "text-anchor": "end" }, String(peak)),
      el("text", { class: "s-axis", x: LEFT - 5, y: BASE + 3.5, "text-anchor": "end" }, "0"),
    ];
    hist.bins.forEach((bin, i) => {
      const above = (bin.lo + bin.hi) / 2 >= threshold - 1e-9;
      nodes.push(el("rect", {
        class: `s-bar${above ? " above" : ""}`, "data-count": bin.count, "data-above": above ? "1" : "0",
        x: LEFT + i * slot + 1, y: y(bin.count), width: Math.max(1, slot - 2), height: BASE - y(bin.count), rx: 2,
      }));
    });
    nodes.push(
      el("line", { class: "s-base", x1: LEFT, x2: W - RIGHT, y1: BASE, y2: BASE }),
      el("text", { class: "s-axis", x: LEFT, y: H - 6, "text-anchor": "start" }, fmt(hist.min)),
      el("text", { class: "s-axis", x: W - RIGHT, y: H - 6, "text-anchor": "end" }, fmt(hist.max)),
    );
    const mark = Math.min(W - RIGHT, Math.max(LEFT, x(threshold)));
    nodes.push(el("line", { class: "s-cut", x1: mark, x2: mark, y1: TOP - 4, y2: BASE }));
    return el("svg", { class: "s-hist", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": AN.L("主分数分布", "Score distribution") }, ...nodes);
  }

  return { histogram };
})();

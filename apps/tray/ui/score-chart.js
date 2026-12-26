"use strict";
// The score histogram, drawn as plain SVG like the usage charts; no chart library.
window.ScoreChart = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const W = 320, LEFT = 38, RIGHT = 10, TOP = 10;
  const el = (tag, attrs, ...kids) => {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs || {})) if (value != null && value !== false) node.setAttribute(key, String(value));
    node.append(...kids.filter(kid => kid != null && kid !== false));
    return node;
  };
  const fmt = value => String(Number(value.toFixed(2)));
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

  // Shorten a level label to fit inside one bar slot by visual width (CJK/ellipsis count as 2 columns).
  function shortDesc(text, maxCols) {
    const chars = [...String(text || "").trim()];
    const width = ch => (ch.charCodeAt(0) > 127 ? 2 : 1);
    if (chars.reduce((a, ch) => a + width(ch), 0) <= maxCols) return chars.join("");
    let cols = 0, out = "";
    for (const ch of chars) {
      const w = width(ch);
      if (cols + w + 2 > maxCols) return out ? `${out}…` : ch;
      out += ch;
      cols += w;
    }
    return out;
  }

  // `hist` comes from ScoreLogic.levelHistogram or ScoreLogic.histogram.
  function histogram(hist, threshold) {
    const levelsMode = hist.mode === "levels";
    const plotW = W - LEFT - RIGHT;
    const slot = plotW / hist.bins.length;
    const maxCols = Math.floor((slot - 4) / 6);
    const hasLabels = levelsMode && maxCols >= 4 && hist.bins.some(bin => bin.label != null && String(bin.label).trim() !== "");
    const BASE = hasLabels ? 94 : 104;
    const H = hasLabels ? 138 : 128;
    const peak = Math.max(1, ...hist.bins.map(bin => bin.count));
    const y = count => BASE - (count / peak) * (BASE - TOP);

    const nodes = [
      el("line", { class: "s-gridline", x1: LEFT, x2: W - RIGHT, y1: y(peak), y2: y(peak) }),
      el("text", { class: "s-axis", x: LEFT - 5, y: y(peak) + 3.5, "text-anchor": "end" }, AN.L(`${peak} 条`, String(peak))),
      el("text", { class: "s-axis", x: LEFT - 5, y: BASE + 3.5, "text-anchor": "end" }, "0"),
    ];

    if (levelsMode) {
      const gap = Math.min(5, Math.max(1.5, slot * 0.14));
      hist.bins.forEach((bin, i) => {
        const cx = LEFT + (i + 0.5) * slot;
        const above = bin.index >= threshold - 1e-9;
        const fullLabel = bin.label != null ? String(bin.label).trim() : "";
        const tip = `${bin.index}${fullLabel ? ` · ${fullLabel}` : ""} (${bin.count})`;
        nodes.push(el("g", {},
          el("title", {}, tip),
          el("rect", {
            class: `s-bar${above ? " above" : ""}`, "data-count": bin.count, "data-above": above ? "1" : "0",
            x: LEFT + i * slot + gap, y: y(bin.count), width: Math.max(2, slot - gap * 2), height: BASE - y(bin.count), rx: 3,
          })));
        const tickText = hasLabels ? String(bin.index) : AN.L(`${bin.index} 分`, String(bin.index));
        nodes.push(el("g", {},
          el("title", {}, tip),
          el("text", { class: "s-axis", x: cx, y: BASE + 15, "text-anchor": "middle" }, tickText)));
        if (hasLabels && fullLabel) {
          nodes.push(el("g", {},
            el("title", {}, fullLabel),
            el("text", { class: "s-axis s-axis-desc", x: cx, y: BASE + 29, "text-anchor": "middle" }, shortDesc(fullLabel, maxCols))));
        }
      });
      const mark = LEFT + (clamp(threshold, hist.min, hist.max) + 0.5) * slot;
      nodes.push(
        el("line", { class: "s-base", x1: LEFT, x2: W - RIGHT, y1: BASE, y2: BASE }),
        el("line", { class: "s-cut", x1: mark, x2: mark, y1: TOP - 4, y2: BASE }),
      );
    } else {
      const span = hist.max - hist.min;
      const x = value => LEFT + (span > 0 ? ((value - hist.min) / span) * plotW : plotW / 2);
      hist.bins.forEach((bin, i) => {
        const above = (bin.lo + bin.hi) / 2 >= threshold - 1e-9;
        nodes.push(el("rect", {
          class: `s-bar${above ? " above" : ""}`, "data-count": bin.count, "data-above": above ? "1" : "0",
          x: LEFT + i * slot + 1, y: y(bin.count), width: Math.max(1, slot - 2), height: BASE - y(bin.count), rx: 2,
        }));
      });
      const mark = Math.min(W - RIGHT, Math.max(LEFT, x(threshold)));
      nodes.push(
        el("line", { class: "s-base", x1: LEFT, x2: W - RIGHT, y1: BASE, y2: BASE }),
        el("text", { class: "s-axis", x: LEFT, y: H - 6, "text-anchor": "start" }, fmt(hist.min)),
        el("text", { class: "s-axis", x: W - RIGHT, y: H - 6, "text-anchor": "end" }, fmt(hist.max)),
        el("line", { class: "s-cut", x1: mark, x2: mark, y1: TOP - 4, y2: BASE }),
      );
    }

    return el("svg", { class: "s-hist", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": AN.L("主分数分布", "Score distribution") }, ...nodes);
  }

  return { histogram };
})();

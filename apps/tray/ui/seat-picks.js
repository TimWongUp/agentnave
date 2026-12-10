"use strict";
// Seat-pick view of the scoring page (ADR-0150 §5): a read-only look at the service's seat-picks/
// files through /app/seat-picks. Nothing is called and nothing is written back.
// Layout after magpie's routing view (MIT, © yetone: internal/gui/assets/plugins/routing): one
// card with the source → hub → candidates stage and its wires, a caption with the counters, and
// the dotted step list; no code is copied.
window.SeatPicks = (() => {
  const { h, L } = AN;
  const Logic = window.SeatPickLogic;
  const SVG = "http://www.w3.org/2000/svg";
  const EXPAND_KEY = "agentnave.seat-picks.expand";
  const COLLAPSED_OTHERS = 3;
  const state = { data: null, failed: false, id: null, picked: false, expandAll: false };
  try { if (localStorage.getItem(EXPAND_KEY) === "1") state.expandAll = true; } catch { /* collapsed by default */ }
  const ui = {};
  const MODES = () => ({ agn: "AgentNave", t3: "T3 Code" });
  const ACCESS = () => ({ read: L("只读", "Read"), write: L("可写", "Write") });
  const cli = provider => AN.cliName(provider);

  const records = () => state.data?.records || [];
  const current = () => records().find(record => record.id === state.id) || null;
  // The list's mark: the outcome, and whether the pick went around a blocked candidate.
  const isRerouted = record => (typeof record.rerouted === "boolean" ? record.rerouted : Logic.rerouted(record));
  const tone = record => (record.outcome === "picked" ? (isRerouted(record) ? "rerouted" : "picked") : record.outcome);
  const OUTCOME = () => ({ picked: L("已选中", "Picked"), rerouted: L("改道", "Rerouted"), unavailable: L("无可用", "Unavailable"), failed: L("失败", "Failed") });

  async function load() {
    try {
      state.data = await AN.load("/app/seat-picks");
      state.failed = false;
      if (!state.picked || !current()) state.id = records()[0]?.id || null;
    } catch {
      state.failed = true;
    }
  }

  // ---- the stage ----------------------------------------------------------------------
  function brand() {
    if (!document.createElementNS) return h("span.mark");
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 44 44");
    svg.setAttribute("aria-hidden", "true");
    const stem = document.createElementNS(SVG, "path");
    stem.setAttribute("class", "stem");
    stem.setAttribute("d", "M10 35V10L32 35V20");
    const drop = document.createElementNS(SVG, "ellipse");
    drop.setAttribute("class", "drop");
    for (const [key, value] of [["cx", 32], ["cy", 10], ["rx", 4], ["ry", 4]]) drop.setAttribute(key, value);
    svg.append(stem, drop);
    return h("span.mark", {}, svg);
  }
  function node(kind, lead, title, sub, pill) {
    return h(`div.sp-node.${kind}`, {}, ...(lead ? [lead] : []), h("b", { title }, title),
      ...(sub ? [h("small", { title: sub }, sub)] : []), ...(pill ? [h("i", {}, pill)] : []));
  }
  function candidateNode(candidate) {
    const status = candidate.status;
    const name = Logic.who(candidate, cli);
    const model = Logic.modelText(candidate);
    const tail = status === "skipped"
      ? h("span.sp-cand-why", { title: candidate.reason || "" }, Logic.blockedText(candidate, L))
      : status === "first" ? h("span.sp-tag", {}, L("先派", "First")) : h("span.sp-backup", {}, L("备用", "Backup"));
    return h("li.sp-cand", { "data-status": status },
      h("span.sp-dot", { "aria-hidden": "true" }),
      h("span.sp-cand-who", {}, h("b", { title: name }, name), ...(model ? [h("code", { title: model }, model)] : [])),
      tail);
  }
  function seatNode(seat, record) {
    const picked = Boolean(record.picked && seat.id === record.picked);
    const candidates = seat.candidates || [];
    const skippedCount = candidates.filter(candidate => candidate.status === "skipped").length;
    const allSkipped = candidates.length > 0 && skippedCount === candidates.length;
    // With nothing picked, the seats that had no way through show why in place.
    const expanded = picked || state.expandAll || (record.outcome === "unavailable" && allSkipped);
    const share = Logic.percent(seat.probability);
    const props = {
      "data-seat": seat.id,
      ...(picked ? { "data-picked": "1" } : {}),
      ...(expanded ? {} : { "data-compact": "1" }),
      ...(allSkipped ? { "data-all-skipped": "1" } : {}),
    };
    const meter = [];
    if (skippedCount && !expanded) meter.push(h("span.sp-skip-count", {}, L(`跳过 ${skippedCount}`, `${skippedCount} skipped`)));
    if (share) {
      const fill = h("span.sp-bar-fill");
      fill.style.width = share;
      meter.push(h("span.sp-bar", { "aria-hidden": "true" }, fill), h("span.sp-pct", {}, share));
    }
    const head = h("div.sp-seat-head", {},
      h("b", { title: seat.id }, seat.id),
      ...(seat.name && seat.name !== seat.id ? [h("span.sp-seat-role", {}, seat.name)] : []),
      h("span.sp-seat-meter", {}, ...meter));
    return h("li.sp-seat", props, head, ...(expanded ? [h("ol.sp-cands", {}, ...Logic.routeOrder(candidates).map(candidateNode))] : []));
  }
  // Collapsed: the picked seat, the next few by probability and any seat with a skipped
  // candidate; the rest fold into one row so the steps stay in view.
  function seatRows(seats, record) {
    const shown = state.expandAll ? seats : Logic.visibleSeats(seats, record, COLLAPSED_OTHERS);
    const rows = shown.map(seat => seatNode(seat, record));
    const hidden = seats.length - shown.length;
    if (hidden > 0) {
      const more = h("button.sp-more", { type: "button" }, L(`其余 ${hidden} 个工位`, `${hidden} more seats`));
      more.addEventListener("click", toggleExpand);
      rows.push(h("li.sp-more-row", {}, more));
    }
    return rows;
  }
  function toggleExpand() {
    state.expandAll = !state.expandAll;
    try { localStorage.setItem(EXPAND_KEY, state.expandAll ? "1" : "0"); } catch { /* not remembered */ }
    render();
  }

  // The wires between the nodes, drawn over the stage once its boxes are laid out: boss to hub,
  // then hub to each seat row, the picked one solid.
  function drawWires() {
    const stage = ui.stage;
    if (!stage?.isConnected || !stage.getBoundingClientRect || !document.createElementNS) return;
    const box = stage.getBoundingClientRect();
    const boss = stage.querySelector(".sp-boss")?.getBoundingClientRect();
    const hub = stage.querySelector(".sp-hub")?.getBoundingClientRect();
    if (!boss || !hub || !box.width) return;
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "sp-wires");
    svg.setAttribute("aria-hidden", "true");
    const wire = (from, to, kind) => {
      const path = document.createElementNS(SVG, "path");
      const bend = Math.max(16, (to.x - from.x) / 2);
      path.setAttribute("d", `M${from.x} ${from.y} C${from.x + bend} ${from.y} ${to.x - bend} ${to.y} ${to.x} ${to.y}`);
      if (kind) path.setAttribute("class", kind);
      svg.append(path);
    };
    const mid = rect => rect.top - box.top + rect.height / 2;
    const hubY = mid(hub);
    wire({ x: boss.right - box.left, y: mid(boss) }, { x: hub.left - box.left, y: hubY }, "lit");
    for (const row of stage.querySelectorAll(".sp-seat, .sp-more-row")) {
      const head = (row.querySelector(".sp-seat-head") || row).getBoundingClientRect();
      wire({ x: hub.right - box.left, y: hubY }, { x: head.left - box.left, y: mid(head) }, row.dataset.picked ? "lit" : "rest");
    }
    stage.querySelector(".sp-wires")?.remove();
    stage.prepend(svg);
  }
  const scheduleWires = () => window.requestAnimationFrame?.(drawWires);

  function renderDetail(record) {
    const seats = Logic.orderedSeats(record);
    const hasCompact = seats.some(seat => seat.id !== record.picked && !(record.outcome === "unavailable" && (seat.candidates || []).every(candidate => candidate.status === "skipped")));
    const head = h("div.sp-head", {},
      h("div.sp-what", {},
        h("b", { title: record.task || "" }, record.task || "—"),
        h("small", {}, [Logic.stamp(record.at), MODES()[record.mode] || record.mode, ACCESS()[record.access] || record.access].filter(Boolean).join(" · "))));
    if (hasCompact) {
      const button = h("button.sp-expand", { type: "button", "aria-expanded": String(state.expandAll) }, state.expandAll ? L("收起", "Collapse") : L("展开", "Expand"));
      button.addEventListener("click", toggleExpand);
      head.append(button);
    }
    const host = record.host ? cli(record.host) : L("未知宿主", "Unknown host");
    const hub = node(record.decider ? "sp-hub" : "sp-hub.solo", brand(), "AgentNave",
      record.decider ? Logic.deciderName(record.decider) : L("未调用决策模型", "No decision model"), L("选位", "Seat pick"));
    ui.stage = h("div.sp-stage", {},
      node("sp-boss", record.host ? AN.hostTile(record.host) : null, host, MODES()[record.mode] || ""),
      hub,
      h("ol.sp-seats", {}, ...(seats.length ? seatRows(seats, record) : [h("li.sp-none", {}, record.outcome === "failed" ? L("决策模型没有给出结果", "No answer from the decision model") : L("没有工位", "No seats"))])));
    const counts = state.data?.counts || { picks: 0, rerouted: 0, failed: 0 };
    const stat = (label, value) => h("span.sp-stat", {}, h("b", {}, String(value)), h("span", {}, label));
    ui.detail.replaceChildren(
      head,
      ui.stage,
      h("div.sp-foot", {},
        h("p.sp-cap", {}, Logic.caption(record, L, cli)),
        h("div.sp-stats", {}, stat(L("选位", "Picks"), counts.picks), stat(L("改道", "Rerouted"), counts.rerouted), stat(L("失败", "Failed"), counts.failed))),
      h("section.sp-how", {},
        h("h3", {}, L("这一次是怎么挑的", "How this one was picked")),
        h("ul.sp-steps", {}, ...Logic.steps(record, L, cli).map(step => h("li", { "data-kind": step.kind },
          h("span.sp-step-text", {}, step.text),
          ...(step.raw ? [h("code.sp-raw", {}, step.raw)] : []))))));
    scheduleWires();
  }

  // ---- list ---------------------------------------------------------------------------
  function renderList() {
    const sig = records().map(record => `${record.id}|${tone(record)}`).join(",");
    if (ui.listSig !== sig) {
      ui.listSig = sig;
      ui.list.replaceChildren(...records().map(record => h("button.sp-item", { type: "button", "data-id": record.id, title: record.task || "" },
        h("span.sp-mark", { "data-tone": tone(record), title: OUTCOME()[tone(record)] }),
        h("span.sp-picked", record.picked ? {} : { "data-empty": "1" }, record.picked || OUTCOME()[tone(record)] || "—"),
        h("span.sp-time", {}, Logic.stamp(record.at)),
        h("span.sp-task", {}, record.task || "—"),
        ...(tone(record) === "rerouted" || tone(record) === "failed" ? [h("span.sp-flag", { "data-tone": tone(record) }, OUTCOME()[tone(record)])] : []))));
    }
    for (const item of ui.list.querySelectorAll(".sp-item")) item.setAttribute("aria-current", String(item.dataset.id === state.id));
    const notes = [];
    if (state.data?.skipped) notes.push(L(`跳过了 ${state.data.skipped} 行损坏的记录`, `${state.data.skipped} damaged lines skipped`));
    if (state.data?.truncated) notes.push(L("记录太多，只读了最近的一部分", "Too many records: only the latest were read"));
    ui.note.textContent = notes.join(" · ");
    ui.note.hidden = !notes.length;
  }

  function render() {
    if (!ui.root) return;
    const none = state.data !== null && !records().length, failed = state.data === null && state.failed;
    ui.empty.hidden = !(none || failed);
    ui.empty.textContent = failed ? L("读取失败", "Could not read") : L("还没有选位记录", "No seat picks yet");
    ui.content.hidden = none || state.data === null;
    if (ui.content.hidden) return;
    renderList();
    const record = current();
    const counts = state.data?.counts || {};
    const sig = record ? `${record.id}|${state.expandAll ? 1 : 0}|${counts.picks}|${counts.rerouted}|${counts.failed}` : "";
    if (ui.detailSig !== sig) {
      ui.detailSig = sig;
      if (record) renderDetail(record); else ui.detail.replaceChildren();
    }
  }

  // ---- layout -------------------------------------------------------------------------
  function build(root) {
    ui.root = root;
    ui.note = h("p.sp-note", { hidden: true });
    ui.list = h("div.sp-list", { role: "list" });
    ui.detail = h("div.sp-card");
    ui.listSig = null;
    ui.detailSig = null;
    ui.content = h("div.sp-content", { hidden: true },
      h("div.sp-split", {}, h("div.sp-side", {}, ui.list, ui.note), ui.detail));
    ui.empty = h("div.s-empty", { hidden: true });
    root.replaceChildren(ui.empty, ui.content);
    ui.list.addEventListener("click", event => {
      const item = event.target?.closest?.(".sp-item");
      if (!item) return;
      state.id = item.dataset.id;
      state.picked = true;
      render();
    });
    ui.resize?.disconnect();
    ui.resize = window.ResizeObserver ? new ResizeObserver(scheduleWires) : null;
    ui.resize?.observe(ui.detail);
  }

  return { build, load, render };
})();

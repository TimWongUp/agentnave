"use strict";
// Seat-pick view of the scoring page (ADR-0150 §5): a read-only look at the service's seat-picks/
// files through /app/seat-picks. Nothing is called and nothing is written back.
// Layout after magpie's routing view (MIT, © yetone: internal/gui/assets/plugins/routing): the
// source → hub → candidates row, the counters and the dotted step list; no code is copied.
window.SeatPicks = (() => {
  const { h, L } = AN;
  const Logic = window.SeatPickLogic;
  const EXPAND_KEY = "agentnave.seat-picks.expand";
  const COLLAPSED_OTHERS = 3;
  const state = { data: null, failed: false, id: null, picked: false, expandAll: false };
  try { if (localStorage.getItem(EXPAND_KEY) === "1") state.expandAll = true; } catch { /* collapsed by default */ }
  const ui = {};
  const MODES = () => ({ agn: "AgentNave", t3: "T3 Code" });
  const ACCESS = () => ({ read: L("只读", "Read"), write: L("可写", "Write") });
  const MARKS = { info: "·", skip: "○", pick: "●", fail: "✕" };
  const cli = provider => AN.cliName(provider);

  const records = () => state.data?.records || [];
  const current = () => records().find(record => record.id === state.id) || null;
  // The list's mark: the outcome, and whether the pick went around a blocked candidate.
  const isRerouted = record => (typeof record.rerouted === "boolean" ? record.rerouted : Logic.rerouted(record));
  const tone = record => (record.outcome === "picked" ? (isRerouted(record) ? "rerouted" : "picked") : record.outcome);
  const OUTCOME = () => ({ picked: L("已选中", "Picked"), rerouted: L("已改道", "Rerouted"), unavailable: L("无可用", "Unavailable"), failed: L("失败", "Failed") });
  const outcomeMark = record => h("span.sp-mark", { "data-tone": tone(record), title: OUTCOME()[tone(record)] }, record.outcome === "failed" ? "✕" : record.outcome === "unavailable" ? "○" : "●");

  async function load() {
    try {
      state.data = await AN.load("/app/seat-picks");
      state.failed = false;
      if (!state.picked || !current()) state.id = records()[0]?.id || null;
    } catch {
      state.failed = true;
    }
  }

  // ---- the open record ----------------------------------------------------------------
  function node(kind, title, sub, lead) {
    return h(`div.sp-node.${kind}`, {}, ...(lead ? [lead] : []), h("b", { title }, title), ...(sub ? [h("small", { title: sub }, sub)] : []));
  }
  function candidateNode(candidate) {
    const status = candidate.status;
    const name = Logic.candidateName(candidate, cli);
    return h("li.sp-cand", { "data-status": status },
      h("span.sp-cand-mark", { "aria-hidden": "true" }, status === "skipped" ? "○" : "●"),
      h("span.sp-cand-body", {},
        h("span.sp-cand-name", { title: name }, name),
        ...(status === "skipped" ? [h("span.sp-cand-why", {}, Logic.blockedText(candidate, L))] : [])),
      ...(status === "first" ? [h("span.sp-tag", {}, L("先派", "First"))] : []));
  }
  function seatNode(seat, record) {
    const picked = Boolean(record.picked && seat.id === record.picked);
    const expanded = picked || state.expandAll;
    const candidates = seat.candidates || [];
    const skippedCount = candidates.filter(candidate => candidate.status === "skipped").length;
    const allSkipped = candidates.length > 0 && skippedCount === candidates.length;
    const share = typeof seat.probability === "number" ? seat.probability : null;
    const fill = h("span.s-fill", picked ? { "data-tone": "finished" } : {});
    fill.style.width = `${Math.round((share || 0) * 100)}%`;
    const props = {
      ...(picked ? { "data-picked": "1" } : {}),
      ...(expanded ? {} : { "data-compact": "1" }),
      ...(allSkipped ? { "data-all-skipped": "1" } : {}),
    };
    const role = seat.name && seat.name !== seat.id ? [h("span.sp-seat-role", {}, seat.name)] : [];
    const pct = share == null ? "" : `${Math.round(share * 100)}%`;
    if (!expanded) {
      return h("div.sp-seat", props,
        h("div.sp-seat-head", {},
          h("b", { title: seat.id }, seat.id),
          ...role,
          h("span.sp-seat-meter", {},
            ...(skippedCount > 0 ? [h("span.sp-skip-count", {}, L(`跳过 ${skippedCount}`, `${skippedCount} skipped`))] : []),
            ...(share == null ? [] : [h("span.s-track", {}, fill)]),
            ...(pct ? [h("span.sp-pct", {}, pct)] : []))));
    }
    return h("div.sp-seat", props,
      h("div.sp-seat-head", {},
        h("b", { title: seat.id }, seat.id),
        ...role,
        h("span.sp-pct", {}, pct)),
      ...(share == null ? [] : [h("span.s-track", {}, fill)]),
      h("ol.sp-cands", {}, ...candidates.map(candidateNode)));
  }
  // Collapsed: the picked seat, the next few by probability and any seat with a skipped
  // candidate; the rest fold into one row so the step list stays in view.
  function seatRows(seats, record) {
    const shown = state.expandAll ? seats : Logic.visibleSeats(seats, record, COLLAPSED_OTHERS);
    const rows = shown.map(seat => seatNode(seat, record));
    const hidden = seats.length - shown.length;
    if (hidden > 0) {
      const more = h("button.sp-more", { type: "button" }, L(`其余 ${hidden} 个工位`, `${hidden} more seats`));
      more.addEventListener("click", toggleExpand);
      rows.push(more);
    }
    return rows;
  }
  function toggleExpand() {
    state.expandAll = !state.expandAll;
    try { localStorage.setItem(EXPAND_KEY, state.expandAll ? "1" : "0"); } catch { /* not remembered */ }
    render();
  }
  function renderDetail(record) {
    const host = record.host ? cli(record.host) : L("未知宿主", "Unknown host");
    const decider = record.decider
      ? node("sp-hub", record.decider.source, record.decider.model)
      : record.outcome === "picked"
        ? node("sp-hub.solo", L("只有一个可用工位", "Only one seat was usable"))
        : record.outcome === "unavailable"
          ? node("sp-hub.solo", L("没有可用工位", "No seat was usable"))
          : node("sp-hub.solo", L("决策模型", "Decision model"), record.error?.code || L("未调用", "Not called"));
    const seats = Logic.orderedSeats(record);
    const hasCompact = seats.some(seat => !record.picked || seat.id !== record.picked);
    let expandBar = null;
    if (hasCompact) {
      const btn = h("button.sp-expand", {
        type: "button",
        "aria-expanded": String(state.expandAll),
      }, state.expandAll ? L("收起", "Collapse") : L("展开", "Expand"));
      btn.addEventListener("click", toggleExpand);
      expandBar = h("div.sp-detail-bar", {}, btn);
    }
    ui.detail.replaceChildren(
      ...(expandBar ? [expandBar] : []),
      h("div.sp-flow", {},
        node("sp-boss", host, [MODES()[record.mode] || record.mode, ACCESS()[record.access] || record.access].filter(Boolean).join(" · "), record.host ? AN.hostTile(record.host) : null),
        h("span.sp-edge", { "aria-hidden": "true" }),
        decider,
        h("span.sp-edge.dashed", { "aria-hidden": "true" }),
        h("div.sp-seats", {}, ...(seats.length ? seatRows(seats, record) : [h("div.sp-none", {}, "—")]))),
      h("section.sp-how", {},
        h("h3", {}, L("这一次是怎么挑的", "How this one was picked")),
        h("ul.sp-steps", {}, ...Logic.steps(record, L, cli).map(step => h("li", { "data-kind": step.kind },
          h("span.sp-step-mark", { "aria-hidden": "true" }, MARKS[step.kind]),
          h("span.sp-step-text", {}, step.text),
          ...(step.raw ? [h("code.sp-raw", {}, step.raw)] : []))))));
  }

  // ---- list and counters --------------------------------------------------------------
  function renderList() {
    const sig = records().map(record => `${record.id}|${tone(record)}`).join(",");
    if (ui.listSig !== sig) {
      ui.listSig = sig;
      ui.list.replaceChildren(...records().map(record => h("button.sp-item", { type: "button", "data-id": record.id, title: record.task || "" },
        outcomeMark(record),
        h("span.sp-time", {}, Logic.stamp(record.at)),
        h("span.sp-picked", record.picked ? {} : { "data-empty": "1" }, record.picked || OUTCOME()[tone(record)] || "—"),
        h("span.sp-task", {}, record.task || "—"))));
    }
    for (const item of ui.list.querySelectorAll(".sp-item")) item.setAttribute("aria-current", String(item.dataset.id === state.id));
  }
  function renderCounts() {
    const counts = state.data?.counts || { picks: 0, rerouted: 0, failed: 0 };
    ui.picks.textContent = String(counts.picks);
    ui.rerouted.textContent = String(counts.rerouted);
    ui.failedCount.textContent = String(counts.failed);
    const notes = [];
    if (state.data?.skipped) notes.push(L(`已跳过 ${state.data.skipped} 行损坏数据`, `${state.data.skipped} damaged lines skipped`));
    if (state.data?.truncated) notes.push(L("记录过多，只读了最近的一部分", "Too many records: only the latest were read"));
    ui.note.textContent = notes.join(" · ");
  }

  function render() {
    if (!ui.root) return;
    const none = state.data !== null && !records().length, failed = state.data === null && state.failed;
    ui.empty.hidden = !(none || failed);
    ui.empty.textContent = failed ? L("读取失败", "Could not read") : L("还没有选位记录", "No seat picks yet");
    ui.content.hidden = none || state.data === null;
    if (ui.content.hidden) return;
    renderCounts();
    renderList();
    const record = current();
    const sig = record ? `${record.id}|${state.expandAll ? 1 : 0}` : "";
    if (ui.detailSig !== sig) {
      ui.detailSig = sig;
      if (record) renderDetail(record); else ui.detail.replaceChildren();
    }
  }

  // ---- layout -------------------------------------------------------------------------
  function build(root) {
    const stat = (label, value) => h("span.sp-stat", {}, value, h("span", {}, label));
    ui.root = root;
    ui.picks = h("b");
    ui.rerouted = h("b");
    ui.failedCount = h("b");
    ui.note = h("span.s-note");
    ui.list = h("div.sp-list", { role: "list" });
    ui.detail = h("div.sp-detail");
    ui.listSig = null;
    ui.detailSig = null;
    ui.content = h("div.sp-content", { hidden: true },
      h("div.sp-top", {}, ui.note,
        h("div.sp-stats", {}, stat(L("选位次数", "Picks"), ui.picks), stat(L("改道", "Rerouted"), ui.rerouted), stat(L("失败", "Failed"), ui.failedCount))),
      h("div.sp-split", {}, ui.list, ui.detail));
    ui.empty = h("div.s-empty", { hidden: true });
    root.replaceChildren(ui.empty, ui.content);
    ui.list.addEventListener("click", event => {
      const item = event.target?.closest?.(".sp-item");
      if (!item) return;
      state.id = item.dataset.id;
      state.picked = true;
      render();
    });
  }

  return { build, load, render };
})();

"use strict";
// Seat-pick view of the scoring page (ADR-0150 §5): a read-only look at the service's seat-picks/
// files through /app/seat-picks. Nothing is called and nothing is written back.
// After magpie's live routing stage (MIT, © yetone: internal/gui/assets/plugins/routing): bosses →
// hub → seats with wires between them, a dot that flies the way each pick goes, a caption with
// the counters over it and a short list of the latest picks under it; no code is copied.
window.SeatPicks = (() => {
  const { h, L } = AN;
  const Logic = window.SeatPickLogic;
  const SVG = "http://www.w3.org/2000/svg";
  const RECENT = 8;
  const FLIGHT_MS = 650;
  const state = { data: null, failed: false, id: null, chosen: false, seen: null };
  const ui = {};
  const anim = { token: 0, phase: null };
  const MODES = () => ({ agn: "AgentNave", t3: "T3 Code" });
  const cli = provider => AN.cliName(provider);
  const now = () => Date.now();

  const records = () => state.data?.records || [];
  const byId = id => records().find(record => record.id === id) || null;
  const shown = () => byId(state.id);
  const isRerouted = record => (typeof record.rerouted === "boolean" ? record.rerouted : Logic.rerouted(record));
  const tone = record => (Logic.live(record, now()) ? "running" : Logic.ended(record, now()) ? "ended"
    : record.outcome === "picked" ? (isRerouted(record) ? "rerouted" : "picked") : record.outcome);
  const OUTCOME = () => ({
    running: L("打分中", "Scoring"), ended: L("没有结果", "No result"), picked: L("已选中", "Picked"),
    rerouted: L("改道", "Rerouted"), unavailable: L("没有可用工位", "No seat available"), failed: L("出错", "Failed"),
  });
  const reduced = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  const canFly = () => !reduced() && !document.hidden && typeof window.requestAnimationFrame === "function";

  // ---- loading and what changed --------------------------------------------------------
  // The first read only sets the stage. After it, a pick seen running and then finished flies its
  // second half, one that starts flies to the hub, and one that appears finished flies the whole way.
  async function load() {
    let data;
    try {
      data = await AN.load("/app/seat-picks");
      state.failed = false;
    } catch {
      state.failed = true;
      return;
    }
    const before = state.seen;
    state.data = data;
    state.seen = new Map(records().map(record => [record.id, record.outcome]));
    const newest = records()[0] || null;
    if (before && newest && before.get(newest.id) !== newest.outcome) {
      state.id = newest.id;
      state.chosen = false;
      queue(newest, before.get(newest.id) === "running" ? "finish" : newest.outcome === "running" ? "start" : "full");
    } else if (!state.chosen || !shown()) {
      state.id = newest?.id || null;
      state.chosen = false;
    }
  }

  function queue(record, phase) {
    anim.token += 1;
    anim.phase = { id: record.id, phase, token: anim.token };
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
  // The decision model's own logo (LobeHub, through the shared avatars), else AgentNave's mark.
  const deciderMark = decider => (decider && window.Avatars ? Avatars.create("model", decider.source, decider.model, "sp-logo") : brand());

  function bossNode(host, mode) {
    return h("div.sp-node.sp-boss", { "data-host": host },
      AN.hostTile(host), h("b", { title: cli(host) }, cli(host)), h("small", {}, MODES()[mode] || ""));
  }
  function hubNode(view, record) {
    const running = Logic.live(record, now());
    // The hub is the decision model, named and drawn as itself; a pick that did not ask it says so.
    const solo = Boolean(record && !record.decider && !running);
    const model = Logic.deciderName(view.decider);
    return h(`div.sp-node.sp-hub${running ? ".busy" : ""}${solo ? ".solo" : ""}`, {},
      deciderMark(view.decider),
      h("b", { title: model || "AgentNave" }, model || "AgentNave"),
      h("small", {}, solo ? L("未调用决策模型", "No decision model") : "AgentNave"),
      h("i", {}, running ? L("打分中", "Scoring") : L("选位", "Seat pick")));
  }
  // A full chip names the model and why it was passed over; a short one only who it is and, when
  // blocked, when it is back (the rest is in its tooltip).
  function candidateChip(candidate, record, full) {
    const status = candidate.status;
    const model = Logic.modelText(candidate);
    const blocked = status === "skipped" ? Logic.blockedText(candidate, L, now()) : "";
    const back = status === "skipped" ? Logic.resetText(candidate.resets_at, L, now()).split(" · ")[0] || Logic.why(candidate, L) : "";
    return h("li.sp-cand", { "data-status": status, title: [Logic.who(candidate, cli), model, blocked].filter(Boolean).join(" · ") },
      h("span.sp-dot", { "aria-hidden": "true" }),
      h("b", {}, Logic.who(candidate, cli)),
      ...(full && model ? [h("code", {}, model)] : []),
      ...(status === "skipped" ? [h("span.sp-why", {}, full ? blocked : back)] : []),
      ...(status === "first" && record?.outcome === "picked" ? [h("span.sp-tag", {}, L("先派", "First"))] : []));
  }
  // One row per kind of seat: its tiers as pills, then the picked seat's candidates in full or, for
  // the others, each blocked candidate once with when it is back.
  function groupRow(group, record) {
    const share = Logic.percent(group.probability);
    const meter = [];
    if (share) {
      const fill = h("span.sp-bar-fill");
      fill.style.width = share;
      meter.push(h("span.sp-bar", { "aria-hidden": "true" }, fill), h("span.sp-pct", {}, share));
    }
    // Tiers and image specialties get a pill; a bare id (t3-…) says nothing to a reader.
    const tiers = group.seats.every(seat => Logic.tier(seat, L))
      ? group.seats.map(seat => h("li.sp-tier", {
        "data-seat": seat.id,
        ...(seat.picked ? { "data-picked": "1" } : {}),
        ...(seat.candidates.length && seat.candidates.every(candidate => candidate.status === "skipped") ? { "data-blocked": "1" } : {}),
        title: [seat.id, ...seat.candidates.map(candidate => [Logic.who(candidate, cli), Logic.modelText(candidate)].filter(Boolean).join(" · "))].join("\n"),
      }, Logic.tier(seat, L)))
      : [];
    // The picked seat's candidates in full; with nothing picked, a kind that had no way through
    // shows why in full; otherwise each blocked candidate once, short.
    const why = group.considered && group.stuck && record?.outcome === "unavailable";
    const chips = group.picked ? Logic.routeOrder(group.picked.candidates).map(candidate => candidateChip(candidate, record, true))
      : group.blocked.map(candidate => candidateChip(candidate, record, why));
    return h("li.sp-seat", {
      "data-seat": group.key,
      ...(group.picked ? { "data-picked": "1" } : {}),
      ...(group.considered ? {} : { "data-aside": "1" }),
      ...(group.stuck ? { "data-blocked": "1" } : {}),
      ...(group.picked || why ? { "data-open": "1" } : {}),
    },
    h("div.sp-seat-head", {},
      h("span.sp-lamp", { "aria-hidden": "true" }),
      h("b", { title: group.seats.map(seat => seat.id).join(", ") }, group.name)),
    h("ol.sp-tiers", {}, ...tiers),
    h("ol.sp-cands", {}, ...chips),
    h("span.sp-meter", {}, ...meter));
  }

  // The wires, drawn once the boxes are laid out: each boss to the hub, the hub to each seat.
  // The shown pick's way is solid; a pick still scoring flows on its boss's wire.
  function drawWires() {
    const stage = ui.stage;
    if (!stage?.isConnected || !stage.getBoundingClientRect || !document.createElementNS) return;
    const box = stage.getBoundingClientRect();
    const hub = stage.querySelector(".sp-hub")?.getBoundingClientRect();
    if (!hub || !box.width) return;
    const record = shown();
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "sp-wires");
    svg.setAttribute("aria-hidden", "true");
    const mid = rect => rect.top - box.top + rect.height / 2;
    const wire = (from, to, kind, key) => {
      const path = document.createElementNS(SVG, "path");
      const bend = Math.max(16, (to.x - from.x) / 2);
      path.setAttribute("d", `M${from.x} ${from.y} C${from.x + bend} ${from.y} ${to.x - bend} ${to.y} ${to.x} ${to.y}`);
      path.setAttribute("class", kind);
      path.setAttribute("data-wire", key);
      svg.append(path);
    };
    const hubY = mid(hub);
    for (const boss of stage.querySelectorAll(".sp-boss")) {
      const rect = boss.getBoundingClientRect();
      const mine = record?.host === boss.dataset.host;
      wire({ x: rect.right - box.left, y: mid(rect) }, { x: hub.left - box.left, y: hubY },
        mine ? (Logic.live(record, now()) ? "lit live" : "lit") : "rest", `boss:${boss.dataset.host}`);
    }
    for (const row of stage.querySelectorAll(".sp-seat")) {
      const rect = row.querySelector(".sp-seat-head").getBoundingClientRect();
      wire({ x: hub.right - box.left, y: hubY }, { x: rect.left - box.left, y: mid(rect) },
        row.dataset.picked ? "lit" : row.dataset.aside ? "rest aside" : "rest", `seat:${row.dataset.seat}`);
    }
    stage.querySelector(".sp-wires")?.remove();
    stage.prepend(svg);
    ui.wired = true;
  }
  const scheduleWires = () => window.requestAnimationFrame?.(() => { drawWires(); void runQueued(); });

  // ---- flights ------------------------------------------------------------------------
  function fly(key, token) {
    return new Promise(resolve => {
      const path = ui.stage?.querySelector(`.sp-wires path[data-wire="${CSS.escape(key)}"]`);
      if (!path?.getTotalLength || !canFly() || token !== anim.token) { resolve(); return; }
      const total = path.getTotalLength();
      const dot = document.createElementNS(SVG, "circle");
      dot.setAttribute("r", "4.5");
      dot.setAttribute("class", "sp-pkt");
      const from = path.getPointAtLength(0);
      dot.setAttribute("cx", String(from.x));
      dot.setAttribute("cy", String(from.y));
      ui.sky.append(dot);
      const start = performance.now();
      const step = time => {
        const k = Math.min(1, Math.max(0, (time - start) / FLIGHT_MS));
        const eased = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
        const point = path.getPointAtLength(total * eased);
        dot.setAttribute("cx", String(point.x));
        dot.setAttribute("cy", String(point.y));
        if (k < 1 && token === anim.token) window.requestAnimationFrame(step);
        else { dot.remove(); resolve(); }
      };
      window.requestAnimationFrame(step);
    });
  }
  // A class that plays its animation once each time it is set again.
  function replay(node, cls) {
    if (!node) return;
    node.classList.remove(cls);
    void node.offsetWidth;
    node.classList.add(cls);
  }

  async function runQueued() {
    const queued = anim.phase;
    if (!queued || !ui.wired) return;
    anim.phase = null;
    const record = byId(queued.id);
    if (!record || record.id !== state.id) return;
    const { token } = queued;
    const stage = ui.stage;
    const landing = record.outcome === "picked" && queued.phase !== "start";
    if (landing) stage.classList.add("landing");
    if (queued.phase !== "finish") {
      await fly(`boss:${record.host}`, token);
      if (token !== anim.token) return;
      replay(stage.querySelector(".sp-hub"), "tick");
    }
    if (queued.phase === "start") return;
    if (landing) {
      const seat = stage.querySelector(".sp-seat[data-picked]");
      await fly(`seat:${seat?.dataset.seat}`, token);
      if (token !== anim.token) return;
      stage.classList.remove("landing");
      replay(seat, "arrive");
      for (const chip of seat?.querySelectorAll('.sp-cand[data-status="skipped"]') || []) replay(chip, "hit");
    } else {
      replay(stage.querySelector(".sp-hub"), "hit");
    }
  }

  function renderStage(record) {
    const view = Logic.board(records(), record, { replay: state.chosen, now: now() });
    ui.wired = false;
    ui.sky = document.createElementNS ? document.createElementNS(SVG, "svg") : h("span");
    ui.sky.setAttribute("class", "sp-sky");
    ui.sky.setAttribute("aria-hidden", "true");
    ui.stage = h("div.sp-stage", {},
      h("div.sp-bosses", {}, ...view.bosses.map(host => bossNode(host, view.mode))),
      hubNode(view, record),
      h("ol.sp-seats", {}, ...(view.seats.length ? Logic.groups(view.seats, L).map(group => groupRow(group, record))
        : [h("li.sp-none", {}, record?.outcome === "failed" ? L("决策模型没有给出结果", "No answer from the decision model") : L("还没有工位", "No seats yet"))])),
      ui.sky);
    const counts = state.data?.counts || { picks: 0, rerouted: 0, failed: 0 };
    const stat = (label, value) => h("span.sp-stat", {}, h("b", {}, String(value)), h("span", {}, label));
    const caption = !record ? ""
      : Logic.live(record, now()) ? Logic.runningCaption(record, L, cli)
        : Logic.ended(record, now()) ? L("这次选位没有写下结果。", "This pick ended without a result.")
          : Logic.caption(record, L, cli);
    ui.card.replaceChildren(
      h("div.sp-foot", {},
        h("p.sp-cap", {}, ...(record?.task ? [h("b", { title: record.task }, record.task)] : []), h("span", {}, caption)),
        h("div.sp-stats", {}, stat(L("选位次数", "Picks"), counts.picks), stat(L("改道次数", "Rerouted"), counts.rerouted), stat(L("失败次数", "Failed"), counts.failed))),
      ui.stage);
    scheduleWires();
  }

  // ---- the latest picks under the stage ------------------------------------------------
  function renderRecent() {
    const latest = records().slice(0, RECENT);
    const sig = latest.map(record => `${record.id}|${tone(record)}|${record.picked || ""}`).join(",");
    if (ui.recentSig !== sig) {
      ui.recentSig = sig;
      ui.recent.replaceChildren(...latest.map(record => h("button.sp-item", { type: "button", "data-id": record.id, title: record.task || "" },
        h("span.sp-mark", { "data-tone": tone(record), title: OUTCOME()[tone(record)] }),
        h("span.sp-time", {}, Logic.stamp(record.at)),
        h("span.sp-task", {}, record.task || "—"),
        h("span.sp-picked", record.picked ? { title: record.picked } : { "data-empty": "1" }, record.picked ? Logic.pickedLabel(record, L) : (OUTCOME()[tone(record)] || "—")),
        ...(["rerouted", "failed", "ended"].includes(tone(record)) ? [h("span.sp-flag", { "data-tone": tone(record) }, OUTCOME()[tone(record)])] : []))));
    }
    for (const item of ui.recent.querySelectorAll(".sp-item")) item.setAttribute("aria-current", String(item.dataset.id === state.id));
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
    renderRecent();
    const record = shown();
    // Blocks lift and running picks go stale by time alone, so the minute is part of what is drawn.
    const sig = JSON.stringify([record?.id, record && tone(record), state.chosen, state.data?.counts,
      records().slice(0, 12).map(each => `${each.id}|${each.outcome}`), Math.floor(now() / 60e3)]);
    if (ui.stageSig !== sig || anim.phase) {
      ui.stageSig = sig;
      renderStage(record);
    }
  }

  // ---- layout -------------------------------------------------------------------------
  function build(root) {
    ui.root = root;
    ui.note = h("p.sp-note", { hidden: true });
    ui.card = h("div.sp-card");
    ui.recent = h("div.sp-recent", { role: "list" });
    ui.recentSig = null;
    ui.stageSig = null;
    ui.content = h("div.sp-content", { hidden: true }, ui.card, ui.recent, ui.note);
    ui.empty = h("div.s-empty", { hidden: true });
    root.replaceChildren(ui.empty, ui.content);
    ui.recent.addEventListener("click", event => {
      const item = event.target?.closest?.(".sp-item");
      const record = item && byId(item.dataset.id);
      if (!record) return;
      state.id = record.id;
      state.chosen = record.id !== records()[0]?.id;
      queue(record, Logic.live(record, now()) ? "start" : "full");
      render();
    });
    ui.resize?.disconnect();
    ui.resize = window.ResizeObserver ? new ResizeObserver(() => window.requestAnimationFrame?.(drawWires)) : null;
    ui.resize?.observe(ui.card);
  }

  return { build, load, render };
})();

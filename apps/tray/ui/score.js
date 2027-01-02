"use strict";
// Scoring page: a read-only view of the service's scores/ files through /app/scores. Moving the
// threshold only filters what is drawn here; nothing is scored again and nothing is written back.
{
  const { h, L } = AN;
  const Logic = window.ScoreLogic, Chart = window.ScoreChart, Picks = window.SeatPicks;
  const PAGE_KEY = "agentnave.score.page"; // the 打分 | 选位 switch remembers the last one viewed
  const PLACEHOLDERS = 120;
  const LIST_EVERY = 5; // the task list refreshes on every fifth poll, the open task on each
  const VERDICT_TEXT = () => ({ keep: L("留下", "Kept"), drop: L("淘汰", "Dropped"), review: L("待复核", "Review") });
  const STATUS_TEXT = () => ({ running: L("进行中", "Running"), finished: L("已完成", "Finished"), cancelled: L("已取消", "Cancelled"), interrupted: L("已中断", "Interrupted"), error: L("出错", "Failed") });
  const pad = value => String(value).padStart(2, "0");

  const state = {
    tasks: null, listFailed: false, id: null, picked: false,
    detail: null, filter: "all", view: "grid", topN: null, mainPick: null,
    threshold: null, thresholdSet: false, selected: null, tick: 0, page: "score",
  };
  let preferred = "score";
  try { if (localStorage.getItem(PAGE_KEY) === "picks") preferred = "picks"; } catch { /* use the default */ }
  if (location.hash === "#score") preferred = "score";
  const activePage = () => !AN.extensions() ? null : AN.extensions().score === true ? preferred : "picks";
  state.page = activePage();
  const ui = {};
  let seq = 0, grid = { sig: "", rendered: 0, nodes: [], tail: [] };
  let derived = { id: null, count: -1, hasMeta: false, checks: [] };

  // ---- reading ------------------------------------------------------------------------
  const rows = () => state.detail?.rows || [];
  const checksMeta = () => (state.detail?.id === state.id ? state.detail.checks : null) || null;
  const task = () => (state.detail?.id === state.id ? state.detail.task : null) || state.tasks?.find(item => item.score_id === state.id) || null;
  function checks() {
    const all = rows();
    const meta = checksMeta();
    const id = state.detail?.id || null;
    const hasMeta = Boolean(meta);
    if (derived.id !== id || derived.count !== all.length || derived.hasMeta !== hasMeta) {
      derived = { id, count: all.length, hasMeta, checks: Logic.checkList(all, meta) };
    }
    return derived.checks;
  }
  const mainKey = () => Logic.mainKey(task(), checks(), state.mainPick);
  const values = key => rows().map(row => Logic.scoreOf(row, key, task())).filter(value => value != null);
  function range(key) {
    const list = values(key);
    if (!list.length) return null;
    const levels = Logic.theoreticalLevels(rows(), key, checksMeta());
    if (levels) {
      return { mode: "levels", min: 0, max: levels.count - 1, step: 0.01, list, levels };
    }
    const min = Math.min(...list), max = Math.max(...list);
    return { mode: "continuous", min, max, step: Logic.sliderStep(min, max), list, levels: null };
  }
  function threshold(bounds, key) {
    if (!bounds) return 0;
    if (state.thresholdSet) return Logic.clamp(state.threshold, bounds.min, bounds.max);
    const ruleMin = checksMeta()?.[key]?.rule?.min_score;
    return typeof ruleMin === "number" && Number.isFinite(ruleMin)
      ? Logic.clamp(ruleMin, bounds.min, bounds.max)
      : bounds.min;
  }

  async function loadList() {
    const mine = seq;
    try {
      const data = await AN.load("/app/scores");
      if (mine !== seq) return;
      state.tasks = data.tasks || [];
      state.listFailed = false;
      const known = state.tasks.some(item => item.score_id === state.id);
      if (!known || !state.picked) {
        const next = (state.tasks.find(item => item.status === "running") || state.tasks[0])?.score_id || null;
        if (next !== state.id) pick(next, false);
      }
    } catch {
      if (mine === seq) state.listFailed = true;
    }
  }

  async function loadDetail() {
    const id = state.id, mine = ++seq;
    if (!id || state.page !== "score") return;
    for (;;) {
      const fresh = state.detail?.id !== id;
      const from = fresh ? 0 : state.detail.next;
      let data;
      try {
        data = await AN.load(`/app/scores/${id}?from=${from}`);
      } catch (error) {
        if (mine === seq && error?.status === 404) state.tasks = (state.tasks || []).filter(item => item.score_id !== id);
        return;
      }
      if (mine !== seq) return;
      const base = fresh ? { id, rows: [], skipped: 0, checks: null } : state.detail;
      state.detail = {
        id, task: data.task, rows: Logic.mergeRows(base.rows, data.rows || []), next: data.next,
        skipped: base.skipped + (data.skipped || 0), truncated: data.truncated === true, more: data.more === true,
        checks: fresh ? (data.checks || null) : base.checks,
      };
      render();
      // A read that did not move on would repeat itself at once.
      if (!data.more || data.next <= from) return;
    }
  }

  const detailPending = () => state.id && (state.detail?.id !== state.id || state.detail.more || state.detail.task?.status === "running");
  async function tick() {
    if (!state.page) return;
    if (state.page === "picks") {
      // The seat-pick stage is live: read every poll (the tray answers an unchanged folder from memory).
      await Picks.load();
      render();
      return;
    }
    state.tick++;
    if (state.tasks === null || state.tick % LIST_EVERY === 1) await loadList();
    if (state.page === "score" && detailPending()) await loadDetail();
    render();
  }

  function pick(id, byUser) {
    stopVideo();
    state.id = id;
    state.picked = byUser || state.picked;
    state.detail = null; state.filter = "all"; state.view = "grid"; state.topN = null;
    state.mainPick = null; state.thresholdSet = false; state.selected = null;
    derived = { id: null, count: -1, hasMeta: false, checks: [] };
    seq++;
  }

  // ---- small pieces -------------------------------------------------------------------
  const svg = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, String(value));
    node.append(...kids);
    return node;
  };
  const icon = (...kids) => svg("svg", { class: "s-icon", viewBox: "0 0 20 20", "aria-hidden": "true" }, ...kids);
  const ICONS = {
    image: () => icon(svg("rect", { x: 2.5, y: 3.5, width: 15, height: 13, rx: 2.5 }), svg("circle", { cx: 7, cy: 8, r: 1.5 }), svg("path", { d: "m3.5 15 4.2-4.2 3 3 2-2 3.8 3.8" })),
    audio: () => icon(svg("path", { d: "M8 14.5V5l8-1.5V13" }), svg("circle", { cx: 6, cy: 14.5, r: 2 }), svg("circle", { cx: 14, cy: 13, r: 2 })),
    video: () => icon(svg("rect", { x: 2.5, y: 4.5, width: 11, height: 11, rx: 2.5 }), svg("path", { d: "m13.5 8.5 4-2.5v8l-4-2.5" })),
    pdf: () => icon(svg("path", { d: "M5 2.5h6.5l3.5 3.5v11.5H5z" }), svg("path", { d: "M11.5 2.5V6H15M7.5 10h5M7.5 13h5" })),
  };
  const fileIcon = kind => ICONS[kind]();
  const label = row => (Logic.isFile(row) ? Logic.baseName(row.object.path) : row.object.text);
  const stamp = iso => {
    const time = AN.at(iso);
    if (!time) return "";
    const date = new Date(time);
    return `${date.getMonth() + 1}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  };
  const duration = ms => (ms < 60000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.floor(ms / 60000)}m ${pad(Math.floor((ms % 60000) / 1000))}s`);
  const fraction = value => `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`;
  const fixed = value => String(Number(value.toFixed(2)));
  const setChecked = (container, value) => {
    for (const button of container.querySelectorAll("button")) button.setAttribute("aria-checked", String(button.dataset.value === String(value)));
  };
  function segment(label, options, onPick) {
    const root = h("div.s-seg", { role: "radiogroup", "aria-label": label });
    for (const [value, text] of options) root.append(h("button", { type: "button", role: "radio", "data-value": String(value), "aria-checked": "false" }, text));
    root.addEventListener("click", event => {
      const button = event.target?.closest?.("button[data-value]");
      if (button) onPick(button.dataset.value);
    });
    return root;
  }
  const bar = (ratio, tone, markRatio) => {
    const fill = h("span.s-fill", tone ? { "data-tone": tone } : {});
    fill.style.width = fraction(ratio);
    const track = h("span.s-track", {}, fill);
    if (typeof markRatio === "number" && Number.isFinite(markRatio)) {
      const mark = h("span.s-mark", { "aria-hidden": "true" });
      mark.style.left = fraction(markRatio);
      track.append(mark);
    }
    return track;
  };
  const REVIEW_CODES = new Set([
    "low_confidence", "missing_confidence", "provider_error",
    "missing_answer", "answer_type_mismatch", "missing_choice_probability",
  ]);
  const whyKind = item => (!item || item.check == null || REVIEW_CODES.has(item.code) ? "review" : "drop");
  function failKindOf(row, key) {
    if (Array.isArray(row?.why)) {
      const hits = row.why.filter(item => item?.check === key);
      if (!hits.length) return "";
      return hits.some(item => whyKind(item) === "review") ? "review" : "drop";
    }
    const hits = (row?.reasons || []).filter(reason => reason.startsWith(`${key}:`));
    if (!hits.length) return "";
    return hits.some(reason => reason.includes("confidence") || reason.includes("missing") || reason.includes("mismatch") || reason.includes("refused")) ? "review" : "drop";
  }
  function maxLevelOf(entry, meta) {
    if (Array.isArray(meta?.levels) && meta.levels.length >= 2) return meta.levels.length - 1;
    const keys = Object.keys(entry?.probabilities || {}).filter(k => /^\d+$/.test(k)).map(Number);
    if (keys.length < 2) return null;
    const max = Math.max(...keys);
    if (typeof entry?.score === "number" && (entry.score < 0 || entry.score > max)) return null;
    return max;
  }

  // ---- the open object ----------------------------------------------------------------
  function checkNode(key, entry, row, metaMap) {
    const meta = metaMap?.[key] || null;
    const failKind = failKindOf(row, key);
    const root = h("div.s-check", { "data-type": entry?.type || "", ...(failKind ? { "data-fail": failKind } : {}) });
    const conf = Logic.confidence(entry?.confidence);
    const titleText = Logic.checkLabel(key, metaMap);
    const head = h("div.s-check-head", {}, h("span.s-check-key", meta?.instructions ? { title: meta.instructions } : {}, titleText));
    root.append(head);
    if (entry?.error) {
      head.append(h("span.s-check-val.bad", {}, entry.error.code || "error"));
      root.append(h("div.s-check-error", {}, entry.error.message || ""));
      return root;
    }
    const barTone = failKind === "review" ? "review" : failKind === "drop" ? "error" : null;
    if (entry?.type === "yes_no") {
      const minP = meta?.rule?.min_probability;
      head.append(h("span.s-check-val", {}, `${L("是", "Yes")} ${Logic.percent(entry.probability)}`));
      if (typeof minP === "number") head.append(h("span.s-req", {}, L(`需 ≥ ${Logic.percent(minP)}`, `≥ ${Logic.percent(minP)}`)));
      root.append(h("div.s-line", {}, bar(entry.probability || 0, barTone, typeof minP === "number" ? minP : null)));
    } else if (entry?.type === "choice") {
      const optName = opt => meta?.options?.[opt] || opt;
      const probs = entry.probabilities || {};
      const chosenProb = entry.choice != null ? probs[entry.choice] : null;
      const label = entry.choice != null ? optName(entry.choice) : "—";
      const probability = typeof chosenProb === "number" ? Logic.percent(chosenProb) : "";
      if (label !== entry.choice && label.length > 20) {
        if (probability) head.append(h("span.s-check-val", {}, probability));
        root.append(h("div.s-choice-desc", {}, label));
      } else {
        head.append(h("span.s-check-val", {}, probability ? `${label} · ${probability}` : label));
      }
      const minP = meta?.rule?.min_probability;
      if (typeof minP === "number") head.append(h("span.s-req", {}, L(`需 ≥ ${Logic.percent(minP)}`, `≥ ${Logic.percent(minP)}`)));
      const order = [...Object.keys(meta?.options || {}).filter(k => Object.hasOwn(probs, k))];
      for (const k of Object.keys(probs)) if (!order.includes(k)) order.push(k);
      if (order.length) {
        const list = h("div.s-more-list", {}, ...order.map(option => {
          const probability = probs[option];
          return h("div.s-opt-row", { ...(option === entry.choice ? { "data-chosen": "1" } : {}) },
            h("div.s-opt-top", {},
              h("span.s-opt-label", {}, optName(option)),
              h("span.s-pct", {}, Logic.percent(probability))),
            bar(probability));
        }));
        root.append(h("details.s-more", {}, h("summary", {}, L(`各选项概率（${order.length}）`, `Option breakdown (${order.length})`)), list));
      }
    } else if (entry?.type === "score") {
      const maxLvl = maxLevelOf(entry, meta);
      const hasScore = typeof entry.score === "number";
      const valText = !hasScore ? "—" : maxLvl != null ? L(`${fixed(entry.score)} / ${maxLvl} 分`, `${fixed(entry.score)} / ${maxLvl}`) : fixed(entry.score);
      head.append(h("span.s-check-val", {}, valText));
      const minS = meta?.rule?.min_score;
      if (typeof minS === "number") head.append(h("span.s-req", {}, L(`需 ≥ ${fixed(minS)}`, `≥ ${fixed(minS)}`)));
      if (hasScore && Array.isArray(meta?.levels) && meta.levels.length >= 2) {
        const nearest = Logic.clamp(Math.round(entry.score), 0, meta.levels.length - 1);
        const nearDesc = meta.levels[nearest];
        if (nearDesc) root.append(h("div.s-check-sub", {}, L(`接近档位：${nearest} · ${nearDesc}`, `Nearest level: ${nearest} · ${nearDesc}`)));
      }
      if (hasScore && maxLvl != null && maxLvl > 0) {
        root.append(h("div.s-line", {}, bar(entry.score / maxLvl, barTone, typeof minS === "number" ? minS / maxLvl : null)));
      }
      const levels = Object.entries(entry.probabilities || {}).sort((a, b) => Number(a[0]) - Number(b[0]));
      if (levels.length) {
        const list = h("div.s-more-list", {}, ...levels.map(([level, probability]) => {
          const idx = Number(level);
          const desc = Array.isArray(meta?.levels) && Number.isInteger(idx) ? meta.levels[idx] : null;
          const lvlLabel = desc ? `${level} · ${desc}` : L(`${level} 分`, level);
          return h("div.s-opt-row", {},
            h("div.s-opt-top", {},
              h("span.s-opt-label", {}, lvlLabel),
              h("span.s-pct", {}, Logic.percent(probability))),
            bar(probability));
        }));
        root.append(h("details.s-more", {}, h("summary", {}, L(`各档概率（${levels.length}）`, `Level breakdown (${levels.length})`)), list));
      }
    }
    const showConf = conf && (
      meta?.rule?.min_confidence != null
      || (Array.isArray(row?.why) && row.why.some(w => w?.check === key && (w?.code === "low_confidence" || w?.code === "missing_confidence")))
      || (!Array.isArray(row?.why) && (row?.reasons || []).some(r => r.startsWith(`${key}:`) && r.includes("confidence")))
    );
    if (showConf) {
      const minC = meta?.rule?.min_confidence;
      const confText = typeof minC === "number"
        ? L(`把握度 ${conf}（需 ≥ ${Logic.confidence(minC)}）`, `Confidence ${conf} (≥ ${Logic.confidence(minC)})`)
        : `${L("把握度", "Confidence")} ${conf}`;
      root.append(h("div.s-conf-row", {}, h("span.s-conf.focus", { title: L("把握度", "Confidence") }, confText)));
    }
    return root;
  }
  function objectNode(row) {
    if (Logic.isFile(row)) return h("div.s-obj.image", {}, fileIcon(row.object.kind), h("span", {}, row.object.path));
    return h("div.s-obj", {}, row.object.text);
  }
  // The open video stops loading as soon as another object or task takes its place.
  function stopVideo() {
    const video = ui.video;
    ui.video = null;
    if (!video) return;
    video.pause?.();
    video.removeAttribute("src");
    video.load?.();
  }
  function videoNode(row) {
    const url = Logic.mediaUrl(state.detail.id, row.id);
    const video = h("video.s-video", { controls: "", preload: "metadata", src: url });
    ui.video = video;
    video.addEventListener("error", async () => {
      if (ui.video !== video) return;
      let status = 0;
      try { status = (await fetch(url, { method: "HEAD", cache: "no-store" })).status; } catch { /* unreachable */ }
      if (ui.video !== video) return;
      stopVideo();
      video.parentNode?.insertBefore(h("div.s-media-note", {}, status === 409 ? L("文件已变动", "File has changed") : L("无法播放", "Cannot play")), video);
      video.remove();
    });
    return video;
  }
  function renderDetail() {
    const all = rows();
    const row = state.selected != null ? all[state.selected] : all[all.length - 1];
    if (!row) { stopVideo(); ui.detailRow = null; ui.detail.replaceChildren(); ui.detail.hidden = true; return; }
    ui.detail.hidden = false;
    if (ui.detailRow === row) return;
    ui.detailRow = row;
    stopVideo();
    const metaMap = checksMeta();
    const reasons = Logic.formatWhy(row, metaMap, L);
    const reasonItems = reasons.map((text, idx) => {
      const kind = Array.isArray(row.why) && row.why[idx] ? whyKind(row.why[idx]) : row.verdict;
      return h("li", { "data-kind": kind }, text);
    });
    const entries = Object.entries(row.answers || {});
    ui.detail.replaceChildren(
      h("div.s-detail-head", {},
        h("span.s-verdict", { "data-v": row.verdict }, VERDICT_TEXT()[row.verdict]),
        h("span.s-id", {}, row.id)),
      objectNode(row),
      ...(reasonItems.length ? [h("ul.s-reasons", { "data-v": row.verdict }, ...reasonItems)] : []),
      ...(row.object.kind === "video" ? [videoNode(row)] : []),
      h("div.s-checks", {}, ...entries.map(([name, entry]) => checkNode(name, entry, row, metaMap))),
    );
  }

  // ---- grid and ranking ---------------------------------------------------------------
  function cellNode(row, index, key, metaMap) {
    const file = Logic.isFile(row);
    const value = Logic.scoreOf(row, key, task());
    const reasons = Logic.formatWhy(row, metaMap, L);
    const reason = row.verdict === "drop" || row.verdict === "review" ? (reasons[0] || "") : "";
    const name = label(row);
    const verdictLabel = VERDICT_TEXT()[row.verdict] || row.verdict;
    const top = h("span.s-cell-top", {},
      h("span.s-cell-badge", { "data-v": row.verdict }, h("span.s-cell-dot", { "aria-hidden": "true" }), verdictLabel),
      value != null ? h("span.s-pill", {}, fixed(value)) : null);
    return h("button.s-cell", { type: "button", "data-v": row.verdict, "data-i": index, title: [name, ...reasons].join("\n") },
      top,
      h(`span.s-cell-body${file ? ".image" : ""}`, {}, ...(file ? [fileIcon(row.object.kind), h("span.s-cell-name", {}, name)] : [name])),
      reason ? h("span.s-cell-reason", { "data-v": row.verdict }, reason) : null);
  }
  function placeholderNodes(info) {
    const state_ = info.active ? "pending" : "unfinished";
    const nodes = Array.from({ length: Math.min(info.count, PLACEHOLDERS) }, () => h("span.s-cell", { "data-v": state_, "aria-hidden": "true" }));
    if (info.count > PLACEHOLDERS) nodes.push(h("span.s-cell.more", { "data-v": state_ }, `+${info.count - PLACEHOLDERS}`));
    return nodes;
  }
  function renderGrid(key, bounds) {
    const all = rows(), id = state.detail?.id || "", metaMap = checksMeta();
    const sig = `${id}|${state.filter}|${key}|${metaMap ? 1 : 0}`;
    if (sig !== grid.sig) {
      ui.grid.replaceChildren();
      grid = { sig, rendered: 0, nodes: [], tail: [] };
    }
    for (const node of grid.tail) node.remove();
    for (let index = grid.rendered; index < all.length; index++) {
      if (state.filter !== "all" && all[index].verdict !== state.filter) continue;
      const node = cellNode(all[index], index, key, metaMap);
      ui.grid.append(node);
      grid.nodes.push({ node, index });
    }
    grid.rendered = all.length;
    const info = Logic.pending(task(), all.length, state.detail?.skipped || 0);
    grid.tail = state.filter === "all" ? placeholderNodes(info) : [];
    ui.grid.append(...grid.tail);
    const cut = threshold(bounds, key);
    for (const { node, index } of grid.nodes) {
      const value = Logic.scoreOf(all[index], key, task());
      node.classList.toggle("dim", Boolean(bounds) && cut > bounds.min + 1e-9 && !Logic.passes(value, cut));
      node.classList.toggle("selected", state.selected === index);
    }
  }
  function renderTop(key, bounds) {
    const limit = state.topN || task()?.top_n || 10;
    const items = key ? Logic.topRows(rows(), key, task(), threshold(bounds, key), limit) : [];
    ui.top.replaceChildren(...(items.length ? items.map((item, place) => {
      const node = h("button.s-rank", { type: "button", "data-i": item.index },
        h("span.s-place", {}, String(place + 1)),
        h("span.s-rank-text", {}, label(item.row)),
        h("span.s-pill", {}, fixed(item.value)));
      node.classList.toggle("selected", state.selected === item.index);
      return node;
    }) : [h("div.s-empty-mini", {}, "—")]));
  }

  // ---- score distribution -------------------------------------------------------------
  function renderDistribution(key, bounds) {
    const scores = checks().filter(check => check.type === "score");
    ui.dist.hidden = !scores.length;
    if (!scores.length) return;
    const metaMap = checksMeta();
    const names = scores.map(check => `${check.key}:${Logic.checkLabel(check.key, metaMap)}`).join("\n");
    if (ui.mainNames !== names) {
      ui.mainNames = names;
      ui.mainSelect.replaceChildren(...scores.map(check => h("option", { value: check.key }, Logic.checkLabel(check.key, metaMap))));
    }
    ui.mainSelect.value = key || "";
    ui.mainSelect.hidden = scores.length < 2;
    ui.mainLabel.textContent = key ? Logic.checkLabel(key, metaMap) : "";
    ui.mainLabel.hidden = scores.length > 1;
    ui.chart.replaceChildren();
    ui.slider.disabled = !bounds || bounds.min === bounds.max;
    if (!bounds) { ui.readout.textContent = L("暂无分数", "No scores yet"); return; }
    const cut = threshold(bounds, key);
    ui.slider.setAttribute("min", String(bounds.min));
    ui.slider.setAttribute("max", String(bounds.max));
    ui.slider.setAttribute("step", String(bounds.step));
    ui.slider.value = String(cut);
    const hist = bounds.levels ? Logic.levelHistogram(bounds.list, bounds.levels) : Logic.histogram(bounds.list);
    ui.chart.append(Chart.histogram(hist, cut));
    const above = bounds.list.filter(value => Logic.passes(value, cut)).length;
    ui.readout.textContent = L(`达标 ${above}/${bounds.list.length} 条（≥ ${cut.toFixed(2)} 分）`, `${above}/${bounds.list.length} passed (≥ ${cut.toFixed(2)})`);
  }

  // ---- head and toolbar ---------------------------------------------------------------
  const taskOptionText = item => {
    const running = item.status === "running" ? ` · ${STATUS_TEXT().running}` : "";
    return item.title
      ? `${item.title} · ${stamp(item.created_at)} · ${item.completed}/${item.total}${running}`
      : `${stamp(item.created_at)} · ${AN.modelName(item.source.model)} · ${item.completed}/${item.total}${running}`;
  };
  function renderHead() {
    const tasks = state.tasks || [];
    const sig = tasks.map(item => `${item.score_id}|${item.title || ""}|${item.completed}/${item.total}|${item.status}`).join(",") + `#${state.id}`;
    if (ui.headSig !== sig) {
      ui.headSig = sig;
      ui.select.replaceChildren(...tasks.map(item => h("option", { value: item.score_id }, taskOptionText(item))));
      ui.select.value = state.id || "";
    }
    const current = task();
    ui.headRest.hidden = !current;
    if (!current) return;
    ui.title.textContent = current.title || `${stamp(current.created_at)} · ${AN.modelName(current.source.model)}`;
    ui.title.title = ui.title.textContent;
    ui.source.textContent = `${current.source.provider} · ${AN.modelName(current.source.model)}`;
    ui.status.textContent = STATUS_TEXT()[current.status] || current.status;
    ui.status.dataset.status = current.status;
    ui.progress.replaceChildren(bar(current.total ? current.completed / current.total : 0, current.status), h("span.s-count", {}, `${current.completed}/${current.total}`));
    ui.elapsed.textContent = current.elapsed_ms != null ? duration(current.elapsed_ms) : "";
    ui.error.textContent = current.error || "";
    ui.error.hidden = !current.error;
  }
  function renderToolbar() {
    const current = task();
    const counts = current?.counts || { keep: 0, drop: 0, review: 0 };
    const texts = VERDICT_TEXT();
    const labels = { all: `${L("全部", "All")} ${current?.total ?? 0}`, keep: `${texts.keep} ${counts.keep}`, drop: `${texts.drop} ${counts.drop}`, review: `${texts.review} ${counts.review}` };
    for (const button of ui.filter.querySelectorAll("button")) button.textContent = labels[button.dataset.value];
    setChecked(ui.filter, state.filter);
    setChecked(ui.view, state.view);
    ui.topSeg.hidden = state.view !== "top";
    ui.filter.hidden = state.view !== "grid";
    const sizes = Logic.topChoices(current);
    if (ui.topSig !== sizes.join(",")) {
      ui.topSig = sizes.join(",");
      ui.topSeg.replaceChildren(...sizes.map(size => h("button", { type: "button", role: "radio", "data-value": String(size), "aria-checked": "false" }, L(`前 ${size}`, `Top ${size}`))));
    }
    setChecked(ui.topSeg, state.topN || current?.top_n || 10);
    const notes = [];
    if (state.detail?.skipped) notes.push(AN.plural ? AN.plural(state.detail.skipped, "已跳过 {count} 行损坏数据", "{count} corrupted line skipped", "{count} corrupted lines skipped") : L(`已跳过 ${state.detail.skipped} 行损坏数据`, state.detail.skipped === 1 ? "1 corrupted line skipped" : `${state.detail.skipped} corrupted lines skipped`));
    if (state.detail?.truncated) notes.push(L("结果过大，只显示前面一部分", "Result is large; showing only the beginning"));
    ui.note.textContent = notes.join(" · ");
  }

  function syncPage() {
    const page = activePage();
    const changed = state.page !== page;
    if (changed) {
      seq++; // Invalidate list and paged detail reads before leaving scoring.
      state.page = page;
      state.tick = 0;
    }
    render();
    if (changed && !AN.isHidden()) tick();
  }

  function showPage(page) {
    if (ui.views.hidden || state.page === page) return;
    preferred = page;
    try { localStorage.setItem(PAGE_KEY, page); } catch { /* not remembered */ }
    syncPage();
  }

  function render() {
    const picks = state.page === "picks";
    ui.views.hidden = AN.extensions()?.score !== true;
    if (!state.page) { ui.head.hidden = ui.body.hidden = true; return; }
    setChecked(ui.views, state.page);
    ui.head.hidden = picks;
    ui.body.hidden = picks;
    ui.picks.hidden = !picks;
    // Leaving drops the open video; the detail is drawn afresh on the way back.
    if (picks) { stopVideo(); ui.detailRow = null; Picks.render(); return; }
    const none = state.tasks !== null && !state.tasks.length, failed = state.tasks === null && state.listFailed;
    ui.empty.hidden = !(none || failed);
    ui.empty.textContent = failed ? L("读取失败", "Could not read") : L("还没有打分任务", "No scoring tasks yet");
    const unavailable = none || state.tasks === null;
    ui.content.hidden = unavailable;
    ui.headRoot.hidden = unavailable;
    if (unavailable) { stopVideo(); return; }
    renderHead();
    const key = mainKey(), bounds = key ? range(key) : null;
    renderToolbar();
    ui.grid.hidden = state.view !== "grid";
    ui.top.hidden = state.view !== "top";
    if (state.view === "grid") renderGrid(key, bounds); else renderTop(key, bounds);
    renderDistribution(key, bounds);
    renderDetail();
  }

  // ---- layout and events --------------------------------------------------------------
  function build() {
    const head = document.getElementById("s-head"), body = document.getElementById("s-body");
    ui.head = head; ui.body = body;
    ui.views?.remove(); ui.picks?.remove();
    ui.views = segment(L("打分或选位", "Scoring or seat picks"), [["score", L("打分", "Scoring")], ["picks", L("选位", "Seat picks")]], showPage);
    ui.views.classList.add("s-views");
    ui.picks = h("div.sp", { hidden: true });
    head.parentNode.insertBefore(ui.views, head);
    body.parentNode.appendChild(ui.picks);
    Picks.build(ui.picks);
    ui.title = h("h2.s-title");
    ui.select = h("select.s-task", { "aria-label": L("打分任务", "Scoring task") });
    ui.source = h("span.s-source");
    ui.status = h("span.s-status");
    ui.progress = h("span.s-progress");
    ui.elapsed = h("span.s-elapsed");
    ui.headTop = h("div.s-head-top", {}, ui.title, ui.select);
    ui.headRest = h("div.s-head-rest", {}, ui.source, ui.status, ui.progress, ui.elapsed);
    ui.headRoot = h("div.s-head-root", {}, ui.headTop, ui.headRest);
    ui.error = h("div.s-error", { hidden: true });
    head.replaceChildren(ui.headRoot, ui.error);
    ui.headSig = "";

    ui.filter = segment(L("按结果筛选", "Filter by result"), [["all", ""], ["keep", ""], ["drop", ""], ["review", ""]], value => { state.filter = value; render(); });
    ui.view = segment(L("视图", "View"), [["grid", L("网格", "Grid")], ["top", L("排行", "Top")]], value => { state.view = value; render(); });
    ui.topSeg = segment(L("名次数量", "Ranks shown"), [], value => { state.topN = Number(value); render(); });
    ui.topSig = "";
    ui.note = h("span.s-note");
    ui.grid = h("div.s-grid");
    ui.top = h("div.s-top", { hidden: true });
    const pickRow = event => {
      const node = event.target?.closest?.("[data-i]");
      if (node) { state.selected = Number(node.dataset.i); render(); }
    };
    ui.grid.addEventListener("click", pickRow);
    ui.top.addEventListener("click", pickRow);

    ui.mainSelect = h("select.s-main-select", { "aria-label": L("主分数", "Main score") });
    ui.mainLabel = h("span.s-main-label");
    ui.mainNames = "";
    ui.chart = h("div.s-chart");
    ui.slider = h("input.s-slider", { type: "range", min: "0", max: "1", step: "0.01", value: "0", "aria-label": L("门槛", "Threshold") });
    ui.readout = h("span.s-readout");
    ui.dist = h("section.s-card.s-dist", { hidden: true }, h("div.s-card-head", {}, h("span.s-k", {}, L("分数分布", "Score distribution")), ui.mainLabel, ui.mainSelect), ui.chart, h("div.s-slider-row", {}, ui.slider, ui.readout));
    stopVideo();
    ui.detail = h("section.s-card.s-detail", { hidden: true });
    ui.detailRow = null;
    ui.content = h("div.s-content", { hidden: true },
      h("div.s-toolbar", {}, ui.view, ui.filter, ui.topSeg, ui.note),
      h("div.s-split", {}, h("div.s-main-col", {}, ui.grid, ui.top), h("aside.s-side", {}, ui.dist, ui.detail)));
    ui.empty = h("div.s-empty", { hidden: true });
    body.replaceChildren(ui.empty, ui.content);

    ui.select.addEventListener("change", () => { pick(ui.select.value, true); render(); loadDetail(); });
    ui.mainSelect.addEventListener("change", () => { state.mainPick = ui.mainSelect.value; state.thresholdSet = false; render(); });
    ui.slider.addEventListener("input", () => { state.threshold = Number(ui.slider.value); state.thresholdSet = true; render(); });
  }

  function updateTitle() {
    if (!AN.extensions()) return;
    document.title = AN.extensions().score === true ? L("打分 · AgentNave", "Scoring · AgentNave") : L("选位 · AgentNave", "Seat picks · AgentNave");
  }

  build();
  updateTitle();
  window.addEventListener("agentnave:extensions", () => {
    updateTitle();
    syncPage();
  });
  window.addEventListener("hashchange", () => {
    if (location.hash !== "#score") return;
    preferred = "score";
    syncPage();
  });
  let lastLang = document.documentElement.lang;
  const onLanguage = () => {
    lastLang = document.documentElement.lang;
    updateTitle();
    build();
    grid = { sig: "", rendered: 0, nodes: [], tail: [] };
    render();
  };
  window.addEventListener("agentnave:language", onLanguage);
  window.addEventListener("message", event => {
    if (window.parent !== window && event.source === window.parent && event.data?.type === "agentnave:settings" && event.data.action === "language") {
      if (document.documentElement.lang !== event.data.language) AN.setLanguage(event.data.language);
      if (lastLang !== document.documentElement.lang) onLanguage();
    }
  });
  render();
  AN.poll(tick, 1000);
}

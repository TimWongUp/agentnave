"use strict";
window.ChatUsage = (() => {
  const { num, compact, unpricedAll, costText, pct } = AN.usageFormat;

  let root, costEl, tokensEl, hitEl, refreshBtn;
  let group = "";
  let data = null;
  let lang = "";
  let seq = 0;

  // Per-desk drawer usage state and in-memory cache (avoids polling overhead).
  const DESK_CACHE_MAX = 64;
  const RUNNING_TTL_MS = 10_000;
  const deskCache = new Map();
  let deskNode = null;
  let deskGroup = "";
  let deskKeyCur = "";
  let deskData = null;
  let deskLang = "";
  let deskSeq = 0;
  let deskOnUpdate = null;

  function icon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M16.5 10a6.5 6.5 0 1 1-2-4.7M16.5 3.5v3.3h-3.3");
    svg.append(path);
    return svg;
  }
  function hide() {
    if (root) root.hidden = true;
  }
  function formatAgg(agg) {
    if (!agg || num(agg.calls) <= 0 || num(agg.total_tokens) <= 0) return null;
    const L = AN.L;
    const unpriced = unpricedAll(agg);
    const tokens = compact(agg.total_tokens);
    const hasHit = agg.cache_hit_rate != null && Number.isFinite(Number(agg.cache_hit_rate));
    if (unpriced) {
      const parts = [tokens];
      if (hasHit) parts.push(L(`命中 ${pct(agg.cache_hit_rate)}`, `${pct(agg.cache_hit_rate)} hit`));
      return { unpriced: true, text: parts.join(" · ") };
    }
    const hit = pct(agg.cache_hit_rate);
    return {
      unpriced: false,
      text: `${costText(agg)} · ${tokens} · ${L(`命中 ${hit}`, `${hit} hit`)}`,
    };
  }
  function paint(item) {
    const L = AN.L;
    lang = document.documentElement.lang;
    costEl.textContent = costText(item.total);
    tokensEl.textContent = compact(item.total.total_tokens);
    const hit = pct(item.total.cache_hit_rate);
    hitEl.textContent = L(`命中 ${hit}`, `${hit} hit`);
    const workers = item.workers || {};
    const meaning = L("花费 · token · 缓存命中率", "cost · tokens · cache hit rate");
    if (num(workers.calls) > 0) {
      const boss = item.boss || {};
      root.title = `${meaning}\n${L("主管", "Supervisor")} ${costText(boss)} · ${compact(boss.total_tokens)} · ${L("员工", "Workers")} ${costText(workers)} · ${compact(workers.total_tokens)}`;
    } else {
      root.title = meaning;
    }
    refreshBtn.setAttribute("aria-label", L("刷新", "Refresh"));
    refreshBtn.setAttribute("title", L("刷新", "Refresh"));
    root.hidden = false;
  }
  async function load() {
    const wanted = group;
    if (!wanted) return;
    const mine = ++seq;
    try {
      const next = await AN.load(`/app/usage/workspace?group=${encodeURIComponent(wanted)}`);
      if (mine !== seq || group !== wanted) return;
      data = next;
      if (!next?.has_data) hide();
      else paint(next);
    } catch {
      if (mine !== seq) return;
      if (!data) hide();
    }
  }
  function mount() {
    const h = AN.h;
    const L = AN.L;
    costEl = h("span.boss-usage-cost");
    tokensEl = h("span.boss-usage-tokens");
    hitEl = h("span.boss-usage-hit");
    refreshBtn = h("button.boss-usage-refresh", { type: "button", "aria-label": L("刷新", "Refresh"), title: L("刷新", "Refresh") }, icon());
    root = h("div.boss-usage", { hidden: true }, costEl, h("span.boss-usage-detail", {}, "·", tokensEl, "·", hitEl), refreshBtn);
    root.addEventListener("click", (e) => e.stopPropagation());
    refreshBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      load();
    });
    group = "";
    data = null;
    seq += 1;
    return root;
  }
  function show(next) {
    if (!root) return;
    if (!next) {
      group = "";
      data = null;
      seq += 1;
      hide();
      return;
    }
    if (next === group) {
      if (data?.has_data && document.documentElement.lang !== lang) paint(data);
      return;
    }
    group = next;
    data = null;
    hide();
    load();
  }
  function paintDesk(node, item) {
    if (!node) return;
    const h = AN.h;
    const L = AN.L;
    deskLang = document.documentElement.lang;
    const own = item?.has_data ? formatAgg(item.total) : null;
    const team = item?.has_data && item.is_lead ? formatAgg(item.team) : null;
    if (!own && !team) {
      node.hidden = true;
      node.replaceChildren();
      node.title = "";
      return;
    }
    const items = [];
    if (own) items.push(h("span.dr-usage-item", {}, own.text));
    if (team) {
      items.push(
        h(
          "span.dr-usage-item.dr-usage-team",
          {},
          h("span.dr-usage-tag", {}, L("整组", "Team")),
          " ",
          team.text,
        ),
      );
    }
    const anyPriced = (own && !own.unpriced) || (team && !team.unpriced);
    node.title = anyPriced
      ? team
        ? L("折算花费 · token · 缓存命中率（含整组合计）", "estimated cost · tokens · cache hit rate (includes team total)")
        : L("折算花费 · token · 缓存命中率", "estimated cost · tokens · cache hit rate")
      : L("token · 缓存命中率", "tokens · cache hit rate");
    node.replaceChildren(...items);
    node.hidden = false;
  }
  function hideDesk(node) {
    const target = node || deskNode;
    deskGroup = "";
    deskKeyCur = "";
    deskData = null;
    deskOnUpdate = null;
    deskSeq += 1;
    if (target) {
      target.hidden = true;
      target.replaceChildren();
      target.title = "";
    }
  }
  function rememberDesk(cacheKey, entry) {
    if (deskCache.has(cacheKey)) deskCache.delete(cacheKey);
    deskCache.set(cacheKey, entry);
    if (deskCache.size > DESK_CACHE_MAX) {
      deskCache.delete(deskCache.keys().next().value);
    }
  }
  async function loadDesk(node, g, key, rev, cacheKey) {
    const mine = ++deskSeq;
    try {
      const next = await AN.load(
        `/app/usage/desk?group=${encodeURIComponent(g)}&desk=${encodeURIComponent(key)}`,
      );
      if (mine !== deskSeq || deskGroup !== g || deskKeyCur !== key) return;
      deskData = next;
      rememberDesk(cacheKey, { rev, at: Date.now(), data: next, failed: false });
      paintDesk(node, next);
      deskOnUpdate?.();
    } catch {
      if (mine !== deskSeq || deskGroup !== g || deskKeyCur !== key) return;
      const prev = deskCache.get(cacheKey);
      rememberDesk(cacheKey, {
        rev,
        at: Date.now(),
        data: prev?.data ?? null,
        failed: true,
      });
      if (!deskData) paintDesk(node, null);
    }
  }
  function showDesk(node, g, key, rev = "", running = false, onUpdate = null) {
    deskNode = node;
    if (!node || !g || !key) {
      hideDesk(node);
      return;
    }
    deskOnUpdate = onUpdate;
    const same = g === deskGroup && key === deskKeyCur;
    const cacheKey = `${g}|${key}`;
    const cached = deskCache.get(cacheKey);
    deskGroup = g;
    deskKeyCur = key;
    if (cached) {
      deskData = cached.data;
      if (cached.data && (!same || document.documentElement.lang !== deskLang || node.hidden !== !cached.data?.has_data)) {
        paintDesk(node, cached.data);
      } else if (!cached.data && !same) {
        node.hidden = true;
        node.replaceChildren();
      }
      const age = Date.now() - cached.at;
      const unsettled = cached.data?.settled === false;
      const stale =
        cached.rev !== rev ||
        ((running || unsettled || cached.failed) && age >= RUNNING_TTL_MS);
      if (!stale) return;
      loadDesk(node, g, key, rev, cacheKey);
      return;
    }
    if (!same) {
      deskData = null;
      node.hidden = true;
      node.replaceChildren();
    }
    loadDesk(node, g, key, rev, cacheKey);
  }
  function turnInfo(g, key, convId, taskId) {
    if (!g || !key || !convId || taskId == null || taskId === "") return null;
    const cached = deskGroup === g && deskKeyCur === key ? deskData : deskCache.get(`${g}|${key}`)?.data;
    if (!cached?.turn_split || !cached.turns) return null;
    const agg = cached.turns[`${convId}:task:${taskId}`];
    return formatAgg(agg);
  }
  if (typeof MutationObserver === "function") {
    new MutationObserver(() => {
      if (data && root && !root.hidden) paint(data);
      if (deskData && deskNode && !deskNode.hidden) {
        paintDesk(deskNode, deskData);
        deskOnUpdate?.();
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
  }
  return { mount, show, showDesk, hideDesk, turnInfo, formatAgg };
})();

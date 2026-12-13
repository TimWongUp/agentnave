"use strict";
// Dreaming on the general-memory page: the daily schedule, the seat it runs on, the optional
// score prefilter, a manual run and the last run's results. The service does the work; this
// block only saves the choice, starts a run and shows what came back.
{
  const { h, $, L, load, post } = AN;
  const root = $("memory-dream");
  const POLL_MS = 3000;

  let data = null;
  let busy = false;
  let pollTimer = 0;

  const STATUS = {
    completed: ["badge-accent", () => L("已完成", "Done")],
    skipped: ["badge-muted", () => L("已跳过", "Skipped")],
    failed: ["badge-bad", () => L("失败", "Failed")],
    conflict: ["badge-warning", () => L("有冲突", "Conflict")],
    unknown: ["badge-warning", () => L("结果未知", "Unknown")],
    not_run: ["badge-muted", () => L("未运行", "Not run")],
    pending: ["badge-muted", () => L("排队中", "Queued")],
    running: ["badge-run", () => L("进行中", "Running")],
  };

  function say(text, bad = false) {
    const notice = $("notice");
    if (!notice) return;
    notice.textContent = text;
    notice.classList.toggle("error", bad);
  }

  const schedule = () => data?.schedule || { version: 1, enabled: false, time: "23:30", seat: null, prefilter: false };

  async function save(change) {
    if (busy || !data) return;
    busy = true;
    render();
    try {
      data = await post("/app/memory/dream/settings", { ...schedule(), ...change });
      say(L("已保存", "Saved"));
    } catch (err) {
      say(err.message || L("保存失败", "Failed to save"), true);
    } finally {
      busy = false;
      render();
    }
  }

  async function runNow() {
    if (busy || !data) return;
    busy = true;
    render();
    try {
      data = await post("/app/memory/dream/run", {});
    } catch (err) {
      say(err.message || L("无法开始做梦", "Could not start dreaming"), true);
    } finally {
      busy = false;
      render();
      watch();
    }
  }

  function toggle(checked, label, onChange, disabled) {
    const input = h("input.switch-input", { type: "checkbox", checked, disabled, "aria-label": label });
    input.checked = checked;
    input.addEventListener("change", () => onChange(input.checked));
    return input;
  }

  function scheduleRow(disabled) {
    const s = schedule();
    const label = L("每天定时", "Daily");
    const time = h("input.dream-time", { type: "time", value: s.time, disabled, "aria-label": L("时间", "Time") });
    time.addEventListener("change", () => time.value && void save({ time: time.value }));
    return h("div.s-row", {},
      h("span.s-label", {}, label),
      h("div.dream-inline", {}, time,
        toggle(Boolean(s.enabled), label, (on) => void save({ enabled: on }), disabled || !s.seat)));
  }

  function seatRow(disabled) {
    const seats = Array.isArray(data?.seats) ? data.seats : [];
    const current = schedule().seat;
    const select = h("select.dream-seat", { disabled: disabled || !seats.length, "aria-label": L("工位", "Seat") },
      h("option", { value: "" }, seats.length ? L("请选择", "Choose") : L("没有可用工位", "No seats available")),
      ...seats.map((seat) => h("option", { value: seat.id },
        seat.model ? `${seat.label || seat.id} · ${AN.modelName ? AN.modelName(seat.model) : seat.model}` : (seat.label || seat.id))));
    select.value = seats.some((seat) => seat.id === current) ? current : "";
    select.addEventListener("change", () => {
      const seat = select.value || null;
      void save(seat ? { seat } : { seat: null, enabled: false });
    });
    return h("div.s-row", {}, h("span.s-label", {}, L("工位", "Seat")), select);
  }

  function prefilterRow(disabled) {
    const label = L("先用打分过滤闲聊", "Prefilter with scoring");
    return h("div.s-row", {}, h("span.s-label", {}, label),
      toggle(Boolean(schedule().prefilter), label, (on) => void save({ prefilter: on }), disabled));
  }

  function lastText(last) {
    if (data.running || last?.state === "running") return L(`正在整理 ${last?.day || ""}`, `Dreaming ${last?.day || ""}`);
    if (!last) return L("还没做过梦", "No dreams yet");
    const when = `${last.day}${last.trigger === "manual" ? L(" · 手动", " · manual") : ""}`;
    if (last.state === "interrupted") return L(`${when} · 中断，部分结果未知`, `${when} · interrupted, some results unknown`);
    if (last.error) return `${when} · ${last.error}`;
    if (!last.items?.length) return L(`${when} · 没有新材料`, `${when} · nothing new`);
    return when;
  }

  function runRow(disabled) {
    const last = data.last;
    const running = Boolean(data.running);
    const btn = h("button", { type: "button", disabled: disabled || running || !schedule().seat }, L("立即做梦", "Dream now"));
    btn.addEventListener("click", () => void runNow());
    return h("div.s-row", {},
      h(`span.s-label.dream-last${last?.error ? ".is-bad" : ""}`, { title: last?.error || "" }, lastText(last)),
      btn);
  }

  function itemRows() {
    const items = Array.isArray(data.last?.items) ? data.last.items : [];
    return items.map((item) => {
      const [cls, text] = STATUS[item.status] || STATUS.unknown;
      const name = item.bot == null ? L("通用记忆", "General memory") : (data.names?.[item.bot] || item.bot);
      return h("div.s-row.dream-item", { title: item.summary || "" },
        h("span.dream-item-name", {}, name, item.summary ? h("span.s-muted.dream-item-summary", {}, item.summary) : null),
        h(`span.badge.${cls}`, {}, text()));
    });
  }

  function render() {
    if (!root || !data) return;
    const disabled = busy || Boolean(data.error);
    if (data.error) say(data.error, true);
    root.replaceChildren(
      h("h2.s-title", {}, L("做梦", "Dreaming")),
      h("div.s-card", {}, scheduleRow(disabled), seatRow(disabled), prefilterRow(disabled), runRow(disabled), ...itemRows()),
    );
  }

  const visible = () => !$("pane-memory")?.hidden && !document.hidden;

  // Only while a run is going: one GET every few seconds until it ends.
  function watch() {
    clearTimeout(pollTimer);
    if (data?.running && visible()) pollTimer = setTimeout(() => void refresh(), POLL_MS);
  }

  async function refresh() {
    if (!root || busy) return;
    try {
      data = await load("/app/memory/dream");
      render();
    } catch (err) {
      say(err.message || L("无法读取做梦设置", "Failed to load dreaming settings"), true);
    }
    watch();
  }

  document.addEventListener("visibilitychange", () => visible() && refresh());
  addEventListener("focus", () => visible() && refresh());
  addEventListener("hashchange", () => visible() && refresh());
  window.AgentNaveMemoryDream = { load: refresh };
  if (!$("pane-memory")?.hidden) void refresh();
}

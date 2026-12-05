"use strict";
// Subscription quota at the top of the usage page (ADR-0145): one card per account or quota
// group, each window with its used share and reset time. The tray keeps answers for 5 minutes.
{
  const { h, L } = AN;
  const root = document.getElementById("u-quota");
  const pad = v => String(v).padStart(2, "0");
  let timer = 0, seq = 0, data = null;

  function windowName(w) {
    const m = Number(w.minutes) || 0;
    const base = m === 300 ? L("5 小时", "5 hours") : m === 10080 ? L("每周", "Weekly")
      : m % 1440 === 0 ? L(`${m / 1440} 天`, `${m / 1440} days`)
        : m % 60 === 0 ? L(`${m / 60} 小时`, `${m / 60} hours`) : L(`${m} 分钟`, `${m} min`);
    return w.model ? `${base} · ${w.model}` : base;
  }
  function resetText(ms, now) {
    if (ms == null) return "";
    const minutes = Math.max(1, Math.round((ms - now) / 60000));
    if (ms <= now) return L("已到重置时间", "Due to reset");
    if (minutes < 60) return L(`${minutes} 分钟后重置`, `Resets in ${minutes}m`);
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return L(`${hours} 小时 ${minutes % 60} 分后重置`, `Resets in ${hours}h ${minutes % 60}m`);
    const d = new Date(ms), time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    return L(`${d.getMonth() + 1} 月 ${d.getDate()} 日 ${time} 重置`,
      `Resets ${d.toLocaleDateString("en-US", { month: "short", day: "numeric" })} ${time}`);
  }
  const tone = used => used >= 90 ? "bad" : used >= 70 ? "warn" : "ok";

  function win(w, now) {
    const used = Number(w.used_percent) || 0;
    const fill = h("span.u-q-fill");
    fill.style.width = `${Math.min(100, used)}%`;
    return h("div.u-q-win", { "data-tone": tone(used) },
      h("div.u-q-head", {}, h("span.u-q-label", {}, windowName(w)), h("span.u-q-pct", {}, `${Math.round(used)}%`)),
      h("span.u-q-bar", { role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(used)), "aria-label": windowName(w) }, fill),
      h("div.u-q-reset", {}, resetText(w.resets_at, now)));
  }
  function card(account, group, now) {
    const parts = [AN.cliName(account.provider)];
    if (account.label) parts.push(account.label);
    if (group?.name) parts.push(group.name);
    const windows = group?.windows || [];
    const body = account.error ? [h("p.u-q-note.error", {}, account.error)]
      : !group ? [h("p.u-q-note", {}, L("查询中…", "Checking…"))]
        : windows.length ? windows.map(w => win(w, now))
          : [h("p.u-q-note", {}, L("没有额度窗口", "No quota windows"))];
    return h("div.u-q-card.u-card", { "data-p": account.provider },
      h("div.u-q-name", {}, h("span.u-dot"), h("span", {}, parts.join(" · "))), ...body);
  }
  function render() {
    const accounts = data?.accounts || [];
    root.hidden = !accounts.length;
    const now = Date.now();
    root.replaceChildren(...accounts.flatMap(account =>
      account.error || !account.groups?.length ? [card(account, null, now)]
        : account.groups.map(group => card(account, group, now))));
  }

  async function load(force = false) {
    clearTimeout(timer);
    const mine = ++seq;
    try {
      const next = force ? await AN.post("/app/usage/quota/refresh") : await AN.load("/app/usage/quota");
      if (mine !== seq) return;
      data = next;
      render();
    } catch { /* The cards keep the last answer; the next look tries again. */ }
    if (AN.isHidden()) return;
    // While an account is being checked, look again soon; otherwise follow the 5-minute answers.
    const checking = (data?.accounts || []).some(a => a.running);
    timer = setTimeout(load, checking ? 2000 : 60000);
  }

  document.getElementById("u-refresh").addEventListener("click", () => load(true));
  window.addEventListener("message", event => {
    if (window.parent !== window && event.source === window.parent && event.data?.type === "agentnave:settings" && event.data.action === "language") render();
  });
  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}

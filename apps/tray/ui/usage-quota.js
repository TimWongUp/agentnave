"use strict";
// Subscription quota at the top of the usage page (ADR-0145): one card per account or quota
// group, each window with the share left, a mark where even spending would be, and the reset
// time, then what the weekly period has spent and the period's quota that implies. The tray keeps
// answers for 5 minutes.
{
  const { h, L } = AN;
  const Q = AN.quota;
  const root = document.getElementById("u-quota");
  let timer = 0, seq = 0, data = null;

  function win(w, now) {
    const left = Q.remaining(w), time = Q.timeLeft(w, now), pace = Q.pace(w, now);
    const fill = h("span.u-q-fill");
    fill.style.width = `${left}%`;
    const bar = h("span.u-q-bar", {
      role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(left),
      "aria-label": `${Q.windowName(w)} ${L(`剩余 ${left}%`, `${left}% left`)}`,
      title: time === null ? null : L(`剩余 ${left}% · 窗口剩余 ${time}%\n竖线表示匀速消耗时的位置。`,
        `${left}% left · ${time}% of the window left\nThe line is where even spending would be.`),
    }, fill);
    if (time !== null) {
      const tick = h("span.u-q-tick", { "aria-hidden": "true" });
      tick.style.left = `${time}%`;
      bar.append(tick);
    }
    return h("div.u-q-win", { "data-tone": Q.tone(left) },
      h("div.u-q-head", {}, h("span.u-q-label", {}, Q.windowName(w)), h("span.u-q-pct", {}, L(`剩余 ${left}%`, `${left}% left`))),
      bar,
      h("div.u-q-reset", {},
        pace ? h("span.u-q-pace", { "data-pace": pace, role: "img", "aria-label": Q.paceText(pace), title: Q.paceText(pace) }) : null,
        h("span", {}, Q.resetText(w.resets_at, now))));
  }
  function card(account, group, now) {
    const parts = [AN.cliName(account.provider)];
    if (account.label) parts.push(account.label);
    if (group?.name) parts.push(group.name);
    const windows = group?.windows || [];
    const period = Q.periodRows(group?.period);
    const body = account.error ? [h("p.u-q-note.error", {}, account.error)]
      : !group ? [h("p.u-q-note", {}, L("查询中…", "Checking…"))]
        : windows.length ? windows.map(w => win(w, now))
          : [h("p.u-q-note", {}, L("没有额度窗口", "No quota windows"))];
    return h("div.u-q-card.u-card", { "data-p": account.provider },
      h("div.u-q-name", {}, h("span.u-dot"), h("span", {}, parts.join(" · "))), ...body,
      period.length ? h("div.u-q-period", {}, period.map(([label, value]) =>
        h("div.u-q-period-row", {}, h("span", {}, label), h("span.u-q-period-value", {}, value)))) : null);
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

"use strict";
// Subscription quota at the top of the usage page (ADR-0145), laid out as T3 Code's: a row per
// CLI, its windows across, each with the accounts' mean share left and pace, their bars side by
// side with a mark where even spending would be, the next reset, and under the weekly window what
// each account's period has spent and the period's quota that implies.
// The tray keeps answers for 5 minutes.
{
  const { h, L } = AN;
  const Q = AN.quota;
  const root = document.getElementById("u-quota");
  let timer = 0, seq = 0, data = null;

  function segment(c, many, now) {
    const w = c.window;
    const name = many ? h("span.u-q-seg-name", {}, c.name, h("b", {}, w ? `${Q.remaining(w)}%` : "—")) : null;
    if (!w) return h("div.u-q-seg", { "data-tone": "none" }, h("span.u-q-bar.u-q-empty"), name);
    const left = Q.remaining(w), time = Q.timeLeft(w, now), reset = Q.resetText(w.resets_at, now);
    const fill = h("span.u-q-fill");
    fill.style.width = `${left}%`;
    const who = many ? `${c.name} ` : "";
    const bar = h("span.u-q-bar", {
      role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(left),
      "aria-label": `${who}${L(`剩余 ${left}%`, `${left}% left`)}`,
      title: [`${who}${L(`剩余 ${left}%`, `${left}% left`)}${reset ? ` · ${reset}` : ""}`,
        time === null ? "" : L("竖线表示匀速消耗时的位置。", "The line is where even spending would be.")].filter(Boolean).join("\n"),
    }, fill);
    if (time !== null) {
      const tick = h("span.u-q-tick", { "aria-hidden": "true" });
      tick.style.left = `${time}%`;
      bar.append(tick);
    }
    return h("div.u-q-seg", { "data-tone": Q.tone(left) }, bar, name);
  }
  function win(r, now) {
    const many = r.cells.length > 1;
    const spent = r.cells.some(c => c.period.length);
    return h("div.u-q-win", { "data-span": String(Math.min(r.cells.length, 4)) },
      h("div.u-q-head", {}, h("span.u-q-label", {}, r.label), h("span.u-q-pct", { "data-tone": r.tone }, L(`剩余 ${r.remaining}%`, `${r.remaining}% left`))),
      h("div.u-q-segs", {}, r.cells.map(c => segment(c, many, now))),
      r.reset || r.pace ? h("div.u-q-reset", {},
        r.pace ? h("span.u-q-pace", { "data-pace": r.pace, role: "img", "aria-label": Q.paceText(r.pace), title: Q.paceText(r.pace) }) : null,
        h("span", {}, r.reset)) : null,
      spent ? h("div.u-q-period.u-q-segs", {}, r.cells.map(c => h("div.u-q-period-group", {},
        c.period.map(([label, value]) => h("div.u-q-period-row", { title: many ? `${c.name} · ${label} ${value}` : null },
          h("span", {}, label), h("span.u-q-period-value", {}, value)))))) : null);
  }
  function card(pool, now) {
    const notes = pool.notes.map(n => h(n.error ? "p.u-q-note.error" : "p.u-q-note", {}, n.name ? `${n.name}：${n.text}` : n.text));
    return h("div.u-q-card.u-card", { "data-p": pool.provider },
      h("div.u-q-name", {}, h("span.u-dot"), h("span", {}, AN.cliName(pool.provider))),
      h("div.u-q-wins", {}, ...pool.windows.map(r => win(r, now)), ...notes));
  }
  function render() {
    const accounts = data?.accounts || [];
    root.hidden = !accounts.length;
    const now = Date.now();
    root.replaceChildren(...Q.pools(accounts, now).map(pool => card(pool, now)));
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

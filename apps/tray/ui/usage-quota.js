"use strict";
// Subscription quota at the top of the usage page (ADR-0145), laid out as T3 Code's: a section per
// CLI and a row per window, the accounts' mean share left, pace and next refill on the left, their
// bars side by side on the right, and with the weekly window what each account's period has spent
// and the period's quota that implies.
// The tray keeps answers for 5 minutes.
{
  const { h, L } = AN;
  const Q = AN.quota;
  const root = document.getElementById("u-quota");
  let timer = 0, seq = 0, data = null;

  const refresh = () => h("span.u-q-refill-icon", { "aria-hidden": "true" });
  // One account's part of a window, as T3 Code draws it: what is left filled, what is spent
  // striped, the even-pace mark, its name and share left, and when it resets.
  function segment(c, many, now) {
    const w = c.window;
    if (!w) return h("div.u-q-seg.u-q-empty", {}, many ? h("span.u-q-seg-text", {}, h("span.u-q-seg-name", {}, c.name), "—") : null);
    const left = Q.remaining(w), time = Q.timeLeft(w, now);
    const fill = h("span.u-q-fill");
    fill.style.width = `${left}%`;
    const spent = h("span.u-q-spent");
    spent.style.left = `${left}%`;
    const who = many ? `${c.name} ` : "";
    const parts = [fill, spent];
    if (time !== null) {
      const tick = h("span.u-q-tick", { "aria-hidden": "true" });
      tick.style.left = `${time}%`;
      parts.push(tick);
    }
    return h("div.u-q-seg", {
      role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(left),
      "aria-label": `${who}${L(`剩余 ${left}%`, `${left}% left`)}`,
      title: [`${who}${L(`剩余 ${left}%`, `${left}% left`)}`, Q.resetText(w.resets_at, now),
        time === null ? "" : L("竖线表示匀速消耗时的位置。", "The line is where even spending would be.")].filter(Boolean).join("\n"),
    }, ...parts,
    h("span.u-q-seg-text", {}, many ? h("span.u-q-seg-name", {}, c.name) : null, h("b", { "data-tone": Q.tone(left) }, `${left}%`)),
    w.resets_at > now ? h("span.u-q-chip", {}, refresh(), Q.duration(w.resets_at, now)) : null);
  }
  function win(r, now) {
    const many = r.cells.length > 1;
    const spending = r.cells.some(c => c.period.length);
    return h("div.u-q-card", {},
      h("div.u-q-side", {},
        h("span.u-q-label", {}, r.label),
        h("span.u-q-big", {}, h("b", { "data-tone": r.tone }, `${r.remaining}%`), h("span", {}, L("剩余", "left")),
          r.pace ? h("span.u-q-pace", { "data-pace": r.pace, role: "img", "aria-label": Q.paceText(r.pace), title: Q.paceText(r.pace) }) : null),
        r.next ? h("span.u-q-refill", {}, refresh(), h("b", {}, `+${r.next.plus}%`),
          L(` 还需 ${Q.duration(r.next.at, now)}`, ` in ${Q.duration(r.next.at, now)}`)) : null),
      h("div.u-q-main", {},
        h("div.u-q-segs", {}, r.cells.map(c => segment(c, many, now))),
        spending ? h("div.u-q-segs.u-q-period", {}, r.cells.map(c => h("div.u-q-period-group", {},
          c.period.map(([label, value]) => h("span.u-q-period-row", {}, h("span", {}, label), h("b", {}, value)))))) : null));
  }
  // Failures stay quiet: a note in the muted color, and over kept bars only a muted mark whose
  // hover says why the last look failed.
  function pool(p, now) {
    const notes = p.notes.map(n => h("p.u-q-note", {}, Q.noteText(n)));
    const stale = p.stale.length && p.windows.length
      ? h("span.u-q-stale", { title: p.stale.map(Q.noteText).join("\n") }, L("显示上次结果", "Last known"))
      : null;
    return h("section.u-q-pool", { "data-p": p.provider },
      h("h2.u-q-name", {}, AN.hostTile(p.provider), h("span.u-q-cli", {}, AN.cliName(p.provider)), stale),
      p.windows.length ? h("div.u-q-box.u-card", {}, p.windows.map(r => win(r, now))) : null, ...notes);
  }
  function render() {
    const now = Date.now();
    const pools = Q.pools(data?.accounts || [], now);
    root.hidden = !pools.length;
    root.replaceChildren(...pools.map(p => pool(p, now)));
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
  window.addEventListener("agentnave:language", render);
  window.addEventListener("message", event => {
    if (window.parent !== window && event.source === window.parent && event.data?.type === "agentnave:settings" && event.data.action === "language") render();
  });
  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}

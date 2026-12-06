"use strict";
// The menu bar panel's quota strip (ADR-0145): each account's mark and the share left of the
// window that stops it first, as the usage page reads them. A mark opens the usage page.
{
  const { h, L, href } = AN;
  const Q = AN.quota;
  const strip = document.getElementById("quota");
  const items = document.getElementById("quota-items");
  let timer = 0, seq = 0, data = null;

  function item(account, now) {
    const name = [AN.cliName(account.provider), account.label].filter(Boolean).join(" · ");
    const low = Q.tightest(account);
    if (account.error || !low) {
      return h("a.quota-item", { href: href("/usage/"), title: `${name}：${account.error || L("查询中…", "Checking…")}`, "data-tone": "none" },
        AN.hostTile(account.provider), h("span.quota-pct", {}, "—"));
    }
    const left = Q.remaining(low), reset = Q.resetText(low.resets_at, now);
    const title = L(`${name}：${Q.windowName(low)}剩余 ${left}%${reset ? `，${reset}` : ""}`,
      `${name}: ${Q.windowName(low)} ${left}% left${reset ? `, ${reset}` : ""}`);
    return h("a.quota-item", { href: href("/usage/"), title, "aria-label": title, "data-tone": Q.tone(left) },
      AN.hostTile(account.provider), h("span.quota-pct", {}, String(left), h("small", {}, "%")));
  }
  function render() {
    const accounts = (data?.accounts || []).filter(a => a.error || a.groups?.length || a.running);
    strip.hidden = !accounts.length;
    const now = Date.now();
    items.replaceChildren(...accounts.map(account => item(account, now)));
  }
  async function load(force = false) {
    clearTimeout(timer);
    const mine = ++seq;
    try {
      const next = force ? await AN.post("/app/usage/quota/refresh") : await AN.load("/app/usage/quota");
      if (mine !== seq) return;
      data = next;
      render();
    } catch { /* The strip keeps the last answer; the next look tries again. */ }
    if (AN.isHidden()) return;
    timer = setTimeout(load, (data?.accounts || []).some(a => a.running) ? 2000 : 60000);
  }

  document.getElementById("quota-refresh").addEventListener("click", () => load(true));
  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}

"use strict";
// The menu bar panel's quota strip (ADR-0145): each CLI's mark and the share left of its tightest
// window, pooled across its accounts as the usage page reads them. A mark opens the usage page.
{
  const { h, L, href } = AN;
  const Q = AN.quota;
  const strip = document.getElementById("quota");
  const items = document.getElementById("quota-items");
  let timer = 0, seq = 0, data = null;

  // A CLI's mark and its tightest pooled window; a CLI no account answered for shows why.
  function item(pool, now) {
    const name = AN.cliName(pool.provider);
    const low = pool.windows.reduce((min, r) => (min && min.remaining <= r.remaining ? min : r), null);
    if (!low) {
      const why = pool.notes.map(Q.noteText).join("；");
      return h("a.quota-item", { href: href("/usage/"), title: `${name}：${why}`, "data-tone": "none" },
        AN.hostTile(pool.provider), h("span.quota-pct", {}, "—"));
    }
    const each = low.cells.length > 1 ? low.cells.map(c => `${c.name} ${c.window ? `${Q.remaining(c.window)}%` : "—"}`) : [];
    const one = low.cells.length === 1 ? low.cells[0].window : null;
    const reset = low.next ? L(`${Q.duration(low.next.at, now)}后恢复 ${low.next.plus}%`, `+${low.next.plus}% in ${Q.duration(low.next.at, now)}`)
      : one ? Q.resetText(one.resets_at, now) : "";
    // Bars kept through a failed look say so on hover only.
    const stale = pool.stale.length ? L(`（显示上次结果：${pool.stale.map(Q.noteText).join("；")}）`, ` (last known: ${pool.stale.map(Q.noteText).join("; ")})`) : "";
    const title = L(`${name}：${low.label}剩余 ${low.remaining}%${each.length ? `（${each.join("，")}）` : ""}${reset ? `，${reset}` : ""}${stale}`,
      `${name}: ${low.label} ${low.remaining}% left${each.length ? ` (${each.join(", ")})` : ""}${reset ? `, ${reset}` : ""}${stale}`);
    return h("a.quota-item", { href: href("/usage/"), title, "aria-label": title, "data-tone": low.tone },
      AN.hostTile(pool.provider), h("span.quota-pct", {}, String(low.remaining), h("small", {}, "%")));
  }
  function render() {
    const accounts = (data?.accounts || []).filter(a => a.error || a.groups?.length || a.running);
    const now = Date.now();
    const pools = Q.pools(accounts, now);
    strip.hidden = !pools.length;
    items.replaceChildren(...pools.map(pool => item(pool, now)));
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

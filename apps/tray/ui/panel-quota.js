"use strict";
// The menu bar panel's quota row (ADR-0145, ADR-0182): each CLI's mark in a ring of what its tightest window has left,
// pooled across its accounts as the usage page reads them. One that gets no work now (used up, frozen, signed out) is
// greyed and says when it is back, without a colour of its own. panel.js asks for the data; this only reads and draws it.
{
  const { h, L, href, setAttr, reconcile } = AN;
  const Q = AN.quota, H = AN.providerHealth;
  const TIGHT = 5; // more than this many leave out every word
  const RINGS = 7; // and more than this many every number, whose ring still says it
  const TURN = 2 * Math.PI * 12.5;

  const clock = (ms, now) => {
    const day = new Date(ms);
    return day.toDateString() === new Date(now).toDateString() ? AN.clock(day.toISOString()) : `${day.getMonth() + 1}/${day.getDate()}`;
  };
  // What stops the whole CLI, by what the reader can do least about it.
  const RANK = ["frozen", "auth", "billing", "quota"];

  function poolRow(pool, now) {
    const low = pool.windows.reduce((min, w) => (min && min.remaining <= w.remaining ? min : w), null);
    const name = AN.cliName(pool.provider);
    if (!low) return { provider: pool.provider, left: null, say: [name, pool.notes.map(Q.noteText).join("；")] };
    const each = low.cells.length > 1 ? low.cells.map((c) => `${c.name} ${c.window ? `${Q.remaining(c.window)}%` : "—"}`) : [];
    const resets = low.next?.at || (low.cells.length === 1 ? low.cells[0].window?.resets_at : null);
    const reset = low.next ? L(`${Q.duration(low.next.at, now)}后恢复 ${low.next.plus}%`, `+${low.next.plus}% in ${Q.duration(low.next.at, now)}`) : resets ? Q.resetText(resets, now) : "";
    // What a failed look kept from the last one says so on hover only.
    const stale = pool.stale.length ? L(`显示上次结果：${pool.stale.map(Q.noteText).join("；")}`, `Last known: ${pool.stale.map(Q.noteText).join("; ")}`) : "";
    return { provider: pool.provider, left: low.remaining, off: low.remaining === 0 ? "quota" : null, back: resets > now ? resets : null,
      say: [L(`${name} 剩 ${low.remaining}%`, `${name}: ${low.remaining}% left`), [low.label, each.join(L("，", ", ")), reset, stale].filter(Boolean).join(" · ")] };
  }

  // `quota` is /app/usage/quota's answer, `health` /app/provider-health's; either may still be missing.
  function rows(quota, health, now = Date.now()) {
    const accounts = (quota?.accounts || []).filter((a) => a.error || a.groups?.length || a.running);
    const found = new Map(Q.pools(accounts, now).map((pool) => [pool.provider, poolRow(pool, now)]));
    const stops = H.rows(health?.providers);
    for (const provider of new Set(stops.map((row) => row.provider))) {
      const mine = stops.filter((row) => row.provider === provider);
      // Another account of the CLI, or another of its models, still takes work.
      const single = accounts.filter((a) => a.provider === provider && !a.unsupported).length < 2;
      const whole = mine.filter((row) => !row.model && !row.quotaGroup && (row.item.all || (single && (!row.account || row.account === "default"))))
        .sort((a, b) => RANK.indexOf(a.item.code) - RANK.indexOf(b.item.code))[0];
      const row = found.get(provider);
      if (whole) {
        found.set(provider, { provider, left: row?.left ?? null, off: whole.item.code, back: Date.parse(whole.item.until) || null, held: true,
          say: [`${H.name(whole, health.accounts)} ${H.reason(whole.item, L)}`, H.recovery(whole.item, L)] });
      } else if (row) {
        const notes = mine.map((one) => [one.account && H.name(one, health.accounts), one.model || one.quotaGroup, H.reason(one.item, L)].filter(Boolean).join(" "));
        row.say[1] = [row.say[1], ...new Set(notes)].filter(Boolean).join("\n");
      }
    }
    return [...found.values()];
  }

  const NS = "http://www.w3.org/2000/svg";
  function svg(cls, box, ...shapes) {
    const el = document.createElementNS(NS, "svg");
    for (const [name, value] of Object.entries({ class: cls, viewBox: box, "aria-hidden": "true" })) el.setAttribute(name, value);
    for (const [tag, props] of shapes) {
      const shape = document.createElementNS(NS, tag);
      for (const [name, value] of Object.entries(props)) shape.setAttribute(name, value);
      el.append(shape);
    }
    return el;
  }
  const flake = () => svg("flake", "0 0 32 32", ...[0, 60, 120].map((a) => ["path", { transform: `rotate(${a} 16 16)`, d: "M16 2.5v27M11.5 5.5 16 10l4.5-4.5M11.5 26.5 16 22l4.5 4.5" }]));
  function ring(row) {
    const at = { cx: 14, cy: 14, r: 12.5 }, left = row.off ? 0 : row.left;
    return h("span.ring", {}, svg("arc", "0 0 28 28", ["circle", at],
      ...(left ? [["circle", { ...at, class: "left", "stroke-dasharray": `${(TURN * left / 100).toFixed(2)} ${TURN.toFixed(2)}`, transform: "rotate(-90 14 14)" }]] : [])),
      h("span.logo", {}, AN.hostTile(row.provider)));
  }
  function text(row, now, tight) {
    if (tight === "rings") return null;
    if (row.off === "frozen") return flake();
    if (row.off && tight) return null;
    if (row.off === "auth") return h("span.back", {}, L("需登录", "Sign in"));
    if (row.off === "billing") return h("span.back", {}, L("欠费", "Unpaid"));
    if (row.off) return h("span.back", {}, row.back ? L(`${clock(row.back, now)} 恢复`, `Back ${clock(row.back, now)}`) : L("用完", "Used up"));
    return h("span.pct", {}, row.left === null ? "—" : String(row.left), row.left === null || tight ? null : h("small", {}, "%"));
  }

  const links = new Map(); // provider -> its link, which stays while what it says changes
  function draw(quota, health, now = Date.now()) {
    const box = document.getElementById("quotas"), list = rows(quota, health, now), tight = list.length > RINGS ? "rings" : list.length > TIGHT ? "numbers" : null;
    box.hidden = !list.length;
    setAttr(box, "data-tight", tight);
    for (const provider of links.keys()) if (!list.some((row) => row.provider === provider)) links.delete(provider);
    reconcile(document.getElementById("quota-items"), list.map((row) => {
      let link = links.get(row.provider);
      if (!link) links.set(row.provider, (link = { el: h("a.quota"), key: "" }));
      const key = JSON.stringify([document.documentElement.lang, row, tight, row.back && clock(row.back, now)]);
      if (link.key !== key) {
        link.key = key;
        setAttr(link.el, "href", href(row.held ? "/settings/#apps" : "/usage/"));
        setAttr(link.el, "data-off", row.off ? "" : null);
        setAttr(link.el, "data-tip", row.say.filter(Boolean).join("\n"));
        setAttr(link.el, "aria-label", row.say.filter(Boolean).join(L("，", ", ")));
        link.el.replaceChildren(...[ring(row), text(row, now, tight)].filter(Boolean));
      }
      return link.el;
    }));
  }
  AN.panelQuota = { rows, draw };
}

"use strict";
// Subscription quota as the usage page cards and the menu bar panel both read it (ADR-0145): one
// pool per CLI, the share left, the pace against the window's time, window names and reset times.
// The reading and the pooling follow T3 Code's (MIT); no code is copied.
{
  const { L } = AN;
  const pad = v => String(v).padStart(2, "0");
  const used = w => Math.max(0, Math.min(100, Number(w.used_percent) || 0));
  const remaining = w => Math.round(100 - used(w));
  // The share of the window's time still to come; null without a reset time to measure from.
  function timeLeft(w, now) {
    const length = (Number(w.minutes) || 0) * 60000;
    if (w.resets_at == null || length <= 0) return null;
    const elapsed = Math.max(0, Math.min(1, (length - (w.resets_at - now)) / length));
    return Math.round((1 - elapsed) * 100);
  }
  const paceText = p => ({
    ahead: L("消耗偏快：用量消耗进度超过本周期的时间进度", "Ahead of pace: spending faster than the window elapses"),
    on: L("与时间进度一致", "On pace with the window"),
    under: L("消耗偏慢：本周期剩余时间内还有充足余量", "Under pace: headroom left for the rest of the window"),
  })[p];
  const tone = left => left <= 10 ? "bad" : left <= 20 ? "warn" : "ok";

  function windowName(w) {
    const m = Number(w.minutes) || 0;
    const base = m === 300 ? L("5 小时", "5 hours") : m === 10080 ? L("每周", "Weekly")
      : m % 1440 === 0 ? AN.plural(m / 1440, "{count} 天", "{count} day", "{count} days")
        : m % 60 === 0 ? AN.plural(m / 60, "{count} 小时", "{count} hour", "{count} hours") : L(`${m} 分钟`, `${m} min`);
    return w.model ? `${base} · ${w.model}` : base;
  }
  function resetText(ms, now) {
    if (ms == null) return "";
    if (ms <= now) return L("已到重置时间", "Due to reset");
    const minutes = Math.max(1, Math.round((ms - now) / 60000));
    if (minutes < 60) return L(`${minutes} 分钟后重置`, `Resets in ${minutes}m`);
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return L(`${hours} 小时 ${minutes % 60} 分后重置`, `Resets in ${hours}h ${minutes % 60}m`);
    const d = new Date(ms), time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    const enDate = AN.formatDate ? AN.formatDate(d, { month: "short", day: "numeric" }) : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
    return L(`${d.getMonth() + 1} 月 ${d.getDate()} 日 ${time} 重置`,
      `Resets ${enDate} ${time}`);
  }
  // How long until `ms`, to the minute under a day and to the hour beyond.
  function duration(ms, now) {
    const minutes = Math.max(1, Math.round((ms - now) / 60000));
    if (minutes < 60) return L(`${minutes} 分钟`, `${minutes}m`);
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return L(`${hours} 小时 ${minutes % 60} 分钟`, `${hours}h ${minutes % 60}m`);
    return L(`${Math.floor(hours / 24)} 天 ${hours % 24} 小时`, `${Math.floor(hours / 24)}d ${hours % 24}h`);
  }
  // The account as the App names it, and the address it signs in with as the tray masked it, so
  // accounts of one CLI tell apart.
  const accountName = a => [a.label || (a.account === "default" ? L("默认", "Default") : a.account), a.email].filter(Boolean).join(" ");
  // 5 hours, then weekly, then a model's weekly, then the rest.
  const rank = w => Number(w.minutes) === 300 ? 0 : Number(w.minutes) === 10080 ? (w.model ? 2 : 1) : 3;
  const mean = values => values.reduce((sum, v) => sum + v, 0) / values.length;
  // Ahead: the quota goes faster than the window's time; under: room to spare.
  const paceOf = (usedShare, leftShare) => {
    const gap = usedShare - (100 - leftShare);
    return gap > 5 ? "ahead" : gap < -5 ? "under" : "on";
  };

  // One pool per CLI, as T3 Code pools its accounts: a window for each kind of window of each
  // quota group, its accounts side by side and the share left their mean, the next reset with the
  // share it gives back, and with the weekly window each account's period spending. An account
  // without a subscription quota is left out; one whose last look failed keeps its last answer,
  // the failure only a quiet `stale` reason; one with nothing to show is a quiet note. A CLI left
  // with nothing at all is no pool.
  function pools(accounts, now) {
    const byCli = new Map();
    for (const a of accounts) {
      if (a.unsupported) continue;
      byCli.set(a.provider, [...(byCli.get(a.provider) || []), a]);
    }
    return [...byCli].map(([provider, members]) => {
      const answered = members.filter(a => a.groups?.length);
      const many = answered.length > 1;
      const named = a => (members.length > 1 ? accountName(a) : null);
      const errText = a => AN.i18nCodes?.quotaError?.(a) || a.error || "";
      const notes = members.filter(a => !answered.includes(a)).map(a => ({
        name: named(a), text: errText(a) || L("查询中…", "Checking…"),
      }));
      const stale = answered.filter(a => a.error || a.error_code).map(a => ({ name: named(a), text: errText(a) }));
      const found = new Map();
      for (const a of answered) for (const g of a.groups) for (const w of g.windows || []) {
        const key = `${w.minutes}|${w.model || ""}|${g.name || ""}`;
        if (!found.has(key)) found.set(key, { group: g.name || null, first: w, by: new Map() });
        // The period follows the group's weekly window (ADR-0145 §4).
        const period = Number(w.minutes) === 10080 && !w.model ? periodRows(g.period) : [];
        found.get(key).by.set(a, { window: w, period });
      }
      const windows = [...found.values()].sort((x, y) => rank(x.first) - rank(y.first)).map(({ group, first, by }) => {
        const cells = answered.map(a => ({ name: accountName(a), window: by.get(a)?.window || null, period: by.get(a)?.period || [] }));
        const present = cells.filter(c => c.window);
        const usedMean = mean(present.map(c => used(c.window)));
        // Pace compares used with elapsed over the same accounts: those whose window is running.
        const timed = present.filter(c => timeLeft(c.window, now) !== null);
        const left = Math.round(100 - usedMean);
        // The next reset that gives anything back, when this window is pooled from several accounts.
        const next = present.length > 1
          ? present.filter(c => c.window.resets_at > now && used(c.window) > 0).sort((x, y) => x.window.resets_at - y.window.resets_at)[0]
          : null;
        return {
          label: group ? `${windowName(first)} · ${group}` : windowName(first),
          cells: many ? cells : present, remaining: left, tone: tone(left),
          pace: timed.length ? paceOf(mean(timed.map(c => used(c.window))), mean(timed.map(c => timeLeft(c.window, now)))) : null,
          // The next reset gives back that account's share of the pool.
          next: next ? { at: next.window.resets_at, plus: Math.round(used(next.window) / present.length) } : null,
        };
      });
      return { provider, windows, notes, stale };
    }).filter(p => p.windows.length || p.notes.length);
  }
  // A note as one line: whose it is, then what it says.
  const noteText = n => (n.name ? L(`${n.name}：${n.text}`, `${n.name}: ${n.text}`) : n.text);
  const compactFormat = new Intl.NumberFormat("en-US", { notation: "compact", maximumSignificantDigits: 3 });
  const amount = item => {
    const cost = Number(item.cost_usd) || 0;
    const money = cost > 0 && cost < 0.01 ? "<$0.01" : `$${cost.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    return `≈${money} · ${compactFormat.format(Number(item.tokens) || 0)}`;
  };
  // What the weekly period has spent at list prices, and the whole period's quota that implies
  // once enough is used to tell.
  function periodRows(period) {
    if (!period || !(Number(period.tokens) > 0)) return [];
    return [
      [L("已花费", "Spent"), amount(period)],
      ...(period.estimate ? [[L("周期预估额度", "Estimated period quota"), amount(period.estimate)]] : []),
    ];
  }
  AN.quota = { remaining, timeLeft, paceText, tone, resetText, duration, pools, noteText };
}

"use strict";
// Subscription quota as the usage page cards and the menu bar strip both read it (ADR-0145): the
// share left, the pace against the window's time, window names and reset times. The reading
// follows T3 Code's (MIT); no code is copied.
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
  // Ahead: the quota goes faster than the window's time; under: room to spare.
  function pace(w, now) {
    const left = timeLeft(w, now);
    if (left === null) return null;
    const gap = used(w) - (100 - left);
    return gap > 5 ? "ahead" : gap < -5 ? "under" : "on";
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
      : m % 1440 === 0 ? L(`${m / 1440} 天`, `${m / 1440} days`)
        : m % 60 === 0 ? L(`${m / 60} 小时`, `${m / 60} hours`) : L(`${m} 分钟`, `${m} min`);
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
    return L(`${d.getMonth() + 1} 月 ${d.getDate()} 日 ${time} 重置`,
      `Resets ${d.toLocaleDateString("en-US", { month: "short", day: "numeric" })} ${time}`);
  }
  // The window with the least left of all an account's groups: the one that stops it first.
  function tightest(account) {
    const windows = (account.groups || []).flatMap(g => g.windows || []);
    return windows.reduce((low, w) => (low && remaining(low) <= remaining(w) ? low : w), null);
  }
  const compactFormat = new Intl.NumberFormat("en-US", { notation: "compact", maximumSignificantDigits: 3 });
  const amount = item => {
    const cost = Number(item.cost_usd) || 0;
    const money = cost > 0 && cost < 0.01 ? "<$0.01" : `$${cost.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    return `≈${money} · ${compactFormat.format(Number(item.tokens) || 0)} token`;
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
  AN.quota = { remaining, timeLeft, pace, paceText, tone, windowName, resetText, tightest, periodRows };
}

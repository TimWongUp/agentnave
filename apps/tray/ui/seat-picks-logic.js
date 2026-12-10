"use strict";
// Pure helpers of the seat-pick view (ADR-0150 §5): how one record of the service's seat-picks/
// files reads as text. Nothing here touches the page or the network.
window.SeatPickLogic = (() => {
  const pad = value => String(value).padStart(2, "0");
  const number = value => (typeof value === "number" && Number.isFinite(value) ? value : null);
  const clock = date => `${pad(date.getHours())}:${pad(date.getMinutes())}`;

  // Local month-day and time, as the scoring page writes its task times.
  function stamp(ms) {
    if (number(ms) == null) return "";
    const date = new Date(ms);
    return `${date.getMonth() + 1}-${pad(date.getDate())} ${clock(date)}`;
  }
  const startOfDay = ms => { const date = new Date(ms); date.setHours(0, 0, 0, 0); return date.getTime(); };
  const WEEKDAYS = [["周日", "Sun"], ["周一", "Mon"], ["周二", "Tue"], ["周三", "Wed"], ["周四", "Thu"], ["周五", "Fri"], ["周六", "Sat"]];

  // When a blocked candidate is free again, as a person says it: 「周六 07:01 恢复 · 还有 43 小时」.
  function resetText(ms, L, now = Date.now()) {
    if (number(ms) == null) return "";
    if (ms <= now) return L(`${stamp(ms)} 已恢复`, `back since ${stamp(ms)}`);
    const date = new Date(ms);
    const days = Math.round((startOfDay(ms) - startOfDay(now)) / 86400e3);
    const day = days === 0 ? L("今天", "today")
      : days === 1 ? L("明天", "tomorrow")
        : days < 7 ? L(...WEEKDAYS[date.getDay()])
          : `${date.getMonth() + 1}-${pad(date.getDate())}`;
    const hours = (ms - now) / 3600e3;
    const left = hours < 1 ? L(`还有 ${Math.max(1, Math.round(hours * 60))} 分钟`, `${Math.max(1, Math.round(hours * 60))}m left`)
        : L(`还有 ${Math.round(hours)} 小时`, `${Math.round(hours)}h left`);
    return [L(`${day} ${clock(date)} 恢复`, `back ${day} ${clock(date)}`), left].filter(Boolean).join(" · ");
  }

  // Quota windows as the service names them (its own words, the tray's and T3's window ids).
  const WINDOWS = {
    "5-hour": ["5 小时", "5-hour"], five_hour: ["5 小时", "5-hour"], session: ["5 小时", "5-hour"],
    daily: ["每日", "daily"], weekly: ["每周", "weekly"], seven_day: ["每周", "weekly"], weekly_all: ["每周", "weekly"],
    monthly: ["每月", "monthly"],
  };
  const FIXED = {
    "instance is disabled": ["已停用", "disabled"],
    "provider is not installed": ["没有安装", "not installed"],
    "instance is unauthenticated": ["没有登录", "signed out"],
    "instance is no longer listed in T3": ["T3 里已没有这个实例", "no longer in T3"],
  };
  // Why a candidate was passed over, in the page's language; the service's own words stay in the tooltip.
  function why(candidate, L) {
    const raw = String(candidate?.reason || "").trim().replace(/\s+until\s+\S+$/i, "");
    const quota = raw.match(/^quota exhausted \(([^)]*)\)/i);
    if (quota) {
      const names = quota[1].split(/,\s*/).filter(Boolean).map(id => (WINDOWS[id] ? L(...WINDOWS[id]) : id));
      return L(`${names.join("、")}额度用尽`, `${names.join(", ")} quota used up`);
    }
    if (FIXED[raw]) return L(...FIXED[raw]);
    const status = raw.match(/^instance status is (\S+)/);
    if (status) return L(`状态是 ${status[1]}`, `status ${status[1]}`);
    if (candidate?.by === "cooldown") return L("冷却中", "cooling down");
    if (candidate?.by === "limit") return L("同时运行已满", "at its run limit");
    return raw || L("不可用", "unavailable");
  }
  const blockedText = (candidate, L, now) =>
    [why(candidate, L), resetText(candidate?.resets_at, L, now)].filter(Boolean).join(" · ");

  // Who a candidate is: a T3 instance id starts with its driver, the rest names the instance
  // (claudeAgent_claude_gmail → Claude Code · gmail; acpRegistry_codebuddy_code → CodeBuddy).
  const DRIVERS = [["claudeAgent", "claude"], ["antigravity", "antigravity"], ["codex", "codex"], ["opencode", "opencode"], ["cursor", "cursor"], ["grok", "grok"], ["pi", "pi"], ["acpRegistry", ""]];
  function who(candidate, cli = name => name) {
    const instance = candidate?.instance;
    if (!instance) return [cli(candidate?.provider), candidate?.account].filter(Boolean).join(" · ") || "—";
    for (const [driver, provider] of DRIVERS) {
      if (instance !== driver && !instance.startsWith(`${driver}_`)) continue;
      let rest = instance.slice(driver.length + 1);
      if (!provider) {
        const id = rest.split("_")[0];
        return cli(id) !== id ? cli(id) : rest.replaceAll("_", " ") || instance;
      }
      if (rest.startsWith(`${provider}_`)) rest = rest.slice(provider.length + 1);
      return [cli(provider), rest.replaceAll("_", " ")].filter(Boolean).join(" · ");
    }
    return instance;
  }
  const modelText = candidate => [candidate?.model, candidate?.effort].filter(Boolean).join(" · ");
  const candidateName = (candidate, cli) => [who(candidate, cli), modelText(candidate)].filter(Boolean).join(" · ");

  const deciderName = decider => (decider ? decider.model || decider.source || "" : "");
  const pickedSeat = record => (record.picked ? (record.seats || []).find(seat => seat.id === record.picked) || null : null);
  const pickedCandidate = record => (pickedSeat(record)?.candidates || []).find(candidate => candidate.status === "first") || null;
  const percent = probability => (number(probability) == null ? "" : `${Math.round(probability * 100)}%`);

  // Ordered seats for display: picked seat first (if any), then the rest by probability descending,
  // preserving configured order when probabilities tie or are absent.
  function orderedSeats(record) {
    const seats = record?.seats || [];
    const prob = seat => (number(seat?.probability) == null ? -1 : seat.probability);
    return seats
      .map((seat, index) => ({ seat, index, picked: Boolean(record?.picked && seat?.id === record.picked) }))
      .sort((a, b) => Number(b.picked) - Number(a.picked) || prob(b.seat) - prob(a.seat) || a.index - b.index)
      .map(item => item.seat);
  }

  // The seats shown while collapsed, in display order: the picked seat, the next `others` seats,
  // and any further seat that had a candidate skipped.
  function visibleSeats(seats, record, others) {
    let kept = 0;
    return seats.filter(seat => {
      if (record?.picked && seat.id === record.picked) return true;
      if (kept < others) { kept += 1; return true; }
      return (seat.candidates || []).some(candidate => candidate.status === "skipped");
    });
  }

  // A seat's candidates in the order the pick went through them: the ones passed over, the one
  // sent first, then its backups (a seat with random candidates keeps its configured order in
  // the record, which is not the order they were tried in).
  const RANK = { skipped: 0, first: 1, backup: 2 };
  const routeOrder = candidates => [...(candidates || [])].map((candidate, index) => ({ candidate, index }))
    .sort((a, b) => (RANK[a.candidate.status] ?? 3) - (RANK[b.candidate.status] ?? 3) || a.index - b.index)
    .map(item => item.candidate);

  // Rerouted when the picked seat has at least one skipped candidate ordered before its first candidate.
  function rerouted(record) {
    if (record?.outcome !== "picked") return false;
    const candidates = pickedSeat(record)?.candidates || [];
    const first = candidates.findIndex(candidate => candidate.status === "first");
    return first > 0 && candidates.slice(0, first).some(candidate => candidate.status === "skipped");
  }

  // The one line under the stage, like magpie's caption: where the pick went, and around what.
  function caption(record, L, cli) {
    if (record.outcome === "failed") return L("决策模型没有答上来，这次没有选出工位。", "The decision model did not answer; no seat was picked.");
    if (record.outcome === "unavailable") return L("所有工位的候选都用不了，这次没有选出工位。", "No seat had a usable candidate.");
    const first = pickedCandidate(record);
    const skipped = (pickedSeat(record)?.candidates || []).filter(candidate => candidate.status === "skipped").map(candidate => who(candidate, cli));
    const to = first ? who(first, cli) : record.picked;
    return skipped.length
      ? L(`跳过 ${skipped.join("、")}，交给 ${to}。`, `Went around ${skipped.join(", ")} to ${to}.`)
      : L(`交给 ${to}。`, `Went to ${to}.`);
  }

  // "How this one was picked", in order: who asked, what decided, each blocked candidate, then
  // the pick or what went wrong. Kinds: info, skip, pick, fail.
  function steps(record, L, cli, now) {
    const out = [];
    const seats = record.seats || [];
    const access = record.access === "read" ? L("只读", "read-only") : L("可写", "write");
    if (record.host) out.push({ kind: "info", text: L(`${cli(record.host)} 要派一个${access}任务`, `${cli(record.host)} asked for a seat for a ${access} task`) });
    const seat = pickedSeat(record);
    if (record.decider && record.outcome === "picked") {
      const share = percent(seat?.probability);
      out.push({ kind: "info", text: L(`${deciderName(record.decider)} 给 ${seats.length} 个工位打分，${record.picked} 最高${share ? `（${share}）` : ""}`, `${deciderName(record.decider)} scored ${seats.length} seats; ${record.picked} came first${share ? ` (${share})` : ""}`) });
    } else if (record.outcome === "picked") {
      out.push({ kind: "info", text: L(`只看 ${record.picked} 一个工位，没有调用决策模型`, `Only ${record.picked} was in play; no decision model was called`) });
    } else if (record.outcome === "unavailable") {
      out.push({ kind: "info", text: L("没有工位有可用的候选，没有调用决策模型", "No seat had a usable candidate; no decision model was called") });
    }
    const skips = (list, prefix = "") => list.filter(candidate => candidate.status === "skipped")
      .map(candidate => ({ kind: "skip", text: `${prefix}${candidateName(candidate, cli)}${L("：", ": ")}${blockedText(candidate, L, now)}` }));
    if (record.outcome === "picked") {
      const candidates = seat?.candidates || [];
      const first = pickedCandidate(record);
      const backups = candidates.filter(candidate => candidate.status === "backup").length;
      out.push(...skips(candidates));
      const target = first ? candidateName(first, cli) : record.picked;
      out.push({ kind: "pick", text: backups ? L(`先派 ${target}，另有 ${backups} 个备用`, `First ${target}, ${backups} more behind it`) : L(`先派 ${target}`, `First ${target}`) });
    } else if (record.outcome === "unavailable") {
      for (const each of orderedSeats(record)) out.push(...skips(each.candidates || [], `${each.id} · `));
      out.push({ kind: "fail", text: L("没有可用的候选", "No candidate was available") });
    } else {
      out.push({ kind: "fail", text: L(`调用 ${deciderName(record.decider) || L("决策模型", "the decision model")} 失败`, `${deciderName(record.decider) || "The decision model"} call failed`), raw: [record.error?.code, record.error?.message].filter(Boolean).join(": ") || null });
    }
    return out;
  }

  return { stamp, resetText, why, blockedText, who, modelText, candidateName, deciderName, pickedSeat, pickedCandidate, percent, orderedSeats, visibleSeats, routeOrder, rerouted, caption, steps };
})();

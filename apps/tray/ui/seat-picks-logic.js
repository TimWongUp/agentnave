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
    if (candidate?.by === "frozen") return L("已冻结", "frozen");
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
  const named = model => globalThis.AN?.modelName?.(model) ?? model;
  const modelText = candidate => [named(candidate?.model), candidate?.effort].filter(Boolean).join(" · ");
  const candidateName = (candidate, cli) => [who(candidate, cli), modelText(candidate)].filter(Boolean).join(" · ");

  const deciderName = decider => (decider ? named(decider.model) || decider.source || "" : "");
  const pickedSeat = record => (record.picked ? (record.seats || []).find(seat => seat.id === record.picked) || null : null);
  const pickedCandidate = record => (pickedSeat(record)?.candidates || []).find(candidate => candidate.status === "first") || null;
  const percent = probability => (number(probability) == null ? "" : `${Math.round(probability * 100)}%`);

  // A seat's candidates in the order the pick went through them: the ones passed over, the one
  // sent first, then its backups (a seat with random candidates keeps its configured order in
  // the record, which is not the order they were tried in).
  const RANK = { skipped: 0, first: 1, backup: 2 };
  const routeOrder = candidates => [...(candidates || [])].map((candidate, index) => ({ candidate, index }))
    .sort((a, b) => (RANK[a.candidate.status] ?? 3) - (RANK[b.candidate.status] ?? 3) || a.index - b.index)
    .map(item => item.candidate);

  // The one line under the stage, like magpie's caption: what the pick recommended, and around
  // what. A record is only the recommendation (ADR-0153): whether and how it ran is the office's.
  function caption(record, L, cli) {
    if (record.outcome === "failed") return L("决策模型没有答上来，这次没有选出工位。", "The decision model did not answer; no seat was picked.");
    if (record.outcome === "unavailable") return L("所有工位的候选都用不了，这次没有选出工位。", "No seat had a usable candidate.");
    const seat = pickedSeat(record), first = pickedCandidate(record);
    const skipped = (seat?.candidates || []).filter(candidate => candidate.status === "skipped").map(candidate => who(candidate, cli));
    const target = first ? who(first, cli) : record.picked;
    // A specialist is named with where it would run.
    const to = seat?.kind === "specialist" && seat.name ? `${seat.name} · ${target}` : target;
    return skipped.length
      ? L(`跳过 ${skipped.join("、")}，推荐 ${to}。`, `Went around ${skipped.join(", ")}; recommended ${to}.`)
      : L(`推荐 ${to}。`, `Recommended ${to}.`);
  }

  // A running line with no result this long after it was written has ended without one (ADR-0150 §5).
  const STALE_MS = 120e3;
  const live = (record, now = Date.now()) => record?.outcome === "running" && now - (number(record.at) ?? 0) < STALE_MS;
  const ended = (record, now = Date.now()) => record?.outcome === "running" && !live(record, now);

  // The caption while the decision model is still scoring.
  function runningCaption(record, L, cli) {
    const access = record.access === "read" ? L("只读", "read-only") : L("可写", "write");
    const who = record.host ? cli(record.host) : L("主管", "A supervisor");
    const count = (record.seats || []).length;
    const by = deciderName(record.decider) || L("决策模型", "the decision model");
    if (typeof AN !== "undefined" && AN.plural) {
      return AN.plural(count, `${who} 要派一个${access}任务，${by} 正在给 {count} 个工位打分…`, `${who} wants a seat for a ${access} task; ${by} is scoring {count} seat…`, `${who} wants a seat for a ${access} task; ${by} is scoring {count} seats…`);
    }
    return L(`${who} 要派一个${access}任务，${by} 正在给 ${count} 个工位打分…`, count === 1 ? `${who} wants a seat for a ${access} task; ${by} is scoring 1 seat…` : `${who} wants a seat for a ${access} task; ${by} is scoring ${count} seats…`);
  }

  // What the stage shows (ADR-0150 §5): every seat the records of the shown record's mode name
  // (a pick for a named seat lists only that one, so no single record has them all): the seats the
  // shown pick looked at first, so its way stays beside the hub, then the rest in the order of the
  // record that lists the most; each in the state the newest record naming it saw; the
  // shown record's seats as that pick saw them. A block whose reset has passed reads as free,
  // except in a replay of an older pick, which shows that pick as it was.
  function board(records, shown, { replay = false, now = Date.now() } = {}) {
    const list = records || [];
    const mode = shown?.mode || list[0]?.mode || null;
    const same = list.filter(record => record.mode === mode);
    const sources = same.map((record, index) => ({ record, index }))
      .sort((a, b) => (b.record.seats || []).length - (a.record.seats || []).length || a.index - b.index)
      .map(item => item.record);
    if (shown) sources.unshift(shown);
    const order = [];
    for (const record of sources) for (const seat of record.seats || []) if (!order.includes(seat.id)) order.push(seat.id);
    const free = candidate => ({ ...candidate, status: "backup", reason: null, resets_at: null, by: null });
    const seats = order.map(id => {
      const mine = (shown?.seats || []).find(seat => seat.id === id) || null;
      const seat = mine || same.map(record => (record.seats || []).find(each => each.id === id)).find(Boolean);
      const picked = Boolean(mine && shown.outcome === "picked" && shown.picked === id);
      const candidates = (seat.candidates || []).map(candidate => {
        if (candidate.status === "first" && !picked) return { ...candidate, status: "backup" };
        const recovered = candidate.status === "skipped" && number(candidate.resets_at) != null && candidate.resets_at <= now;
        return recovered && !(mine && replay) ? free(candidate) : candidate;
      });
      return { id, name: seat.name || id, kind: seat.kind || null, probability: mine ? seat.probability ?? null : null, candidates, considered: Boolean(mine), picked };
    });
    const bosses = [];
    if (shown?.host) bosses.push(shown.host);
    for (const record of same) if (record.host && !bosses.includes(record.host)) bosses.push(record.host);
    const decider = shown?.decider || same.find(record => record.decider)?.decider || null;
    return { mode, seats, bosses: bosses.slice(0, 3), decider };
  }

  // One row per kind of seat: seats sharing a role name are its difficulty tiers, and every image
  // seat is one of the image row's specialties. The row's share is its seats' together; blocked
  // candidates are listed once however many seats share them.
  const TIERS = { easy: ["简单", "easy"], medium: ["中等", "medium"], hard: ["困难", "hard"] };
  // A seat's label within its row: its tier, an image seat's specialty, else nothing.
  const tier = (seat, L) => {
    const found = /-(easy|medium|hard)$/.exec(seat.id);
    return found ? L(...TIERS[found[1]]) : seat.kind === "image" ? seat.name : "";
  };
  // Records keep a built-in seat's name as it was written, in either language: these are the names
  // of orchestration_roles.json and review_seats.json (with the review slots' earlier Chinese ones).
  // The seat has to be the built-in one as well, by its kind or its id, which a user's own seat can
  // not have; any other name is the user's and stays as it is.
  const ROLES = {
    explorer: ["通用探索", "General exploration"],
    worker: ["通用执行", "General execution"],
  };
  const REVIEWS = {
    "review-main": [["主审", "Primary"], ["主评审", "Primary"]],
    "review-quick": [["快审", "Quick"]],
    "review-verify": [["独立验证", "Verify"], ["复核", "Verify"]],
  };
  function builtin(seat) {
    const group = seat.kind || /^(explorer|worker)-(easy|medium|hard)$/.exec(seat.id)?.[1];
    if (Object.hasOwn(ROLES, group)) return ROLES[group].includes(seat.name) ? ROLES[group] : null;
    const review = Object.hasOwn(REVIEWS, seat.id) ? REVIEWS[seat.id] : [];
    return review.some(names => names.includes(seat.name)) ? review[0] : null;
  }
  const seatName = (seat, L) => { const names = builtin(seat); return names ? L(...names) : seat.name; };
  function groups(seats, L = zh => zh) {
    const out = [];
    for (const seat of seats || []) {
      const image = seat.kind === "image", role = image ? "image" : builtin(seat) || seat.name;
      let group = out.find(each => each.role === role);
      // A user's seat may share a built-in one's name and still be its own row, with a key of its own.
      const key = image ? "image" : seat.name;
      if (!group) out.push(group = { role, key: out.some(each => each.key === key) ? seat.id : key, name: image ? L("生图", "Image") : seatName(seat, L), seats: [] });
      group.seats.push(seat);
    }
    return out.map(group => {
      const shares = group.seats.map(seat => number(seat.probability)).filter(value => value != null);
      const blocked = [];
      for (const seat of group.seats) for (const candidate of seat.candidates || []) {
        if (candidate.status !== "skipped") continue;
        const key = [candidate.provider, candidate.instance, candidate.account, candidate.resets_at, candidate.reason].join("|");
        if (!blocked.some(each => each.key === key)) blocked.push({ key, candidate });
      }
      return {
        ...group,
        picked: group.seats.find(seat => seat.picked) || null,
        considered: group.seats.some(seat => seat.considered),
        stuck: group.seats.every(seat => (seat.candidates || []).length > 0 && seat.candidates.every(candidate => candidate.status === "skipped")),
        probability: shares.length ? shares.reduce((sum, value) => sum + value, 0) : null,
        blocked: blocked.map(each => each.candidate),
      };
    });
  }

  function pickedLabel(record, L = zh => zh) {
    const seat = pickedSeat(record);
    if (!seat) return record?.picked || "";
    const head = seat.kind === "image" ? L("生图", "Image") : seatName(seat, L) || record.picked;
    const sub = tier(seat, L);
    return [head, sub].filter(Boolean).join(" · ");
  }

  return { tier, groups, stamp, resetText, why, blockedText, who, modelText, candidateName, deciderName, pickedSeat, pickedCandidate, pickedLabel, percent, routeOrder, caption, STALE_MS, live, ended, runningCaption, board };
})();

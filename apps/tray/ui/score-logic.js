"use strict";
// Pure helpers of the scoring page: what the result rows say, and the local threshold filter.
// Nothing here touches the page or the network, and nothing is written back to the files.
window.ScoreLogic = (() => {
  const EPS = 1e-9;
  const TOP_SIZES = [5, 10, 20, 50];
  const number = value => (typeof value === "number" && Number.isFinite(value) ? value : null);
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

  // The checks defined in metadata first (when present), then any additional keys seen in rows.
  function checkList(rows, checksMeta) {
    const seen = new Map();
    if (checksMeta && typeof checksMeta === "object") {
      for (const [key, meta] of Object.entries(checksMeta)) {
        if (meta && typeof meta === "object") seen.set(key, { key, type: meta.type || "" });
      }
    }
    for (const row of rows || []) {
      for (const [key, entry] of Object.entries(row.answers || {})) {
        if (!seen.has(key)) seen.set(key, { key, type: entry?.type || "" });
      }
    }
    return [...seen.values()];
  }

  const checkLabel = (key, checksMeta) => checksMeta?.[key]?.label || key || "";

  // The score question the histogram and the ranking use: the one the user picked, else the one
  // the task ranked by, else the only (or first) score question.
  function mainKey(task, checks, picked) {
    const scores = checks.filter(check => check.type === "score").map(check => check.key);
    if (picked && scores.includes(picked)) return picked;
    if (task?.rank_by && scores.includes(task.rank_by)) return task.rank_by;
    return scores[0] || null;
  }

  function scoreOf(row, key, task) {
    if (!key) return null;
    const entry = row.answers?.[key];
    if (entry?.type === "score" && number(entry.score) != null) return entry.score;
    return key === task?.rank_by ? number(row.score) : null;
  }

  // Theoretical levels (0..N-1) from checks metadata `levels`, else inferred from integer
  // probability keys when all observed scores fall within [0, N-1]. Returns null if unknown.
  function theoreticalLevels(rows, key, checksMeta) {
    const metaLevels = checksMeta?.[key]?.levels;
    if (Array.isArray(metaLevels) && metaLevels.length >= 2) {
      return { count: metaLevels.length, labels: metaLevels };
    }
    const keys = new Set();
    for (const row of rows || []) {
      const probs = row.answers?.[key]?.probabilities;
      if (!probs || typeof probs !== "object") continue;
      for (const k of Object.keys(probs)) keys.add(k);
    }
    if (keys.size < 2) return null;
    const ints = [];
    for (const k of keys) {
      if (!/^\d+$/.test(k)) return null;
      ints.push(Number(k));
    }
    const max = Math.max(...ints);
    if (Math.min(...ints) !== 0 || max < 1 || ints.length !== max + 1) return null;
    const values = (rows || []).map(row => scoreOf(row, key, null)).filter(v => v != null);
    if (values.length && (Math.min(...values) < 0 || Math.max(...values) > max)) return null;
    return { count: max + 1, labels: null };
  }

  // One bar per theoretical level 0..N-1; decimal scores count toward the nearest integer level.
  function levelHistogram(values, levelInfo) {
    const count = levelInfo?.count || 0;
    if (count < 2) return null;
    const bins = Array.from({ length: count }, (_, i) => ({
      index: i, lo: i, hi: i, label: levelInfo.labels?.[i] ?? null, count: 0,
    }));
    for (const value of values || []) {
      const bucket = clamp(Math.round(value), 0, count - 1);
      bins[bucket].count++;
    }
    return { mode: "levels", min: 0, max: count - 1, bins };
  }

  // Equal-width bins from the lowest to the highest score; the top bin includes the highest.
  function histogram(values, binCount = 10) {
    if (!values.length) return null;
    const min = Math.min(...values), max = Math.max(...values);
    const count = max === min ? 1 : binCount;
    const width = (max - min) / count;
    const bins = Array.from({ length: count }, (_, i) => ({ lo: min + i * width, hi: min + (i + 1) * width, count: 0 }));
    for (const value of values) bins[count === 1 ? 0 : Math.min(count - 1, Math.floor((value - min) / width))].count++;
    return { mode: "continuous", min, max, bins };
  }

  const sliderStep = (min, max) => Math.max(0.01, Number(((max - min) / 200).toPrecision(1)));
  const passes = (value, threshold) => value != null && value >= threshold - EPS;

  // The ranking view: kept objects with a score at or above the threshold, best first, earlier first on ties.
  function topRows(rows, key, task, threshold, limit) {
    return rows
      .map((row, index) => ({ row, index, value: scoreOf(row, key, task) }))
      .filter(item => item.row.verdict === "keep" && passes(item.value, threshold))
      .sort((a, b) => b.value - a.value || a.index - b.index)
      .slice(0, limit);
  }

  // The ranking sizes on offer: the task's own top_n comes first when it is not one of the usual ones.
  const topChoices = task => (task?.top_n && !TOP_SIZES.includes(task.top_n) ? [task.top_n, ...TOP_SIZES] : TOP_SIZES);

  // How many cells are still to come, and whether they are being scored right now.
  function pending(task, rowCount, skipped) {
    if (!task) return { count: 0, active: false };
    const done = Math.max(task.completed || 0, rowCount + skipped);
    return { count: Math.max(0, (task.total || 0) - done), active: task.status === "running" };
  }

  // Local files show as an icon and their name; a video also plays from the tray's media route.
  const FILE_KINDS = ["image", "audio", "video", "pdf"];
  const isFile = row => FILE_KINDS.includes(row?.object?.kind);
  const mediaUrl = (scoreId, objectId) => `/app/scores/${scoreId}/media/${encodeURIComponent(objectId)}`;
  const baseName = path => String(path || "").split(/[\\/]/).filter(Boolean).pop() || String(path || "");
  const percent = value => (number(value) == null ? "—" : `${Math.round(value * 100)}%`);
  const confidence = value => (number(value) == null ? "" : value <= 1 ? percent(value) : value.toFixed(2));

  const OBJECT_ERRORS = {
    file_error: ["文件读取失败", "Could not read file"],
    network: ["网络连接失败", "Network error"],
    rate_limited: ["触发限流，请稍后再试", "Rate limited"],
    auth: ["密钥认证失败", "Authentication failed"],
    rejected: ["请求被拒绝", "Request rejected"],
    bad_response: ["模型返回格式异常", "Invalid model response"],
    config_error: ["决策模型配置有误", "Decision model configuration error"],
    no_key: ["未配置决策模型密钥", "Missing API key"],
    cancelled: ["任务已取消", "Task cancelled"],
  };

  function formatWhyItem(item, row, checksMeta, L) {
    if (!item || typeof item !== "object") return "";
    const key = item.check;
    if (key == null) {
      const pair = OBJECT_ERRORS[item.code];
      return pair ? L(...pair) : (item.code || L("处理出错", "Error"));
    }
    const meta = checksMeta?.[key] || null;
    const name = checkLabel(key, checksMeta);
    const ans = row?.answers?.[key] || null;
    const min = number(item.min);
    switch (item.code) {
      case "below_min_probability": {
        if (ans?.type === "choice") {
          const chosen = ans.choice;
          const optName = chosen != null ? (meta?.options?.[chosen] || String(chosen)) : "";
          const prob = chosen != null ? number(ans.probabilities?.[chosen]) : null;
          if (optName && prob != null && min != null) {
            return L(`${name}：判为“${optName}”的概率 ${percent(prob)}，低于门槛 ${percent(min)}`,
              `${name}: "${optName}" probability ${percent(prob)}, below ${percent(min)}`);
          }
          if (min != null) return L(`${name}：选中概率低于门槛 ${percent(min)}`, `${name}: probability below ${percent(min)}`);
          return L(`${name}：选中概率低于门槛`, `${name}: probability below threshold`);
        }
        const prob = number(ans?.probability);
        if (prob != null && min != null) {
          return L(`${name}：判为“是”的概率 ${percent(prob)}，低于门槛 ${percent(min)}`,
            `${name}: "Yes" probability ${percent(prob)}, below ${percent(min)}`);
        }
        if (min != null) return L(`${name}：判为“是”的概率低于门槛 ${percent(min)}`, `${name}: "Yes" probability below ${percent(min)}`);
        return L(`${name}：概率低于门槛`, `${name}: probability below threshold`);
      }
      case "below_min_score": {
        const sc = number(ans?.score);
        if (sc != null && min != null) {
          return L(`${name}：得分 ${sc.toFixed(2)}，低于门槛 ${min.toFixed(2)}`,
            `${name}: score ${sc.toFixed(2)}, below ${min.toFixed(2)}`);
        }
        if (min != null) return L(`${name}：得分低于门槛 ${min.toFixed(2)}`, `${name}: score below ${min.toFixed(2)}`);
        return L(`${name}：得分低于门槛`, `${name}: score below threshold`);
      }
      case "low_confidence": {
        const conf = number(ans?.confidence);
        if (conf != null && min != null) {
          return L(`${name}：把握度 ${confidence(conf)}，低于门槛 ${confidence(min)}`,
            `${name}: confidence ${confidence(conf)}, below ${confidence(min)}`);
        }
        if (min != null) return L(`${name}：把握度低于门槛 ${confidence(min)}`, `${name}: confidence below ${confidence(min)}`);
        return L(`${name}：把握度低于门槛`, `${name}: confidence below threshold`);
      }
      case "missing_confidence":
        return min != null
          ? L(`${name}：未返回把握度（门槛 ${confidence(min)}）`, `${name}: confidence missing (minimum ${confidence(min)})`)
          : L(`${name}：未返回把握度`, `${name}: confidence missing`);
      case "choice_not_allowed": {
        const chosen = ans?.choice != null ? (meta?.options?.[ans.choice] || String(ans.choice)) : "";
        return chosen
          ? L(`${name}：判为“${chosen}”，不在允许范围`, `${name}: chose "${chosen}", not allowed`)
          : L(`${name}：所选结果不在允许范围`, `${name}: choice not allowed`);
      }
      case "missing_choice_probability":
        return L(`${name}：缺少所选项的概率`, `${name}: missing probability for chosen option`);
      case "missing_answer":
        return L(`${name}：模型未作答`, `${name}: no answer`);
      case "answer_type_mismatch":
        return L(`${name}：回答格式与题型不符`, `${name}: answer type mismatch`);
      case "provider_error": {
        const ec = item.error_code || ans?.error?.code || "";
        if (ec === "refused") return L(`${name}：模型拒答`, `${name}: model declined`);
        if (ec) {
          const desc = OBJECT_ERRORS[ec] ? L(...OBJECT_ERRORS[ec]) : ec;
          return L(`${name}：打分出错（${desc}）`, `${name}: scoring error (${desc})`);
        }
        return L(`${name}：打分出错`, `${name}: scoring error`);
      }
      default:
        return `${name}：${item.code || ""}`.replace(/：$/, "");
    }
  }

  function formatWhy(row, checksMeta, L = zh => zh) {
    if (!row) return [];
    if (!Array.isArray(row.why)) return Array.isArray(row.reasons) ? row.reasons.slice() : [];
    return row.why.map(item => formatWhyItem(item, row, checksMeta, L)).filter(Boolean);
  }

  function failing(row, key) {
    if (Array.isArray(row?.why)) return row.why.some(item => item?.check === key);
    return (row?.reasons || []).some(reason => reason.startsWith(`${key}:`));
  }

  const reasonOf = (row, checksMeta, L = zh => zh) => formatWhy(row, checksMeta, L)[0] || "";

  // Rows already shown stay; rows of the same task that arrived since are appended.
  const mergeRows = (rows, incoming) => (incoming.length ? rows.concat(incoming) : rows);

  return {
    checkList, checkLabel, mainKey, scoreOf, theoreticalLevels, levelHistogram,
    histogram, sliderStep, clamp, passes, topRows, topChoices, pending,
    isFile, mediaUrl, baseName, formatWhy, failing, reasonOf, percent, confidence, mergeRows,
  };
})();

"use strict";
// Pure helpers of the scoring page: what the result rows say, and the local threshold filter.
// Nothing here touches the page or the network, and nothing is written back to the files.
window.ScoreLogic = (() => {
  const EPS = 1e-9;
  const TOP_SIZES = [5, 10, 20, 50];
  const number = value => (typeof value === "number" && Number.isFinite(value) ? value : null);

  // The checks the rows answered, in the order they first appear.
  function checkList(rows) {
    const seen = new Map();
    for (const row of rows) {
      for (const [key, entry] of Object.entries(row.answers || {})) {
        if (!seen.has(key)) seen.set(key, { key, type: entry?.type || "" });
      }
    }
    return [...seen.values()];
  }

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

  // Equal-width bins from the lowest to the highest score; the top bin includes the highest.
  function histogram(values, binCount = 10) {
    if (!values.length) return null;
    const min = Math.min(...values), max = Math.max(...values);
    const count = max === min ? 1 : binCount;
    const width = (max - min) / count;
    const bins = Array.from({ length: count }, (_, i) => ({ lo: min + i * width, hi: min + (i + 1) * width, count: 0 }));
    for (const value of values) bins[count === 1 ? 0 : Math.min(count - 1, Math.floor((value - min) / width))].count++;
    return { min, max, bins };
  }

  const sliderStep = (min, max) => Math.max(0.01, Number(((max - min) / 200).toPrecision(1)));
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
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
  const failing = (row, key) => (row.reasons || []).some(reason => reason.startsWith(`${key}:`));
  const reasonOf = row => (row.reasons || [])[0] || "";
  const percent = value => (number(value) == null ? "—" : `${Math.round(value * 100)}%`);
  const confidence = value => (number(value) == null ? "" : value <= 1 ? percent(value) : value.toFixed(2));

  // Rows already shown stay; rows of the same task that arrived since are appended.
  const mergeRows = (rows, incoming) => (incoming.length ? rows.concat(incoming) : rows);

  return { checkList, mainKey, scoreOf, histogram, sliderStep, clamp, passes, topRows, topChoices, pending, isFile, mediaUrl, baseName, failing, reasonOf, percent, confidence, mergeRows };
})();

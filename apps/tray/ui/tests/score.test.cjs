const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { createPage, settle } = require("./helpers/dom.cjs");

const source = name => readFileSync(`${__dirname}/../${name}`, "utf8");
const logic = (() => {
  const context = vm.createContext({ window: {} });
  vm.runInContext(source("score-logic.js"), context);
  return context.window.ScoreLogic;
})();

const answers = (score, probability = 0.8) => ({
  relevant: { type: "yes_no", probability, confidence: 0.9 },
  tone: { type: "choice", choice: "casual", probabilities: { formal: 0.1, casual: 0.7, neutral: 0.2 }, confidence: 0.8 },
  quality: { type: "score", score, probabilities: { 0: 0.1, 1: 0.2, 2: 0.7 }, confidence: 0.75 },
});
const row = (id, verdict, score, extra = {}) => ({
  id, verdict, status: "scored", answers: answers(score), reasons: verdict === "drop" ? [`quality: score ${score.toFixed(2)} < 3`] : [],
  object: { kind: "text", text: `object ${id}` }, score, ...extra,
});

test("the main score is the picked one, else the task's, else the first score question", () => {
  const checks = logic.checkList([row("a", "keep", 3)]);
  assert.deepEqual(JSON.parse(JSON.stringify(checks)), [{ key: "relevant", type: "yes_no" }, { key: "tone", type: "choice" }, { key: "quality", type: "score" }]);
  assert.equal(logic.mainKey({ rank_by: "quality" }, checks, null), "quality");
  assert.equal(logic.mainKey({}, checks, null), "quality");
  assert.equal(logic.mainKey({}, checks, "tone"), "quality");
  assert.equal(logic.mainKey({}, [{ key: "relevant", type: "yes_no" }], null), null);
  const two = [{ key: "a", type: "score" }, { key: "b", type: "score" }];
  assert.equal(logic.mainKey({ rank_by: "b" }, two, null), "b");
  assert.equal(logic.mainKey({ rank_by: "b" }, two, "a"), "a");
});

test("a score comes from the answer, or from the row's own score for the ranked question", () => {
  const bare = { answers: {}, score: 2.5 };
  assert.equal(logic.scoreOf(row("a", "keep", 3.25), "quality", {}), 3.25);
  assert.equal(logic.scoreOf(bare, "quality", { rank_by: "quality" }), 2.5);
  assert.equal(logic.scoreOf(bare, "quality", {}), null);
  assert.equal(logic.scoreOf({ answers: { quality: { type: "score", error: { code: "x" } } } }, "quality", {}), null);
});

test("the histogram has equal bins from the lowest to the highest score", () => {
  const hist = logic.histogram([0, 1, 2, 3, 4, 4]);
  assert.equal(hist.bins.length, 10);
  assert.equal(hist.bins.reduce((sum, bin) => sum + bin.count, 0), 6);
  assert.equal(hist.bins[9].count, 2); // the highest score is in the last bin
  assert.equal(hist.bins[0].count, 1);
  assert.equal(logic.histogram([2, 2, 2]).bins.length, 1);
  assert.equal(logic.histogram([]), null);
});

test("the ranking keeps only kept objects at or above the threshold, best first", () => {
  const rows = [row("a", "keep", 3), row("b", "drop", 4), row("c", "keep", 3.5), row("d", "keep", 3), row("e", "review", 4)];
  const ids = threshold => logic.topRows(rows, "quality", {}, threshold, 10).map(item => item.row.id);
  assert.deepEqual(ids(0), ["c", "a", "d"]);
  assert.deepEqual(ids(3.2), ["c"]);
  assert.deepEqual(logic.topRows(rows, "quality", {}, 0, 2).map(item => item.row.id), ["c", "a"]);
});

test("the cells still to come are those the task has not recorded, scored right now only while it runs", () => {
  assert.deepEqual({ ...logic.pending({ total: 10, completed: 4, status: "running" }, 4, 0) }, { count: 6, active: true });
  assert.deepEqual({ ...logic.pending({ total: 10, completed: 4, status: "interrupted" }, 4, 0) }, { count: 6, active: false });
  assert.equal(logic.pending({ total: 10, completed: 9, status: "finished" }, 7, 2).count, 1);
});

// ---- the page ---------------------------------------------------------------------------
const task = (id, over = {}) => ({
  score_id: id, status: "finished", source: { provider: "gemini", model: "gemini-x" }, total: 4, completed: 4,
  counts: { keep: 2, drop: 1, review: 1 }, errors: 1, created_at: "2026-12-10T08:00:00.000Z", updated_at: "2026-12-10T08:01:00.000Z",
  rank_by: "quality", elapsed_ms: 83000, ...over,
});
const finishedRows = () => [
  row("1", "keep", 3.5),
  row("2", "drop", 1, { reasons: ["quality: score 1.00 < 3"] }),
  row("3", "keep", 3),
  { id: "4", verdict: "review", status: "error", answers: { relevant: { type: "yes_no", error: { code: "refused", message: "declined" } } }, reasons: ["relevant: refused: declined"], object: { kind: "image", path: "photos/trip/IMG_2041.jpg" } },
];

function mount({ tasks, details, language = false, routes = {} }) {
  const log = [], timers = [];
  const page = createPage({
    "/app/scores": () => { log.push("list"); return { tasks: tasks() }; },
    ...Object.fromEntries(Object.keys(details()).map(id => [`/app/scores/${id}`, (_, url) => {
      const from = Number(new URL(url, "http://x").searchParams.get("from") || 0);
      log.push(`${id}?from=${from}`);
      const { task: doc, rows } = details()[id];
      return { task: doc, rows: rows.slice(from), next: rows.length, more: false, skipped: 0, truncated: false };
    }])),
    ...routes,
  }, { setTimeout: fn => timers.push(fn), clearTimeout() {}, CustomEvent });
  const events = new EventTarget();
  page.context.window.addEventListener = events.addEventListener.bind(events);
  page.context.window.dispatchEvent = events.dispatchEvent.bind(events);
  page.context.AN.setExtensions({ score: true });
  page.add("div", { id: "s-head" });
  page.add("div", { id: "s-body" });
  if (language) page.document.documentElement.lang = "en";
  for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
  const next = async () => { timers.shift()(); await settle(); };
  return { ...page, log, timers, next };
}
const cells = page => page.document.querySelectorAll(".s-grid .s-cell");

test("without tasks the page says so and shows nothing else", async () => {
  const p = mount({ tasks: () => [], details: () => ({}) });
  await settle();
  assert.equal(p.document.querySelector(".s-empty").hidden, false);
  assert.match(p.document.querySelector(".s-empty").textContent, /还没有打分任务/);
  assert.equal(p.document.querySelector(".s-content").hidden, true);
});

test("a finished task shows each object in its own state, the source and the checks", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: finishedRows() } }) });
  await settle();
  const states = cells(p).map(cell => cell.getAttribute("data-v"));
  assert.deepEqual(states, ["keep", "drop", "keep", "review"]);
  assert.match(p.document.querySelector(".s-source").textContent, /gemini · Gemini X/);
  assert.match(cells(p)[1].textContent, /quality: score 1.00 < 3/); // the reason a dropped object shows
  assert.match(cells(p)[3].textContent, /IMG_2041\.jpg/); // an image shows its file name, no thumbnail
  assert.equal(p.document.querySelectorAll("img").length, 0);
  assert.equal(p.document.querySelector(".s-status").getAttribute("data-status"), "finished");
  // The newest row is open: its checks show the yes/no, choice and score answers.
  const detail = p.document.querySelector(".s-detail");
  assert.equal(detail.querySelectorAll(".s-check").length, 1);
  cells(p)[0].emit("click");
  const open = p.document.querySelector(".s-detail");
  assert.deepEqual(open.querySelectorAll(".s-check").map(item => item.getAttribute("data-type")), ["yes_no", "choice", "score"]);
  assert.match(open.textContent, /是 80%/);
  assert.match(open.textContent, /casual/);
  assert.equal(open.querySelector('[data-type="score"] .s-check-val').textContent, "3.5");
  assert.equal(open.querySelectorAll(".s-conf").length, 0); // hidden unless rule or review requires it
  assert.equal(open.querySelectorAll("details.s-more").length, 2); // choice + score breakdowns collapsed by default
  assert.equal(p.document.querySelectorAll(".s-check-error").length, 0);
  cells(p)[3].emit("click");
  assert.match(p.document.querySelector(".s-detail").textContent, /refused/);
});

test("the verdict filter and the ranking view only choose what is drawn", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: finishedRows() } }) });
  await settle();
  const pickFilter = value => p.document.querySelector(`.s-seg[aria-label="按结果筛选"] button[data-value="${value}"]`).emit("click");
  pickFilter("drop");
  assert.deepEqual(cells(p).map(cell => cell.getAttribute("data-v")), ["drop"]);
  pickFilter("all");
  assert.equal(cells(p).length, 4);
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  const ranks = () => p.document.querySelectorAll(".s-top .s-rank").map(item => item.textContent);
  assert.equal(ranks().length, 2);
  assert.match(ranks()[0], /object 1/); // 3.5 before 3
  assert.equal(p.document.querySelector(".s-grid").hidden, true);
  assert.deepEqual(p.log.filter(entry => entry !== "list"), ["score-bbbbbbbbbbbb?from=0"]);
});

test("moving the threshold dims objects below it and the ranking follows, without any request", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: finishedRows() } }) });
  await settle();
  const requests = p.log.length;
  const slider = p.document.querySelector(".s-slider");
  assert.equal(slider.getAttribute("min"), "1");
  assert.equal(slider.getAttribute("max"), "3.5");
  assert.equal(cells(p).filter(cell => cell.classList.contains("dim")).length, 0);
  slider.value = "3.2";
  slider.emit("input");
  assert.deepEqual(cells(p).map(cell => cell.classList.contains("dim")), [false, true, true, true]);
  assert.match(p.document.querySelector(".s-readout").textContent, /1\/3.*3\.20/);
  assert.deepEqual(p.document.querySelectorAll(".s-bar").map(bar => bar.getAttribute("data-above")).filter(flag => flag === "1").length > 0, true);
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  assert.equal(p.document.querySelectorAll(".s-top .s-rank").length, 1);
  assert.equal(p.log.length, requests);
  assert.deepEqual(p.requests.filter(request => request.method !== "GET"), []);
});

test("a running task is polled for new rows only, and stops being polled once it ends", async () => {
  let doc = task("score-aaaaaaaaaaaa", { status: "running", total: 5, completed: 2, counts: { keep: 1, drop: 1, review: 0 }, elapsed_ms: undefined });
  let rows = finishedRows().slice(0, 2);
  const p = mount({ tasks: () => [doc], details: () => ({ "score-aaaaaaaaaaaa": { task: doc, rows } }) });
  await settle();
  const first = cells(p).slice(0, 2);
  assert.deepEqual(cells(p).map(cell => cell.getAttribute("data-v")), ["keep", "drop", "pending", "pending", "pending"]);
  assert.equal(p.document.querySelector(".s-status").getAttribute("data-status"), "running");
  rows = finishedRows().slice(0, 3);
  doc = { ...doc, completed: 3, counts: { keep: 2, drop: 1, review: 0 } };
  await p.next();
  assert.equal(p.log.at(-1), "score-aaaaaaaaaaaa?from=2");
  assert.deepEqual(cells(p).map(cell => cell.getAttribute("data-v")), ["keep", "drop", "keep", "pending", "pending"]);
  assert.ok(first.every((cell, index) => cells(p)[index] === cell), "rows already drawn are kept");
  // The task ends: one last read, then no more reads of it.
  rows = finishedRows().slice(0, 3);
  doc = { ...doc, status: "cancelled", total: 5, completed: 3 };
  await p.next();
  assert.deepEqual(cells(p).map(cell => cell.getAttribute("data-v")), ["keep", "drop", "keep", "unfinished", "unfinished"]);
  const reads = p.log.filter(entry => entry.startsWith("score-")).length;
  await p.next(); await p.next();
  assert.equal(p.log.filter(entry => entry.startsWith("score-")).length, reads);
});

test("choosing another task loads it from the start", async () => {
  const one = task("score-bbbbbbbbbbbb"), two = task("score-cccccccccccc", { created_at: "2026-12-09T08:00:00.000Z", source: { provider: "openai", model: "gpt-x" } });
  const p = mount({
    tasks: () => [one, two],
    details: () => ({ "score-bbbbbbbbbbbb": { task: one, rows: finishedRows() }, "score-cccccccccccc": { task: two, rows: finishedRows().slice(0, 2) } }),
  });
  await settle();
  assert.equal(cells(p).length, 4);
  const select = p.document.querySelector(".s-task");
  assert.equal(select.children.length, 2);
  select.value = "score-cccccccccccc";
  select.emit("change");
  await settle();
  assert.equal(cells(p).length, 2);
  assert.match(p.document.querySelector(".s-source").textContent, /openai · GPT-X/);
  assert.ok(p.log.includes("score-cccccccccccc?from=0"));
});

test("a task without any score question has no distribution", async () => {
  const doc = task("score-bbbbbbbbbbbb", { rank_by: undefined });
  const rows = [{ id: "1", verdict: "keep", status: "scored", reasons: [], object: { kind: "text", text: "x" }, answers: { relevant: { type: "yes_no", probability: 0.9 } } }];
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows } }) });
  await settle();
  assert.equal(p.document.querySelector(".s-dist").hidden, true);
  assert.equal(cells(p).length, 1);
});

test("the preview mock draws a running, three finished and an interrupted task, and an empty list", async () => {
  const open = (scores) => {
    const timers = [];
    const page = createPage({}, {
      setTimeout: fn => timers.push(fn), clearTimeout() {},
      Response: class { constructor(body, init = {}) { this.body = body; this.status = init.status || 200; this.ok = this.status < 400; } async json() { return JSON.parse(this.body); } },
      location: { href: "http://x/preview.html?mock", search: `?mock&scores=${scores}`, pathname: "/preview.html", protocol: "http:", hash: "", hostname: "x" },
    });
    page.context.window.fetch = page.context.fetch;
    page.context.window.location = page.context.location;
    vm.runInContext(source("mock.js"), page.context);
    page.context.fetch = page.context.window.fetch;
    page.context.AN.extensions = () => ({ score: true });
    page.add("div", { id: "s-head" });
    page.add("div", { id: "s-body" });
    for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
    return page;
  };
  const empty = open("empty");
  await settle();
  assert.equal(empty.document.querySelector(".s-empty").hidden, false);

  const p = open("");
  await settle();
  const select = p.document.querySelector(".s-task");
  assert.equal(select.children.length, 6);
  const states = () => {
    const seen = new Set(cells(p).map(cell => cell.getAttribute("data-v")));
    return [...seen].sort();
  };
  for (const [id, expected] of [
    ["score-bbbbbbbbbbbb", ["drop", "keep", "review"]],
    ["score-cccccccccccc", ["drop", "keep", "review"]],
    ["score-dddddddddddd", ["drop", "keep", "review", "unfinished"]],
  ]) {
    select.value = id;
    select.emit("change");
    await settle();
    assert.deepEqual(states(), expected, id);
    assert.equal(p.document.querySelector(".s-dist").hidden, false, id);
  }
  // score-bbbbbbbbbbbb has title, checks and why; score-dddddddddddd is a legacy task without them.
  select.value = "score-bbbbbbbbbbbb";
  select.emit("change");
  await settle();
  assert.equal(p.document.querySelector(".s-title").textContent, "产品评论质量分级");
  assert.equal(p.document.querySelector(".s-slider").getAttribute("min"), "0");
  assert.equal(p.document.querySelector(".s-slider").getAttribute("max"), "4");
  assert.equal(p.document.querySelector(".s-slider").value, "1.5");
  select.value = "score-dddddddddddd";
  select.emit("change");
  await settle();
  assert.match(p.document.querySelector(".s-title").textContent, /\d+-\d+ \d+:\d+ · Gemini Decision 1/);
  // An image object shows its file name.
  select.value = "score-cccccccccccc";
  select.emit("change");
  await settle();
  assert.match(cells(p)[0].textContent, /IMG_2040\.jpg/);
  // Video, audio and PDF show their file names too; the preview cannot play the video.
  select.value = "score-ffffffffffff";
  select.emit("change");
  await settle();
  assert.deepEqual(cells(p).slice(0, 3).map(cell => cell.querySelector(".s-cell-name").textContent), ["launch-teaser.mp4", "episode-12.mp3", "design-spec.pdf"]);
  cells(p)[0].emit("click");
  const video = p.document.querySelector(".s-detail video");
  assert.equal(video.getAttribute("src"), "/app/scores/score-ffffffffffff/media/1");
  video.emit("error");
  await settle();
  assert.equal(p.document.querySelector(".s-media-note").textContent, "无法播放");
});

test("a scored cell places its score badge in the top meta row clear of the body, and review has solid border", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const rows = [...finishedRows(), { ...row("5", "keep", 2.94), object: { kind: "image", path: "a/b.png" } }, { ...row("6", "keep", 2), answers: {}, score: undefined }];
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows } }) });
  await settle();
  for (const cell of cells(p)) {
    const top = cell.querySelector(".s-cell-top");
    const body = cell.querySelector(".s-cell-body");
    const badge = cell.querySelector(".s-pill");
    assert.ok(top && body, cell.textContent);
    assert.ok(cell.children.indexOf(top) < cell.children.indexOf(body));
    if (badge) assert.ok(top.children.includes(badge));
  }
  assert.ok(cells(p).filter(cell => cell.querySelector(".s-pill")).length >= 3);
  const css = source("score.css");
  assert.doesNotMatch(css, /\.s-pill\s*\{[^}]*position:\s*absolute/);
  assert.match(css, /\.s-cell\[data-v="review"\]\s*\{[^}]*border-style:\s*solid/);
});

test("the ranking sizes include the task's own top_n and start on it", async () => {
  const doc = task("score-bbbbbbbbbbbb", { top_n: 3 });
  const rows = [1, 2, 3, 4, 5].map(n => row(String(n), "keep", 2 + n / 10));
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows } }) });
  await settle();
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  const sizes = () => p.document.querySelectorAll('.s-seg[aria-label="名次数量"] button');
  assert.deepEqual(sizes().map(button => button.getAttribute("data-value")), ["3", "5", "10", "20", "50"]);
  assert.deepEqual(sizes().filter(button => button.getAttribute("aria-checked") === "true").map(button => button.getAttribute("data-value")), ["3"]);
  assert.equal(p.document.querySelectorAll(".s-top .s-rank").length, 3);
  const requests = p.log.length;
  sizes()[1].emit("click");
  assert.equal(p.document.querySelectorAll(".s-top .s-rank").length, 5);
  assert.deepEqual(sizes().filter(button => button.getAttribute("aria-checked") === "true").map(button => button.getAttribute("data-value")), ["5"]);
  assert.equal(p.log.length, requests);
  // A usual top_n adds nothing.
  assert.deepEqual([...logic.topChoices({ top_n: 10 })], [5, 10, 20, 50]);
  assert.deepEqual([...logic.topChoices({})], [5, 10, 20, 50]);
});

test("switching tasks by itself redraws with the new task's questions, though both have as many rows", async () => {
  const quality = rows => rows.map(r => r);
  const mk = (id, key, created, scores) => ({
    doc: task(id, { created_at: created, rank_by: key, total: 2, completed: 2, counts: { keep: 2, drop: 0, review: 0 } }),
    rows: scores.map((score, index) => ({ id: String(index), verdict: "keep", status: "scored", reasons: [], object: { kind: "text", text: `${key} ${index}` }, answers: { [key]: { type: "score", score, probabilities: {} } }, score })),
  });
  const a = mk("score-aaaaaaaaaaaa", "quality", "2026-12-10T08:00:00.000Z", [1, 2]);
  const b = mk("score-bbbbbbbbbbbb", "depth", "2026-12-10T09:00:00.000Z", [8, 9]);
  let tasks = [a.doc];
  const p = mount({ tasks: () => tasks, details: () => ({ [a.doc.score_id]: { task: a.doc, rows: quality(a.rows) }, [b.doc.score_id]: { task: b.doc, rows: b.rows } }) });
  await settle();
  assert.equal(p.document.querySelector(".s-main-label").textContent, "quality");
  tasks = [b.doc, a.doc];
  for (let i = 0; i < 5; i++) await p.next();
  assert.equal(p.document.querySelector(".s-main-label").textContent, "depth");
  assert.deepEqual(cells(p).map(cell => cell.querySelector(".s-pill").textContent), ["8", "9"]);
  assert.equal(p.document.querySelector(".s-slider").getAttribute("max"), "9");
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  assert.deepEqual(p.document.querySelectorAll(".s-top .s-pill").map(pill => pill.textContent), ["9", "8"]);
});

test("a read that does not move on is not repeated at once", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  let reads = 0;
  const page = createPage({
    "/app/scores": { tasks: [doc] },
    "/app/scores/score-bbbbbbbbbbbb": () => { reads++; return { task: doc, rows: [], next: 0, more: true, skipped: 0, truncated: false }; },
  }, { setTimeout: () => 1, clearTimeout() {} });
  page.context.AN.extensions = () => ({ score: true });
  page.add("div", { id: "s-head" });
  page.add("div", { id: "s-body" });
  for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
  await settle();
  assert.equal(reads, 1);
});

// ---- audio, video and PDF objects -------------------------------------------------------
const fileRows = () => [
  row("v 1/片", "keep", 3.5, { object: { kind: "video", path: "clips/a/teaser.mp4" } }),
  row("a", "keep", 3, { object: { kind: "audio", path: "talks/ep12.mp3" } }),
  row("p", "keep", 2.5, { object: { kind: "pdf", path: "docs\\spec.pdf" } }),
  row("t", "keep", 2, { object: { kind: "text", text: "plain" } }),
];

test("audio, video and PDF objects show an icon and their file name in the grid, ranking and detail", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: fileRows() } }) });
  await settle();
  const names = cells(p).slice(0, 3).map(cell => cell.querySelector(".s-cell-name").textContent);
  assert.deepEqual(names, ["teaser.mp4", "ep12.mp3", "spec.pdf"]);
  assert.ok(cells(p).slice(0, 3).every(cell => cell.querySelector("svg.s-icon")));
  assert.equal(cells(p)[3].querySelector("svg"), null);
  cells(p)[1].emit("click");
  const detail = p.document.querySelector(".s-detail");
  assert.match(detail.querySelector(".s-obj").textContent, /talks\/ep12\.mp3/);
  assert.ok(detail.querySelector(".s-obj svg.s-icon"));
  assert.equal(detail.querySelector("video"), null); // only a video plays
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  const ranks = p.document.querySelectorAll(".s-top .s-rank-text").map(item => item.textContent);
  assert.deepEqual(ranks, ["teaser.mp4", "ep12.mp3", "spec.pdf", "plain"]);
});

test("a video plays from its encoded media route and stops loading when another object opens", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: fileRows() } }) });
  await settle();
  cells(p)[0].emit("click");
  const video = p.document.querySelector(".s-detail video");
  assert.equal(video.getAttribute("src"), "/app/scores/score-bbbbbbbbbbbb/media/v%201%2F%E7%89%87");
  assert.equal(video.getAttribute("preload"), "metadata");
  assert.ok(video.hasAttribute("controls"));
  // The player sits above the per-check bars.
  const kids = p.document.querySelector(".s-detail").childNodes;
  assert.ok(kids.indexOf(video) < kids.indexOf(p.document.querySelector(".s-checks")));
  cells(p)[1].emit("click");
  assert.equal(video.hasAttribute("src"), false);
  assert.equal(p.document.querySelector(".s-detail video"), null);
});

test("a late task list cannot start a detail read after scoring is turned off", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ [doc.score_id]: { task: doc, rows: [] } }) });
  p.context.AN.setExtensions({ score: false });
  await settle();
  assert.deepEqual(p.log, ["list"]);
  assert.equal(p.document.title, "选位 · AgentNave");
});

test("turning off scoring immediately releases an open video and stops score requests", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ [doc.score_id]: { task: doc, rows: fileRows() } }) });
  await settle();
  cells(p)[0].emit("click");
  const video = p.document.querySelector(".s-detail video");
  assert.ok(video.hasAttribute("src"));
  p.log.length = 0;
  p.context.AN.setExtensions({ score: false });
  assert.equal(video.hasAttribute("src"), false);
  await p.next();
  assert.deepEqual(p.log, []);
});

test("a video opened before a trip to the seat-pick view plays again on return", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const p = mount({ tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: fileRows() } }) });
  await settle();
  cells(p)[0].emit("click");
  p.document.querySelector('.s-views button[data-value="picks"]').emit("click");
  await settle();
  p.document.querySelector('.s-views button[data-value="score"]').emit("click");
  await settle();
  assert.equal(p.document.querySelector(".s-detail video").getAttribute("src"), "/app/scores/score-bbbbbbbbbbbb/media/v%201%2F%E7%89%87");
});

test("a video that fails to load says the file changed on 409, and cannot play otherwise", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  const media = "/app/scores/score-bbbbbbbbbbbb/media/v%201%2F%E7%89%87";
  let refusal = 409;
  const p = mount({
    tasks: () => [doc], details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: fileRows() } }),
    routes: { [media]: () => { throw { status: refusal, error: "x" }; } },
  });
  await settle();
  cells(p)[0].emit("click");
  p.document.querySelector(".s-detail video").emit("error");
  await settle();
  assert.equal(p.document.querySelector(".s-detail video"), null);
  assert.equal(p.document.querySelector(".s-media-note").textContent, "文件已变动");
  refusal = 404;
  cells(p)[1].emit("click");
  cells(p)[0].emit("click");
  p.document.querySelector(".s-detail video").emit("error");
  await settle();
  assert.equal(p.document.querySelector(".s-media-note").textContent, "无法播放");
});

test("the media route encodes the object id", () => {
  assert.equal(logic.mediaUrl("score-0123456789ab", "a/b c?#%"), "/app/scores/score-0123456789ab/media/a%2Fb%20c%3F%23%25");
  assert.equal(logic.isFile({ object: { kind: "pdf" } }), true);
  assert.equal(logic.isFile({ object: { kind: "text" } }), false);
});

test("a video stops loading when its task disappears from the list", async () => {
  const doc = task("score-bbbbbbbbbbbb");
  let tasks = [doc];
  const p = mount({ tasks: () => tasks, details: () => ({ "score-bbbbbbbbbbbb": { task: doc, rows: fileRows() } }) });
  await settle();
  cells(p)[0].emit("click");
  const video = p.document.querySelector(".s-detail video");
  assert.ok(video.hasAttribute("src"));
  tasks = [];
  for (let i = 0; i < 5; i++) await p.next();
  assert.equal(p.document.querySelector(".s-content").hidden, true);
  assert.equal(video.hasAttribute("src"), false);
});

test("formatWhy translates all why codes with checks metadata and falls back to reasons for legacy rows", () => {
  const zh = (z, _e) => z;
  const en = (_z, e) => e;
  const checks = {
    feas: { type: "yes_no", label: "上手可行性", rule: { min_probability: 0.55 } },
    kind: { type: "choice", label: "类型", options: { a: "教程", other: "其他" }, rule: { allowed: ["a"] } },
    imp: { type: "score", label: "综合重要度", levels: ["低", "中", "高"], rule: { min_score: 1.5, min_confidence: 0.5 } },
  };
  const r = {
    answers: {
      feas: { type: "yes_no", probability: 0.03, confidence: 0.9 },
      kind: { type: "choice", choice: "other", probabilities: { a: 0.2, other: 0.8 }, confidence: 0.7 },
      imp: { type: "score", score: 1.2, probabilities: { 0: 0.1, 1: 0.6, 2: 0.3 }, confidence: 0.45 },
    },
    why: [
      { check: "feas", code: "below_min_probability", min: 0.55 },
      { check: "imp", code: "below_min_score", min: 1.5 },
      { check: "imp", code: "low_confidence", min: 0.5 },
      { check: "kind", code: "choice_not_allowed", allowed: ["a"] },
      { check: "kind", code: "missing_choice_probability" },
      { check: "feas", code: "missing_confidence", min: 0.5 },
      { check: "feas", code: "missing_answer" },
      { check: "feas", code: "answer_type_mismatch" },
      { check: "kind", code: "provider_error", error_code: "refused" },
      { check: null, code: "network" },
    ],
  };
  assert.deepEqual([...logic.formatWhy(r, checks, zh)], [
    "上手可行性：判为“是”的概率 3%，低于门槛 55%",
    "综合重要度：得分 1.20，低于门槛 1.50",
    "综合重要度：把握度 45%，低于门槛 50%",
    "类型：判为“其他”，不在允许范围",
    "类型：缺少所选项的概率",
    "上手可行性：未返回把握度（门槛 50%）",
    "上手可行性：模型未作答",
    "上手可行性：回答格式与题型不符",
    "类型：模型拒答",
    "网络连接失败",
  ]);
  assert.deepEqual([...logic.formatWhy(r, checks, en)], [
    '上手可行性: "Yes" probability 3%, below 55%',
    "综合重要度: score 1.20, below 1.50",
    "综合重要度: confidence 45%, below 50%",
    '类型: chose "其他", not allowed',
    "类型: missing probability for chosen option",
    "上手可行性: confidence missing (minimum 50%)",
    "上手可行性: no answer",
    "上手可行性: answer type mismatch",
    "类型: model declined",
    "Network error",
  ]);
  assert.equal(logic.failing(r, "imp"), true);
  assert.equal(logic.failing(r, "unknown"), false);
  // keep row with empty why
  assert.deepEqual([...logic.formatWhy({ why: [] }, checks, zh)], []);
  // legacy row without why
  const legacy = { reasons: ["imp: score 1.20 < 1.50"] };
  assert.deepEqual([...logic.formatWhy(legacy, checks, zh)], ["imp: score 1.20 < 1.50"]);
  assert.equal(logic.failing(legacy, "imp"), true);
  assert.equal(logic.failing(legacy, "feas"), false);
});

test("title, checks metadata from from=0, two-line options, theoretical levels and rule.min_score default work end-to-end", async () => {
  const checks = {
    feas: { type: "yes_no", label: "上手可行性", instructions: "是否容易上手", rule: { min_probability: 0.55 } },
    kind: { type: "choice", label: "表达类型", options: { a: "教程", other: "其他" }, rule: { allowed: ["a"] } },
    imp: { type: "score", label: "综合重要度", instructions: "0 到 4 分", levels: ["极低", "较弱", "一般", "较高", "极佳"], rule: { min_score: 1.5, min_confidence: 0.5 } },
  };
  let doc = task("score-111111111111", { title: "教程质量初筛", status: "running", total: 3, completed: 2, rank_by: "imp", top_n: 5, elapsed_ms: undefined });
  const makeRow = (id, verdict, score, conf, extra = {}) => ({
    id, verdict, status: "scored", object: { kind: "text", text: `obj ${id}` }, score,
    answers: {
      feas: { type: "yes_no", probability: 0.85, confidence: 0.9 },
      kind: { type: "choice", choice: "a", probabilities: { a: 0.9, other: 0.1 }, confidence: 0.85 },
      imp: { type: "score", score, probabilities: { 0: 0.05, 1: 0.15, 2: 0.5, 3: 0.2, 4: 0.1 }, confidence: conf },
    },
    reasons: [],
    why: [],
    ...extra,
  });
  let rows = [
    makeRow("1", "keep", 2.4, 0.8),
    makeRow("2", "drop", 1.2, 0.7, { why: [{ check: "imp", code: "below_min_score", min: 1.5 }] }),
  ];
  const p = mount({
    tasks: () => [doc],
    details: () => ({ "score-111111111111": { task: doc, rows } }),
    routes: {
      "/app/scores/score-111111111111": (_, url) => {
        const from = Number(new URL(url, "http://x").searchParams.get("from") || 0);
        p.log.push(`score-111111111111?from=${from}`);
        return { task: doc, rows: rows.slice(from), next: rows.length, more: false, skipped: 0, truncated: false, ...(from === 0 ? { checks } : {}) };
      },
    },
  });
  await settle();

  // Header shows title, dropdown uses title, and no redundant source chip capsule.
  assert.equal(p.document.querySelector(".s-title").textContent, "教程质量初筛");
  assert.match(p.document.querySelector(".s-task option").textContent, /^教程质量初筛 · .* · 2\/3 · 进行中$/);
  assert.equal(p.document.querySelector(".s-chip"), null);
  assert.equal(p.document.querySelector(".s-source").textContent, "gemini · Gemini X");
  assert.equal(p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').textContent, "排行");

  // Theoretical levels histogram (0..4) starts at rule.min_score = 1.50.
  assert.equal(p.document.querySelector(".s-main-label").textContent, "综合重要度");
  const slider = p.document.querySelector(".s-slider");
  assert.equal(slider.getAttribute("min"), "0");
  assert.equal(slider.getAttribute("max"), "4");
  assert.equal(slider.value, "1.5");
  assert.equal(p.document.querySelector(".s-readout").textContent, "达标 1/2 条（≥ 1.50 分）");
  const bars = p.document.querySelectorAll(".s-hist .s-bar");
  assert.equal(bars.length, 5);
  assert.equal(bars[1].getAttribute("data-above"), "0");
  assert.equal(bars[2].getAttribute("data-above"), "1");
  const cut = p.document.querySelector(".s-hist .s-cut");
  const slot = (320 - 38 - 10) / 5;
  assert.equal(Number(cut.getAttribute("x1")), 38 + (1.5 + 0.5) * slot);
  assert.deepEqual(p.document.querySelectorAll(".s-hist .s-axis-desc").map(n => n.textContent), ["极低", "较弱", "一般", "较高", "极佳"]);

  // Drop cell shows translated human reason.
  assert.equal(cells(p)[1].querySelector(".s-cell-reason").textContent, "综合重要度：得分 1.20，低于门槛 1.50");

  // Detail panel shows check label, instructions tooltip, 是 85%, requirement chips, collapsed breakdowns, and focused-only confidence.
  const detail = p.document.querySelector(".s-detail");
  assert.deepEqual(detail.querySelectorAll(".s-check-key").map(n => n.textContent), ["上手可行性", "表达类型", "综合重要度"]);
  assert.equal(detail.querySelectorAll(".s-check-key")[0].getAttribute("title"), "是否容易上手");
  assert.equal(detail.querySelector('[data-type="yes_no"] .s-check-val').textContent, "是 85%");
  assert.equal(detail.querySelector('[data-type="yes_no"] .s-req').textContent, "需 ≥ 55%");
  assert.ok(detail.querySelector('[data-type="yes_no"] .s-mark'));
  assert.equal(detail.querySelector('[data-type="choice"] .s-check-val').textContent, "教程 · 90%");
  assert.equal(detail.querySelector('[data-type="score"] .s-check-val').textContent, "1.2 / 4 分");
  assert.equal(detail.querySelector('[data-type="score"] .s-req').textContent, "需 ≥ 1.5");
  assert.ok(detail.querySelector('[data-type="score"] .s-mark'));
  assert.deepEqual(detail.querySelectorAll('[data-type="choice"] .s-opt-label').map(n => n.textContent), ["教程", "其他"]);
  assert.ok(detail.querySelectorAll('[data-type="score"] .s-opt-label')[0].textContent.includes("0 · 极低"));
  assert.equal(detail.querySelector('[data-type="yes_no"] .s-conf'), null);
  assert.ok(detail.querySelector('[data-type="score"] .s-conf').classList.contains("focus"));
  assert.equal(detail.querySelectorAll("details.s-more").length, 2);

  // Incremental poll (from > 0) omits checks from response, yet page retains cached checks metadata.
  rows = [...rows, makeRow("3", "review", 2.0, 0.42, { why: [{ check: "imp", code: "low_confidence", min: 0.5 }] })];
  doc = { ...doc, status: "finished", completed: 3, counts: { keep: 1, drop: 1, review: 1 }, elapsed_ms: 4000 };
  await p.next();
  assert.equal(cells(p)[2].querySelector(".s-cell-reason").textContent, "综合重要度：把握度 42%，低于门槛 50%");
  assert.equal(p.document.querySelector(".s-readout").textContent, "达标 2/3 条（≥ 1.50 分）");

  // Top view buttons show 前 5 / 前 10 / 前 20 / 前 50.
  p.document.querySelector('.s-seg[aria-label="视图"] button[data-value="top"]').emit("click");
  assert.deepEqual(p.document.querySelectorAll('.s-seg[aria-label="名次数量"] button').map(b => b.textContent), ["前 5", "前 10", "前 20", "前 50"]);
});

test("a long description replaces the choice key, with or without a probability", async () => {
  const description = "栏目说明".repeat(50);
  const checks = { tone: { type: "choice", label: "栏目归属", options: { casual: description }, rule: { min_probability: 0.6 } } };
  const answer = { type: "choice", choice: "casual", probabilities: { casual: 0.8, other: 0.2 } };
  const rows = [
    row("1", "keep", 2, { answers: { tone: answer } }),
    row("2", "review", 2, { answers: { tone: { type: "choice", choice: "casual" } } }),
    row("3", "drop", 2, { answers: { tone: { ...answer, choice: "other" } } }),
  ];
  const doc = task("score-111111111111", { total: rows.length, completed: rows.length });
  const p = mount({
    tasks: () => [doc],
    details: () => ({}),
    routes: { [`/app/scores/${doc.score_id}`]: () => ({ task: doc, checks, rows, next: rows.length, more: false }) },
  });
  await settle();
  cells(p)[0].emit("click");
  const check = p.document.querySelector('.s-detail [data-type="choice"]');
  assert.equal(check.querySelector(".s-check-val").textContent, "80%");
  assert.doesNotMatch(check.textContent, /casual/);
  assert.equal(check.querySelector(".s-req").textContent, "需 ≥ 60%");
  assert.equal(check.querySelector(".s-choice-desc").textContent, description);
  assert.equal(check.querySelector(".s-opt-label").textContent, description);
  assert.equal(check.querySelector(".s-opt-label").hasAttribute("title"), false);

  cells(p)[1].emit("click");
  const missing = p.document.querySelector('.s-detail [data-type="choice"]');
  assert.equal(missing.querySelector(".s-check-val"), null);
  assert.equal(missing.querySelector(".s-choice-desc").textContent, description);
  assert.doesNotMatch(missing.textContent, /casual/);
  assert.equal(missing.querySelector(".s-req").textContent, "需 ≥ 60%");

  cells(p)[2].emit("click");
  const fallback = p.document.querySelector('.s-detail [data-type="choice"]');
  assert.equal(fallback.querySelector(".s-check-val").textContent, "other · 20%");
  assert.equal(fallback.querySelectorAll(".s-opt-label")[1].textContent, "other");
});

test("legacy tasks without checks metadata infer theoretical levels from integer probability keys when scores fit", async () => {
  const doc = task("score-222222222222", { rank_by: "quality" });
  const rows = [
    { id: "1", verdict: "keep", status: "scored", reasons: [], object: { kind: "text", text: "a" }, score: 3.2, answers: { quality: { type: "score", score: 3.2, probabilities: { 0: 0.05, 1: 0.1, 2: 0.2, 3: 0.45, 4: 0.2 } } } },
    { id: "2", verdict: "drop", status: "scored", reasons: ["quality: score 0.80 < 1.5"], object: { kind: "text", text: "b" }, score: 0.8, answers: { quality: { type: "score", score: 0.8, probabilities: { 0: 0.3, 1: 0.5, 2: 0.1, 3: 0.05, 4: 0.05 } } } },
  ];
  const p = mount({ tasks: () => [doc], details: () => ({ "score-222222222222": { task: doc, rows } }) });
  await settle();
  const slider = p.document.querySelector(".s-slider");
  assert.equal(slider.getAttribute("min"), "0");
  assert.equal(slider.getAttribute("max"), "4");
  assert.equal(slider.value, "0");
  assert.equal(p.document.querySelectorAll(".s-hist .s-bar").length, 5);
  assert.equal(p.document.querySelectorAll(".s-hist .s-axis-desc").length, 0);
  assert.equal(p.document.querySelector(".s-readout").textContent, "达标 2/2 条（≥ 0.00 分）");
});

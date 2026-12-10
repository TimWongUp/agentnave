const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { createPage, settle } = require("./helpers/dom.cjs");

const source = name => readFileSync(`${__dirname}/../${name}`, "utf8");
const logic = (() => {
  const context = vm.createContext({ window: {} });
  vm.runInContext(source("seat-picks-logic.js"), context);
  return context.window.SeatPickLogic;
})();

const zh = (z, _e) => z;
const en = (_z, e) => e;
const cand = (provider, model, status, extra = {}) => ({
  provider, instance: null, model, effort: "high", account: null, status,
  reason: null, resets_at: null, by: null, ...extra,
});

test("reset-time formatting renders local M-DD HH:MM and drops the UTC until tail from reasons", () => {
  const at = new Date(2026, 11, 12, 7, 1).getTime();
  assert.equal(logic.stamp(at), "12-12 07:01");
  assert.equal(logic.resetLabel(at, zh), "12-12 07:01 恢复");
  assert.equal(logic.resetLabel(at, en), "back 12-12 07:01");
  assert.equal(logic.stamp(null), "");
  assert.equal(logic.resetLabel(undefined, zh), "");

  assert.equal(
    logic.reasonText("quota exhausted (weekly) until 2026-12-11T23:01:00Z", at),
    "quota exhausted (weekly)",
  );
  assert.equal(
    logic.reasonText("quota exhausted (weekly) until 2026-12-11T23:01:00Z", null),
    "quota exhausted (weekly) until 2026-12-11T23:01:00Z",
  );
  assert.equal(
    logic.blockedText(cand("codex", "gpt-6", "skipped", {
      reason: "quota exhausted (weekly) until 2026-12-11T23:01:00Z",
      resets_at: at,
    }), zh),
    "quota exhausted (weekly) · 12-12 07:01 恢复",
  );
  assert.equal(logic.blockedText(cand("codex", "gpt-6", "skipped"), en), "unavailable");
});

test("rerouted is true only when the picked seat has a skipped candidate ordered before first", () => {
  const picked = (seats, seatId = "a") => ({ outcome: "picked", picked: seatId, seats });
  assert.equal(
    logic.rerouted(picked([{ id: "a", candidates: [cand("codex", "m1", "skipped"), cand("claude", "m2", "first")] }])),
    true,
  );
  assert.equal(
    logic.rerouted(picked([{ id: "a", candidates: [cand("grok", "m0", "backup"), cand("codex", "m1", "skipped"), cand("claude", "m2", "first")] }])),
    true,
  );
  // A skipped candidate after first (e.g. an unused backup) did not reroute the first choice.
  assert.equal(
    logic.rerouted(picked([{ id: "a", candidates: [cand("claude", "m2", "first"), cand("codex", "m1", "skipped")] }])),
    false,
  );
  // A skipped candidate only on another seat did not reroute the picked seat.
  assert.equal(
    logic.rerouted(picked([
      { id: "a", candidates: [cand("claude", "m2", "first")] },
      { id: "b", candidates: [cand("codex", "m1", "skipped")] },
    ])),
    false,
  );
  assert.equal(logic.rerouted({ outcome: "unavailable", picked: null, seats: [{ id: "a", candidates: [cand("codex", "m1", "skipped")] }] }), false);
  assert.equal(logic.rerouted({ outcome: "failed", picked: null, seats: [] }), false);
});

test("orderedSeats puts the picked seat first and sorts the rest by probability descending", () => {
  const mk = (id, probability) => ({ id, probability, candidates: [] });
  assert.deepEqual(
    logic.orderedSeats({
      picked: "low",
      seats: [mk("a", 0.2), mk("b", 0.5), mk("low", 0.1), mk("tie1", 0.2), mk("none", null)],
    }).map(s => s.id),
    ["low", "b", "a", "tie1", "none"],
  );
  // Without a picked seat (unavailable/failed), probability descending then config order.
  assert.deepEqual(
    logic.orderedSeats({
      picked: null,
      seats: [mk("first", null), mk("second", 0.3), mk("third", null), mk("fourth", 0.7)],
    }).map(s => s.id),
    ["fourth", "second", "first", "third"],
  );
});

test("visibleSeats keeps the picked seat, the next few and any seat with a skipped candidate", () => {
  const mk = (id, skipped = false) => ({ id, candidates: skipped ? [{ status: "skipped" }] : [{ status: "backup" }] });
  const seats = [mk("pick"), mk("a"), mk("b"), mk("c"), mk("d", true), mk("e")];
  assert.deepEqual(logic.visibleSeats(seats, { picked: "pick" }, 2).map(s => s.id), ["pick", "a", "b", "d"]);
  assert.deepEqual(logic.visibleSeats(seats, { picked: null }, 2).map(s => s.id), ["pick", "a", "d"]);
});

test("step list covers picked, solo-seat, unavailable and failed records in both languages", () => {
  const resetAt = new Date(2026, 11, 12, 7, 1).getTime();
  const rerouted = {
    decider: { source: "gemini", model: "gemini-decision-1" },
    outcome: "picked",
    picked: "worker-easy",
    seats: [
      {
        id: "worker-easy",
        candidates: [
          cand("codex", "gpt-6.1-terra", "skipped", { reason: "quota exhausted (weekly) until 2026-12-11T23:01:00Z", resets_at: resetAt }),
          cand("acpRegistry", "deepseek-v4.1-flash", "first", { instance: "acpRegistry_codebuddy_code", effort: null }),
        ],
      },
      { id: "worker-medium", candidates: [cand("claude", "claude-opus-5-5", "backup")] },
    ],
  };
  assert.deepEqual(JSON.parse(JSON.stringify(logic.steps(rerouted, zh, p => p))), [
    { kind: "info", text: "gemini · gemini-decision-1 给 2 个工位打分" },
    { kind: "skip", text: "codex · gpt-6.1-terra · high：quota exhausted (weekly) · 12-12 07:01 恢复" },
    { kind: "pick", text: "选中 worker-easy · acpRegistry_codebuddy_code · deepseek-v4.1-flash" },
  ]);

  const solo = {
    decider: null,
    outcome: "picked",
    picked: "worker-easy",
    seats: [{ id: "worker-easy", candidates: [cand("claude", "claude-sonnet-5-5", "first")] }],
  };
  assert.deepEqual(JSON.parse(JSON.stringify(logic.steps(solo, en, p => p))), [
    { kind: "info", text: "Only one seat was usable; no decision model was called" },
    { kind: "pick", text: "Picked worker-easy · claude · claude-sonnet-5-5 · high" },
  ]);

  const unavailable = {
    decider: null,
    outcome: "unavailable",
    picked: null,
    seats: [{ id: "image", candidates: [cand("codex", "gpt-image-2", "skipped", { reason: "cooldown" })] }],
  };
  assert.deepEqual(JSON.parse(JSON.stringify(logic.steps(unavailable, zh, p => p))), [
    { kind: "info", text: "没有可用工位，未调用决策模型" },
    { kind: "skip", text: "image · codex · gpt-image-2 · high：cooldown" },
    { kind: "fail", text: "没有可用的候选" },
  ]);

  const failed = {
    decider: { source: "gemini", model: "gemini-decision-1" },
    outcome: "failed",
    picked: null,
    error: { code: "decision_failed", message: "Gemini returned 503" },
    seats: [],
  };
  assert.deepEqual(JSON.parse(JSON.stringify(logic.steps(failed, en, p => p))), [
    { kind: "info", text: "Called gemini · gemini-decision-1" },
    { kind: "fail", text: "The decision model call failed", raw: "decision_failed: Gemini returned 503" },
  ]);
});

// ---- page integration -------------------------------------------------------------------
function mount({ picks = () => ({ records: [], counts: { picks: 0, rerouted: 0, failed: 0 }, skipped: 0, truncated: false }), scores = () => ({ tasks: [] }), storage = new Map(), language = false } = {}) {
  const log = [], timers = [];
  const localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => { storage.set(key, String(value)); },
  };
  const page = createPage({
    "/app/scores": () => { log.push("scores"); return scores(); },
    "/app/seat-picks": () => { log.push("picks"); return picks(); },
  }, { setTimeout: fn => timers.push(fn), clearTimeout() {}, localStorage });
  page.add("div", { id: "s-head" });
  page.add("div", { id: "s-body" });
  if (language) page.document.documentElement.lang = "en";
  for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
  const next = async () => { timers.shift()(); await settle(); };
  return { ...page, log, timers, storage, next };
}

test("the 打分 | 选位 switch remembers the last choice and loads seat-picks on its pace", async () => {
  const storage = new Map();
  const resetAt = new Date(2026, 11, 12, 7, 1).getTime();
  const data = {
    records: [
      {
        version: 1, id: "p3", at: resetAt - 3600e3, host: "claude", mode: "t3", access: "write",
        task: "Refactor seat picker", decider: { source: "gemini", model: "gemini-decision-1" },
        outcome: "picked", error: null, picked: "worker-easy", rerouted: true,
        seats: [
          {
            id: "worker-hard", name: "疑难排查", probability: 0.12,
            candidates: [cand("codex", "gpt-6.2-sol", "skipped", { reason: "cooldown" }), cand("claude", "claude-opus-5-5", "backup")],
          },
          {
            id: "worker-easy", name: "通用执行", probability: 0.6,
            candidates: [
              cand("codex", "gpt-6.1-terra", "skipped", { reason: "quota exhausted (weekly) until 2026-12-11T23:01:00Z", resets_at: resetAt }),
              cand("claude", "claude-sonnet-5-5", "first"),
            ],
          },
          { id: "worker-medium", name: "通用执行", probability: 0.28, candidates: [cand("claude", "claude-opus-5-5", "backup")] },
        ],
      },
      {
        version: 1, id: "p2", at: resetAt - 7200e3, host: "codex", mode: "agn", access: "read",
        task: "Solo seat check", decider: null, outcome: "picked", error: null, picked: "review-main", rerouted: false,
        seats: [{ id: "review-main", name: "评审", probability: null, candidates: [cand("claude", "claude-opus-5-5", "first")] }],
      },
      {
        version: 1, id: "p1", at: resetAt - 10800e3, host: "claude", mode: "agn", access: "write",
        task: "Failed pick", decider: { source: "gemini", model: "gemini-decision-1" },
        outcome: "failed", error: { code: "timeout", message: "503 overloaded" }, picked: null, rerouted: false, seats: [],
      },
    ],
    counts: { picks: 12, rerouted: 3, failed: 1 },
    skipped: 0,
    truncated: false,
  };

  const p = mount({ picks: () => data, storage });
  await settle();
  assert.deepEqual(p.log, ["scores"]);
  assert.equal(p.document.querySelector(".sp").hidden, true);

  // Switch to 选位: persisted, loads immediately, and renders counters, flow and steps.
  p.document.querySelector('.s-views button[data-value="picks"]').emit("click");
  await settle();
  assert.equal(storage.get("agentnave.score.page"), "picks");
  assert.equal(p.document.querySelector(".sp").hidden, false);
  assert.equal(p.document.getElementById("s-head").hidden, true);
  assert.deepEqual(p.document.querySelectorAll(".sp-stat b").map(b => b.textContent), ["12", "3", "1"]);
  const items = p.document.querySelectorAll(".sp-item");
  assert.equal(items.length, 3);
  assert.equal(items[0].getAttribute("aria-current"), "true");
  assert.match(p.document.querySelector(".sp-hub").textContent, /gemini.*gemini-decision-1/);
  // Seats are ordered picked first, then probability descending; only picked is expanded.
  const seatNodes = p.document.querySelectorAll(".sp-seat");
  assert.deepEqual(seatNodes.map(s => s.querySelector("b").textContent), ["worker-easy", "worker-medium", "worker-hard"]);
  assert.deepEqual(seatNodes.map(s => s.hasAttribute("data-compact")), [false, true, true]);
  assert.equal(seatNodes[1].querySelector(".sp-skip-count"), null);
  assert.equal(seatNodes[2].querySelector(".sp-skip-count").textContent, "跳过 1");
  assert.equal(p.document.querySelectorAll(".sp-cand").length, 2);
  assert.match(p.document.querySelector('.sp-cand[data-status="skipped"] .sp-cand-why').textContent, /12-12 07:01 恢复/);
  assert.equal(p.document.querySelector('.sp-cand[data-status="first"] .sp-tag').textContent, "先派");
  assert.equal(p.document.querySelectorAll(".sp-steps li").length, 3);

  // Expand all seats and verify persistence across reopen.
  const expand = p.document.querySelector(".sp-expand");
  assert.equal(expand.textContent, "展开");
  expand.emit("click");
  assert.equal(storage.get("agentnave.seat-picks.expand"), "1");
  assert.equal(p.document.querySelector(".sp-expand").textContent, "收起");
  assert.equal(p.document.querySelectorAll('.sp-seat[data-compact="1"]').length, 0);
  assert.equal(p.document.querySelectorAll(".sp-cand").length, 5);
  p.document.querySelector(".sp-expand").emit("click");
  assert.equal(storage.get("agentnave.seat-picks.expand"), "0");
  assert.equal(p.document.querySelectorAll('.sp-seat[data-compact="1"]').length, 2);

  // Click solo-seat and failed records.
  items[1].emit("click");
  assert.match(p.document.querySelector(".sp-hub.solo").textContent, /只有一个可用工位/);
  assert.equal(p.document.querySelector(".sp-expand"), null);
  items[2].emit("click");
  assert.equal(p.document.querySelector(".sp-raw").textContent, "timeout: 503 overloaded");

  // Auto-refresh reloads /app/seat-picks on every 5th tick.
  const before = p.log.filter(x => x === "picks").length;
  for (let i = 0; i < 4; i++) await p.next();
  assert.equal(p.log.filter(x => x === "picks").length, before);
  await p.next();
  assert.equal(p.log.filter(x => x === "picks").length, before + 1);

  // Reopening remembers 选位.
  const reopened = mount({ picks: () => data, storage });
  await settle();
  assert.deepEqual(reopened.log, ["picks"]);
  assert.equal(reopened.document.querySelector(".sp").hidden, false);
});

test("empty state and preview mock render cleanly for seat picks", async () => {
  const storage = new Map([["agentnave.score.page", "picks"]]);
  const empty = mount({ storage });
  await settle();
  assert.equal(empty.document.querySelector(".sp .s-empty").hidden, false);
  assert.match(empty.document.querySelector(".sp .s-empty").textContent, /还没有选位记录/);
  assert.equal(empty.document.querySelector(".sp-content").hidden, true);

  const openMock = async (picksParam, lang) => {
    const timers = [];
    const page = createPage({}, {
      setTimeout: fn => timers.push(fn), clearTimeout() {},
      localStorage: { getItem: key => (key === "agentnave.score.page" ? "picks" : null), setItem() {} },
      Response: class { constructor(body, init = {}) { this.body = body; this.status = init.status || 200; this.ok = this.status < 400; } async json() { return JSON.parse(this.body); } },
      location: { href: `http://x/preview.html?mock&page=score&picks=${picksParam}`, search: `?mock&page=score&picks=${picksParam}`, pathname: "/preview.html", protocol: "http:", hash: "", hostname: "x" },
    });
    page.context.window.fetch = page.context.fetch;
    page.context.window.location = page.context.location;
    vm.runInContext(source("mock.js"), page.context);
    page.context.fetch = page.context.window.fetch;
    page.add("div", { id: "s-head" });
    page.add("div", { id: "s-body" });
    if (lang) page.document.documentElement.lang = lang;
    for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
    await settle();
    return page;
  };

  const mockEmpty = await openMock("empty", "en");
  assert.equal(mockEmpty.document.querySelector(".sp .s-empty").textContent, "No seat picks yet");

  const mockPopulated = await openMock("", "zh");
  assert.equal(mockPopulated.document.querySelectorAll(".sp-item").length, 6);
  assert.equal(mockPopulated.document.querySelector(".sp-item").dataset.id, "p6");
  // p6 has 7 seats: picked worker-easy is first and expanded, the next 3 are compact in probability
  // order and the last 3 fold into one row.
  assert.deepEqual(
    mockPopulated.document.querySelectorAll(".sp-seat").map(s => s.querySelector("b").textContent),
    ["worker-easy", "worker-medium", "worker-hard", "review-main"],
  );
  assert.equal(mockPopulated.document.querySelectorAll('.sp-seat[data-compact="1"]').length, 3);
  assert.equal(mockPopulated.document.querySelector(".sp-more").textContent, "其余 3 个工位");
  assert.equal(mockPopulated.document.querySelector('.sp-seat[data-compact="1"] .sp-skip-count').textContent, "跳过 1");
  // p6 has skipped before first, so it is marked rerouted.
  assert.equal(mockPopulated.document.querySelector(".sp-item .sp-mark").getAttribute("data-tone"), "rerouted");
  // p3 is unavailable: all seats stay compact when collapsed, with skip count and steps explaining why.
  mockPopulated.document.querySelector('.sp-item[data-id="p3"]').emit("click");
  assert.equal(mockPopulated.document.querySelectorAll('.sp-seat[data-compact="1"]').length, 1);
  assert.equal(mockPopulated.document.querySelector('.sp-seat .sp-skip-count').textContent, "跳过 2");
  mockPopulated.document.querySelector(".sp-expand").emit("click");
  assert.equal(mockPopulated.document.querySelectorAll('.sp-seat[data-all-skipped="1"]').length, 1);
  assert.match(mockPopulated.document.querySelector(".sp-hub.solo").textContent, /没有可用工位/);
});

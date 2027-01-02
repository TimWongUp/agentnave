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

test("reset times read as a person says them, and reasons in the page's language", () => {
  const now = new Date(2026, 11, 10, 12, 0).getTime();
  const at = new Date(2026, 11, 12, 7, 1).getTime();
  assert.equal(logic.stamp(at), "12-12 07:01");
  assert.equal(logic.stamp(null), "");
  assert.equal(logic.resetText(at, zh, now), "周六 07:01 恢复 · 还有 43 小时");
  assert.equal(logic.resetText(at, en, now), "back Sat 07:01 · 43h left");
  assert.equal(logic.resetText(new Date(2026, 11, 10, 12, 20).getTime(), zh, now), "今天 12:20 恢复 · 还有 20 分钟");
  assert.equal(logic.resetText(new Date(2026, 11, 11, 9, 0).getTime(), zh, now), "明天 09:00 恢复 · 还有 21 小时");
  assert.equal(logic.resetText(new Date(2026, 11, 20, 9, 0).getTime(), zh, now), "12-20 09:00 恢复 · 还有 237 小时");
  assert.equal(logic.resetText(undefined, zh, now), "");
  assert.equal(logic.resetText(new Date(2026, 11, 9, 23, 0).getTime(), zh, now), "12-09 23:00 已恢复");

  const quota = cand("codex", "gpt-6", "skipped", { reason: "quota exhausted (weekly) until 2026-12-11T23:01:00Z", resets_at: at, by: "quota" });
  assert.equal(logic.why(quota, zh), "每周额度用尽");
  assert.equal(logic.why(quota, en), "weekly quota used up");
  assert.equal(logic.why({ reason: "quota exhausted (five_hour, seven_day)", by: "t3" }, zh), "5 小时、每周额度用尽");
  assert.equal(logic.why({ reason: "instance is unauthenticated", by: "t3" }, zh), "没有登录");
  assert.equal(logic.why({ reason: "codex cooling down until …", by: "cooldown" }, zh), "冷却中");
  assert.equal(logic.why({ reason: "codex CLI (all accounts) is frozen by the user until …", by: "frozen" }, zh), "已冻结");
  assert.equal(logic.why({ reason: "something new", by: "t3" }, zh), "something new");
  assert.equal(logic.blockedText(quota, zh, now), "每周额度用尽 · 周六 07:01 恢复 · 还有 43 小时");
  assert.equal(logic.blockedText(cand("codex", "gpt-6", "skipped"), en, now), "unavailable");
});

test("a candidate is named by its CLI and instance, not its raw id", () => {
  const names = { claude: "Claude Code", codex: "Codex", codebuddy: "CodeBuddy", antigravity: "Antigravity" };
  const cli = id => names[id] || id;
  const named = instance => logic.who({ provider: "x", instance }, cli);
  assert.equal(named("claudeAgent"), "Claude Code");
  assert.equal(named("claudeAgent_claude_gmail"), "Claude Code · gmail");
  assert.equal(named("acpRegistry_codebuddy_code"), "CodeBuddy");
  assert.equal(named("codex"), "Codex");
  assert.equal(named("somethingElse"), "somethingElse");
  assert.equal(logic.who({ provider: "claude", instance: null, account: "work" }, cli), "Claude Code · work");
  assert.equal(logic.modelText({ model: "gpt-6", effort: "high" }), "gpt-6 · high");
});

test("routeOrder lists the passed-over candidates, then the first, then the backups", () => {
  const list = [cand("a", "m", "backup"), cand("b", "m", "skipped"), cand("c", "m", "backup"), cand("d", "m", "first"), cand("e", "m", "skipped")];
  assert.deepEqual([...logic.routeOrder(list).map(c => c.provider)], ["b", "e", "d", "a", "c"]);
});

test("a T3 pick reads as a recommendation that names the specialist and where it would run", () => {
  const cli = id => ({ claude: "Claude Code", codex: "Codex" })[id] || id;
  const record = {
    mode: "t3", outcome: "picked", picked: "bot:video@worker-easy",
    seats: [
      { id: "t3-worker", name: "通用执行", kind: "worker", probability: 0.2, candidates: [cand("codex", "gpt-6", "backup")] },
      { id: "bot:video@worker-easy", name: "video (视频制作师)", kind: "specialist", probability: 0.8, candidates: [cand("claude", "opus", "first")] },
    ],
  };
  assert.equal(logic.caption(record, zh, cli), "推荐 video (视频制作师) · Claude Code。");
  assert.equal(logic.caption(record, en, cli), "Recommended video (视频制作师) · Claude Code.");
  assert.equal(logic.pickedLabel(record, zh), "video (视频制作师) · 简单");
  // An ordinary T3 seat is recommended too, never "handed to".
  const plain = { ...record, picked: "t3-worker", seats: [{ ...record.seats[0], candidates: [cand("codex", "gpt-6", "first")] }] };
  assert.equal(logic.caption(plain, zh, cli), "推荐 Codex。");
});

test("a running line is live for two minutes, then it ended without a result", () => {
  const at = 1_000_000;
  assert.equal(logic.live({ outcome: "running", at }, at + logic.STALE_MS - 1), true);
  assert.equal(logic.ended({ outcome: "running", at }, at + logic.STALE_MS - 1), false);
  assert.equal(logic.live({ outcome: "running", at }, at + logic.STALE_MS), false);
  assert.equal(logic.ended({ outcome: "running", at }, at + logic.STALE_MS), true);
  assert.equal(logic.ended({ outcome: "picked", at }, at + 10 * logic.STALE_MS), false);
  const running = { host: "claude", access: "write", decider: { source: "gemini", model: "gemini-x" }, seats: [{}, {}, {}] };
  assert.equal(logic.runningCaption(running, zh, name => name), "claude 要派一个可写任务，gemini-x 正在给 3 个工位打分…");
});

test("the board holds every seat of the mode in its latest state and replays an older pick as it was", () => {
  const now = 5_000_000;
  const seat = (id, candidates) => ({ id, name: id.toUpperCase(), probability: 0.5, candidates });
  const passed = cand("codex", "gpt", "skipped", { reason: "quota exhausted (weekly)", resets_at: now - 1, by: "quota" });
  const later = cand("codex", "gpt", "skipped", { reason: "quota exhausted (weekly)", resets_at: now + 1, by: "quota" });
  const records = [
    { id: "w", mode: "t3", host: "claude", access: "write", outcome: "picked", picked: "b", decider: { source: "gemini", model: "g" },
      seats: [seat("a", [passed, cand("claude", "opus", "backup")]), seat("b", [later, cand("claude", "opus", "first")])] },
    { id: "r", mode: "t3", host: "codex", access: "read", outcome: "picked", picked: "c", decider: null, seats: [seat("c", [cand("claude", "opus", "first")])] },
    { id: "x", mode: "agn", host: "grok", access: "write", outcome: "picked", picked: "z", decider: null, seats: [seat("z", [])] },
  ];
  const view = logic.board(records, records[0], { now });
  assert.deepEqual([...view.seats.map(each => each.id)], ["a", "b", "c"]);
  assert.deepEqual([...view.bosses], ["claude", "codex"]);
  assert.equal(view.decider.model, "g");
  const [a, b, c] = view.seats;
  // A block whose reset has passed reads as free; one still ahead stays blocked.
  assert.equal(a.candidates[0].status, "backup");
  assert.equal(a.candidates[0].reason, null);
  assert.equal(b.candidates[0].status, "skipped");
  assert.equal(b.picked, true);
  assert.equal(b.candidates[1].status, "first");
  // A seat the shown pick did not look at keeps its own state, without a first or a share.
  assert.equal(c.considered, false);
  assert.equal(c.probability, null);
  assert.equal(c.candidates[0].status, "backup");
  // Replaying shows that pick as it was.
  assert.equal(logic.board(records, records[0], { now, replay: true }).seats[0].candidates[0].status, "skipped");
  // Another mode's pick brings its own seats and bosses.
  const agn = logic.board(records, records[2], { now });
  assert.deepEqual([...agn.seats.map(each => each.id)], ["z"]);
  assert.deepEqual([...agn.bosses], ["grok"]);
});

test("seats sharing a role are one kind: tiers, a summed share and each blocked candidate once", () => {
  const quota = cand("codex", "gpt", "skipped", { reason: "quota exhausted (weekly)", resets_at: 9, by: "quota" });
  const seat = (id, name, probability, candidates, extra = {}) => ({ id, name, probability, candidates, considered: true, picked: false, ...extra });
  const [work, image] = logic.groups([
    seat("worker-easy", "通用执行", 0.5, [quota, cand("claude", "opus", "backup")]),
    seat("worker-hard", "通用执行", 0.25, [quota, cand("claude", "opus", "first")], { picked: true }),
    seat("t3-ac92d3", "写实风格", null, [quota]),
  ], zh);
  assert.equal(work.name, "通用执行");
  assert.equal(work.picked.id, "worker-hard");
  assert.equal(work.probability, 0.75);
  assert.equal(work.blocked.length, 1);
  assert.equal(work.stuck, false);
  assert.equal(image.stuck, true);
  assert.equal(image.probability, null);
  assert.equal(logic.tier({ id: "worker-hard" }, zh), "困难");
  assert.equal(logic.tier({ id: "t3-ac92d3", name: "音视频检查", kind: "inspect" }, zh), "");
  // Every image seat is a specialty of one image row.
  const [images] = logic.groups([seat("t3-a", "写实风格", null, [], { kind: "image" }), seat("t3-b", "二次元风格", null, [], { kind: "image" })], zh);
  assert.equal(images.name, "生图");
  assert.deepEqual([...images.seats.map(each => logic.tier(each, zh))], ["写实风格", "二次元风格"]);
});

test("built-in seats are named in the page's language whichever one the record was written in", () => {
  const seat = (id, name, extra = {}) => ({ id, name, probability: 0.25, candidates: [], considered: true, picked: false, ...extra });
  const seats = [
    seat("explorer-easy", "通用探索"), seat("explorer-hard", "General exploration"),
    seat("worker-easy", "通用执行"), seat("worker-medium", "General execution", { picked: true }),
    seat("worker-hard", "疑难排查"), seat("device", "实机测试"),
  ];
  const names = L => [...logic.groups(seats, L).map(group => group.name)];
  assert.deepEqual(names(en), ["General exploration", "General execution", "疑难排查", "实机测试"]);
  assert.deepEqual(names(zh), ["通用探索", "通用执行", "疑难排查", "实机测试"]);
  // Both spellings are one row, with its tiers, share and pick together.
  const work = logic.groups(seats, en)[1];
  assert.deepEqual([...work.seats.map(each => each.id)], ["worker-easy", "worker-medium"]);
  assert.equal(work.probability, 0.5);
  assert.equal(work.picked.id, "worker-medium");

  const label = (id, name, L) => logic.pickedLabel({ picked: id, seats: [seat(id, name)] }, L);
  assert.equal(label("worker-medium", "通用执行", en), "General execution · medium");
  assert.equal(label("worker-medium", "General execution", zh), "通用执行 · 中等");
  assert.equal(label("explorer-easy", "通用探索", en), "General exploration · easy");
  assert.equal(label("worker-hard", "疑难排查", en), "疑难排查 · hard");
  assert.equal(label("x", undefined, en), "x");

  // The review slots, under their earlier names too; one renamed by the user, or a user's own seat
  // that only shares a slot's name, stays as written.
  assert.equal(label("review-main", "主评审", en), "Primary");
  assert.equal(label("review-main", "主审", en), "Primary");
  assert.equal(label("review-quick", "快审", en), "Quick");
  assert.equal(label("review-verify", "复核", en), "Verify");
  assert.equal(label("review-verify", "Verify", zh), "独立验证");
  assert.equal(label("review-main", "评审", en), "评审");
  assert.equal(label("t3-1a2b", "复核", en), "复核");
});

test("a user's seat that shares a built-in name keeps it, and a row and key of its own", () => {
  const seat = (id, name, kind, picked = false) => ({ id, name, kind, probability: 0.25, candidates: [], considered: true, picked });
  const rows = logic.groups([
    seat("worker-easy", "通用执行", "worker"), seat("s-1a2b3c", "通用执行", "custom", true),
    seat("review-main", "主审", "review"), seat("s-4d5e6f", "主审", "custom"),
    seat("worker-hard", "General execution", "worker"),
  ], en);
  assert.deepEqual([...rows.map(row => [row.name, row.key, row.seats.length, Boolean(row.picked)])], [
    ["General execution", "通用执行", 2, false], ["通用执行", "s-1a2b3c", 1, true],
    ["Primary", "主审", 1, false], ["主审", "s-4d5e6f", 1, false],
  ]);
  const own = { picked: "bot:x", seats: [seat("bot:x", "通用探索", "specialist")] };
  assert.equal(logic.pickedLabel(own, en), "通用探索");
  assert.equal(logic.pickedLabel({ picked: "t3-worker", seats: [seat("t3-worker", "通用执行", "worker")] }, en), "General execution");
});

test("the built-in names match the service's own files", () => {
  const read = name => JSON.parse(readFileSync(`${__dirname}/../../../../src/agentnave/${name}`, "utf8"));
  const shown = (id, name, L) => logic.pickedLabel({ picked: id, seats: [{ id, name }] }, L);
  for (const { id, name_zh, name_en } of [
    ...read("orchestration_roles.json").map(role => ({ ...role, id: `${role.seat_prefix}-easy` })), ...read("review_seats.json").slots,
  ]) {
    for (const name of [name_zh, name_en]) {
      assert.equal(shown(id, name, zh).split(" · ")[0], name_zh);
      assert.equal(shown(id, name, en).split(" · ")[0], name_en);
    }
  }
});

test("a seat's name fits its column in English and never runs into the tiers", () => {
  const css = source("seat-picks.css");
  const rule = selector => {
    const at = css.indexOf(`\n${selector} {`);
    assert.notEqual(at, -1, selector);
    return css.slice(at, css.indexOf("}", at));
  };
  // At 13px "General exploration" is about 124px wide and the lamp with its gap takes 15px: 10.7em.
  const column = Number(/grid-template-columns: minmax\(0, ([\d.]+)em\)/.exec(rule(".sp-seat"))?.[1]);
  assert.ok(column >= 11, `name column is ${column}em`);
  const name = rule(".sp-seat-head b");
  assert.match(name, /flex: 0 1 auto;/);
  assert.match(name, /max-width: 100%;/);
  assert.match(name, /min-width: 0;/);
  assert.match(name, /overflow: hidden; text-overflow: ellipsis; white-space: nowrap;/);
  assert.match(rule(".sp-seat-head"), /min-width: 0;/);
  // Below 1180px the wider name column would squeeze the candidates, so they take a second line.
  const narrow = css.slice(css.indexOf("@media (max-width: 1180px) {"), css.indexOf("@media (max-width: 900px) {"));
  assert.match(narrow, /\.sp-seat \{ grid-template-columns: minmax\(0, 1fr\) auto auto;/);
  assert.match(narrow, /\.sp-cands \{ grid-column: 1 \/ -1; grid-row: 2; \}/);
});

// ---- page integration -------------------------------------------------------------------
function mount({ picks = () => ({ records: [], counts: { picks: 0, rerouted: 0, failed: 0 }, skipped: 0, truncated: false }), scores = () => ({ tasks: [] }), storage = new Map(), language = false, score = true, hash = "" } = {}) {
  const log = [], timers = [];
  const localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => { storage.set(key, String(value)); },
  };
  const page = createPage({
    "/app/scores": () => { log.push("scores"); return scores(); },
    "/app/seat-picks": () => { log.push("picks"); return picks(); },
  }, { setTimeout: fn => timers.push(fn), clearTimeout() {}, localStorage, CustomEvent });
  const events = new EventTarget();
  page.context.window.addEventListener = events.addEventListener.bind(events);
  page.context.window.dispatchEvent = events.dispatchEvent.bind(events);
  page.context.location.hash = hash;
  page.context.AN.setExtensions({ score });
  page.add("div", { id: "s-head" });
  page.add("div", { id: "s-body" });
  if (language) page.document.documentElement.lang = "en";
  for (const file of ["score-logic.js", "score-chart.js", "seat-picks-logic.js", "seat-picks.js", "score.js"]) page.load(file);
  const next = async () => { timers.shift()(); await settle(); };
  return { ...page, log, timers, storage, next };
}

test("core picks stay live without scoring and preserve the saved page when toggled", async () => {
  const storage = new Map([["agentnave.score.page", "score"]]);
  const p = mount({ storage, score: false, language: true });
  await settle();
  const views = p.document.querySelector(".s-views");
  assert.equal(views.hidden, true);
  assert.equal(p.document.title, "Seat picks · AgentNave");
  assert.equal(p.document.querySelector(".sp").hidden, false);
  assert.equal(p.document.getElementById("s-body").hidden, true);
  await p.next();
  assert.deepEqual(p.log, ["picks", "picks"]);
  assert.equal(storage.get("agentnave.score.page"), "score");
  // Reuse the real message receiver, as when the office reopens a retained frame.
  const parent = {};
  p.context.window.parent = parent;
  p.context.location.search = "?embedded=1";
  p.load("settings-frame.js");
  p.context.window.dispatchEvent(Object.assign(new Event("message"), {
    source: parent, data: { type: "agentnave:settings", action: "extensions", values: { score: true } },
  }));
  await settle();
  assert.equal(views.hidden, false);
  assert.equal(p.document.title, "Scoring · AgentNave");
  assert.equal(p.log.at(-1), "scores");
});

test("the extension link opens scoring on first load and on a retained page", async () => {
  const storage = new Map([["agentnave.score.page", "picks"]]);
  const direct = mount({ storage, hash: "#score" });
  await settle();
  assert.deepEqual(direct.log, ["scores"]);
  const retained = mount({ storage });
  await settle();
  assert.deepEqual(retained.log, ["picks"]);
  retained.context.location.hash = "#score";
  retained.context.window.dispatchEvent(new Event("hashchange"));
  await settle();
  assert.equal(retained.log.at(-1), "scores");
  assert.equal(retained.document.querySelector(".sp").hidden, true);

  // The retained frame still has #score after a manual switch back to picks.
  retained.document.querySelector('.s-views button[data-value="picks"]').emit("click");
  await settle();
  const { window } = retained.context;
  window.parent = {};
  retained.context.location.search = "?embedded=1";
  retained.context.dispatchEvent = window.dispatchEvent;
  retained.context.HashChangeEvent = Event;
  retained.load("settings-frame.js");
  window.dispatchEvent(Object.assign(new Event("message"), {
    source: window.parent, data: { type: "agentnave:settings", action: "section", hash: "#score" },
  }));
  await settle();
  assert.deepEqual(retained.log, ["picks", "scores", "picks", "scores"]);
  assert.equal(storage.get("agentnave.score.page"), "picks");
});

test("the 打分 | 选位 switch remembers the last choice and the stage follows a pick live", async () => {
  const storage = new Map();
  const resetAt = Date.now() + 48 * 3600e3;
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

  // Switch to 选位: persisted, loads immediately, and draws the stage for the newest pick.
  p.document.querySelector('.s-views button[data-value="picks"]').emit("click");
  await settle();
  assert.equal(storage.get("agentnave.score.page"), "picks");
  assert.equal(p.document.querySelector(".sp").hidden, false);
  assert.equal(p.document.getElementById("s-head").hidden, true);
  assert.deepEqual(p.document.querySelectorAll(".sp-stat b").map(b => b.textContent), ["12", "3", "1"]);
  const items = p.document.querySelectorAll(".sp-item");
  assert.equal(items.length, 3);
  assert.equal(items[0].getAttribute("aria-current"), "true");
  assert.equal(items[0].querySelector(".sp-picked").textContent, "通用执行 · 简单");
  assert.equal(items[0].querySelector(".sp-picked").getAttribute("title"), "worker-easy");
  assert.match(p.document.querySelector(".sp-hub").textContent, /^Gemini Decision 1AgentNave选位$/);
  assert.equal(p.document.querySelector(".sp-cap span").textContent, "跳过 Codex，推荐 Claude Code。");
  // One row per kind of seat, its tiers as pills; the picked kind is marked, its first candidate tagged.
  const seatNodes = p.document.querySelectorAll(".sp-seat");
  assert.deepEqual(seatNodes.map(s => s.dataset.seat), ["疑难排查", "通用执行"]);
  assert.deepEqual(seatNodes.map(s => s.hasAttribute("data-picked")), [false, true]);
  assert.deepEqual(seatNodes[1].querySelectorAll(".sp-tier").map(t => [t.textContent, t.hasAttribute("data-picked")]), [["简单", true], ["中等", false]]);
  // A kind not picked lists its blocked candidate once, short.
  assert.equal(seatNodes[0].querySelector(".sp-why").textContent, "cooldown");
  assert.match(p.document.querySelector('.sp-seat[data-picked="1"] .sp-cand[data-status="skipped"] .sp-why').textContent, /^每周额度用尽 · .*恢复/);
  assert.equal(p.document.querySelector('.sp-cand[data-status="first"] .sp-tag').textContent, "首选");
  assert.equal(p.document.querySelector(".sp-boss b").textContent, "Claude Code");

  // Replays: the lone seat with no decision model, then the failed call.
  items[1].emit("click");
  assert.match(p.document.querySelector(".sp-hub.solo").textContent, /未调用决策模型/);
  assert.deepEqual(p.document.querySelectorAll(".sp-seat").map(s => s.dataset.seat), ["评审"]);
  items[2].emit("click");
  assert.equal(p.document.querySelector(".sp-cap span").textContent, "决策模型没有答上来，这次没有选出工位。");

  // The stage is read every poll; a pick that starts shows as scoring, then lands.
  const before = p.log.filter(x => x === "picks").length;
  await p.next();
  assert.equal(p.log.filter(x => x === "picks").length, before + 1);
  const seats = data.records[0].seats.map(seat => ({ ...seat, probability: null, candidates: seat.candidates.map(c => ({ ...c, status: c.status === "first" ? "backup" : c.status })) }));
  const running = { ...data.records[0], id: "p4", at: Date.now(), outcome: "running", picked: null, rerouted: false, task: "Live pick", seats };
  data.records = [running, ...data.records];
  await p.next();
  assert.equal(p.document.querySelector(".sp-item").getAttribute("aria-current"), "true");
  assert.equal(p.document.querySelector(".sp-item .sp-mark").getAttribute("data-tone"), "running");
  assert.ok(p.document.querySelector(".sp-hub.busy"));
  assert.equal(p.document.querySelector(".sp-hub i").textContent, "打分中");
  assert.equal(p.document.querySelector(".sp-cap span").textContent, "Claude Code 要派一个可写任务，Gemini Decision 1 正在给 3 个工位打分…");
  assert.equal(p.document.querySelector(".sp-seat[data-picked]"), null);
  data.records = [{ ...data.records[1], id: "p4", task: "Live pick" }, ...data.records.slice(1)];
  await p.next();
  assert.equal(p.document.querySelector(".sp-hub.busy"), null);
  assert.equal(p.document.querySelector(".sp-seat[data-picked]").dataset.seat, "通用执行");
  // A running line left without a result past two minutes reads as ended.
  data.records = [{ ...running, id: "p5", at: Date.now() - 3 * 60e3 }, ...data.records];
  await p.next();
  assert.equal(p.document.querySelector(".sp-item .sp-flag").textContent, "没有结果");
  assert.equal(p.document.querySelector(".sp-hub.busy"), null);
  assert.equal(p.document.querySelector(".sp-cap span").textContent, "这次选位没有写下结果。");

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
    page.context.AN.extensions = () => ({ score: false });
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
  assert.equal(mockPopulated.document.querySelectorAll(".sp-item").length, 7);
  assert.match(mockPopulated.document.querySelector(".sp-item").dataset.id, /^live-\d+$/);
  // The stage holds every T3 seat the records name, in the order of the record listing the most;
  // the live pick looked at three of them.
  const t3Seats = ["疑难排查", "通用执行", "主评审", "快审", "复核", "调研"];
  assert.deepEqual(mockPopulated.document.querySelectorAll(".sp-seat").map(s => s.dataset.seat), t3Seats);
  assert.deepEqual(mockPopulated.document.querySelectorAll(".sp-seat").filter(s => !s.hasAttribute("data-aside")).map(s => s.dataset.seat), ["疑难排查", "通用执行"]);
  mockPopulated.document.querySelector('.sp-item[data-id="p6"]').emit("click");
  assert.deepEqual(mockPopulated.document.querySelectorAll(".sp-seat").map(s => s.dataset.seat), t3Seats);
  assert.equal(mockPopulated.document.querySelectorAll('.sp-seat[data-aside]').length, 0);
  assert.equal(mockPopulated.document.querySelector(".sp-seat[data-picked]").dataset.seat, "通用执行");
  assert.equal(mockPopulated.document.querySelector('.sp-tier[data-picked]').dataset.seat, "worker-easy");
  assert.equal(mockPopulated.document.querySelector('.sp-item[data-id="p6"] .sp-mark').getAttribute("data-tone"), "rerouted");
  // p3 had nothing available: its seat comes first and shows both reasons, then the mode's other seats.
  mockPopulated.document.querySelector('.sp-item[data-id="p3"]').emit("click");
  assert.deepEqual(mockPopulated.document.querySelectorAll(".sp-seat").map(s => s.dataset.seat), ["image", "评审", "通用执行"]);
  assert.equal(mockPopulated.document.querySelectorAll('.sp-seat[data-blocked="1"] .sp-why').length, 2);
  assert.deepEqual(mockPopulated.document.querySelectorAll('.sp-seat[data-seat="image"] .sp-tier').map(t => t.textContent), ["写实风格", "二次元风格"]);
  // The hub still names the decision model, and says this pick did not ask it.
  assert.match(mockPopulated.document.querySelector(".sp-hub.solo").textContent, /^Gemini Decision 1未调用决策模型/);
  assert.equal(mockPopulated.document.querySelector(".sp-cap span").textContent, "所有工位的候选都用不了，这次没有选出工位。");
});

test("the stage and the latest picks follow a language switch, with a user's seat names as written", async () => {
  const seat = (id, name, status) => ({ id, name, probability: 0.3, candidates: [cand("claude", "claude-opus-5-5", status)] });
  const base = { version: 1, host: "claude", mode: "agn", access: "write", decider: null, outcome: "picked", error: null, rerouted: false };
  const records = [
    { ...base, id: "p3", at: 3000, task: "c", picked: "worker-medium", seats: [seat("worker-medium", "通用执行", "first"), seat("worker-easy", "General execution", "backup"), seat("worker-hard", "疑难排查", "backup")] },
    { ...base, id: "p2", at: 2000, task: "b", picked: "explorer-easy", seats: [seat("explorer-easy", "通用探索", "first")] },
    { ...base, id: "p1", at: 1000, task: "a", picked: "worker-hard", seats: [seat("worker-hard", "疑难排查", "first")] },
  ];
  const p = mount({ picks: () => ({ records, counts: { picks: 3, rerouted: 0, failed: 0 }, skipped: 0, truncated: false }), storage: new Map([["agentnave.score.page", "picks"]]) });
  await settle();
  const rows = () => p.document.querySelectorAll(".sp-seat-head b").map(node => node.textContent);
  const latest = () => p.document.querySelectorAll(".sp-picked").map(node => node.textContent);
  const turn = lang => {
    p.document.documentElement.lang = lang;
    p.context.window.dispatchEvent(new Event("agentnave:language"));
  };
  const chinese = [["通用执行", "疑难排查", "通用探索"], ["通用执行 · 中等", "通用探索 · 简单", "疑难排查 · 困难"]];
  assert.deepEqual([rows(), latest()], chinese);
  turn("en");
  assert.deepEqual([rows(), latest()], [
    ["General execution", "疑难排查", "General exploration"],
    ["General execution · medium", "General exploration · easy", "疑难排查 · hard"],
  ]);
  turn("zh");
  assert.deepEqual([rows(), latest()], chinese);
});

// The menu bar panel (ADR-0182), run whole: its page, its scripts and the shared helpers they use.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { panel, flush } = require("./helpers/panel.cjs");

const NOW = Date.parse("2026-12-31T10:00:00Z");
const ago = (minutes) => new Date(NOW - minutes * 60e3).toISOString();
const MODELS = { "gpt-6.1-sol": ["codex", "Codex"], "claude-opus-5-5": ["claude", "Claude Code"], "grok-5": ["grok", "Grok"], "glm-5.1": ["zcode", "ZCode"] };
function desk(key, model, { on = false, result = "succeeded", title = null, min = 1, kind = "task", activities } = {}) {
  const [provider, cli] = MODELS[model];
  return { key, kind, provider, model, art_model: model, identity: { provider, cli, model, model_short: model, model_source: "native", handle: `@${model}·${cli}` }, status: on ? "running" : result,
    activities: activities || (on ? [{ kind: "private", status: "running" }] : []), last_prompted: ago(min), last_active: on ? ago(0) : ago(min), task: { title, result: on ? null : result } };
}
const office = (group, title, desks = [], more = {}) => ({ group, host: "claude", app: null, label: "Claude Code", title, project: title, color: 0, updated: ago(0), status: "idle", desks, rooms: [], optimized: { count: 0, desks: [] }, ...more });
function meeting(id, title, models, { status = "running", min = 0, answering = 1 } = {}) {
  const desks = models.map((model, i) => desk(`seat:${id}-${i}`, model, { kind: "seat", min, activities: [{ kind: "meeting", room: id, status: i < answering ? "running" : "review" }] }));
  return { desks, room: { id, title, status, last_active: ago(min), round: { number: 2, order: "parallel", status }, seats: desks.map((d, i) => ({ seat: `s${i}`, desk: d.key })) } };
}
const names = (app, where = ".seat") => app.all(`${where} .name`).map((el) => el.textContent);
const texts = (app, selector) => app.all(selector).map((el) => el.textContent);
const tips = (app, selector) => app.all(selector).map((el) => el.getAttribute("data-tip"));

test("an office at work says what on the left and who on the right, each a way to their chat", async () => {
  const app = await panel({ stage: { managers: [office("login", "登录流程重构", [
    desk("thread:a", "gpt-6.1-sol", { on: true, title: "修登录超时", min: 6 }), desk("thread:b", "grok-5", { on: true, title: "补回归测试", min: 2 }), desk("thread:c", "claude-opus-5-5", { min: 300 }),
  ])] } });
  assert.deepEqual(names(app), ["Grok 5", "GPT-6.1-Sol", "Opus 5.5"]);
  assert.deepEqual(texts(app, ".line"), ["补回归测试", "修登录超时"]);
  assert.equal(app.all(".about time")[0].textContent, "6 分钟", "as long as its longest task has been going on");
  assert.equal(app.all(".title")[0].textContent, "登录流程重构", "the title shares its line with nothing that changes");
  const [grok, , opus] = app.all(".seat");
  assert.equal(grok.getAttribute("href"), "/chat/login#desk:thread%3Ab");
  assert.equal(grok.getAttribute("aria-label"), "Grok 5，Grok，在干活");
  assert.equal(grok.getAttribute("data-tip"), "Grok 5 · Grok\n在干活 · 补回归测试 · 2 分钟");
  assert.equal(grok.querySelectorAll(".busy").length, 1);
  assert.match(grok.querySelector(".lid img").getAttribute("src"), /cli\/grok\.svg/, "the lid is the CLI");
  assert.equal(opus.getAttribute("data-state"), "rest");
  assert.equal(opus.querySelectorAll(".busy").length, 0);
  assert.equal(app.all(".about")[0].getAttribute("aria-label"), "登录流程重构，Claude Code，2 人在干活");
});

test("failed, finished and cancelled all look ended; only the hover card says which it was", async () => {
  const ended = async (result) => {
    const app = await panel({ stage: { managers: [office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { result, title: "修登录超时", min: 4 })])] } });
    const el = app.all(".seat")[0], tip = el.getAttribute("data-tip"), label = el.getAttribute("aria-label");
    const looks = (node) => [node.tagName, node.className, node.getAttribute("data-state"), node.getAttribute("data-tone"), node.children.map(looks)];
    return { tip, label, looks: JSON.stringify(looks(app.doc.body)), words: app.doc.body.textContent };
  };
  const [done, failed, cancelled] = [await ended("succeeded"), await ended("failed"), await ended("cancelled")];
  assert.equal(failed.looks, done.looks);
  assert.equal(cancelled.looks, done.looks);
  assert.equal(failed.words, done.words);
  assert.equal(cancelled.words, done.words);
  for (const { words } of [done, failed, cancelled]) assert.doesNotMatch(words, /完成|做完|没做完|失败|取消|✓|✔/);
  assert.deepEqual([done, failed, cancelled].map(({ tip }) => tip.split("\n")[1]), ["做完了 · 修登录超时 · 4 分钟前", "没做完 · 修登录超时 · 4 分钟前", "已取消 · 修登录超时 · 4 分钟前"]);
  assert.equal(failed.label, "GPT-6.1-Sol，Codex，没做完", "a screen reader hears what the hover card says");
});

test("nobody's place moves when work ends, starts again or someone else comes", async () => {
  const people = (over = {}) => office("login", "登录流程重构", [
    desk("a", "gpt-6.1-sol", { on: true, min: 6, ...over.a }), desk("b", "grok-5", { on: true, min: 4, ...over.b }), desk("c", "claude-opus-5-5", { min: 300 }), ...(over.more || [])]);
  const app = await panel({ stage: { managers: [people(), office("other", "支付回调", [desk("x", "glm-5.1", { on: true, min: 9 })])] } });
  const before = app.all(".seat"), offices = app.all(".office"), made = app.doc.made;
  assert.deepEqual(names(app).slice(0, 3), ["Grok 5", "GPT-6.1-Sol", "Opus 5.5"]);
  // The first to stop, the office order the service gives turned round.
  app.live.stage = { managers: [office("other", "支付回调", [desk("x", "glm-5.1", { on: true, min: 9 })]), people({ b: { on: false, min: 0 } })] };
  await app.tick(2100);
  assert.ok(app.all(".office").every((el, i) => el === offices[i]), "offices stay in place");
  assert.ok(app.all(".seat").every((el, i) => el === before[i]), "and so does everyone in them, as the same nodes");
  assert.equal(before[0].getAttribute("data-state"), "rest");
  assert.ok(app.doc.made - made < 12, "only the figure that changed is drawn again");
  // Someone new takes a place at the end, not in front.
  app.live.stage = { managers: [people({ a: { min: 6 }, more: [desk("d", "glm-5.1", { on: true, min: 0 })] })] };
  await app.tick(2100);
  assert.deepEqual(names(app), ["Grok 5", "GPT-6.1-Sol", "GLM-5.1"], "and the one at rest gives up theirs");
});

test("two rows are an office's share; the rest wait behind one button that opens and folds them", async () => {
  const twelve = Array.from({ length: 12 }, (_, i) => desk(`d${i}`, Object.keys(MODELS)[i % 4], { on: true, min: 20 - i, title: `任务${i % 4}` }));
  const app = await panel({ stage: { managers: [office("login", "登录流程重构", twelve)] } });
  assert.equal(app.all(".seat").length, 6);
  const more = app.all("button.seat")[0];
  assert.equal(more.textContent, "还有 7 人");
  assert.equal(more.getAttribute("aria-expanded"), "false");
  assert.deepEqual(texts(app, ".line"), ["任务3", "等 4 件"]);
  assert.match(app.all(".about")[0].getAttribute("aria-label"), /12 人在干活/, "all of them count, shown or not");
  more.focus();
  app.$("list").scrollTop = 40;
  more.click();
  assert.equal(app.all("a.seat").length, 12);
  assert.equal(more.textContent, "收起");
  assert.equal(more.getAttribute("aria-expanded"), "true");
  assert.ok(more.isConnected && app.doc.activeElement === more, "the button keeps the focus");
  assert.equal(app.$("list").scrollTop, 40, "and the list its place");
  await app.tick(2100);
  assert.equal(app.all("a.seat").length, 12, "a refresh leaves it open");
  more.click();
  assert.equal(app.all(".seat").length, 6);
  more.click();
  await app.show(false);
  await app.show(true);
  assert.equal(app.all(".seat").length, 6, "the next opening starts folded");
});

test("exactly six people need no button", async () => {
  const six = Array.from({ length: 6 }, (_, i) => desk(`d${i}`, "grok-5", { on: true, min: i }));
  const app = await panel({ stage: { managers: [office("login", "登录", six)] } });
  assert.equal(app.all("a.seat").length, 6);
  assert.equal(app.all("button.seat").length, 0);
});

test("a meeting is one strip however many come, and every head in it leads to its own chat", async () => {
  const three = meeting("r1", "旧接口的去留", ["grok-5", "glm-5.1", "claude-opus-5-5"]), six = meeting("r2", "补偿还是重放", ["gpt-6.1-sol", "glm-5.1", "grok-5", "claude-opus-5-5", "glm-5.1", "grok-5"], { answering: 0 });
  const app = await panel({ stage: { managers: [office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { on: true }), ...three.desks, ...six.desks], { status: "running", rooms: [three.room, six.room] })] } });
  const strips = app.all(".strip");
  assert.equal(strips.length, 2, "several meetings of one office each have theirs");
  assert.deepEqual(texts(app, ".what"), ["旧接口的去留Grok 5 · GLM-5.1 · Opus 5.5", "补偿还是重放GPT-6.1-Sol 等 6 人"]);
  assert.deepEqual(strips.map((el) => el.querySelectorAll(".face").length), [3, 6]);
  assert.deepEqual(strips.map((el) => el.querySelectorAll(".busy").length), [1, 0], "dots while someone is answering");
  assert.equal(strips[0].querySelector(".into").getAttribute("href"), "/chat/login#conv:r1");
  assert.equal(strips[0].querySelector(".into").getAttribute("aria-label"), "会议：旧接口的去留，Grok 5 · GLM-5.1 · Opus 5.5");
  assert.equal(strips[0].querySelectorAll(".face")[1].getAttribute("href"), "/chat/login#desk:seat%3Ar1-1");
  assert.deepEqual(tips(app, ".face").slice(0, 2), ["Grok 5 · Grok\n在作答", "GLM-5.1 · ZCode\n已作答"]);
  assert.equal(names(app).length, 1, "who is only at a meeting has no second place among the desks");
  assert.match(app.all(".about")[0].getAttribute("aria-label"), /10 人在干活/, "everyone at a meeting counts, answering or not");
  const node = strips[0];
  three.room.status = "review";
  for (const d of three.desks) d.activities[0].status = "review";
  app.live.stage.managers[0].desks = [desk("a", "gpt-6.1-sol", { on: true }), ...three.desks, ...six.desks];
  await app.tick(2100);
  assert.ok(app.all(".strip")[0] === node, "between two rounds it stays where it is");
  assert.match(node.querySelector(".into").getAttribute("data-tip"), /这一轮答完了/);
});

test("with nobody at work the office that worked last stays open and the others are one line each", async () => {
  const app = await panel({ stage: { managers: [office("week", "周报整理", [desk("w", "grok-5", { min: 190 })], { updated: ago(190) }), office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { min: 12 })], { updated: ago(12) }), office("pay", "支付回调", [], { updated: ago(48) })] } });
  assert.deepEqual(texts(app, ".office .title b"), ["登录流程重构"]);
  assert.equal(app.all(".office time")[0].textContent, "12 分钟前");
  assert.deepEqual(app.all(".quiet").map((el) => el.textContent), ["周报整理3 小时", "支付回调48 分钟"]);
  assert.equal(app.all(".quiet")[0].getAttribute("href"), "/chat/week");
  assert.equal(app.all(".busy").length, 0, "and nothing moves");
});

test("someone who has just finished keeps their office open for a while, then it folds", async () => {
  const busy = office("pay", "支付回调", [desk("p", "glm-5.1", { on: true, min: 9 })]);
  const app = await panel({ stage: { managers: [busy, office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { min: 1 })], { updated: ago(1) })] } });
  assert.equal(app.all(".office").length, 2);
  await app.tick(5 * 60e3);
  assert.deepEqual(texts(app, ".office .title b"), ["支付回调"]);
  assert.deepEqual(texts(app, ".quiet b"), ["登录流程重构"]);
});

test("a list longer than the panel gets a row of marks, one per open office", async () => {
  const many = (n) => ({ managers: Array.from({ length: n }, (_, i) => office(`g${i}`, `办公室${i}`, [desk(`d${i}`, "grok-5", { on: true, min: 9 })])) });
  const app = await panel({ stage: many(3) });
  assert.equal(app.$("index").hidden, true);
  assert.equal(app.height(), 3 * 102 + 50);
  app.live.stage = many(8);
  await app.tick(2100);
  assert.equal(app.$("index").hidden, false);
  assert.deepEqual(app.all(".stop").map((el) => el.getAttribute("aria-label")), Array.from({ length: 8 }, (_, i) => `办公室${i}`));
  assert.deepEqual(app.all(".stop").map((el) => el.hasAttribute("data-in")), [true, true, true, true, true, false, false, false]);
  app.all(".stop")[7].click();
  assert.equal(app.$("list").scrollTop, 7 * 102);
  assert.ok(app.height() <= 640);
});

test("the window is as tall as what it shows and does not shrink while it is open", async () => {
  const two = office("login", "登录", [desk("a", "grok-5", { on: true })]), other = office("pay", "支付", [desk("b", "glm-5.1", { on: true })]);
  const app = await panel({ stage: { managers: [two, other] } });
  assert.equal(app.height(), 2 * 102 + 50);
  app.live.stage = { managers: [two] };
  await app.tick(2100);
  assert.equal(app.height(), 2 * 102 + 50);
  assert.equal(app.posts.length, 1, "nothing is said again while nothing changes");
  await app.show(false);
  await app.show(true);
  assert.equal(app.height(), 102 + 50, "the next opening fits what is there");
});

test("without an office it says how to get one; without an answer it offers another try", async () => {
  const empty = await panel({ stage: { managers: [], empty: "no_data" } });
  assert.match(empty.$("none").textContent, /^还没有人上班/);
  assert.equal(empty.$("none").querySelectorAll("img").length, 3);
  const app = await panel({ down: true });
  assert.equal(app.$("none").textContent, "没读到办公室重试");
  app.live.down = false;
  app.live.stage = { managers: [office("login", "登录", [desk("a", "grok-5", { on: true })])] };
  app.$("none").querySelector("button").click();
  await flush();
  assert.equal(app.$("none").hidden, true);
  assert.equal(app.all(".office").length, 1);
  // With offices already shown they stay, and only the bottom bar says they may be old.
  app.live.down = true;
  await app.tick(2100);
  assert.equal(app.all(".office").length, 1);
  assert.equal(app.$("system").textContent, "没读到最新情况");
  app.live.down = false;
  await app.tick(2100);
  assert.equal(app.$("system").textContent, "");
});

// ---- the bottom bar ----
const failedService = (error = "uv missing") => ({ status: { service: { state: "failed", error } } });
const said = (app) => texts(app, ".say");
const ways = (app) => app.all("#system .retry").map((el) => el.textContent);
const retry = (app) => app.all("#system .retry").find((el) => el.getAttribute("href") === "/app/upgrade-service").click();

test("an update stopped by the service upgrade is said once, and a retry stays in the panel", async () => {
  const app = await panel(failedService());
  assert.deepEqual([said(app), ways(app)], [["服务升级没成功"], ["重试"]]);
  assert.equal(app.all(".say")[0].getAttribute("data-tip"), "服务升级没成功\nuv missing", "why is on hover");
  await app.feed({ status: { ...failedService().status, update: { state: "failed", step: "service", error: "App 未更新" } } });
  assert.deepEqual(said(app), ["服务升级没成功"]);
  await app.feed({ status: { update: { state: "failed", step: "download", error: "下载失败" } } });
  assert.deepEqual(said(app), ["更新没成功"]);
  assert.equal(app.all("#system .retry")[0].getAttribute("href"), "/app/update");
  await app.feed({ status: { update: { state: "available", version: "9.9.9" }, service: { state: "ready" } } });
  assert.equal(app.$("system").textContent, "", "an update that is there to be had asks for nothing here");
});

test("the command to paste appears only after a retry ends in the same error", async () => {
  const app = await panel(failedService());
  await app.feed({});
  assert.deepEqual(ways(app), ["重试"]);
  // A read from before the retry is not its outcome.
  let release;
  app.live.held = new Promise((resolve) => { release = resolve; });
  await app.tick(6100);
  retry(app);
  app.live.held = null;
  release();
  await flush();
  assert.deepEqual(ways(app), ["重试"]);
  await app.feed({ status: { service: { state: "upgrading", error: null } } });
  assert.deepEqual([said(app), ways(app)], [["正在升级服务"], []]);
  await app.feed(failedService("network down"));
  assert.deepEqual(ways(app), ["重试"], "a different error is a first failure");
  retry(app);
  // A retry that fails at once leaves the status exactly as it was.
  await app.tick(2100);
  assert.deepEqual(ways(app), ["复制命令", "重试"], "and its outcome is read at the next turn, not the next slow one");
  const word = app.$("open-word");
  assert.equal(word.getAttribute("class"), null);
  app.voice({ follow: { group: "login" }, jobs: [] });
  assert.deepEqual(ways(app), ["停止收听", "复制命令", "重试"]);
  assert.equal(word.getAttribute("class"), "sr-only", "with three buttons the way in is only its mark, and keeps its name");
  assert.equal(word.textContent, "打开 AgentNave");
  app.voice({ follow: null, jobs: [] });
  assert.equal(word.getAttribute("class"), null);
  await app.feed(failedService("disk full"));
  assert.deepEqual(ways(app), ["重试"]);
  retry(app);
  await app.feed({ status: { service: { state: "done", error: null } } });
  await app.feed(failedService("disk full"));
  assert.deepEqual(ways(app), ["重试"], "a success starts over");
});

test("what is being read out can be stopped here, and only stopped", async () => {
  const app = await panel({ voice: { follow: { group: "login" }, jobs: [] } });
  assert.deepEqual(ways(app), ["停止收听"]);
  app.voice({ follow: null, jobs: [{ id: "m1", state: "speaking" }] });
  assert.deepEqual(ways(app), ["停止播放"]);
  app.all("#system .retry")[0].click();
  assert.deepEqual(app.posts.at(-1), ["/app/voice/player/command", { kind: "stop_all" }]);
  app.voice({ follow: null, jobs: [], error: "bad audio", can_stop: true });
  assert.deepEqual(ways(app), [], "a failed clip leaves nothing to stop");
  app.voice(null);
  assert.deepEqual(ways(app), []);
});

// ---- what is left ----
const account = (provider, used, more = {}) => ({ provider, account: "default", label: null, error: null, running: false, groups: used === null ? [] : [{ name: null, windows: [].concat(used).map((used_percent, i) => ({ minutes: i ? 10080 : 300, used_percent, resets_at: NOW + 3600e3 * (i + 1) })) }], ...more });
const quotas = (app) => app.all(".quota").map((el) => el.textContent);

test("the quota row gives each CLI's tightest pooled share, and leaves out who was never asked", async () => {
  const app = await panel({ quota: { accounts: [
    account("claude", [13, 95]), account("claude", [0, 65], { account: "personal", label: "个人" }), account("codex", null, { error: "查询超时" }), account("grok", null),
    account("deepseek", null, { error: "这个账号没有订阅额度", unsupported: true }),
  ] } });
  assert.deepEqual(quotas(app), ["20%", "—"]);
  const [claude, codex] = app.all(".quota");
  assert.match(claude.getAttribute("data-tip"), /^Claude Code 剩 20%\n每周 · 默认 5%，个人 35% · /);
  assert.equal(claude.getAttribute("href"), "/usage/");
  assert.equal(claude.hasAttribute("data-off"), false);
  assert.equal(codex.getAttribute("data-tip"), "Codex\n查询超时");
  await app.feed({ quota: { accounts: [account("codex", [40], { error: "查询超时" })] } });
  await app.tick(60e3);
  assert.deepEqual(quotas(app), ["60%"]);
  assert.match(app.all(".quota")[0].getAttribute("data-tip"), /显示上次结果：查询超时/);
  await app.feed({ quota: { accounts: [account("claude", null, { error: "这个账号没有订阅额度", unsupported: true })] } });
  await app.tick(60e3);
  assert.equal(app.$("quotas").hidden, true);
});

test("used up and frozen are greyed with when they are back, and say no more unless asked", async () => {
  const until = new Date(NOW + 8 * 3600e3).toISOString();
  const app = await panel({ quota: { accounts: [account("claude", [100]), account("codex", [83]), account("grok", [10])] }, health: { providers: { grok: { frozen: { "*": { "*": until } } } }, accounts: {} } });
  const [claude, codex, grok] = app.all(".quota");
  assert.match(claude.textContent, /^\d\d:\d\d 恢复$/);
  assert.equal(codex.textContent, "17%", "running low is only a shorter ring");
  assert.equal(grok.textContent, "");
  assert.equal(grok.querySelectorAll(".flake").length, 1);
  assert.deepEqual([claude, codex, grok].map((el) => el.hasAttribute("data-off")), [true, false, true]);
  assert.match(grok.getAttribute("data-tip"), /^Grok CLI 已冻结/);
  assert.equal(grok.getAttribute("href"), "/settings/#apps");
  assert.equal(app.all("[data-tone]").length, 0, "no state has a colour of its own");
});

test("one account or model out of several does not grey its CLI", async () => {
  const until = new Date(NOW + 3600e3).toISOString(), quota = { accounts: [account("claude", [30]), account("claude", [50], { account: "a1", label: "工作" })] };
  const app = await panel({ quota, health: { providers: { claude: { accounts: { a1: { default: { code: "quota", until } } }, models: { "claude-opus-5-5": { code: "quota", until } } } }, accounts: { a1: "工作" } } });
  assert.deepEqual(quotas(app), ["60%"]);
  assert.equal(app.all(".quota")[0].hasAttribute("data-off"), false);
  assert.match(app.all(".quota")[0].getAttribute("data-tip"), /工作.*额度用完/s);
});

test("more than five CLIs drop their words, and more than seven their numbers, so that the row still fits", async () => {
  const providers = ["claude", "codex", "antigravity", "grok", "deepseek", "zcode", "pi"];
  const app = await panel({ quota: { accounts: providers.map((one, i) => account(one, [i ? 10 * i : 100])) } });
  assert.deepEqual(quotas(app), ["", "90", "80", "70", "60", "50", "40"]);
  assert.equal(app.$("quotas").getAttribute("data-tight"), "numbers");
  assert.match(app.all(".quota")[0].getAttribute("aria-label"), /Claude Code 剩 0%/);
  app.live.quota = { accounts: [...providers, "codebuddy"].map((one, i) => account(one, [i ? 10 * i : 100])) };
  await app.tick(62e3);
  assert.deepEqual(quotas(app), Array(8).fill(""));
  assert.equal(app.$("quotas").getAttribute("data-tight"), "rings");
  assert.equal(app.all(".quota .left").length, 7, "a ring for each that has any left");
  assert.match(app.all(".quota")[7].getAttribute("aria-label"), /CodeBuddy.* 剩 30%/);
});

// ---- what it costs ----
test("one timer reads everything: twelve seconds open take few requests, hidden none", async () => {
  const app = await panel({ stage: { managers: [office("login", "登录", [desk("a", "grok-5", { on: true })])] } });
  await app.tick(11900);
  const count = (path) => app.calls.filter((one) => one === path).length;
  assert.deepEqual(["/app/stage", "/app/status", "/app/provider-health", "/app/usage/quota", "/app/voice/player"].map(count), [6, 2, 2, 1, 1]);
  assert.equal(app.calls.filter((path) => /seat-picks|scores|\/app\/voice$/.test(path)).length, 0);
  await app.show(false);
  const calls = app.calls.length, posts = app.posts.length;
  await app.tick(120e3);
  assert.equal(app.calls.length, calls);
  assert.equal(app.posts.length, posts);
  await app.show(true);
  assert.deepEqual(app.calls.slice(calls).sort(), ["/app/provider-health", "/app/stage", "/app/status", "/app/usage/quota"], "opening reads it all once");
});

test("quota being looked up is read again at once, then left alone", async () => {
  const app = await panel({ quota: { accounts: [account("claude", null, { running: true })] } });
  await app.tick(4100);
  assert.equal(app.calls.filter((path) => path === "/app/usage/quota").length, 3);
  app.live.quota = { accounts: [account("claude", [40])] };
  await app.tick(20e3);
  assert.equal(app.calls.filter((path) => path === "/app/usage/quota").length, 4);
  assert.deepEqual(quotas(app), ["60%"]);
});

// ---- reading it without seeing it ----
test("a screen reader hears that someone stopped, not how, and every control has a name", async () => {
  const at = (on) => ({ managers: [office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { on, result: "failed" })])] });
  const app = await panel({ stage: at(true), quota: { accounts: [account("claude", [40])] } });
  assert.equal(app.$("announce").textContent, "");
  app.live.stage = at(false);
  await app.tick(2100);
  assert.equal(app.$("announce").textContent, "登录流程重构：GPT-6.1-Sol 结束了");
  for (const el of app.all("a, button").filter((el) => !el.hidden)) assert.ok(el.getAttribute("aria-label") || el.textContent.trim(), `${el.tagName}.${el.className} has no name`);
});

const teller = (app) => (name, target, clientX, clientY) => { for (const fn of app.doc.listeners[name]) fn({ target, clientX, clientY }); };

test("opened again, nothing looks pointed at until the pointer has moved, whatever it was on", async () => {
  const app = await panel({ quota: { accounts: [account("claude", [40])] }, stage: { managers: [
    office("login", "登录流程重构", [...Array.from({ length: 8 }, (_, i) => desk(`d${i}`, "grok-5", { on: true })), ...meeting("r1", "去留", ["grok-5", "glm-5.1"]).desks], { status: "running", rooms: [meeting("r1", "去留", ["grok-5", "glm-5.1"]).room] }),
    office("site", "官网改版", [])] } });
  const card = app.$("tip"), tell = teller(app), pointing = () => app.root.hasAttribute("data-pointer");
  const all = app.all("[data-tip]");
  for (const kind of [".about", "a.seat", ".into", ".face", ".quota", ".gear"]) assert.ok(all.some((el) => el === app.all(kind)[0]), `${kind} has a card`);
  tell("pointermove", all[0], 1, 1);
  for (const [i, el] of all.entries()) {
    tell("pointermove", el, 100 + i, 50);
    tell("pointerover", el);
    await app.tick(300);
    assert.equal(card.hidden, false, "its card shows");
    el.focus(); // clicked
    await app.show(false);
    assert.deepEqual([card.hidden, pointing()], [true, false]);
    assert.ok(app.doc.activeElement !== el, "and what was clicked does not keep the focus");
    await app.show(true);
    // What WebKit reports of a pointer it still believes there.
    tell("pointerover", el);
    tell("pointermove", el, 100 + i, 50);
    tell("pointerover", el);
    await app.tick(2300);
    assert.deepEqual([card.hidden, pointing()], [true, false]);
  }
  tell("pointermove", all[0], 300, 60);
  assert.equal(pointing(), true, "the first real move is enough");
  await app.tick(300);
  assert.equal(card.hidden, false, "also for what the pointer is already on");
});

test("an answer that comes once the panel is hidden leaves nothing behind for the next opening", async () => {
  const three = ["a", "b", "c"].map((id) => office(id, `办公室${id}`, [desk(`${id}1`, "grok-5", { on: true })], { status: "running" }));
  const app = await panel({ stage: { managers: three } }), heights = () => app.posts.filter(([path]) => path === "/app/window/panel").length;
  const full = app.height();
  let answer;
  app.live.held = new Promise((resolve) => { answer = resolve; });
  await app.tick(2100); // asked, not yet answered
  await app.show(false);
  const said = heights();
  app.live.held = null;
  answer();
  await flush();
  app.context.dispatchEvent({ type: "agentnave:model-names" });
  await flush();
  assert.equal(heights(), said, "hidden, it asks for no height");
  app.live.stage = { managers: [three[2]] };
  await app.show(true);
  await app.tick(20);
  assert.equal(app.height(), full - 2 * 102, "and opens as tall as what it then shows");
});

test("opening shows the first answer, not what was there before, and waits no longer than a moment for it", async () => {
  const app = await panel({ stage: { managers: [office("login", "登录流程重构", [desk("a", "grok-5", { on: true })])] } }), armed = () => app.root.hasAttribute("data-panel-arm");
  await app.show(false);
  assert.equal(armed(), true);
  let answer;
  app.live.held = new Promise((resolve) => { answer = resolve; });
  app.live.stage = { managers: [office("site", "官网改版", [desk("b", "glm-5.1", { on: true })])] };
  await app.show(true);
  await app.tick(100);
  assert.equal(armed(), true, "the old content does not show");
  app.live.held = null;
  answer();
  await flush();
  assert.deepEqual([armed(), texts(app, ".title")], [false, ["官网改版"]]);
  await app.show(false);
  app.live.held = new Promise(() => {});
  await app.show(true);
  await app.tick(260);
  assert.equal(armed(), false, "an answer that does not come does not keep it empty");
});

test("every hover style waits for the pointer to move", () => {
  const css = readFileSync(`${__dirname}/../panel.css`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const hovers = [...css.matchAll(/([^{}]+)\{[^{}]*\}/g)].flatMap(([, selector]) => selector.split(/,(?![^(]*\))/)).filter((one) => one.includes(":hover"));
  assert.ok(hovers.length > 3);
  for (const one of hovers) assert.match(one.trim(), /^:root\[data-pointer\] /);
});

test("Escape puts the panel away, and only Escape", async () => {
  const app = await panel(), press = (key) => { let taken = false; for (const fn of app.doc.listeners.keydown) fn({ key, preventDefault() { taken = true; } }); return taken; };
  const closes = () => app.posts.filter(([path]) => path === "/app/window/close").length;
  assert.equal(press("Tab"), false);
  assert.equal(closes(), 0);
  assert.equal(press("Escape"), true, "taken, so the system does not beep");
  assert.equal(closes(), 1);
});

test("the hover card shows after a moment, at once on keyboard focus, and leaves with what it was about", async () => {
  const app = await panel({ stage: { managers: [office("login", "登录流程重构", [desk("a", "gpt-6.1-sol", { on: true, title: "修登录超时" })])] } });
  const seat = app.all(".seat")[0], card = app.$("tip"), tell = teller(app);
  tell("pointermove", app.$("list"), 5, 5);
  tell("pointermove", app.$("list"), 6, 5);
  tell("pointerover", seat.querySelector(".who"));
  await app.tick(200);
  assert.equal(card.hidden, true);
  await app.tick(100);
  assert.equal(card.hidden, false);
  assert.match(card.textContent, /^GPT-6.1-Sol · Codex在干活 · 修登录超时/);
  tell("pointerover", app.$("list"));
  assert.equal(card.hidden, true);
  seat.focus();
  tell("focusin", seat);
  await app.tick(1);
  assert.equal(card.hidden, false);
  app.live.stage = { managers: [] };
  await app.tick(2100);
  assert.equal(card.hidden, true);
});

test("the panel speaks English throughout when the App does", async () => {
  const room = meeting("r1", "Fate of the old endpoint", ["grok-5", "glm-5.1", "claude-opus-5-5", "gpt-6.1-sol"]);
  const app = await panel({ english: true, stage: { managers: [office("login", "Login rework", [...Array.from({ length: 7 }, (_, i) => desk(`d${i}`, "grok-5", { on: true, min: 5, title: `t${i}` })), ...room.desks], { rooms: [room.room], status: "running" }), office("pay", "Lost payments", [], { updated: ago(48) })] },
    ...failedService(), quota: { accounts: [account("claude", [100]), account("codex", [40])] } });
  app.voice({ follow: { group: "login" }, jobs: [] });
  const words = [app.doc.body.textContent, ...app.all("*").flatMap((el) => ["aria-label", "title", "data-tip"].map((name) => el.getAttribute(name) || ""))].join("\n");
  assert.doesNotMatch(words, /\p{Script=Han}/u);
  assert.match(words, /2 more/);
  assert.match(words, /Grok 5 and 3 more/);
  assert.match(words, /Back \d\d:\d\d/);
});

test("panel applies resolved_language from agentnave:preferences without reloading or trusting navigator.language", async () => {
  const app = await panel({
    stage: { managers: [office("login", "Login rework", [desk("a", "gpt-6.1-sol", { on: true, min: 5, title: "Fix timeout" })])] },
    ...failedService("uv missing"),
    quota: { accounts: [account("claude", [40])] },
  });
  // Simulate navigator.language being zh-CN while Rust resolved system language to English.
  app.context.navigator.language = "zh-CN";
  assert.equal(app.root.lang, "zh-CN");
  assert.equal(app.$("open-word").textContent, "打开 AgentNave");
  assert.equal(app.all(".gear")[0].getAttribute("data-tip"), "设置");
  assert.deepEqual(said(app), ["服务升级没成功"]);
  assert.match(app.all(".quota")[0].getAttribute("data-tip"), /^Claude Code 剩 60%/);

  app.context.dispatchEvent(new app.context.CustomEvent("agentnave:preferences", {
    detail: { language: "system", resolved_language: "en" },
  }));
  assert.equal(app.root.lang, "en");
  assert.equal(app.root.dataset.lang, "system");
  assert.equal(app.$("open-word").textContent, "Open AgentNave");
  assert.equal(app.all(".gear")[0].getAttribute("data-tip"), "Settings");
  assert.equal(app.all(".gear")[0].getAttribute("aria-label"), "Settings");
  assert.deepEqual(said(app), ["Service not upgraded"]);
  assert.deepEqual(ways(app), ["Retry"]);
  assert.match(app.all(".quota")[0].getAttribute("data-tip"), /^Claude Code: 60% left/);
  assert.match(app.all(".seat")[0].getAttribute("aria-label"), /Working/);

  // Empty state also re-renders when language changes.
  app.live.stage = { managers: [] };
  await app.tick(2100);
  assert.match(app.$("none").textContent, /^Nobody at work yet/);

  // Hidden panel receives preferences broadcast and shows the new language once reopened.
  await app.show(false);
  app.context.dispatchEvent(new app.context.CustomEvent("agentnave:preferences", {
    detail: { language: "zh", resolved_language: "zh-CN" },
  }));
  assert.equal(app.root.lang, "zh-CN");
  assert.equal(app.$("open-word").textContent, "打开 AgentNave");
  await app.show(true);
  assert.match(app.$("none").textContent, /^还没有人上班/);
  assert.deepEqual(said(app), ["服务升级没成功"]);
  assert.equal(app.all(".gear")[0].getAttribute("data-tip"), "设置");
});

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { common } = require("./helpers/common.cjs");
const { dom, flush } = require("./helpers/voice.cjs");

const source = (name) => readFileSync(`${__dirname}/../${name}`, "utf8");
const text = (node) => (typeof node === "string" ? node : node.children?.length ? node.children.filter(Boolean).map(text).join("|") : node.textContent || "");
const find = (node, match) => (!node || typeof node === "string" ? []
  : [...(match(node) ? [node] : []), ...(node.children || []).flatMap((child) => find(child, match))]);

function clock() {
  const timers = new Map();
  let now = 0, id = 0;
  return {
    setTimeout: (fn, delay) => { timers.set(++id, { fn, at: now + (delay || 0) }); return id; },
    clearTimeout: (timer) => timers.delete(timer),
    tick(ms) {
      const end = now + ms;
      for (;;) {
        const [next] = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at);
        if (!next) break;
        timers.delete(next[0]);
        now = next[1].at;
        next[1].fn();
      }
      now = end;
    },
  };
}

// ---------------------------------------------------------------- section loader
function loader() {
  const { h } = dom(), time = clock(), observers = new Set();
  const classes = () => {
    const set = new Set();
    return { add: (name) => set.add(name), remove: (name) => set.delete(name), contains: (name) => set.has(name) };
  };
  const pane = Object.assign(h("section"), { classList: classes() });
  const box = { childElementCount: 0, textContent: "" };
  const notice = { classList: classes() };
  const elements = { "pane-voice": pane, "voice-settings": box, notice };
  const AN = { h: (...args) => Object.assign(h(...args), { classList: classes() }), L: (zh) => zh, art: { url: (path) => path } };
  const context = vm.createContext({
    AN, window: {}, document: { getElementById: (id) => elements[id] || null },
    setTimeout: time.setTimeout, clearTimeout: time.clearTimeout,
    MutationObserver: class { constructor(fn) { this.fn = fn; } observe() { observers.add(this); } disconnect() { observers.delete(this); } },
  });
  vm.runInContext(source("pane-loader.js"), context);
  return {
    pane, time,
    show: () => context.window.AgentNavePaneLoader.show("voice"),
    mounted: () => pane.children.filter((child) => !child.removed).length,
    loading: () => pane.classList.contains("is-loading"),
    arrive() { box.childElementCount = 1; for (const observer of observers) observer.fn(); },
  };
}

test("a section that answers at once never shows the loader", () => {
  const app = loader();
  app.show();
  assert.equal(app.loading(), false);
  app.time.tick(100);
  app.arrive();
  app.time.tick(5000);
  assert.equal(app.mounted(), 0);
  assert.equal(app.loading(), false);
});

test("a slow section shows the loader after a short wait and keeps it briefly", () => {
  const app = loader();
  app.show();
  app.show();
  app.time.tick(149);
  assert.equal(app.mounted(), 0);
  app.time.tick(1);
  assert.equal(app.mounted(), 1, "two calls during the wait mount one loader");
  assert.equal(app.loading(), true);
  app.time.tick(50);
  app.arrive();
  app.time.tick(349);
  assert.equal(app.loading(), true, "it stays 400ms once shown");
  app.time.tick(1 + 260);
  assert.equal(app.loading(), false);
  assert.equal(app.mounted(), 0);
});

test("a section that never answers is uncovered in the end", () => {
  const app = loader();
  app.show();
  app.time.tick(150 + 59999);
  assert.equal(app.loading(), true);
  app.time.tick(1 + 260);
  assert.equal(app.loading(), false);
});

// ---------------------------------------------------------------- install timeout copy
test("the install timeout points at the settings section by its real name", async () => {
  const context = vm.createContext({
    document: { documentElement: { lang: "zh", dataset: {}, classList: { toggle() {} } }, hidden: false, querySelectorAll: () => [], querySelector: () => null, addEventListener() {} },
    window: { ANAppearance: { applyTheme() {}, reducedMotion: { matches: true } }, addEventListener() {}, dispatchEvent() {} },
    CustomEvent: class {}, localStorage: { getItem() {}, setItem() {} }, setInterval() {}, setTimeout: (fn) => queueMicrotask(fn),
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, service: { state: "installing" } }) }),
  });
  vm.runInContext(source("common.js"), context);
  const label = source("settings.html").match(/id="nav-about"[^>]*>([^<]+)</)[1];
  await assert.rejects(context.window.AN.installService(), (error) => error.message.includes(`“设置 → ${label}”`));
});

// ---------------------------------------------------------------- usage range switch
async function usage() {
  const { h, document } = dom(), time = clock(), requests = [];
  const byId = new Map();
  document.getElementById = (id) => {
    if (!byId.has(id)) byId.set(id, h("div"));
    return byId.get(id);
  };
  document.querySelectorAll = () => [];
  const AN = {
    ...common(), h, L: (zh) => zh, relTime: () => "刚刚", isHidden: () => false, onVisibility() {}, fullModelNames: () => false,
    hostTile: () => h("span"), cliName: (value) => value, modelName: (value) => value, post: async () => ({}),
    load: (path) => new Promise((resolve, reject) => requests.push({ path, resolve, reject })),
  };
  const context = vm.createContext({
    AN, document, window: { addEventListener() {} }, Intl, queueMicrotask,
    localStorage: { getItem: () => JSON.stringify({ view: "projects" }), setItem() {} },
    setTimeout: time.setTimeout, clearTimeout: time.clearTimeout,
  });
  for (const file of ["usage-picker.js", "usage-chart.js", "usage.js"]) vm.runInContext(source(file), context);
  const body = document.getElementById("u-body");
  const answer = async (index, name) => {
    const range = requests[index].path.split("=")[1];
    requests[index].resolve({ range, updated_at: 1, projects: [{ key: name, label: name, total: {} }] });
    await flush();
  };
  return {
    requests, answer, body,
    async fail(index) { requests[index].reject(new Error()); await flush(); },
    shown: () => text(body),
    busy: () => body.attributes["aria-busy"],
    label: () => document.getElementById("u-updated").textContent,
    range(value) { document.getElementById("u-range").listeners.click({ target: { closest: () => ({ dataset: { range: value } }) } }); },
  };
}

test("switching the usage range keeps the last numbers until the new ones arrive", async () => {
  const app = await usage();
  assert.equal(app.shown(), "", "the first load starts empty");
  assert.equal(app.busy(), "false");
  await app.answer(0, "week");
  assert.match(app.shown(), /week/);
  const cards = app.body.children;

  app.range("30d");
  assert.equal(app.body.children, cards, "nothing is redrawn while waiting");
  assert.equal(app.busy(), "true");
  assert.equal(app.label(), "读取中…");

  app.range("today");
  await app.answer(2, "day");
  assert.match(app.shown(), /day/);
  assert.equal(app.busy(), "false");
  await app.answer(1, "month");
  assert.match(app.shown(), /day/, "a late answer for a range left behind is ignored");
});

test("a range that cannot be read does not leave another range's numbers up", async () => {
  const app = await usage();
  await app.answer(0, "week");
  app.range("30d");
  await app.fail(1);
  assert.doesNotMatch(app.shown(), /week/);
  assert.match(app.shown(), /暂时读不到用量/);
  assert.equal(app.busy(), "false");
});

test("a first load that fails says so", async () => {
  const app = await usage();
  await app.fail(0);
  assert.match(app.shown(), /暂时读不到用量/);
});

// ---------------------------------------------------------------- menu bar panel
async function panel({ voice = { enabled: true, engine: "elevenlabs", keys: { elevenlabs: true } }, english = false, hostTile } = {}) {
  const surface = dom(), { h, nodes, document, elements } = surface, events = {};
  let status = {}, held = null;
  const reply = (value) => structuredClone(value);
  const L = (zh, en) => (english ? en : zh);
  const tiles = [];
  const AN = {
    ...common(english), h, L, $: (id) => document.getElementById(id), href: (path) => path,
    art: { character: () => "default", head: () => h("span.head") }, themeSwitch: () => h("span.theme"),
    hostTile: hostTile || ((provider, label) => { tiles.push([provider, label]); return h(`span.avatar.cli-mark.${provider}`); }),
    load: async (path) => {
      if (path === "/app/voice") return voice;
      if (path === "/app/voice/player") return null;
      if (path === "/app/stage") return { managers: [], counts: { running: 0 }, empty: null };
      const now = reply(status);
      if (held) await held;
      return now;
    },
    setText: (el, value) => { el.textContent = value; },
    setAttr: (el, key, value) => (value == null ? el.removeAttribute(key) : el.setAttribute(key, value)),
    setClass: (el, value) => { el.className = value; }, reconcile: (el, children) => { el.children = children; },
    stickyOrder: () => [], activities: (d) => d.activities || [], dozing: () => false, urgent: () => false, poll: (fn) => { queueMicrotask(fn); return fn; },
  };
  const context = vm.createContext({
    AN, document, URLSearchParams, location: { search: "" }, structuredClone,
    addEventListener: (name, fn) => { events[name] = fn; }, setTimeout() {}, clearTimeout() {},
    fetch: async () => ({ ok: true, json: async () => ({}) }),
  });
  for (const file of ["voice-menu.js", "panel.js"]) vm.runInContext(source(file), context);
  await flush(); await flush();
  const notices = () => elements.get("notices")?.children || [];
  const links = () => notices().flatMap((card) => find(card, (node) => node.tag === "a.notice-action"));
  return {
    nodes, context, tiles,
    async feed(next) { status = next; await context.refresh(); },
    // A status read that was already on its way when something else happened.
    async inFlight(during) {
      let release;
      held = new Promise((resolve) => { release = resolve; });
      const reading = context.refresh();
      during();
      held = null;
      release();
      await reading;
    },
    titles: () => notices().map((card) => find(card, (node) => node.tag === "strong")[0].textContent),
    actions: () => links().map((link) => link.textContent),
    retry: () => links().find((link) => link.attributes.href === "/app/upgrade-service").listeners.click(),
    listen: async (snapshot) => { events["agentnave:voice-player"]({ detail: AN.voiceState({ jobs: [], state: "idle", ...snapshot }) }); await flush(); },
  };
}

const failedService = (error = "uv missing") => ({ service: { state: "failed", error } });

test("an update stopped by the service upgrade shows only the service card", async () => {
  const app = await panel();
  await app.feed({ ...failedService(), update: { state: "failed", step: "service", error: "本机服务升级失败，App 未更新" } });
  assert.deepEqual(app.titles(), ["升级本机服务失败"]);
  await app.feed({ ...failedService(), update: { state: "failed", step: "download", error: "下载失败" } });
  assert.deepEqual(app.titles(), ["更新失败", "升级本机服务失败"], "another cause keeps its own card");
  await app.feed({ update: { state: "failed", step: "service", error: "本机服务升级失败，App 未更新" } });
  assert.deepEqual(app.titles(), ["更新失败"], "without a service card the update card stays");
});

test("the command to paste appears only after a retry ends in the same error", async () => {
  const app = await panel();
  await app.feed(failedService());
  assert.deepEqual(app.actions(), ["重试"]);
  await app.feed(failedService());
  assert.deepEqual(app.actions(), ["重试"]);

  await app.inFlight(() => app.retry());
  assert.deepEqual(app.actions(), ["重试"], "a read from before the retry is not its outcome");
  await app.feed({ service: { state: "upgrading", error: null } });
  await app.feed(failedService("network down"));
  assert.deepEqual(app.actions(), ["重试"], "a different error is a first failure");

  app.retry();
  // A retry that fails at once leaves the status exactly as it was.
  await app.feed(failedService("network down"));
  assert.deepEqual(app.actions(), ["复制命令", "重试"]);
  await app.feed(failedService("disk full"));
  assert.deepEqual(app.actions(), ["重试"]);
  app.retry();
  await app.feed({ service: { state: "upgrading", error: null } });
  await app.feed(failedService("disk full"));
  assert.deepEqual(app.actions(), ["复制命令", "重试"]);

  await app.feed({ service: { state: "done", error: null } });
  await app.feed(failedService("disk full"));
  assert.deepEqual(app.actions(), ["重试"], "a success starts over");
});

for (const [english, tip] of [[false, "请先在 设置 → 语音 中配置密钥"], [true, "Configure an API key in Settings → Voice first"]]) {
  test(`a Listen button disabled for want of a key says why (${english ? "en" : "zh"})`, async () => {
    const app = await panel({ english });
    app.context.drawListen(app.context.listenButton(), { group: "g", room: "r" });
    const button = app.nodes.filter((node) => node.tag === "button.voice-listen").at(-1);
    const draw = () => app.context.drawListen(button);

    await app.listen({ enabled: true, ready: false });
    draw();
    assert.equal(button.disabled, true);
    assert.equal(button.attributes.title, tip);

    await app.listen({ enabled: true, ready: true });
    draw();
    assert.equal(button.disabled, false);
    assert.equal(button.attributes.title, undefined);

    await app.listen({ enabled: true, ready: false, error_source: "load" });
    draw();
    assert.equal(button.attributes.title, undefined, "a failed settings read is not a missing key");
  });
}

test("desk cells render CLI via hostTile with accessible full name and omit it when already in the model name", async () => {
  const app = await panel();
  const makeDesk = (key, provider, cli, model) => ({
    key, kind: "task", provider, model, status: "running", last_active: "2026-12-26T15:00:00Z",
    identity: { key, provider, cli, model, model_short: model, model_source: "requested", handle: `@${model}·${cli}`, handle_short: `@${model}·${cli}` },
  });

  // Model name does not contain CLI: renders hostTile icon with full CLI tooltip and screen-reader label.
  const codexCell = app.context.createCell();
  app.context.updateCell(codexCell, "g1", makeDesk("d1", "codex", "Codex", "gpt-6.1-sol"));
  assert.equal(codexCell.name.textContent, "GPT-6.1-Sol");
  assert.equal(codexCell.cli.hidden, false);
  assert.equal(codexCell.cli.getAttribute("role"), "img");
  assert.equal(codexCell.cli.getAttribute("title"), "Codex");
  assert.equal(codexCell.cli.getAttribute("aria-label"), "Codex");
  assert.equal(codexCell.cli.children.length, 1);
  assert.equal(codexCell.cli.children[0].tag, "span.avatar.cli-mark.codex");
  assert.equal(codexCell.cli.children[0].getAttribute("aria-hidden"), "true");
  assert.deepEqual(app.tiles, [["codex", "Codex"]]);

  // Same provider/CLI on re-poll reuses the existing icon node.
  app.context.updateCell(codexCell, "g1", makeDesk("d1", "codex", "Codex", "gpt-6.1-sol"));
  assert.equal(app.tiles.length, 1);

  // Model name already contains the CLI name as a standalone word: omit the redundant CLI icon.
  const grokCell = app.context.createCell();
  app.context.updateCell(grokCell, "g1", makeDesk("d2", "grok", "Grok", "grok-5-fast"));
  assert.equal(grokCell.name.textContent, "Grok 5 Fast");
  assert.equal(grokCell.cli.hidden, true);
  assert.equal(grokCell.cli.children.length, 0);
  assert.equal(grokCell.cli.getAttribute("title"), undefined);
  assert.equal(grokCell.cli.getAttribute("aria-label"), undefined);

  // Same model running on another CLI still shows that CLI's icon.
  app.context.updateCell(grokCell, "g1", makeDesk("d2", "opencode", "OpenCode", "grok-5-fast"));
  assert.equal(grokCell.cli.hidden, false);
  assert.equal(grokCell.cli.getAttribute("title"), "OpenCode");
  assert.equal(grokCell.cli.getAttribute("aria-label"), "OpenCode");

  // Substring inside another word ("pi" in "rapid") is not treated as the CLI name.
  const piCell = app.context.createCell();
  app.context.updateCell(piCell, "g1", makeDesk("d3", "pi", "Pi", "rapid-2"));
  assert.equal(piCell.cli.hidden, false);
  assert.equal(piCell.cli.getAttribute("title"), "Pi");
  assert.equal(piCell.cli.getAttribute("aria-label"), "Pi");
});

// ---------------------------------------------------------------- quota strip
test("the panel's quota strip shows each CLI's tightest pooled share left and refreshes on demand", async () => {
  const { h, document, elements } = dom();
  const answers = [], posts = [];
  const AN = {
    h, L: (zh) => zh, href: (path) => path, cliName: (p) => ({ claude: "Claude Code", codex: "Codex" })[p] || p,
    hostTile: (p) => h(`span.avatar.${p}`), isHidden: () => false, onVisibility() {},
    load: (path) => new Promise((resolve) => answers.push({ path, resolve })),
    post: (path) => { posts.push(path); return new Promise(() => {}); },
  };
  const context = vm.createContext({ AN, document, Date, Intl, setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(source("quota-format.js"), context);
  vm.runInContext(source("panel-quota.js"), context);
  const now = Date.now();
  answers[0].resolve({ accounts: [
    { provider: "claude", account: "default", label: null, error: null, running: false, groups: [{ name: null, windows: [
      { minutes: 300, used_percent: 13, resets_at: now + 3600000 },
      { minutes: 10080, used_percent: 95, resets_at: now + 2 * 86400000 },
    ] }] },
    { provider: "codex", label: null, error: "查询超时", running: false, groups: [] },
    { provider: "grok", label: null, error: null, running: false, groups: [] },
    { provider: "claude", account: "personal", label: "个人", error: null, running: false, groups: [{ name: null, windows: [
      { minutes: 10080, used_percent: 65, resets_at: now + 3 * 86400000 },
    ] }] },
  ] });
  await flush(); await flush();
  const strip = elements.get("quota");
  assert.equal(strip.hidden, false);
  const items = elements.get("quota-items").children;
  assert.equal(items.length, 2, "one mark per CLI; a CLI never answered stays out");
  assert.equal(text(items[0]), "|20|%");
  assert.equal(items[0].getAttribute("data-tone"), "warn");
  assert.match(items[0].getAttribute("title"), /^Claude Code：每周剩余 20%（默认 5%，个人 35%），/);
  assert.equal(items[0].getAttribute("href"), "/usage/");
  assert.equal(text(items[1]), "|—");
  assert.equal(items[1].getAttribute("title"), "Codex：查询超时");
  elements.get("quota-refresh").listeners.click();
  assert.deepEqual(posts, ["/app/usage/quota/refresh"]);
});

test("the panel's quota strip skips accounts without a subscription and keeps a failed look's last answer", async () => {
  const { h, document, elements } = dom();
  const answers = [];
  const AN = {
    h, L: (zh) => zh, href: (path) => path, cliName: (p) => ({ claude: "Claude Code", codex: "Codex" })[p] || p,
    hostTile: (p) => h(`span.avatar.${p}`), isHidden: () => false, onVisibility() {},
    load: (path) => new Promise((resolve) => answers.push({ path, resolve })),
    post: () => new Promise(() => {}),
  };
  const context = vm.createContext({ AN, document, Date, Intl, setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(source("quota-format.js"), context);
  vm.runInContext(source("panel-quota.js"), context);
  answers[0].resolve({ accounts: [
    { provider: "claude", account: "default", label: null, error: "这个账号没有订阅额度", unsupported: true, running: false, groups: [] },
    { provider: "codex", account: "default", label: null, error: "查询超时", running: false, groups: [{ name: null, windows: [
      { minutes: 300, used_percent: 40, resets_at: null },
    ] }] },
  ] });
  await flush(); await flush();
  const items = elements.get("quota-items").children;
  assert.equal(items.length, 1, "no mark for an account without a subscription");
  assert.equal(text(items[0]), "|60|%");
  assert.equal(items[0].getAttribute("data-tone"), "ok");
  assert.equal(items[0].getAttribute("title"), "Codex：5 小时剩余 60%（显示上次结果：查询超时）");

  // Only accounts without a subscription: no strip.
  const { h: h2, document: document2, elements: elements2 } = dom();
  const again = [];
  const context2 = vm.createContext({ AN: { ...AN, h: h2, hostTile: (p) => h2(`span.avatar.${p}`), load: (path) => new Promise((resolve) => again.push({ path, resolve })) }, document: document2, Date, Intl, setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(source("quota-format.js"), context2);
  vm.runInContext(source("panel-quota.js"), context2);
  again[0].resolve({ accounts: [
    { provider: "claude", account: "default", label: null, error: "这个账号没有订阅额度", unsupported: true, running: false, groups: [] },
  ] });
  await flush(); await flush();
  assert.equal(elements2.get("quota").hidden, true);
  assert.equal(elements2.get("quota-items").children.length, 0);
});

// ---------------------------------------------------------------- decision-model strip
test("the panel's decision strip shows only in decision mode, the newest two things the decision model did, a new one sliding in below", async () => {
  const { h: rawH, document, elements } = dom();
  const answers = [], timers = [], stored = [];
  let hCalls = 0, tileCalls = 0, avatarCalls = 0;
  const h = (...args) => { hCalls++; return rawH(...args); };
  const Avatars = { create: (_k, _s, _m, cls) => { avatarCalls++; return rawH(`span.${cls}`); } };
  const window = { Avatars };
  let again = null;
  const AN = {
    h, L: (zh) => zh, href: (path) => path, cliName: (p) => ({ claude: "Claude Code" })[p] || p, modelName: (model) => model,
    hostTile: (p) => { tileCalls++; return h(`span.avatar.${p}`); }, isHidden: () => false, onVisibility: (fn) => { again = fn; },
    load: (path) => new Promise((resolve) => answers.push({ path, resolve })),
  };
  const context = vm.createContext({ AN, Avatars, window, document, Date, localStorage: { setItem: (k, v) => stored.push([k, v]) }, setTimeout: (fn, ms) => timers.push({ fn, ms }), clearTimeout() {} });
  vm.runInContext(source("seat-picks-logic.js"), context);
  context.SeatPickLogic = window.SeatPickLogic;
  vm.runInContext(source("panel-decision.js"), context);
  const answer = async (picks, scores) => {
    const [a, b] = answers.splice(0, 2);
    assert.deepEqual([a.path, b.path], ["/app/seat-picks", "/app/scores"]);
    a.resolve(picks); b.resolve(scores);
    await flush(); await flush();
  };
  const now = Date.now();
  const seat = { id: "explorer-easy", name: "通用探索", kind: "explorer", probability: 0.9,
    candidates: [{ provider: "claude", instance: null, model: "claude-sonnet-5-5", effort: "high", account: null, status: "first", reason: null, resets_at: null, by: null }] };
  const picked = { id: "a", at: now - 2000, host: "claude", mode: "t3", access: "read", task: "t", decider: { source: "gemini", model: "gemini-x" }, error: null, outcome: "picked", picked: "explorer-easy", seats: [seat] };
  const task = { score_id: "score-000000000001", title: "筛选用户评论", status: "running", source: { provider: "gemini", model: "gemini-y" }, total: 40, completed: 12, created_at: new Date(now - 1000).toISOString() };
  const strip = elements.get("decision");
  const reel = elements.get("decision-reel");
  const lines = () => reel.children.map(line => `${line.children[0].textContent}:${text(line.children[1])}`);
  // No boss uses the decision model: nothing shows.
  await answer({ records: [picked], decision_mode: false }, { tasks: [task] });
  assert.equal(strip.hidden, true);
  // On: the two newest, older on top, whichever kind they are.
  again();
  await answer({ records: [picked], decision_mode: true }, { tasks: [task] });
  assert.equal(strip.hidden, false);
  assert.deepEqual(lines(), ["选位:通用探索 · 简单||Claude Code|claude-sonnet-5-5 · high", "打分:|gemini-y|12/40|打分中…"]);
  assert.equal(reel.children[1].getAttribute("data-tone"), "running");
  assert.equal(reel.children[1].getAttribute("title"), "筛选用户评论");
  assert.equal(reel.children[0].getAttribute("href"), "/score/");
  // Without task.title, tooltip falls back to time + model rather than raw score_id.
  again();
  await answer({ records: [picked], decision_mode: true }, { tasks: [{ ...task, title: undefined }] });
  assert.doesNotMatch(reel.children[1].getAttribute("title"), /score-/);
  assert.match(reel.children[1].getAttribute("title"), /gemini-y/);
  // A new pick starts: it comes in below and the oldest leaves once the slide is done.
  again();
  const running = { ...picked, id: "b", at: now, outcome: "running", picked: null };
  await answer({ records: [running, picked], decision_mode: true }, { tasks: [task] });
  assert.equal(lines().length, 3);
  assert.match(lines()[2], /^选位:.*gemini-x\|打分中…$/);
  timers.find(timer => timer.ms === 450).fn();
  assert.deepEqual(lines().map(line => line.split(":")[0]), ["打分", "选位"]);
  // The same two moving on: redrawn in place, no slide.
  again();
  await answer({ records: [running, picked], decision_mode: true }, { tasks: [{ ...task, completed: 13 }] });
  assert.deepEqual(lines().length, 2);
  assert.match(lines()[0], /13\/40/);
  // Two new picks, the second while the first still slides: the first slide ends, then the next one runs.
  const pick = (id, model, at) => ({ ...running, id, at, decider: { source: "gemini", model } });
  again();
  await answer({ records: [pick("c", "m-c", now + 1), running, picked], decision_mode: true }, { tasks: [task] });
  again();
  await answer({ records: [pick("d", "m-d", now + 2), pick("c", "m-c", now + 1), running], decision_mode: true }, { tasks: [task] });
  assert.deepEqual(lines().map(line => line.match(/m-[cd]|gemini-x/)?.[0]), ["gemini-x", "m-c", "m-d"]);
  timers.filter(timer => timer.ms === 450).forEach(timer => timer.fn());
  assert.deepEqual(lines().map(line => line.match(/m-[cd]/)?.[0]), ["m-c", "m-d"]);
  // 100+100 full load: only the chosen two build icons/nodes, preserving click routing, tie order and invalid-time fallback.
  const keys = () => reel.children.map(el => el.getAttribute("data-key"));
  const manyPicks = Array.from({ length: 100 }, (_, i) => ({ ...picked, id: `p${i}`, at: now - (100 - i) * 1000 }));
  const manyTasks = Array.from({ length: 100 }, (_, i) => ({ ...task, score_id: `s${i}`, created_at: new Date(now - (100 - i) * 1000 + 500).toISOString() }));
  again();
  hCalls = tileCalls = avatarCalls = 0;
  await answer({ records: manyPicks, decision_mode: true }, { tasks: manyTasks });
  assert.deepEqual(keys(), ["pick:p99", "score:s99"]);
  assert.equal(tileCalls, 1);
  assert.equal(avatarCalls, 1);
  assert.ok(hCalls <= 20, `expected bounded DOM construction for 2 items, got ${hCalls}`);
  reel.children[0].listeners.click();
  reel.children[1].listeners.click();
  assert.deepEqual(stored, [["agentnave.score.page", "picks"], ["agentnave.score.page", "score"]]);
  const sameIso = new Date(now - 5000).toISOString();
  again();
  await answer({ records: [{ ...picked, id: "p-tie", at: now - 5000 }], decision_mode: true }, { tasks: [{ ...task, score_id: "s-tie-1", created_at: sameIso }, { ...task, score_id: "s-tie-2", created_at: sameIso }] });
  assert.deepEqual(keys(), ["score:s-tie-1", "pick:p-tie"]);
  again();
  await answer({ records: [{ ...picked, id: "p-neg", at: -100 }], decision_mode: true }, { tasks: [{ ...task, score_id: "s-bad-1", created_at: "not-a-date" }, { ...task, score_id: "s-bad-2", created_at: "" }] });
  assert.deepEqual(keys(), ["score:s-bad-2", "score:s-bad-1"]);
});

test("a pooled window's next reset is one that gives something back, and only with several accounts in it", () => {
  const context = vm.createContext({ AN: { L: (zh) => zh }, Date, Intl });
  vm.runInContext(source("quota-format.js"), context);
  const now = Date.now();
  const account = (id, windows) => ({ provider: "claude", account: id, label: id, error: null, running: false, groups: [{ name: null, windows }] });
  const [pool] = context.AN.quota.pools([
    account("a", [{ minutes: 300, used_percent: 0, resets_at: now + 30 * 60000 }]),
    account("b", [
      { minutes: 300, used_percent: 80, resets_at: now + 120 * 60000 },
      { minutes: 10080, used_percent: 40, resets_at: now + 86400000 },
    ]),
  ], now);
  const [session, weekly] = pool.windows;
  // "a" resets first but has nothing to give back; "b"'s reset returns half the pool's 80%.
  assert.equal(session.next.at, now + 120 * 60000);
  assert.equal(session.next.plus, 40);
  // Only "b" has a weekly window: its own reset is not a pooled return.
  assert.equal(weekly.next, null);
});

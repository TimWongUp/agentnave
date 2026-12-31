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

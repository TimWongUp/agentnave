const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { common } = require("./helpers/common.cjs");

const source = (name) => readFileSync(`${__dirname}/../${name}`, "utf8").replace(/\r\n/g, "\n");
const tick = () => new Promise((resolve) => setImmediate(resolve));

function makeH() {
  const textOf = (node) =>
    typeof node === "string" ? node : (node?.children || []).map(textOf).join("");
  const h = (tag, attrs = {}, ...children) => {
    const [name, ...cls] = tag.split(".");
    const node = {
      tagName: name.toUpperCase(),
      className: cls.join(" "),
      attrs: { ...attrs },
      hidden: Boolean(attrs.hidden),
      title: attrs.title || "",
      children: [],
      listeners: {},
      setAttribute(k, v) {
        this.attrs[k] = v;
        if (k === "title") this.title = v;
      },
      addEventListener(type, fn) {
        (this.listeners[type] ||= []).push(fn);
      },
      append(...items) {
        for (const item of items.flat()) {
          if (item != null && item !== false) this.children.push(item);
        }
      },
      replaceChildren(...items) {
        this.children = [];
        this.append(...items);
      },
      get textContent() {
        return textOf(this);
      },
      set textContent(v) {
        this.children = [String(v)];
      },
    };
    node.append(...children);
    return node;
  };
  return h;
}

function loadChatUsage({ lang = "zh", onLoad, now = () => Date.now() } = {}) {
  const h = makeH();
  let currentLang = lang;
  const loads = [];
  const observers = [];
  const FakeDate = { now };
  const context = vm.createContext({
    window: {},
    Intl,
    Date: FakeDate,
    MutationObserver: class {
      constructor(cb) {
        this.cb = cb;
        observers.push(cb);
      }
      observe() {}
    },
    document: {
      documentElement: {
        get lang() {
          return currentLang;
        },
        set lang(v) {
          currentLang = v;
        },
      },
      createElementNS: () => h("svg"),
    },
    AN: {
      h,
      L: (zh, en) => (currentLang === "zh" ? zh : en),
      load: async (url) => {
        loads.push(url);
        return onLoad(url);
      },
      usageFormat: common().usageFormat,
    },
  });
  vm.runInContext(source("chat-usage.js"), context);
  return {
    ChatUsage: context.window.ChatUsage,
    h,
    loads,
    setLang(next) {
      currentLang = next;
      for (const cb of observers) cb();
    },
  };
}

test("desk usage hides when missing and never displays zero", async () => {
  const { ChatUsage, h } = loadChatUsage({
    onLoad: async () => ({
      group: "g1",
      desk: "thread:aaa",
      has_data: false,
      is_lead: false,
      total: { calls: 0, total_tokens: 0, unpriced_tokens: 0, cost_usd: 0, cache_hit_rate: null },
      team: null,
      turn_split: false,
      turns: {},
    }),
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:aaa", "rev1", false);
  await tick();
  assert.equal(node.hidden, true);
  assert.equal(node.textContent, "");
});

test("desk usage shows cost, tokens and hit rate matching boss format, and caches by rev", async () => {
  const { ChatUsage, h, loads, setLang } = loadChatUsage({
    onLoad: async () => ({
      group: "g1",
      desk: "thread:bbb",
      has_data: true,
      is_lead: false,
      total: { calls: 3, total_tokens: 128000, unpriced_tokens: 0, cost_usd: 0.42, cache_hit_rate: 0.85 },
      team: null,
      turn_split: false,
      turns: {},
    }),
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:bbb", "rev1", false);
  await tick();
  assert.equal(node.hidden, false);
  assert.equal(node.textContent, "$0.42 · 128K · 命中 85%");
  assert.match(node.title, /折算花费/);
  assert.equal(loads.length, 1);

  // Repeated office poll with same rev makes zero additional requests.
  ChatUsage.showDesk(node, "g1", "thread:bbb", "rev1", false);
  await tick();
  assert.equal(loads.length, 1);

  setLang("en");
  assert.equal(node.textContent, "$0.42 · 128K · 85% hit");
  assert.match(node.title, /estimated cost/i);
});

test("desk usage omits price for unpriced models and keeps tokens", async () => {
  const { ChatUsage, h } = loadChatUsage({
    onLoad: async () => ({
      group: "g1",
      desk: "thread:unpriced",
      has_data: true,
      is_lead: false,
      total: { calls: 2, total_tokens: 54000, unpriced_tokens: 54000, cost_usd: 0, cache_hit_rate: 0.91 },
      team: null,
      turn_split: false,
      turns: {},
    }),
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:unpriced", "rev1", false);
  await tick();
  assert.equal(node.hidden, false);
  assert.equal(node.textContent, "54K · 命中 91%");
  assert.doesNotMatch(node.textContent, /\$|—/);

  // Without cache hit rate too: strictly tokens only.
  const onlyTokens = ChatUsage.formatAgg({ calls: 1, total_tokens: 1200, unpriced_tokens: 1200, cost_usd: 0, cache_hit_rate: null });
  assert.equal(onlyTokens.text, "1.2K");
});

test("team lead shows both own usage and whole-team total, and exposes split turns", async () => {
  let updated = 0;
  const { ChatUsage, h, setLang } = loadChatUsage({
    onLoad: async () => ({
      group: "g1",
      desk: "thread:lead",
      has_data: true,
      is_lead: true,
      total: { calls: 4, total_tokens: 95200, unpriced_tokens: 0, cost_usd: 0.30, cache_hit_rate: 0.88 },
      team: { calls: 12, total_tokens: 412000, unpriced_tokens: 0, cost_usd: 1.42, cache_hit_rate: 0.84 },
      turn_split: true,
      turns: {
        "c1:task:t1": { calls: 2, total_tokens: 40000, unpriced_tokens: 0, cost_usd: 0.12, cache_hit_rate: 0.82 },
        "c1:task:t2": { calls: 2, total_tokens: 55200, unpriced_tokens: 0, cost_usd: 0.18, cache_hit_rate: 0.91 },
      },
    }),
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:lead", "rev1", false, () => {
    updated += 1;
  });
  await tick();
  assert.equal(node.hidden, false);
  assert.equal(updated, 1);
  assert.equal(node.children.length, 2);
  assert.equal(node.children[0].textContent, "$0.30 · 95.2K · 命中 88%");
  assert.equal(node.children[1].textContent, "整组 $1.42 · 412K · 命中 84%");

  assert.equal(ChatUsage.turnInfo("g1", "thread:lead", "c1", "t1").text, "$0.12 · 40K · 命中 82%");
  assert.equal(ChatUsage.turnInfo("g1", "thread:lead", "c1", "t2").text, "$0.18 · 55.2K · 命中 91%");
  assert.equal(ChatUsage.turnInfo("g1", "thread:lead", "c1", "t3"), null);

  setLang("en");
  assert.equal(node.children[1].textContent, "Team $1.42 · 412K · 84% hit");
  assert.equal(updated, 2);

  ChatUsage.hideDesk(node);
  assert.equal(node.hidden, true);
  assert.equal(node.textContent, "");
});

test("unsettled desk usage refreshes after scan catches up, then stops polling once settled", async () => {
  let clock = 1_000_000;
  let calls = 0;
  const responses = [
    {
      group: "g1",
      desk: "thread:fresh",
      has_data: true,
      is_lead: false,
      total: { calls: 1, total_tokens: 1000, unpriced_tokens: 0, cost_usd: 0.01, cache_hit_rate: 0.5 },
      team: null,
      turn_split: false,
      turns: {},
      settled: false,
    },
    {
      group: "g1",
      desk: "thread:fresh",
      has_data: true,
      is_lead: false,
      total: { calls: 4, total_tokens: 9000, unpriced_tokens: 0, cost_usd: 0.09, cache_hit_rate: 0.8 },
      team: null,
      turn_split: false,
      turns: {},
      settled: true,
    },
  ];
  const { ChatUsage, h, loads } = loadChatUsage({
    now: () => clock,
    onLoad: async () => responses[Math.min(calls++, responses.length - 1)],
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:fresh", "rev-idle", false);
  await tick();
  assert.equal(node.textContent, "$0.01 · 1K · 命中 50%");
  assert.equal(loads.length, 1);

  // Within 10s throttle window: no refetch yet.
  clock += 5_000;
  ChatUsage.showDesk(node, "g1", "thread:fresh", "rev-idle", false);
  await tick();
  assert.equal(loads.length, 1);

  // After 10s while unsettled: refetches, updates to 9K and marks settled.
  clock += 6_000;
  ChatUsage.showDesk(node, "g1", "thread:fresh", "rev-idle", false);
  await tick();
  assert.equal(loads.length, 2);
  assert.equal(node.textContent, "$0.09 · 9K · 命中 80%");

  // Once settled, even 30 minutes later with same rev: zero additional requests.
  clock += 30 * 60_000;
  ChatUsage.showDesk(node, "g1", "thread:fresh", "rev-idle", false);
  await tick();
  assert.equal(loads.length, 2);
});

test("failed desk usage load backs off for 10s before retrying", async () => {
  let clock = 2_000_000;
  let attempts = 0;
  const { ChatUsage, h, loads } = loadChatUsage({
    now: () => clock,
    onLoad: async () => {
      attempts += 1;
      if (attempts === 1) throw new Error("network");
      return {
        group: "g1",
        desk: "thread:retry",
        has_data: true,
        is_lead: false,
        total: { calls: 1, total_tokens: 2000, unpriced_tokens: 0, cost_usd: 0.02, cache_hit_rate: 0.7 },
        team: null,
        turn_split: false,
        turns: {},
        settled: true,
      };
    },
  });
  const node = h("div.dr-usage", { hidden: true });
  ChatUsage.showDesk(node, "g1", "thread:retry", "rev1", false);
  await tick();
  assert.equal(node.hidden, true);
  assert.equal(loads.length, 1);

  clock += 2_000;
  ChatUsage.showDesk(node, "g1", "thread:retry", "rev1", false);
  await tick();
  assert.equal(loads.length, 1);

  clock += 9_000;
  ChatUsage.showDesk(node, "g1", "thread:retry", "rev1", false);
  await tick();
  assert.equal(loads.length, 2);
  assert.equal(node.hidden, false);
  assert.equal(node.textContent, "$0.02 · 2K · 命中 70%");
});

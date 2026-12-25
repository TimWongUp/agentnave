const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

test("warnings group models and disappear after recovery", async () => {
  const until = new Date(Date.now() + 3600000).toISOString();
  let providers = { antigravity: { models: { a: { code: "quota", until }, b: { code: "quota", until } } }, claude: { default: { code: "auth", until: null } } };
  const list = {};
  const close = { dataset: {}, addEventListener(type, handler) { this.click = handler; } };
  const box = { hidden: true, dataset: {}, querySelector: (selector) => (selector === ".provider-health-lines" ? list : close) };
  const stored = new Map();
  const localStorage = { getItem: (key) => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value) };
  const context = vm.createContext({ AN: {}, localStorage, fetch: async () => ({ ok: true, json: async () => ({ providers }) }), document: { createElement: () => ({}) } });
  vm.runInContext(readFileSync(`${__dirname}/../provider-health.js`, "utf8"), context);
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, false);
  assert.match(list.textContent, /^⚠ Antigravity CLI 额度用完，2 个模型暂停派活.*；另有 1 项$/);
  assert.match(list.title, /重新登录后点“立即恢复”/);
  // Closed, it stays closed until the warning changes.
  close.click();
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, true);
  delete providers.claude;
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, false);
  providers = {};
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, true);
});

test("a named account's cooldown is named after its label and cleared with its id", async () => {
  const until = new Date(Date.now() + 3600000).toISOString();
  const providers = { claude: { accounts: { a1: { models: { opus: { code: "quota", until } } } } } };
  const list = {};
  const box = { hidden: true, dataset: {}, querySelector: (selector) => (selector === ".provider-health-lines" ? list : { dataset: {}, addEventListener() {} }) };
  const context = vm.createContext({
    AN: {}, localStorage: { getItem: () => null, setItem() {} }, document: { createElement: () => ({}) },
    fetch: async () => ({ ok: true, json: async () => ({ providers, accounts: { a1: "工作" } }) }),
  });
  vm.runInContext(readFileSync(`${__dirname}/../provider-health.js`, "utf8"), context);
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, false);
  assert.match(list.textContent, /Claude Code（工作）/);
});

test("billing pause tells user to top up and click Resume now instead of promising auto-recovery", async () => {
  const until = new Date(Date.now() + 3600000).toISOString();
  const providers = { codex: { default: { code: "billing", until } } };
  const list = {};
  const box = { hidden: true, dataset: {}, querySelector: (selector) => (selector === ".provider-health-lines" ? list : { dataset: {}, addEventListener() {} }) };
  const context = vm.createContext({
    AN: {}, localStorage: { getItem: () => null, setItem() {} }, document: { createElement: () => ({}) },
    fetch: async () => ({ ok: true, json: async () => ({ providers }) }),
  });
  vm.runInContext(readFileSync(`${__dirname}/../provider-health.js`, "utf8"), context);
  await context.AN.providerHealth.refresh(box);
  assert.equal(box.hidden, false);
  assert.match(list.textContent, /余额不足或欠费/);
  assert.match(list.textContent, /充值或处理账单后点“立即恢复”/);
});

test("a user freeze says frozen with its end time and is lifted by its own scope", async () => {
  const until = new Date(Date.now() + 3600000).toISOString();
  const past = new Date(Date.now() - 1000).toISOString();
  const providers = { codex: { default: { code: "quota", until }, frozen: { "*": { "*": until, gone: past }, a1: { gpt: until } } } };
  const list = {};
  const box = { hidden: true, dataset: {}, querySelector: (selector) => (selector === ".provider-health-lines" ? list : { dataset: {}, addEventListener() {} }) };
  const context = vm.createContext({
    AN: {}, localStorage: { getItem: () => null, setItem() {} }, document: { createElement: () => ({}) },
    fetch: async () => ({ ok: true, json: async () => ({ providers, accounts: { a1: "工作" } }) }),
  });
  vm.runInContext(readFileSync(`${__dirname}/../provider-health.js`, "utf8"), context);
  const health = context.AN.providerHealth;
  const plain = (value) => JSON.parse(JSON.stringify(value));
  const rows = health.rows(providers);
  assert.deepEqual(plain(rows.map((row) => row.item.code)), ["frozen", "frozen", "quota"]);
  assert.deepEqual(plain(rows.map(health.clearBody)), [
    { provider: "codex", frozen: true },
    { provider: "codex", account: "a1", model: "gpt", frozen: true },
    { provider: "codex" },
  ]);
  await health.refresh(box);
  const lines = list.title.split("\n");
  assert.match(lines[0], /^Codex CLI 已冻结（全部账号），暂停派活，.*\d{2}:\d{2} 自动恢复$/);
  assert.match(lines[1], /^Codex CLI（工作） 已冻结，1 个模型暂停派活/);
  assert.match(lines[2], /额度用完/);
  assert.doesNotMatch(lines[0], /额度/);
  // Set at the 8-day limit, then the clock stepped back: still shown, unlike an observed record.
  const far = new Date(Date.now() + 8 * 86400000 + 300000).toISOString();
  const late = { codex: { default: { code: "quota", until: far }, frozen: { "*": { "*": far } } } };
  assert.deepEqual(plain(health.rows(late).map((row) => row.item.code)), ["frozen"]);
});

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { createPage, settle } = require("./helpers/dom.cjs");

const context = vm.createContext({ window: {}, document: {} });
context.window.addEventListener = () => {};
context.AN = { providerHealth: { names: {} } };
for (const file of ["settings-state.js", "onboarding-steps.js"])
  vm.runInContext(readFileSync(`${__dirname}/../${file}`, "utf8"), context);
const { evaluate, autoOpen, startStep, modeChanges } = context.window.ANOnboarding;

const host = (id, status, tested = true) => ({ id, label: id, status, tested });
const boss = (key) => ({ keys: [key], labels: [key] });
const employees = (...names) => {
  const list = Object.fromEntries(names.map((name) => [name, { models: [] }]));
  return { document: { modes: { task: list, discussion: list } }, detected: { claude: { installed: true } } };
};
// Everything set up: service installed, one boss connected, one employee, work split.
const everything = (over = {}) => ({
  status: { service: null },
  hosts: { service: { installed: true }, hosts: [host("claude", "connected")] },
  members: employees("claude"),
  orchestration: { document: { version: 1, preset: "split" }, bosses: [boss("claude")] },
  ...over,
});
const fresh = () => ({
  status: { service: null },
  hosts: { service: { installed: false }, hosts: [host("codex", "available")] },
  members: { document: { modes: { task: {}, discussion: {} } }, detected: { codex: { installed: true } } },
  orchestration: { document: { version: 1, preset: "off" }, bosses: [] },
});

test("the guide opens by itself only for a new user or one already in it", () => {
  assert.equal(autoOpen("", evaluate(fresh())), "start");
  assert.equal(autoOpen("", evaluate(everything())), "no");
  assert.equal(autoOpen("", evaluate(everything({ members: employees() }))), "start");
  for (const ended of ["done", "skipped"]) assert.equal(autoOpen(ended, evaluate(fresh())), "no");
  // Nothing left to do does not end it: only the user's button does.
  assert.equal(autoOpen("active", evaluate(everything())), "show");
});

test("nothing is decided while preferences, hosts or employees cannot be read", () => {
  assert.equal(autoOpen(null, evaluate(fresh())), null);
  assert.equal(autoOpen("", evaluate(everything({ hosts: null }))), null);
  assert.equal(autoOpen("", evaluate(everything({ members: { error: "损坏", document: {} } }))), null);
});

test("it starts at the first step still open, else at the summary", () => {
  const start = (over) => startStep(evaluate(everything(over)));
  assert.equal(startStep(evaluate(fresh())), 0);
  assert.equal(start({ hosts: { service: { installed: false }, hosts: [host("claude", "connected")] } }), 0);
  assert.equal(start({ members: employees() }), 1);
  assert.equal(start({ orchestration: { document: { preset: "off" }, bosses: [boss("claude")] } }), 2);
  assert.equal(start({}), 3);
});

test("the apps step ticks connected apps, one available app, or the tested ones among several", () => {
  const ticked = (...hosts) =>
    Array.from(evaluate(everything({ hosts: { service: { installed: true }, hosts } }))[0].rows)
      .filter((row) => row.checked)
      .map((row) => row.id);
  assert.deepEqual(ticked(host("a", "available", false)), ["a"]);
  assert.deepEqual(ticked(host("a", "available", false), host("b", "available"), host("c", "connected")), ["b", "c"]);
  assert.deepEqual(ticked(host("a", "needs_attention"), host("b", "orphaned")), []);
});

test("the service follows the install state, and a failure keeps its reason", () => {
  const missing = (service) =>
    evaluate(everything({ status: { service }, hosts: { service: { installed: false }, hosts: [] } }))[0].service;
  assert.equal(missing({ state: "installing" }).state, "busy");
  assert.deepEqual({ ...missing({ state: "failed", error: "无网络" }) }, { state: "failed", error: "无网络" });
  assert.equal(evaluate(everything({ status: { service: { state: "outdated" } } }))[0].service.state, "done");
});

test("the employee step lists installed CLIs and confirmed ones, ticking the confirmed", () => {
  const members = {
    document: { modes: { discussion: { grok: { models: [] } } } },
    detected: { codex: { installed: true }, grok: { installed: false }, pi: { installed: false } },
  };
  const rows = Array.from(evaluate(everything({ members }))[1].rows, (row) => [row.id, row.confirmed, row.installed]);
  assert.deepEqual(rows, [["codex", false, true], ["grok", true, false]]);
});

test("saving the collaboration step writes only when some boss is not on the pick yet", () => {
  const bosses = [boss("claude"), boss("codex")];
  const doc = (document) => ({ document, bosses });
  assert.equal(modeChanges(doc({ preset: "split" }), "split"), false);
  assert.equal(modeChanges(doc({ preset: "off" }), "split"), true);
  // Mixed bosses: picking what one of them is on still brings the other along.
  assert.equal(modeChanges(doc({ preset: "split", apps: { codex: "meetings" } }), "split"), true);
  // "Keep current" never writes, even after Settings changed what is on.
  assert.equal(modeChanges(doc({ preset: "split", apps: { codex: "decision" } }), "decision"), false);
  assert.equal(modeChanges(doc({ preset: "custom" }), "custom"), false);
  assert.equal(modeChanges({ document: { preset: "off" }, bosses: [] }, "meetings"), true);
  assert.equal(modeChanges(doc({ preset: "off" }), null), false);
});

test("the collaboration step picks splitting work when nothing is on, else what is on", () => {
  const step = (document, bosses = [boss("claude"), boss("codex")]) => {
    const { picked, keep, locked } = evaluate(everything({ orchestration: { document, bosses } }))[2];
    return { picked, keep, locked };
  };
  assert.deepEqual(step({ preset: "off" }), { picked: "split", keep: null, locked: false });
  assert.deepEqual(step({ preset: "meetings" }), { picked: "meetings", keep: null, locked: false });
  assert.deepEqual(step({ preset: "off", apps: { codex: "split" } }), { picked: "split", keep: null, locked: false });
  assert.deepEqual(step({ preset: "decision" }), { picked: "decision", keep: "decision", locked: false });
  assert.deepEqual(step({ preset: "split", apps: { codex: "custom" } }), { picked: "custom", keep: "custom", locked: false });
  const none = { service: { installed: true }, hosts: [host("codex", "available")] };
  assert.equal(evaluate(everything({ hosts: none }))[2].locked, true);
});

test("onboarding summary step offers direct specialist creation on fresh install and live count once created", async () => {
  async function openSummary(bots) {
    const page = createPage({
      "/app/status": { service: { state: "done" } },
      "/app/hosts": { service: { installed: true }, hosts: [host("claude", "connected")] },
      "/settings/members": employees("claude"),
      "/app/orchestration": { document: { version: 1, preset: "split" }, bosses: [boss("claude")] },
      "/app/preferences": { preferences: { onboarding: { state: "active" } } },
      "/app/bots": { bots, bots_error: null },
    });
    page.context.location.search = "";
    page.context.location.pathname = "/chat/";
    page.context.location.hash = "";
    page.context.history = { state: null, replaceState() {} };
    page.context.addEventListener = page.context.window.addEventListener;
    page.context.setInterval = () => 1;
    page.context.clearInterval = () => {};
    page.document.body.constructor.prototype.contains ||= () => false;
    page.context.AN.isHidden = () => false;
    page.context.AN.installService = async () => {};
    page.context.AN.providerHealth = { names: { claude: "Claude Code" }, rows: () => [] };
    page.context.AN.hostTile = () => "";
    page.load("settings-state.js");
    page.load("onboarding-steps.js");
    page.load("onboarding.js");
    await settle();
    await settle();
    return page;
  }

  const freshPage = await openSummary([]);
  const freshLink = freshPage.document.body.querySelector('dialog.ob a.ob-link[href*="#bots"]');
  assert.ok(freshLink);
  assert.equal(freshLink.textContent, "新建专业员工 ›");

  const withOne = await openSummary([{ id: "steward", name: "总管" }, { id: "video", name: "视频师" }]);
  const existingLink = withOne.document.body.querySelector('dialog.ob a.ob-link[href*="#bots"]');
  assert.ok(existingLink);
  assert.equal(existingLink.textContent, "已建 1 位 · 管理 ›");
});

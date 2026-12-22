const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { createPage, settle } = require("./helpers/dom.cjs");

const context = vm.createContext({ window: {}, document: {} });
context.window.addEventListener = () => {};
context.AN = {};
for (const file of ["provider-health.js", "settings-state.js", "onboarding-steps.js"])
  vm.runInContext(readFileSync(`${__dirname}/../${file}`, "utf8"), context);
const { evaluate, autoOpen, startStep, modeChanges } = context.window.ANOnboarding;

const host = (id, status, tested = true) => ({ id, label: id, status, tested });
const boss = (key) => ({ keys: [key], labels: [key] });
const members = (provider_health = {}) => ({ document: { modes: { task: {}, discussion: {} } }, detected: {}, provider_health });
// Everything set up: service installed, one app connected, work split.
const everything = (over = {}) => ({
  status: { service: null },
  hosts: { service: { installed: true }, hosts: [host("claude", "connected")] },
  members: members(),
  orchestration: { document: { version: 1, preset: "split" }, bosses: [boss("claude")] },
  ...over,
});
const fresh = () => ({
  status: { service: null },
  hosts: { service: { installed: false }, hosts: [host("codex", "available")] },
  members: members(),
  orchestration: { document: { version: 1, preset: "off" }, bosses: [] },
});

test("the guide opens by itself only for a new user or one already in it", () => {
  assert.equal(autoOpen("", evaluate(fresh())), "start");
  assert.equal(autoOpen("", evaluate(everything())), "no");
  // No employee confirmed is no longer a reason to open: connecting an app confirms its CLI.
  assert.equal(autoOpen("", evaluate(everything({ members: null }))), "no");
  for (const ended of ["done", "skipped"]) assert.equal(autoOpen(ended, evaluate(fresh())), "no");
  // Nothing left to do does not end it: only the user's button does.
  assert.equal(autoOpen("active", evaluate(everything())), "show");
});

test("nothing is decided while preferences or hosts cannot be read", () => {
  assert.equal(autoOpen(null, evaluate(fresh())), null);
  assert.equal(autoOpen("", evaluate(everything({ hosts: null }))), null);
  assert.equal(evaluate(everything({ hosts: {} })), null);
});

test("it starts at the first step still open, else at the last one", () => {
  const start = (over) => startStep(evaluate(everything(over)));
  assert.equal(startStep(evaluate(fresh())), 0);
  assert.equal(start({ hosts: { service: { installed: false }, hosts: [host("claude", "connected")] } }), 0);
  assert.equal(start({ orchestration: { document: { preset: "off" }, bosses: [boss("claude")] } }), 1);
  assert.equal(start({}), 1);
  assert.equal(evaluate(everything()).length, 2);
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

test("entries, accounts and folders of one product count as one connected app", () => {
  const count = (...ids) => {
    const hosts = { service: { installed: true }, hosts: ids.map((id) => host(id, "connected")) };
    return evaluate(everything({ hosts }))[0].connectedApps;
  };
  assert.equal(count("claude", "claude-desktop", "claude@a1"), 1);
  assert.equal(count("codex", "codex@work"), 1);
  assert.equal(count("antigravity", "antigravity@t3-x"), 1);
  assert.equal(count("workbuddy", "codebuddy"), 1);
  assert.equal(count("claude", "codex"), 2);
  const hosts = { service: { installed: true }, hosts: [host("pi", "available"), { ...host("claude@a1", "connected"), boss: "claude" }] };
  const step = evaluate(everything({ hosts }))[0];
  assert.equal(step.connectedApps, 1);
  assert.deepEqual(Array.from(step.rows, (row) => row.boss), ["pi", "claude"]);
});

test("a known sign-in failure marks the rows of that product and account", () => {
  const auth = { code: "auth", until: null };
  const marked = (health, ...ids) => {
    const hosts = { service: { installed: true }, hosts: ids.map((id) => host(id, "available")) };
    return Array.from(evaluate(everything({ hosts, members: members(health) }))[0].rows)
      .filter((row) => row.signedOut).map((row) => row.id);
  };
  const claude = ["claude", "claude-desktop", "claude@a1", "claude@a2"];
  assert.deepEqual(marked({ claude: { default: auth } }, ...claude), ["claude", "claude-desktop"]);
  assert.deepEqual(marked({ claude: { accounts: { a1: { default: auth } } } }, ...claude), ["claude@a1"]);
  assert.deepEqual(marked({ codebuddy: { default: auth } }, "workbuddy", "codebuddy", "codex"), ["workbuddy", "codebuddy"]);
  const quota = { code: "quota", until: new Date(Date.now() + 3600000).toISOString() };
  assert.deepEqual(marked({ codex: { default: quota } }, "codex"), []);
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
    const { picked, keep, locked } = evaluate(everything({ orchestration: { document, bosses } }))[1];
    return { picked, keep, locked };
  };
  assert.deepEqual(step({ preset: "off" }), { picked: "split", keep: null, locked: false });
  assert.deepEqual(step({ preset: "meetings" }), { picked: "meetings", keep: null, locked: false });
  assert.deepEqual(step({ preset: "off", apps: { codex: "split" } }), { picked: "split", keep: null, locked: false });
  assert.deepEqual(step({ preset: "decision" }), { picked: "decision", keep: "decision", locked: false });
  assert.deepEqual(step({ preset: "split", apps: { codex: "custom" } }), { picked: "custom", keep: "custom", locked: false });
  const none = { service: { installed: true }, hosts: [host("codex", "available")] };
  assert.equal(evaluate(everything({ hosts: none }))[1].locked, true);
});

// The guide opened over the office with the given answers; `posts` is what it sent.
async function openGuide(over = {}, { state = "active", lang = "zh", silent = false } = {}) {
  const posts = [];
  const { routes = {}, ...answers } = over;
  const app = everything(answers);
  const record = (path, answer) => (body) => {
    posts.push({ path, body });
    return answer(body);
  };
  const page = createPage({
    "/app/status": { service: { state: "done" } },
    "/app/hosts": () => app.hosts,
    "/settings/members": () => app.members,
    "/app/orchestration": (body) => {
      if (!body) return app.orchestration;
      posts.push({ path: "/app/orchestration", body });
      app.orchestration.document = body.document || body;
      return { ok: true, ...app.orchestration, failures: [] };
    },
    "/app/preferences": (body) => {
      if (body) posts.push({ path: "/app/preferences", body });
      return { preferences: body || { onboarding: { state } } };
    },
    "/app/hosts/connect": record("/app/hosts/connect", ({ id }) => {
      app.hosts.hosts.find((row) => row.id === id).status = "connected";
      return { ok: true };
    }),
    "/app/accounts/status": { logged_in: true },
    ...routes,
  });
  const { context: view, document } = page;
  if (silent) {
    const answer = view.fetch;
    view.fetch = (url, options) => (url.startsWith("/app/accounts/status") ? new Promise(() => {}) : answer(url, options));
  }
  document.documentElement.lang = lang;
  view.history = { state: null, replaceState() {} };
  view.addEventListener = view.window.addEventListener;
  view.setInterval = () => 1;
  view.clearInterval = () => {};
  // The guide redraws only when its markup changed, so the test DOM has to be able to tell.
  const proto = Object.getPrototypeOf(document.body);
  proto.contains = () => false;
  Object.defineProperty(proto, "outerHTML", {
    get() {
      const inner = this.childNodes.map((node) => node.outerHTML ?? node.text).join("");
      return `<${this.tagName} ${this.className} ${JSON.stringify(this.attributes)}>${inner}</>`;
    },
  });
  view.AN.isHidden = () => false;
  view.AN.installService = async () => {
    posts.push({ path: "install" });
    app.hosts.service.installed = true;
  };
  view.AN.hostTile = () => "";
  for (const file of ["provider-health.js", "settings-state.js", "onboarding-steps.js", "onboarding.js"]) page.load(file);
  await settle();
  const $ = (selector) => document.querySelector(`dialog.ob ${selector}`);
  return {
    posts, $,
    dialog: () => document.querySelector("dialog.ob"),
    title: () => $("h2").textContent,
    text: () => document.querySelector("dialog.ob").textContent,
    primary: () => $(".ob-primary"),
    box: (id) => $(`[data-key="app/${id}"]`),
    row: (id) => $(`[data-key="app/${id}"]`).closest("li"),
    links: () => document.querySelectorAll("dialog.ob a.ob-link").map((link) => link.getAttribute("href")),
    press: async (selector) => { $(selector).click(); await settle(); },
    sent: (path) => posts.filter((post) => post.path === path).map((post) => post.body),
  };
}
const installed = (...hosts) => ({ service: { installed: true }, hosts });
const off = (...keys) => ({ document: { version: 1, preset: "off" }, bosses: keys.map(boss) });

test("two steps: connect the ticked apps, save the mode, and the guide closes", async () => {
  const guide = await openGuide({
    hosts: { service: { installed: false }, hosts: [host("codex", "available"), host("grok", "available"), host("zcode", "available", false)] },
    orchestration: off("codex", "grok"),
  });
  assert.equal(guide.title(), "你要用哪些应用？");
  assert.equal(guide.$(".ob-progress").children.length, 2);
  assert.equal(guide.$(".role-tag"), null);
  assert.doesNotMatch(guide.text(), /boss|员工|必选/);
  assert.deepEqual(["codex", "grok", "zcode"].map((id) => guide.box(id).checked), [true, true, false]);
  assert.equal(guide.primary().textContent, "接入并继续");

  await guide.press(".ob-primary");
  assert.deepEqual(guide.posts.map((post) => post.path), ["install", "/app/hosts/connect", "/app/hosts/connect"]);
  assert.deepEqual(guide.sent("/app/hosts/connect").map((body) => body.id), ["codex", "grok"]);
  assert.equal(guide.title(), "怎么协作？");
  assert.doesNotMatch(guide.text(), /boss|员工/);
  assert.match(guide.text(), /所选方式会写进主助手的全局规则文件。/);
  assert.equal(guide.$('[data-key="mode/split"]').checked, true);
  assert.equal(guide.primary().textContent, "完成");
  assert.ok(guide.$(".ob-later"));
  assert.ok(guide.$(".ob-back"));

  await guide.press(".ob-primary");
  assert.equal(guide.sent("/app/orchestration").length, 1);
  assert.equal(guide.dialog().open, false);
  assert.deepEqual(guide.sent("/app/preferences"), [{ onboarding: { state: "done" } }]);
});

test("a failed connection stays on the first step and a failed save on the second", async () => {
  const refused = await openGuide({
    hosts: installed(host("codex", "available"), host("grok", "available")),
    orchestration: off(),
    routes: { "/app/hosts/connect": { ok: false, message: "写不进去" } },
  });
  await refused.press(".ob-primary");
  assert.equal(refused.title(), "你要用哪些应用？");
  assert.match(refused.$(".ob-error").textContent, /^2 个应用接入失败/);
  assert.equal(refused.primary().textContent, "重试");

  const unsaved = await openGuide({
    orchestration: off("claude"),
    routes: { "/app/orchestration": (body) => {
      if (body) throw { status: 500, error: "磁盘已满" };
      return off("claude");
    } },
  });
  await unsaved.press(".ob-primary");
  assert.equal(unsaved.title(), "怎么协作？");
  assert.ok(unsaved.$(".ob-error"));
  assert.equal(unsaved.dialog().open, true);
  assert.deepEqual(unsaved.sent("/app/preferences"), []);
});

test("signed-out apps are marked from provider health and the account status, and stop nothing", async () => {
  const asked = [];
  const guide = await openGuide({
    hosts: installed(host("codex", "available"), host("claude", "connected"), host("claude-desktop", "available"), host("claude@a1", "available"), host("grok", "available")),
    members: members({ codex: { default: { code: "auth", until: null } } }),
    orchestration: off("claude"),
    routes: { "/app/accounts/status": (_, url) => {
      const id = new URLSearchParams(url.split("?")[1]).get("id");
      asked.push(id);
      return { logged_in: id !== "default" };
    } },
  });
  // Connected with collaboration off starts on the second step.
  await guide.press(".ob-back");
  const pills = (id) => guide.row(id).querySelectorAll(".ob-pill").map((pill) => pill.textContent);
  assert.deepEqual(pills("codex"), ["要登录"]);
  assert.deepEqual(pills("claude"), ["要登录", "已接入"]);
  assert.deepEqual(pills("claude-desktop"), ["要登录"]);
  assert.deepEqual(pills("claude@a1"), []);
  assert.deepEqual(pills("grok"), []);
  assert.equal(guide.box("codex").disabled, false);
  assert.equal(guide.box("claude").disabled, true);
  await guide.press(".ob-primary");
  assert.deepEqual(guide.sent("/app/hosts/connect").map((body) => body.id), ["codex", "claude-desktop", "claude@a1", "grok"]);
  assert.equal(guide.title(), "怎么协作？");
  // Reading the hosts again asks about no account twice.
  assert.deepEqual(asked, ["default", "a1"]);
});

test("an account status that fails or never answers holds nothing up", async () => {
  const failing = () => { throw { status: 500, error: "坏了" }; };
  for (const answer of [failing, () => ({ error: "无法读取登录状态" }), "silent"]) {
    const guide = await openGuide({
      hosts: installed(host("claude", "available")),
      orchestration: off(),
      routes: answer === "silent" ? {} : { "/app/accounts/status": answer },
    }, { silent: answer === "silent" });
    assert.equal(guide.$(".ob-pill"), null);
    await guide.press(".ob-primary");
    assert.equal(guide.title(), "怎么协作？");
    assert.equal(guide.$(".ob-error"), null);
  }
});

test("apps that need attention cannot be ticked and lead to the apps settings, as an empty list does", async () => {
  const guide = await openGuide({ hosts: installed(host("codex", "needs_attention"), host("grok", "orphaned")) });
  assert.equal(guide.$("input"), null);
  assert.equal(guide.links().length, 2);
  for (const link of guide.links()) assert.match(link, /#apps$/);
  const empty = await openGuide({ hosts: installed() });
  assert.equal(empty.links().length, 1);
  assert.match(empty.links()[0], /#apps$/);
});

test("the second step says when no app or only one is connected", async () => {
  const one = await openGuide({ hosts: installed(host("claude", "connected"), host("claude-desktop", "connected")) });
  assert.match(one.text(), /当前只有一个应用，再加一个应用就能分工协作。/);
  const none = await openGuide({ hosts: installed(host("codex", "available", false), host("grok", "available", false)), orchestration: off() });
  await none.press(".ob-primary");
  assert.match(none.text(), /先接入一个应用才能设置。/);
  assert.equal(none.$('[data-key="mode/split"]').disabled, true);
});

test("later ends the guide from the second step, and a kept mode is not written", async () => {
  const later = await openGuide({ orchestration: off("claude") });
  await later.press(".ob-later");
  assert.equal(later.dialog().open, false);
  assert.deepEqual(later.sent("/app/preferences"), [{ onboarding: { state: "skipped" } }]);
  const kept = await openGuide({ orchestration: { document: { version: 1, preset: "decision" }, bosses: [boss("claude")] } });
  assert.match(kept.text(), /保持当前：决策模型/);
  await kept.press(".ob-primary");
  assert.deepEqual(kept.sent("/app/orchestration"), []);
  assert.deepEqual(kept.sent("/app/preferences"), [{ onboarding: { state: "done" } }]);
});

test("the English guide speaks of apps and the main assistant", async () => {
  const guide = await openGuide({ hosts: installed(host("codex", "available")), orchestration: off() }, { lang: "en" });
  assert.equal(guide.title(), "Which apps do you want to use?");
  assert.doesNotMatch(guide.text(), /boss|employee/i);
  await guide.press(".ob-primary");
  assert.equal(guide.title(), "How should they collaborate?");
  assert.match(guide.text(), /The main assistant delegates tasks/);
  assert.doesNotMatch(guide.text(), /boss|employee/i);
  assert.equal(guide.primary().textContent, "Finish");
});

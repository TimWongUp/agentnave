const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

test("About displays the local build identity and hides update controls during dogfood", async () => {
  const nodes = new Map();
  const element = () => ({ textContent: "", hidden: false, addEventListener() {}, setAttribute() {} });
  let status = { version: "1.17.5", service: { version: "1.17.5+tolder" } };
  let checks = 0;
  const S = {
    $: id => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    L: zh => zh,
    apiGetStatus: async () => status,
    apiCheckUpdate: async () => { checks++; return status; },
    bindAdvanced() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
    AN: { settings: S }, window: { addEventListener() {}, dispatchEvent() {} },
    document: { addEventListener() {} }, CustomEvent: class {},
  });
  await S.loadStatus();
  assert.equal(nodes.get("btn-apply-update").hidden, true);
  status.service.version = "1.17.4+tolder";
  await S.loadStatus();
  assert.equal(nodes.get("btn-apply-update").hidden, false);
  status = { ...status, install_version: "1.17.5+tnew", dogfood: "fix-foo@1234abc" };
  await S.loadStatus();
  await S.checkIfStale();
  await S.triggerCheckUpdate();
  assert.equal(nodes.get("app-version").textContent, "v1.17.5+tnew");
  assert.equal(nodes.get("app-badge").textContent, "试跑 · fix-foo@1234abc");
  assert.equal(nodes.get("update-check-row").hidden, true);
  assert.equal(nodes.get("update-badge").hidden, true);
  assert.equal(checks, 0);
});

test("automatic update choice defaults to four hours and keeps saved choices", async () => {
  for (const [updates, expected] of [[undefined, 4], [{ check_hours: 24 }, 24], [{ auto_check: false }, 0]]) {
    const buttons = [];
    const root = { replaceChildren() {} };
    function h(tag, attrs) {
      const node = { attrs, classList: { toggle() {} }, append() {}, addEventListener() {}, setAttribute(k, v) { this.attrs[k] = v; } };
      if (tag === "button.segment-btn") buttons.push(node);
      return node;
    }
    const window = {};
    const context = { window, document: { getElementById: id => id === "update-auto-check" ? root : null }, AN: { h, L: zh => zh, load: async () => ({ preferences: { updates } }) } };
    vm.runInNewContext(readFileSync(`${__dirname}/../about-settings.js`, "utf8"), context);
    assert.equal(await window.AgentNaveAboutSettings.interval(), expected);
    assert.deepEqual(buttons.map(b => b.attrs["aria-checked"]), [0, 4, 12, 24].map(n => String(n === expected)));
  }
});

test("header skips hidden window polling and refreshes when shown", async () => {
  let hidden = true, visibility, tick, reads = 0, button;
  const received = [];
  const end = { prepend(node) { button = node; }, matches: () => false };
  const document = { hidden: false, querySelector: () => end, querySelectorAll: () => [], addEventListener() {} };
  const window = { dispatchEvent(event) { received.push(event.detail); } };
  const AN = {
    h: () => ({ textContent: "", dataset: {}, setAttribute() {}, addEventListener() {} }),
    L: zh => zh,
    load: async () => { reads++; return { update: { state: "available", version: "2.0" } }; },
    isHidden: () => hidden,
    onVisibility: fn => { visibility = fn; },
  };
  const context = { AN, document, window, CustomEvent: class { constructor(type, { detail }) { this.detail = detail; } },
    addEventListener: (event, fn) => { if (event === "DOMContentLoaded") tick = fn; }, setTimeout() {} };
  vm.runInNewContext(readFileSync(`${__dirname}/../common-status.js`, "utf8"), context);
  await tick();
  assert.equal(reads, 0);
  hidden = false;
  await visibility();
  assert.equal(reads, 1);
  assert.equal(button.dataset.state, "available");
  assert.equal(received[0].update.version, "2.0");
});

test("a refresh answered after a newer status does not write its older answer back", async () => {
  let visibility, release, button;
  const received = [];
  const end = { prepend(node) { button = node; }, matches: () => false };
  const document = { hidden: false, querySelector: () => end, querySelectorAll: () => [], addEventListener() {} };
  const window = { dispatchEvent(event) { received.push(event.detail); } };
  const AN = {
    h: () => ({ textContent: "", dataset: {}, title: "", setAttribute() {}, addEventListener() {} }),
    L: zh => zh,
    load: () => new Promise(resolve => { release = resolve; }),
    isHidden: () => false,
    onVisibility: fn => { visibility = fn; },
  };
  let statusListener;
  const context = { AN, document, window, CustomEvent: class { constructor(type, { detail }) { this.detail = detail; } },
    addEventListener: (event, fn) => { if (event === "agentnave:status") statusListener = fn; }, setTimeout() {} };
  vm.runInNewContext(readFileSync(`${__dirname}/../common-status.js`, "utf8"), context);
  const pending = visibility();
  statusListener({ detail: { update: { state: "none" }, version: "2.0", updated: "2.0" } });
  assert.equal(button.dataset.state, "updated");
  release({ update: { state: "available", version: "3.0" }, version: "1.0" });
  await pending;
  assert.equal(button.dataset.state, "updated");
  assert.equal(received.length, 0);
});

test("opening the about page checks only once the chosen hours are stale", async () => {
  const minute = 60 * 1000;
  const cases = [[true, 4 * 60 * minute - minute, 0], [true, 4 * 60 * minute, 1], [false, 9 * minute, 0], [false, 10 * minute, 1]];
  for (const [answered, ago, expected] of cases) {
    let checks = 0;
    const nodes = new Map();
    const element = () => ({ textContent: "", hidden: false, disabled: false, className: "", dataset: {}, addEventListener() {}, classList: { toggle() {} }, setAttribute() {} });
    const status = { version: "2.0.0", update: { state: "none" }, service: null, last_checked: new Date(Date.now() - ago).toISOString(), check_answered: answered };
    const S = {
      $: id => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
      L: zh => zh,
      apiGetStatus: async () => status,
      apiCheckUpdate: async () => { checks++; return { ...status, update: { state: "none" } }; },
      bindAdvanced() {},
      showNotice() {},
    };
    const window = { AgentNaveAboutSettings: { interval: async () => 4 }, dispatchEvent() {}, addEventListener() {} };
    vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
      window, AN: { settings: S }, document: { hidden: false, addEventListener() {} },
      CustomEvent: class { constructor(type, { detail }) { this.detail = detail; } },
      setInterval: () => 0, clearInterval() {}, setTimeout,
    });
    await S.loadStatus();
    await S.checkIfStale();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(checks, expected, `answered=${answered} ago=${ago}`);
  }
});

test("about page sets #update-badge tooltip/aria-label and renders clickable #apps link when local service is absent", async () => {
  const nodes = new Map();
  let clickedTab = null;
  const makeNode = (tag = "div") => ({
    tagName: tag.toUpperCase(), textContent: "", hidden: false, disabled: false, className: "", dataset: {}, attrs: {}, children: [],
    listeners: {},
    classList: { toggle() {} },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { this.listeners[type] = fn; },
    replaceChildren(...kids) { this.children = kids; },
  });
  let status = { version: "2.0.0", update: { state: "available", version: "2.1.0" }, service: null, last_checked: new Date().toISOString(), check_answered: true };
  const S = {
    $: id => { if (!nodes.has(id)) nodes.set(id, makeNode()); return nodes.get(id); },
    L: zh => zh,
    apiGetStatus: async () => status,
    apiCheckUpdate: async () => status,
    bindAdvanced() {},
    showNotice() {},
    setTab(tab) { clickedTab = tab; },
  };
  const window = { AgentNaveAboutSettings: { interval: async () => 4 }, dispatchEvent() {}, addEventListener() {} };
  vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
    window, AN: { settings: S }, history: { replaceState() {} },
    document: { hidden: false, addEventListener() {}, createElement: (tag) => makeNode(tag) },
    CustomEvent: class { constructor(type, { detail }) { this.detail = detail; } },
    setInterval: () => 0, clearInterval() {}, setTimeout,
  });
  await S.loadStatus();
  const badge = nodes.get("update-badge");
  assert.equal(badge.hidden, false);
  assert.equal(badge.attrs.title, "有新版本");
  assert.equal(badge.attrs["aria-label"], "有新版本");

  const link = nodes.get("service-msg").children.find((c) => c && typeof c === "object" && c.tagName === "A");
  assert.ok(link, "missing local service renders an anchor to #apps");
  assert.equal(link.attrs.href, "#apps");
  link.listeners.click({ preventDefault() {} });
  assert.equal(clickedTab, "apps");

  status = { version: "2.0.0", update: { state: "none" }, service: { state: "done", version: "2.0.0" }, last_checked: new Date().toISOString(), check_answered: true };
  await S.loadStatus();
  assert.equal(badge.hidden, true);
  assert.equal(badge.attrs.title, undefined);
});

test("the update flow checks again on every click and keeps an offline service upgrade", async () => {
  async function click(status, answer = status) {
    const posts = [], titles = [];
    const node = () => ({ open: false, addEventListener() {}, replaceChildren() {}, showModal() { this.open = true; }, querySelector: () => null, append() {} });
    const AN = {
      h: (tag, attrs, ...children) => { if (tag === "h2.upd-title") titles.push(children[0]); return node(); },
      L: zh => zh,
      load: async () => status,
      post: async path => { posts.push(path); return answer; },
    };
    const window = { dispatchEvent() {} };
    const context = { AN, window, document: { body: node() }, CustomEvent: class { constructor(type, { detail }) { this.detail = detail; } },
      addEventListener() {}, setTimeout };
    vm.runInNewContext(readFileSync(`${__dirname}/../update-dialog.js`, "utf8"), context);
    await AN.updateFlow();
    return { posts, title: titles.at(-1) };
  }
  const found = { version: "1.0", update: { state: "available", version: "2.0", notes: { items: [] } }, service: null };
  assert.deepEqual(await click(found), { posts: ["/app/update/check?quiet=1"], title: "有新版本 v2.0" });
  // A quiet check that gets no answer leaves the status as it was; the service upgrade needs no network.
  const outdated = { version: "1.0", update: { state: "none" }, service: { state: "outdated", version: "0.9" } };
  assert.deepEqual(await click(outdated), { posts: ["/app/update/check?quiet=1"], title: "升级本机服务" });
  const current = { version: "1.0", update: { state: "none" }, service: null };
  assert.deepEqual(await click(current), { posts: ["/app/update/check"], title: "已是最新版本" });
});

test("uninstall keeps history by default, blocks running work and retries failed hosts in place", async () => {
  const nodes = [], posted = [], timers = [];
  let blocked = "还有任务在跑，结束之后才能卸载";
  const launch = { addEventListener(name, fn) { this[name] = fn; } };
  function h(tag, attrs, ...kids) {
    const node = { tag, attrs, kids, textContent: kids.filter(k => typeof k === "string").join(""),
      addEventListener(name, fn) { this[name] = fn; },
      append(...children) { this.kids.push(...children); },
      replaceChildren(...children) { this.kids = children; },
      showModal() { this.open = true; }, close() { this.open = false; }, focus() {},
    };
    nodes.push(node);
    return node;
  }
  const context = {
    AN: { h, L: zh => zh, load: async () => ({ blocked, ready: true }), post: async (path, body) => {
      posted.push([path, body]);
      return { ok: false, failures: [{ host: "Codex", error: "配置被占用" }] };
    } },
    document: { getElementById: () => launch, body: { append() {} } },
    location: { search: "" }, URLSearchParams,
    setTimeout: fn => timers.push(fn), clearTimeout() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../uninstall-settings.js`, "utf8"), context);
  launch.click();
  await new Promise(resolve => setImmediate(resolve));
  const toggle = nodes.find(n => n.tag === "input.switch-input");
  const confirm = nodes.find(n => n.tag === "button.danger");
  const cancel = nodes.find(n => n.tag === "button");
  const dialog = nodes.find(n => n.tag === "dialog.upd.uninstall-dialog");
  assert.equal(toggle.checked, false);
  assert.equal(toggle.disabled, true);
  assert.equal(confirm.disabled, true);
  blocked = null;
  await timers.pop()();
  assert.equal(confirm.disabled, false);
  await confirm.click();
  assert.equal(posted[0][0], "/app/uninstall");
  assert.equal(posted[0][1].delete_history, false);
  assert.equal(confirm.textContent, "重试");
  assert.equal(cancel.disabled, false);
  assert.ok(nodes.find(n => n.tag === "li" && n.textContent === "Codex：配置被占用"));
  toggle.checked = true;
  await confirm.click();
  assert.equal(posted[1][1].delete_history, true);
  assert.equal(nodes.filter(n => n.tag === "dialog.upd.uninstall-dialog").length, 1);
  await cancel.click();
  assert.equal(dialog.open, false);
  assert.equal(posted.at(-1)[0], "/app/uninstall/cancel");
});

test("reopening the retained settings frame with ?uninstall opens the uninstall dialog", () => {
  const sent = [], events = new Map();
  const frameWindow = { postMessage(data) { sent.push(data); } };
  const frame = { hidden: true, src: "", contentWindow: frameWindow };
  const header = { querySelectorAll: () => [], setAttribute() {}, removeAttribute() {} };
  const office = {
    AN: { h: () => frame, L: zh => zh, href: path => path },
    location: { href: "http://agentnave.localhost/chat/", origin: "http://agentnave.localhost", protocol: "http:", host: "agentnave.localhost" },
    URL,
    document: {
      hidden: false,
      documentElement: { dataset: {} },
      querySelector: () => header,
      getElementById: () => ({ inert: false }),
      body: { append() {} },
      addEventListener() {},
    },
    window: { addEventListener: (name, fn) => events.set(name, fn) },
    MutationObserver: undefined,
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../office-settings.js`, "utf8"), office);
  office.AN.navigate("/settings/");
  events.get("message")({ source: frameWindow, data: { type: "agentnave:settings", action: "ready" } });
  office.AN.navigate("/chat/");
  sent.length = 0;
  office.AN.navigate("/settings/?uninstall#about");
  assert.deepEqual(
    JSON.parse(JSON.stringify(sent.filter(item => item.action === "section" || item.action === "uninstall"))),
    [
      { type: "agentnave:settings", action: "section", hash: "#about" },
      { type: "agentnave:settings", action: "uninstall" },
    ],
  );

  // Inside the settings document itself, settings-frame forwards `uninstall` and ?uninstall strips itself from the URL.
  const replaced = [], opened = [];
  const winListeners = new Map(), docListeners = new Map();
  const settingsWindow = {
    parent: {},
    addEventListener: (name, fn) => winListeners.set(name, fn),
    dispatchEvent(event) { winListeners.get(event.type)?.(event); },
  };
  settingsWindow.window = settingsWindow;
  let dialog = null;
  const settingsCtx = {
    window: settingsWindow,
    globalThis: settingsWindow,
    Event: class { constructor(type) { this.type = type; } },
    CustomEvent: class { constructor(type, { detail }) { this.type = type; this.detail = detail; } },
    URL, URLSearchParams,
    location: { href: "http://agentnave.localhost/settings/?uninstall&embedded=1#about", pathname: "/settings/", search: "?uninstall&embedded=1", hash: "#about", origin: "http://agentnave.localhost", protocol: "http:", host: "agentnave.localhost" },
    history: { replaceState: (_s, _t, url) => replaced.push(url) },
    document: {
      documentElement: { dataset: {} },
      addEventListener: (name, fn) => docListeners.set(name, fn),
      getElementById: () => null,
      body: { append() {} },
    },
    AN: {
      h: tag => {
        const node = { tag, addEventListener() {}, append() {}, replaceChildren() {}, showModal() { opened.push(true); this.open = true; }, close() { this.open = false; }, focus() {} };
        if (tag.startsWith("dialog.")) dialog = node;
        return node;
      },
      L: zh => zh,
      load: async () => ({ blocked: null, ready: true }),
      post: async () => ({ ok: true }),
    },
    setTimeout: () => 0, clearTimeout() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../settings-frame.js`, "utf8"), settingsCtx);
  vm.runInNewContext(readFileSync(`${__dirname}/../uninstall-settings.js`, "utf8"), settingsCtx);
  assert.deepEqual(replaced, ["/settings/?embedded=1#about"]);
  assert.equal(opened.length, 1);
  winListeners.get("message")({ source: settingsWindow.parent, data: { type: "agentnave:settings", action: "uninstall" } });
  assert.equal(opened.length, 1, "an already-open dialog ignores duplicate requests");
  dialog.close();
  winListeners.get("message")({ source: settingsWindow.parent, data: { type: "agentnave:settings", action: "uninstall" } });
  assert.equal(opened.length, 2, "a closed dialog reopens when a new uninstall message arrives");
});

test("About surfaces service_upgraded guard and deferred blockers with retry action", async () => {
  const nodes = new Map();
  const element = () => ({ textContent: "", hidden: false, disabled: false, className: "", addEventListener() {}, setAttribute() {} });
  let status = {
    version: "1.19.0",
    update: { state: "failed", error: "更新已暂缓", blockers: [{ summary: "内嵌聊天终端仍在运行", action: "请关闭终端" }] },
    service: null,
    guard: null,
  };
  const S = {
    $: id => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    L: zh => zh,
    apiGetStatus: async () => status,
    apiCheckUpdate: async () => status,
    bindAdvanced() {},
    showNotice() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
    AN: { settings: S }, window: { addEventListener() {}, dispatchEvent() {} },
    document: { addEventListener() {} }, CustomEvent: class {},
  });
  await S.loadStatus();
  assert.equal(nodes.get("update-error-box").hidden, false);
  assert.match(nodes.get("update-error-text").textContent, /内嵌聊天终端仍在运行/);
  assert.equal(nodes.get("btn-retry-update").hidden, false);

  status = {
    version: "1.19.0",
    update: { state: "none" },
    service: null,
    guard: { state: "service_upgraded", target_version: "1.20.0", app_version: "1.19.0", message: "本机服务已升级至 v1.20.0，请重试更新" },
  };
  await S.loadStatus();
  assert.equal(nodes.get("update-error-box").hidden, false);
  assert.match(nodes.get("update-error-text").textContent, /本机服务已升级至 v1\.20\.0/);
  assert.equal(nodes.get("btn-retry-update").hidden, false);
});

test("clicking Check now before initial /app/status lands does not write a partial status or drop the initial load", async () => {
  const html = readFileSync(`${__dirname}/../settings.html`, "utf8");
  assert.match(html, /<button id="btn-check-update"[^>]*\bdisabled\b/, "#btn-check-update starts disabled until status loads");

  const nodes = new Map();
  const element = () => ({ textContent: "", hidden: false, disabled: true, className: "", addEventListener() {}, setAttribute() {}, removeAttribute() {} });
  let releaseInitial;
  let checks = 0;
  const S = {
    $: id => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    L: zh => zh,
    apiGetStatus: () => new Promise((resolve) => { releaseInitial = resolve; }),
    apiCheckUpdate: async () => { checks++; return { version: "2.0.0", update: { state: "none" }, service: { version: "2.0.0" } }; },
    bindAdvanced() {},
    showNotice() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
    AN: { settings: S }, window: { addEventListener() {}, dispatchEvent() {} },
    document: { addEventListener() {} }, CustomEvent: class {},
  });

  const initialLoad = S.loadStatus();
  await S.triggerCheckUpdate();
  assert.equal(checks, 0, "early check must not fire before initial status loads");
  assert.equal(nodes.get("app-version")?.textContent ?? "", "", "partial status must not render before initial status lands");

  releaseInitial({ version: "2.0.0", update: { state: "none" }, service: { version: "2.0.0" }, last_checked: new Date().toISOString() });
  await initialLoad;
  assert.equal(nodes.get("app-version").textContent, "v2.0.0");
  assert.equal(nodes.get("service-version").textContent, "v2.0.0");
  assert.equal(nodes.get("btn-check-update").disabled, false);
});

test("header update button refreshes title and aria-label immediately on agentnave:language without waiting for 60s poll", async () => {
  let lang = "zh-CN";
  let button;
  const listeners = new Map();
  const end = { prepend(node) { button = node; }, matches: () => false };
  const document = { hidden: false, querySelector: () => end, querySelectorAll: () => [], addEventListener() {} };
  const window = { dispatchEvent() {} };
  const AN = {
    h: () => ({
      textContent: "", dataset: {}, title: "", attrs: {}, listeners: {},
      setAttribute(k, v) { this.attrs[k] = v; },
      addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    }),
    L: (zh, en) => (lang.startsWith("en") ? en : zh),
    load: async () => ({ version: "2.0.0", update: { state: "none" }, service: null }),
    post: async () => ({ version: "2.0.0", update: { state: "none" }, service: null, check_answered: true }),
    isHidden: () => false,
    onVisibility() {},
  };
  const context = {
    AN, document, window,
    CustomEvent: class { constructor(type, { detail }) { this.type = type; this.detail = detail; } },
    addEventListener(event, fn) { (listeners.get(event) || listeners.set(event, []).get(event)).push(fn); },
    setTimeout: () => 1,
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../common-status.js`, "utf8"), context);
  const emit = (name, event = {}) => { for (const fn of listeners.get(name) || []) fn(event); };

  assert.equal(button.title, "检查更新");
  assert.equal(button.attrs["aria-label"], "检查更新");
  lang = "en";
  emit("agentnave:language");
  assert.equal(button.title, "Check for updates");
  assert.equal(button.attrs["aria-label"], "Check for updates");

  emit("agentnave:status", { detail: { version: "2.0.0", update: { state: "available", version: "2.1.0" }, service: null } });
  assert.equal(button.title, "Update to v2.1.0");
  lang = "zh-CN";
  emit("agentnave:language");
  assert.equal(button.title, "可更新到 v2.1.0");
  assert.equal(button.attrs["aria-label"], "可更新到 v2.1.0");

  // Transient check note also updates immediately on language switch.
  emit("agentnave:status", { detail: { version: "2.0.0", update: { state: "none" }, service: null } });
  button.listeners.click[0]();
  await new Promise((r) => setImmediate(r));
  assert.equal(button.title, "已是最新版本 v2.0.0");
  lang = "en";
  emit("agentnave:language");
  assert.equal(button.title, "Up to date: v2.0.0");
  assert.equal(button.attrs["aria-label"], "Up to date: v2.0.0");
});

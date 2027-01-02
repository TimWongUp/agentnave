const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

function appearance({ saved = {}, systemReduce = false, failWrite = false, transport } = {}) {
  const listeners = {}, requests = [], buttons = [], nodes = new Map();
  const on = (name, fn) => { (listeners[name] ||= []).push(fn); };
  const emit = async (name, event = {}) => { for (const fn of listeners[name] || []) await fn(event); };
  const root = { dataset: { theme: saved.theme || "system", motion: saved.motion || "system" } };
  const document = { documentElement: root, querySelectorAll: () => buttons, getElementById: id => nodes.get(id), addEventListener: on };
  const context = {
    document, window: { addEventListener: on, dispatchEvent(event) { void emit(event.type, event); } },
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } }, location: { protocol: "agentnave:" }, queueMicrotask,
    matchMedia: query => ({ matches: query.includes("reduced-motion") ? systemReduce : false, addEventListener() {} }),
    addEventListener: on,
    async fetch(path, options) {
      requests.push({ path, options });
      if (transport) return transport(path, options);
      if (options?.method === "POST") {
        if (failWrite) return { ok: false, status: 500 };
        Object.assign(saved, JSON.parse(options.body).general);
      }
      return { ok: true, json: async () => ({ preferences: { general: { ...saved } }, error: null }) };
    },
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../appearance.js`, "utf8"), context);
  function h(tag, attributes, ...children) {
    const node = { tag, children, attributes, classList: { toggle() {} },
      append(...items) { this.children.push(...items); }, replaceChildren(...items) { this.children = items; }, dataset: { themeChoice: attributes["data-theme-choice"] },
      listeners: {}, setAttribute(key, value) { this.attributes[key] = value; },
      addEventListener(name, fn) { this.listeners[name] = fn; } };
    if (tag === "button") buttons.push(node);
    return node;
  }
  function settings() {
    for (const id of ["general-main", "general-motion", "general-launch"]) nodes.set(id, h("div", {}));
    nodes.set("pane-general", { hidden: false });
    context.AN = { h, $: id => nodes.get(id), L: (zh, en) => en, shellOS: () => "macos",
      load: async path => (await context.fetch(path)).json(),
      post: async (path, body) => (await context.fetch(path, { method: "POST", headers: {}, body: JSON.stringify(body) })).json() };
    vm.runInNewContext(readFileSync(`${__dirname}/../general-settings.js`, "utf8"), context);
    return nodes.get("general-main");
  }
  return { api: context.window.ANAppearance, root, emit, requests, saved, buttons, h, settings };

}

test("all motion choices override or follow the system and native broadcasts reach open pages", async () => {
  const app = appearance({ systemReduce: true });
  assert.equal(app.api.reducedMotion.matches, true);
  await app.emit("agentnave:preferences", { detail: { theme: "light", motion: "full" } });
  assert.equal(app.api.reducedMotion.matches, false);
  assert.equal(app.root.dataset.theme, "light");
  app.api.applyPreferences({ motion: "reduce" });
  assert.equal(app.api.reducedMotion.matches, true);
  const animated = appearance({ systemReduce: false });
  assert.equal(animated.api.reducedMotion.matches, false);
  animated.api.applyPreferences({ motion: "reduce" });
  assert.equal(animated.api.reducedMotion.matches, true);
});

test("on battery characters stand still only when the switch is turned on", () => {
  const app = appearance({ saved: { motion: "full" } });
  app.root.dataset.onBattery = "true";
  assert.equal(app.api.reducedMotion.matches, false, "off by default");
  assert.equal(app.api.preferences().battery_still, false);
  app.api.applyPreferences({ battery_still: true });
  assert.equal(app.api.reducedMotion.matches, true);
  app.api.applyPreferences({ battery_still: false });
  assert.equal(app.api.reducedMotion.matches, false);
  app.api.applyPreferences({ battery_still: true });
  delete app.root.dataset.onBattery;
  assert.equal(app.api.reducedMotion.matches, false);
});

test("the header switches persist preferences and keep the choice on failure", async () => {
  const app = appearance();
  app.api.themeSwitch(app.h, (zh, en) => en);
  await app.buttons[1].listeners.click();
  assert.equal(app.saved.theme, "light");
  assert.deepEqual(JSON.parse(app.requests[0].options.body), { general: { theme: "light" } });
  const failed = appearance({ saved: { theme: "dark" }, failWrite: true });
  failed.api.themeSwitch(failed.h, (zh, en) => en);
  await failed.buttons[1].listeners.click();
  assert.equal(failed.root.dataset.theme, "dark");
});

const flush = () => new Promise(resolve => setImmediate(resolve));

test("settings follow a shortcut and let the previous theme be selected again", async () => {
  const app = appearance({ saved: { theme: "dark" } });
  const settings = app.settings();
  await flush();
  app.api.themeSwitch(app.h, (zh, en) => en);
  await app.buttons.find(button => button.attributes["data-theme-choice"] === "light").listeners.click();
  await flush();
  let choices = settings.children[0].children[1].children;
  assert.equal(choices[1].attributes["aria-checked"], "true");
  await choices[2].listeners.click();
  await flush();
  assert.equal(app.saved.theme, "dark");
  app.saved.theme = "light";
  await app.emit("focus");
  choices = settings.children[0].children[1].children;
  assert.equal(choices[1].attributes["aria-checked"], "true");
});

test("every office theme can be picked in the settings, is saved and worn at once, and one that is not known changes nothing", async () => {
  const app = appearance(), settings = app.settings(), names = () => settings.children[1].children[1].children.filter((node) => node.attributes.role === "radio");
  await flush();
  assert.deepEqual(names().map((node) => node.children.join("")), ["Clockwork", "Tide", "Fan"]);
  for (const [i, theme] of [[2, "fan"], [1, "tide"], [2, "fan"]]) {
    await names()[i].listeners.click();
    await flush();
    assert.deepEqual([app.saved.office_theme, app.root.dataset.officeTheme], [theme, theme]);
  }
  assert.equal(names()[2].attributes["aria-checked"], "true");
  app.api.applyPreferences({ office_theme: "later" });
  assert.equal(app.root.dataset.officeTheme, "fan");
  assert.equal(app.api.preferences().office_theme, "fan");
});

test("a stale GET cannot overwrite preferences broadcast from another window", async () => {
  let release, began;
  const started = new Promise(resolve => { began = resolve; });
  const saved = { theme: "light" };
  const old = appearance({ transport: async () => {
    began();
    return new Promise(resolve => { release = () => resolve({ ok: true, json: async () => ({ preferences: { general: {} }, effective: { general: { theme: "system" } } }) }); });
  } });
  const pending = old.emit("DOMContentLoaded");
  await started;
  await old.emit("agentnave:preferences", { detail: saved });
  release();
  await pending;
  assert.equal(old.root.dataset.theme, "light");
});

test("settings.html scripts load in declared order and language switch respects unsaved changes", async () => {
  const html = readFileSync(`${__dirname}/../settings.html`, "utf8");
  const scripts = [...html.matchAll(/<script src="([^"]+)" defer><\/script>/g)].map(m => m[1]);
  assert.match(html, /id="nav-avatars"[^>]*data-en="Characters">角色形象</);
  const paneAvatars = html.slice(html.indexOf('id="pane-avatars"'), html.indexOf('id="pane-general"'));
  const paneGeneral = html.slice(html.indexOf('id="pane-general"'), html.indexOf('id="pane-storage"'));
  assert.match(paneAvatars, /id="general-motion"/);
  assert.doesNotMatch(paneGeneral, /id="general-motion"/);

  const elements = new Map();
  function makeNode(tag = "div", id = "") {
    const node = {
      tagName: tag.toUpperCase(), id, className: "", textContent: "", value: "", hidden: false, disabled: false,
      dataset: {}, style: { setProperty() {} }, attributes: {}, listeners: {}, children: [], options: [],
      classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
      setAttribute(k, v) { this.attributes[k] = String(v); },
      removeAttribute(k) { delete this.attributes[k]; },
      getAttribute(k) { return this.attributes[k] ?? null; },
      addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
      prepend(...kids) { this.children.unshift(...kids.flat().filter(Boolean)); },
      append(...kids) { this.children.push(...kids.flat().filter(Boolean)); if (this.tagName === "SELECT") this.options = this.children; },
      appendChild(child) { if (child) this.children.push(child); return child; },
      replaceChildren(...kids) { this.children = kids.flat().filter(Boolean); },
      querySelectorAll(sel) {
        if (sel === "button") return this.children.filter(c => c.tagName === "BUTTON");
        return [];
      },
      querySelector() { return null; },
      matches() { return false; },
      closest() { return null; },
      focus() {},
      get childElementCount() { return this.children.length; },
    };
    if (id) elements.set(id, node);
    return node;
  }
  const getEl = id => elements.get(id) || makeNode("div", id);
  ["preset-off", "preset-split", "preset-parallel", "preset-custom"].forEach(id => {
    const b = makeNode("button", id);
    b.dataset.preset = id.replace("preset-", "");
    getEl("orchestration-presets").children.push(b);
  });

  const posts = [];
  let reloaded = 0;
  const root = makeNode("html");
  root.lang = "zh-CN";
  root.dataset = { theme: "system", motion: "system", lang: "system" };
  const document = {
    documentElement: root, hidden: false, visibilityState: "visible", activeElement: null,
    body: makeNode("body"),
    currentScript: { src: "http://127.0.0.1/avatars.js" },
    getElementById: getEl,
    createElement: tag => makeNode(tag),
    createElementNS: (_ns, tag) => makeNode(tag),
    createTextNode: text => ({ nodeType: 3, textContent: String(text) }),
    createDocumentFragment: () => makeNode("fragment"),
    querySelector: () => makeNode("header"),
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const context = {
    window: null, document, navigator: { language: "zh-CN", userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X)" },
    location: { protocol: "http:", hostname: "127.0.0.1", search: "", hash: "#general", href: "http://127.0.0.1/settings/#general", reload() { reloaded += 1; } },
    history: { replaceState(_s, _t, url) { context.location.hash = url; } },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {}, CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    Event: class { constructor(t) { this.type = t; } },
    URL, URLSearchParams, CSS: { escape: s => s }, queueMicrotask,
    MutationObserver: class { observe() {} },
    requestAnimationFrame: () => 1, cancelAnimationFrame() {},
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
    structuredClone,
    async fetch(url, opts) {
      const path = String(url);
      if (opts?.method === "POST") posts.push({ path, body: opts.body ? JSON.parse(opts.body) : null });
      if (path.includes("avatar-settings") || path.includes("/app/characters")) return { ok: true, json: async () => ({}) };
      if (path.startsWith("/settings/members")) return { ok: true, json: async () => ({ document: { version: 1, clis: {}, modes: {} }, detected: {}, review: { seats: {} } }) };
      if (path === "/app/orchestration") return { ok: true, json: async () => ({
        document: { version: 1, preset: "split" },
        bosses: [
          { keys: ["antigravity"], labels: ["Antigravity"], ids: ["antigravity"], mark: "antigravity" },
          { keys: ["claude"], labels: ["Claude Code"], ids: ["claude"], mark: "claude" },
        ],
        presets: { split: "rule" },
        files: [],
      }) };
      if (path === "/app/preferences") return { ok: true, json: async () => ({ preferences: { general: { language: "system" } }, effective: { general: { language: "system" } } }) };
      if (path === "/app/settings") return { ok: true, json: async () => ({ settings: { max_running: 8 } }) };
      if (path === "/app/alerts") return { ok: true, json: async () => ({ alerts: {}, sound_choices: [] }) };
      if (path === "/app/hosts") return { ok: true, json: async () => ({
        service: { installed: true, command: "agentnave-mcp" },
        hosts: [
          {
            id: "antigravity", boss: "antigravity", default_host_cli: "launch", label: "Antigravity",
            status: "connected", skill: { state: "app", version: "" }, entry: "agentnave",
            has_host_env: true, config_path: "/tmp/agy.json",
            layers: [{ scope: "user", path: "/tmp/agy.json", has_entry: true }],
          },
          {
            id: "claude", boss: "claude", default_host_cli: "subagent", label: "Claude Code",
            status: "connected", skill: { state: "app", version: "" }, entry: "agentnave",
            has_host_env: true, config_path: "/tmp/claude.json",
            layers: [{ scope: "user", path: "/tmp/claude.json", has_entry: true }],
          },
        ],
        backups: {},
      }) };
      if (path === "/app/seats") return { ok: true, json: async () => ({
        document: { version: 1 },
        providers: [
          { id: "gemini", name_zh: "Gemini", name_en: "Gemini", key: "required", default_model: "g2", models: [{ id: "g2", name: "g2" }] },
          { id: "openai", name_zh: "OpenAI", name_en: "OpenAI", key: "required", fixed_model: true, default_model: "o1", models: [] },
        ],
        keys: {},
      }) };
      if (path === "/app/skills") return { ok: true, json: async () => ({ skills: [] }) };
      if (path === "/app/storage") return { ok: true, json: async () => ({ total_bytes: 0, workspaces: 0 }) };
      return { ok: true, json: async () => ({}) };
    },
  };
  context.window = context;
  context.window.dispatchEvent = () => {};
  context.window.scrollTo = () => {};

  const mapPath = src => src === "/avatars.js" ? `${__dirname}/../avatars/avatars.js`
    : src.startsWith("/chat/") ? `${__dirname}/../${src.slice(6)}`
    : `${__dirname}/../${src.slice(2)}`;
  for (const src of scripts) {
    vm.runInNewContext(readFileSync(mapPath(src), "utf8"), context, { filename: src });
  }

  // The old 评审 link opens its own page now; the page itself keeps its own address.
  for (const link of ["advanced", "review"]) {
    context.AN.settings.setTab("apps");
    context.AN.settings.setTab(link);
    assert.equal(context.AN.settings.currentTab, "review");
    assert.equal(getEl("pane-review").hidden, false);
    assert.equal(getEl("pane-orchestration").hidden, true);
    assert.equal(getEl("nav-review").attributes["aria-current"], "page");
  }
  context.AN.settings.setTab("orchestration");
  assert.equal(getEl("pane-review").hidden, true);
  await new Promise(r => setImmediate(r));
  // Each app expands in place and reveals "Tasks for its own CLI" inside its Advanced fold.
  const walkAll = (node, match) => {
    const out = [];
    const visit = (n) => {
      if (!n || typeof n !== "object") return;
      if (match(n)) out.push(n);
      for (const c of n.children || []) visit(c);
    };
    visit(node);
    return out;
  };
  const selectedHostCli = (hostId) => {
    const findPick = () => walkAll(getEl("cli-cards"), c => c.dataset?.focusKey === `select/cli:${hostId}`)[0];
    const pick = findPick();
    if (pick.getAttribute("aria-expanded") !== "true") pick.listeners.click[0]();
    const advBtn = walkAll(getEl("cli-cards"), c => c.dataset?.focusKey === `${hostId}/adv`)[0];
    if (advBtn.getAttribute("aria-expanded") !== "true") advBtn.listeners.click[0]();
    const row = walkAll(getEl("cli-cards"), c => c.className?.includes("hc-hostcli") && c.getAttribute("data-host") === hostId)[0];
    const select = row.children[1].children[0];
    return select.options.find(o => o.getAttribute("selected") !== null)?.getAttribute("value");
  };
  assert.equal(selectedHostCli("antigravity"), "launch");
  assert.equal(selectedHostCli("claude"), "subagent");
  const customText = getEl("custom-text");
  customText.value = "my custom rule";
  customText.listeners.input[0]();
  context.AN.settings.setTab("general");

  // Click "English" in #general-language while Advanced has unsaved edits.
  const langRow = getEl("general-language").children[0];
  await context.AgentNaveLanguageSettings.load();
  assert.equal(getEl("general-language").children[0], langRow, "focus refresh keeps the pressed language button mounted");
  const langButtons = langRow.children[1].children;
  const enBtn = langButtons.find(b => b.children.includes("English"));
  await enBtn.listeners.click[0]();

  // Language was not saved or reloaded yet; the page asks first.
  assert.equal(reloaded, 0);
  assert.equal(posts.filter(p => p.path === "/app/preferences").length, 0);
  const confirmBox = () => document.body.children.findLast((c) => c.className?.includes("leave-dialog"));
  assert.equal(confirmBox().open, true);

  // Clicking "继续编辑" cancels the switch and keeps the draft.
  const [stayBtn] = confirmBox().children[2].children;
  stayBtn.listeners.click[0]();
  assert.equal(confirmBox().open, false);
  assert.equal(reloaded, 0);
  assert.equal(posts.filter(p => p.path === "/app/preferences").length, 0);
  assert.equal(customText.value, "my custom rule");

  // Trigger language switch again and confirm "放弃修改并离开".
  await enBtn.listeners.click[0]();
  const [, confirmDiscardBtn] = confirmBox().children[2].children;
  confirmDiscardBtn.listeners.click[0]();
  await new Promise(r => setImmediate(r));
  assert.equal(posts.filter(p => p.path === "/app/preferences").length, 1);
  assert.deepEqual(posts.find(p => p.path === "/app/preferences").body, { general: { language: "en" } });
  assert.equal(reloaded, 1);
  const translated = makeNode("span");
  translated.dataset.en = "Resume";
  translated.childNodes = [{ nodeType: 3, nodeValue: context.AN.L("继续", "Resume") }];
  const message = makeNode("p");
  message.childNodes = [{ nodeType: 3, nodeValue: "继续" }];
  message.closest = () => true;
  document.querySelectorAll = selector => {
    assert.notEqual(selector, "*", "never scan the entire workspace for translations");
    return selector === "[data-en]" ? [translated] : [];
  };
  context.AN.setLanguage("en");
  assert.equal(translated.childNodes[0].nodeValue, "Resume");
  assert.equal(message.childNodes[0].nodeValue, "继续", "language changes never translate conversation text");
  assert.equal(context.AN.MEMBER.running[0], "Running");
  context.AN.setLanguage("zh-CN");
  assert.equal(translated.childNodes[0].nodeValue, "继续");
  assert.equal(reloaded, 1, "the mounted office can change language without another document reload");

  // #20.1 & #07: tray_count is a switch, and turning it off hides tray_font; opening avatars loads general-motion.
  context.AN.settings.setTab("avatars");
  await new Promise(r => setImmediate(r));
  assert.equal(getEl("general-motion").children.length, 2);
  const launchRows = () => getEl("general-launch").children;
  const trayCountRow = launchRows().find(r => r.children[0].children[0] === "菜单栏显示工作人数");
  assert.equal(trayCountRow.children[1].attributes.type, "checkbox");
  assert.equal(trayCountRow.children[1].className, "switch-input");
  assert.ok(launchRows().some(r => r.children[0].children[0] === "菜单栏数字字体"));
  trayCountRow.children[1].checked = false;
  await trayCountRow.children[1].listeners.change[0]();
  assert.equal(launchRows().some(r => r.children[0].children[0] === "菜单栏数字字体"), false);

  // #09: Leaving Settings with Voice or Decision key drafts opens lightweight leave dialog focusing Keep editing.
  let navigated = null;
  context.window.AgentNaveSettingsFrame = { navigate: (url) => { navigated = url; return true; } };
  context.window.AgentNaveVoiceSettings = { hasDrafts: () => true, discardDrafts() { this.discarded = true; } };
  assert.equal(context.AN.settings.confirmLeave("http://127.0.0.1/chat/"), true);
  const leaveDlg = document.body.children.findLast(c => c.className?.includes("leave-dialog"));
  assert.ok(leaveDlg && leaveDlg.open);
  const [dlgStay] = leaveDlg.children[2].children;
  assert.equal(dlgStay.children[0].textContent, "继续编辑");
  dlgStay.listeners.click[0]();
  assert.equal(leaveDlg.open, false);
  assert.equal(navigated, null);

  assert.equal(context.AN.settings.confirmLeave("http://127.0.0.1/chat/"), true);
  const leaveDlg2 = document.body.children.findLast(c => c.className?.includes("leave-dialog"));
  leaveDlg2.children[2].children[1].listeners.click[0]();
  assert.equal(context.window.AgentNaveVoiceSettings.discarded, true);
  assert.equal(navigated, "http://127.0.0.1/chat/");

  // Deep-linking #decision opens the decision model's row on 编排与工位; a source still waiting for its key is asked about.
  context.window.AgentNaveVoiceSettings = { hasDrafts: () => false, discardDrafts() {} };
  navigated = null;
  context.location.hash = "#decision";
  context.AN.settings.setTab("decision");
  await new Promise(r => setImmediate(r));
  assert.equal(getEl("pane-orchestration").hidden, false);
  assert.equal(context.AN.settings.currentTab, "orchestration");
  const providerSelect = walkAll(getEl("decision-settings"), c => c.dataset?.focusKey === "decision/provider")[0];
  providerSelect.listeners.change[0]({ target: { value: "openai" } });
  context.AN.settings.setTab("general");
  assert.equal(context.AN.settings.confirmLeave("http://127.0.0.1/chat/"), true);
  assert.equal(navigated, null);
  assert.equal(confirmBox().open, true);
  confirmBox().children[2].children[1].listeners.click[0]();
  assert.equal(context.window.AgentNaveSeats.changed(), false);
  assert.equal(navigated, "http://127.0.0.1/chat/");

  // A save under way is let through first; when it fails, the page stays open and says so.
  for (const [saved, target] of [[false, null], [true, "http://127.0.0.1/chat/"]]) {
    navigated = null;
    let running = Promise.resolve(saved);
    context.AN.settings.savingNow = () => running;
    assert.equal(context.AN.settings.confirmLeave("http://127.0.0.1/chat/"), true);
    running = null;
    await new Promise(r => setImmediate(r));
    assert.equal(navigated, target);
  }
});

test("Windows caption maximize button updates title and aria-label when maximized and restored", async () => {
  const source = readFileSync(`${__dirname}/../common.js`, "utf8").replace(/\r\n/g, "\n");
  const start = source.indexOf("function captionButtons(topBar, act) {");
  const end = source.indexOf("\n  if (root.dataset.embedded !== \"true\")", start);
  const fnSource = source.slice(start, end);

  for (const [lang, expected] of [
    ["zh-CN", { max: "最大化", restore: "还原" }],
    ["en", { max: "Maximize", restore: "Restore" }],
  ]) {
    const classes = new Set();
    let maximized = true;
    const resizeListeners = [];
    const created = [];
    const makeEl = (tag) => ({
      tag,
      attrs: {},
      children: [],
      listeners: {},
      classList: {
        toggle(name, force) {
          if (force) classes.add(name);
          else classes.delete(name);
          return force;
        },
      },
      setAttribute(name, value) { this.attrs[name] = value; },
      getAttribute(name) { return this.attrs[name]; },
      append(...kids) { this.children.push(...kids); },
      addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    });
    const barEnd = makeEl("div");
    const topBar = { querySelector: selector => (selector === ".bar-end" ? barEnd : null) };
    const context = {
      document: {
        documentElement: makeEl("html"),
        createElementNS: (_ns, tag) => makeEl(tag),
      },
      L: (zh, en) => (lang.startsWith("en") ? en : zh),
      h: (tag, props, ...kids) => {
        const el = makeEl(tag);
        for (const [k, v] of Object.entries(props || {})) el.setAttribute(k, v);
        el.append(...kids);
        created.push(el);
        return el;
      },
      fetch: async () => ({ ok: true, json: async () => ({ maximized }) }),
      addEventListener: (name, fn) => { if (name === "resize") resizeListeners.push(fn); },
      setTimeout: (fn) => { fn(); return 1; },
      clearTimeout: () => {},
    };
    vm.runInNewContext(`${fnSource}; captionButtons(topBar, () => {});`, { ...context, topBar });

    const maxBtn = created.find(el => el.tag.includes("win-max"));
    assert.ok(maxBtn);
    await new Promise(r => setImmediate(r));
    assert.equal(classes.has("maximized"), true);
    assert.equal(maxBtn.getAttribute("title"), expected.restore);
    assert.equal(maxBtn.getAttribute("aria-label"), expected.restore);

    maximized = false;
    resizeListeners.forEach(fn => fn());
    await new Promise(r => setImmediate(r));
    assert.equal(classes.has("maximized"), false);
    assert.equal(maxBtn.getAttribute("title"), expected.max);
    assert.equal(maxBtn.getAttribute("aria-label"), expected.max);
  }
});

test("settings tab switches load each section once without duplicate hashchange GETs, while direct #hash and window focus still refresh", async () => {
  const html = readFileSync(`${__dirname}/../settings.html`, "utf8");
  const scripts = [...html.matchAll(/<script src="([^"]+)" defer><\/script>/g)].map((m) => m[1]);
  const mapPath = (src) => src === "/avatars.js" ? `${__dirname}/../avatars/avatars.js`
    : src.startsWith("/chat/") ? `${__dirname}/../${src.slice(6)}`
    : `${__dirname}/../${src.slice(2)}`;

  async function bootSettings(initialHash) {
    const elements = new Map();
    const winListeners = new Map();
    const docListeners = new Map();
    const gets = [];
    const timers = new Map();
    let nextTimer = 1;
    function makeNode(tag = "div", id = "") {
      const node = {
        tagName: tag.toUpperCase(), id, className: "", textContent: "", value: "",
        hidden: id.startsWith("pane-"),
        disabled: false, dataset: {}, style: { setProperty() {} }, attributes: {}, listeners: {}, children: [], options: [],
        classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
        setAttribute(k, v) { this.attributes[k] = String(v); },
        removeAttribute(k) { delete this.attributes[k]; },
        getAttribute(k) { return this.attributes[k] ?? null; },
        addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
        prepend(...kids) { this.children.unshift(...kids.flat().filter(Boolean)); },
        append(...kids) { this.children.push(...kids.flat().filter(Boolean)); if (this.tagName === "SELECT") this.options = this.children; },
        appendChild(child) { if (child) this.children.push(child); return child; },
        replaceChildren(...kids) { this.children = kids.flat().filter(Boolean); },
        querySelectorAll: () => [],
        querySelector: () => null,
        matches: () => false,
        closest: () => null,
        focus() {},
        get childElementCount() { return this.children.length; },
      };
      if (id) elements.set(id, node);
      return node;
    }
    const getEl = (id) => elements.get(id) || makeNode("div", id);
    const root = makeNode("html");
    root.lang = "zh-CN";
    root.dataset = { theme: "system", motion: "system", lang: "system" };
    const document = {
      documentElement: root, hidden: false, visibilityState: "visible", activeElement: null,
      body: makeNode("body"),
      currentScript: { src: "http://127.0.0.1/avatars.js" },
      getElementById: getEl,
      createElement: (tag) => makeNode(tag),
      createElementNS: (_ns, tag) => makeNode(tag),
      createTextNode: (text) => ({ nodeType: 3, textContent: String(text) }),
      createDocumentFragment: () => makeNode("fragment"),
      querySelector: () => makeNode("header"),
      querySelectorAll: () => [],
      addEventListener(type, fn) { (docListeners.get(type) || docListeners.set(type, []).get(type)).push(fn); },
    };
    const context = {
      window: null, document, navigator: { language: "zh-CN", userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X)" },
      location: { protocol: "http:", hostname: "127.0.0.1", search: "", hash: initialHash, href: `http://127.0.0.1/settings/${initialHash}`, reload() {} },
      history: { replaceState(_s, _t, url) { context.location.hash = url; } },
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
      matchMedia: () => ({ matches: false, addEventListener() {} }),
      addEventListener(type, fn) { (winListeners.get(type) || winListeners.set(type, []).get(type)).push(fn); },
      CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
      Event: class { constructor(t) { this.type = t; } },
      URL, URLSearchParams, CSS: { escape: (s) => s }, queueMicrotask,
      MutationObserver: class { observe() {} },
      requestAnimationFrame: () => 1, cancelAnimationFrame() {},
      setTimeout(fn, ms) { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
      clearTimeout(id) { timers.delete(id); },
      setInterval: () => 1, clearInterval() {},
      structuredClone,
      async fetch(url, opts) {
        const path = String(url);
        if (!opts?.method || opts.method === "GET") gets.push(path);
        if (path === "/app/preferences") return { ok: true, json: async () => ({ preferences: { general: { language: "system" } }, effective: { general: { language: "system" } } }) };
        if (path === "/app/storage") return { ok: true, json: async () => ({ retention_days: null, path: "/tmp/an", bytes: 0 }) };
        if (path === "/app/memory") return { ok: true, json: async () => ({ root: "/tmp/mem", bosses: [] }) };
        if (path === "/app/memory/pages") return { ok: true, json: async () => ({ pages: [] }) };
        if (path === "/app/memory/dream") return { ok: true, json: async () => ({ schedule: { enabled: true }, running: false, runs: [] }) };
        if (path === "/app/memory/dream/usage") return { ok: true, json: async () => ({ scanning: false, periods: [] }) };
        if (path.startsWith("/settings/members")) return { ok: true, json: async () => ({ document: { version: 1, clis: {}, modes: {} }, detected: {}, review: { seats: {} } }) };
        if (path === "/app/hosts") return { ok: true, json: async () => ({ service: { installed: true }, hosts: [], backups: {} }) };
        if (path === "/app/orchestration") return { ok: true, json: async () => ({ document: { version: 1, preset: "off" }, bosses: [], presets: {}, files: [] }) };
        if (path === "/app/skills") return { ok: true, json: async () => ({ skills: [] }) };
        if (path === "/app/status") return { ok: true, json: async () => ({ version: "1.0.0", update: { state: "none" }, service: null }) };
        return { ok: true, json: async () => ({}) };
      },
    };
    context.window = context;
    context.window.dispatchEvent = () => {};
    context.window.scrollTo = () => {};
    for (const src of scripts) {
      vm.runInNewContext(readFileSync(mapPath(src), "utf8"), context, { filename: src });
    }
    const flush = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
    await flush();
    const count = (path) => gets.filter((u) => u === path).length;
    const clear = () => { gets.length = 0; };
    const goHash = async (hash) => {
      clear();
      context.location.hash = hash;
      for (const fn of winListeners.get("hashchange") || []) fn();
      await flush();
    };
    const emitFocus = async () => {
      clear();
      for (const fn of winListeners.get("focus") || []) fn();
      await flush();
    };
    const emitVisible = async () => {
      clear();
      document.hidden = false;
      for (const fn of docListeners.get("visibilitychange") || []) fn();
      await flush();
    };
    return { context, count, clear, goHash, emitFocus, emitVisible, timers };
  }

  // Direct load with #storage loads storage + isolated-cleanup once each (no duplicates).
  // (avatar-settings.js and about-settings.js also read /app/preferences once at boot.)
  const directStorage = await bootSettings("#storage");
  assert.equal(directStorage.count("/app/storage"), 1);
  assert.equal(directStorage.count("/app/preferences"), 3);

  // Direct load with #general loads language, general, alerts once each (+2 boot readers = 5 total).
  const directGeneral = await bootSettings("#general");
  assert.equal(directGeneral.count("/app/preferences"), 5);

  // Tab switching from #apps fires each pane's loaders once, with zero duplicate hashchange GETs.
  const app = await bootSettings("#apps");
  await app.goHash("#general");
  assert.equal(app.count("/app/preferences"), 3, "switching to #general calls language/general/alerts once each");
  await app.goHash("#avatars");
  assert.equal(app.count("/app/preferences"), 1, "switching #general -> #avatars refreshes only general-settings once");
  const timersBeforeMemory = new Set(app.timers.keys());
  await app.goHash("#memory");
  assert.equal(app.count("/app/memory"), 1, "switching to #memory loads memory-settings once");
  assert.equal(app.count("/app/memory/dream"), 1, "switching to #memory loads memory-dream once");
  const dreamTimerIds = [...app.timers.entries()]
    .filter(([id, entry]) => !timersBeforeMemory.has(id) && (entry.ms === 3000 || entry.ms === 5000))
    .map(([id]) => id);
  assert.equal(dreamTimerIds.length, 1, "memory-dream arms its polling timer while #memory is visible");
  await app.goHash("#storage");
  assert.equal(dreamTimerIds.some((id) => app.timers.has(id)), false, "leaving #memory clears memory-dream polling timer");
  assert.equal(app.count("/app/memory"), 0, "leaving #memory does not re-fetch memory");
  assert.equal(app.count("/app/memory/dream"), 0, "leaving #memory does not re-fetch dream");
  assert.equal(app.count("/app/storage"), 1, "switching to #storage loads storage-settings once");
  assert.equal(app.count("/app/preferences"), 1, "switching to #storage loads isolated-cleanup once");

  // Returning to window via focus and visibilitychange still refreshes the visible #storage pane.
  await app.emitFocus();
  assert.equal(app.count("/app/storage"), 1, "window focus still refreshes visible #storage pane");
  assert.equal(app.count("/app/preferences"), 1, "window focus still refreshes visible isolated-cleanup");
  await app.emitVisible();
  assert.equal(app.count("/app/storage"), 1, "visibilitychange still refreshes visible #storage pane");
  assert.equal(app.count("/app/preferences"), 1, "visibilitychange still refreshes visible isolated-cleanup");
});

test("avatars.js loads avatar-settings once on startup without registering a polling interval", async () => {
  const fetches = [];
  let intervals = 0;
  const ctx = {
    window: null,
    document: {
      hidden: false,
      currentScript: { src: "http://127.0.0.1/avatars.js" },
      querySelectorAll: () => [],
      createElement: () => ({ style: {}, dataset: {}, replaceChildren() {}, append() {} }),
    },
    URL,
    Event: class { constructor(t) { this.type = t; } },
    setInterval() { intervals += 1; return intervals; },
    async fetch(url) {
      fetches.push(String(url));
      return { ok: true, json: async () => ({}) };
    },
  };
  ctx.window = ctx;
  ctx.window.dispatchEvent = () => {};
  vm.createContext(ctx);
  vm.runInContext(readFileSync(`${__dirname}/../avatars/avatars.js`, "utf8"), ctx);
  await new Promise((r) => setImmediate(r));
  assert.equal(fetches.length, 1);
  assert.match(fetches[0], /\/avatar-settings$/);
  assert.equal(intervals, 0);
});

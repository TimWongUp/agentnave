const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { createPage } = require("./helpers/dom.cjs");

function makeNode(tag, { text = "", attrs = {}, dataset = {}, childNodes = null } = {}) {
  const attributes = { ...attrs };
  const ds = { ...dataset };
  const node = {
    tagName: tag.toUpperCase(),
    textContent: text,
    dataset: ds,
    attributes,
    children: [],
    childNodes: childNodes || (text ? [{ nodeType: 3, nodeValue: text }] : []),
    classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
    style: {},
    listeners: {},
    setAttribute(k, v) { attributes[k] = String(v); },
    getAttribute(k) { return Object.hasOwn(attributes, k) ? attributes[k] : null; },
    removeAttribute(k) { delete attributes[k]; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    append(...kids) { this.children.push(...kids.flat(Infinity).filter((k) => k != null && k !== false)); },
    prepend(...kids) { this.children.unshift(...kids.flat(Infinity).filter((k) => k != null && k !== false)); },
    replaceChildren(...kids) { this.children = kids.flat(Infinity).filter((k) => k != null && k !== false); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return node;
}

function bootCommon({ initialLang = "zh-CN", navigatorLanguage = "zh-CN", search = "", nodes = [], scoringLink = null } = {}) {
  const root = makeNode("html");
  root.lang = initialLang;
  root.dataset = { theme: "system", motion: "system" };
  const listeners = new Map();
  const events = [];

  const matchesSelector = (node, selector) => {
    if (selector === "[data-en]") return node.dataset.en !== undefined || node.getAttribute("data-en") !== null;
    if (selector === "[data-en-title]") return node.dataset.enTitle !== undefined || node.getAttribute("data-en-title") !== null;
    if (selector === "[data-en-label]") return node.dataset.enLabel !== undefined || node.getAttribute("data-en-label") !== null;
    if (selector === "[data-en-placeholder]") return node.dataset.enPlaceholder !== undefined || node.getAttribute("data-en-placeholder") !== null;
    return false;
  };

  const doc = {
    documentElement: root,
    title: "",
    hidden: false,
    activeElement: null,
    createElement: (tag) => makeNode(tag),
    createElementNS: (_ns, tag) => makeNode(tag),
    createTextNode: (text) => ({ nodeType: 3, nodeValue: String(text), textContent: String(text) }),
    querySelector: (selector) => (selector === 'a[id="nav-scoring"]' ? scoringLink : null),
    querySelectorAll: (selector) => nodes.filter((n) => matchesSelector(n, selector)),
    addEventListener() {},
  };

  const context = {
    window: null,
    document: doc,
    URLSearchParams,
    navigator: { language: navigatorLanguage, userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X)" },
    location: { protocol: "http:", hostname: "127.0.0.1", search, href: `http://127.0.0.1/chat/${search}` },
    localStorage: { getItem: () => null, setItem() {} },
    getSelection: () => "",
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    queueMicrotask,
    CustomEvent: class { constructor(type, opts) { this.type = type; this.detail = opts?.detail; } },
    Event: class { constructor(type) { this.type = type; } },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    dispatchEvent(event) {
      events.push(event);
      for (const fn of listeners.get(event.type) || []) fn(event);
    },
    fetch: async () => ({ ok: false, json: async () => ({}) }),
  };
  context.window = context;

  vm.runInNewContext(readFileSync(`${__dirname}/../appearance.js`, "utf8"), context, { filename: "appearance.js" });
  vm.runInNewContext(readFileSync(`${__dirname}/../common.js`, "utf8"), context, { filename: "common.js" });

  return { AN: context.AN, root, doc, events, context };
}

test("zh -> en -> zh round-trip preserves colliding Chinese labels (关闭 -> Off / Close / Dismiss)", () => {
  const offBtn = makeNode("button", { text: "关闭", dataset: { en: "Off" } });
  const closeBtn = makeNode("button", { text: "关闭", dataset: { en: "Close" } });
  const dismissBtn = makeNode("button", { text: "关闭", dataset: { en: "Dismiss" } });
  const { AN, events } = bootCommon({ nodes: [offBtn, closeBtn, dismissBtn] });

  assert.equal(AN.L("关闭", "Off"), "关闭");
  assert.equal(AN.L("关闭", "Close"), "关闭");
  assert.equal(AN.L("关闭", "Dismiss"), "关闭");

  AN.setLanguage("en");
  assert.equal(offBtn.childNodes[0].nodeValue, "Off");
  assert.equal(closeBtn.childNodes[0].nodeValue, "Close");
  assert.equal(dismissBtn.childNodes[0].nodeValue, "Dismiss");
  assert.equal(offBtn.dataset.zh, "关闭");
  assert.equal(closeBtn.dataset.zh, "关闭");
  assert.equal(dismissBtn.dataset.zh, "关闭");
  assert.equal(AN.L("关闭", "Off"), "Off");
  assert.equal(AN.L("关闭", "Close"), "Close");
  assert.equal(AN.L("关闭", "Dismiss"), "Dismiss");

  AN.setLanguage("zh-CN");
  assert.equal(offBtn.childNodes[0].nodeValue, "关闭");
  assert.equal(closeBtn.childNodes[0].nodeValue, "关闭");
  assert.equal(dismissBtn.childNodes[0].nodeValue, "关闭");

  AN.setLanguage("en");
  assert.equal(offBtn.childNodes[0].nodeValue, "Off");
  assert.equal(closeBtn.childNodes[0].nodeValue, "Close");
  assert.equal(dismissBtn.childNodes[0].nodeValue, "Dismiss");

  const langEvents = events.filter((e) => e.type === "agentnave:language");
  assert.deepEqual(langEvents.map((e) => e.detail.language), ["en", "zh-CN", "en"]);
});

test("same English label with different Chinese originals round-trips losslessly for DOM and dynamic MEMBER/GROUP tables", () => {
  const memberSpan = makeNode("span", { text: "进行中", dataset: { en: "Running" } });
  const groupSpan = makeNode("span", { text: "运行中", dataset: { en: "Running" } });
  const { AN } = bootCommon({ nodes: [memberSpan, groupSpan] });

  assert.equal(AN.MEMBER.running[0], "进行中");
  assert.equal(AN.GROUP.running[0], "运行中");
  assert.equal(AN.MEMBER.failed[0], "失败");
  assert.equal(AN.GROUP.failed[0], "有失败");

  AN.setLanguage("en");
  assert.equal(memberSpan.childNodes[0].nodeValue, "Running");
  assert.equal(groupSpan.childNodes[0].nodeValue, "Running");
  assert.equal(AN.MEMBER.running[0], "Running");
  assert.equal(AN.GROUP.running[0], "Running");
  assert.equal(AN.MEMBER.failed[0], "Failed");
  assert.equal(AN.GROUP.failed[0], "Failed");

  AN.setLanguage("zh-CN");
  assert.equal(memberSpan.childNodes[0].nodeValue, "进行中");
  assert.equal(groupSpan.childNodes[0].nodeValue, "运行中");
  assert.equal(AN.MEMBER.running[0], "进行中");
  assert.equal(AN.GROUP.running[0], "运行中");
  assert.equal(AN.MEMBER.failed[0], "失败");
  assert.equal(AN.GROUP.failed[0], "有失败");

  // Starting directly in English still captures Chinese originals from HTML before overwriting.
  const startEn = makeNode("span", { text: "运行中", dataset: { en: "Running" } });
  const bootedEn = bootCommon({ initialLang: "en", nodes: [startEn] });
  assert.equal(startEn.childNodes[0].nodeValue, "Running");
  assert.equal(startEn.dataset.zh, "运行中");
  bootedEn.AN.setLanguage("zh-CN");
  assert.equal(startEn.childNodes[0].nodeValue, "运行中");
});

test("data-en-placeholder, data-en-label, and data-en-title save dataset.zh* and round-trip losslessly", () => {
  const input = makeNode("input", {
    attrs: { placeholder: "搜索", "aria-label": "搜索", title: "搜索项目" },
    dataset: { enPlaceholder: "Search", enLabel: "Search", enTitle: "Search projects" },
  });
  const { AN } = bootCommon({ nodes: [input] });

  assert.equal(input.getAttribute("placeholder"), "搜索");
  assert.equal(input.getAttribute("aria-label"), "搜索");
  assert.equal(input.getAttribute("title"), "搜索项目");

  AN.setLanguage("en");
  assert.equal(input.getAttribute("placeholder"), "Search");
  assert.equal(input.getAttribute("aria-label"), "Search");
  assert.equal(input.getAttribute("title"), "Search projects");
  assert.equal(input.dataset.zhPlaceholder, "搜索");
  assert.equal(input.dataset.zhLabel, "搜索");
  assert.equal(input.dataset.zhTitle, "搜索项目");

  AN.setLanguage("zh-CN");
  assert.equal(input.getAttribute("placeholder"), "搜索");
  assert.equal(input.getAttribute("aria-label"), "搜索");
  assert.equal(input.getAttribute("title"), "搜索项目");

  // chat.html search input carries both data-en-placeholder and data-en-label.
  const chatHtml = readFileSync(`${__dirname}/../chat.html`, "utf8");
  assert.match(chatHtml, /id="side-search-input"[^>]*data-en-placeholder="Search"/);
  assert.match(chatHtml, /id="side-search-input"[^>]*data-en-label="Search"/);
});

test("AN.plural handles 0, 1, 2, large numbers, and direct forms without {count}", () => {
  const { AN } = bootCommon({ initialLang: "en", navigatorLanguage: "en-US" });
  assert.equal(AN.plural(0, "{count} 个模型", "{count} model", "{count} models"), "0 models");
  assert.equal(AN.plural(1, "{count} 个模型", "{count} model", "{count} models"), "1 model");
  assert.equal(AN.plural(2, "{count} 个模型", "{count} model", "{count} models"), "2 models");
  assert.equal(AN.plural(1234, "{count} 条消息", "{count} message", "{count} messages"), "1,234 messages");
  assert.equal(AN.plural(1000000, "{count} 次调用", "{count} call", "{count} calls"), "1,000,000 calls");
  assert.equal(AN.plural(1, "个模型", "model", "models"), "model");
  assert.equal(AN.plural(2, "个模型", "model", "models"), "models");

  AN.setLanguage("zh-CN");
  assert.equal(AN.plural(0, "{count} 个模型", "{count} model", "{count} models"), "0 个模型");
  assert.equal(AN.plural(1, "{count} 个模型", "{count} model", "{count} models"), "1 个模型");
  assert.equal(AN.plural(2, "{count} 个模型", "{count} model", "{count} models"), "2 个模型");
  assert.equal(AN.plural(1234, "{count} 条消息", "{count} message", "{count} messages"), "1,234 条消息");
  assert.equal(AN.plural(1000000, "{count} 次调用", "{count} call", "{count} calls"), "1,000,000 次调用");
});

test("AN.LNodes builds safe DOM node arrays without HTML parsing and replaces L(\"zh\",\"en\") checks", () => {
  const { AN } = bootCommon({ initialLang: "zh-CN" });
  const link = AN.h("a.inline-link", { href: "#apps" }, AN.L("应用页", "Apps section"));
  const zhNodes = AN.LNodes(["请在", link, null, false, "安装本机服务。"], ["Install in the ", link, "."]);
  assert.equal(zhNodes.length, 3);
  assert.equal(zhNodes[0].nodeType, 3);
  assert.equal(zhNodes[0].nodeValue, "请在");
  assert.equal(zhNodes[1], link);
  assert.equal(zhNodes[2].nodeType, 3);
  assert.equal(zhNodes[2].nodeValue, "安装本机服务。");

  AN.setLanguage("en");
  const enNodes = AN.LNodes(["请在", link, "安装本机服务。"], ["Install the local service in the ", link, "."]);
  assert.equal(enNodes.length, 3);
  assert.equal(enNodes[0].nodeValue, "Install the local service in the ");
  assert.equal(enNodes[1], link);
  assert.equal(enNodes[2].nodeValue, ".");

  // Literal strings containing HTML-like tags remain plain text nodes.
  const safe = AN.LNodes(["<b>raw</b>"], ["<img onerror=1>"]);
  assert.equal(safe.length, 1);
  assert.equal(safe[0].nodeType, 3);
  assert.equal(safe[0].nodeValue, "<img onerror=1>");

  // update-settings.js no longer branches on L("zh", "en") === "en".
  const updateSettingsSrc = readFileSync(`${__dirname}/../update-settings.js`, "utf8");
  assert.doesNotMatch(updateSettingsSrc, /L\(["']zh["'],\s*["']en["']\)/);
  assert.match(updateSettingsSrc, /AN\.LNodes/);
});

test("unified locale formatting resolves en + zh-CN -> en-US, en + en-GB -> en-GB, zh + en-US -> zh-CN", () => {
  const sample = new Date(Date.UTC(2026, 2, 15, 14, 30, 0)); // 2026-03-15 14:30 UTC
  const opts = { year: "numeric", month: "numeric", day: "numeric", timeZone: "UTC" };

  // en + zh-CN -> en-US
  const enWithZhNav = bootCommon({ initialLang: "en", navigatorLanguage: "zh-CN" });
  assert.equal(enWithZhNav.AN.locale(), "en-US");
  assert.equal(
    enWithZhNav.AN.formatDate(sample, opts),
    new Intl.DateTimeFormat("en-US", opts).format(sample),
  );

  // en + en-GB -> en-GB
  const enWithGbNav = bootCommon({ initialLang: "en", navigatorLanguage: "en-GB" });
  assert.equal(enWithGbNav.AN.locale(), "en-GB");
  assert.equal(
    enWithGbNav.AN.formatDate(sample, opts),
    new Intl.DateTimeFormat("en-GB", opts).format(sample),
  );
  assert.notEqual(
    enWithGbNav.AN.formatDate(sample, opts),
    enWithZhNav.AN.formatDate(sample, opts),
    "en-GB date format differs from en-US",
  );

  // zh + en-US -> zh-CN
  const zhWithUsNav = bootCommon({ initialLang: "zh-CN", navigatorLanguage: "en-US" });
  assert.equal(zhWithUsNav.AN.locale(), "zh-CN");
  assert.equal(
    zhWithUsNav.AN.formatDate(sample, opts),
    new Intl.DateTimeFormat("zh-CN", opts).format(sample),
  );

  // provider-health.js uses AN.formatDate / AN.formatTime instead of implicit system locale.
  vm.runInNewContext(readFileSync(`${__dirname}/../provider-health.js`, "utf8"), enWithGbNav.context, { filename: "provider-health.js" });
  const tomorrow = new Date(Date.now() + 2 * 86400000);
  const expectedGbDate = new Intl.DateTimeFormat("en-GB", { year: "numeric", month: "numeric", day: "numeric" }).format(tomorrow);
  const rec = enWithGbNav.AN.providerHealth.recovery({ code: "quota", until: tomorrow.toISOString() }, enWithGbNav.AN.L);
  assert.ok(rec.includes(expectedGbDate), `expected recovery "${rec}" to include en-GB date "${expectedGbDate}"`);
});

test("mounted themeSwitch updates aria-label and button titles live on agentnave:language", () => {
  const { AN } = bootCommon({ initialLang: "zh-CN" });
  const group = AN.themeSwitch();
  assert.equal(group.getAttribute("aria-label"), "外观");
  assert.equal(group.children[0].getAttribute("title"), "跟随系统");
  assert.equal(group.children[1].getAttribute("title"), "浅色");
  assert.equal(group.children[2].getAttribute("title"), "深色");

  AN.setLanguage("en");
  assert.equal(group.getAttribute("aria-label"), "Appearance");
  assert.equal(group.children[0].getAttribute("title"), "System");
  assert.equal(group.children[1].getAttribute("title"), "Light");
  assert.equal(group.children[2].getAttribute("title"), "Dark");

  AN.setLanguage("zh-CN");
  assert.equal(group.getAttribute("aria-label"), "外观");
  assert.equal(group.children[0].getAttribute("title"), "跟随系统");
  assert.equal(group.children[1].getAttribute("title"), "浅色");
  assert.equal(group.children[2].getAttribute("title"), "深色");
});

test("chat.js language switch prioritizes state.blank over stale state.chat", () => {
  const src = readFileSync(`${__dirname}/../chat.js`, "utf8").replace(/\r\n/g, "\n");
  const showStart = src.indexOf("function showBlank(kind) {");
  const showEnd = src.indexOf("\n// ---------------------------------------------------------------- refresh", showStart);
  const langStart = src.indexOf('addEventListener("agentnave:language", () => {');
  const langEnd = src.indexOf("\n});", langStart) + 4;
  assert.ok(showStart > 0 && showEnd > showStart && langStart > 0 && langEnd > langStart);

  let lang = "zh-CN";
  let renderedAll = 0;
  let renderedList = 0;
  let renderedSide = 0;
  const blankNote = makeNode("div");
  const listeners = new Map();
  const state = { blank: null, chat: { group: "old" }, groupsLoaded: true, listKey: "k", chatKey: "c", headKey: "h", loaded: null, drawer: { kind: "all" } };
  const el = { blank: makeNode("div"), office: makeNode("div"), hive: makeNode("div"), head: makeNode("div"), drawer: makeNode("div"), convToggle: makeNode("button"), ticker: makeNode("div"), jump: makeNode("button"), drUsage: makeNode("div") };
  const ctx = {
    state, el,
    AN: { providerHealth: { refresh() {} } },
    L: (zh, en) => (lang.startsWith("en") ? en : zh),
    h: (tag, attrs, ...kids) => {
      const node = makeNode(tag, { attrs });
      node.append(...kids);
      return node;
    },
    $: (id) => (id === "blank-note" ? blankNote : null),
    href: (p) => p,
    document: { getElementById: () => null },
    renderSideToggle: () => { renderedSide++; },
    renderList: () => { renderedList++; },
    renderAll: () => { renderedAll++; },
    refresh: () => {},
    addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); },
  };
  vm.runInNewContext(`${src.slice(showStart, showEnd)}\n${src.slice(langStart, langEnd)}`, ctx);

  ctx.showBlank("missing");
  assert.equal(blankNote.children[0].children[0], "找不到这个工作区");

  lang = "en";
  for (const fn of listeners.get("agentnave:language") || []) fn();
  assert.equal(renderedAll, 0, "stale state.chat must not override visible blank state");
  assert.equal(renderedSide, 1);
  assert.equal(renderedList, 1);
  assert.equal(blankNote.children[0].children[0], "Workspace not found");
  assert.equal(blankNote.children[2].children[0], "Back to projects");

  lang = "zh-CN";
  for (const fn of listeners.get("agentnave:language") || []) fn();
  assert.equal(renderedAll, 0);
  assert.equal(blankNote.children[0].children[0], "找不到这个工作区");

  ctx.showBlank(null);
  lang = "en";
  for (const fn of listeners.get("agentnave:language") || []) fn();
  assert.equal(renderedAll, 1, "when not blank, state.chat renders on language switch");
});

test("the office ticker is written again when the language or the model names change", () => {
  const src = readFileSync(`${__dirname}/../chat.js`, "utf8").replace(/\r\n/g, "\n");
  const cut = (from, to) => {
    const start = src.indexOf(from), end = src.indexOf(to, start);
    assert.ok(start > 0 && end > start, from);
    return src.slice(start, end + to.length);
  };
  const listeners = new Map();
  const fire = (name) => { for (const fn of listeners.get(name) || []) fn(); };
  let lang = "zh-CN", model = "Opus";
  const el = { ticker: makeNode("footer"), tick: makeNode("span") };
  const chat = { messages: [{ id: "m1", kind: "prompt", time: "2026-12-07T01:00:00Z" }] };
  const state = { tickId: null, chat, ctx: {}, blank: null, groupsLoaded: false };
  const ctx = {
    state, el,
    AN: { at: (time) => Date.parse(time), providerHealth: { refresh() {} } },
    document: { getElementById: () => null },
    h: (tag, attrs, ...kids) => makeNode(tag, { attrs, text: kids.join("") }),
    setAttr: (node, key, value) => node.setAttribute(key, value),
    clock: () => "09:00", fullTime: () => "full",
    eventText: () => ({ text: lang === "en" ? `Supervisor assigned a task to ${model}` : `主管给 ${model} 布置了任务` }),
    renderSideToggle() {}, renderList() {}, showBlank() {},
    addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); },
  };
  ctx.renderAll = (c) => ctx.renderTicker(c, state.ctx);
  ctx.refresh = () => ctx.renderAll(chat);
  vm.runInNewContext([
    cut("function renderTicker(", "\n}\n"),
    cut('addEventListener("agentnave:model-names", () => {', "\n});\n"),
    cut('addEventListener("agentnave:language", () => {', "\n});\n"),
  ].join("\n"), ctx);

  ctx.renderAll(chat);
  assert.equal(el.tick.children[1], "主管给 Opus 布置了任务");
  lang = "en";
  fire("agentnave:language");
  assert.equal(el.tick.children[1], "Supervisor assigned a task to Opus");
  assert.equal(el.tick.getAttribute("title"), "full Supervisor assigned a task to Opus");
  model = "Claude Opus 5.6";
  fire("agentnave:model-names");
  assert.equal(el.tick.children[1], "Supervisor assigned a task to Claude Opus 5.6");
  lang = "zh-CN";
  fire("agentnave:language");
  assert.equal(el.tick.children[1], "主管给 Claude Opus 5.6 布置了任务");
});

test("the isolated directories drawer is drawn again in the new language", () => {
  const page = createPage({});
  const inner = page.add("div"), drIco = page.add("span");
  const other = () => page.add("span");
  Object.assign(page.context, page.context.AN, {
    state: { nodes: new Map(), expanded: new Set() },
    el: { inner, drIco, drTitle: other(), drSub: other(), drAll: other(), drBack: other(), jump: other(), drawer: other() },
    shownName: () => "ws",
  });
  page.load("chat-topics.js");
  // The cards themselves are covered in chat-office.test.cjs; here only whether they are drawn again.
  page.context.isolatedCard = () => page.context.h("div.iso-clean", {}, page.context.AN.L("清理", "Clean up"));
  const chat = { group: "ws", isolated: [{ id: "wt-1" }] }, ctx = { desks: new Map() };
  const draw = () => page.context.renderIsolatedDrawer(chat, ctx);
  draw();
  assert.equal(inner.textContent, "清理");
  assert.equal(drIco.textContent, "隔");
  const kept = inner.firstChild;
  draw();
  assert.equal(inner.firstChild, kept, "the same language keeps the cards");
  page.document.documentElement.lang = "en";
  draw();
  assert.equal(inner.textContent, "Clean up");
  assert.equal(drIco.textContent, "I");
});

test("updateBoss names the office and unknownModelNote stay dynamic across language switches", () => {
  const stateSrc = readFileSync(`${__dirname}/../chat-state.js`, "utf8").replace(/\r\n/g, "\n");
  const noteLine = stateSrc.match(/const unknownModelNote = .*;/);
  assert.ok(noteLine, "chat-state.js exports dynamic unknownModelNote()");
  let lang = "zh-CN";
  const noteCtx = { L: (zh, en) => (lang.startsWith("en") ? en : zh) };
  vm.runInNewContext(`${noteLine[0]}\nglobalThis.unknownModelNote = unknownModelNote;`, noteCtx);
  assert.match(noteCtx.unknownModelNote(), /没有指定模型/);
  lang = "en";
  assert.match(noteCtx.unknownModelNote(), /No model was specified/);
  lang = "zh-CN";
  assert.match(noteCtx.unknownModelNote(), /没有指定模型/);

  const officeSrc = readFileSync(`${__dirname}/../chat-office.js`, "utf8").replace(/\r\n/g, "\n");
  const createStart = officeSrc.indexOf("function createBoss() {");
  const createEnd = officeSrc.indexOf("\nfunction drawerVisible()", createStart);
  const updateStart = officeSrc.indexOf("function bossModel(c) {");
  const updateEnd = officeSrc.indexOf("\n// Once the new boss has spoken", updateStart);
  assert.ok(createStart > 0 && createEnd > createStart && updateStart > 0 && updateEnd > updateStart);

  {
    lang = "zh-CN";
    const boss = makeNode("div");
    const officeCtx = {
      el: { boss },
      L: (zh, en) => (lang.startsWith("en") ? en : zh),
      h: (tag, attrs, ...kids) => {
        const node = makeNode(tag, { attrs });
        node.append(...kids);
        node.textContent = kids.filter(k => typeof k === "string").join("");
        return node;
      },
      img: () => makeNode("img"),
      drawnDesk: () => makeNode("svg"),
      svg: () => makeNode("svg"),
      Laptop: { create: () => makeNode("div") },
      arcFrame: () => ({ node: makeNode("div") }),
      OfficeLook: { strip() {}, wear() {} },
      ART: { character: () => "c", head: () => makeNode("span") },
      openScope() {},
      seatHolder: () => ({ host: "claude", model: "", former: null, current: true }),
      hostTile: () => makeNode("span"),
      dress() {},
      paintDisc() {},
      dressBossSet() {},
      dressLid() {},
      hangPortrait() {},
      recentlyActive: () => false,
      deskParts: () => ({ name: "", effort: "" }),
      handoffNotes: () => [],
      activeSelection: () => null,
      setAttr(node, k, v) { if (v == null) node.removeAttribute(k); else node.setAttribute(k, v); },
      setText(node, text) { node.textContent = String(text ?? ""); },
    };
    vm.runInNewContext(`${officeSrc.slice(createStart, createEnd)}\n${officeSrc.slice(updateStart, updateEnd)}`, officeCtx);
    const rec = officeCtx.createBoss();
    const chat = { host: "claude", label: "Claude Code" };
    const said = () => boss.getAttribute("aria-label");
    officeCtx.updateBoss(rec, chat, { running: 0, review: 0, asking: 0 });
    assert.equal(said(), "主管办公室，空闲，查看全部消息");
    lang = "en";
    officeCtx.updateBoss(rec, chat, { running: 0, review: 0, asking: 0 });
    assert.equal(said(), "Supervisor’s office, Idle, view all messages");
    lang = "zh-CN";
    officeCtx.updateBoss(rec, chat, { running: 0, review: 0, asking: 0 });
    assert.equal(said(), "主管办公室，空闲，查看全部消息");
  }
});

test("?lang=pseudo wraps and expands English copy by ~35%-40% across L, LNodes, plural, data-en*, and i18nCodes", () => {
  const CJK = /[\u3400-\u4dbf\u4e00-\u9fff]/;
  const label = makeNode("span", { text: "设置", dataset: { en: "Settings and updates" } });
  const input = makeNode("input", {
    attrs: { placeholder: "搜索", "aria-label": "搜索项目", title: "点击搜索" },
    dataset: { enPlaceholder: "Search projects", enLabel: "Search workspace items", enTitle: "Click to search items" },
  });
  const scoring = makeNode("a", { text: "选位", dataset: { en: "Picks", pending: "" } });
  const { AN, root, context } = bootCommon({ initialLang: "zh-CN", search: "?lang=pseudo", nodes: [label, input], scoringLink: scoring });
  vm.runInNewContext(readFileSync(`${__dirname}/../i18n-codes.js`, "utf8"), context, { filename: "i18n-codes.js" });

  assert.equal(root.lang, "en");
  assert.match(label.childNodes[0].nodeValue, /^\[.*\]$/);
  assert.doesNotMatch(label.childNodes[0].nodeValue, CJK);
  for (const attr of ["placeholder", "aria-label", "title"]) {
    const val = input.getAttribute(attr);
    assert.match(val, /^\[.*\]$/, `${attr} must be pseudolocalized: ${val}`);
    assert.doesNotMatch(val, CJK);
  }

  // Calling setLanguage again keeps pseudo mode active and does not double-wrap.
  AN.setLanguage("zh-CN");
  assert.equal(root.lang, "en");
  assert.match(label.childNodes[0].nodeValue, /^\[[^[\]]+\]$/);

  AN.setExtensions({ score: true });
  assert.match(scoring.textContent, /^\[.*\]$/);
  assert.doesNotMatch(scoring.textContent, CJK);

  // Representative sentence expansion check (~35%-40% inner length expansion).
  const sentence = "Check for updates and install the local service automatically.";
  const pseudoSentence = AN.pseudolocalize(sentence);
  assert.match(pseudoSentence, /^\[.*\]$/);
  const inner = pseudoSentence.slice(1, -1);
  const ratio = (inner.length - sentence.length) / sentence.length;
  assert.ok(ratio >= 0.34 && ratio <= 0.41, `expected 35%-40% expansion, got ${(ratio * 100).toFixed(1)}% for ${pseudoSentence}`);

  // L(), LNodes(), plural(), and i18nCodes all pass through pseudolocalization.
  const viaL = AN.L("保存更改", "Save changes to disk");
  assert.match(viaL, /^\[.*\]$/);
  assert.doesNotMatch(viaL, CJK);

  const link = AN.h("a", { href: "#apps" }, AN.L("应用页", "Apps section"));
  const nodes = AN.LNodes(["请在", link, "安装"], ["Install in the ", link, "."]);
  assert.match(nodes[0].nodeValue, /^\[.*\] $/);
  assert.equal(nodes[1], link);
  assert.equal(nodes[2].nodeValue, ".");

  const p = AN.plural(12, "{count} 个模型", "{count} model", "{count} models");
  assert.match(p, /^\[12 .*\]$/);

  const codeMsg = AN.i18nCodes.render("http.method_not_allowed");
  assert.match(codeMsg, /^\[.*\]$/);
  assert.doesNotMatch(codeMsg, CJK);
  const blocker = AN.i18nCodes.updateBlocker({ kind: "terminal_running", count: 3 });
  assert.match(blocker.summary, /^\[.*3.*\]$/);
  assert.match(blocker.action, /^\[.*\]$/);
  assert.doesNotMatch(blocker.summary, CJK);
  assert.doesNotMatch(blocker.action, CJK);
});

test("?lang=pseudo preserves placeholders, numbers, code, paths, URLs, versions, and empty strings", () => {
  const { AN } = bootCommon({ initialLang: "en", search: "?lang=pseudo" });

  // Placeholders and numbers inside sentences stay verbatim.
  const withPlaceholders = AN.pseudolocalize("Loaded {count} items for %s (%1$s) with ${user} at 3.14 on v1.22.1");
  assert.match(withPlaceholders, /^\[.*\]$/);
  for (const token of ["{count}", "%s", "%1$s", "${user}", "3.14", "v1.22.1"]) {
    assert.ok(withPlaceholders.includes(token), `expected "${withPlaceholders}" to preserve "${token}"`);
  }

  // Inline code/path/URL stay intact; "Yes/No" is still pseudolocalized.
  const inline = AN.pseudolocalize("Run `claude --continue` in /Users/tim/app or see https://example.com/docs");
  assert.ok(inline.includes("`claude --continue`"));
  assert.ok(inline.includes("/Users/tim/app"));
  assert.ok(inline.includes("https://example.com/docs"));
  const slashWord = AN.pseudolocalize("Yes/No");
  assert.match(slashWord, /^\[.*\]$/);

  // Pure code, paths, versions, numbers, and empty/whitespace strings remain untouched.
  for (const unchanged of [
    "",
    "   ",
    "12345",
    "100%",
    "v1.22.1",
    "1.22.1+t53ceff04",
    "/Users/tim/Library/Application Support",
    "apps/tray/ui/common.js",
    "C:\\Users\\tim\\app",
    "https://example.com/releases",
    "AGENTNAVE_DATA_DIR",
    "members.json",
    "`claude --continue`",
    "--dry-run",
    "{count}",
    "%s",
  ]) {
    assert.equal(AN.pseudolocalize(unchanged), unchanged, `expected "${unchanged}" to stay unchanged`);
  }

  // Normal zh-CN / en modes are completely unaffected, and common.js avoids regex lookbehind (macOS 11+ WebKit).
  const commonSrc = readFileSync(`${__dirname}/../common.js`, "utf8");
  assert.doesNotMatch(commonSrc, /\(\?<[=!]/, "common.js must not use regex lookbehind for Safari < 16.4 compatibility");
  const zh = bootCommon({ initialLang: "zh-CN", search: "" });
  assert.equal(zh.AN.L("保存", "Save"), "保存");
  const en = bootCommon({ initialLang: "en", search: "?embedded=1" });
  assert.equal(en.AN.L("保存", "Save"), "Save");
  assert.equal(en.AN.L("关闭", "Close"), "Close");
  assert.equal(en.AN.plural(2, "{count} 个模型", "{count} model", "{count} models"), "2 models");
});

test("update-settings.js never leaks Chinese guardInfo.message in English mode", async () => {
  const CJK = /[\u3400-\u4dbf\u4e00-\u9fff]/;
  const nodes = new Map();
  const el = () => ({ textContent: "", hidden: false, disabled: false, className: "", addEventListener() {}, setAttribute() {}, removeAttribute() {} });
  let status;
  const S = {
    $: (id) => { if (!nodes.has(id)) nodes.set(id, el()); return nodes.get(id); },
    L: (_zh, en) => en,
    apiGetStatus: async () => status,
    apiCheckUpdate: async () => status,
    bindAdvanced() {},
    showNotice() {},
  };
  vm.runInNewContext(readFileSync(`${__dirname}/../update-settings.js`, "utf8"), {
    AN: { settings: S },
    window: { addEventListener() {}, dispatchEvent() {} },
    document: { documentElement: { lang: "en" }, addEventListener() {} },
    CustomEvent: class {},
  });

  // Case 1: structured target_version + app_version take precedence over Chinese message.
  status = {
    version: "1.19.0",
    update: { state: "none" },
    service: null,
    guard: { state: "service_upgraded", target_version: "1.20.0", app_version: "1.19.0", message: "本机服务已升级至 v1.20.0，请重试更新" },
  };
  await S.loadStatus();
  const msg1 = nodes.get("update-error-text").textContent;
  assert.doesNotMatch(msg1, CJK);
  assert.match(msg1, /v1\.20\.0/);
  assert.match(msg1, /v1\.19\.0/);

  // Case 2: missing version fields with Chinese message falls back to English copy.
  status = {
    version: "1.19.0",
    update: { state: "none" },
    service: null,
    guard: { state: "service_upgraded", message: "本机服务已升级，请重试更新" },
  };
  await S.loadStatus();
  const msg2 = nodes.get("update-error-text").textContent;
  assert.doesNotMatch(msg2, CJK);
  assert.match(msg2, /Local service is upgraded/);

  // Case 3: missing version fields with English message preserves it.
  status = {
    version: "1.19.0",
    update: { state: "none" },
    service: null,
    guard: { state: "service_upgraded", message: "Service upgraded; finish updating the app." },
  };
  await S.loadStatus();
  assert.equal(nodes.get("update-error-text").textContent, "Service upgraded; finish updating the app.");

  // Case 4: structured version fields with detailed English message preserve the backend English message.
  const detailedEn = "Local service is upgraded to v1.20.0, but the update guard could not be saved; fix data directory permissions and retry.";
  status = {
    version: "1.19.0",
    update: { state: "none" },
    service: null,
    guard: { state: "service_upgraded", target_version: "1.20.0", app_version: "1.19.0", message: detailedEn },
  };
  await S.loadStatus();
  assert.equal(nodes.get("update-error-text").textContent, detailedEn);
});

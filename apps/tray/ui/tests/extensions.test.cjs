const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

test("each settings tab has a navigation mask", () => {
  const html = fs.readFileSync(path.join(__dirname, "../settings.html"), "utf8");
  const css = fs.readFileSync(path.join(__dirname, "../settings.css"), "utf8");
  const tabs = [...html.matchAll(/id="(nav-[\w-]+)" href="#[\w-]+"/g)];
  assert.ok(tabs.some(([, id]) => id === "nav-extensions"));
  for (const [, id] of tabs) assert.ok(css.includes("#" + id + " { --nav-icon:"), id);
});

const KEYS = ["score", "specialists", "memory_dream", "voice"];
const all = on => Object.fromEntries(KEYS.map(key => [key, on]));

// settings-state.js over plain nodes, with the shared extension state common.js keeps.
function settingsPage(saved) {
  const nodes = {}, listeners = {}, writes = [], office = [], loads = [], replaced = [];
  const get = id => nodes[id] ||= { classList: { toggle() {} }, setAttribute() {}, removeAttribute() {} };
  let values = null;
  const window = {
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); }, scrollTo() {},
    AgentNaveSettingsFrame: { extensions: value => office.push({ ...value }) },
    AgentNaveBotsSettings: { load: () => loads.push("bots") },
    AgentNaveMemorySettings: { load: () => loads.push("memory") },
    AgentNaveMemoryDream: { load: () => loads.push("dream"), sync() {} },
    AgentNaveVoiceSettings: { load: () => loads.push("voice") },
  };
  const AN = {
    providerHealth: { names: {} },
    art: { url: name => "/art/" + name + "?v=test" },
    fetchJson: async () => ({ settings: { extensions: { ...saved } } }),
    post: async (url, payload) => { writes.push([url, JSON.parse(JSON.stringify(payload))]); return {}; },
    extensions: () => values,
    setExtensions: next => { values = { ...values, ...next }; for (const fn of listeners["agentnave:extensions"] || []) fn({ detail: values }); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../settings-state.js"), "utf8"),
    { AN, window, document: { getElementById: get, addEventListener() {} }, history: { replaceState: (_s, _t, hash) => replaced.push(hash) } });
  return { AN, get, writes, office, loads, replaced };
}

test("the page has one card per extension, in order, with its art, quick link, both languages and three bubbles", () => {
  const html = fs.readFileSync(path.join(__dirname, "../settings.html"), "utf8");
  const pane = html.slice(html.indexOf('id="pane-extensions"'), html.indexOf('id="pane-memory"'));
  const cards = pane.split('<div class="s-card extension-card">').slice(1);
  assert.deepEqual(cards.map(card => /<input id="extension-(\w+)"/.exec(card)[1]), KEYS);
  const expectedLinks = {
    score: { href: "/score/#score", en: "Open Scoring →", zh: "前往打分 →" },
    specialists: { href: "#bots", en: "Configure →", zh: "配置 →" },
    memory_dream: { href: "#memory", en: "Configure →", zh: "配置 →" },
    voice: { href: "#voice", en: "Configure →", zh: "配置 →" },
  };
  cards.forEach((card, i) => {
    const key = KEYS[i];
    const link = expectedLinks[key];
    assert.match(card, new RegExp(`id="extension-${key}-link" class="extension-link" href="${link.href}" hidden data-en="${link.en}">${link.zh}</a>`));
    assert.match(card, new RegExp(`data-comic="${key}"`));
    assert.match(card, new RegExp(`aria-describedby="extension-${key}-desc"`));
    assert.equal([...card.matchAll(/class="comic-bubble b\d"><span data-en="[^"]+&#10;[^"]+">[^<]+\n[^<]+</g)].length, 3);
    const art = fs.readFileSync(path.join(__dirname, `../art/extensions/${key}.webp`));
    assert.ok(art.subarray(0, 64).includes("ALPH"), key);
  });
  // Sidebar has 5 groups, with Extensions owning Manage extensions and nested hidden children.
  const subnav = html.slice(html.indexOf('<nav class="nav subnav"'), html.indexOf("</nav>", html.indexOf('<nav class="nav subnav"')));
  assert.deepEqual(
    [...subnav.matchAll(/id="(nav-set-[\w-]+)"/g)].map(([, id]) => id),
    ["nav-set-team", "nav-set-work", "nav-set-extensions", "nav-set-personal", "nav-set-system"],
  );
  const extGroup = subnav.slice(subnav.indexOf('id="nav-set-extensions"'), subnav.indexOf('id="nav-set-personal"'));
  assert.match(extGroup, /id="nav-extensions" href="#extensions" data-en="Manage extensions">管理扩展<\/a>/);
  const tree = extGroup.slice(extGroup.indexOf('<div class="subnav-tree">'));
  // Nothing flashes by for someone who has these off.
  for (const tab of ["bots", "memory", "voice"]) assert.match(tree, new RegExp(`id="nav-${tab}" href="#${tab}" hidden`));
  assert.match(tree, /id="nav-voice" href="#voice" hidden data-en="Voice playback">语音播报<\/a>/);
});

test("every comic starts folded, holds all three panels, and switches language open or closed", () => {
  const html = fs.readFileSync(path.join(__dirname, "../settings.html"), "utf8");
  const pane = html.slice(html.indexOf('id="pane-extensions"'), html.indexOf('id="pane-memory"'));
  const folds = [...pane.matchAll(/<details([^>]*)>([\s\S]*?)<\/details>/g)];
  assert.equal(folds.length, KEYS.length);
  folds.forEach(([, attributes, body], i) => {
    // No `open`: a card shows its title, what it does and its switch, and the comic on request.
    assert.equal(attributes, ' class="comic-fold"');
    assert.match(body, /^\s*<summary class="comic-toggle" aria-label="[^"]+：图解原理" data-en-label="[^"]+: how it works"><span data-en="How it works">图解原理<\/span><\/summary>\s*<div class="comic-viewport"/);
    assert.ok(body.includes(`id="extension-${KEYS[i]}-art"`));
    assert.deepEqual([...body.matchAll(/comic-bubble (b\d)/g)].map(m => m[1]), ["b1", "b2", "b3"]);
    assert.doesNotMatch(body, /switch-input/, "the switch stays outside the fold");
  });
  assert.doesNotMatch(pane.replace(/<details[\s\S]*?<\/details>/g, ""), /comic-/);

  // The page's own language switch over these nodes, there and back.
  const decode = text => text.replaceAll("&#10;", "\n").replaceAll("&amp;", "&");
  const spans = folds.flatMap(([, , body]) => [...body.matchAll(/<span data-en="([^"]+)">([^<]+)<\/span>/g)])
    .map(([, en, zh]) => ({ zh, dataset: { en: decode(en) }, childNodes: [{ nodeType: 3, nodeValue: zh }], children: [] }));
  assert.equal(spans.length, KEYS.length * 4);
  const root = { lang: "zh-CN", dataset: {}, classList: { toggle() {} } };
  const window = { ANAppearance: { applyTheme() {}, reducedMotion: { matches: true } }, addEventListener() {}, dispatchEvent() {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../common.js"), "utf8"), {
    window, navigator: {}, getSelection: () => "", setInterval() {}, setTimeout() {}, CustomEvent: class {},
    localStorage: { getItem: () => null, setItem() {} }, fetch: async () => ({ ok: false, json: async () => ({}) }),
    document: { documentElement: root, querySelector: () => null, querySelectorAll: selector => (selector === "[data-en]" ? spans : []), addEventListener() {} },
  });
  const shown = () => spans.map(node => node.childNodes[0].nodeValue);
  window.AN.setLanguage("en");
  assert.deepEqual(shown(), spans.map(node => node.dataset.en));
  window.AN.setLanguage("zh-CN");
  assert.deepEqual(shown(), spans.map(node => node.zh));
});

test("a switch turned before the page has read the settings keeps the others as saved", async () => {
  const answers = [];
  const link = { hidden: false, dataset: { pending: "", en: "Picks" }, textContent: "选位", children: [] };
  const window = { ANAppearance: { applyTheme() {}, reducedMotion: { matches: true } }, addEventListener() {}, dispatchEvent() {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../common.js"), "utf8"), {
    window, navigator: {}, getSelection: () => "", setInterval() {}, setTimeout() {}, CustomEvent: class {},
    localStorage: { getItem: () => null, setItem() {} }, fetch: path => new Promise(resolve => { if (path === "/app/settings") answers.push(resolve); }),
    document: { documentElement: { lang: "zh-CN", dataset: {}, classList: { toggle() {} } }, querySelector: selector => (selector === 'a[id="nav-scoring"]' ? link : null), querySelectorAll: selector => selector === "[data-en]" ? [link] : [], addEventListener() {} },
  });
  window.AN.setExtensions({ voice: false });
  assert.equal(answers.length, 1);
  answers[0]({ ok: true, json: async () => ({ settings: { extensions: all(true) } }) });
  await new Promise(setImmediate);
  assert.equal(link.hidden, false);
  assert.equal(link.textContent, "打分");
  assert.equal(link.dataset.en, "Scoring");
  window.AN.setLanguage("en");
  assert.equal(link.textContent, "Scoring");
  window.AN.setExtensions({ score: false });
  assert.equal(link.dataset.pending, undefined);
  assert.equal(link.hidden, false);
  assert.equal(link.textContent, "Picks");
  window.AN.setLanguage("zh-CN");
  assert.equal(link.textContent, "选位");
  window.AN.setExtensions({ score: true });
  assert.deepEqual({ ...window.AN.extensions() }, { ...all(true), voice: false });
});

test("a failed settings read leaves core picks reachable on every top bar", async () => {
  for (const file of ["chat", "usage", "settings", "score"]) {
    const html = fs.readFileSync(path.join(__dirname, "../" + file + ".html"), "utf8");
    const nav = html.match(/<a [^>]*id="nav-scoring".*?<\/a>/)[0];
    assert.match(nav, /href="\/score\/".*data-en="Picks">选位/);
    assert.doesNotMatch(nav, /hidden/);
  }
  const { createPage, settle } = require("./helpers/dom.cjs");
  const page = createPage({}, { CustomEvent, window: Object.assign(new EventTarget(), { ANAppearance: { applyTheme() {}, reducedMotion: {} } }) });
  const link = page.add("a", { id: "nav-scoring", "data-pending": "" });
  page.load("common.js");
  await settle();
  assert.equal(link.textContent, "选位");
  assert.equal(link.dataset.pending, undefined);
});

test("a settings timeout reveals picks and a late response cannot undo a switch", async () => {
  const { createPage, settle } = require("./helpers/dom.cjs");
  let timeout, finish;
  const page = createPage({}, {
    CustomEvent, window: Object.assign(new EventTarget(), { ANAppearance: { applyTheme() {}, reducedMotion: {} } }),
    setTimeout(fn, ms) { if (ms === 3000) timeout = fn; },
    fetch: path => new Promise(resolve => { if (path === "/app/settings") finish = resolve; }),
  });
  const link = page.add("a", { id: "nav-scoring", "data-pending": "" });
  page.load("common.js");
  const { AN } = page.context.window;
  assert.equal(AN.extensions(), null);
  timeout();
  await settle();
  assert.equal(link.dataset.pending, undefined);
  assert.equal(link.textContent, "选位");
  AN.setExtensions({ score: true });
  finish({ ok: true, json: async () => ({ settings: { extensions: { score: false } } }) });
  await settle();
  assert.equal(link.textContent, "打分");
});

test("the frame tolerates an early broadcast before common.js and accepts the ready replay", () => {
  const parent = {};
  let receive;
  const window = { parent, addEventListener(type, fn) { if (type === "message") receive = fn; } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../settings-frame.js"), "utf8"), {
    window, URLSearchParams, location: new URL("http://x/score/?embedded=1"),
    document: { documentElement: { dataset: {} }, addEventListener() {} },
  });
  const message = { source: parent, data: { type: "agentnave:settings", action: "extensions", values: { score: true } } };
  receive(message);
  let saved;
  window.AN = { setExtensions(values) { saved = values; } };
  receive(message);
  assert.deepEqual(saved, { score: true });
});

test("settings changes reach the office nav and the retained score frame, including its quick link", () => {
  const { createPage } = require("./helpers/dom.cjs");
  const events = new EventTarget();
  const page = createPage({}, { CustomEvent, Event, window: Object.assign(events, { ANAppearance: { applyTheme() {}, preferences: () => ({}), reducedMotion: {} } }) });
  const link = page.add("a", { id: "nav-scoring" });
  page.load("common.js");
  const { context, document } = page;
  context.AN = context.window.AN;
  context.location = new URL("http://agentnave.localhost/chat/");
  page.add("header", { class: "bar" });
  page.add("main", { id: "app" });
  page.load("office-settings.js");
  context.AN.navigate("/score/");
  const frame = document.querySelector(".office-score");
  const messages = [];
  frame.contentWindow = { postMessage: data => messages.push(data) };
  const send = (source, data) => events.dispatchEvent(Object.assign(new Event("message"), {
    source, data: { type: "agentnave:settings", ...data },
  }));
  context.AN.setExtensions({ score: false });
  messages.length = 0;
  send(frame.contentWindow, { action: "ready" });
  assert.ok(messages.some(message => message.action === "extensions" && message.values.score === false));
  context.AN.navigate("/settings/");
  const settings = document.querySelector(".office-settings");
  settings.contentWindow = { postMessage() {} };
  for (const score of [true, false, true]) {
    send(settings.contentWindow, { action: "extensions", values: { score } });
    assert.equal(link.textContent, score ? "打分" : "选位");
    assert.equal(frame.title, link.textContent);
    assert.equal(messages.at(-1).action, "extensions");
    assert.equal(messages.at(-1).values.score, score);
  }
  send(settings.contentWindow, { action: "navigate", path: "/score/#score" });
  assert.equal(frame.hidden, false);
  assert.ok(messages.some(message => message.action === "section" && message.hash === "#score"));
});

test("each extension saves its own switch, tells the office and rolls back a refused write", async () => {
  for (const key of KEYS) {
    const page = settingsPage(all(false));
    page.AN.settings.setTab("extensions");
    await new Promise(setImmediate);
    assert.equal(page.get(`extension-${key}-art`).src, `/art/extensions/${key}.webp?v=test`);
    const input = page.get("extension-" + key);
    assert.equal(input.checked, false);
    assert.equal(input.disabled, false);
    input.checked = true;
    await input.onchange();
    assert.deepEqual(page.writes, [["/app/settings", { version: 1, extensions: { [key]: true } }]]);
    assert.deepEqual(page.office, [{ [key]: true }]);
    assert.equal(page.AN.extensions()[key], true);
    page.AN.post = async () => { throw new Error("preview"); };
    input.checked = false;
    await input.onchange();
    assert.equal(input.checked, true);
    assert.deepEqual(page.office, [{ [key]: true }]);
    assert.equal(page.AN.extensions()[key], true);
    assert.equal(page.get("extensions-status").textContent, "preview");
  }
});

test("the side column and card quick links follow the switches, and a section turned off gives way to the extensions page", async () => {
  const saved = all(true), page = settingsPage(saved);
  const turn = (key, on) => { saved[key] = on; page.AN.setExtensions({ [key]: on }); };
  page.AN.setExtensions(all(true));
  const hidden = () => ["bots", "memory", "voice"].map(tab => page.get("nav-" + tab).hidden);
  const linksHidden = () => KEYS.map(key => page.get(`extension-${key}-link`).hidden);
  assert.deepEqual(hidden(), [false, false, false]);
  assert.deepEqual(linksHidden(), [false, false, false, false]);
  turn("score", false);
  assert.equal(page.get("extension-score-link").hidden, true);
  turn("score", true);
  assert.equal(page.get("extension-score-link").hidden, false);
  for (const [tab, key] of [["bots", "specialists"], ["memory", "memory_dream"], ["voice", "voice"]]) {
    page.AN.settings.setTab(tab);
    assert.equal(page.AN.settings.currentTab, tab);
    turn(key, false);
    assert.equal(page.AN.settings.currentTab, "extensions");
    assert.equal(page.get("pane-" + tab).hidden, true);
    assert.equal(page.get("pane-extensions").hidden, false);
    assert.equal(page.get("nav-" + tab).hidden, true);
    assert.equal(page.get(`extension-${key}-link`).hidden, true);
    assert.equal(page.replaced.at(-1), "#extensions");
    await new Promise(setImmediate);
    // An old link leads to the switch too, and loads nothing of what is off.
    page.loads.length = 0;
    page.AN.settings.setTab(tab);
    assert.equal(page.AN.settings.currentTab, "extensions");
    assert.deepEqual(page.loads, []);
    await new Promise(setImmediate);
    turn(key, true);
    assert.equal(page.get(`extension-${key}-link`).hidden, false);
  }
  turn("memory_dream", false);
  assert.deepEqual(hidden(), [false, true, false]);
  page.loads.length = 0;
  page.AN.settings.setTab("bots");
  assert.deepEqual(page.loads, ["bots", "dream"]);
});

test("standalone score quick link checks confirmLeave before navigating", () => {
  const js = fs.readFileSync(path.join(__dirname, "../settings.js"), "utf8");
  assert.match(js, /\$\("extension-score-link"\)\?\.addEventListener\("click",\s*\(e\)\s*=>\s*\{\s*if \(confirmLeave\(e\.currentTarget\.href\)\) e\.preventDefault\(\);/);
});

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

test("the page has one card per extension, in order, with its art, both languages and three bubbles", () => {
  const html = fs.readFileSync(path.join(__dirname, "../settings.html"), "utf8");
  const pane = html.slice(html.indexOf('id="pane-extensions"'), html.indexOf('id="pane-memory"'));
  const cards = pane.split('<div class="s-card extension-card">').slice(1);
  assert.deepEqual(cards.map(card => /<input id="extension-(\w+)"/.exec(card)[1]), KEYS);
  cards.forEach((card, i) => {
    assert.match(card, new RegExp(`data-comic="${KEYS[i]}"`));
    assert.match(card, new RegExp(`aria-describedby="extension-${KEYS[i]}-desc"`));
    assert.equal([...card.matchAll(/class="comic-bubble b\d"><span data-en="[^"]+&#10;[^"]+">[^<]+\n[^<]+</g)].length, 3);
    const art = fs.readFileSync(path.join(__dirname, `../art/extensions/${KEYS[i]}.webp`));
    assert.ok(art.subarray(0, 64).includes("ALPH"), KEYS[i]);
  });
  // Nothing flashes by for someone who has these off.
  for (const tab of ["bots", "memory", "voice"]) assert.match(html, new RegExp(`id="nav-${tab}" href="#${tab}" hidden`));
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

test("the side column follows the switches, and a section turned off gives way to the extensions page", async () => {
  const saved = all(true), page = settingsPage(saved);
  const turn = (key, on) => { saved[key] = on; page.AN.setExtensions({ [key]: on }); };
  page.AN.setExtensions(all(true));
  const hidden = () => ["bots", "memory", "voice"].map(tab => page.get("nav-" + tab).hidden);
  assert.deepEqual(hidden(), [false, false, false]);
  for (const [tab, key] of [["bots", "specialists"], ["memory", "memory_dream"], ["voice", "voice"]]) {
    page.AN.settings.setTab(tab);
    assert.equal(page.AN.settings.currentTab, tab);
    turn(key, false);
    assert.equal(page.AN.settings.currentTab, "extensions");
    assert.equal(page.get("pane-" + tab).hidden, true);
    assert.equal(page.get("pane-extensions").hidden, false);
    assert.equal(page.get("nav-" + tab).hidden, true);
    assert.equal(page.replaced.at(-1), "#extensions");
    await new Promise(setImmediate);
    // An old link leads to the switch too, and loads nothing of what is off.
    page.loads.length = 0;
    page.AN.settings.setTab(tab);
    assert.equal(page.AN.settings.currentTab, "extensions");
    assert.deepEqual(page.loads, []);
    await new Promise(setImmediate);
    turn(key, true);
  }
  turn("memory_dream", false);
  assert.deepEqual(hidden(), [false, true, false]);
  page.loads.length = 0;
  page.AN.settings.setTab("bots");
  assert.deepEqual(page.loads, ["bots", "dream"]);
});

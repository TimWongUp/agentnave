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

test("extensions save one switch, notify the office and roll back a refused write", async () => {
  const inputs = {};
  const get = id => inputs[id] ||= { classList: { toggle() {} }, setAttribute() {}, removeAttribute() {} };
  const writes = [], navigation = [];
  const AN = {
    providerHealth: { names: {} },
    art: { url: name => "/art/" + name + "?v=test" },
    fetchJson: async () => ({ settings: { extensions: { score: false } } }),
    post: async (url, payload) => writes.push([url, JSON.parse(JSON.stringify(payload))]),
    setScoreNavigation: value => navigation.push(value),
  };
  const window = { addEventListener() {}, scrollTo() {}, AgentNaveSettingsFrame: { scoreNavigation: value => navigation.push(value) } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../settings-state.js"), "utf8"),
    { AN, window, document: { getElementById: get, addEventListener() {} } });
  AN.settings.setTab("extensions");
  await new Promise(setImmediate);
  assert.equal(get("extension-score-art").src, "/art/extensions/score.webp?v=test");
  const score = get("extension-score");
  assert.equal(score.checked, false);
  score.checked = true;
  await score.onchange();
  assert.deepEqual(writes, [["/app/settings", { version: 1, extensions: { score: true } }]]);
  assert.deepEqual(navigation, [true, true]);
  AN.post = async () => { throw new Error("preview"); };
  score.checked = false;
  await score.onchange();
  assert.equal(score.checked, true);
  assert.deepEqual(navigation, [true, true]);
  assert.equal(get("extensions-status").textContent, "preview");
});

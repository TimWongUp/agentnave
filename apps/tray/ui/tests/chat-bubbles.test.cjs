"use strict";
// Bubbles are WeChat's: whole, plain, in two fills, and the same whatever the office's theme (ADR-0173).
const assert = require("node:assert/strict"), { readFileSync } = require("node:fs"), test = require("node:test");
const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8").replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");
const rules = (name) => [...read(name).matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
const theme = read("theme.css"), light = theme.indexOf(':root[data-theme="light"]'), system = theme.indexOf("@media (prefers-color-scheme: light)");
const tokens = (css) => Object.fromEntries([...css.matchAll(/--(im-[\w-]+): ([^;]+);/g)].map(([, name, value]) => [name, value]));
const DARK = tokens(theme.slice(0, light)), LIGHT = tokens(theme.slice(light, system));
const rgba = (hex) => hex.slice(1).match(/../g).map((pair) => parseInt(pair, 16) / 255);
const over = (top, ground, share = 1) => { const [r, g, b, a = 1] = rgba(top), on = rgba(ground); return [r, g, b].map((c, i) => c * a * share + on[i] * (1 - a * share)); };
const light_ = (rgb) => rgb.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [low, high] = [light_(a), light_(b)].sort((x, y) => x - y); return (high + 0.05) / (low + 0.05); };

test("the chat has WeChat's colours in either appearance, and what is written in a bubble can be read", () => {
  // Tencent/weui, src/style/base/theme/less-vars: BG-0, BG-5, FG-0, LIGHTGREEN-100.
  assert.deepEqual(DARK, { "im-bg": "#111111", "im-member": "#2c2c2c", "im-member-ink": "#ffffffcc", "im-boss": "#3eb575", "im-boss-ink": "#000000e6" });
  assert.deepEqual(LIGHT, { "im-bg": "#ededed", "im-member": "#ffffff", "im-member-ink": "#000000e6", "im-boss": "#95ec69", "im-boss-ink": "#000000e6" });
  assert.deepEqual(tokens(theme.slice(system)), LIGHT, "the system's light is the same light");
  const share = Number(/\.tp-im \.msg\.boss > :is\(\.bub, \.more\) \{[^}]*--muted: color-mix\(in srgb, var\(--im-ink\) (\d+)%, transparent\)/.exec(read("chat.css"))[1]) / 100;
  for (const [name, t] of [["dark", DARK], ["light", LIGHT]]) {
    for (const who of ["member", "boss"]) assert.ok(contrast(over(t[`im-${who}-ink`], t[`im-${who}`]), over(t[`im-${who}`], t[`im-${who}`])) >= 4.5, `${name} ${who}`);
    assert.ok(contrast(over(t["im-boss-ink"], t["im-boss"], share), over(t["im-boss"], t["im-boss"])) >= 4.5, `${name}: what is less important on the green`);
  }
});

test("no theme and no state colours or draws a line around a bubble", () => {
  for (const [selector, body] of rules("office-look.css")) {
    assert.doesNotMatch(selector, /\.bub\b|typing-msg/, "the theme does not reach a bubble");
    assert.doesNotMatch(body, /--im-/, selector);
  }
  const fills = new Set();
  for (const file of ["chat.css", "chat-timeline.css"]) for (const [selector, body] of rules(file)) {
    assert.doesNotMatch(body, /--im-(member|boss|bg)(-ink)?:/, `${selector} has a colour of its own`);
    for (const [, fill] of body.matchAll(/--im-bub: ([^;]+);/g)) fills.add(fill);
    for (const one of selector.split(/,\s*(?![^()]*\))/)) if (/\.bub(\.[\w-]+|\[[^\]]*\]|:has\([^)]*(\([^)]*\))?[^)]*\))*$/.test(one)) {
      assert.doesNotMatch(body, /(?:^|[\s;])(?:border|border-(?:top|right|bottom|left|style|color|width)|box-shadow|outline):/, one);
      if (one.includes(".tp-im")) assert.doesNotMatch(body.replace("background: var(--im-bub)", ""), /background/, one);
    }
  }
  assert.deepEqual([...fills].sort(), ["var(--im-boss)", "var(--im-member)"], "two fills there are");
  for (const [selector, body] of rules("chat.css")) if (/data-tone="ask"/.test(selector) && /\.crew/.test(selector)) assert.doesNotMatch(body, /background|box-shadow|border/, selector);
});

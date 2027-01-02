"use strict";
// Bubbles are WeChat's: whole, plain, in two fills, and the same whatever the office's theme (ADR-0173).
const assert = require("node:assert/strict"), { readFileSync } = require("node:fs"), test = require("node:test");
const { createPage } = require("./helpers/dom.cjs");
const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8").replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");
const rules = (name) => [...read(name).matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
const theme = read("theme.css"), light = theme.indexOf(':root[data-theme="light"]'), system = theme.indexOf("@media (prefers-color-scheme: light)");
const all = (css) => Object.fromEntries([...css.matchAll(/--([\w-]+): ([^;]+);/g)].map(([, name, value]) => [name, value]));
// What a bubble has: its own tokens, and the page's text and ink on it. One that points at a grey tier has that tier's value.
const tokens = (css) => { const t = all(css), at = (name) => t[name].replace(/^var\(--([\w-]+)\)$/, (_, other) => t[other]); return Object.fromEntries(["im-bg", "im-member", "ink", "im-boss", "on-bright"].map((name) => [name, at(name)])); };
const DARK = tokens(theme.slice(0, light)), LIGHT = tokens(theme.slice(0, light) + theme.slice(light, system));
const rgba = (hex) => hex.slice(1).match(/../g).map((pair) => parseInt(pair, 16) / 255);
const over = (top, ground, share = 1) => { const [r, g, b, a = 1] = rgba(top), on = rgba(ground); return [r, g, b].map((c, i) => c * a * share + on[i] * (1 - a * share)); };
const light_ = (rgb) => rgb.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [low, high] = [light_(a), light_(b)].sort((x, y) => x - y); return (high + 0.05) / (low + 0.05); };

test("the chat has WeChat's colours in either appearance, and what is written in a bubble can be read", () => {
  // Tencent/weui, src/style/base/theme/less-vars: BG-0, BG-5, FG-0, LIGHTGREEN-100; --ink is FG-0 as it comes out on BG-5.
  assert.deepEqual(DARK, { "im-bg": "#111111", "im-member": "#2c2c2c", "ink": "#d5d5d5", "im-boss": "#3eb575", "on-bright": "#000000e6" });
  assert.deepEqual(LIGHT, { "im-bg": "#ededed", "im-member": "#ffffff", "ink": "#191919", "im-boss": "#95ec69", "on-bright": "#000000e6" });
  assert.deepEqual(tokens(theme.slice(0, light) + theme.slice(system)), LIGHT, "the system's light is the same light");
  const share = Number(/\.tp-im \.msg\.boss > :is\(\.bub, \.more\) \{[^}]*--muted: color-mix\(in srgb, var\(--im-ink\) (\d+)%, transparent\)/.exec(read("chat.css"))[1]) / 100;
  for (const [name, t] of [["dark", DARK], ["light", LIGHT]]) {
    for (const [who, ink] of [["member", "ink"], ["boss", "on-bright"]]) assert.ok(contrast(over(t[ink], t[`im-${who}`]), over(t[`im-${who}`], t[`im-${who}`])) >= 4.5, `${name} ${who}`);
    assert.ok(contrast(over(t["on-bright"], t["im-boss"], share), over(t["im-boss"], t["im-boss"])) >= 4.5, `${name}: what is less important on the green`);
  }
});

test("no theme and no state colours or draws a line around a bubble", () => {
  for (const [selector, body] of rules("office-look.css")) {
    assert.doesNotMatch(selector, /\.bub\b|typing-msg/, "the theme does not reach a bubble");
    assert.doesNotMatch(body, /--im-/, selector);
  }
  const fills = new Set();
  for (const file of ["chat.css", "chat-timeline.css"]) for (const [selector, body] of rules(file)) {
    assert.doesNotMatch(body, /--im-(member|boss|bg|raised|inner):/, `${selector} has a colour of its own`);
    for (const [, fill] of body.matchAll(/--im-bub: ([^;]+);/g)) fills.add(fill);
    const LINE = /(?:^|[\s;])(?:border(?!-radius)[\w-]*|box-shadow|outline[\w-]*):/;
    for (const one of selector.split(/,\s*(?![^()]*\))/)) if (/\.m-h::after$|\.msg\S*::before$/.test(one)) assert.doesNotMatch(body, LINE, `the tail: ${one}`);
    else if (/\.bub(\.[\w-]+|\[[^\]]*\]|:has\([^)]*(\([^)]*\))?[^)]*\))*$/.test(one)) {
      assert.doesNotMatch(body, LINE, one);
      if (one.includes(".tp-im")) assert.doesNotMatch(body.replace("background: var(--im-bub)", ""), /background/, one);
    }
  }
  assert.deepEqual([...fills].sort(), ["var(--im-boss)", "var(--im-member)"], "two fills there are");
  for (const [selector, body] of rules("chat.css")) if (/data-tone="ask"/.test(selector) && /\.crew/.test(selector)) assert.doesNotMatch(body, /background|box-shadow|border/, selector);
});

test("what the reader is taken to blinks once: no line, nothing while the window holds animations back, and paler without motion", () => {
  const css = read("chat.css"), lit = rules("chat.css").filter(([selector]) => /\.flash\b/.test(selector));
  assert.ok(lit.length >= 2);
  for (const [selector, body] of lit) {
    assert.doesNotMatch(selector, /::(?:before|after)/, "nothing is laid over it");
    assert.doesNotMatch(body, /border|outline|box-shadow|background|forwards|both|infinite/, selector);
  }
  // Held at its first frame, as in a window that is not seen, it looks as ever.
  assert.match(css, /@keyframes flash-blink \{ 0%, 100% \{ opacity: 1; \}/);
  assert.equal(lit.filter(([, body]) => /animation: none; opacity: \.6;/.test(body)).length, 2, "asked for in the settings or by the system");
  assert.match(css, /\n:focus-visible \{ outline: 2px solid var\(--ink\); outline-offset: 2px; \}/, "the keyboard keeps its ring");
});

test("what only some may read, what waits and what came to nothing is told in the bubble, by a sign and in words", () => {
  const page = createPage({}), { context, add } = page;
  const state = { drawer: { kind: "room", id: "r" }, nodes: new Map(), expanded: new Set() };
  for (const id of ["floor-layout", "roster"]) add("div", { id });
  const el = Object.fromEntries(["floor", "wires", "hive", "drawer", "tl"].map((key) => [key, add("div")]));
  Object.assign(context, context.AN, { el, state, addEventListener() {}, ResizeObserver: class { observe() {} }, stored: () => null, store() {}, measureAll() {}, deskChar: () => "codex",
    ART: { ...context.AN.art, character: () => "codex", head: () => add("span"), version: () => 1 } });
  for (const name of ["office-gears", "office-look", "chat-swarm", "chat-office", "chat-linear", "message-body", "chat-messages"]) page.load(`${name}.js`);
  const room = { id: "r", title: "r", seats: [] }, one = { key: "a", role: "a", status: "running", provider: "codex", model: "m" };
  const ctx = { c: { group: "g", host: "claude", rooms: [room], messages: [] }, rooms: new Map([["r", room]]), desks: new Map([["a", one]]), delegations: new Map(), aliases: new Map() };
  const draw = (m) => {
    const full = { id: `${m.kind}:${m.status}:${m.visibility}`, conversation: "r", desk: "a", thread: { kind: "room", id: "r" }, time: "2026-12-28T00:00:00Z", text: "x", visibility: "private", speaker: { role: "member", provider: "codex", model: "m" }, ...m };
    const rec = context.createMessage(full);
    context.updateMessage(rec, full, ctx, full.id);
    return rec;
  };
  const boss = { role: "boss" };
  for (const [m, tone, words] of [
    [{ kind: "typing", status: "running" }, "lock", "未公开"],
    [{ kind: "reply", status: "succeeded" }, "lock", "本轮结束后公开"],
    [{ kind: "reply", status: "succeeded", kept_private: true }, "lock", "未公开 · 仅主管可见"],
    [{ kind: "instruction", speaker: boss, to: ["a"] }, "lock", "仅 TA 可见"],
    [{ kind: "reply", status: "review" }, "ask", "待主管审核"],
  ]) {
    const rec = draw(m);
    assert.deepEqual([rec.mark.hidden, rec.markSign.dataset.tone, rec.lock.textContent, rec.mark.closest(".bub") === rec.bub], [false, tone, words, true]);
  }
  for (const m of [{ kind: "typing", visibility: "public" }, { kind: "typing", thread: { kind: "desk", key: "a" } }, { kind: "reply", status: "succeeded", visibility: "public" }]) assert.equal(draw(m).mark.hidden, true, "what is open to all, or in a talk of two, has none");
  for (const [status, tone] of [["failed", "bad"], ["blocked", "bad"], ["interrupted", "bad"], ["cancelled", "off"]]) {
    const rec = draw({ kind: "notice", status, text: status });
    assert.deepEqual([rec.sign.dataset.tone, rec.text_.closest(".bub") === rec.bub, rec.el.classList.contains("said")], [tone, true, true], status);
  }
});

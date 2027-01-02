// The menu bar panel's own page and scripts on a small DOM, with a clock and answers the test sets.
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

const UI = `${__dirname}/../..`;
const read = (name) => readFileSync(`${UI}/${name}`, "utf8");
const flush = async () => { for (let i = 0; i < 12; i++) await new Promise((resolve) => setImmediate(resolve)); };

class Text {
  constructor(value) { this.nodeType = 3; this.nodeValue = String(value); this.parentNode = null; }
  get textContent() { return this.nodeValue; }
}
const camel = (name) => name.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
const dashed = (name) => name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
function one(el, part) {
  const [, tag, rest] = /^([a-z]*)(.*)$/.exec(part);
  if (tag && el.tagName.toLowerCase() !== tag) return false;
  return [...rest.matchAll(/([.#])([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, kind, name, attr, value]) =>
    kind === "." ? el.classes().includes(name) : kind === "#" ? el.getAttribute("id") === name : value === undefined ? el.getAttribute(attr) !== null : el.getAttribute(attr) === value);
}
class El {
  constructor(tag, doc) {
    Object.assign(this, { nodeType: 1, tagName: tag.toUpperCase(), attrs: {}, childNodes: [], parentNode: null, listeners: {}, doc, scrollTop: 0, made: ++doc.made,
      style: { props: {}, setProperty(name, value) { this.props[name] = value; } } });
    this.dataset = new Proxy({}, {
      get: (_, key) => this.attrs[`data-${dashed(key)}`], set: (_, key, value) => { this.attrs[`data-${dashed(key)}`] = String(value); return true; },
      deleteProperty: (_, key) => delete this.attrs[`data-${dashed(key)}`], has: (_, key) => `data-${dashed(key)}` in this.attrs,
    });
    const el = this;
    this.classList = { add: (c) => el.classes().includes(c) || (el.className = [...el.classes(), c].join(" ")), remove: (c) => { el.className = el.classes().filter((x) => x !== c).join(" "); },
      contains: (c) => el.classes().includes(c), toggle: (c, on) => (on ? el.classList.add(c) : el.classList.remove(c)) };
  }
  classes() { return (this.attrs.class || "").split(" ").filter(Boolean); }
  get className() { return this.attrs.class || ""; } set className(value) { this.attrs.class = value; }
  get id() { return this.attrs.id || ""; }
  get hidden() { return "hidden" in this.attrs; } set hidden(on) { if (on) this.attrs.hidden = ""; else delete this.attrs.hidden; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(value) { this.replaceChildren(...(value === "" ? [] : [String(value)])); }
  setAttribute(name, value) { this.attrs[name] = String(value); } removeAttribute(name) { delete this.attrs[name]; }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  hasAttribute(name) { return name in this.attrs; }
  toggleAttribute(name, on) { if (on) this.attrs[name] = ""; else delete this.attrs[name]; }
  take(nodes) { return nodes.map((n) => { const node = typeof n === "object" ? n : new Text(n); node.remove?.(); node.parentNode = this; return node; }); }
  append(...nodes) { this.childNodes.push(...this.take(nodes)); }
  prepend(...nodes) { this.childNodes.unshift(...this.take(nodes)); }
  insertBefore(node, before) { const [taken] = this.take([node]); this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, taken); }
  replaceChildren(...nodes) { for (const node of this.childNodes) node.parentNode = null; this.childNodes = []; this.append(...nodes); }
  before(...nodes) { for (const node of nodes) this.parentNode.insertBefore(node, this); }
  remove() { if (!this.parentNode) return; this.parentNode.childNodes = this.parentNode.childNodes.filter((n) => n !== this); this.parentNode = null; }
  get isConnected() { return this === this.doc.documentElement || Boolean(this.parentNode?.isConnected); }
  walk() { return this.children.flatMap((el) => [el, ...el.walk()]); }
  matches(selector) {
    return selector.split(",").some((each) => {
      const parts = each.trim().split(/\s+/);
      if (parts[0] === ":focus-visible" || !one(this, parts.pop())) return parts[0] === ":focus-visible" && this.doc.activeElement === this;
      let up = this.parentNode;
      while (parts.length && up) { if (one(up, parts.at(-1))) parts.pop(); up = up.parentNode; }
      return !parts.length;
    });
  }
  closest(selector) { for (let el = this; el; el = el.parentNode) if (el.matches(selector)) return el; return null; }
  querySelectorAll(selector) { return selector === "*" ? this.walk() : this.walk().filter((el) => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  fire(name, event = {}) { for (let el = this; el; el = el.parentNode) for (const fn of el.listeners[name] || []) fn({ target: this, ...event }); }
  click() { this.fire("click"); }
  focus() { this.doc.activeElement = this; }
  blur() { if (this.doc.activeElement === this) this.doc.activeElement = this.doc.body; }
  scrollTo({ top }) { this.scrollTop = top; }
  getBoundingClientRect() { return { left: 0, top: this.offsetTop, width: 40, height: this.offsetHeight, right: 40, bottom: this.offsetTop + this.offsetHeight }; }
  // Heights the stylesheet gives; what holds them adds up its shown children.
  get offsetHeight() {
    if (this.hidden) return 0;
    const [own] = [["office", 102], ["quiets", 84], ["none", 260], ["index", 38], ["quotas", 46], ["bar", 50], ["tip", 40]].find(([name]) => this.classes().includes(name))?.slice(1) || [];
    return own ?? this.children.reduce((sum, el) => sum + el.offsetHeight, 0);
  }
  get offsetTop() { let top = 0; for (const el of this.parentNode?.children || []) { if (el === this) break; top += el.offsetHeight; } return top; }
  get offsetWidth() { return 100; } get clientWidth() { return 540; }
  get clientHeight() { return Math.min(this.offsetHeight, 500); } get scrollHeight() { return this.offsetHeight; }
}
function parse(html, doc) {
  const root = new El("html", doc), open = [root];
  const body = html.replace(/<!--[\s\S]*?-->/g, "").replace(/^<!doctype html>\s*<html[^>]*>/, "");
  for (const [, close, tag, attrs, self, text] of body.matchAll(/<(\/?)([a-zA-Z]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g)) {
    if (text !== undefined) { if (text.trim()) open.at(-1).append(text); continue; }
    if (close) { if (open.length > 1) open.pop(); continue; }
    const el = new El(tag, doc);
    for (const [, name, value] of attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) el.setAttribute(name, value ?? "");
    open.at(-1).append(el);
    if (!self && !["meta", "link", "img", "br"].includes(tag)) open.push(el);
  }
  return root;
}

async function panel({ stage = { managers: [] }, status = {}, health = { providers: {} }, quota = { accounts: [] }, voice = null, english = false, down = false } = {}) {
  const page = read("panel.html"), calls = [], posts = [], timers = new Map(), listeners = {};
  const live = { stage, status, health, quota, voice, down, held: null };
  let now = Date.parse("2026-12-31T10:00:00Z"), id = 0;
  const doc = { made: 0, hidden: false, activeElement: null, nodeType: 9, currentScript: { src: "http://localhost/avatars.js" } };
  doc.documentElement = parse(page, doc);
  doc.documentElement.lang = english ? "en" : "zh-CN";
  const root = doc.documentElement;
  Object.assign(doc, {
    body: root.querySelector("body"), createElement: (tag) => new El(tag, doc), createElementNS: (_ns, tag) => new El(tag, doc), hasFocus: () => true,
    getElementById: (name) => root.querySelector(`#${name}`), querySelector: (s) => root.querySelector(s), querySelectorAll: (s) => root.querySelectorAll(s),
    listeners: {}, addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
  });
  class Clock extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } }
  const answer = (path) => ({ "/app/stage": live.stage, "/app/status": live.status, "/app/provider-health": live.health, "/app/usage/quota": live.quota, "/app/voice/player": live.voice })[path] ?? {};
  const context = {
    document: doc, navigator: { userAgent: "Macintosh" }, location: { search: "", protocol: "http:", hostname: "localhost" }, console, URL, URLSearchParams, Intl, Date: Clock, structuredClone, queueMicrotask,
    localStorage: { getItem: () => null, setItem() {} }, getSelection: () => "", CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    addEventListener: (name, fn) => { (listeners[name] ||= []).push(fn); }, dispatchEvent: (event) => { for (const fn of listeners[event.type] || []) fn(event); },
    setTimeout: (fn, ms = 0, ...args) => { timers.set(++id, { fn: () => fn(...args), at: now + ms }); return id; }, clearTimeout: (timer) => timers.delete(timer), setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: (fn) => { timers.set(++id, { fn, at: now + 16 }); return id; }, cancelAnimationFrame: (timer) => timers.delete(timer),
    fetch: async (path, options) => {
      if (options?.method === "POST") { posts.push([path, options.body ? JSON.parse(options.body) : null]); return { ok: true, json: async () => ({ ok: true }) }; }
      calls.push(path);
      const body = structuredClone(answer(path)), ok = !(live.down && path === "/app/stage");
      if (live.held) await live.held;
      return { ok, status: ok ? 200 : 500, json: async () => body };
    },
    ANAppearance: { applyTheme() {}, reducedMotion: { matches: false } },
  };
  context.window = context;
  vm.createContext(context);
  for (const [, src] of page.matchAll(/<script src="([^"]+)"/g)) {
    const file = src.split("/").pop();
    if (file !== "appearance.js") vm.runInContext(read(file === "avatars.js" ? "avatars/avatars.js" : file), context, { filename: file });
  }
  await flush();
  const $ = (name) => doc.getElementById(name);
  const app = {
    doc, $, live, calls, posts, context, root,
    all: (selector) => doc.querySelectorAll(selector),
    now: () => now,
    ago: (minutes) => new Date(now - minutes * 60e3).toISOString(),
    async tick(ms) {
      const end = now + ms;
      for (;;) {
        const [next] = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at);
        if (!next) break;
        timers.delete(next[0]);
        now = Math.max(now, next[1].at);
        next[1].fn();
        await flush();
      }
      now = end;
    },
    // What the App does to its panel when the menu bar icon is pressed.
    async show(on) {
      if (on) delete root.dataset.windowHidden; else root.dataset.windowHidden = "true";
      context.dispatchEvent({ type: "agentnave:visibility" });
      await flush();
    },
    async feed(next) { Object.assign(live, next); await app.tick(6100); },
    voice: (detail) => context.dispatchEvent({ type: "agentnave:voice-player", detail }),
    height: () => posts.filter(([path]) => path === "/app/window/panel").at(-1)?.[1].height,
  };
  return app;
}
module.exports = { panel, flush };

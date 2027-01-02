// Full-page English no-CJK rendering regression tests for all 11 Settings tabs.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

const UI = `${__dirname}/..`;
const read = (name) => readFileSync(`${UI}/${name}`, "utf8");
const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff]/;
const VOID_TAGS = new Set(["meta", "link", "img", "br", "hr", "input", "source", "area", "base", "col", "embed", "param", "track", "wbr", "path", "circle", "rect", "line", "ellipse", "polygon", "polyline", "stop"]);

const decodeEntities = (s) => String(s || "")
  .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
  .replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
  .replace(/&quot;/g, '"')
  .replace(/&apos;/g, "'")
  .replace(/&lt;/g, "<")
  .replace(/&gt;/g, ">")
  .replace(/&amp;/g, "&");

const dashed = (name) => name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);

class TextNode {
  constructor(value) { this.nodeType = 3; this.nodeValue = String(value); this.parentNode = null; }
  get textContent() { return this.nodeValue; }
  set textContent(v) { this.nodeValue = String(v); }
}

function matchSimple(el, raw) {
  let part = raw.trim();
  if (!part) return false;
  if (part === "*") return true;
  const nots = [];
  part = part.replace(/:not\(([^)]*)\)/g, (_, inner) => { nots.push(inner); return ""; });
  if (part.includes(":checked") && !el.checked) return false;
  if (part.includes(":disabled") && !el.disabled) return false;
  part = part.replace(/:[a-zA-Z-]+(\([^)]*\))?/g, "");
  if (nots.some((n) => matchSimple(el, n))) return false;
  const tag = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(part)?.[1];
  if (tag && el.tagName !== tag.toUpperCase()) return false;
  const withoutAttrs = part.replace(/\[[^\]]*\]/g, "");
  for (const [, kind, name] of withoutAttrs.matchAll(/([.#])([\w-]+)/g)) {
    if (kind === "." && !el.classes().includes(name)) return false;
    if (kind === "#" && el.getAttribute("id") !== name) return false;
  }
  for (const [, name, op, value] of part.matchAll(/\[([\w-]+)(?:([*^$|~]?=)"?([^"\]]*)"?)?\]/g)) {
    const has = el.hasAttribute(name) || (name === "hidden" && el.hidden) || (name === "open" && el.open) || (name === "disabled" && el.disabled) || (name === "checked" && el.checked);
    if (!has) return false;
    if (value !== undefined) {
      const actual = el.getAttribute(name) ?? "";
      if (op === "=" && actual !== value) return false;
      if (op === "^=" && !actual.startsWith(value)) return false;
      if (op === "$=" && !actual.endsWith(value)) return false;
      if (op === "*=" && !actual.includes(value)) return false;
    }
  }
  return true;
}

class El {
  constructor(tag, doc) {
    Object.assign(this, {
      nodeType: 1, tagName: tag.toUpperCase(), attrs: {}, childNodes: [], parentNode: null,
      listeners: {}, doc, scrollTop: 0, scrollLeft: 0, value: "", checked: false, disabled: false, open: false,
      selected: false, selectedIndex: 0, isContentEditable: false,
      style: { cssText: "", props: {}, setProperty(k, v) { this.props[k] = v; }, getPropertyValue(k) { return this.props[k] || ""; }, removeProperty(k) { delete this.props[k]; } },
    });
    this.dataset = new Proxy({}, {
      get: (_, key) => this.attrs[`data-${dashed(String(key))}`],
      set: (_, key, value) => { this.attrs[`data-${dashed(String(key))}`] = String(value); return true; },
      deleteProperty: (_, key) => { delete this.attrs[`data-${dashed(String(key))}`]; return true; },
      has: (_, key) => `data-${dashed(String(key))}` in this.attrs,
    });
    const el = this;
    this.classList = {
      add: (...cs) => { for (const c of cs) if (c && !el.classes().includes(c)) el.className = [...el.classes(), c].join(" "); },
      remove: (...cs) => { el.className = el.classes().filter((x) => !cs.includes(x)).join(" "); },
      contains: (c) => el.classes().includes(c),
      toggle: (c, on = !el.classes().includes(c)) => { el.classList[on ? "add" : "remove"](c); return on; },
    };
  }
  classes() { return (this.attrs.class || "").split(/\s+/).filter(Boolean); }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = String(v || ""); }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = String(v || ""); }
  get hidden() { return "hidden" in this.attrs; }
  set hidden(on) { if (on) this.attrs.hidden = ""; else delete this.attrs.hidden; }
  get type() { return this.attrs.type || ""; }
  set type(v) { this.attrs.type = String(v); }
  get href() { return this.attrs.href || ""; }
  set href(v) { this.attrs.href = String(v); }
  get src() { return this.attrs.src || ""; }
  set src(v) { this.attrs.src = String(v); }
  get title() { return this.attrs.title || ""; }
  set title(v) { this.attrs.title = String(v); }
  get placeholder() { return this.attrs.placeholder || ""; }
  set placeholder(v) { this.attrs.placeholder = String(v); }
  get options() { return this.querySelectorAll("option"); }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastChild() { return this.childNodes.at(-1) || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.childNodes.indexOf(this);
    return idx >= 0 ? this.parentNode.childNodes[idx + 1] || null : null;
  }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(v) { this.replaceChildren(...(v === "" || v == null ? [] : [String(v)])); }
  setAttribute(k, v) {
    const val = String(v);
    this.attrs[k] = val;
    if (k === "value") this.value = val;
    if (k === "checked") this.checked = true;
    if (k === "disabled") this.disabled = true;
    if (k === "open") this.open = true;
  }
  removeAttribute(k) {
    delete this.attrs[k];
    if (k === "checked") this.checked = false;
    if (k === "disabled") this.disabled = false;
    if (k === "open") this.open = false;
  }
  getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
  hasAttribute(k) { return Object.hasOwn(this.attrs, k); }
  toggleAttribute(k, on) { if (on) this.setAttribute(k, ""); else this.removeAttribute(k); }
  take(nodes) {
    return nodes.flat(Infinity).filter((n) => n != null && n !== false).map((n) => {
      const node = typeof n === "object" ? n : new TextNode(n);
      node.remove?.();
      node.parentNode = this;
      return node;
    });
  }
  append(...nodes) { this.childNodes.push(...this.take(nodes)); }
  appendChild(node) { this.append(node); return node; }
  prepend(...nodes) { this.childNodes.unshift(...this.take(nodes)); }
  insertBefore(node, before) {
    const [taken] = this.take([node]);
    const at = before ? this.childNodes.indexOf(before) : -1;
    this.childNodes.splice(at >= 0 ? at : this.childNodes.length, 0, taken);
    return taken;
  }
  replaceChildren(...nodes) {
    for (const node of this.childNodes) node.parentNode = null;
    this.childNodes = [];
    this.append(...nodes);
  }
  replaceWith(...nodes) {
    if (!this.parentNode) return;
    const at = this.parentNode.childNodes.indexOf(this);
    if (at < 0) return;
    const taken = this.parentNode.take(nodes);
    this.parentNode.childNodes.splice(at, 1, ...taken);
    this.parentNode = null;
  }
  before(...nodes) { for (const n of nodes) this.parentNode?.insertBefore(n, this); }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes = this.parentNode.childNodes.filter((n) => n !== this);
    this.parentNode = null;
  }
  cloneNode(deep = false) {
    const copy = new El(this.tagName.toLowerCase(), this.doc);
    copy.attrs = { ...this.attrs };
    if (deep) copy.append(...this.childNodes.map((n) => (n.nodeType === 1 ? n.cloneNode(true) : new TextNode(n.nodeValue))));
    return copy;
  }
  get isConnected() { return this === this.doc.documentElement || Boolean(this.parentNode?.isConnected); }
  walk() { return this.children.flatMap((el) => [el, ...el.walk()]); }
  matches(selector) {
    return selector.split(",").some((each) => {
      const parts = (each.trim().replace(/\s*>\s*/g, " ").match(/(?:[^\s"'[\]]|\[[^\]]*\]|"[^"]*"|'[^']*')+/g) || []).filter(Boolean);
      if (!parts.length) return false;
      if (!matchSimple(this, parts.pop())) return false;
      let up = this.parentNode;
      while (parts.length && up && up.nodeType === 1) {
        if (matchSimple(up, parts.at(-1))) parts.pop();
        up = up.parentNode;
      }
      return !parts.length;
    });
  }
  closest(selector) { for (let el = this; el && el.nodeType === 1; el = el.parentNode) if (el.matches(selector)) return el; return null; }
  contains(node) { for (let el = node; el; el = el.parentNode) if (el === this) return true; return false; }
  querySelectorAll(selector) { return selector === "*" ? this.walk() : this.walk().filter((el) => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatchEvent(ev) {
    const event = { target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...ev };
    for (let el = this; el && el.nodeType === 1; el = el.parentNode) {
      for (const fn of [...(el.listeners[event.type] || [])]) fn(event);
    }
    return !event.defaultPrevented;
  }
  click() { if (!this.disabled) this.dispatchEvent({ type: "click", button: 0 }); }
  focus() { this.doc.activeElement = this; }
  blur() { if (this.doc.activeElement === this) this.doc.activeElement = this.doc.body; }
  select() {}
  setSelectionRange() {}
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatchEvent({ type: "close" }); }
  getBoundingClientRect() { return { left: 0, top: 0, width: 720, height: 420, right: 720, bottom: 420 }; }
  getClientRects() { return [this.getBoundingClientRect()]; }
  get offsetWidth() { return 720; }
  get offsetHeight() { return 420; }
  get clientWidth() { return 720; }
  get clientHeight() { return 420; }
  get scrollWidth() { return 720; }
  get scrollHeight() { return 420; }
}

function parseHtml(html, doc) {
  const root = new El("html", doc);
  const open = [root];
  const cleaned = html.replace(/<!--[\s\S]*?-->/g, "").replace(/^<!doctype html>\s*<html[^>]*>/i, "");
  for (const [, close, tag, attrs, self, text] of cleaned.matchAll(/<(\/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[\w:-]+(?:\s*=\s*"[^"]*"|\s*=\s*'[^']*')?)*)\s*(\/?)>|([^<]+)/g)) {
    if (text !== undefined) {
      if (text.trim()) open.at(-1).append(decodeEntities(text));
      continue;
    }
    const lower = tag.toLowerCase();
    if (close) {
      while (open.length > 1 && open.at(-1).tagName !== lower.toUpperCase()) open.pop();
      if (open.length > 1) open.pop();
      continue;
    }
    if (lower === "html") continue;
    const el = new El(lower, doc);
    for (const [, name, dq, sq] of attrs.matchAll(/([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'))?/g)) {
      el.setAttribute(name, decodeEntities(dq ?? sq ?? ""));
    }
    open.at(-1).append(el);
    if (!self && !VOID_TAGS.has(lower)) open.push(el);
  }
  return root;
}

function collectCjk(rootEl, title = "", { allowLanguageEndonym = false } = {}) {
  const hits = [];
  const check = (where, value) => {
    const s = String(value || "").trim();
    if (s && CJK_RE.test(s)) hits.push(`${where}: ${s.slice(0, 120)}`);
  };
  if (title) check("document.title", title);
  const walk = (el) => {
    const tag = el.tagName.toLowerCase();
    const label = el.id ? `${tag}#${el.id}` : el.className ? `${tag}.${el.classes().join(".")}` : tag;
    if (tag === "script" || tag === "style") return;
    const isEndonym = allowLanguageEndonym && tag === "button" && el.classList.contains("segment-btn")
      && (el.closest("#general-language") || el.closest('[aria-label="Reading language"]'));
    for (const child of el.childNodes) {
      if (child.nodeType === 3) {
        if (isEndonym && child.nodeValue.trim() === "中文") continue;
        check(`text(${label})`, child.nodeValue);
      }
    }
    for (const attr of ["title", "placeholder", "aria-label", "data-tip", "alt"]) {
      if (el.hasAttribute(attr)) check(`${attr}(${label})`, el.getAttribute(attr));
    }
    for (const child of el.children) walk(child);
  };
  if (rootEl) walk(rootEl);
  return hits;
}

async function flush(n = 30) {
  for (let i = 0; i < n; i++) await new Promise((resolve) => setImmediate(resolve));
}

function scriptFile(src) {
  const clean = src.split("?")[0];
  if (clean === "/avatars.js") return "avatars/avatars.js";
  return clean.split("/").pop();
}

function baseRoutes() {
  return {
    "/app/preferences": { language: "en", resolved_language: "en", theme: "system", motion: "system", launch_at_login: false, start_in_tray: false, onboarding_done: true },
    "/app/settings": {
      extensions: { score: true, specialists: true, memory_dream: true, voice: true },
      max_running: 4,
      office_desk_limit: 8,
      update_interval_hours: 4,
    },
    "/app/status": {
      version: "1.22.1",
      update: { state: "none" },
      service: { version: "1.22.1", state: "ok" },
      last_checked: new Date().toISOString(),
    },
    "/app/hosts": {
      hosts: [
        {
          id: "claude", boss: "claude", label: "Claude Code", kind: "cli",
          display: { kind: "base", base: "Claude Code" },
          detected: true, installed: true, connected: true,
          copies: [{ id: "default", path: "/Users/tim/.claude.json", status: "connected", alive: true }],
          reopen_codes: { cli: "host.reopen.claude.cli" },
        },
        {
          id: "codex", boss: "codex", label: "Codex", kind: "cli",
          display: { kind: "base", base: "Codex" },
          detected: true, installed: true, connected: false,
          copies: [],
          reopen_codes: { cli: "host.reopen.codex.cli" },
        },
      ],
      service: { installed: true, version: "1.22.1" },
      root: "/Users/tim/.agentnave",
    },
    "/app/members": {
      members: {
        claude: { enabled: true, models: ["claude-opus-5-5"], scene_models: {} },
        codex: { enabled: true, models: ["gpt-6.1-sol"], scene_models: {} },
      },
      detected: [
        { id: "claude", label: "Claude Code", installed: true, models: [{ id: "claude-opus-5-5", name: "Opus 5.5" }], accounts: [] },
        { id: "codex", label: "Codex", installed: true, models: [{ id: "gpt-6.1-sol", name: "GPT-6.1-Sol" }], accounts: [] },
      ],
    },
    "/app/provider-health": { providers: { claude: { state: "cooldown", code: "quota", until: new Date(Date.now() + 3600e3).toISOString() } } },
    "/app/cli-updates": { tools: {} },
    "/app/cli-install-commands": { commands: {} },
    "/app/skills": { skills: [{ name: "agn-review", installed: true, enabled: true }, { name: "agn-manager", installed: true, enabled: true }] },
    "/app/orchestration": {
      rules_language: "zh",
      document: { preset: "split", custom: "", split_options: { boss_role: "default" } },
      bosses: [{ keys: ["claude"], labels: ["Claude Code"], mark: "claude" }],
      files: [{ path: "/Users/tim/.claude/CLAUDE.md", readers: ["Claude Code"], exists: true, current: true, blocked: false }],
      presets: { off: "", meetings: "", split: "" },
    },
    "/app/seats": { picker: "boss", seats: [], custom: [], meeting: [], decision: { platform: "gemini", model: "gemini-2.5-flash", has_key: false } },
    "/app/t3-seats": { detected: true, has_saved: false, seats: [], image_seats: [] },
    "/app/review-settings": { enabled: true, auto_depth: true, min_depth: "standard" },
    "/app/review-slots": { slots: { main: null, quick: null, verify: null }, t3: {} },
    "/app/bots": {
      bots: [{ id: "reviewer", name: "Reviewer", description: "Checks diffs carefully", cli: "codex", model: "gpt-6.1-sol", enabled: true }],
      clean_accounts: [],
      root: "/Users/tim/.agentnave/bots",
      error: null,
    },
    "/app/bots/library": { skills: [{ name: "audit", description: "Audit checklist" }], mcps: [], proposals: [] },
    "/app/bots/memory": { runs: [], observations: [{ id: "o1", text: "Always verify tests", ts: new Date().toISOString() }], stats: {} },
    "/app/memory": {
      root: "/Users/tim/memory",
      exists: true,
      bosses: [{ id: "claude", label: "Claude Code", enabled: true }],
      error: null,
      conflict: { detected: true, message: "Sync conflict detected" },
    },
    "/app/memory/pages": { pages: [{ name: "profile.md", resident: true, description: "User profile", enabled: true }], error: null },
    "/app/memory/dream": {
      enabled: true, running: false,
      runs: [{ id: "r1", ts: new Date().toISOString(), status_code: "completed", reason_code: null, stats: { added: 1, removed: 0, splits: 0 } }],
      proposals: [{ id: "p1", page: "preferences.md", line: "Prefer concise replies", status: "pending", proposal_index: 0 }],
      recent: [{ id: "rec1", page: "preferences.md", line: "Added note", ts: new Date().toISOString() }],
      lessons: [{ repo: "/Users/tim/code/demo", path: "docs/lessons.md", count: 1 }],
    },
    "/app/memory/dream/usage": { today: { calls: 1, cost_usd: 0.01 }, week: { calls: 3, cost_usd: 0.03 }, month: { calls: 10, cost_usd: 0.1 } },
    "/app/voice": {
      enabled: true,
      engine: "elevenlabs",
      language: "auto",
      continue_read: false,
      keys: { elevenlabs: true, minimax: false, "summary:openai": false },
      voices: {},
      personas: {
        boss: "You lead this workspace while keeping your own personality, voice, and cadence.",
        claude: "You are sharp, principled, and detail-minded, speaking clearly and methodically.",
        gpt: "You are composed, thorough, and prepared, pairing key conclusions with solid fallbacks.",
        gemini: "You are upbeat, playful, and quick with a witty comeback.",
        default: "You are a friendly, upbeat new teammate who speaks plainly and directly.",
      },
      summary: { enabled: true, provider: "openai", model: "gpt-4o-mini", prompt: "Speak in plain, natural everyday English." },
      summary_platforms: [
        { id: "chatgpt", name: "ChatGPT subscription" },
        { id: "openai", name: "OpenAI" },
        { id: "google", name: "Google Gemini" },
        { id: "volcengine", name: "Volcengine Ark (Doubao)" },
      ],
    },
    "/app/voice/voices/elevenlabs": [{ id: "v1", name: "Rachel" }],
    "/app/voice/cache": { bytes: 4096, files: 2 },
    "/app/alerts": { enabled: true, sound: true, review: true, failed: true, finished: true },
    "/app/characters": { characters: [] },
    "/app/video-packs": { packs: [{ tier: "272", installed: true, size_bytes: 12000000 }], mode: "static" },
    "/app/storage": { data_dir: "/Users/tim/.agentnave", total_bytes: 1024000, items: [{ key: "logs", label: "Logs", bytes: 2048 }] },
    "/app/isolated/cleanup": { enabled: false, days: 14, keep_dirty: true },
    "/app/accounts/status": { accounts: {} },
  };
}

async function bootSettings({ hash = "#apps", routes = {} } = {}) {
  const html = read("settings.html");
  const listeners = new Map();
  const storage = new Map();
  const mergedRoutes = { ...baseRoutes(), ...routes };
  const doc = {
    made: 0, hidden: false, activeElement: null, nodeType: 9, title: "",
    currentScript: { src: "http://agentnave.localhost/settings/" },
    listeners: {},
  };
  doc.documentElement = parseHtml(html, doc);
  doc.documentElement.lang = "en";
  doc.head = doc.documentElement.querySelector("head");
  doc.body = doc.documentElement.querySelector("body") || doc.documentElement;
  const titleEl = doc.documentElement.querySelector("title");
  if (titleEl) doc.title = titleEl.textContent;
  Object.assign(doc, {
    createElement: (tag) => new El(tag, doc),
    createElementNS: (_ns, tag) => new El(tag, doc),
    createTextNode: (text) => new TextNode(text),
    createDocumentFragment: () => { const f = new El("fragment", doc); f.nodeType = 11; return f; },
    hasFocus: () => true,
    getElementById: (id) => doc.documentElement.querySelector(`#${id}`),
    querySelector: (s) => doc.documentElement.querySelector(s),
    querySelectorAll: (s) => doc.documentElement.querySelectorAll(s),
    addEventListener(name, fn) { (doc.listeners[name] ||= []).push(fn); },
    removeEventListener(name, fn) { doc.listeners[name] = (doc.listeners[name] || []).filter((f) => f !== fn); },
    dispatchEvent() { return true; },
  });

  const location = {
    protocol: "http:", hostname: "agentnave.localhost", host: "agentnave.localhost",
    origin: "http://agentnave.localhost", pathname: "/settings/", search: "", hash,
    href: `http://agentnave.localhost/settings/${hash}`,
  };
  const context = {
    document: doc,
    location,
    navigator: { language: "en-US", userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X)", clipboard: { writeText: async () => {} } },
    history: {
      replaceState: (_s, _t, url) => {
        if (typeof url === "string" && url.startsWith("#")) {
          location.hash = url;
          location.href = `${location.origin}${location.pathname}${location.search}${location.hash}`;
        }
      },
      pushState: () => {},
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    getSelection: () => ({ toString: () => "", rangeCount: 0 }),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } },
    AbortController: globalThis.AbortController,
    URL, URLSearchParams, Intl, Date, Math, JSON, Object, Array, Map, Set, Number, String, Boolean, RegExp, Error, Promise,
    TextEncoder, TextDecoder, structuredClone, queueMicrotask, console, encodeURIComponent, decodeURIComponent,
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    CSS: { escape: (s) => String(s).replace(/[^\w-]/g, "\\$&") },
    Event: class { constructor(type) { this.type = type; } },
    CustomEvent: class { constructor(type, opts) { this.type = type; this.detail = opts?.detail; } },
    addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); },
    removeEventListener(name, fn) { if (listeners.has(name)) listeners.set(name, listeners.get(name).filter((f) => f !== fn)); },
    dispatchEvent(ev) { for (const fn of listeners.get(ev.type) || []) fn(ev); return true; },
    postMessage() {},
    scrollTo() {},
    open() {},
    confirm: () => true,
    alert() {},
    fetch: async (url, options = {}) => {
      const key = String(url).split("?")[0];
      const match = key in mergedRoutes ? mergedRoutes[key] : undefined;
      if (match === undefined) return { ok: true, status: 200, json: async () => ({}) };
      if (typeof match === "function") {
        const out = await match(url, options);
        return { ok: true, status: 200, json: async () => structuredClone(out) };
      }
      if (match && match.__error) {
        return { ok: false, status: match.status || 500, json: async () => structuredClone(match.body || { error: match.error || "Request failed" }) };
      }
      return { ok: true, status: 200, json: async () => structuredClone(match) };
    },
    getComputedStyle: () => ({ getPropertyValue: () => "", overflow: "visible", overflowY: "visible" }),
  };
  context.window = context;
  context.parent = context;
  context.self = context;
  vm.createContext(context);

  const scripts = [...html.matchAll(/<script\s+[^>]*src="([^"]+)"/g)].map((m) => scriptFile(m[1]));
  for (const file of scripts) {
    vm.runInContext(read(file), context, { filename: file });
  }
  await flush();
  return {
    doc,
    context,
    AN: context.AN,
    flush,
    $: (id) => doc.getElementById(id),
    setTab: async (tab) => {
      location.hash = `#${tab}`;
      location.href = `${location.origin}${location.pathname}${location.search}#${tab}`;
      context.dispatchEvent({ type: "hashchange" });
      await flush();
    },
  };
}

const ALL_TABS = ["apps", "orchestration", "review", "extensions", "bots", "memory", "voice", "general", "avatars", "storage", "about"];

test("Settings renders zero CJK in English across all 11 tabs", async () => {
  const app = await bootSettings({ hash: "#apps" });
  const hits = new Map();
  // Check top chrome + nav first.
  const navHits = collectCjk(app.doc.querySelector("header"), app.doc.title);
  if (navHits.length) hits.set("chrome", navHits);

  for (const tab of ALL_TABS) {
    await app.setTab(tab);
    const pane = app.$(`pane-${tab}`);
    assert.ok(pane, `pane-${tab} exists`);
    assert.equal(pane.hidden, false, `pane-${tab} should be visible after switching`);
    const found = collectCjk(pane, "", { allowLanguageEndonym: tab === "general" || tab === "voice" });
    if (found.length) hits.set(tab, found);
  }
  const noticeHits = collectCjk(app.$("notice"));
  if (noticeHits.length) hits.set("notice", noticeHits);
  const errorBoxHits = collectCjk(app.$("error-banner"));
  if (errorBoxHits.length) hits.set("error-banner", errorBoxHits);
  // Confirm intentional language endonyms exist so the narrow allowlist stays meaningful.
  const langBtns = app.$("general-language")?.querySelectorAll("button.segment-btn").map((b) => b.textContent.trim()) || [];
  assert.ok(langBtns.includes("中文"), "General tab keeps native language endonym button 中文");
  const readingBtns = app.$("pane-voice")?.querySelector('[aria-label="Reading language"]')?.querySelectorAll("button.segment-btn").map((b) => b.textContent.trim()) || [];
  assert.ok(readingBtns.includes("中文"), "Voice tab keeps native reading-language endonym button 中文");
  // Expand all persona folds on the Voice tab and verify textarea values contain zero CJK.
  const voicePane = app.$("pane-voice");
  const personaFolds = voicePane.querySelectorAll("details.s-fold");
  assert.ok(personaFolds.length >= 5, "Voice tab renders character persona folds");
  for (const fold of personaFolds) fold.open = true;
  const personaTextareas = voicePane.querySelectorAll("details.s-fold textarea");
  assert.ok(personaTextareas.some((ta) => ta.value && !CJK_RE.test(ta.value)), "Expanded persona textareas contain English default personas");
  for (const ta of personaTextareas) {
    assert.ok(!CJK_RE.test(ta.value || ""), `Persona textarea leaked CJK: ${ta.value}`);
  }
  assert.deepEqual(collectCjk(voicePane, "", { allowLanguageEndonym: true }), []);

  assert.deepEqual(Object.fromEntries(hits), {}, `CJK leaked in English Settings tabs: ${JSON.stringify(Object.fromEntries(hits), null, 2)}`);
});

test("Settings About tab renders zero CJK in English during service_upgraded guard, blockers, and failed states", async () => {
  const guardStatus = {
    version: "1.19.0",
    update: { state: "none" },
    service: { version: "1.20.0", state: "ok" },
    last_checked: new Date().toISOString(),
    guard: {
      state: "service_upgraded",
      target_version: "1.20.0",
      app_version: "1.19.0",
      message: "本机服务已升级至 v1.20.0，但 App 尚未完成更新，已暂停新工作，请重试更新。",
    },
  };
  const app = await bootSettings({ hash: "#about", routes: { "/app/status": guardStatus } });
  const errBox = app.$("update-error-box");
  const errText = app.$("update-error-text");
  assert.equal(errBox.hidden, false, "update error box must be visible during service_upgraded");
  assert.match(errText.textContent, /v1\.20\.0/);
  assert.deepEqual(collectCjk(app.$("pane-about")), []);

  // Also test deferred blockers state with structured blocker kinds.
  app.context.dispatchEvent(new app.context.CustomEvent("agentnave:status", {
    detail: {
      version: "1.19.0",
      update: {
        state: "failed",
        error: "Update deferred",
        blockers: [
          { kind: "terminal_running", count: 2, summary: "有 2 个终端仍在运行" },
          { kind: "bot_running", count: 1, summary: "有 1 个专业员工任务仍在运行" },
          { kind: "tray_service_unverified", summary: "托盘本地私有服务通道状态尚未确认", action: "请重试" },
        ],
      },
      service: { version: "1.19.0", state: "ok" },
    },
  }));
  await app.flush();
  assert.equal(errBox.hidden, false);
  assert.deepEqual(collectCjk(app.$("pane-about")), []);
});

test("Settings renders zero CJK in English for typical empty and error states", async () => {
  const app = await bootSettings({
    hash: "#apps",
    routes: {
      "/app/hosts": { hosts: [], service: { installed: false }, root: "/Users/tim/.agentnave" },
      "/app/members": { __error: true, status: 500, body: { code: "http.method_not_allowed" } },
      "/app/bots": { bots: [], root: "/Users/tim/.agentnave/bots", error: "Failed to load specialists" },
      "/app/memory": { root: "/Users/tim/memory", exists: false, bosses: [], error: "Memory directory unavailable" },
      "/app/seats": { __error: true, status: 500, body: { error: "Could not load seats" } },
      "/app/review-settings": { __error: true, status: 500, body: { error: "Review config unreadable" } },
      "/app/status": { __error: true, status: 500, body: { error: "Status unavailable" } },
    },
  });
  const hits = new Map();
  for (const tab of ["apps", "orchestration", "review", "bots", "memory", "about"]) {
    await app.setTab(tab);
    const found = collectCjk(app.$(`pane-${tab}`));
    if (found.length) hits.set(tab, found);
  }
  const noticeHits = collectCjk(app.$("notice"));
  if (noticeHits.length) hits.set("notice", noticeHits);
  const errorBoxHits = collectCjk(app.$("error-banner"));
  if (errorBoxHits.length) hits.set("error-banner", errorBoxHits);
  assert.deepEqual(Object.fromEntries(hits), {}, `CJK leaked in English error/empty states: ${JSON.stringify(Object.fromEntries(hits), null, 2)}`);
});

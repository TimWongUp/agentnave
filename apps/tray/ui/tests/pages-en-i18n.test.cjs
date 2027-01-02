// Full-page English no-CJK rendering regression tests for Usage, Score/Picks, and Chat/Office.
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
  // Strip pseudo-classes like :not(...), :hover, :focus-visible, :checked, :disabled.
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
      selectionStart: 0, selectionEnd: 0, isContentEditable: false,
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
  after(...nodes) {
    if (!this.parentNode) return;
    const at = this.parentNode.childNodes.indexOf(this);
    this.parentNode.childNodes.splice(at + 1, 0, ...this.parentNode.take(nodes));
  }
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
      // Preserve child combinators simply by falling back to descendant matching.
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
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  scrollIntoView() {}
  scrollTo({ top = 0, left = 0 } = {}) { this.scrollTop = top; this.scrollLeft = left; }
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
  get scrollTopMax() { return 0; }
  pause() {}
  load() {}
  play() { return Promise.resolve(); }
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

function collectCjk(doc) {
  const hits = [];
  const check = (where, value) => {
    const s = String(value || "").trim();
    if (s && CJK_RE.test(s)) hits.push(`${where}: ${s.slice(0, 120)}`);
  };
  check("document.title", doc.title);
  const walk = (el) => {
    const tag = el.tagName.toLowerCase();
    const label = el.id ? `${tag}#${el.id}` : el.className ? `${tag}.${el.classes().join(".")}` : tag;
    if (tag === "script" || tag === "style") return;
    for (const child of el.childNodes) {
      if (child.nodeType === 3) check(`text(${label})`, child.nodeValue);
    }
    for (const attr of ["title", "placeholder", "aria-label", "data-tip", "alt"]) {
      if (el.hasAttribute(attr)) check(`${attr}(${label})`, el.getAttribute(attr));
    }
    for (const child of el.children) walk(child);
  };
  if (doc.body) walk(doc.body);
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

async function bootPage(htmlFile, { routes = {}, pathname = "/", hash = "", search = "", lang = "en", fetchHandler = null } = {}) {
  const html = read(htmlFile);
  const listeners = new Map();
  const storage = new Map();
  const doc = {
    made: 0, hidden: false, activeElement: null, nodeType: 9, title: "",
    currentScript: { src: `http://agentnave.localhost/${htmlFile}` },
    listeners: {},
  };
  doc.documentElement = parseHtml(html, doc);
  doc.documentElement.lang = lang;
  doc.head = doc.documentElement.querySelector("head");
  doc.body = doc.documentElement.querySelector("body") || doc.documentElement;
  const titleEl = doc.documentElement.querySelector("title");
  if (titleEl) doc.title = titleEl.textContent;
  Object.assign(doc, {
    createElement: (tag) => new El(tag, doc),
    createElementNS: (_ns, tag) => new El(tag, doc),
    createTextNode: (text) => new TextNode(text),
    createDocumentFragment: () => {
      const frag = new El("fragment", doc);
      frag.nodeType = 11;
      return frag;
    },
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
    origin: "http://agentnave.localhost", pathname, search, hash,
    href: `http://agentnave.localhost${pathname}${search}${hash}`,
  };
  const context = {
    document: doc,
    location,
    navigator: { language: lang === "en" ? "en-US" : "zh-CN", userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X)", clipboard: { writeText: async () => {} } },
    history: {
      replaceState: (_s, _t, url) => {
        if (typeof url === "string") {
          if (url.startsWith("#")) { location.hash = url; }
          else {
            const parsed = new URL(url, location.origin);
            location.pathname = parsed.pathname;
            location.search = parsed.search;
            location.hash = parsed.hash;
          }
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
    open() {},
    confirm: () => true,
    alert() {},
    fetch: async (url, options = {}) => {
      if (fetchHandler) {
        const res = await fetchHandler(url, options);
        if (res) return res;
      }
      const key = String(url).split("?")[0];
      const match = key in routes ? routes[key] : (String(url) in routes ? routes[String(url)] : undefined);
      if (match === undefined) return { ok: true, status: 200, json: async () => ({}) };
      if (typeof match === "function") {
        const out = await match(url, options);
        if (out && typeof out === "object" && "ok" in out && "json" in out) return out;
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
    routes,
    flush,
    $: (id) => doc.getElementById(id),
    setHash: async (next) => {
      location.hash = next;
      location.href = `${location.origin}${location.pathname}${location.search}${location.hash}`;
      context.dispatchEvent({ type: "hashchange" });
      await flush();
    },
  };
}

const NOW_ISO = new Date().toISOString();

test("Usage page renders zero CJK in English across populated, quota cooldown, empty, and error states", async () => {
  const usageData = {
    range: "7d",
    granularity: "day",
    scanning: false,
    has_data: true,
    totals: { total_tokens: 125000, input_tokens: 80000, output_tokens: 25000, cache_read_tokens: 15000, cache_write_tokens: 5000, cost_usd: 4.5, unpriced_tokens: 0, calls: 42 },
    previous: { total_tokens: 100000, cost_usd: 3.2, unpriced_tokens: 0, calls: 30 },
    buckets: [{ start: NOW_ISO, label: "Mon", total_tokens: 125000, input_tokens: 80000, output_tokens: 25000, cache_read_tokens: 15000, cache_write_tokens: 5000, cost_usd: 4.5, unpriced_tokens: 0, by_provider: { claude: { total_tokens: 125000, cost_usd: 4.5 } } }],
    providers: [{ key: "claude", name: "Claude Code", total_tokens: 125000, input_tokens: 80000, output_tokens: 25000, cache_read_tokens: 15000, cache_write_tokens: 5000, cost_usd: 4.5, unpriced_tokens: 0, calls: 42, models: [{ key: "claude-opus-5-5", total_tokens: 125000, cost_usd: 4.5 }] }],
    families: [{ key: "claude", total_tokens: 125000, cost_usd: 4.5, calls: 42 }],
    models: [{ key: "claude-opus-5-5", provider: "claude", total_tokens: 125000, cost_usd: 4.5, calls: 42 }],
    projects: [{ key: "demo", name: "Demo App", total_tokens: 125000, cost_usd: 4.5, calls: 42 }],
  };
  const quotaData = {
    accounts: [
      { provider: "claude", cli: "Claude Code", account: "default", name: "Claude", ok: true, windows: [{ label: "5h", used_pct: 40, reset_at: NOW_ISO }] },
      { provider: "grok", cli: "Grok", account: "default", name: "Grok", ok: false, error_code: "quota.grok_expired", error: "Grok 登录已过期" },
    ],
  };

  // Populated + quota cooldown error
  const populated = await bootPage("usage.html", {
    pathname: "/usage/",
    routes: { "/app/usage": usageData, "/app/usage/quota": quotaData, "/app/settings": { extensions: { score: true } } },
  });
  assert.ok(populated.doc.body.textContent.includes("Claude"), "usage page rendered populated data");
  assert.deepEqual(collectCjk(populated.doc), []);

  // Empty state
  const empty = await bootPage("usage.html", {
    pathname: "/usage/",
    routes: { "/app/usage": { range: "7d", granularity: "day", scanning: false, has_data: false, buckets: [], providers: [], models: [], families: [], projects: [] }, "/app/usage/quota": { accounts: [] } },
  });
  assert.deepEqual(collectCjk(empty.doc), []);

  // Fetch error state
  const errored = await bootPage("usage.html", {
    pathname: "/usage/",
    routes: { "/app/usage": { __error: true, status: 500, body: { code: "http.method_not_allowed" } }, "/app/usage/quota": { __error: true, status: 500 } },
  });
  assert.deepEqual(collectCjk(errored.doc), []);
});

test("Score and Picks views render zero CJK in English across empty, populated, and error states", async () => {
  const sampleTask = {
    id: "score-111111111111",
    title: "Candidate review batch",
    status: "finished",
    total: 2,
    scored: 2,
    rank_by: "quality",
    top_n: 5,
    created_at: NOW_ISO,
    updated_at: NOW_ISO,
    checks: [
      { key: "relevant", type: "yes_no", label: "Relevant" },
      { key: "quality", type: "score", label: "Quality", levels: [{ value: 0, label: "Low" }, { value: 1, label: "Good" }] },
    ],
    rule: { min_score: 0.5 },
  };
  const sampleDetail = {
    ...sampleTask,
    rows: [
      { id: "r1", verdict: "keep", status: "scored", score: 1, object: { kind: "text", text: "Strong candidate" }, answers: { relevant: { type: "yes_no", probability: 0.9 }, quality: { type: "score", score: 1, probabilities: { 0: 0.1, 1: 0.9 } } }, reasons: [] },
      { id: "r2", verdict: "drop", status: "scored", score: 0, object: { kind: "text", text: "Weak candidate" }, answers: { relevant: { type: "yes_no", probability: 0.2 }, quality: { type: "score", score: 0, probabilities: { 0: 0.9, 1: 0.1 } } }, reasons: ["quality < 0.5"] },
    ],
  };
  const picksData = {
    seats: [
      { id: "s1", role: "coder", kind: "task", status: "ok", chosen: { cli: "codex", model: "gpt-6.1-sol", instance: "default" }, candidates: [{ cli: "claude", model: "claude-opus-5-5", blocked: true, reason_code: "cooldown" }] },
    ],
    events: [
      { id: "e1", ts: NOW_ISO, role: "coder", kind: "task", status: "done", chosen: { cli: "codex", model: "gpt-6.1-sol" }, candidates: [] },
    ],
    t3: { detected: true, events: [{ id: "t1", ts: NOW_ISO, kind: "recommend", role: "coder", specialist: "Reviewer", target: "Mac" }] },
  };

  // Empty score state
  const emptyScore = await bootPage("score.html", {
    pathname: "/score/", hash: "#score",
    routes: { "/app/scores": { tasks: [] }, "/app/seat-picks": { seats: [], events: [] }, "/app/settings": { extensions: { score: true } } },
  });
  assert.deepEqual(collectCjk(emptyScore.doc), []);

  // Populated score state
  const populatedScore = await bootPage("score.html", {
    pathname: "/score/", hash: "#score",
    routes: { "/app/scores": { tasks: [sampleTask] }, "/app/scores/score-111111111111": sampleDetail, "/app/seat-picks": picksData, "/app/settings": { extensions: { score: true } } },
  });
  assert.deepEqual(collectCjk(populatedScore.doc), []);

  // Seat picks view (empty & populated)
  const emptyPicks = await bootPage("score.html", {
    pathname: "/score/", hash: "#picks",
    routes: { "/app/scores": { tasks: [] }, "/app/seat-picks": { seats: [], events: [] }, "/app/settings": { extensions: { score: false } } },
  });
  assert.deepEqual(collectCjk(emptyPicks.doc), []);

  const populatedPicks = await bootPage("score.html", {
    pathname: "/score/", hash: "#picks",
    routes: { "/app/scores": { tasks: [sampleTask] }, "/app/seat-picks": picksData, "/app/settings": { extensions: { score: true } } },
  });
  assert.deepEqual(collectCjk(populatedPicks.doc), []);

  // Error state
  const erroredScore = await bootPage("score.html", {
    pathname: "/score/", hash: "#score",
    routes: { "/app/scores": { __error: true, status: 500 }, "/app/seat-picks": { __error: true, status: 500 } },
  });
  assert.deepEqual(collectCjk(erroredScore.doc), []);
});

test("Chat / Office view renders zero CJK in English across empty, populated, drawer, and error states", async () => {
  const activeChat = {
    group: "demo",
    host: "claude",
    app: null,
    label: "Claude Code",
    title: "Login rework",
    display_title: "Login rework",
    project: "demo",
    status: "running",
    color: 0,
    updated: NOW_ISO,
    desks: [
      {
        key: "thread:a", kind: "task", provider: "codex", model: "gpt-6.1-sol",
        identity: { key: "a", provider: "codex", cli: "Codex", model: "gpt-6.1-sol", model_short: "gpt-6.1-sol", model_source: "native", role: "", ordinal: 1, numbered: false, handle: "@gpt-6.1-sol·Codex", handle_short: "@gpt-6.1-sol·Codex" },
        status: "running", activities: [{ kind: "private", status: "running" }],
        last_active: NOW_ISO, last_prompted: NOW_ISO, task: { title: "Fix timeout", result: null },
      },
    ],
    rooms: [
      {
        id: "r1", title: "API design", status: "running", last_active: NOW_ISO,
        round: { number: 1, order: "parallel", status: "running" },
        seats: [{ seat: "s0", desk: "thread:a", identity: { key: "a", provider: "codex", cli: "Codex", model: "gpt-6.1-sol", model_short: "gpt-6.1-sol", model_source: "native", role: "", ordinal: 1, numbered: false, handle: "@gpt-6.1-sol·Codex", handle_short: "@gpt-6.1-sol·Codex" } }],
      },
    ],
    messages: [
      {
        id: "m1", kind: "instruction", at: NOW_ISO, text: "Please check login timeout",
        speaker: { role: "boss", label: "Claude Code" },
        thread: { kind: "private", id: "thread:a" },
        to: [{ desk: "thread:a", identity: { key: "a", provider: "codex", cli: "Codex", model: "gpt-6.1-sol", model_short: "gpt-6.1-sol", model_source: "native", role: "", ordinal: 1, numbered: false, handle: "@gpt-6.1-sol·Codex", handle_short: "@gpt-6.1-sol·Codex" } }],
      },
      {
        id: "m2", kind: "steer", at: NOW_ISO, text: "Also add a regression test",
        speaker: { role: "boss", label: "Claude Code" },
        thread: { kind: "private", id: "thread:a" },
        to: [{ desk: "thread:a", identity: { key: "a", provider: "codex", cli: "Codex", model: "gpt-6.1-sol", model_short: "gpt-6.1-sol", model_source: "native", role: "", ordinal: 1, numbered: false, handle: "@gpt-6.1-sol·Codex", handle_short: "@gpt-6.1-sol·Codex" } }],
      },
      {
        id: "m3", kind: "forward", at: NOW_ISO, text: "Sharing timeout analysis with the room",
        speaker: { role: "boss", label: "Claude Code" },
        thread: { kind: "room", id: "r1" },
        to: [],
      },
      {
        id: "m4", kind: "reply", at: NOW_ISO, text: "Investigating retry logic", status: "running",
        speaker: { role: "member", desk: "thread:a", identity: { key: "a", provider: "codex", cli: "Codex", model: "gpt-6.1-sol", model_short: "gpt-6.1-sol", model_source: "native", role: "", ordinal: 1, numbered: false, handle: "@gpt-6.1-sol·Codex", handle_short: "@gpt-6.1-sol·Codex" } },
        thread: { kind: "room", id: "r1" },
        to: [],
      },
    ],
    optimized: { count: 0, desks: [] },
  };
  const commonRoutes = {
    "/app/settings": { extensions: { score: true, specialists: true, memory_dream: true, voice: false } },
    "/app/preferences": { language: "en", resolved_language: "en", onboarding_done: true, onboarding: { done: true, step: "done" } },
    "/app/status": { version: "1.22.1", update: { state: "none" }, service: { version: "1.22.1" } },
    "/app/provider-health": { providers: { claude: { state: "cooldown", code: "quota", until: new Date(Date.now() + 3600e3).toISOString() } } },
    "/app/voice/player": { state: "idle", jobs: [] },
    "/app/hosts": { hosts: [], service: { installed: true, version: "1.22.1" } },
  };

  // Empty state (no workspaces)
  const emptyOffice = await bootPage("chat.html", {
    pathname: "/chat/",
    routes: { ...commonRoutes, "/app/chats": { groups: [], projects: [] } },
  });
  assert.deepEqual(collectCjk(emptyOffice.doc), []);

  // Missing workspace state
  const missingOffice = await bootPage("chat.html", {
    pathname: "/chat/nonexistent",
    routes: { ...commonRoutes, "/app/chats": { groups: [activeChat], projects: [] }, "/app/chats/nonexistent": { __error: true, status: 404 } },
  });
  assert.deepEqual(collectCjk(missingOffice.doc), []);

  // Populated office view
  const populatedOffice = await bootPage("chat.html", {
    pathname: "/chat/demo",
    routes: { ...commonRoutes, "/app/chats": { groups: [activeChat], projects: [{ key: "demo", name: "demo", groups: ["demo"] }] }, "/app/chats/demo": activeChat },
  });
  assert.ok(populatedOffice.doc.body.textContent.includes("Login rework"), "office rendered active workspace");
  assert.deepEqual(collectCjk(populatedOffice.doc), []);
  // Also open the conversation drawer to render message timeline & controls.
  const deskBtn = populatedOffice.doc.querySelector(".desk");
  assert.ok(deskBtn, "office rendered at least one desk button");
  deskBtn.click();
  await populatedOffice.flush();
  assert.deepEqual(collectCjk(populatedOffice.doc), []);
  assert.equal(populatedOffice.$("drawer").hidden, false, "conversation drawer opened");

  // Connection error banner state
  const erroredOffice = await bootPage("chat.html", {
    pathname: "/chat/demo",
    routes: { ...commonRoutes, "/app/chats": { __error: true, status: 500 }, "/app/chats/demo": { __error: true, status: 500 } },
  });
  assert.deepEqual(collectCjk(erroredOffice.doc), []);
});

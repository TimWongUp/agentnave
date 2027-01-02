const { readFileSync } = require("node:fs");
const vm = require("node:vm");

// A DOM just deep enough to click through a page: elements, attributes, bubbling events and
// selectors made of tags, classes, [attributes] and descendants.
function createDocument() {
  class Element {
    constructor(tag) {
      Object.assign(this, { tagName: tag.toUpperCase(), childNodes: [], attributes: {}, listeners: {}, parentNode: null, className: "", value: "", checked: false, disabled: false, hidden: false, open: false });
      this.style = { cssText: "", setProperty() {}, removeProperty() {} };
      const names = () => this.className.split(/\s+/).filter(Boolean);
      this.classList = {
        contains: (name) => names().includes(name),
        add: (...add) => { this.className = [...new Set([...names(), ...add])].join(" "); },
        remove: (...gone) => { this.className = names().filter((name) => !gone.includes(name)).join(" "); },
        toggle: (name, on = !names().includes(name)) => { this.classList[on ? "add" : "remove"](name); return on; },
      };
      const attr = (key) => `data-${key.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`;
      this.dataset = new Proxy({}, {
        get: (_, key) => this.attributes[attr(key)],
        set: (_, key, value) => { this.attributes[attr(key)] = String(value); return true; },
        deleteProperty: (_, key) => { delete this.attributes[attr(key)]; return true; },
      });
    }
    get children() { return this.childNodes.filter((node) => node instanceof Element); }
    get firstChild() { return this.children[0]; }
    get firstElementChild() { return this.children[0] || null; }
    get lastChild() { return this.children.at(-1); }
    get textContent() { return this.childNodes.map((node) => (node instanceof Element ? node.textContent : node.text)).join(""); }
    set textContent(text) { this.replaceChildren(String(text)); }
    setAttribute(key, value) {
      this.attributes[key] = String(value);
      if (key === "class") this.className = String(value);
      if (key === "value") this.value = String(value);
      if (["hidden", "disabled", "checked"].includes(key)) this[key] = true;
    }
    getAttribute(key) { return this.attributes[key] ?? null; }
    hasAttribute(key) { return key in this.attributes; }
    removeAttribute(key) { delete this.attributes[key]; }
    toggleAttribute(key, on) { if (on) this.setAttribute(key, ""); else this.removeAttribute(key); }
    adopt(node) {
      if (!(node instanceof Element)) return { text: String(node.text ?? node) };
      node.remove();
      node.parentNode = this;
      return node;
    }
    append(...nodes) { const added = nodes.map((node) => this.adopt(node)); this.childNodes.push(...added); } // one that was here already goes to the end
    appendChild(node) { this.append(node); return node; }
    prepend(...nodes) { const added = nodes.map((node) => this.adopt(node)); this.childNodes.unshift(...added); }
    insertBefore(node, before) {
      const child = this.adopt(node);
      const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
      this.childNodes.splice(at, 0, child);
      return node;
    }
    after(...nodes) { const added = nodes.map((node) => this.parentNode.adopt(node)), all = this.parentNode.childNodes; all.splice(all.indexOf(this) + 1, 0, ...added); }
    replaceChildren(...nodes) {
      for (const node of this.children) node.parentNode = null;
      this.childNodes = [];
      this.append(...nodes);
    }
    remove() {
      if (!this.parentNode) return;
      this.parentNode.childNodes = this.parentNode.childNodes.filter((node) => node !== this);
      this.parentNode = null;
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    emit(type, props = {}) {
      const event = { type, target: this, button: 0, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...props };
      for (let node = this; node; node = node.parentNode) for (const fn of node.listeners[type] || []) fn(event);
      return event;
    }
    click() { if (!this.disabled) this.emit("click"); }
    type(value) { this.value = value; this.selectionStart = value.length; this.emit("input"); }
    check(on = true) { this.checked = on; this.emit("change"); }
    setSelectionRange(start) { this.selectionStart = start; }
    focus() {}
    scrollIntoView() {}
    showModal() { this.open = true; }
    close() { this.open = false; }
    matches(selector) {
      return selector.split(",").some((part) => {
        const steps = part.trim().split(/\s+/);
        const one = (node, whole) => {
          const step = whole.replace(/:not\(([^)]*)\)/g, "");
          for (const [, other] of whole.matchAll(/:not\(([^)]*)\)/g)) if (one(node, other)) return false;
          const tag = /^[a-z][a-z0-9]*/i.exec(step)?.[0];
          if (tag && node.tagName !== tag.toUpperCase()) return false;
          for (const [, name] of step.replace(/\[[^\]]*\]/g, "").matchAll(/\.([\w-]+)/g)) if (!node.classList.contains(name)) return false;
          for (const [, name, value] of step.matchAll(/\[([\w-]+)(?:="?([^"\]]*)"?)?\]/g))
            if (!(node.hasAttribute(name) || (name === "hidden" && node.hidden)) || (value !== undefined && node.getAttribute(name) !== value)) return false;
          return true;
        };
        if (!one(this, steps.pop())) return false;
        for (let node = this.parentNode; node && steps.length; node = node.parentNode) if (one(node, steps.at(-1))) steps.pop();
        return !steps.length;
      });
    }
    querySelectorAll(selector) {
      return this.children.flatMap((child) => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    closest(selector) { return this.matches(selector) ? this : this.parentNode?.closest(selector) || null; }
  }

  const html = new Element("html");
  html.lang = "zh";
  const body = new Element("body");
  html.append(body);
  const listeners = {};
  return {
    documentElement: html,
    body,
    createElement: (tag) => new Element(tag),
    createElementNS: (_, tag) => new Element(tag),
    createTextNode: (text) => ({ text: String(text) }),
    getElementById: (id) => html.querySelector(`[id="${id}"]`),
    querySelector: (selector) => html.querySelector(selector),
    querySelectorAll: (selector) => html.querySelectorAll(selector),
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    hasFocus: () => true,
  };
}

// A page with the real common.js and the given routes. `routes[path]` is the answer (or a function of
// the posted body); a thrown { status, error } is the server refusing.
function createPage(routes, extra = {}) {
  const document = createDocument();
  const requests = [], copied = [];
  const context = vm.createContext({
    document, URL, URLSearchParams, TextEncoder, structuredClone, setTimeout, clearTimeout,
    setInterval() {}, getSelection: () => "",
    localStorage: { getItem: () => null, setItem() {} },
    navigator: { clipboard: { writeText: async (text) => { copied.push(text); } }, userAgent: "Mac OS X" },
    location: { href: "agentnave://app/chat/", search: "", pathname: "/chat/", hash: "", protocol: "agentnave:", hostname: "app" },
    window: { ANAppearance: { applyTheme() {}, themeSwitch: () => "", reducedMotion: { matches: true } }, addEventListener() {} },
    fetch: async (url, options = {}) => {
      const method = options.method || "GET";
      const body = options.body ? JSON.parse(options.body) : undefined;
      const key = url in routes ? url : url.split("?")[0];
      if (url.startsWith("/app/bots") || url.startsWith("/app/chats")) requests.push({ method, url, body, action: options.headers?.["X-AgentNave-Action"] });
      if (!(key in routes)) return { ok: false, status: 404, json: async () => ({}) };
      try {
        const route = routes[key];
        const value = structuredClone(typeof route === "function" ? route(body, url) : route);
        return { ok: true, status: 200, json: async () => value };
      } catch (refusal) {
        return { ok: false, status: refusal.status, json: async () => ({ error: refusal.error }) };
      }
    },
    ...extra,
  });
  const load = (file) => vm.runInContext(readFileSync(`${__dirname}/../../${file}`, "utf8"), context);
  load("common.js");
  load("i18n-codes.js");
  context.AN = context.window.AN;
  const add = (tag, attrs = {}, parent = document.body) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    parent.append(node);
    return node;
  };
  const posts = (path) => requests.filter((request) => request.method === "POST" && (!path || request.url === path));
  return { context, document, requests, posts, copied, load, add, run: (code) => vm.runInContext(code, context) };
}

// Lets the page's pending requests and renders finish.
async function settle() {
  for (let i = 0; i < 30; i++) await new Promise((resolve) => setImmediate(resolve));
}

module.exports = { createPage, settle };

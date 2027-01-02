"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const UI_DIR = path.join(__dirname, "..");

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    nodeType: 1,
    className: "",
    dataset: {},
    attrs: {},
    listeners: {},
    children: [],
    value: "",
    disabled: false,
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "value" && this.tagName === "INPUT") this.value = String(v);
    },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...kids) { this.children = []; for (const c of kids) if (c != null) this.children.push(c); },
    get textContent() {
      return this.children.map((c) => (typeof c === "string" ? c : c.nodeType === 3 ? c.data : c.textContent)).join("");
    },
  };
  return node;
}

function walk(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (pred(node)) out.push(node);
  for (const child of node.children || []) walk(child, pred, out);
  return out;
}

function createHarness({ lang = "zh", initialDoc = null } = {}) {
  let stateDoc = initialDoc || { version: 1, default_profile: null, profiles: {} };
  const calls = [];
  const mount = makeNode("div");
  mount.id = "acp-profiles-section";
  const domListeners = {};

  const document = {
    getElementById(id) { return id === "acp-profiles-section" ? mount : null; },
    createElement(tag) { return makeNode(tag); },
    createTextNode(data) { return { nodeType: 3, data: String(data) }; },
    addEventListener(type, fn) { (domListeners[type] ||= []).push(fn); },
  };

  const el = (tag, attrs, ...children) => {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        if (val == null) continue;
        if (key === "className" || key === "class") node.className = val;
        else if (key === "dataset") Object.assign(node.dataset, val);
        else if (key.startsWith("on") && typeof val === "function") node.addEventListener(key.slice(2).toLowerCase(), val);
        else if (typeof val === "boolean") {
          if (val) node.setAttribute(key, "");
          if (key === "disabled") node.disabled = val;
        } else node.setAttribute(key, val);
      }
    }
    for (const child of children.flat(Infinity)) {
      if (child == null || child === false) continue;
      node.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(child) : child);
    }
    return node;
  };

  const fetch = async (url, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    calls.push({ method, url, body: options.body ? JSON.parse(options.body) : null });
    if (method === "PUT") {
      const payload = JSON.parse(options.body);
      stateDoc = payload.document || payload;
    } else if (method === "POST" && url === "/api/acp-profiles/delete") {
      const payload = JSON.parse(options.body);
      delete stateDoc.profiles[payload.id];
      if (stateDoc.default_profile === payload.id) stateDoc.default_profile = null;
    } else if (method === "DELETE") {
      const id = decodeURIComponent(url.slice("/api/acp-profiles/".length));
      delete stateDoc.profiles[id];
      if (stateDoc.default_profile === id) stateDoc.default_profile = null;
    }
    const detected = Object.fromEntries(
      Object.keys(stateDoc.profiles || {}).map((id) => [id, { installed: true, path: `/usr/bin/${id}` }]),
    );
    return {
      ok: true,
      status: 200,
      async text() { return JSON.stringify({ document: stateDoc, detected, error: null }); },
    };
  };

  const AN = {
    L: (zh, en) => (lang === "en" ? en : zh),
    settings: { $: (id) => document.getElementById(id), el },
  };
  const ctx = vm.createContext({ AN, document, fetch, console, encodeURIComponent });
  const src = fs.readFileSync(path.join(UI_DIR, "acp-profiles.js"), "utf8").replace(/\r\n/g, "\n");
  vm.runInContext(src, ctx, { filename: "acp-profiles.js" });
  return { AN, mount, calls, domListeners };
}

test("template prefill populates textarea values and submits cleanly", async () => {
  const { AN, mount, calls } = createHarness({ lang: "zh" });
  await AN.acpProfiles.refresh();

  // Click "Goose ACP" template button directly from empty state.
  const gooseBtn = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "Goose ACP")[0];
  assert.ok(gooseBtn, "expected Goose ACP template button");
  gooseBtn.listeners.click[0]();

  const inputs = walk(mount, (n) => n.tagName === "INPUT");
  const textareas = walk(mount, (n) => n.tagName === "TEXTAREA");
  assert.equal(inputs[0].value, "goose");
  assert.equal(inputs[1].value, "Goose ACP");
  assert.equal(textareas[0].value, "goose\nacp");
  assert.equal(textareas[0].textContent, "goose\nacp");

  // Submit form and verify PUT payload.
  const form = walk(mount, (n) => n.tagName === "FORM")[0];
  form.listeners.submit[0]({ preventDefault() {} });
  await new Promise((r) => setImmediate(r));

  const put = calls.find((c) => c.method === "PUT" && c.url === "/api/acp-profiles");
  assert.ok(put, "expected PUT /api/acp-profiles");
  assert.deepEqual(put.body.document.profiles.goose.command, ["goose", "acp"]);
  assert.equal(put.body.document.default_profile, "goose");
});

test("edit refills textarea values, validates errors, and delete removes profile", async () => {
  const { AN, mount, calls } = createHarness({
    lang: "en",
    initialDoc: {
      version: 1,
      default_profile: "goose",
      profiles: {
        goose: {
          label: "Goose ACP",
          command: ["goose", "acp"],
          env: { GOOSE_MODE: "auto" },
          resume_method: "session/load",
          models: ["claude-sonnet-4-5"],
        },
      },
    },
  });
  await AN.acpProfiles.refresh();

  // Bilingual English check.
  assert.ok(mount.textContent.includes("Custom ACP CLIs"));
  assert.ok(mount.textContent.includes("OpenCode is built-in"));

  // Click Edit and check textarea refill for command, env, models.
  const editBtn = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "Edit")[0];
  assert.ok(editBtn);
  editBtn.listeners.click[0]();

  const textareas = walk(mount, (n) => n.tagName === "TEXTAREA");
  assert.equal(textareas[0].value, "goose\nacp");
  assert.equal(textareas[1].value, "GOOSE_MODE=auto");
  assert.equal(textareas[2].value, "claude-sonnet-4-5");

  // Trigger validation error with bad env line.
  textareas[1].listeners.input[0]({ target: { value: "INVALID_ENV_LINE" } });
  const form = walk(mount, (n) => n.tagName === "FORM")[0];
  form.listeners.submit[0]({ preventDefault() {} });
  const alert = walk(mount, (n) => n.attrs?.role === "alert")[0];
  assert.ok(alert && alert.textContent.includes("KEY=VALUE"));

  // Click Delete and verify DELETE call.
  const delBtn = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "Delete")[0];
  delBtn.listeners.click[0]();
  await new Promise((r) => setImmediate(r));
  assert.ok(calls.some((c) => c.method === "POST" && c.url === "/api/acp-profiles/delete" && c.body.id === "goose"));
  assert.equal(AN.acpProfiles.getProfiles().length, 0);
});

test("duplicate id rejected in add mode and multiline env preserved cleanly", async () => {
  const { AN, mount, calls } = createHarness({
    lang: "zh",
    initialDoc: {
      version: 1,
      default_profile: "goose",
      profiles: {
        goose: {
          label: "My Goose",
          command: ["goose", "acp"],
          env: { CERT: "LINE1\nLINE2" },
        },
      },
    },
  });
  await AN.acpProfiles.refresh();

  // Adding a profile with an existing ID must be rejected instead of overwriting.
  const addBtn = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "添加 ACP CLI")[0];
  addBtn.listeners.click[0]();
  const gooseTpl = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "Goose ACP")[0];
  gooseTpl.listeners.click[0]();
  const form = walk(mount, (n) => n.tagName === "FORM")[0];
  form.listeners.submit[0]({ preventDefault() {} });
  const alert = walk(mount, (n) => n.attrs?.role === "alert")[0];
  assert.ok(alert && alert.textContent.includes("已存在"));
  assert.equal(calls.filter((c) => c.method === "PUT").length, 0);

  // Editing a profile with multiline env serializes as JSON and roundtrips cleanly.
  const editBtn = walk(mount, (n) => n.tagName === "BUTTON" && n.textContent === "编辑")[0];
  editBtn.listeners.click[0]();
  const textareas = walk(mount, (n) => n.tagName === "TEXTAREA");
  assert.ok(textareas[1].value.trim().startsWith("{"));
  const editForm = walk(mount, (n) => n.tagName === "FORM")[0];
  editForm.listeners.submit[0]({ preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  const put = calls.find((c) => c.method === "PUT");
  assert.ok(put);
  assert.equal(put.body.document.profiles.goose.env.CERT, "LINE1\nLINE2");
});

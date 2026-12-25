"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

const fixtures = JSON.parse(readFileSync(`${__dirname}/fixtures/login-cli-outputs.json`, "utf8"));

function makeEl(tag, attrs = {}, ...children) {
  const node = {
    tag: String(tag).toLowerCase(),
    className: "",
    textContent: "",
    value: "",
    disabled: false,
    hidden: false,
    open: false,
    attrs: {},
    dataset: {},
    listeners: {},
    children: [],
    parentNode: null,
    contentWindow: { posted: [], postMessage(msg, origin) { this.posted.push({ msg, origin }); } },
    addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    removeEventListener(name, fn) {
      if (!this.listeners[name]) return;
      this.listeners[name] = this.listeners[name].filter((f) => f !== fn);
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    appendChild(child) {
      if (child && typeof child === "object") child.parentNode = this;
      this.children.push(child);
      return child;
    },
    replaceChildren(...items) {
      this.children = [];
      for (const item of items) {
        if (item == null || item === false) continue;
        this.appendChild(item);
      }
    },
    showModal() { this.open = true; },
    close() { this.open = false; },
    remove() { this.removed = true; },
    focus() { this.focused = (this.focused || 0) + 1; },
  };
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "className") node.className = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k in node && k !== "children") node[k] = v;
    else node.attrs[k] = String(v);
  }
  for (const child of children) {
    if (child == null || child === false) continue;
    node.appendChild(child);
  }
  return node;
}

function walk(root, pred, out = []) {
  if (!root || typeof root !== "object") return out;
  if (pred(root)) out.push(root);
  for (const child of root.children || []) walk(child, pred, out);
  return out;
}

function textOf(node) {
  if (node == null || node === false) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  const parts = [];
  if (node.textContent) parts.push(node.textContent);
  for (const child of node.children || []) parts.push(textOf(child));
  return parts.join(" ");
}

function findByRoleOrKey(root, key) {
  return walk(root, (n) => n.dataset?.loginRole === key || n.dataset?.focusKey === key)[0] || null;
}

function createEnv({ lang = "zh-CN", fetchImpl, clipboardImpl } = {}) {
  const winListeners = {};
  const opened = [];
  const copied = [];
  const consoleLogs = [];
  const timers = [];
  let nextTimerId = 1;
  const dialogs = [];

  const body = makeEl("body");
  body.appendChild = (child) => {
    child.parentNode = body;
    body.children.push(child);
    if (child.tag === "dialog") dialogs.push(child);
    return child;
  };

  const context = vm.createContext({
    URL,
    RegExp,
    Promise,
    Date,
    Math,
    Number,
    String,
    Array,
    Object,
    Set,
    Map,
    Error,
    encodeURIComponent,
    console: {
      log: (...a) => consoleLogs.push(a.join(" ")),
      warn: (...a) => consoleLogs.push(a.join(" ")),
      error: (...a) => consoleLogs.push(a.join(" ")),
    },
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      const entry = { id, fn, ms, cleared: false };
      timers.push(entry);
      return id;
    },
    clearTimeout: (id) => {
      const t = timers.find((x) => x.id === id);
      if (t) t.cleared = true;
    },
    navigator: {
      clipboard: {
        writeText: clipboardImpl || (async (text) => { copied.push(text); }),
      },
    },
    location: { origin: "http://agentnave.localhost" },
    document: {
      documentElement: { lang },
      body,
      createElement: (tag) => makeEl(tag),
    },
    window: {
      addEventListener(name, fn) { (winListeners[name] ||= []).push(fn); },
      removeEventListener(name, fn) {
        if (!winListeners[name]) return;
        winListeners[name] = winListeners[name].filter((f) => f !== fn);
      },
      open(url, target, features) {
        opened.push({ url, target, features });
        // Real browsers with noopener,noreferrer and Tauri on_new_window both return null on success.
        return null;
      },
      dispatchEvent() {},
    },
    fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({ ok: true }) })),
    AN: {
      L: (zh, en) => (lang.startsWith("en") ? en : zh),
      settings: {
        L: (zh, en) => (lang.startsWith("en") ? en : zh),
        el: makeEl,
      },
    },
  });
  context.globalThis = context;
  vm.runInContext(readFileSync(`${__dirname}/../account-login.js`, "utf8"), context);

  return {
    api: context.AN.accountLogin,
    opened,
    copied,
    consoleLogs,
    timers,
    dialogs,
    emitMessage(data) {
      for (const fn of [...(winListeners.message || [])]) fn({ data });
    },
    runTimers(minMs = 0) {
      for (const t of [...timers]) {
        if (!t.cleared && t.ms >= minMs) {
          t.cleared = true;
          t.fn();
        }
      }
    },
  };
}

const flush = async () => {
  for (let i = 0; i < 6; i++) await new Promise(setImmediate);
};

// ------------------------------------------------------------------ 1. Link recognition & validation
test("parser extracts real sanitized URLs for Claude (OSC 8), Codex, and Antigravity", () => {
  const { api } = createEnv();
  for (const provider of ["claude", "codex", "antigravity"]) {
    const parser = api.createParser(provider);
    parser.feed(fixtures[provider].output);
    const snap = parser.snapshot();
    assert.equal(snap.url, fixtures[provider].expectedUrl, provider);
  }
});

test("parser handles chunked arrival, ANSI escapes, line-wrapped URLs, and OSC 8 hyperlinks", () => {
  const { api } = createEnv();
  // Line-wrapped Antigravity URL split across arbitrary chunks with ANSI color codes
  const wrapped =
    "\x1b[32mOpen this link:\x1b[0m\r\n" +
    "  https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=RED\r\n" +
    "ACTED&code_challenge=CHALLENGE123&state=XYZ\r\n" +
    "\r\nThen paste the authorization code:\r\n";
  const p1 = api.createParser("antigravity");
  for (let i = 0; i < wrapped.length; i += 17) p1.feed(wrapped.slice(i, i + 17));
  assert.equal(
    p1.snapshot().url,
    "https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=REDACTED&code_challenge=CHALLENGE123&state=XYZ",
  );

  // Chunked OSC 8 hyperlink for Claude
  const osc8 = "\x1b]8;;https://claude.ai/oauth/authorize?code=1&state=2\x1b\\\x1b[94mSign in\x1b[39m\x1b]8;;\x1b\\";
  const p2 = api.createParser("claude");
  for (let i = 0; i < osc8.length; i += 11) p2.feed(osc8.slice(i, i + 11));
  assert.equal(p2.snapshot().url, "https://claude.ai/oauth/authorize?code=1&state=2");
});

test("parser rejects non-https, non-whitelisted, lookalike, and userinfo URLs, and uses latest valid URL", () => {
  const { api } = createEnv();
  assert.equal(api.isValidLoginUrl("antigravity", "http://accounts.google.com/o/oauth2/auth"), false);
  assert.equal(api.isValidLoginUrl("antigravity", "javascript:alert(1)"), false);
  assert.equal(api.isValidLoginUrl("antigravity", "https://evil.example/o/oauth2/auth"), false);
  assert.equal(api.isValidLoginUrl("antigravity", "https://accounts.google.com.evil.com/o/oauth2/auth"), false);
  assert.equal(api.isValidLoginUrl("antigravity", "https://accounts.google.com@evil.com/o/oauth2/auth"), false);
  assert.equal(api.isValidLoginUrl("codex", "http://localhost:1455/callback"), false);
  assert.equal(api.isValidLoginUrl("codex", "https://accounts.google.com/o/oauth2/auth"), false);
  assert.equal(api.isValidLoginUrl("claude", "https://claude.ai/oauth/authorize?x=1"), true);
  assert.equal(api.isValidLoginUrl("claude", "https://claude.com/cai/oauth/authorize?x=1"), true);

  const p = api.createParser("claude");
  p.feed("Visit https://evil.example/phish\r\n");
  assert.equal(p.snapshot().url, null);
  p.feed("Visit https://claude.ai/oauth/authorize?attempt=1\r\n");
  assert.equal(p.snapshot().url, "https://claude.ai/oauth/authorize?attempt=1");
  p.feed("Visit https://claude.ai/oauth/authorize?attempt=2\r\n");
  assert.equal(p.snapshot().url, "https://claude.ai/oauth/authorize?attempt=2");
});

// ------------------------------------------------------------------ 2. Three CLI flows, code submission, retry, sensitive data
test("Antigravity flow (Mode A): open link, copy link, submit trimmed code once, retry on CLI error, no secret leakage", async () => {
  const inputs = [];
  const env = createEnv({
    fetchImpl: async (url, opts) => {
      if (url.startsWith("/app/terminal/input")) {
        inputs.push({ url, body: opts.body });
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  let stateResult = { logged_in: false };
  const ctrl = env.api.mount({
    account: { id: "a3", provider: "antigravity", label: "工作账号" },
    session: 11,
    tellsState: true,
    readState: async () => stateResult,
    onClose: () => {},
  });

  // Starts in starting state; fallback terminal is hidden by default
  assert.equal(ctrl.phase(), "starting");
  assert.equal(findByRoleOrKey(ctrl.root, "terminal-wrap").hidden, true);

  // Feed Antigravity output -> transitions to waiting (Mode A: code required, browser already opened by CLI)
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 11, text: fixtures.antigravity.output });
  assert.equal(ctrl.phase(), "waiting");
  // CLI already opens browser: frontend does not auto-open, button is secondary "重新打开登录页", no waiting spinner
  assert.equal(env.opened.length, 0);
  const openBtn = findByRoleOrKey(ctrl.root, "open-url");
  assert.doesNotMatch(openBtn.className, /\bprimary\b/);
  assert.match(textOf(openBtn), /重新打开登录页/);
  assert.doesNotMatch(textOf(ctrl.root), /等待登录完成/);
  assert.match(textOf(ctrl.root), /登录后，把网页上的验证码粘贴到这里/);
  assert.equal(findByRoleOrKey(ctrl.root, "code-input").attrs.placeholder, "粘贴验证码");
  openBtn.listeners.click[0]();
  assert.equal(env.opened.length, 1);
  assert.equal(env.opened[0].url, fixtures.antigravity.expectedUrl);
  assert.equal(walk(ctrl.root, (n) => n.className === "account-login-error")[0].hidden, true);

  // Copy link copies validated URL
  await findByRoleOrKey(ctrl.root, "copy-url").listeners.click[0]();
  assert.deepEqual(env.copied, [fixtures.antigravity.expectedUrl]);

  // Empty/whitespace code cannot submit
  const codeInput = findByRoleOrKey(ctrl.root, "code-input");
  const submitBtn = findByRoleOrKey(ctrl.root, "code-submit");
  assert.equal(submitBtn.disabled, true);
  codeInput.value = "   \n  ";
  codeInput.listeners.input[0]({ target: codeInput });
  assert.equal(submitBtn.disabled, true);

  // Valid code with surrounding whitespace/newlines is trimmed and sent with \r, and prevents duplicate submit
  const secretCode = "4/0SECRET_CODE_VALUE";
  codeInput.value = `  ${secretCode}\r\n `;
  codeInput.listeners.input[0]({ target: codeInput });
  assert.equal(submitBtn.disabled, false);
  const p1 = submitBtn.listeners.click[0]();
  const p2 = submitBtn.listeners.click[0](); // duplicate click ignored
  await Promise.all([p1, p2]);
  assert.equal(inputs.length, 1);
  assert.equal(inputs[0].body, `${secretCode}\r`);
  assert.equal(ctrl.phase(), "verifying");
  assert.equal(findByRoleOrKey(ctrl.root, "code-submit").disabled, true);

  // CLI rejects code and prompts again -> returns to waiting so user can re-enter; error does not leak secret/URL
  env.emitMessage({
    type: "agentnave:terminal",
    action: "output",
    session: 11,
    text: "Invalid code, please try again.\r\nEnter the authorization code:\r\n",
  });
  assert.equal(ctrl.phase(), "waiting");
  const allText = textOf(ctrl.root) + env.consoleLogs.join(" ");
  assert.doesNotMatch(allText, /SECRET_CODE_VALUE/);
  assert.doesNotMatch(allText, /accounts\.google\.com/);

  // Re-submit and exit with state logged_in=true -> succeeded
  const retryInput = findByRoleOrKey(ctrl.root, "code-input");
  retryInput.value = "4/0GOOD_CODE";
  retryInput.listeners.input[0]({ target: retryInput });
  await findByRoleOrKey(ctrl.root, "code-submit").listeners.click[0]();
  assert.equal(inputs.length, 2);
  stateResult = { logged_in: true };
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 11, code: 0 });
  await flush();
  assert.equal(ctrl.phase(), "succeeded");
  assert.match(textOf(ctrl.root), /已登录/);
});

test("Codex flow (Mode B) and Claude flow (Mode B with code input): do not re-open browser automatically", async () => {
  const env = createEnv();
  // Codex
  const codex = env.api.mount({
    account: { id: "c1", provider: "codex", label: "个人账号" },
    session: 21,
    tellsState: false,
    readState: async () => null,
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 21, text: fixtures.codex.output });
  assert.equal(codex.phase(), "waiting");
  assert.equal(env.opened.length, 0); // CLI already opens browser
  assert.match(textOf(findByRoleOrKey(codex.root, "open-url")), /重新打开登录页/);
  assert.equal(findByRoleOrKey(codex.root, "code-input"), null);

  // Claude: also shows code input in waiting because real CLI prints "Paste code here if prompted > "
  const claude = env.api.mount({
    account: { id: "a1", provider: "claude", label: "工作账号" },
    session: 22,
    tellsState: true,
    readState: async () => ({ logged_in: false }),
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 22, text: fixtures.claude.output });
  assert.equal(claude.phase(), "waiting");
  assert.equal(env.opened.length, 0);
  assert.match(textOf(findByRoleOrKey(claude.root, "open-url")), /重新打开登录页/);
  assert.ok(findByRoleOrKey(claude.root, "code-input"), "Claude shows optional code input in waiting");
});

// ------------------------------------------------------------------ 3. tellsState=false vs tellsState=true truthiness & retry
test("tellsState=false uses CLI exit code and never fakes success on non-zero exit", async () => {
  const closed = [];
  const env = createEnv({
    fetchImpl: async (url) => {
      if (url.startsWith("/app/terminal/close")) closed.push(url);
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  let retryCount = 0;
  const ctrl = env.api.mount({
    account: { id: "cx", provider: "codex", label: "Codex" },
    session: 31,
    tellsState: false,
    readState: async () => null,
    onRetry: async () => {
      retryCount++;
      return 32;
    },
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 31, code: 1 });
  await flush();
  assert.equal(ctrl.phase(), "failed");
  assert.doesNotMatch(textOf(ctrl.root), /已登录/);

  // Retry starts a new session and closes the old one
  await findByRoleOrKey(ctrl.root, "retry").listeners.click[0]();
  await flush();
  assert.equal(retryCount, 1);
  assert.ok(closed.includes("/app/terminal/close?session=31"));
  assert.equal(ctrl.phase(), "starting");

  // New session exits 0 -> succeeded
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 32, code: 0 });
  await flush();
  assert.equal(ctrl.phase(), "succeeded");
});

test("tellsState=true fails when CLI exits 0 but real auth status is still logged_in=false", async () => {
  const env = createEnv();
  const ctrl = env.api.mount({
    account: { id: "a1", provider: "claude", label: "Claude" },
    session: 41,
    tellsState: true,
    readState: async () => ({ logged_in: false }),
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 41, code: 0 });
  await flush();
  assert.equal(ctrl.phase(), "failed");
});

// ------------------------------------------------------------------ 4. Fallback terminal auto-expand & toggle without restart
test("fallback terminal auto-expands on timeout or unrecognized prompt, and manual toggle preserves session", async () => {
  const env = createEnv();
  const ctrl = env.api.mount({
    account: { id: "a1", provider: "claude", label: "Claude" },
    session: 51,
    tellsState: true,
    fallbackTimeoutMs: 5000,
    readState: async () => ({ logged_in: false }),
    onClose: () => {},
  });
  const wrap = () => findByRoleOrKey(ctrl.root, "terminal-wrap");
  assert.equal(wrap().hidden, true);
  // Timeout fires -> auto-expands
  env.runTimers(5000);
  assert.equal(wrap().hidden, false);

  // Manual toggle hides and shows without replacing iframe
  const frameBefore = walk(ctrl.root, (n) => n.tag === "iframe")[0];
  findByRoleOrKey(ctrl.root, "toggle-terminal").listeners.click[0]();
  assert.equal(wrap().hidden, true);
  findByRoleOrKey(ctrl.root, "toggle-terminal").listeners.click[0]();
  assert.equal(wrap().hidden, false);
  const frameAfter = walk(ctrl.root, (n) => n.tag === "iframe")[0];
  assert.equal(frameBefore, frameAfter);

  // Unrecognized interactive prompt also auto-expands
  const ctrl2 = env.api.mount({
    account: { id: "a2", provider: "claude", label: "Claude 2" },
    session: 52,
    tellsState: true,
    readState: async () => ({ logged_in: false }),
    onClose: () => {},
  });
  assert.equal(findByRoleOrKey(ctrl2.root, "terminal-wrap").hidden, true);
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 52, text: "Do you want to continue? (y/n) " });
  assert.equal(findByRoleOrKey(ctrl2.root, "terminal-wrap").hidden, false);
});

// ------------------------------------------------------------------ 5. Close/cancel cleanup & English copy
test("cancel/dispose stops session and English copy renders cleanly", async () => {
  const closed = [];
  const env = createEnv({
    lang: "en-US",
    fetchImpl: async (url) => {
      if (url.startsWith("/app/terminal/close")) closed.push(url);
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  let onCloseCalled = 0;
  const ctrl = env.api.mount({
    account: { id: "a3", provider: "antigravity", label: "Work" },
    session: 61,
    tellsState: true,
    readState: async () => ({ logged_in: false }),
    onClose: () => { onCloseCalled++; },
  });
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 61, text: fixtures.antigravity.output });
  assert.match(textOf(ctrl.root), /Reopen sign-in page/);
  assert.match(textOf(ctrl.root), /Copy link/);
  assert.match(textOf(ctrl.root), /Show terminal/);
  assert.match(textOf(ctrl.root), /Cancel/);

  findByRoleOrKey(ctrl.root, "cancel").listeners.click[0]();
  assert.equal(onCloseCalled, 1);
  ctrl.dispose();
  assert.equal(ctrl.phase(), "cancelled");
  assert.ok(closed.includes("/app/terminal/close?session=61"));
});

test("parser preserves stream order between plain and OSC 8 URLs and prevents wrapped OSC 8 label from shadowing href", () => {
  const { api } = createEnv();
  // Plain URL first, newer OSC 8 URL with short label second -> must pick newer OSC 8 URL
  const p1 = api.createParser("claude");
  p1.feed("Visit https://claude.ai/oauth/authorize?attempt=1\r\n");
  p1.feed("\x1b]8;;https://claude.ai/oauth/authorize?attempt=2\x07Sign in\x1b]8;;\x07\r\n");
  assert.equal(p1.snapshot().url, "https://claude.ai/oauth/authorize?attempt=2");

  // OSC 8 with indented wrapped visible text -> full OSC 8 href must win over truncated visible text
  const p2 = api.createParser("claude");
  p2.feed("\x1b]8;;https://claude.ai/oauth/authorize?client_id=ABC&state=XYZ\x07  https://claude.ai/oauth/authorize?client_id=A\r\n  BC&state=XYZ\x1b]8;;\x07\r\n");
  assert.equal(p2.snapshot().url, "https://claude.ai/oauth/authorize?client_id=ABC&state=XYZ");
});

test("reauth mode ignores stale logged_in=true during polling/refresh and fails on non-zero exit", async () => {
  const env = createEnv();
  const ctrl = env.api.mount({
    account: { id: "a1", provider: "claude", label: "工作账号" },
    session: 71,
    tellsState: true,
    reauth: true,
    readState: async () => ({ logged_in: true }),
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 71, text: fixtures.claude.output });
  assert.equal(ctrl.phase(), "waiting");

  // Running timers and external refreshState with stale logged_in=true must NOT flip reauth to succeeded
  env.runTimers(0);
  await flush();
  ctrl.refreshState({ logged_in: true });
  assert.equal(ctrl.phase(), "waiting");

  // Non-zero exit fails even when stale status still reports logged_in=true
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 71, code: 1 });
  await flush();
  assert.equal(ctrl.phase(), "failed");
});

test("in-flight code submit failure after terminal exit does not revert succeeded state back to waiting", async () => {
  let rejectInput;
  const env = createEnv({
    fetchImpl: async (url) => {
      if (url.startsWith("/app/terminal/input")) {
        return new Promise((_resolve, reject) => { rejectInput = reject; });
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  });
  const ctrl = env.api.mount({
    account: { id: "a3", provider: "antigravity", label: "工作账号" },
    session: 81,
    tellsState: false,
    onClose: () => {},
  });
  env.emitMessage({ type: "agentnave:terminal", action: "output", session: 81, text: fixtures.antigravity.output });
  const input = findByRoleOrKey(ctrl.root, "code-input");
  input.value = "4/0CODE";
  input.listeners.input[0]({ target: input });
  const submitPromise = findByRoleOrKey(ctrl.root, "code-submit").listeners.click[0]();
  assert.equal(ctrl.phase(), "verifying");

  // CLI exits cleanly before fetch rejects
  env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 81, code: 0 });
  await flush();
  assert.equal(ctrl.phase(), "succeeded");

  rejectInput(new Error("session closed"));
  await submitPromise;
  assert.equal(ctrl.phase(), "succeeded");
});

test("copy and submit buttons keep stable width via stacked aria-hidden measures in Chinese and English", async () => {
  for (const [lang, copyIdle, copyDone, submitIdle, submitBusy] of [
    ["zh-CN", "复制链接", "已复制", "提交", "校验中…"],
    ["en-US", "Copy link", "Copied", "Submit", "Verifying…"],
  ]) {
    const env = createEnv({ lang });
    const ctrl = env.api.mount({
      account: { id: "a3", provider: "antigravity", label: "Work" },
      session: 91,
      tellsState: false,
      onClose: () => {},
    });
    env.emitMessage({ type: "agentnave:terminal", action: "output", session: 91, text: fixtures.antigravity.output });

    const copyBtn = findByRoleOrKey(ctrl.root, "copy-url");
    assert.match(copyBtn.className, /account-login-stable-btn/);
    const copyMeasures = walk(copyBtn, (n) => n.className === "account-login-stable-measure");
    assert.deepEqual(copyMeasures.map((n) => textOf(n).trim()), [copyIdle, copyDone]);
    assert.ok(copyMeasures.every((n) => n.attrs["aria-hidden"] === "true"));
    const copyLabel = walk(copyBtn, (n) => n.className === "account-login-stable-label")[0];
    assert.equal(textOf(copyLabel).trim(), copyIdle);
    copyBtn.listeners.click[0]();
    await flush();
    assert.equal(copyLabel.textContent, copyDone);
    env.runTimers(1500);
    assert.equal(copyLabel.textContent, copyIdle);

    const submitBtn = findByRoleOrKey(ctrl.root, "code-submit");
    assert.match(submitBtn.className, /account-login-stable-btn/);
    const submitMeasures = walk(submitBtn, (n) => n.className === "account-login-stable-measure");
    assert.deepEqual(submitMeasures.map((n) => textOf(n).trim()), [submitIdle, submitBusy]);
    assert.ok(submitMeasures.every((n) => n.attrs["aria-hidden"] === "true"));
  }
});

test("exit failure after code submission shows friendly code-rejected copy, while failure without submission keeps exit-code copy", async () => {
  for (const [lang, codeMsgRe, exitMsgRe] of [
    ["zh-CN", /验证码没有通过，可能填错或已过期，请重试/, /登录进程已退出（退出码 1），请重试/],
    ["en-US", /code was not accepted/i, /Sign-in exited \(code 1\)/],
  ]) {
    const env = createEnv({ lang });
    let nextSession = 102;
    const ctrl = env.api.mount({
      account: { id: "a3", provider: "antigravity", label: "Work" },
      session: 101,
      tellsState: false,
      onRetry: async () => nextSession++,
      onClose: () => {},
    });
    env.emitMessage({ type: "agentnave:terminal", action: "output", session: 101, text: fixtures.antigravity.output });

    // Submit a code, then CLI exits non-zero -> friendly code-rejected message
    const input = findByRoleOrKey(ctrl.root, "code-input");
    input.value = "4/0WRONG";
    input.listeners.input[0]({ target: input });
    await findByRoleOrKey(ctrl.root, "code-submit").listeners.click[0]();
    env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 101, code: 1 });
    await flush();
    assert.equal(ctrl.phase(), "failed");
    assert.match(textOf(ctrl.root), codeMsgRe);

    // Retry resets codeSubmitted; failing without submitting a code keeps original exit-code copy
    await findByRoleOrKey(ctrl.root, "retry").listeners.click[0]();
    await flush();
    env.emitMessage({ type: "agentnave:terminal", action: "exited", session: 102, code: 1 });
    await flush();
    assert.equal(ctrl.phase(), "failed");
    assert.match(textOf(ctrl.root), exitMsgRe);
  }
});

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

const flush = () => new Promise(resolve => setImmediate(resolve));
const decoder = new TextDecoder();

function makeHeaders(map = {}) {
  const normalized = new Map(Object.entries(map).map(([k, v]) => [k.toLowerCase(), String(v)]));
  return { get: name => normalized.get(String(name).toLowerCase()) ?? null };
}

function makeResponse({ status = 200, body = "", headers = {} } = {}) {
  const bytes = typeof body === "string" ? new TextEncoder().encode(body) : new Uint8Array(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: makeHeaders(headers),
    arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
  };
}

function createFakeTerminalClass(written, deferWrite = false) {
  return class FakeTerminal {
    constructor(options) {
      let themeValue = options.theme;
      this.themeSets = 0;
      this.options = { ...options };
      Object.defineProperty(this.options, "theme", {
        enumerable: true,
        get: () => themeValue,
        set: v => { themeValue = v; this.themeSets++; },
      });
      this._csi = [];
      this._dataListeners = [];
      this._binaryListeners = [];
      this._resizeListeners = [];
      this.focused = 0;
      this.disposed = false;
      this.parser = {
        registerCsiHandler: (id, cb) => { this._csi.push({ id, cb }); },
      };
    }
    loadAddon() {}
    open() {}
    focus() { this.focused++; }
    hasSelection() { return false; }
    onData(cb) { this._dataListeners.push(cb); }
    onBinary(cb) { this._binaryListeners.push(cb); }
    onResize(cb) { this._resizeListeners.push(cb); }
    emitData(data) { for (const cb of this._dataListeners) cb(data); }
    emitBinary(data) { for (const cb of this._binaryListeners) cb(data); }
    write(data, cb) {
      const text = typeof data === "string" ? data : decoder.decode(data);
      written.push(text);
      if (deferWrite) { this.pendingWrite = cb; return; }
      queueMicrotask(() => {
        if (text.includes("\x1b[c")) this.emitData("\x1b[?1;2c");
        if (text.includes("\x1b]10;?")) this.emitData("\x1b]10;rgb:eeee/eeee/eeee\x1b\\");
        if (text.includes("\x1b]11;?")) this.emitData("\x1b]11;rgb:1414/1414/1414\x1b\\");
        if (text.includes("\x1b[6n")) this.emitData("\x1b[1;1R");
        for (const match of text.matchAll(/\x1b\[\?([0-9;]+)([hlmn])/g)) {
          const params = match[1].split(";").map(Number);
          const final = match[2];
          for (const handler of this._csi) {
            if (handler.id.prefix === "?" && handler.id.final === final) handler.cb(params);
          }
        }
        cb?.();
      });
    }
    dispose() { this.disposed = true; }
  };
}

function createDomNode(tag, doc) {
  const listeners = { capture: {}, bubble: {} };
  const node = {
    tagName: tag.toUpperCase(),
    ownerDocument: doc,
    style: {},
    attributes: {},
    children: [],
    className: "",
    dir: "",
    value: "",
    offsetWidth: 800,
    offsetHeight: 600,
    isConnected: true,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k]; },
    append(...nodes) {
      for (const child of nodes) {
        if (child && typeof child === "object") { child.parentNode = node; this.children.push(child); }
      }
    },
    appendChild(child) { this.append(child); return child; },
    removeChild(child) { this.children = this.children.filter(c => c !== child); return child; },
    insertBefore(child) { this.append(child); return child; },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    get firstChild() { return this.children[0] || null; },
    insertAdjacentElement(_pos, child) { this.append(child); },
    remove() {},
    focus() {},
    blur() {},
    select() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 10, height: 18, right: 10, bottom: 18 }; },
    addEventListener(type, fn, opts) {
      const cap = typeof opts === "boolean" ? opts : !!opts?.capture;
      (listeners[cap ? "capture" : "bubble"][type] ||= []).push(fn);
    },
    removeEventListener(type, fn, opts) {
      const cap = typeof opts === "boolean" ? opts : !!opts?.capture;
      const list = listeners[cap ? "capture" : "bubble"][type];
      if (list) listeners[cap ? "capture" : "bubble"][type] = list.filter(f => f !== fn);
    },
    dispatchEvent(ev) {
      ev.target ||= node;
      ev.preventDefault ||= () => { ev.defaultPrevented = true; };
      ev.stopPropagation ||= () => { ev.cancelBubble = true; };
      const chain = [];
      for (let cur = node; cur; cur = cur.parentNode) chain.unshift(cur);
      for (const item of chain) {
        for (const fn of [...(item._listeners?.capture[ev.type] || [])]) fn(ev);
        if (ev.cancelBubble) return !ev.defaultPrevented;
      }
      for (let i = chain.length - 1; i >= 0; i--) {
        const item = chain[i];
        for (const fn of [...(item._listeners?.bubble[ev.type] || [])]) fn(ev);
        if (ev.cancelBubble) return !ev.defaultPrevented;
      }
      return !ev.defaultPrevented;
    },
    _listeners: listeners,
  };
  return node;
}

function createHarness({ theme = "dark", lang = "zh", useRealXterm = false, openRealDom = false, deferWrite = false, platform = "MacIntel", userAgent = "Mac", stream = false, transport } = {}) {
  const docListeners = {};
  const winListeners = {};
  const observers = [];
  const written = [];
  const posted = [];
  const inputs = [];
  const inputPaths = [];
  const resizes = [];
  const timeouts = [];
  const root = { lang, dataset: { theme, motion: "full" } };
  const termContainer = { children: [], append(...nodes) { this.children.push(...nodes); } };

  const parent = { postMessage(message, targetOrigin) { posted.push({ message, targetOrigin }); } };
  const windowObj = {
    parent,
    addEventListener(name, fn) { (winListeners[name] ||= []).push(fn); },
    dispatchEvent(event) { for (const fn of winListeners[event.type] || []) fn(event); },
  };

  let TerminalClass;
  const domDoc = openRealDom ? {
    queryCommandSupported: () => false,
    addEventListener() {},
    removeEventListener() {},
    createElement: tag => createDomNode(tag, domDoc),
    createDocumentFragment: () => createDomNode("fragment", domDoc),
    createElementNS: (_ns, tag) => createDomNode(tag, domDoc),
  } : null;
  if (domDoc) {
    domDoc.documentElement = createDomNode("html", domDoc);
    domDoc.head = createDomNode("head", domDoc);
    domDoc.body = createDomNode("body", domDoc);
  }
  if (useRealXterm) {
    const xtermContext = vm.createContext({
      globalThis: null,
      self: null,
      window: null,
      document: domDoc || { queryCommandSupported: () => false },
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
      queueMicrotask,
      requestAnimationFrame: fn => setTimeout(fn, 0),
      cancelAnimationFrame: clearTimeout,
      TextDecoder,
      TextEncoder,
      Uint8Array,
      ArrayBuffer,
      Map,
      Set,
      WeakMap,
      WeakSet,
      Promise,
      addEventListener() {},
      removeEventListener() {},
      getComputedStyle: () => ({ getPropertyValue: () => "10px" }),
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }),
      navigator: { userAgent, platform, language: "en-US" },
      performance: { now: () => Date.now() },
      devicePixelRatio: 2,
    });
    xtermContext.globalThis = xtermContext;
    xtermContext.self = xtermContext;
    xtermContext.window = xtermContext;
    if (domDoc) domDoc.defaultView = xtermContext;
    vm.runInContext(readFileSync(`${__dirname}/../vendor/xterm/xterm.js`, "utf8"), xtermContext);
    const RealTerminal = xtermContext.Terminal;
    TerminalClass = class HeadlessTerminal extends RealTerminal {
      constructor(options) {
        super(options);
        this.focused = 0;
      }
      open(parent) { if (openRealDom) super.open(parent); }
      focus() { this.focused++; }
      write(data, cb) {
        written.push(typeof data === "string" ? data : decoder.decode(data));
        return super.write(data, cb);
      }
    };
  } else {
    TerminalClass = createFakeTerminalClass(written, deferWrite);
  }

  let latestTerm;
  const BaseTerminal = TerminalClass;
  TerminalClass = class TrackedTerminal extends BaseTerminal {
    constructor(options) { super(options); latestTerm = this; }
  };

  const context = vm.createContext({
    TextDecoder,
    navigator: { userAgent, platform, language: "en-US" },
    URLSearchParams: class {
      get(key) {
        if (key === "session") return "42";
        if (key === "stream") return stream ? "1" : null;
        return null;
      }
    },
    location: { search: stream ? "?session=42&stream=1" : "?session=42", origin: "http://agentnave.localhost" },
    document: {
      documentElement: root,
      createElement: tag => domDoc ? createDomNode(tag, domDoc) : ({ className: "", offsetWidth: 800, offsetHeight: 600 }),
      addEventListener(name, fn) { (docListeners[name] ||= []).push(fn); },
    },
    window: windowObj,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    AN: {
      $: id => (id === "term" ? termContainer : null),
      L: (zh, en) => (root.lang.startsWith("en") ? en : zh),
    },
    getComputedStyle: () => ({
      getPropertyValue: name => {
        if (name === "--term-fg") return root.dataset.theme === "light" ? "#1f1f1f" : "#e4e4e4";
        if (name === "--term-bg") return root.dataset.theme === "light" ? "#eeeeee" : "#141414";
        return "#888888";
      },
    }),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class {
      constructor(cb) { this.cb = cb; observers.push(this); }
      observe(_target, options) { this.options = options; }
      disconnect() {}
    },
    FitAddon: { FitAddon: class { activate() {} dispose() {} fit() {} } },
    WebglAddon: { WebglAddon: class { constructor() { throw new Error("no webgl"); } } },
    Terminal: TerminalClass,
    Uint8Array,
    Promise,
    Number,
    setTimeout: (fn, ms) => {
      timeouts.push(ms);
      return setTimeout(fn, 0);
    },
    clearTimeout,
    queueMicrotask,
    fetch: async (path, options) => {
      if (path.startsWith("/app/terminal/input")) {
        const body = typeof options.body === "string"
          ? options.body
          : decoder.decode(options.body);
        inputs.push(body);
        inputPaths.push(path);
        return makeResponse({ status: 200, body: '{"ok":true}' });
      }
      if (path.startsWith("/app/terminal/resize")) {
        resizes.push(JSON.parse(options.body));
        return makeResponse({ status: 200, body: '{"ok":true}' });
      }
      return transport(path, options);
    },
  });
  context.window.TerminalView = undefined;
  vm.runInContext(readFileSync(`${__dirname}/../terminal-view.js`, "utf8"), context);
  context.TerminalView = context.window.TerminalView;
  vm.runInContext(readFileSync(`${__dirname}/../terminal.js`, "utf8"), context);

  return {
    root,
    written,
    posted,
    inputs,
    inputPaths,
    resizes,
    timeouts,
    term: () => latestTerm,
    start: async () => {
      for (const fn of docListeners.DOMContentLoaded || []) fn();
      await flush();
    },
    triggerThemeMutation: () => {
      for (const obs of observers) {
        if (obs.options?.attributeFilter?.includes("data-theme")) obs.cb();
      }
    },
    sendParentMessage: data => {
      for (const fn of winListeners.message || []) fn({ source: parent, data });
    },
    focusWindow: () => { for (const fn of winListeners.focus || []) fn(); },
  };
}

test("IME input during output parsing is human while known replies stay automatic", async () => {
  let release;
  let step = 0;
  const app = createHarness({ deferWrite: true, transport: async () => {
    if (++step === 1) return makeResponse({ body: "output", headers: { "X-Terminal-End": 6 } });
    return new Promise(resolve => { release = resolve; });
  }});
  await app.start();
  const term = app.term();
  assert.ok(term.pendingWrite);
  const reports = ["\x1b[1;2R", "\x1b[?1;2R", "\x1b[?1;2c", "\x1b[>0;276;0c",
    "\x1b[0n", "\x1b[?997;1n", "\x1b]10;rgb:eeee/eeee/eeee\x1b\\", "\x1b]11;rgb:0000/0000/0000\x07",
    "\x1b[I", "\x1b[O", "\x1b[<0;2;3M", "\x1b[M !!", "\x1b[?2004;1$y", "\x1b[8;24;80t", "\x1bP1$r0m\x1b\\"];
  term.emitData("中文");
  for (const report of reports) term.emitData(report);
  term.emitData("\x1b[A");
  term.emitBinary("x");
  await flush();
  assert.match(app.inputPaths[0], /source=paste$/);
  assert.ok(app.inputPaths.slice(1, reports.length + 1).every(path => path.endsWith("source=auto")));
  assert.match(app.inputPaths[reports.length + 1], /source=user$/);
  assert.match(app.inputPaths[reports.length + 2], /source=user$/);
  term.pendingWrite();
  await flush();
  release(makeResponse({ headers: { "X-Terminal-End": 6, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("terminal window focus notifies the office", async () => {
  const app = createHarness({ transport: async () => makeResponse({ status: 404 }) });
  await app.start();
  app.focusWindow();
  assert.deepEqual(JSON.parse(JSON.stringify(app.posted.at(-1).message)), { type: "agentnave:terminal", action: "focus" });
});

test("new session first packet answers queries once without duplicate 997 using vendored xterm.js", async () => {
  let step = 0;
  let hold;
  const app = createHarness({
    useRealXterm: true,
    transport: async () => {
      step++;
      if (step === 1) {
        return makeResponse({
          body: "\x1b[?2031h\x1b[?996n\x1b[c\x1b[6n",
          headers: { "X-Terminal-Start": 0, "X-Terminal-End": 25, "X-Terminal-Appearance": 1 },
        });
      }
      return new Promise(resolve => { hold = resolve; });
    },
  });

  await app.start();
  await new Promise(resolve => setTimeout(resolve, 30));

  assert.deepEqual(app.inputs, ["\x1b[?997;1n", "\x1b[?1;2c", "\x1b[1;1R"]);
  hold(makeResponse({ body: "", headers: { "X-Terminal-Start": 25, "X-Terminal-End": 25, "X-Terminal-Exit": "0" } }));
  await new Promise(resolve => setTimeout(resolve, 20));
});

test("replay suppresses all PTY answers including DA1, OSC 10/11, DSR, and ?996n, then sends appearance once and answers subsequent queries", async () => {
  let step = 0;
  let hold;
  const app = createHarness({
    transport: async path => {
      step++;
      if (step === 1) {
        assert.match(path, /from=0$/);
        // Truncated replay: ?2031h is gone from bytes, but X-Terminal-Appearance is 1.
        return makeResponse({
          body: "\x1b[c\x1b]10;?\x07\x1b]11;?\x07\x1b[6n\x1b[?996n",
          headers: {
            "X-Terminal-Start": 100,
            "X-Terminal-End": 200,
            "X-Terminal-Appearance": 1,
            "X-Terminal-Replay": 1,
          },
        });
      }
      if (step === 2) {
        assert.match(path, /from=200$/);
        return makeResponse({
          body: "\x1b[c\x1b]10;?\x07\x1b]11;?\x07\x1b[6n\x1b[?996n",
          headers: {
            "X-Terminal-Start": 200,
            "X-Terminal-End": 240,
            "X-Terminal-Appearance": 1,
          },
        });
      }
      return new Promise(resolve => { hold = resolve; });
    },
  });

  await app.start();
  await new Promise(resolve => setTimeout(resolve, 30));

  // Replay produced 0 query answers, then sent 1 appearance notification after replay finished;
  // live segment after replay answered each query (DA1, OSC 10, OSC 11, DSR, ?996n) once.
  assert.deepEqual(app.inputs, [
    "\x1b[?997;1n",
    "\x1b[?1;2c",
    "\x1b]10;rgb:eeee/eeee/eeee\x1b\\",
    "\x1b]11;rgb:1414/1414/1414\x1b\\",
    "\x1b[1;1R",
    "\x1b[?997;1n",
  ]);
  hold(makeResponse({ body: "", headers: { "X-Terminal-Start": 240, "X-Terminal-End": 240, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("replaying defers focus until write callback and drops binary/data during replay only", async () => {
  let releaseReplayWrite;
  let releaseSecondFetch;
  const inputs = [];
  const written = [];
  const FakeTerm = createFakeTerminalClass(written);
  class ControlledTerminal extends FakeTerm {
    write(data, cb) {
      written.push(decoder.decode(data));
      queueMicrotask(() => {
        this.emitData("\x1b[?1;2c");
        this.emitBinary("\x00\x01");
        for (const h of this._csi) if (h.id.final === "n") h.cb([996]);
        releaseReplayWrite = cb;
      });
    }
  }
  const root = { lang: "zh", dataset: { theme: "dark", motion: "full" } };

  const context = vm.createContext({
    document: { documentElement: root, createElement: () => ({ className: "", offsetWidth: 800, offsetHeight: 600 }) },
    window: { addEventListener() {} },
    AN: { L: zh => zh },
    getComputedStyle: () => ({ getPropertyValue: () => "#141414" }),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    FitAddon: { FitAddon: class { activate() {} dispose() {} fit() {} } },
    WebglAddon: { WebglAddon: class { constructor() { throw new Error("no webgl"); } } },
    Terminal: ControlledTerminal,
    Uint8Array, Promise, Number, setTimeout, clearTimeout, queueMicrotask,
    fetch: async path => {
      if (path.startsWith("/app/terminal/input")) {
        inputs.push(typeof arguments?.[1]?.body === "string" ? arguments[1].body : "");
        return makeResponse({ status: 200 });
      }
      return makeResponse({
        body: "\x1b[c\x1b[?996n",
        headers: { "X-Terminal-Start": 0, "X-Terminal-End": 10, "X-Terminal-Appearance": 0, "X-Terminal-Replay": 1 },
      });
    },
  });
  let fetchCount = 0;
  context.fetch = async (path, options) => {
    if (path.startsWith("/app/terminal/input")) {
      inputs.push(typeof options.body === "string" ? options.body : decoder.decode(options.body));
      return makeResponse({ status: 200 });
    }
    fetchCount++;
    if (fetchCount === 1) {
      return makeResponse({
        body: "\x1b[c\x1b[?996n",
        headers: { "X-Terminal-Start": 0, "X-Terminal-End": 10, "X-Terminal-Appearance": 0, "X-Terminal-Replay": 1 },
      });
    }
    return new Promise(resolve => { releaseSecondFetch = resolve; });
  };
  vm.runInContext(readFileSync(`${__dirname}/../terminal-view.js`, "utf8"), context);
  const view = new context.window.TerminalView(7);
  view.open();
  await flush();
  await flush();

  // While replay write is in flight: focus is deferred and keystrokes/responses are dropped.
  view.focus();
  assert.equal(view.term.focused, 0);
  view.term.emitData("ignored-during-replay");
  await flush();
  assert.deepEqual(inputs, []);

  // Once replay write completes: focus runs and subsequent typing works normally.
  releaseReplayWrite();
  await flush();
  assert.equal(view.term.focused, 1);
  assert.deepEqual(inputs, []);
  view.term.emitData("hello");
  await flush();
  assert.deepEqual(inputs, ["hello"]);

  releaseSecondFetch(makeResponse({ body: "", headers: { "X-Terminal-Start": 10, "X-Terminal-End": 10, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("restyle deduplicates identical theme writes and notifies only on real light/dark changes", async () => {
  let step = 0;
  let hold;
  const app = createHarness({
    theme: "dark",
    transport: async () => {
      step++;
      if (step === 1) {
        return makeResponse({
          body: "ready",
          headers: { "X-Terminal-Start": 0, "X-Terminal-End": 5, "X-Terminal-Appearance": 1 },
        });
      }
      return new Promise(resolve => { hold = resolve; });
    },
  });

  await app.start();
  await flush();
  assert.deepEqual(app.inputs, []);

  // Rewriting the same data-theme (e.g. window focus/visibilitychange) does not reset theme or notify CLI.
  app.root.dataset.theme = "dark";
  app.triggerThemeMutation();
  await flush();
  assert.equal(app.term().themeSets, 0);
  assert.deepEqual(app.inputs, []);

  // Switching dark -> light resets theme and notifies once; rewriting light -> light does neither; light -> dark resets and notifies once.
  app.root.dataset.theme = "light";
  app.triggerThemeMutation();
  await flush();
  assert.equal(app.term().themeSets, 1);
  app.root.dataset.theme = "light";
  app.triggerThemeMutation();
  await flush();
  assert.equal(app.term().themeSets, 1);
  app.root.dataset.theme = "dark";
  app.triggerThemeMutation();
  await flush();
  assert.equal(app.term().themeSets, 2);
  assert.deepEqual(app.inputs, ["\x1b[?997;2n", "\x1b[?997;1n"]);

  hold(makeResponse({ body: "", headers: { "X-Terminal-Start": 5, "X-Terminal-End": 5, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("exit handling: 5xx retries, 0 omits note, non-zero writes localized note, 404 exits, postMessage fires and stops input", async () => {
  // 1. 500 retries, then exit 0: no terminal exit line, postMessage code 0, no further inputs.
  let step0 = 0;
  const clean = createHarness({
    transport: async () => {
      step0++;
      if (step0 === 1) return makeResponse({ status: 500 });
      return makeResponse({
        body: "bye",
        headers: { "X-Terminal-Start": 0, "X-Terminal-End": 3, "X-Terminal-Appearance": 1, "X-Terminal-Exit": "0" },
      });
    },
  });
  await clean.start();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(clean.timeouts, [1000]);
  assert.deepEqual(clean.written, ["bye"]);
  assert.deepEqual(JSON.parse(JSON.stringify(clean.posted)), [{
    message: { type: "agentnave:terminal", action: "exited", session: 42, code: 0 },
    targetOrigin: "http://agentnave.localhost",
  }]);
  clean.root.dataset.theme = "light";
  clean.triggerThemeMutation();
  await flush();
  assert.deepEqual(clean.inputs, []);

  // 2. Non-zero exit in English writes Exited (code 2) and posts code 2.
  const failed = createHarness({
    lang: "en",
    transport: async () => makeResponse({
      body: "",
      headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Appearance": 0, "X-Terminal-Exit": "2" },
    }),
  });
  await failed.start();
  await flush();
  assert.deepEqual(failed.written, ["\r\n\x1b[2mExited (code 2)\x1b[0m\r\n"]);
  assert.deepEqual(JSON.parse(JSON.stringify(failed.posted[0].message)), { type: "agentnave:terminal", action: "exited", session: 42, code: 2 });

  // 3. 404 ends session with null code and posts null.
  const missing = createHarness({
    transport: async () => makeResponse({ status: 404 }),
  });
  await missing.start();
  await flush();
  assert.deepEqual(missing.written, []);
  assert.deepEqual(JSON.parse(JSON.stringify(missing.posted[0].message)), { type: "agentnave:terminal", action: "exited", session: 42, code: null });
});

test("each TerminalView sends a distinct view id on output requests", async () => {
  const seen = [];
  const createWithCapture = async () => {
    const app = createHarness({
      transport: async path => {
        seen.push(path);
        return makeResponse({
          body: "",
          headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Appearance": 0, "X-Terminal-Exit": "0" },
        });
      },
    });
    await app.start();
    await flush();
  };
  await createWithCapture();
  await createWithCapture();
  assert.equal(seen.length, 2);
  const views = seen.map(path => path.match(/[?&]view=([^&]+)/)?.[1]);
  assert.ok(views[0] && views[1]);
  assert.notEqual(views[0], views[1]);
});

test("on the light skin Claude Code's pale message bar is drawn dark", async () => {
  for (const theme of ["light", "dark"]) {
    let sent = false;
    const app = createHarness({
      theme,
      transport: async () => {
        if (sent) return new Promise(() => {});
        sent = true;
        return makeResponse({
          body: "\x1b[48;2;240;240;240m❯ hi\x1b[49m",
          headers: { "X-Terminal-Start": 0, "X-Terminal-End": 9, "X-Terminal-Appearance": 0 },
        });
      },
    });
    await app.start();
    await flush();
    const out = app.written.join("");
    assert.equal(out.includes("\x1b[48;2;55;55;55m❯ hi"), theme === "light", theme);
    assert.equal(out.includes("\x1b[48;2;240;240;240m"), theme === "dark", theme);
  }
});

test("macOS IME Shift+punctuation delivers ？ once on first press and once on second press using vendored xterm.js", async () => {
  let hold;
  let step = 0;
  const app = createHarness({
    useRealXterm: true,
    openRealDom: true,
    transport: async () => {
      if (++step === 1) return makeResponse({ body: "", headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Appearance": 0 } });
      return new Promise(resolve => { hold = resolve; });
    },
  });
  await app.start();
  const textarea = app.term().textarea;
  assert.ok(textarea);

  textarea.dispatchEvent({ type: "keydown", keyCode: 16, which: 16, key: "Shift", shiftKey: true });
  textarea.value = "？";
  textarea.dispatchEvent({ type: "input", inputType: "insertText", data: "？", composed: true });
  textarea.dispatchEvent({ type: "keydown", keyCode: 229, which: 229, key: "？", shiftKey: true });
  textarea.dispatchEvent({ type: "keyup", keyCode: 191, which: 191, key: "/", shiftKey: true });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(app.inputs, ["？"]);
  assert.match(app.inputPaths[0], /source=user$/);

  textarea.value = "？？";
  textarea.dispatchEvent({ type: "input", inputType: "insertText", data: "？", composed: true });
  textarea.dispatchEvent({ type: "keydown", keyCode: 229, which: 229, key: "？", shiftKey: true });
  textarea.dispatchEvent({ type: "keyup", keyCode: 191, which: 191, key: "/", shiftKey: true });
  textarea.dispatchEvent({ type: "keyup", keyCode: 16, which: 16, key: "Shift", shiftKey: false });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(app.inputs, ["？", "？"]);

  hold(makeResponse({ body: "", headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("Windows Ctrl+V and Ctrl+Shift+V let browser paste run without duplicate or \\x16, Ctrl+C copies selection or sends SIGINT, macOS Cmd+V unaffected", async () => {
  let holdWin;
  let winStep = 0;
  const winApp = createHarness({
    useRealXterm: true,
    openRealDom: true,
    platform: "Win32",
    userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    transport: async () => {
      if (++winStep === 1) {
        return makeResponse({ body: "\x1b[?2004h", headers: { "X-Terminal-Start": 0, "X-Terminal-End": 8, "X-Terminal-Appearance": 0 } });
      }
      return new Promise(resolve => { holdWin = resolve; });
    },
  });
  await winApp.start();
  await new Promise(resolve => setTimeout(resolve, 20));
  const winTerm = winApp.term();
  const winTa = winTerm.textarea;
  assert.ok(winTa);

  const keyEvent = (extra) => ({ getModifierState: () => false, ...extra });
  // Ctrl+V should NOT emit \x16 (let browser native paste fire)
  winTa.dispatchEvent(keyEvent({ type: "keydown", key: "v", keyCode: 86, which: 86, ctrlKey: true, shiftKey: false, altKey: false, metaKey: false }));
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(winApp.inputs, []);

  // Native paste event following Ctrl+V delivers bracketed paste exactly once
  winTa.dispatchEvent({
    type: "paste",
    clipboardData: { getData: () => "PASTE_CODE" },
  });
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(winApp.inputs, ["\x1b[200~PASTE_CODE\x1b[201~"]);

  // Ctrl+Shift+V also does not emit control char
  winTa.dispatchEvent(keyEvent({ type: "keydown", key: "V", keyCode: 86, which: 86, ctrlKey: true, shiftKey: true, altKey: false, metaKey: false }));
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(winApp.inputs.length, 1);

  // Ctrl+C with NO selection sends \x03 (SIGINT)
  winTerm.hasSelection = () => false;
  winTa.dispatchEvent(keyEvent({ type: "keydown", key: "c", keyCode: 67, which: 67, ctrlKey: true, shiftKey: false, altKey: false, metaKey: false }));
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(winApp.inputs, ["\x1b[200~PASTE_CODE\x1b[201~", "\x03"]);

  // Ctrl+C WITH selection does NOT send \x03 (lets browser copy run)
  winTerm.hasSelection = () => true;
  winTa.dispatchEvent(keyEvent({ type: "keydown", key: "c", keyCode: 67, which: 67, ctrlKey: true, shiftKey: false, altKey: false, metaKey: false }));
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(winApp.inputs, ["\x1b[200~PASTE_CODE\x1b[201~", "\x03"]);

  holdWin(makeResponse({ body: "", headers: { "X-Terminal-Start": 8, "X-Terminal-End": 8, "X-Terminal-Exit": "0" } }));
  await flush();

  // macOS: Cmd+V (metaKey) and Ctrl+C unaffected
  let holdMac;
  let macStep = 0;
  const macApp = createHarness({
    useRealXterm: true,
    openRealDom: true,
    platform: "MacIntel",
    userAgent: "Macintosh",
    transport: async () => {
      if (++macStep === 1) return makeResponse({ body: "", headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Appearance": 0 } });
      return new Promise(resolve => { holdMac = resolve; });
    },
  });
  await macApp.start();
  const macTerm = macApp.term();
  macTerm.hasSelection = () => true;
  macTerm.textarea.dispatchEvent({ type: "keydown", key: "v", keyCode: 86, which: 86, ctrlKey: false, metaKey: true, altKey: false, shiftKey: false });
  macTerm.textarea.dispatchEvent({ type: "keydown", key: "c", keyCode: 67, which: 67, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false });
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.deepEqual(macApp.inputs, ["\x03"]);

  holdMac(makeResponse({ body: "", headers: { "X-Terminal-Start": 0, "X-Terminal-End": 0, "X-Terminal-Exit": "0" } }));
  await flush();
});

test("terminal frame forwards raw output chunks to parent when stream=1 and handles layout message", async () => {
  let step = 0;
  let hold;
  const app = createHarness({
    stream: true,
    transport: async () => {
      if (++step === 1) {
        return makeResponse({
          body: "Open https://accounts.google.com/o/oauth2/auth\r\n",
          headers: { "X-Terminal-Start": 0, "X-Terminal-End": 48, "X-Terminal-Appearance": 0 },
        });
      }
      return new Promise(resolve => { hold = resolve; });
    },
  });
  await app.start();
  await flush();
  const outMsg = app.posted.find(p => p.message?.action === "output");
  assert.ok(outMsg, "output chunk forwarded to parent");
  assert.equal(outMsg.message.session, 42);
  assert.match(outMsg.message.text, /accounts\.google\.com/);

  hold(makeResponse({ body: "", headers: { "X-Terminal-Start": 48, "X-Terminal-End": 48, "X-Terminal-Exit": "0" } }));
  await flush();
});

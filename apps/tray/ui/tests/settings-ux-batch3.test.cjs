const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

function makeNode(tag = "div", cls = "") {
  return {
    tagName: tag.toUpperCase(),
    className: cls,
    children: [],
    attrs: {},
    listeners: {},
    dataset: {},
    textContent: "",
    value: "",
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    focused: false,
    classList: {
      toggle(name, on) {
        const list = new Set(this._owner.className.split(/\s+/).filter(Boolean));
        if (on) list.add(name);
        else list.delete(name);
        this._owner.className = [...list].join(" ");
      },
      _owner: null,
    },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "disabled") this.disabled = true;
      if (k === "hidden") this.hidden = true;
    },
    removeAttribute(k) {
      delete this.attrs[k];
    },
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    },
    append(...kids) {
      for (const k of kids.flat(Infinity)) {
        if (k == null || k === false) continue;
        if (typeof k === "string") this.textContent += k;
        else this.children.push(k);
      }
    },
    replaceChildren(...kids) {
      this.children = [];
      this.textContent = "";
      this.append(...kids);
    },
    focus() { this.focused = true; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    findAll(pred, out = []) {
      if (pred(this)) out.push(this);
      for (const c of this.children) if (c && typeof c === "object" && c.findAll) c.findAll(pred, out);
      return out;
    },
    allText() {
      return this.textContent + this.children.map((c) => (c && typeof c === "object" && c.allText ? c.allText() : String(c || ""))).join(" ");
    },
  };
}

function h(spec, props = {}, ...kids) {
  const [tag, ...cls] = spec.split(".");
  const el = makeNode(tag || "div", cls.join(" "));
  el.classList._owner = el;
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "checked") el.checked = Boolean(v);
    else if (k === "disabled") el.disabled = Boolean(v);
    else if (k === "hidden") el.hidden = Boolean(v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids);
  return el;
}

test("#07 alerts-settings hides test button and subordinate rows when notify is off", async () => {
  const root = h("div"), notice = h("div");
  let alerts = { notify: "off", scope: "all", threshold: 10, problems: false };
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "alerts-settings" ? root : id === "notice" ? notice : null),
      L: (zh) => zh,
      load: async () => ({ preferences: { alerts: { ...alerts } }, effective: { alerts: { ...alerts } } }),
      post: async (_path, body) => {
        alerts = { ...alerts, ...body.alerts };
        return { preferences: { alerts: { ...alerts } }, effective: { alerts: { ...alerts } } };
      },
      settings: { settingTip: (t) => h("span.setting-tip", { "aria-label": t }, "?") },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../alerts-settings.js`, "utf8"), context);
  await context.window.AgentNaveAlertsSettings.load();
  assert.equal(root.children.length, 1, "only notify method row shown when off");
  assert.equal(root.findAll((n) => n.tagName === "BUTTON" && n.textContent === "发一条测试通知").length, 0);

  // Switch to system notification -> test button and 3 subordinate rows appear.
  const sysBtn = root.findAll((n) => n.tagName === "BUTTON" && n.textContent === "系统通知")[0];
  sysBtn.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(root.children.length, 4);
  assert.equal(root.findAll((n) => n.tagName === "BUTTON" && n.textContent === "发一条测试通知").length, 1);
});

test("#18-A & #08 avatar-settings removes 小人 wording, shows video mode note, shows pack delete size, and confirms custom CSS restore", async () => {
  const avatarSrc = readFileSync(`${__dirname}/../avatar-settings.js`, "utf8");
  const generalSrc = readFileSync(`${__dirname}/../general-settings.js`, "utf8");
  const settingsHtml = readFileSync(`${__dirname}/../settings.html`, "utf8");
  assert.doesNotMatch(avatarSrc, /小人/);
  assert.doesNotMatch(generalSrc, /小人/);
  assert.doesNotMatch(settingsHtml, /小人/);

  const root = h("div"), notice = h("p");
  const posts = [];
  const packs = {
    "272": { installed: false, bytes: 0, download: null },
    "544": { installed: true, stamp: "s544", bytes: 42 * 1048576, download: null },
  };
  let replaced = { claude: true };
  const context = vm.createContext({
    AN: {
      h,
      L: (zh) => zh,
      post: async (path, body) => {
        posts.push({ path, body });
        return { packs };
      },
      art: {
        STATES: ["idle", "blink", "working", "speaking", "review", "done", "sleep"],
        EXTRA: ["sad", "walk-1", "walk-2"],
        figure: () => h("span"),
        character: () => "claude",
        videoPacksChanged: async () => {},
        charactersChanged: async () => {},
      },
    },
    Avatars: { families: { claude: ["Claude"] }, create: () => h("span") },
    Blob: class {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    document: {
      documentElement: { dataset: { characterStyle: "static" } },
      getElementById: (id) => (id === "avatar-settings" ? root : id === "notice" ? notice : null),
    },
    window: { addEventListener() {}, dispatchEvent() {} },
    fetch: async (url, opts = {}) => {
      if (opts.method === "POST") {
        posts.push({ path: url, method: "POST" });
        if (url === "/app/characters/claude") replaced = { claude: false };
        return { ok: true, json: async () => replaced };
      }
      if (url === "/app/video-packs") return { ok: true, json: async () => ({ packs }) };
      if (url === "/app/preferences") return { ok: true, json: async () => ({ effective: { general: { character_style: "video-544" } } }) };
      if (url === "/app/characters") return { ok: true, json: async () => replaced };
      return { ok: true, json: async () => ({}) };
    },
    clearTimeout() {},
    setTimeout: () => 1,
  });
  vm.runInContext(avatarSrc, context);
  await new Promise(setImmediate);

  // Video mode shows inline note under custom CSS heading and pack size on Delete button.
  const modeNote = root.findAll((n) => n.className.includes("char-mode-note"))[0];
  assert.ok(modeNote);
  assert.equal(modeNote.hidden, false);
  assert.match(modeNote.textContent, /视频模式.*CSS 形象/);
  const delBtn = root.findAll((n) => n.tagName === "BUTTON" && n.textContent.startsWith("删除"))[0];
  assert.equal(delBtn.textContent, "删除（42.0 MB）");

  // Switching to CSS mode hides the video mode note.
  const cssRadio = root.findAll((n) => n.attrs.role === "radio" && n.textContent === "CSS 形象")[0];
  await cssRadio.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(modeNote.hidden, true);
  assert.equal(notice.textContent, "已切换为 CSS 形象");

  // Restoring default custom CSS character requires inline confirmation with Keep focused.
  const restoreBtn = root.findAll((n) => n.tagName === "BUTTON" && n.textContent === "恢复默认")[0];
  restoreBtn.listeners.click[0]();
  const confirmBox = root.findAll((n) => n.className.includes("disable-confirm") && !n.hidden)[0];
  assert.ok(confirmBox);
  const [keepBtn, confirmRestoreBtn] = confirmBox.children[1].children;
  assert.equal(keepBtn.focused, true);
  keepBtn.listeners.click[0]();
  assert.equal(posts.some((p) => p.path === "/app/characters/claude"), false);

  restoreBtn.listeners.click[0]();
  const confirmBox2 = root.findAll((n) => n.className.includes("disable-confirm") && !n.hidden)[0];
  await confirmBox2.children[1].children[1].listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts.some((p) => p.path === "/app/characters/claude"), true);
});

test("C5 hosts.js sets descriptive title and aria-label on #hosts-badge", async () => {
  const nodes = new Map();
  const getEl = (id) => nodes.get(id) || nodes.set(id, h("div")).get(id);
  const hostsSrc = readFileSync(`${__dirname}/../hosts.js`, "utf8");
  let hostList = [
    { id: "a", boss: "a", label: "A", status: "needs_attention", reload: { state: "required" }, fault: false, skill: { state: "app" }, root: { path: "/tmp/a", source: "default" } },
    { id: "b", boss: "b", label: "B", status: "connected", reload: { state: "ok" }, fault: true, skill: { state: "app" }, root: { path: "/tmp/b", source: "default" } },
  ];
  const hostsPayload = () => ({ service: { installed: true }, backups: { config: 0, skill: 0, dir: "" }, hosts: hostList });
  const context = vm.createContext({
    AN: {
      h,
      $: getEl,
      L: (zh) => zh,
      load: async (path) => {
        if (path === "/app/hosts") return hostsPayload();
        if (path === "/app/status") return { version: "1.0.0", service: { state: "done" } };
        return { document: { version: 1 }, bosses: [] };
      },
      post: async () => hostsPayload(),
      settings: {},
      hostTile: () => h("span"),
    },
    document: { getElementById: getEl, hidden: false, addEventListener() {}, querySelector: () => null },
    window: { addEventListener() {}, dispatchEvent() {} },
    localStorage: { getItem: () => null, setItem() {} },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../host-copies.js`, "utf8"), context);
  vm.runInContext(hostsSrc, context);
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const badge = getEl("hosts-badge");
  assert.equal(badge.hidden, false);
  assert.match(badge.attrs.title, /需要处理/);
  assert.match(badge.attrs.title, /待重开/);
  assert.match(badge.attrs.title, /连接中断/);
  assert.equal(badge.attrs["aria-label"], badge.attrs.title);

  hostList = [{ id: "a", boss: "a", label: "A", status: "connected", reload: { state: "ok" }, fault: false, skill: { state: "app" }, root: { path: "/tmp/a", source: "default" } }];
  getEl("refresh-hosts").listeners.click[0]();
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.equal(badge.hidden, true);
  assert.equal(badge.attrs.title, undefined);
  assert.equal(badge.attrs["aria-label"], undefined);
});

test("host card splits a Windows path at its last backslash so the directory can truncate", async () => {
  const nodes = new Map();
  const getEl = (id) => nodes.get(id) || nodes.set(id, h("div")).get(id);
  const host = (id, config) => ({
    id, boss: id, label: id, status: "connected", reload: { state: "ok", copies: [] }, fault: false,
    config_path: config, layers: [{ path: config, scope: "user", has_entry: true }],
    skill: { state: "app" }, root: { path: "/tmp/x", source: "default" },
  });
  let hosts = [host("t3", "C:\\Users\\someone\\AppData\\Roaming\\t3code\\mcp.json")];
  const payload = () => ({ service: { installed: true }, backups: { config: 0, skill: 0, dir: "" }, hosts, absent: [] });
  const context = vm.createContext({
    AN: { h, $: getEl, L: (zh) => zh, relTime: () => "", load: async () => payload(), post: async () => payload(), settings: {}, hostTile: () => h("span") },
    document: { getElementById: getEl, hidden: false, addEventListener() {}, querySelector: () => null },
    window: { addEventListener() {}, dispatchEvent() {} },
    localStorage: { getItem: () => null, setItem() {} },
    CustomEvent: class {},
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../host-copies.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../hosts.js`, "utf8"), context);
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const parts = (file) => {
    const rows = [...nodes.values()].flatMap((n) => n.findAll((x) => x.className === "pathrow"));
    const row = rows.find((r) => r.allText().includes(file));
    return [0, 1].map((i) => row.children[0].children[i].textContent);
  };
  assert.deepEqual(parts("mcp.json"), ["~\\AppData\\Roaming\\t3code\\", "mcp.json"]);
  hosts = [host("codex", "/Users/someone/.codex/config.toml")];
  getEl("refresh-hosts").listeners.click[0]();
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.deepEqual(parts("config.toml"), ["~/.codex/", "config.toml"]);
  hosts = [host("mixed", "C:\\Users\\someone/.grok/user-settings.json")];
  getEl("refresh-hosts").listeners.click[0]();
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.deepEqual(parts("user-settings.json"), ["~/.grok/", "user-settings.json"]);
});

test("#14 settings-layout.css avoids darkening active segment buttons on hover", () => {
  const css = readFileSync(`${__dirname}/../settings-layout.css`, "utf8");
  assert.match(css, /\.segment-btn:not\(\.active\):hover:enabled/);
  assert.doesNotMatch(css, /\.segment-btn:hover:enabled/);
});

test("faultCopy includes disconnect time, live affected copies, and reassurance for other live connections", () => {
  const context = vm.createContext({
    AN: { h: () => ({}), L: (zh) => zh, post: async () => ({}) },
  });
  vm.runInContext(readFileSync(`${__dirname}/../host-copies.js`, "utf8"), context);
  const { faultCopy } = context.AN.hostCopies;

  const withCopy = faultCopy({
    id: "claude",
    label: "Claude",
    fault: {
      count: 1,
      at_ms: new Date(2026, 11, 2, 17, 0).getTime(),
      copies: [{ kind: "cli", pid: 41002, since: Date.now() - 60000, cwd: "/tmp/proj", terminal: "iTerm2" }],
    },
    reload: { connections: 2 },
    reopen: { cli: "重启 Claude CLI" },
  });
  assert.match(withCopy.title, /17:00/);
  assert.match(withCopy.detail, /以下 .*Claude 会话/);
  assert.match(withCopy.detail, /其他连接正常/);
  assert.equal(withCopy.fallback, "");

  const legacy = faultCopy({
    id: "claude",
    label: "Claude",
    fault: { count: 1, at_ms: new Date(2026, 11, 2, 17, 0).getTime() },
    reload: { connections: 1 },
    reopen: { cli: "重启 Claude CLI" },
  });
  assert.match(legacy.title, /17:00/);
  assert.match(legacy.detail, /其他连接正常/);
  assert.match(legacy.detail, /直接点「知道了」/);
  assert.equal(legacy.fallback, "重启 Claude CLI");
});

test("hosts setData keeps pending copyConfirm for a fault-only CLI copy when reload is idle", async () => {
  const hostsSrc = readFileSync(`${__dirname}/../hosts.js`, "utf8");
  const copy = { kind: "cli", pid: 41002, since: Date.now() - 60000, cwd: "/tmp/proj", terminal: "iTerm2" };
  let hostList = [{
    id: "claude",
    boss: "claude",
    label: "Claude",
    status: "connected",
    reload: { state: "ok", copies: [] },
    fault: { count: 1, at_ms: Date.now() - 10000, copies: [copy] },
    reopen: { cli: "重启 Claude" },
    cli_copy_stop: true,
    config_path: "/tmp/claude/config.json",
    layers: [{ path: "/tmp/claude/config.json", scope: "user", has_entry: true }],
    skill: { state: "app", path: "/tmp/claude/skills/agentnave-manager", version: "1.0.0" },
    root: { path: "/tmp/claude", source: "default" },
  }];
  const els = new Map();
  const getEl = (id) => {
    if (!els.has(id)) els.set(id, { id, hidden: false, textContent: "", attrs: {}, listeners: {}, children: [], classList: { toggle() {} }, setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; }, replaceChildren(...c) { this.children = c; }, addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }, querySelector: () => null, closest: () => null });
    return els.get(id);
  };
  const h = (tag, attrs = {}, ...kids) => ({
    tag, attrs, children: kids.flat().filter(Boolean),
    listeners: {},
    classList: { toggle() {}, add() {}, remove() {} },
    append(...c) { this.children.push(...c.flat().filter(Boolean)); },
    addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    closest: () => null,
  });
  const payload = () => ({ hosts: hostList, absent: [], service: { installed: true }, backups: { dir: "/tmp/b", config: 0, skill: 0 } });
  const context = vm.createContext({
    AN: {
      h, $: getEl, L: (zh) => zh, relTime: () => "1 分钟前",
      load: async (path) => (path === "/app/hosts" ? payload() : { document: { version: 1 }, bosses: [] }),
      post: async () => payload(),
      settings: {},
      hostTile: () => h("span"),
    },
    document: { getElementById: getEl, hidden: false, addEventListener() {}, querySelector: () => null, activeElement: null },
    window: { addEventListener() {}, dispatchEvent() {} },
    localStorage: { getItem: () => null, setItem() {} },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    addEventListener() {},
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../host-copies.js`, "utf8"), context);
  vm.runInContext(hostsSrc, context);
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const findBtn = (nodes, act) => {
    for (const n of nodes || []) {
      if (!n || typeof n !== "object") continue;
      if (n.attrs?.["data-act"] === act) return n;
      const found = findBtn(n.children, act);
      if (found) return found;
    }
    return null;
  };
  const stopBtn = findBtn(getEl("host-cards").children, "copy-cli-41002");
  assert.ok(stopBtn, "fault-only CLI copy should render stop button");
  stopBtn.listeners.click[0]();
  assert.ok(findBtn(getEl("host-cards").children, "copy-confirm"), "clicking stop should open confirm block");
  // Refreshing hosts while fault copy is still present keeps the confirm block open.
  getEl("refresh-hosts").listeners.click[0]();
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.ok(findBtn(getEl("host-cards").children, "copy-confirm"), "refresh should keep fault copy confirm open");
});

test("assigning S.documentError resets S.documentLoadFailed so corrupt file errors are never masked", () => {
  const src = readFileSync(`${__dirname}/../settings-state.js`, "utf8");
  assert.match(src, /documentError:\s*\[\(\)\s*=>\s*documentError,\s*\(v\)\s*=>\s*\{\s*documentError\s*=\s*v;\s*documentLoadFailed\s*=\s*false;\s*\}\]/);
  assert.match(src, /documentError\s*=\s*data\.error\s*\|\|\s*null;\s*\n\s*documentLoadFailed\s*=\s*false;/);
});

test("scorer-settings renders default source (only configured keys) and allowed dirs with native picker", async () => {
  const settingsHtml = readFileSync(`${__dirname}/../settings.html`, "utf8");
  const navOrder = [settingsHtml.indexOf('id="nav-orchestration"'), settingsHtml.indexOf('id="nav-advanced"'), settingsHtml.indexOf('id="nav-scorer"')];
  assert.ok(navOrder[0] > 0 && navOrder[0] < navOrder[1] && navOrder[1] < navOrder[2], "The two sections sharing a save bar sit together, Scorer after them");
  assert.match(settingsHtml, /<section id="pane-scorer"[^>]*>\s*<header class="s-head"><h1 class="s-head-title"[^>]*>打分器<\/h1><\/header>\s*<div id="scorer-settings"><\/div>/, "no redundant subtitle");

  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  let scorer = { default_source: null, allowed_dirs: ["/tmp/media"] };
  let keys = { gemini: true, openai: false, typesafe: true, openrouter: false, custom: false, perplexity: false };
  let pickResult = { path: "/tmp/clips" };
  let saveError = null;
  const providers = [
    { id: "gemini", name_zh: "Google Gemini", name_en: "Google Gemini" },
    { id: "openai", name_zh: "OpenAI", name_en: "OpenAI" },
    { id: "typesafe", name_zh: "TypeSafe AI", name_en: "TypeSafe AI" },
    { id: "openrouter", name_zh: "OpenRouter", name_en: "OpenRouter" },
    { id: "custom", name_zh: "自定义端点", name_en: "Custom endpoint" },
    { id: "perplexity", name_zh: "Perplexity", name_en: "Perplexity" },
  ];
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "scorer-settings" ? root : id === "notice" ? notice : id === "pane-scorer" ? pane : null),
      L: (zh) => zh,
      load: async (path) => {
        if (path === "/app/settings") return { settings: { version: 1, scorer: { ...scorer, allowed_dirs: [...scorer.allowed_dirs] } }, error: null };
        if (path === "/app/seats") return { providers, keys: { ...keys } };
        return {};
      },
      post: async (path, body) => {
        posts.push({ path, body });
        if (saveError) throw new Error(saveError);
        if (path === "/app/settings/scorer/pick") return pickResult;
        if (path === "/app/settings" && body.scorer) scorer = body.scorer;
        return { saved: true };
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../scorer-settings.js`, "utf8"), context);
  await context.window.AgentNaveScorerSettings.load();

  // No free-text input in Scorer settings.
  assert.equal(root.findAll((n) => n.tagName === "INPUT").length, 0);

  // Dropdown lists "跟随决策模型" + configured-key sources only; every control has a label.
  const select = root.findAll((n) => n.tagName === "SELECT")[0];
  assert.equal(select.attrs["aria-label"], "默认来源");
  assert.deepEqual(select.children.map((opt) => opt.attrs.value), ["", "gemini", "typesafe"]);
  assert.deepEqual(select.children.map((opt) => opt.textContent), ["跟随决策模型", "Google Gemini", "TypeSafe AI"]);

  const lastPost = () => JSON.parse(JSON.stringify(posts.at(-1)));

  // Changing default source saves immediately via POST /app/settings.
  select.value = "typesafe";
  await select.listeners.change[0]();
  await new Promise(setImmediate);
  assert.deepEqual(lastPost(), { path: "/app/settings", body: { version: 1, scorer: { default_source: "typesafe", allowed_dirs: ["/tmp/media"] } } });
  assert.equal(notice.textContent, "已保存");

  // Adding a directory invokes native picker then saves.
  const addBtn = root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "scorer-add-dir")[0];
  assert.equal(addBtn.attrs["aria-label"], "添加目录");
  await addBtn.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts.at(-2).path, "/app/settings/scorer/pick");
  assert.deepEqual(lastPost(), { path: "/app/settings", body: { version: 1, scorer: { default_source: "typesafe", allowed_dirs: ["/tmp/media", "/tmp/clips"] } } });
  assert.deepEqual(root.findAll((n) => n.tagName === "CODE").map((c) => c.textContent), ["/tmp/media", "/tmp/clips"]);

  // Cancelled picker writes nothing.
  const postCountBeforeCancel = posts.length;
  pickResult = { path: null };
  await root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "scorer-add-dir")[0].listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts.length, postCountBeforeCancel + 1);
  assert.equal(posts.at(-1).path, "/app/settings/scorer/pick");

  // Removing a directory saves updated list.
  const removeBtns = root.findAll((n) => n.tagName === "BUTTON" && n.className.includes("scorer-dir-remove"));
  assert.equal(removeBtns[0].attrs["aria-label"], "移除 /tmp/media");
  await removeBtns[0].listeners.click[0]();
  await new Promise(setImmediate);
  assert.deepEqual(lastPost(), { path: "/app/settings", body: { version: 1, scorer: { default_source: "typesafe", allowed_dirs: ["/tmp/clips"] } } });

  // Without keys only "跟随决策模型" is offered, but the saved source keeps showing as selected;
  // a rejected write keeps the saved list and reports the error.
  keys = { gemini: false, openai: false, typesafe: false, openrouter: false, custom: false, perplexity: false };
  await context.window.AgentNaveScorerSettings.load();
  const previewSelect = root.findAll((n) => n.tagName === "SELECT")[0];
  assert.deepEqual(previewSelect.children.map((opt) => opt.attrs.value), ["", "typesafe"]);
  assert.deepEqual(previewSelect.children.map((opt) => opt.textContent), ["跟随决策模型", "TypeSafe AI"]);
  assert.equal(previewSelect.value, "typesafe");

  saveError = "预览版只读：请在正式版里保存改动";
  await root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "scorer-add-dir")[0].listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(notice.textContent, "预览版只读：请在正式版里保存改动");
  assert.deepEqual(root.findAll((n) => n.tagName === "CODE").map((c) => c.textContent), ["/tmp/clips"]);
});

test("scorer-settings shows scorer_error when only scorer is broken and remains fixable", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "scorer-settings" ? root : id === "notice" ? notice : id === "pane-scorer" ? pane : null),
      L: (zh) => zh,
      load: async (path) => {
        if (path === "/app/settings") return {
          settings: { version: 1, max_running: 6, scorer: { default_source: null, allowed_dirs: [] } },
          error: null,
          scorer_error: "settings.json 格式错误：scorer.default_source 必须为 null 或在用的决策来源名",
        };
        if (path === "/app/seats") return {
          providers: [{ id: "gemini", name_zh: "Google Gemini", name_en: "Google Gemini" }],
          keys: { gemini: true },
        };
        return {};
      },
      post: async (path, body) => {
        posts.push({ path, body });
        return { saved: true };
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../scorer-settings.js`, "utf8"), context);
  await context.window.AgentNaveScorerSettings.load();
  assert.match(notice.textContent, /scorer\.default_source/);
  assert.equal(notice.className.split(/\s+/).includes("error"), true);

  const select = root.findAll((n) => n.tagName === "SELECT")[0];
  assert.equal(Boolean(select.attrs.disabled), false);
  select.value = "gemini";
  await select.listeners.change[0]();
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts[0])), {
    path: "/app/settings",
    body: { version: 1, scorer: { default_source: "gemini", allowed_dirs: [] } },
  });
  assert.equal(notice.textContent, "已保存");
  assert.equal(notice.className.split(/\s+/).includes("error"), false);
});

test("settings side column names sections by what they hold and marks only the save-bar sections", () => {
  const html = readFileSync(`${__dirname}/../settings.html`, "utf8");
  const css = readFileSync(`${__dirname}/../settings.css`, "utf8");
  const nav = [...html.matchAll(/<a draggable="false" id="nav-([a-z]+)" href="#\1"[^>]*>([^<]+)</g)].map((m) => [m[1], m[2]]);
  assert.deepEqual(nav.slice(0, 5), [["hosts", "主助手"], ["bots", "专业员工"], ["members", "客户端与环境"], ["decision", "决策模型"], ["memory", "通用记忆"]]);
  assert.deepEqual(nav.slice(5, 8), [["orchestration", "编排与工位"], ["advanced", "评审规则"], ["scorer", "打分器"]], "the two sections sharing a save bar sit together");
  assert.match(html, /<section id="pane-decision"[^>]*>\s*<header class="s-head"><h1 class="s-head-title" data-en="Decision model">决策模型<\/h1><span class="s-save-mode" data-en="Applies after saving">保存后生效<\/span><\/header>\s*<div id="decision-settings"><\/div>/, "no redundant subtitle on decision model page");
  for (const [id] of nav) {
    assert.match(html, new RegExp(`<section id="pane-${id}"`), `${id} keeps its pane`);
    assert.match(css, new RegExp(`#nav-${id} \\{ --nav-icon: url\\(`), `${id} has a glyph`);
  }
  const marked = [...html.matchAll(/<section id="pane-([a-z]+)"[^>]*>\s*<header class="s-head">(?:(?!<\/header>).)*s-save-mode/gs)].map((m) => m[1]);
  assert.deepEqual(marked, ["decision", "orchestration", "advanced"]);
  const js = readFileSync(`${__dirname}/../settings.js`, "utf8");
  assert.match(js, /"#voice-settings": "voice", "#updates": "about", "#skills": "advanced"/, "old links still land");
});

test("settings layout wraps row segment controls and anchors label/title tooltips without clipping sticky layout", () => {
  const layoutCss = readFileSync(`${__dirname}/../settings-layout.css`, "utf8");
  const settingsCss = readFileSync(`${__dirname}/../settings.css`, "utf8");
  assert.match(
    layoutCss,
    /\.s-row \.segment-control\s*\{[^}]*flex-wrap:\s*wrap;[^}]*max-width:\s*100%;/,
    "row segment controls wrap before overflowing at mid-size widths like 800px",
  );
  assert.match(
    layoutCss,
    /:is\(\.s-label,\s*\.s-title,\s*\.seat-row-lead\):has\(>\s*\.setting-tip:not\(\.end\)\)\s*\{\s*position:\s*relative;\s*\}/,
    "label/title/seat containers anchor non-end tooltips to their start edge",
  );
  assert.match(
    layoutCss,
    /:is\(\.s-label,\s*\.s-title,\s*\.seat-row-lead\)\s*>\s*\.setting-tip:not\(\.end\)\s*\{\s*position:\s*static;\s*\}/,
    "non-end tooltips inside label/title/seat containers do not anchor past the right edge",
  );
  assert.match(settingsCss, /body\.settings-page\s*\{\s*overflow-x:\s*clip;\s*\}/, "keeps sticky bars working");
});

test("compact switch rows and rule-file-row styles keep controls aligned without CSP violations", () => {
  const layoutCss = readFileSync(`${__dirname}/../settings-layout.css`, "utf8");
  const settingsCss = readFileSync(`${__dirname}/../settings.css`, "utf8");
  const advancedJs = readFileSync(`${__dirname}/../advanced.js`, "utf8");
  assert.match(layoutCss, /\.s-row\.is-compact\s*\{[^}]*min-height:\s*44px;/);
  assert.match(settingsCss, /\.s-row\.rule-file-row\s*\{[^}]*min-height:\s*40px;/);
  assert.match(settingsCss, /\.rule-file-path\s*\{[^}]*text-overflow:\s*ellipsis;\s*white-space:\s*nowrap;/);
  assert.match(settingsCss, /\.s-row\.rule-file-row\s*>\s*\.s-control\s*>\s*\.rule-state\s*\{[^}]*flex:\s*0 1 auto;/);
  assert.match(
    settingsCss,
    /@media\s*\(max-width:\s*600px\)[\s\S]*\.s-row\.rule-file-row\s*>\s*\.s-control\s*>\s*\.rule-state\s*\{[^}]*white-space:\s*normal;\s*overflow-wrap:\s*anywhere;/,
  );
  assert.match(advancedJs, /className:\s*`rule-state \$\{state\[0\]\}`,\s*title:\s*state\[1\]/);
  assert.match(settingsCss, /\.s-row\s*>\s*\.memory-root-control\s*\{\s*width:\s*100%;\s*\}/);
  assert.doesNotMatch(settingsCss, /\.memory-boss-(row|label)/);

  // isolated-cleanup-settings mixes switches with the idle segment row, so switches compact without breaking column alignment.
  const cleanupRoot = h("div"), notice = h("div");
  const cleanupCtx = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "isolated-cleanup-settings" ? cleanupRoot : id === "notice" ? notice : null),
      L: (zh) => zh,
      load: async () => ({ preferences: { isolated_cleanup: { merged: true, unchanged: false, idle_days: 14, workspace_deleted: false } } }),
      post: async () => ({}),
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  const cleanupSrc = readFileSync(`${__dirname}/../isolated-cleanup-settings.js`, "utf8");
  assert.doesNotMatch(cleanupSrc, /innerHTML|insertAdjacentHTML|\.style\./);
  vm.runInContext(cleanupSrc, cleanupCtx);
  return cleanupCtx.window.AgentNaveIsolatedCleanupSettings.load().then(() => {
    assert.equal(cleanupRoot.children.length, 4);
    assert.equal(cleanupRoot.children[0].className, "s-row is-compact");
    assert.equal(cleanupRoot.children[1].className, "s-row is-compact");
    assert.equal(cleanupRoot.children[2].className, "s-row");
    assert.equal(cleanupRoot.children[3].className, "s-row is-compact");
  });
});

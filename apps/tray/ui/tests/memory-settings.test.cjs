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
    textContent: "",
    value: "",
    checked: false,
    disabled: false,
    hidden: false,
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
    findAll(pred, out = []) {
      if (pred(this)) out.push(this);
      for (const c of this.children) if (c && typeof c === "object" && c.findAll) c.findAll(pred, out);
      return out;
    },
  };
}

function h(spec, props = {}, ...kids) {
  const [tag, ...cls] = spec.split(".");
  assert.ok(!tag.includes("#"), `common.js h() does not parse #id in tag: ${spec}`);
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

test("memory-settings renders root path, picker relocate flow, and grouped boss toggles without subtitles", async () => {
  const settingsHtml = readFileSync(`${__dirname}/../settings.html`, "utf8");
  assert.match(settingsHtml, /<script src="\.\/memory-settings\.js" defer><\/script>/);
  assert.match(settingsHtml, /id="nav-memory"[^>]*href="#memory"[^>]*data-en="General memory">通用记忆</);
  assert.match(
    settingsHtml,
    /<section id="pane-memory"[^>]*>\s*<header class="s-head"><h1 class="s-head-title"[^>]*>通用记忆<\/h1><\/header>\s*<div id="memory-settings"><\/div>\s*<div id="memory-dream" class="s-group"><\/div>\s*<\/section>/,
    "no redundant subtitle in pane-memory",
  );

  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  let state = {
    root: "/Users/me/.agentnave-bots",
    configured_root: null,
    apps: { claude: true, grok: true, codex: true, zcode: false },
    bosses: [
      { keys: ["claude", "grok"], labels: ["Claude Code", "Grok"], ids: ["claude", "grok"], mark: "claude", enabled: true },
      { keys: ["codex"], labels: ["Codex"], ids: ["codex"], mark: "codex", enabled: true },
      { keys: ["zcode"], labels: ["ZCode"], ids: ["zcode"], mark: "zcode", enabled: false },
    ],
    error: null,
    memory_error: null,
  };
  let pickResult = { path: "/Users/me/Vault/memory" };
  let relocateErr = null;

  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      hostTile: (mark) => h("span.host-tile", { "data-mark": mark }),
      load: async (path) => {
        if (path === "/app/memory") return structuredClone(state);
        return {};
      },
      post: async (path, body) => {
        posts.push({ path, body });
        if (path === "/app/memory/pick") return pickResult;
        if (path === "/app/memory/relocate") {
          if (relocateErr) throw new Error(relocateErr);
          state = { ...state, root: body.target, configured_root: body.target };
          return { ok: true, root: body.target, copied_files: 3, failures: [] };
        }
        if (path === "/app/settings" && body.memory) {
          state = {
            ...state,
            configured_root: body.memory.root,
            apps: { ...body.memory.apps },
            bosses: state.bosses.map((b) => ({ ...b, enabled: Boolean(body.memory.apps[b.keys[0]]) })),
          };
          return { saved: true };
        }
        return {};
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });

  const src = readFileSync(`${__dirname}/../memory-settings.js`, "utf8");
  assert.doesNotMatch(src, /innerHTML|insertAdjacentHTML|\.style\./);
  vm.runInContext(src, context);
  await context.window.AgentNaveMemorySettings.load();

  // No free-text inputs; only checkbox toggles + relocate button.
  assert.equal(root.findAll((n) => n.tagName === "INPUT" && n.attrs.type !== "checkbox").length, 0);
  const code = root.findAll((n) => n.tagName === "CODE" && n.attrs.id === "memory-root-path")[0];
  assert.equal(code.textContent, "/Users/me/.agentnave-bots");

  // One toggle per boss group; Claude Code + Grok share a single switch.
  const toggles = root.findAll((n) => n.tagName === "INPUT" && n.attrs.type === "checkbox");
  assert.equal(toggles.length, 3);
  assert.equal(toggles[0].attrs["aria-label"], "Claude Code、Grok");
  assert.equal(toggles[0].checked, true);
  assert.equal(toggles[2].attrs["aria-label"], "ZCode");
  assert.equal(toggles[2].checked, false);

  // Toggling shared Claude+Grok switch saves both keys via POST /app/settings.
  toggles[0].checked = false;
  await toggles[0].listeners.change[0]();
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), {
    path: "/app/settings",
    body: {
      version: 1,
      memory: {
        root: null,
        apps: { claude: false, grok: false, codex: true, zcode: false },
      },
    },
  });
  assert.equal(notice.textContent, "已保存");

  // Relocate invokes picker then /app/memory/relocate and updates displayed path.
  const relocBtn = root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "memory-relocate")[0];
  await relocBtn.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts.at(-2).path, "/app/memory/pick");
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), {
    path: "/app/memory/relocate",
    body: { target: "/Users/me/Vault/memory" },
  });
  assert.equal(root.findAll((n) => n.tagName === "CODE")[0].textContent, "/Users/me/Vault/memory");
  assert.equal(notice.textContent, "已迁移到新目录，原目录已保留");

  // Cancelled picker triggers no relocate.
  const countBeforeCancel = posts.length;
  pickResult = { path: null };
  await root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "memory-relocate")[0].listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts.length, countBeforeCancel + 1);
  assert.equal(posts.at(-1).path, "/app/memory/pick");

  // Rejected relocate (e.g. non-empty target dir) reports error and preserves existing root.
  pickResult = { path: "/Users/me/nonempty" };
  relocateErr = "目标目录非空，请选择空目录";
  await root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === "memory-relocate")[0].listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(notice.textContent, "目标目录非空，请选择空目录");
  assert.equal(notice.className.split(/\s+/).includes("error"), true);
  assert.equal(root.findAll((n) => n.tagName === "CODE")[0].textContent, "/Users/me/Vault/memory");
});

test("memory-settings shows memory_error while keeping controls fixable", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async () => ({
        root: "/Users/me/.agentnave-bots",
        configured_root: null,
        apps: { codex: true },
        bosses: [{ keys: ["codex"], labels: ["Codex"], ids: ["codex"], mark: "codex", enabled: true }],
        error: null,
        memory_error: "settings.json 格式错误：memory.apps 必须为对象，值为 true 或 false",
      }),
      post: async (path, body) => {
        posts.push({ path, body });
        return { saved: true };
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  assert.match(notice.textContent, /memory\.apps/);
  assert.equal(notice.className.split(/\s+/).includes("error"), true);
  const toggle = root.findAll((n) => n.tagName === "INPUT" && n.attrs.type === "checkbox")[0];
  assert.equal(toggle.disabled, false);
  toggle.checked = false;
  await toggle.listeners.change[0]();
  await new Promise(setImmediate);
  assert.equal(posts[0].path, "/app/settings");
  assert.equal(notice.textContent, "已保存");
});

test("memory-settings folds unowned legacy clean-account permissions beside the folders", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async () => ({
        root: "/Users/me/.agentnave-memory",
        configured_root: null,
        apps: {},
        bosses: [],
        legacy_clean_permissions: [{
          account_id: "c1",
          message: "独立环境「c1」（claude）的 /a/c1/settings.json 仍保留 permissions.additionalDirectories，未自动撤销。",
        }],
        error: null,
        memory_error: null,
      }),
      post: async () => ({}),
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  const fold = () => root.findAll((n) => n.tagName === "DETAILS");
  const warns = () => root.findAll((n) => n.className.split(" ").includes("memory-legacy-perm"));
  assert.equal(root.findAll((n) => n.className.includes("is-warn")).length, 0);
  assert.equal(fold().length, 1);
  assert.equal(Boolean(fold()[0].open), false);
  assert.match(fold()[0].children[0].textContent, /独立环境仍有目录访问权限/);
  assert.equal(warns().length, 1);
  assert.match(warns()[0].textContent, /\/a\/c1\/settings\.json.*未自动撤销/);

  // A redraw (refocus, re-entry) keeps what the reader opened.
  fold()[0].open = true;
  fold()[0].listeners.toggle[0]();
  await context.window.AgentNaveMemorySettings.load();
  assert.equal(fold()[0].open, true);
});

test("memory-settings keeps general memory and specialist roots apart and switches specialists via the tray", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  let state = {
    root: "/Users/me/.agentnave-memory",
    configured_root: null,
    bots_root: "/Users/me/.agentnave-bots",
    bots_version: 2,
    bots_error: null,
    bots_migration: null,
    apps: {},
    bosses: [],
    error: null,
    memory_error: null,
  };
  let switchErr = null;
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async () => structuredClone(state),
      post: async (path, body) => {
        posts.push({ path, body });
        if (path === "/app/memory/pick") return { path: "/Volumes/disk/specialists" };
        if (path === "/app/bots/root") {
          if (switchErr) throw new Error(switchErr);
          state = { ...state, bots_root: body.target, bots_version: 3 };
          return { ok: true, root: body.target };
        }
        return {};
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  const label = (id) => root.findAll((n) => n.attrs.id === id)[0].textContent;
  const code = (id) => root.findAll((n) => n.tagName === "CODE" && n.attrs.id === id)[0].textContent;
  const button = (id) => root.findAll((n) => n.tagName === "BUTTON" && n.attrs.id === id)[0];
  const notes = () => root.findAll((n) => n.className.includes("specialist-root-note"));
  assert.equal(label("memory-root-label"), "通用记忆");
  assert.equal(label("specialist-root-label"), "专业员工");
  assert.equal(code("memory-root-path"), "/Users/me/.agentnave-memory");
  assert.equal(code("specialist-root-path"), "/Users/me/.agentnave-bots");
  // An old-format file raises no alert; one line beside the folder says what switching does.
  const upgrade = () => root.findAll((n) => n.className.includes("specialist-upgrade-note"));
  for (const bots_version of [1, 2]) {
    state = { ...state, bots_version };
    await context.window.AgentNaveMemorySettings.load();
    assert.equal(notes().length, 0);
    assert.equal(upgrade().length, 1);
    assert.match(upgrade()[0].children[0].textContent, /旧版应用不能再写入员工经验/);
  }
  assert.equal(posts.length, 0);

  await button("specialist-relocate").listeners.click[0]();
  await new Promise(setImmediate);
  assert.deepEqual(posts.map((p) => p.path), ["/app/memory/pick", "/app/bots/root"]);
  assert.deepEqual(JSON.parse(JSON.stringify(posts[1].body)), { target: "/Volumes/disk/specialists" });
  assert.equal(code("specialist-root-path"), "/Volumes/disk/specialists");
  assert.equal(code("memory-root-path"), "/Users/me/.agentnave-memory");
  assert.equal(notes().length, 0);
  assert.equal(upgrade().length, 0);

  // A refused switch keeps the shown root and reports why.
  switchErr = "员工根目录不能与通用记忆根相同或互相包含";
  await button("specialist-relocate").listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(notice.textContent, switchErr);
  assert.equal(code("specialist-root-path"), "/Volumes/disk/specialists");

  // An unfinished move disables the switch and shows the tray's verdict.
  state = { ...state, bots_migration: "专业员工根目录正在迁移或上次迁移未核验完成" };
  await context.window.AgentNaveMemorySettings.load();
  assert.equal(button("specialist-relocate").disabled, true);
  assert.equal(button("memory-relocate").disabled, false);
  assert.match(notes()[0].children[0].textContent, /未核验完成/);
  assert.match(notes()[0].className, /is-warn/);

  // A damaged file stays in plain sight too, without the upgrade line.
  state = { ...state, bots_migration: null, bots_version: null, bots_error: "bots.json 损坏" };
  await context.window.AgentNaveMemorySettings.load();
  assert.match(notes()[0].children[0].textContent, /损坏/);
  assert.equal(upgrade().length, 0);
});

test("memory-dream lists the last run by specialist display name, falling back to the id", async () => {
  const settingsHtml = readFileSync(`${__dirname}/../settings.html`, "utf8");
  assert.match(settingsHtml, /<script src="\.\/memory-dream\.js" defer><\/script>/);

  const root = h("div"), notice = h("div"), pane = h("section");
  const state = {
    schedule: { version: 1, enabled: false, time: "23:30", seat: "seat-a", prefilter: false },
    seats: [{ id: "seat-a", label: "工位 A" }],
    running: false,
    error: null,
    names: { video: "视频制作师" },
    last: { day: "2026-12-13", trigger: "auto", state: "finished", error: null, items: [
      { bot: null, scope: "general", status: "completed", summary: "改了 2 行" },
      { bot: "video", scope: "p-1", status: "failed", summary: "范围已不存在" },
      { bot: "nameless", scope: "p-2", status: "unknown", summary: "" },
    ] },
  };
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async (path) => (path === "/app/memory/dream" ? structuredClone(state) : {}),
      post: async () => ({}),
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    setTimeout,
    clearTimeout,
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  await context.window.AgentNaveMemoryDream.load();

  const rows = root.findAll((n) => typeof n.className === "string" && n.className.split(" ").includes("dream-item"));
  const names = rows.map((row) => row.findAll((n) => n.className === "dream-item-name")[0].textContent);
  assert.deepEqual(names, ["通用记忆", "视频制作师", "nameless"]);
  const badges = rows.map((row) => row.findAll((n) => n.className.startsWith("badge "))[0].textContent);
  // A failure or an unknown outcome never reads as done.
  assert.deepEqual(badges, ["已完成", "失败", "结果未知"]);
});

function createDreamHarness({ state, settings = {}, lang = "zh", onLoad = null }) {
  const root = h("div"), notice = h("div"), pane = h("section");
  root.contains = (target) => root.findAll((n) => n === target).length > 0;
  const posts = [];
  const winListeners = {};
  const docListeners = {};
  const timers = [];
  let nextTimerId = 1;
  let current = structuredClone(state);
  const doc = {
    hidden: false,
    activeElement: null,
    addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
  };
  const S = {
    PROVIDERS: ["codex", "claude", "deepseek"],
    PROVIDER_NAMES: { codex: "Codex", claude: "Claude Code", deepseek: "DeepSeek" },
    SCENE_IDS: ["task", "discussion"],
    incDocVersion() {},
    detected: {},
    currentDoc: { version: 1, clis: {}, modes: {} },
    accounts: [],
    clean: [],
    defaultLabels: {},
    accountsError: null,
    share() {},
    ...settings,
  };
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh, en) => (lang === "en" ? en : zh),
      modelName: (id) => id.replace(/^codex\//, ""),
      settings: S,
      load: async (path) => {
        if (onLoad) return onLoad(path, () => structuredClone(current));
        return path === "/app/memory/dream" ? structuredClone(current) : {};
      },
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        if (path === "/app/memory/dream/settings") {
          current = { ...current, schedule: structuredClone(body) };
          return structuredClone(current);
        }
        if (path === "/app/memory/dream/run") {
          return structuredClone(current);
        }
        return {};
      },
    },
    document: doc,
    addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      timers.push({ id, fn, delay });
      return id;
    },
    clearTimeout(id) {
      const idx = timers.findIndex((t) => t.id === id);
      if (idx >= 0) timers.splice(idx, 1);
    },
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  const src = readFileSync(`${__dirname}/../memory-dream.js`, "utf8");
  assert.doesNotMatch(src, /innerHTML|insertAdjacentHTML|\.style\./);
  vm.runInContext(src, context);
  const byClass = (cls) => root.findAll((n) => typeof n.className === "string" && n.className.split(" ").includes(cls));
  const selects = () => ({
    cli: byClass("dream-cli")[0],
    model: byClass("dream-model")[0],
    effort: byClass("dream-effort")[0],
  });
  const timeInput = () => byClass("dream-time")[0];
  const dreamNowBtn = () => root.findAll((n) => n.tagName === "BUTTON")[0];
  const toggles = () => root.findAll((n) => n.tagName === "INPUT" && n.attrs.type === "checkbox");
  const note = () => byClass("dream-note")[0] || null;
  const flush = () => new Promise(setImmediate);
  const fireNextTimer = async () => {
    const entry = timers.shift();
    if (entry) {
      entry.fn();
      await flush();
    }
  };
  return {
    context, root, notice, pane, doc, posts, winListeners, docListeners, timers, byClass, selects, timeInput,
    dreamNowBtn, toggles, note, flush, fireNextTimer, setState: (s) => { current = structuredClone(s); },
  };
}

test("memory-dream configures direct CLI/account/model/effort without any seats and preserves choices across refreshes", async () => {
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: null, account: null, model: null, effort: null, prefilter: false },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: {
      detected: {
        codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["low", "medium", "high"] }, { id: "gpt-5.4-mini", efforts: [] }], native: { model: "gpt-5.4", effort: "medium" } },
        claude: { installed: true, models: [{ id: "claude-sonnet-4-6", efforts: ["low", "high"] }], native: { model: "claude-sonnet-4-6" } },
        deepseek: { installed: false, models: [] },
      },
      accounts: [{ id: "work", provider: "claude", label: "工作号" }],
      clean: [{ id: "c1", provider: "claude", label: "独立号", kind: "clean" }],
      defaultLabels: { claude: "个人号" },
    },
  });

  await harness.context.window.AgentNaveMemoryDream.load();
  // No seat picker exists; unset state disables Dream now and Daily toggle.
  assert.equal(harness.byClass("dream-seat").length, 0);
  assert.equal(harness.dreamNowBtn().disabled, true);
  assert.equal(harness.toggles()[0].disabled, true);
  assert.equal(harness.posts.length, 0);

  // CLI menu lists installed providers & accounts (default + named + clean), not uninstalled ones.
  const cliValues = harness.selects().cli.children.map((o) => o.attrs.value);
  assert.deepEqual(cliValues, ["", "codex", "claude", "claude@work", "claude@c1"]);
  assert.match(harness.selects().cli.children[2].textContent, /个人号/);
  assert.match(harness.selects().cli.children[3].textContent, /工作号/);
  assert.match(harness.selects().cli.children[4].textContent, /独立号 · 干净/);

  // Pick claude@work -> enters pending draft without saving an unchosen model.
  harness.selects().cli.value = "claude@work";
  await harness.selects().cli.listeners.change[0]();
  assert.equal(harness.posts.length, 0);
  assert.equal(harness.selects().cli.value, "claude@work");
  assert.equal(harness.selects().model.value, "");
  assert.equal(harness.selects().model.disabled, false);
  assert.equal(harness.selects().effort.disabled, true);
  assert.equal(harness.dreamNowBtn().disabled, true);
  assert.equal(harness.toggles()[0].disabled, true);
  assert.match(harness.note().textContent, /选定具体模型后保存/);

  // Refresh/polling while draft is pending preserves the draft.
  await harness.context.window.AgentNaveMemoryDream.load();
  assert.equal(harness.selects().cli.value, "claude@work");
  assert.equal(harness.selects().model.value, "");
  assert.equal(harness.posts.length, 0);

  // Pick concrete model -> saves once atomically with seat: null and effort: null (native default).
  harness.selects().model.value = "claude-sonnet-4-6";
  await harness.selects().model.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1), {
    path: "/app/memory/dream/settings",
    body: {
      version: 1, enabled: false, time: "23:30",
      seat: null, provider: "claude", account: "work", model: "claude-sonnet-4-6", effort: null,
      prefilter: false,
    },
  });
  assert.equal(harness.note(), null);
  assert.equal(harness.dreamNowBtn().disabled, false);
  assert.equal(harness.toggles()[0].disabled, false);

  // Pick explicit effort "high", then switch account on same CLI -> preserves model & effort.
  harness.selects().effort.value = "high";
  await harness.selects().effort.listeners.change[0]();
  await harness.flush();
  assert.equal(harness.posts.at(-1).body.effort, "high");

  harness.selects().cli.value = "claude";
  await harness.selects().cli.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: false, time: "23:30",
    seat: null, provider: "claude", account: null, model: "claude-sonnet-4-6", effort: "high",
    prefilter: false,
  });

  // Switch to codex -> enters pending draft without overwriting saved claude choice until a model is picked.
  const postsBeforeSwitch = harness.posts.length;
  harness.selects().cli.value = "codex";
  await harness.selects().cli.listeners.change[0]();
  assert.equal(harness.posts.length, postsBeforeSwitch);
  assert.equal(harness.selects().model.value, "");
  assert.equal(harness.dreamNowBtn().disabled, true);

  // Pick gpt-5.4 -> saves codex + gpt-5.4 with effort: null (native default).
  harness.selects().model.value = "gpt-5.4";
  await harness.selects().model.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: false, time: "23:30",
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
    prefilter: false,
  });
  assert.match(harness.selects().effort.children[0].textContent, /原生默认（medium）/);

  // Pick a model without effort levels -> effort select disabled and effort stays null.
  harness.selects().model.value = "gpt-5.4-mini";
  await harness.selects().model.listeners.change[0]();
  await harness.flush();
  assert.equal(harness.posts.at(-1).body.model, "gpt-5.4-mini");
  assert.equal(harness.posts.at(-1).body.effort, null);
  assert.equal(harness.selects().effort.disabled, true);

  // Refresh / model-names / accounts-changed never mutate or post settings.
  const postsBefore = harness.posts.length;
  await harness.context.window.AgentNaveMemoryDream.load();
  for (const fn of harness.winListeners["agentnave:model-names"] || []) fn();
  for (const fn of harness.winListeners["agentnave:accounts-changed"] || []) fn();
  assert.equal(harness.posts.length, postsBefore);
  assert.equal(harness.selects().cli.value, "codex");
  assert.equal(harness.selects().model.value, "gpt-5.4-mini");

  // Clearing CLI resets direct fields and disables schedule.
  harness.selects().cli.value = "";
  await harness.selects().cli.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: false, time: "23:30",
    seat: null, provider: null, account: null, model: null, effort: null,
    prefilter: false,
  });
  assert.equal(harness.dreamNowBtn().disabled, true);
});

test("memory-dream keeps legacy seat readable without a seat picker and atomically removes seat on direct re-selection", async () => {
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, time: "23:30", seat: "seat-a", prefilter: false },
      seats: [{ id: "seat-a", label: "工位 A", model: "gpt-5.4" }],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: {
      detected: {
        codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium", "high"] }] },
      },
    },
  });

  await harness.context.window.AgentNaveMemoryDream.load();
  assert.equal(harness.byClass("dream-seat").length, 0);
  assert.match(harness.note().textContent, /当前沿用旧工位：工位 A · gpt-5\.4/);
  assert.equal(harness.dreamNowBtn().disabled, false);

  // Saving prefilter preserves legacy seat without mixing direct fields.
  const prefilterToggle = harness.toggles()[1];
  prefilterToggle.checked = true;
  await prefilterToggle.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: true, time: "23:30",
    seat: "seat-a", provider: null, account: null, model: null, effort: null,
    prefilter: true,
  });

  // Picking codex alone does NOT overwrite legacy seat or start runs until concrete model is chosen.
  const postsBeforeCli = harness.posts.length;
  harness.selects().cli.value = "codex";
  await harness.selects().cli.listeners.change[0]();
  assert.equal(harness.posts.length, postsBeforeCli);
  assert.equal(harness.dreamNowBtn().disabled, true);
  assert.match(harness.note().textContent, /保持原旧工位/);

  // Picking concrete model atomically removes legacy seat and saves.
  harness.selects().model.value = "gpt-5.4";
  await harness.selects().model.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: true, time: "23:30",
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
    prefilter: true,
  });
  assert.equal(harness.note(), null);
});

test("memory-dream warns on unavailable legacy seat or direct choice without silently replacing it", async () => {
  // 1. Missing legacy seat
  const legacyHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, time: "23:30", seat: "seat-gone", prefilter: false },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: {
      detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: [] }] } },
    },
  });
  await legacyHarness.context.window.AgentNaveMemoryDream.load();
  assert.equal(legacyHarness.posts.length, 0);
  assert.match(legacyHarness.note().textContent, /seat-gone.*不可用/);
  assert.equal(legacyHarness.dreamNowBtn().disabled, true);
  // Daily toggle stays enabled so user can turn off an already-enabled schedule.
  assert.equal(legacyHarness.toggles()[0].disabled, false);

  // 2. Direct choice loaded before S.detected arrives -> no false error; after catalog arrives, flags removed account & unsupported effort.
  const directHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: "claude", account: "deleted-acc", model: "claude-sonnet-4-6", effort: "ultra", prefilter: false },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: { detected: {} },
  });
  await directHarness.context.window.AgentNaveMemoryDream.load();
  assert.equal(directHarness.note(), null);
  assert.equal(directHarness.selects().cli.value, "claude@deleted-acc");
  assert.equal(directHarness.selects().model.value, "claude-sonnet-4-6");
  assert.equal(directHarness.selects().effort.value, "ultra");
  assert.equal(directHarness.posts.length, 0);

  // Catalog arrives -> shows unavailability warning without modifying saved values.
  directHarness.context.AN.settings.detected = {
    claude: { installed: true, models: [{ id: "claude-sonnet-4-6", efforts: ["low", "high"] }] },
  };
  directHarness.context.window.AgentNaveMemoryDream.render();
  assert.equal(directHarness.posts.length, 0);
  assert.match(directHarness.note().textContent, /deleted-acc.*已移除/);
  assert.equal(directHarness.selects().cli.value, "claude@deleted-acc");
  assert.equal(directHarness.selects().effort.value, "ultra");
  assert.equal(directHarness.dreamNowBtn().disabled, true);
  assert.equal(directHarness.toggles()[0].disabled, true);

  // 3. Unsupported effort on valid CLI/model can be cleared back to native default.
  directHarness.setState({
    schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: "claude", account: null, model: "claude-sonnet-4-6", effort: "ultra", prefilter: false },
    seats: [],
    running: false,
    error: null,
    names: {},
    last: null,
  });
  await directHarness.context.window.AgentNaveMemoryDream.load();
  assert.match(directHarness.note().textContent, /推理档「ultra」不被当前模型支持/);
  assert.equal(directHarness.dreamNowBtn().disabled, true);
  directHarness.selects().effort.value = "";
  await directHarness.selects().effort.listeners.change[0]();
  await directHarness.flush();
  assert.equal(directHarness.posts.at(-1).body.effort, null);
  assert.equal(directHarness.note(), null);
  assert.equal(directHarness.dreamNowBtn().disabled, false);
});

test("memory-dream aligns with catalog.rs alias matching, allows re-picking an expired model, and preserves drafts/notes across polling", async () => {
  // 1. Alias model id (codex/gpt-5.4 when probe lists gpt-5.4 with alias) matches catalog.rs and member-models.js.
  const aliasHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: "codex", account: null, model: "codex/gpt-5.4", effort: "high", prefilter: false },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: {
      detected: {
        codex: { installed: true, models: [{ id: "gpt-5.4", aliases: ["codex/gpt-5.4"], efforts: ["medium", "high"] }] },
      },
    },
  });
  await aliasHarness.context.window.AgentNaveMemoryDream.load();
  assert.equal(aliasHarness.note(), null);
  assert.equal(aliasHarness.dreamNowBtn().disabled, false);
  assert.equal(aliasHarness.selects().model.value, "gpt-5.4");
  assert.equal(aliasHarness.selects().effort.value, "high");

  // 2. Expired/unlisted model is flagged, effort stays disabled, and re-picking a valid model recovers cleanly (keeping supported effort).
  const expiredHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: "codex", account: null, model: "gpt-old", effort: "high", prefilter: false },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: {
      detected: {
        codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium", "high"] }] },
      },
    },
  });
  await expiredHarness.context.window.AgentNaveMemoryDream.load();
  assert.match(expiredHarness.note().textContent, /当前不可用/);
  assert.equal(expiredHarness.dreamNowBtn().disabled, true);
  assert.equal(expiredHarness.selects().effort.disabled, true);
  expiredHarness.selects().model.value = "gpt-5.4";
  await expiredHarness.selects().model.listeners.change[0]();
  await expiredHarness.flush();
  assert.deepEqual(expiredHarness.posts.at(-1).body, {
    version: 1, enabled: false, time: "23:30",
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: "high",
    prefilter: false,
  });
  assert.equal(expiredHarness.note(), null);
  assert.equal(expiredHarness.dreamNowBtn().disabled, false);

  // 3. Polling while running preserves unavailable item/legacy note, keeps focused select intact, and keeps unfinished time draft.
  const pollHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, time: "23:30", seat: "seat-a", prefilter: false },
      seats: [{ id: "seat-a", label: "工位 A", model: "gpt-5.4" }],
      running: true,
      error: null,
      names: {},
      last: { day: "2026-12-14", trigger: "manual", state: "running", error: null, items: [
        { bot: null, scope: "general", status: "running", summary: "" },
      ] },
    },
    settings: {
      detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
    },
  });
  await pollHarness.context.window.AgentNaveMemoryDream.load();
  const timeEl = pollHarness.timeInput();
  const cliEl = pollHarness.selects().cli;
  timeEl.value = "22:15";
  timeEl.listeners.input[0]();
  pollHarness.doc.activeElement = cliEl;

  // Poll arrives with completed item while user has cli select focused: controls stay mounted, run section updates.
  pollHarness.setState({
    schedule: { version: 1, enabled: true, time: "23:30", seat: "seat-a", prefilter: false },
    seats: [{ id: "seat-a", label: "工位 A", model: "gpt-5.4" }],
    running: false,
    error: null,
    names: {},
    last: { day: "2026-12-14", trigger: "manual", state: "finished", error: null, items: [
      { bot: null, scope: "general", status: "completed", summary: "改了 1 行" },
    ] },
  });
  await pollHarness.fireNextTimer();
  assert.equal(pollHarness.selects().cli, cliEl);
  assert.equal(pollHarness.timeInput().value, "22:15");
  assert.match(pollHarness.note().textContent, /当前沿用旧工位：工位 A · gpt-5\.4/);
  assert.equal(pollHarness.byClass("dream-item")[0].findAll((n) => n.className.startsWith("badge "))[0].textContent, "已完成");

  // Blur triggers deferred full render, still preserving unfinished timeDraft and legacy note.
  pollHarness.doc.activeElement = null;
  cliEl.listeners.blur[0]();
  assert.equal(pollHarness.timeInput().value, "22:15");
  assert.match(pollHarness.note().textContent, /当前沿用旧工位：工位 A · gpt-5\.4/);
});

test("memory-dream polls when visible with schedule enabled, avoids unchanged redraws and stale overwrites, and stops when hidden or disabled", async () => {
  let holdNextLoad = null;
  let loadCount = 0;
  const baseSchedule = {
    version: 1, enabled: false, time: "10:28",
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null, prefilter: false,
  };
  const harness = createDreamHarness({
    state: {
      schedule: baseSchedule,
      seats: [],
      running: false,
      error: null,
      names: { designer: "设计师" },
      last: {
        day: "2026-12-14", trigger: "manual", state: "finished", error: null,
        items: [{ bot: null, scope: "general", status: "completed", summary: "改了 1 行" }],
      },
    },
    settings: {
      detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
    },
    onLoad: async (_path, snapshot) => {
      loadCount += 1;
      if (holdNextLoad) {
        const snap = snapshot();
        const waiter = holdNextLoad;
        holdNextLoad = null;
        return await waiter(snap);
      }
      return snapshot();
    },
  });

  await harness.context.window.AgentNaveMemoryDream.load();
  // Idle with schedule disabled: no polling timer armed.
  assert.equal(harness.timers.length, 0);

  // Enabling daily schedule arms polling immediately while visible.
  harness.toggles()[0].checked = true;
  await harness.toggles()[0].listeners.change[0]();
  await harness.flush();
  assert.equal(harness.timers.length, 1);

  // Unchanged poll does NOT redraw controls or run status DOM nodes.
  const cliBefore = harness.selects().cli;
  const lastBefore = harness.byClass("dream-last")[0];
  await harness.fireNextTimer();
  assert.equal(harness.selects().cli, cliBefore);
  assert.equal(harness.byClass("dream-last")[0], lastBefore);
  assert.equal(harness.timers.length, 1);

  // Scheduled run starts on server: next poll updates status & disables Dream now while keeping controls mounted.
  harness.setState({
    schedule: { ...baseSchedule, enabled: true },
    seats: [],
    running: true,
    error: null,
    names: { designer: "设计师" },
    last: {
      day: "2026-12-14", trigger: "auto", state: "running", error: null,
      items: [{ bot: "designer", scope: "p-0123456789abcdef01234567", status: "running", summary: "" }],
    },
  });
  await harness.fireNextTimer();
  assert.equal(harness.selects().cli, cliBefore);
  assert.match(harness.byClass("dream-last")[0].textContent, /正在整理 2026-12-14/);
  assert.equal(harness.dreamNowBtn().disabled, true);
  assert.equal(harness.timers.length, 1);

  // Scheduled run finishes: next poll updates status & re-enables Dream now.
  harness.setState({
    schedule: { ...baseSchedule, enabled: true },
    seats: [],
    running: false,
    error: null,
    names: { designer: "设计师" },
    last: {
      day: "2026-12-14", trigger: "auto", state: "finished", error: null,
      items: [{ bot: "designer", scope: "p-0123456789abcdef01234567", status: "skipped", summary: "skipped: no_pending_sources (scope=p-0123456789abcdef01234567)" }],
    },
  });
  await harness.fireNextTimer();
  assert.equal(harness.dreamNowBtn().disabled, false);
  assert.equal(harness.byClass("dream-last")[0].textContent, "2026-12-14");

  // Stale in-flight poll response must NOT overwrite a newer save() result.
  let resolveStale = null;
  holdNextLoad = (snap) => new Promise((resolve) => { resolveStale = () => resolve(snap); });
  const pendingTimer = harness.timers.shift();
  pendingTimer.fn();
  await harness.flush();
  assert.equal(typeof resolveStale, "function");

  // User turns off schedule while stale poll is still in flight.
  harness.toggles()[0].checked = false;
  await harness.toggles()[0].listeners.change[0]();
  await harness.flush();
  assert.equal(harness.toggles()[0].checked, false);
  assert.equal(harness.timers.length, 0);

  // Stale poll resolves with old enabled=true snapshot -> ignored, toggle stays off, no polling re-armed.
  resolveStale();
  await harness.flush();
  assert.equal(harness.toggles()[0].checked, false);
  assert.equal(harness.timers.length, 0);

  // Re-enable schedule, then hide pane -> timer is cleared and no loads fire while hidden.
  harness.toggles()[0].checked = true;
  await harness.toggles()[0].listeners.change[0]();
  await harness.flush();
  assert.equal(harness.timers.length, 1);
  const loadsBeforeHide = loadCount;
  harness.pane.hidden = true;
  for (const fn of harness.winListeners.hashchange || []) fn();
  assert.equal(harness.timers.length, 0);
  assert.equal(loadCount, loadsBeforeHide);
});

test("memory-dream formats normal specialist outcomes in zh/en while preserving counts and raw failures", async () => {
  const scope = "p-0123456789abcdef01234567";
  const items = [
    {
      bot: "designer",
      scope,
      status: "skipped",
      summary: `skipped: no_verified_changes duplicates=0 kept_in_log=2 rejected=1 (scope=${scope})`,
    },
    {
      bot: "video",
      scope,
      status: "completed",
      summary: `completed: promoted=1 replaced=0 retracted=0 duplicates=0 kept_in_log=1 rejected=0 (scope=${scope})`,
    },
    {
      bot: "writer",
      scope,
      status: "skipped",
      summary: `skipped: no_pending_sources (scope=${scope})`,
    },
    {
      bot: "ops",
      scope,
      status: "completed",
      summary: `completed: recovered_partial_commit (scope=${scope})`,
    },
    {
      bot: "qa",
      scope,
      status: "failed",
      summary: `failed: invalid_model_json (scope=${scope})`,
    },
  ];
  const makeState = () => ({
    schedule: { version: 1, enabled: false, time: "23:30", seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null, prefilter: false },
    seats: [],
    running: false,
    error: null,
    names: { designer: "设计师", video: "视频", writer: "文案", ops: "运维", qa: "测试" },
    last: { day: "2026-12-14", trigger: "auto", state: "finished", error: null, items },
  });

  const zh = createDreamHarness({ state: makeState(), lang: "zh" });
  await zh.context.window.AgentNaveMemoryDream.load();
  const zhSummaries = zh.byClass("dream-item-summary").map((n) => n.textContent);
  assert.deepEqual(zhSummaries, [
    "未写入新方法 · 保留日志 2 条，未通过校验 1 条",
    "新增方法 1 条，保留日志 1 条",
    "没有待整理的新观察",
    "已恢复上次未完成写入",
    `failed: invalid_model_json (scope=${scope})`,
  ]);
  // Raw summary stays in tooltip for inspection.
  assert.equal(zh.byClass("dream-item")[0].attrs.title, items[0].summary);

  const en = createDreamHarness({ state: makeState(), lang: "en" });
  await en.context.window.AgentNaveMemoryDream.load();
  const enSummaries = en.byClass("dream-item-summary").map((n) => n.textContent);
  assert.deepEqual(enSummaries, [
    "No new methods · 2 kept in log, 1 rejected",
    "1 promoted, 1 kept in log",
    "No new observations",
    "Recovered partial commit",
    `failed: invalid_model_json (scope=${scope})`,
  ]);
});

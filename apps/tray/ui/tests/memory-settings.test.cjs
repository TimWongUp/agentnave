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
      this.append(...kids.map(kid => kid == null ? String(kid) : kid));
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

  assert.equal(root.textContent, ""); // Native replaceChildren would render a missing pages group as "null".
  // No free-text inputs; only boss chip buttons + relocate buttons.
  assert.equal(root.findAll((n) => n.tagName === "INPUT").length, 0);
  const code = root.findAll((n) => n.tagName === "CODE" && n.attrs.id === "memory-root-path")[0];
  assert.equal(code.textContent, "/Users/me/.agentnave-bots");

  // Bosses render as .skill-chip buttons inside .s-row.is-stack > .skill-chips with count in .s-title-aside.
  const aside = () => root.findAll((n) => n.className.split(/\s+/).includes("s-title-aside"))[0];
  assert.equal(aside().textContent, "已开启 2 / 3");
  assert.equal(root.findAll((n) => n.className.split(/\s+/).includes("skill-chips")).length, 1);

  const chips = () => root.findAll((n) => n.tagName === "BUTTON" && n.className.split(/\s+/).includes("skill-chip"));
  assert.equal(chips().length, 3);
  assert.equal(chips()[0].attrs.type, "button");
  assert.equal(chips()[0].attrs["aria-pressed"], "true");
  assert.equal(chips()[0].attrs["data-focus-key"], "boss/claude");
  assert.match(chips()[0].textContent, /Claude Code、Grok/);
  assert.equal(chips()[2].attrs["aria-pressed"], "false");
  assert.match(chips()[2].textContent, /ZCode/);

  // Clicking shared Claude+Grok chip saves both keys via POST /app/settings and updates count + aria-pressed.
  await chips()[0].listeners.click[0]();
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
  assert.equal(chips()[0].attrs["aria-pressed"], "false");
  assert.equal(aside().textContent, "已开启 1 / 3");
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
  const chip = root.findAll((n) => n.tagName === "BUTTON" && n.className.split(/\s+/).includes("skill-chip"))[0];
  assert.equal(chip.disabled, false);
  assert.equal(chip.attrs["aria-pressed"], "true");
  await chip.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(posts[0].path, "/app/settings");
  assert.equal(posts[0].body.memory.apps.codex, false);
  assert.equal(notice.textContent, "已保存");
});

test("memory-settings restores chip focus after busy disabled redraw cycle completes", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const body = { tagName: "BODY" };
  const doc = { hidden: false, body, activeElement: body, addEventListener() {} };
  const focused = [];
  root.contains = (node) => root.findAll((n) => n === node).length > 0;
  root.querySelector = (selector) => {
    const m = /^\[data-focus-key="(.+)"\]$/.exec(selector);
    if (!m) return null;
    const hit = root.findAll((n) => n.attrs["data-focus-key"] === m[1])[0] || null;
    if (hit && !hit.focus) {
      hit.focus = () => {
        if (hit.disabled) return;
        doc.activeElement = hit;
        focused.push({ key: hit.attrs["data-focus-key"], disabled: hit.disabled });
      };
    }
    return hit;
  };

  let resolvePost;
  let state = {
    root: "/Users/me/.agentnave-bots",
    configured_root: null,
    apps: { claude: true, codex: false },
    bosses: [
      { keys: ["claude"], labels: ["Claude Code"], ids: ["claude"], mark: "claude", enabled: true },
      { keys: ["codex"], labels: ["Codex"], ids: ["codex"], mark: "codex", enabled: false },
    ],
    error: null,
    memory_error: null,
  };
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async () => structuredClone(state),
      post: () => new Promise((resolve) => {
        resolvePost = () => {
          state = { ...state, apps: { claude: false, codex: false }, bosses: [{ ...state.bosses[0], enabled: false }, state.bosses[1]] };
          resolve({ saved: true });
        };
      }),
    },
    document: doc,
    addEventListener() {},
    window: {},
  });

  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  const claudeChip = root.findAll((n) => n.attrs["data-focus-key"] === "boss/claude")[0];
  doc.activeElement = claudeChip;
  // Simulate browser dropping activeElement to body when replaceChildren removes/disables the focused chip.
  const origReplace = root.replaceChildren.bind(root);
  root.replaceChildren = (...kids) => {
    origReplace(...kids);
    if (doc.activeElement !== body && !root.contains(doc.activeElement)) doc.activeElement = body;
  };

  claudeChip.listeners.click[0]();
  // During busy=true, rebuilt chip is disabled so focus cannot be acquired yet.
  assert.equal(root.findAll((n) => n.attrs["data-focus-key"] === "boss/claude")[0].disabled, true);
  assert.equal(doc.activeElement, body);
  assert.equal(focused.length, 0);

  resolvePost();
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const rebuilt = root.findAll((n) => n.attrs["data-focus-key"] === "boss/claude")[0];
  assert.equal(rebuilt.disabled, false);
  assert.equal(doc.activeElement, rebuilt);
  assert.deepEqual(focused, [{ key: "boss/claude", disabled: false }]);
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

test("memory-dream shows only auto toggle, model controls, last change summary + records entry, and manual run on the main card", async () => {
  const settingsHtml = readFileSync(`${__dirname}/../settings.html`, "utf8");
  assert.match(settingsHtml, /<script src="\.\/memory-dream\.js" defer><\/script>/);

  const scope = "p-0123456789abcdef01234567";
  const effective = {
    day: "2026-12-13", trigger: "auto", state: "finished", error: null,
    items: [
      { bot: null, scope: "general", status: "completed", summary: "work.md +2/-0" },
      { bot: "video", scope, status: "completed", summary: `completed: promoted=1 replaced=0 retracted=0 duplicates=0 kept_in_log=1 rejected=0 (scope=${scope})` },
      { bot: "nameless", scope: "p-2", status: "skipped", summary: "没有待整理的新观察" },
    ],
  };
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, seat: "seat-a" },
      seats: [{ id: "seat-a", label: "工位 A" }],
      running: false,
      error: null,
      names: { video: "视频制作师" },
      last: {
        day: "2026-12-14", trigger: "auto", state: "finished", error: "服务不可用",
        items: [],
      },
      last_effective: effective,
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();

  // No time input, no prefilter toggle, no per-item task-progress noise rows; the only other
  // switch is the project-lessons one in its own block.
  assert.equal(harness.byClass("dream-time").length, 0);
  assert.equal(harness.byClass("dream-item").length, 0);
  const checkboxes = (node) => node.findAll((n) => n.tagName === "INPUT" && n.attrs.type === "checkbox");
  assert.equal(checkboxes(harness.byClass("dream-main-card")[0]).length, 1);
  assert.equal(checkboxes(harness.byClass("dream-lessons")[0]).length, 1);

  // Last actual change summary stays intact (only changed items, using specialist display name) while error stays visible.
  assert.match(harness.byClass("dream-last")[0].textContent, /2026-12-13 · 通用记忆：work\.md \+2\/-0；视频制作师：新增方法 1 条/);
  assert.ok(harness.byClass("dream-note").some((n) => n.textContent.includes("服务不可用")));

  // The "All records" side of the view switch shows an in-app recent-records panel (no folder open /
  // no extra network call) with time, trigger, outcome, and readable summaries without raw opaque
  // scope IDs or paths.
  const recordsBtn = harness.byClass("dream-records-btn")[0];
  assert.equal(recordsBtn.attrs["aria-pressed"], "false");
  assert.equal(harness.byClass("dream-view-recent")[0].attrs["aria-pressed"], "true");
  assert.equal(harness.byClass("dream-records-panel").length, 0);
  recordsBtn.listeners.click[0]();
  assert.equal(harness.posts.length, 0);
  assert.equal(harness.byClass("dream-records-btn")[0].attrs["aria-pressed"], "true");
  assert.equal(harness.byClass("dream-view-recent")[0].attrs["aria-pressed"], "false");
  const panel = harness.byClass("dream-records-panel")[0];
  assert.ok(panel);
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const entries = harness.byClass("dream-record-entry");
  assert.equal(entries.length, 2);
  assert.match(textOf(entries[0]), /自动 · 失败/);
  assert.match(textOf(entries[0]), /服务不可用/);
  assert.match(textOf(entries[1]), /自动 · 有变化/);
  assert.match(textOf(entries[1]), /通用记忆：work\.md \+2\/-0/);
  assert.match(textOf(entries[1]), /视频制作师：新增方法 1 条/);
  assert.doesNotMatch(textOf(panel), /scope=p-/);
  assert.doesNotMatch(textOf(panel), /\/Users\//);

  // Manual empty-plan run shows "手动 · 无变化" in records while main row still keeps last_effective.
  harness.setState({
    schedule: { version: 1, enabled: false, seat: "seat-a" },
    seats: [{ id: "seat-a", label: "工位 A" }],
    running: false,
    error: null,
    names: { video: "视频制作师" },
    last: { day: "2026-12-14", trigger: "manual", state: "finished", error: null, items: [] },
    last_effective: effective,
  });
  await harness.context.window.AgentNaveMemoryDream.load();
  assert.match(harness.byClass("dream-last")[0].textContent, /2026-12-13 · 通用记忆：work\.md \+2\/-0/);
  const updatedEntries = harness.byClass("dream-record-entry");
  assert.equal(updatedEntries.length, 2);
  assert.match(textOf(updatedEntries[0]), /手动 · 无变化/);
  assert.match(textOf(updatedEntries[0]), /没有新增需要整理的内容/);

  // Switching back to "Recent" hides the records panel.
  harness.byClass("dream-view-recent")[0].listeners.click[0]();
  assert.equal(harness.byClass("dream-records-panel").length, 0);

  const card = harness.byClass("dream-main-card")[0];
  assert.equal(harness.byClass("dream-advanced").length, 0);
  assert.equal(card.findAll((n) => n.className === "dream-run-btn").length, 1);
  assert.doesNotMatch(textOf(card), /手动触发一次/);
});

function createDreamHarness({
  state, settings = {}, lang = "zh", onLoad = null, onPost = null, isHidden = null, onVisibility = null,
}) {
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
      isHidden: isHidden || (() => doc.hidden),
      onVisibility: onVisibility || ((fn) => doc.addEventListener("visibilitychange", fn)),
      settings: S,
      load: async (path) => {
        if (onLoad) return onLoad(path, () => structuredClone(current));
        return path === "/app/memory/dream" ? structuredClone(current) : {};
      },
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        if (onPost) {
          const custom = await onPost(path, structuredClone(body));
          if (custom !== undefined) return custom;
        }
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
  const dreamNowBtn = () => byClass("dream-run-btn")[0];
  const recordsBtn = () => byClass("dream-records-btn")[0];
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
    context, root, notice, pane, doc, posts, winListeners, docListeners, timers, byClass, selects,
    dreamNowBtn, recordsBtn, toggles, note, flush, fireNextTimer, setState: (s) => { current = structuredClone(s); },
  };
}

test("memory-dream shows three local usage periods and distinguishes partial and missing prices in both languages", async () => {
  const periods = {
    today: { total_tokens: 100, unpriced_tokens: 0, cost_usd: 0.002 },
    "7d": { total_tokens: 12400, unpriced_tokens: 250, cost_usd: 1.23 },
    "30d": { total_tokens: 2000000, unpriced_tokens: 2000000, cost_usd: 0 },
  };
  for (const lang of ["zh", "en"]) {
    const harness = createDreamHarness({
      lang, state: { schedule: { enabled: false } },
      onLoad: async (path, snapshot) => path === "/app/usage/dream?refresh=1" ? periods : snapshot(),
    });
    await harness.context.window.AgentNaveMemoryDream.load();
    await harness.flush();
    const cells = harness.byClass("dream-usage-period");
    const values = cells.map((c) => c.children.map((n) => n.textContent));
    assert.deepEqual(values, lang === "zh" ? [
      ["今日", "100 tokens", "<$0.01"], ["7 天", "12.4K tokens", "$1.23 · 部分未定价"], ["30 天", "2M tokens", "未定价"],
    ] : [
      ["Today", "100 tokens", "<$0.01"], ["7 days", "12.4K tokens", "$1.23 · Partly unpriced"], ["30 days", "2M tokens", "Unpriced"],
    ]);
    assert.match(cells[1].attrs.title, /250/);
    assert.equal(harness.timers.length, 0);
  }
});

test("memory-dream finishes a pending usage scan without rebuilding settings or letting a read failure disable them", async () => {
  let scanning = true;
  let failed = false;
  const harness = createDreamHarness({
    state: { schedule: { enabled: false } },
    settings: { detected: { codex: { installed: true, models: [{ id: "gpt-5.4" }] } } },
    onLoad: async (path, snapshot) => {
      if (path === "/app/memory/dream") return snapshot();
      if (failed) throw new Error("usage busy");
      return { scanning, "30d": { total_tokens: 0 } };
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();
  await harness.flush();
  const cli = harness.selects().cli;
  const hint = () => harness.byClass("dream-usage")[0].children[1].textContent;
  assert.equal(hint(), "正在统计…");
  scanning = false;
  await harness.fireNextTimer();
  assert.equal(hint(), "近 30 天暂无用量");
  assert.equal(harness.timers.length, 0);
  assert.equal(harness.selects().cli, cli);
  failed = true;
  await harness.context.window.AgentNaveMemoryDream.load();
  await harness.flush();
  assert.equal(hint(), "用量暂不可用");
  assert.equal(harness.selects().cli.disabled, false);
  assert.equal(harness.notice.textContent, "");
});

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
      version: 1, enabled: false,
      seat: null, provider: "claude", account: "work", model: "claude-sonnet-4-6", effort: null,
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
    version: 1, enabled: false,
    seat: null, provider: "claude", account: null, model: "claude-sonnet-4-6", effort: "high",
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
    version: 1, enabled: false,
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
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
    version: 1, enabled: false,
    seat: null, provider: null, account: null, model: null, effort: null,
  });
  assert.equal(harness.dreamNowBtn().disabled, true);
});

test("memory-dream keeps legacy seat readable without a seat picker and atomically removes seat on direct re-selection", async () => {
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, seat: "seat-a" },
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

  // Toggling auto-organize off preserves legacy seat without mixing direct fields.
  const autoToggle = harness.toggles()[0];
  autoToggle.checked = false;
  await autoToggle.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body, {
    version: 1, enabled: false,
    seat: "seat-a", provider: null, account: null, model: null, effort: null,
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
    version: 1, enabled: false,
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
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
    version: 1, enabled: false,
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: "high",
  });
  assert.equal(expiredHarness.note(), null);
  assert.equal(expiredHarness.dreamNowBtn().disabled, false);

  // 3. Polling while running preserves legacy note and keeps focused select intact.
  const pollHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, seat: "seat-a" },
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
  const cliEl = pollHarness.selects().cli;
  pollHarness.doc.activeElement = cliEl;

  // Poll arrives with completed item while user has cli select focused: controls stay mounted, summary updates.
  pollHarness.setState({
    schedule: { version: 1, enabled: true, seat: "seat-a" },
    seats: [{ id: "seat-a", label: "工位 A", model: "gpt-5.4" }],
    running: false,
    error: null,
    names: {},
    last: { day: "2026-12-14", trigger: "manual", state: "finished", error: null, items: [
      { bot: null, scope: "general", status: "completed", summary: "work.md +1/-0" },
    ] },
  });
  await pollHarness.fireNextTimer();
  assert.equal(pollHarness.selects().cli, cliEl);
  assert.match(pollHarness.note().textContent, /当前沿用旧工位：工位 A · gpt-5\.4/);
  assert.match(pollHarness.byClass("dream-last")[0].textContent, /2026-12-14 · 通用记忆：work\.md \+1\/-0/);

  // Blur triggers deferred full render, still preserving legacy note.
  pollHarness.doc.activeElement = null;
  cliEl.listeners.blur[0]();
  assert.match(pollHarness.note().textContent, /当前沿用旧工位：工位 A · gpt-5\.4/);
});

test("memory-dream polls when visible with auto-organize enabled, avoids unchanged redraws and stale overwrites, and stops when hidden or disabled", async () => {
  let holdNextLoad = null;
  let loadCount = 0;
  const baseSchedule = {
    version: 1, enabled: false,
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
  };
  const usefulLast = {
    day: "2026-12-14", trigger: "manual", state: "finished", error: null,
    items: [{ bot: null, scope: "general", status: "completed", summary: "work.md +1/-0" }],
  };
  const harness = createDreamHarness({
    state: {
      schedule: baseSchedule,
      seats: [],
      running: false,
      error: null,
      names: { designer: "设计师" },
      last: usefulLast,
      last_effective: usefulLast,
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
  // Idle with auto-organize disabled: no polling timer armed.
  assert.equal(harness.timers.length, 0);

  // Enabling auto-organize arms polling immediately while visible.
  harness.toggles()[0].checked = true;
  await harness.toggles()[0].listeners.change[0]();
  await harness.flush();
  assert.equal(harness.timers.length, 1);

  // Unchanged poll does NOT redraw controls or status DOM nodes.
  const cliBefore = harness.selects().cli;
  const lastBefore = harness.byClass("dream-last")[0];
  await harness.fireNextTimer();
  assert.equal(harness.selects().cli, cliBefore);
  assert.equal(harness.byClass("dream-last")[0], lastBefore);
  assert.equal(harness.timers.length, 1);

  // Background run starts on server: next poll updates status & disables manual button while keeping controls mounted.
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
    last_effective: usefulLast,
  });
  await harness.fireNextTimer();
  assert.equal(harness.selects().cli, cliBefore);
  assert.match(harness.byClass("dream-last")[0].textContent, /正在整理/);
  assert.equal(harness.dreamNowBtn().disabled, true);
  assert.equal(harness.timers.length, 1);

  // Background run finishes with no changes: summary preserves last_effective and re-enables manual button.
  harness.setState({
    schedule: { ...baseSchedule, enabled: true },
    seats: [],
    running: false,
    error: null,
    names: { designer: "设计师" },
    last: usefulLast,
    last_effective: usefulLast,
  });
  await harness.fireNextTimer();
  assert.equal(harness.dreamNowBtn().disabled, false);
  assert.equal(harness.posts.at(-1).path, "/app/usage/refresh");
  assert.match(harness.byClass("dream-last")[0].textContent, /2026-12-14 · 通用记忆：work\.md \+1\/-0/);

  // Stale in-flight poll response must NOT overwrite a newer save() result.
  let resolveStale = null;
  holdNextLoad = (snap) => new Promise((resolve) => { resolveStale = () => resolve(snap); });
  const pendingTimer = harness.timers.shift();
  pendingTimer.fn();
  await harness.flush();
  assert.equal(typeof resolveStale, "function");

  // User turns off auto-organize while stale poll is still in flight.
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

  // Re-enable auto-organize, then hide pane -> timer is cleared and no loads fire while hidden.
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

test("memory-dream stops polling when AN.isHidden() is true even while document.hidden is false", async () => {
  let loadCount = 0;
  let windowHidden = false;
  const visListeners = [];
  const baseSchedule = {
    version: 1, enabled: true,
    seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null,
  };
  const harness = createDreamHarness({
    state: {
      schedule: baseSchedule,
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
      last_effective: null,
    },
    settings: {
      detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
    },
    isHidden: () => windowHidden,
    onVisibility: (fn) => visListeners.push(fn),
    onLoad: async (path, snapshot) => {
      if (path === "/app/memory/dream") loadCount += 1;
      return snapshot();
    },
  });
  await harness.flush();
  assert.equal(harness.timers.length, 1);
  const beforeHide = loadCount;

  // Unchanged visibility (e.g. window blur firing agentnave:visibility) does not trigger extra fetches.
  for (const fn of visListeners) fn();
  await harness.flush();
  assert.equal(loadCount, beforeHide);

  // Embedded settings iframe hidden (data-window-hidden="true") while document.hidden stays false.
  windowHidden = true;
  for (const fn of visListeners) fn();
  await harness.flush();
  assert.equal(harness.timers.length, 0);
  assert.equal(loadCount, beforeHide);

  // Returning to visible resumes refresh once even if multiple visibility listeners fire back-to-back.
  windowHidden = false;
  for (const fn of visListeners) fn();
  for (const fn of visListeners) fn();
  await harness.flush();
  assert.equal(loadCount, beforeHide + 1);
  assert.equal(harness.timers.length, 1);
});

test("memory-dream formats changed specialist summary in zh/en while showing raw failures in error note", async () => {
  const scope = "p-0123456789abcdef01234567";
  const items = [
    {
      bot: "video",
      scope,
      status: "completed",
      summary: `completed: promoted=1 replaced=0 retracted=0 duplicates=0 kept_in_log=1 rejected=0 (scope=${scope})`,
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
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: { video: "视频", ops: "运维", qa: "测试" },
    last: { day: "2026-12-14", trigger: "auto", state: "finished", error: null, items },
    last_effective: { day: "2026-12-14", trigger: "auto", state: "finished", error: null, items: items.slice(0, 2) },
  });

  const zh = createDreamHarness({ state: makeState(), lang: "zh" });
  await zh.context.window.AgentNaveMemoryDream.load();
  assert.equal(zh.byClass("dream-last")[0].textContent, "2026-12-14 · 视频：新增方法 1 条；运维：已恢复写入");
  assert.ok(zh.byClass("dream-note").some((n) => n.textContent.includes("failed: invalid_model_json")));
  assert.ok(zh.byClass("dream-note").every((n) => !n.textContent.includes(`scope=${scope}`)));

  const en = createDreamHarness({ state: makeState(), lang: "en" });
  await en.context.window.AgentNaveMemoryDream.load();
  assert.equal(en.byClass("dream-last")[0].textContent, "2026-12-14 · 视频: 1 promoted; 运维: recovered commit");
  assert.ok(en.byClass("dream-note").some((n) => n.textContent.includes("failed: invalid_model_json")));
  assert.ok(en.byClass("dream-note").every((n) => !n.textContent.includes(`scope=${scope}`)));
});

test("memory-dream formats general memory summary concisely without repeating title/date and preserves deletions or unknown text", async () => {
  const makeGeneral = (summary) => ({
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: {},
    last: { day: "2026-12-14", trigger: "manual", state: "finished", error: null, items: [{ bot: null, scope: "general", status: "completed", summary }] },
    last_effective: { day: "2026-12-14", trigger: "manual", state: "finished", error: null, items: [{ bot: null, scope: "general", status: "completed", summary }] },
  });
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();

  // 1. Standard addition: concise, never repeats "通用记忆" or date in main row or expanded record.
  const h1 = createDreamHarness({ state: makeGeneral("通用记忆 2026-12-14：1 个来源，environment.md +1/-0。"), lang: "zh" });
  await h1.context.window.AgentNaveMemoryDream.load();
  assert.equal(h1.byClass("dream-last")[0].textContent, "2026-12-14 · 通用记忆：新增 1 条");
  h1.byClass("dream-records-btn")[0].listeners.click[0]();
  assert.match(textOf(h1.byClass("dream-record-entry")[0]), /通用记忆：新增 1 条/);
  assert.doesNotMatch(textOf(h1.byClass("dream-record-entry")[0]), /通用记忆：通用记忆/);

  // 2. Multiple pages with additions & deletions: sums lines (not pages) and preserves deletions in zh & en.
  const h2zh = createDreamHarness({ state: makeGeneral("通用记忆 2026-12-14：2 个来源，work.md +2/-1；environment.md +1/-1。"), lang: "zh" });
  await h2zh.context.window.AgentNaveMemoryDream.load();
  assert.equal(h2zh.byClass("dream-last")[0].textContent, "2026-12-14 · 通用记忆：新增 3 条、删除 2 条");

  const h2en = createDreamHarness({ state: makeGeneral("通用记忆 2026-12-14：2 个来源，work.md +2/-1；environment.md +1/-1。"), lang: "en" });
  await h2en.context.window.AgentNaveMemoryDream.load();
  assert.equal(h2en.byClass("dream-last")[0].textContent, "2026-12-14 · General memory: 3 added, 2 removed");

  // 3. Unrecognized raw text displays safely without duplicating "通用记忆".
  const h3 = createDreamHarness({ state: makeGeneral("通用记忆：自定义摘要说明"), lang: "zh" });
  await h3.context.window.AgentNaveMemoryDream.load();
  assert.equal(h3.byClass("dream-last")[0].textContent, "2026-12-14 · 通用记忆：自定义摘要说明");

  // 4. A run that only wrote repo lessons is no general change: nothing leaks into the main row.
  const h4 = createDreamHarness({ state: makeGeneral("通用记忆 2026-12-14：1 个来源，repo:demo-app/docs/lessons.md +1/-0。"), lang: "zh" });
  await h4.context.window.AgentNaveMemoryDream.load();
  assert.equal(h4.byClass("dream-last")[0].textContent, "暂无整理变化");
  const h4mixed = createDreamHarness({ state: makeGeneral("通用记忆 2026-12-14：1 个来源，work.md +1/-0；repo:demo-app/docs/lessons.md +2/-0。"), lang: "zh" });
  await h4mixed.context.window.AgentNaveMemoryDream.load();
  assert.equal(h4mixed.byClass("dream-last")[0].textContent, "2026-12-14 · 通用记忆：新增 1 条");
});

test("memory-dream aligns with backend member_policy: filters disabled CLIs, legacy scene pools and narrowed efforts, while keeping broken picks turn-off-able and repairable", async () => {
  const detected = {
    claude: {
      installed: true,
      models: [
        { id: "claude-sonnet-4-6", efforts: ["low", "medium", "high"] },
        { id: "claude-haiku-4-5", efforts: ["low", "high"] },
      ],
    },
    codex: {
      installed: true,
      models: [{ id: "gpt-5.4", efforts: ["medium", "high"] }],
    },
  };
  const currentDoc = {
    version: 1,
    modes: {
      task: { claude: { models: ["claude-sonnet-4-6"], overrides: {} } },
      discussion: {},
    },
    clis: {
      claude: {
        models: {
          "claude-sonnet-4-6": { efforts: ["low", "medium"] },
        },
      },
      codex: { models: {} },
    },
  };

  // 1. Saved pick on a disabled CLI (codex) with auto-organize ON: flagged, can still turn OFF and repair.
  const disabledHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: true, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: { detected, currentDoc },
  });
  await disabledHarness.context.window.AgentNaveMemoryDream.load();
  assert.match(disabledHarness.note().textContent, /未在应用里启用/);
  assert.equal(disabledHarness.dreamNowBtn().disabled, true);
  assert.equal(disabledHarness.selects().model.disabled, true);
  // Already-enabled toggle stays enabled so user can turn it off.
  assert.equal(disabledHarness.toggles()[0].disabled, false);
  disabledHarness.toggles()[0].checked = false;
  await disabledHarness.toggles()[0].listeners.change[0]();
  await disabledHarness.flush();
  assert.equal(disabledHarness.posts.at(-1).body.enabled, false);
  // Once off, turning back on is blocked until repaired.
  assert.equal(disabledHarness.toggles()[0].disabled, true);

  // Repair by switching to enabled CLI (claude): legacy scene list limits models to claude-sonnet-4-6,
  // and narrowed `clis.claude.models["claude-sonnet-4-6"].efforts` limits efforts to ["low", "medium"].
  disabledHarness.selects().cli.value = "claude";
  await disabledHarness.selects().cli.listeners.change[0]();
  const modelValues = disabledHarness.selects().model.children.map((o) => o.attrs.value);
  assert.deepEqual(modelValues, ["", "claude-sonnet-4-6"]);
  disabledHarness.selects().model.value = "claude-sonnet-4-6";
  await disabledHarness.selects().model.listeners.change[0]();
  await disabledHarness.flush();
  assert.equal(disabledHarness.note(), null);
  assert.equal(disabledHarness.toggles()[0].disabled, false);
  const effortValues = disabledHarness.selects().effort.children.map((o) => o.attrs.value);
  assert.deepEqual(effortValues, ["", "low", "medium"]);

  // 2. Saved pick with model outside legacy scene pool or effort outside narrowed subset is flagged.
  const outOfPoolHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, seat: null, provider: "claude", account: null, model: "claude-haiku-4-5", effort: null },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: { detected, currentDoc },
  });
  await outOfPoolHarness.context.window.AgentNaveMemoryDream.load();
  assert.match(outOfPoolHarness.note().textContent, /不在该客户端的可用模型中/);
  assert.equal(outOfPoolHarness.toggles()[0].disabled, true);
  assert.equal(outOfPoolHarness.dreamNowBtn().disabled, true);

  const narrowedEffortHarness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, seat: null, provider: "claude", account: null, model: "claude-sonnet-4-6", effort: "high" },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
    },
    settings: { detected, currentDoc },
  });
  await narrowedEffortHarness.context.window.AgentNaveMemoryDream.load();
  assert.match(narrowedEffortHarness.note().textContent, /推理档「high」不被当前模型支持/);
  assert.equal(narrowedEffortHarness.toggles()[0].disabled, true);
  assert.equal(narrowedEffortHarness.dreamNowBtn().disabled, true);
  // Disabled CLI (codex) is hidden from CLI options when not currently selected.
  const offeredClis = narrowedEffortHarness.selects().cli.children.map((o) => o.attrs.value);
  assert.deepEqual(offeredClis, ["", "claude"]);
});

test("memory-dream renders structured runs timeline with filter, diffs, reject reasons, adopt, undo, and open", async () => {
  const runs = [
    {
      version: 1,
      run_id: "20261214T120000Z-aaaa1111",
      scope: "general",
      bot: null,
      day: "2026-12-14",
      at: "2026-12-14T12:00:00Z",
      status: "completed",
      summary: "work.md +1/-1",
      digests: [{ source: "S1", summary: "讨论 /Users/alice/repo 与 C:\\Work\\repo" }],
      applied: [
        {
          page: "work.md",
          action: "replace",
          old_text: "- 旧项目 [2026-12-01]",
          new_text: "- 新项目进展 [2026-12-14]",
          reason: "项目已切换",
        },
      ],
      unapplied: [
        {
          page: "profile.md",
          action: "add",
          old_text: null,
          new_text: "- 偏好短句 [2026-12-14]",
          reason: "用户习惯",
          adoptable: true,
          reject_reason: "常驻页不自动写入，待用户采纳",
        },
        {
          page: "work.md",
          action: "retire",
          old_text: "- 手写内容",
          new_text: null,
          reason: "尝试清理",
          adoptable: false,
          reject_reason: "用户手写行，做梦不改",
        },
      ],
      undone: false,
    },
    {
      version: 1,
      run_id: "specialist-video-2026-12-13-bbbb2222",
      scope: "p-0123456789abcdef01234567",
      bot: "video",
      day: "2026-12-13",
      at: "2026-12-13T10:00:00Z",
      status: "completed",
      summary: "completed: promoted=1",
      digests: [{ source: "p-0123456789abcdef01234567/f-11111111", summary: "总结剪辑节奏" }],
      applied: [
        {
          page: "methods.md",
          action: "promote",
          old_text: null,
          new_text: "- 开头三秒直接给结论 [2026-12-13]",
          reason: "跨项目适用",
        },
      ],
      unapplied: [],
      undone: false,
    },
  ];

  const baseState = {
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: { video: "视频制作师" },
    last: null,
    last_effective: null,
    runs,
  };

  const posts = [];
  const root = h("div"), notice = h("div"), pane = h("section");
  root.contains = (target) => root.findAll((n) => n === target).length > 0;
  let current = structuredClone(baseState);

  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      modelName: (id) => id,
      isHidden: () => false,
      onVisibility() {},
      settings: {
        PROVIDERS: ["codex"],
        PROVIDER_NAMES: { codex: "Codex" },
        SCENE_IDS: ["task", "discussion"],
        incDocVersion() {},
        detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
        currentDoc: { version: 1, clis: {}, modes: {} },
        accounts: [],
        clean: [],
        defaultLabels: {},
        accountsError: null,
        share() {},
      },
      load: async () => structuredClone(current),
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        if (path === "/app/memory/dream/adopt") {
          current.runs[0].unapplied[body.proposal_index].adopted = true;
          return { ...structuredClone(current), result: { status: "completed", summary: "已采纳提议并写入 profile.md。" } };
        }
        if (path === "/app/memory/dream/undo") {
          const hit = current.runs.find((r) => r.run_id === body.run_id);
          if (hit) hit.undone = true;
          return { ...structuredClone(current), result: { status: "completed", summary: "已撤销本次整理。" } };
        }
        if (path === "/app/memory/dream/open") {
          return { ok: true, obsidian: true };
        }
        return structuredClone(current);
      },
    },
    document: { hidden: false, activeElement: null, addEventListener() {} },
    addEventListener() {},
    setTimeout() { return 1; },
    clearTimeout() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  await context.window.AgentNaveMemoryDream.load();

  const byClass = (cls) => root.findAll((n) => typeof n.className === "string" && n.className.split(" ").includes(cls));
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const flush = () => new Promise(setImmediate);

  // Main summary uses structured runs.
  assert.equal(byClass("dream-last")[0].textContent, "2026-12-14 · 通用记忆：新增 1 条、删除 1 条");

  // Expand records -> shows filter, digests, red/green diffs, reasons, reject reasons, adopt/undo/open buttons.
  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.equal(byClass("dream-record-entry").length, 2);
  const filter = byClass("dream-filter")[0];
  assert.deepEqual(filter.children.map((o) => o.attrs.value), ["", "profile.md", "work.md", "__specialist__"]);
  // Filter options read as section names; the filter sits in the header next to the view switch.
  assert.deepEqual(filter.children.map((o) => o.textContent), ["全部", "个人档案", "工作", "专业员工"]);
  assert.ok(byClass("dream-head-tools")[0].children.includes(filter));
  // A replace reads as prose: old line struck through, new line plain, no diff markers or dates.
  assert.ok(byClass("dream-text-old").some((n) => n.textContent === "旧项目"));
  assert.ok(byClass("dream-text-new").some((n) => n.textContent === "新项目进展"));
  assert.equal(byClass("dream-diff-del").length + byClass("dream-diff-add").length, 0);
  const workTitle = byClass("dream-change-page").find((n) => n.attrs.title === "work.md");
  assert.equal(workTitle.textContent, "工作");
  // The specialist's methods page reads as a section name too, and run status is not repeated as text.
  assert.ok(byClass("dream-change-page").some((n) => n.attrs.title === "methods.md" && n.textContent === "员工方法"));
  assert.doesNotMatch(textOf(byClass("dream-records-panel")[0]), /已完成/);
  // A rejected proposal is marked once and keeps its reason.
  assert.ok(byClass("is-rejected").some((n) => n.textContent === "未采用"));
  assert.ok(byClass("dream-reject-reason").some((n) => n.textContent.includes("用户手写行")));
  assert.ok(byClass("dream-digest-line").some((n) => textOf(n).includes("讨论 /Users/alice/repo 与 C:\\Work\\repo")));

  // The pending profile.md proposal shows once, in its own card above the whole block; the
  // timeline skips it, so filtering by profile.md finds nothing yet.
  const pendingBox = byClass("dream-pending-box")[0];
  assert.ok(pendingBox);
  assert.equal(root.children[1].children[0], pendingBox);
  assert.ok(root.children[2].className.split(" ").includes("s-card"));
  assert.match(textOf(pendingBox), /偏好短句/);
  assert.doesNotMatch(textOf(byClass("dream-records-panel")[0]), /偏好短句/);
  filter.value = "profile.md";
  filter.listeners.change[0]();
  assert.equal(byClass("dream-record-entry").length, 0);

  // Clicking "打开" in the pending card calls /app/memory/dream/open with { page: "profile.md" }.
  pendingBox.findAll((n) => (n.className || "").split(" ").includes("dream-open-btn"))[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), { path: "/app/memory/dream/open", body: { page: "profile.md" } });

  // Clicking "采纳" calls /app/memory/dream/adopt with original proposal_index=0; the pending card
  // goes away and the adopted proposal joins its run in the timeline as 已采纳.
  byClass("dream-adopt-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), {
    path: "/app/memory/dream/adopt",
    body: { run_id: "20261214T120000Z-aaaa1111", proposal_index: 0 },
  });
  assert.equal(byClass("dream-adopt-btn").length, 0);
  assert.equal(byClass("dream-pending-box").length, 0);
  assert.equal(byClass("dream-record-entry").length, 1);
  assert.match(textOf(byClass("dream-record-entry")[0]), /个人档案/);
  assert.doesNotMatch(textOf(byClass("dream-record-entry")[0]), /视频制作师/);
  assert.ok(byClass("is-adopted").some((n) => n.textContent === "已采纳"));
  assert.equal(notice.textContent, "已采纳提议并写入 profile.md。");

  // Switch filter to "__specialist__" -> shows only specialist run.
  byClass("dream-filter")[0].value = "__specialist__";
  byClass("dream-filter")[0].listeners.change[0]();
  assert.equal(byClass("dream-record-entry").length, 1);
  assert.match(textOf(byClass("dream-record-entry")[0]), /视频制作师/);

  // Switch filter back to "" and click "撤销本次" on the first run -> calls /app/memory/dream/undo and marks 已撤销.
  byClass("dream-filter")[0].value = "";
  byClass("dream-filter")[0].listeners.change[0]();
  byClass("dream-undo-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), {
    path: "/app/memory/dream/undo",
    body: { run_id: "20261214T120000Z-aaaa1111" },
  });
  assert.ok(byClass("is-undone").some((n) => n.textContent === "已撤销"));
  // Main summary now moves to the next non-undone effective run (specialist).
  assert.equal(byClass("dream-last")[0].textContent, "2026-12-13 · 视频制作师：新增方法 1 条");
});

test("memory dream audit renders split items with moved lines and supports undo", async () => {
  const runs = [
    {
      version: 1,
      run_id: "20261215T090000Z-split111",
      scope: "general",
      bot: null,
      day: "2026-12-15",
      at: "2026-12-15T09:00:00Z",
      status: "completed",
      summary: "通用记忆拆页",
      digests: [],
      applied: [
        {
          action: "split",
          page: "environment.md",
          subpage: "environment/macos.md",
          moved_lines: [
            "- [stated] 主力机为 MacBook Pro [2026-11-28]",
            "- 本地工具使用 uv [2026-12-15]",
          ],
          reason: "环境页超过 5000 字符，按平台拆出 macOS 子页",
        },
      ],
      unapplied: [],
      undone: false,
    },
  ];
  let current = {
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: {},
    last: null,
    last_effective: null,
    runs,
  };
  const posts = [];
  const root = h("div"), notice = h("div"), pane = h("section");
  root.contains = (target) => root.findAll((n) => n === target).length > 0;
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      modelName: (id) => id,
      isHidden: () => false,
      onVisibility() {},
      settings: {
        PROVIDERS: ["codex"],
        PROVIDER_NAMES: { codex: "Codex" },
        SCENE_IDS: ["task", "discussion"],
        incDocVersion() {},
        detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
        currentDoc: { version: 1, clis: {}, modes: {} },
        accounts: [],
        clean: [],
        defaultLabels: {},
        accountsError: null,
        share() {},
      },
      load: async () => structuredClone(current),
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        if (path === "/app/memory/dream/undo") {
          current.runs[0].undone = true;
          return { ...structuredClone(current), result: { status: "completed", summary: "已撤销本次整理。" } };
        }
        return structuredClone(current);
      },
    },
    document: { hidden: false, activeElement: null, addEventListener() {} },
    addEventListener() {},
    setTimeout() { return 1; },
    clearTimeout() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  await context.window.AgentNaveMemoryDream.load();
  const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
  await flush();

  const byClass = (cls) => root.findAll((el) => (el.className || "").split(/\s+/).includes(cls));
  assert.equal(byClass("dream-last")[0].textContent, "2026-12-15 · 通用记忆：拆页 1 次");

  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.ok(byClass("dream-change-page").some((n) => n.textContent === "环境" && n.attrs.title === "environment.md"));
  assert.ok(byClass("dream-split-summary").some((n) => n.textContent === "拆出子页「环境 / macos」" && n.attrs.title === "environment/macos.md"));
  const splitFold = byClass("dream-split-lines")[0];
  assert.equal(splitFold.tagName, "DETAILS");
  assert.equal(Boolean(splitFold.open), false);
  assert.equal(splitFold.children[0].textContent, "搬迁的 2 条");
  assert.deepEqual(byClass("dream-split-line").map((n) => n.textContent), ["主力机为 MacBook Pro", "本地工具使用 uv"]);
  assert.ok(byClass("dream-change-reason").some((n) => n.textContent.includes("按平台拆出 macOS 子页")));

  const filter = byClass("dream-filter")[0];
  filter.value = "environment/macos.md";
  filter.listeners.change[0]();
  assert.equal(byClass("dream-record-entry").length, 1);

  byClass("dream-undo-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), { path: "/app/memory/dream/undo", body: { run_id: "20261215T090000Z-split111" } });
  assert.ok(byClass("is-undone").some((n) => n.textContent === "已撤销"));
});

test("memory-dream shows 24h newly added memories with delete button, keeps unadopted resident proposals indefinitely, and collapses digests at bottom of records", async () => {
  const now = Date.now();
  const twoHoursAgo = new Date(now - 2 * 3600 * 1000).toISOString();
  const thirtyHoursAgo = new Date(now - 30 * 3600 * 1000).toISOString();
  const sixtyDaysAgo = new Date(now - 60 * 24 * 3600 * 1000).toISOString();

  let current = {
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: {},
    last: null,
    last_effective: null,
    runs: [
      {
        version: 1,
        run_id: "run-recent",
        scope: "general",
        bot: null,
        day: twoHoursAgo.slice(0, 10),
        at: twoHoursAgo,
        status: "completed",
        summary: "life.md +1/-0",
        sources: [{ alias: "S1", provider: "codex" }],
        digests: [{ source: "S1", summary: "最近会话摘要" }],
        applied: [
          {
            page: "life.md",
            action: "add",
            old_text: null,
            new_text: "- 刚加的 24h 内记忆 [2026-12-15]",
            reason: "测试 24h 反悔期",
          },
        ],
        unapplied: [],
        undone: false,
      },
      {
        version: 1,
        run_id: "run-expired",
        scope: "general",
        bot: null,
        day: thirtyHoursAgo.slice(0, 10),
        at: thirtyHoursAgo,
        status: "completed",
        summary: "work.md +1/-0",
        sources: [],
        digests: [],
        applied: [
          {
            page: "work.md",
            action: "add",
            old_text: null,
            new_text: "- 超过 24h 的旧记忆 [2026-12-14]",
            reason: "已过反悔期",
          },
        ],
        unapplied: [],
        undone: false,
      },
      {
        version: 1,
        run_id: "run-old-stated",
        scope: "general",
        bot: null,
        day: sixtyDaysAgo.slice(0, 10),
        at: sixtyDaysAgo,
        status: "completed",
        summary: "preferences.md pending",
        sources: [],
        digests: [],
        applied: [],
        unapplied: [
          {
            page: "preferences.md",
            action: "add",
            old_text: null,
            new_text: "- [stated] 60 天前的常驻页待采纳 [2026-10-16]",
            reason: "常驻页一直显示直到采纳或忽略",
            adoptable: true,
            reject_reason: "常驻页不自动写入，待用户采纳",
          },
        ],
        undone: false,
      },
    ],
  };

  const posts = [];
  const root = h("div"), notice = h("div"), pane = h("section");
  root.contains = (target) => root.findAll((n) => n === target).length > 0;
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      modelName: (id) => id,
      isHidden: () => false,
      onVisibility() {},
      settings: {
        PROVIDERS: ["codex"],
        PROVIDER_NAMES: { codex: "Codex" },
        SCENE_IDS: ["task", "discussion"],
        incDocVersion() {},
        detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
        currentDoc: { version: 1, clis: {}, modes: {} },
        accounts: [],
        clean: [],
        defaultLabels: {},
        accountsError: null,
        share() {},
      },
      load: async () => structuredClone(current),
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        if (path === "/app/memory/dream/undo" && body.applied_index != null) {
          const hit = current.runs.find((r) => r.run_id === body.run_id);
          if (hit) {
            hit.applied[body.applied_index].reverted = true;
            if (hit.applied.every((op) => op.reverted)) hit.undone = true;
          }
          return { ...structuredClone(current), result: { status: "completed", summary: "已删除 life.md 中的该条记忆。" } };
        }
        if (path === "/app/memory/dream/dismiss") {
          const hit = current.runs.find((r) => r.run_id === body.run_id);
          if (hit) hit.unapplied[body.proposal_index].dismissed = true;
          return { ...structuredClone(current), result: { status: "completed", summary: "已忽略该条提议。" } };
        }
        return structuredClone(current);
      },
    },
    document: { hidden: false, activeElement: null, addEventListener() {} },
    addEventListener() {},
    setTimeout() { return 1; },
    clearTimeout() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  await context.window.AgentNaveMemoryDream.load();

  const byClass = (cls) => root.findAll((el) => (el.className || "").split(/\s+/).includes(cls));
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const flush = () => new Promise(setImmediate);

  // Without opening records: pending 60-day-old proposal AND 24h recent memory are both shown; 30h-old memory is NOT.
  const pendingBox = byClass("dream-pending-box")[0];
  const recentBox = byClass("dream-recent-box")[0];
  assert.ok(pendingBox);
  assert.ok(recentBox);
  assert.match(textOf(pendingBox), /60 天前的常驻页待采纳/);
  assert.match(textOf(recentBox), /刚加的 24h 内记忆/);
  assert.doesNotMatch(textOf(recentBox), /超过 24h 的旧记忆/);

  // Memories read as prose under their section name: no "+"/"-" diff markers, bullets, [stated] or dates.
  const recentItem = recentBox.findAll((n) => (n.className || "").split(/\s+/).includes("dream-change-item"))[0];
  const recentPage = recentItem.findAll((n) => n.className === "dream-change-page")[0];
  assert.equal(recentPage.textContent, "生活");
  assert.equal(recentPage.attrs.title, "life.md");
  assert.ok(byClass("dream-text-new").some((n) => n.textContent === "刚加的 24h 内记忆"));
  assert.ok(byClass("dream-text-new").some((n) => n.textContent === "60 天前的常驻页待采纳"));
  for (const node of [...byClass("dream-text-new"), ...byClass("dream-text-old")]) {
    assert.doesNotMatch(node.textContent, /^[+-]\s|\[stated\]|\[\d{4}-\d{2}-\d{2}\]/);
  }
  // Actions sit together on the right of each item, apart from the title.
  const recentActions = recentItem.findAll((n) => n.className === "dream-item-actions")[0];
  assert.deepEqual(recentActions.children.map((b) => b.textContent), ["打开", "删除这条"]);
  const pendingActions = pendingBox.findAll((n) => n.className === "dream-item-actions")[0];
  assert.deepEqual(pendingActions.children.map((b) => b.textContent), ["打开", "忽略", "采纳"]);

  // Each memory appears exactly once in either view: "All records" replaces the 24h list, and the
  // pending card on top stays while the timeline skips its proposal.
  const occurrences = (text) => byClass("dream-text-new").filter((n) => n.textContent === text).length;
  assert.equal(occurrences("刚加的 24h 内记忆"), 1);
  assert.equal(occurrences("60 天前的常驻页待采纳"), 1);
  assert.equal(byClass("dream-records-panel").length, 0);
  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.equal(byClass("dream-recent-box").length, 0);
  assert.equal(byClass("dream-pending-box").length, 1);
  assert.equal(occurrences("刚加的 24h 内记忆"), 1);
  assert.equal(occurrences("60 天前的常驻页待采纳"), 1);
  assert.equal(occurrences("超过 24h 的旧记忆"), 1);
  // The records view keeps every action: per-memory delete inside 24h, adopt/dismiss, and undo run.
  assert.equal(byClass("dream-delete-btn").length, 1);
  assert.equal(byClass("dream-adopt-btn").length, 1);
  assert.equal(byClass("dream-dismiss-btn").length, 1);
  assert.equal(byClass("dream-undo-btn").length, 2);

  // First run puts applied changes BEFORE collapsed digests fold with provider tag.
  const firstEntry = byClass("dream-record-entry")[0];
  const childClasses = firstEntry.children.map((c) => c.className);
  assert.ok(childClasses.includes("dream-list"));
  assert.ok(childClasses.indexOf("dream-list") < childClasses.indexOf("dream-digests-fold"));
  const fold = byClass("dream-digests-fold")[0];
  assert.equal(Boolean(fold.open), false);
  assert.match(textOf(fold), /查看本次扫描的 1 个会话/);
  assert.match(textOf(fold), /Codex/);

  // Back to "Recent": delete the 24h memory -> sends applied_index=0 and removes it from 24h box.
  byClass("dream-view-recent")[0].listeners.click[0]();
  assert.equal(byClass("dream-records-panel").length, 0);
  byClass("dream-delete-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), {
    path: "/app/memory/dream/undo",
    body: { run_id: "run-recent", applied_index: 0 },
  });
  assert.equal(byClass("dream-recent-box").length, 0);

  // Click dismiss on the 60-day-old pending proposal -> sends /app/memory/dream/dismiss and clears pending box.
  byClass("dream-dismiss-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), {
    path: "/app/memory/dream/dismiss",
    body: { run_id: "run-old-stated", proposal_index: 0 },
  });
  assert.equal(byClass("dream-pending-box").length, 0);
  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.ok(byClass("is-dismissed").some((n) => n.textContent === "已忽略"));
});

test("recent changes expose retire, split, sources and full undo scope when filtered", async () => {
  const at = new Date().toISOString();
  const harness = createDreamHarness({ state: {
    schedule: {}, seats: [], runs: [{
      run_id: "recent", at, bot: null, status: "completed",
      applied: [
        { action: "retire", page: "projects.md", old_text: "old", refs: ["S1#2"] },
        { action: "split", page: "work.md", subpage: "work/new.md", moved_lines: ["- [stated] moved"] },
        { action: "add", page: "life.md", reverted: true, new_text: "hidden" },
        { action: "add", page: "repo:demo/docs/lessons.md", new_text: "lesson" },
      ],
      unapplied: [{ page: "projects.md", action: "add", reject_reason: "project_leak_detected" }],
    }],
  } });
  await harness.context.window.AgentNaveMemoryDream.load();
  const { byClass } = harness;
  assert.deepEqual(byClass("dream-change-page").map((n) => n.textContent).slice(0, 2), ["项目", "工作"]);
  assert.equal(byClass("is-retired")[0].textContent, "自动撤回");
  assert.equal(byClass("dream-split-summary").length, 1);
  assert.equal(byClass("dream-change-refs")[0].textContent, "来源 S1#2");
  assert.equal(byClass("is-stated").length, 1);
  assert.equal(byClass("dream-delete-btn").length, 0);
  assert.match(byClass("dream-lessons-note")[0].textContent, /主工作树.*docs\/lessons.md.*不支持撤销/);
  harness.recordsBtn().listeners.click[0]();
  const filter = byClass("dream-filter")[0];
  filter.value = "projects.md";
  filter.listeners.change[0]();
  assert.equal(byClass("dream-undo-btn")[0].textContent, "撤销本次全部 2 条，涉及 3 页");
  assert.match(byClass("dream-reject-reason")[0].textContent, /项目专属信息.*project_leak_detected/);
});

test("memory-dream shows memory section names in English and strips line markup from replaced text", async () => {
  const at = new Date(Date.now() - 3600 * 1000).toISOString();
  const harness = createDreamHarness({
    lang: "en",
    state: {
      schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
      seats: [],
      running: false,
      error: null,
      names: {},
      last: null,
      last_effective: null,
      runs: [{
        version: 1,
        run_id: "run-en",
        scope: "general",
        bot: null,
        day: at.slice(0, 10),
        at,
        status: "completed",
        summary: "",
        digests: [],
        applied: [
          { page: "people.md", action: "replace", old_text: "- [stated] Old line [2026-12-01]", new_text: "- [stated] New line [2026-12-15]", reason: "" },
          { page: "environment/macos.md", action: "add", old_text: null, new_text: "* Uses uv [2026-12-15]", reason: "" },
        ],
        unapplied: [],
        undone: false,
      }],
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();
  const pages = harness.byClass("dream-change-page").map((n) => [n.textContent, n.attrs.title]);
  assert.deepEqual(pages, [["People", "people.md"], ["Environment / macos", "environment/macos.md"]]);
  assert.deepEqual(harness.byClass("dream-text-old").map((n) => n.textContent), ["Old line"]);
  assert.deepEqual(harness.byClass("dream-text-new").map((n) => n.textContent), ["New line", "Uses uv"]);
  assert.deepEqual(harness.byClass("dream-delete-btn").map((n) => n.textContent), ["Restore", "Delete"]);
  assert.equal(harness.byClass("is-stated")[0].textContent, "[stated]");
  assert.equal(harness.byClass("dream-section-label")[0].children[0].textContent, "Last 24h");
  assert.equal(harness.byClass("dream-records-btn")[0].textContent, "All records");
});

test("memory-dream pins pending proposals above the block, moves an adopted one into the 24h list, and deletes it by proposal_index", async () => {
  const now = Date.now();
  const oneHourAgo = new Date(now - 3600 * 1000).toISOString();
  const threeDaysAgo = new Date(now - 72 * 3600 * 1000).toISOString();
  const posts = [];
  let current = {
    schedule: { version: 1, enabled: false, seat: null, provider: "codex", account: null, model: "gpt-5.4", effort: null },
    seats: [],
    running: false,
    error: null,
    names: {},
    last: { day: "2026-12-15", trigger: "auto", state: "finished", error: "服务不可用", items: [] },
    last_effective: null,
    runs: [
      {
        version: 1,
        run_id: "run-now",
        scope: "general",
        bot: null,
        day: oneHourAgo.slice(0, 10),
        at: oneHourAgo,
        status: "completed",
        summary: "",
        digests: [],
        applied: [{ page: "life.md", action: "add", old_text: null, new_text: "- 一小时前写入 [2026-12-15]", reason: "自动写入" }],
        unapplied: [],
        undone: false,
      },
      {
        version: 1,
        run_id: "run-old",
        scope: "general",
        bot: null,
        day: threeDaysAgo.slice(0, 10),
        at: threeDaysAgo,
        status: "completed",
        summary: "",
        digests: [],
        applied: [],
        unapplied: [
          {
            page: "preferences.md",
            action: "add",
            old_text: null,
            new_text: "- [stated] 三天前提议的偏好 [2026-12-12]",
            reason: "用户原话",
            adoptable: true,
            reject_reason: "常驻页不自动写入，待用户采纳",
          },
        ],
        undone: false,
      },
    ],
  };
  const root = h("div"), notice = h("div"), pane = h("section");
  root.contains = (target) => root.findAll((n) => n === target).length > 0;
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-dream" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      modelName: (id) => id,
      isHidden: () => false,
      onVisibility() {},
      settings: {
        PROVIDERS: ["codex"],
        PROVIDER_NAMES: { codex: "Codex" },
        SCENE_IDS: ["task", "discussion"],
        incDocVersion() {},
        detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
        currentDoc: { version: 1, clis: {}, modes: {} },
        accounts: [],
        clean: [],
        defaultLabels: {},
        accountsError: null,
        share() {},
      },
      load: async () => structuredClone(current),
      post: async (path, body) => {
        posts.push({ path, body: structuredClone(body) });
        const hit = current.runs.find((r) => r.run_id === body.run_id);
        if (path === "/app/memory/dream/adopt") {
          Object.assign(hit.unapplied[body.proposal_index], { adopted: true, adopted_at: new Date().toISOString() });
          return { ...structuredClone(current), result: { status: "completed", summary: "已采纳" } };
        }
        if (path === "/app/memory/dream/undo" && body.proposal_index != null) {
          hit.unapplied[body.proposal_index].reverted = true;
          return { ...structuredClone(current), result: { status: "completed", summary: "已删除该条已采纳记忆。" } };
        }
        return structuredClone(current);
      },
    },
    document: { hidden: false, activeElement: null, addEventListener() {} },
    addEventListener() {},
    setTimeout() { return 1; },
    clearTimeout() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  await context.window.AgentNaveMemoryDream.load();

  const byClass = (cls) => root.findAll((el) => (el.className || "").split(/\s+/).includes(cls));
  const within = (node, cls) => node.findAll((el) => (el.className || "").split(/\s+/).includes(cls));
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const flush = () => new Promise(setImmediate);

  // ① The pending card sits right under the block title, above the toggle/model card; the error
  // note lives inside that card, below the pending card, as a full-width row of its own.
  const [title, slot, card] = root.children;
  assert.equal(title.textContent, "自动整理");
  const pendingBox = byClass("dream-pending-box")[0];
  assert.equal(slot.children[0], pendingBox);
  assert.match(textOf(pendingBox), /三天前提议的偏好/);
  assert.ok(card.className.split(" ").includes("s-card"));
  assert.equal(within(pendingBox, "dream-note").length, 0);
  const noteRow = within(card, "dream-note-row").find((row) => textOf(row).includes("服务不可用"));
  assert.ok(noteRow);
  assert.ok(within(card, "switch-input").length === 1);

  const recentBox = () => byClass("dream-recent-box")[0];
  const label = recentBox().findAll((n) => n.className === "dream-section-label")[0];
  assert.equal(label.children[0].textContent, "24 小时滚动记忆");
  assert.doesNotMatch(textOf(recentBox()), /三天前提议的偏好/);
  // Reasons are one light line that keeps the full text in its tooltip.
  const reasonLine = within(recentBox(), "dream-change-reason")[0];
  assert.equal(reasonLine.attrs.title, "自动写入");

  // ② Adopting removes the card at once and puts the memory at the top of the 24h list (newest first).
  within(pendingBox, "dream-adopt-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), { path: "/app/memory/dream/adopt", body: { run_id: "run-old", proposal_index: 0 } });
  assert.equal(byClass("dream-pending-box").length, 0);
  assert.equal(root.children[1].children.length, 0);
  const rollingTexts = within(recentBox(), "dream-text-new").map((n) => n.textContent);
  assert.deepEqual(rollingTexts, ["三天前提议的偏好", "一小时前写入"]);
  assert.equal(within(recentBox(), "dream-count")[0].textContent, "2");
  const adoptedItem = within(recentBox(), "dream-change-item")[0];
  assert.ok(within(adoptedItem, "is-adopted").length === 1);

  // In "All records" the adopted memory shows once with 已采纳 and its own delete.
  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.equal(byClass("dream-text-new").filter((n) => n.textContent === "三天前提议的偏好").length, 1);
  assert.equal(byClass("dream-delete-btn").length, 2);
  byClass("dream-view-recent")[0].listeners.click[0]();

  // ③ Deleting the adopted memory sends { run_id, proposal_index } and drops it from the 24h list.
  within(adoptedItem, "dream-delete-btn")[0].listeners.click[0]();
  await flush();
  assert.deepEqual(posts.at(-1), { path: "/app/memory/dream/undo", body: { run_id: "run-old", proposal_index: 0 } });
  assert.equal(notice.textContent, "已删除该条已采纳记忆。");
  assert.deepEqual(within(recentBox(), "dream-text-new").map((n) => n.textContent), ["一小时前写入"]);

  // The timeline marks it 已删除 and offers no delete for it any more.
  byClass("dream-records-btn")[0].listeners.click[0]();
  const oldEntry = byClass("dream-record-entry").find((e) => textOf(e).includes("三天前提议的偏好"));
  assert.ok(within(oldEntry, "is-deleted").some((n) => n.textContent === "已删除"));
  assert.equal(within(oldEntry, "dream-delete-btn").length, 0);
});

test("memory-settings lists pages: resident read-only, descriptions editable, pages switch off and delete after a confirm, new pages added", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  let pages = [
    { name: "profile.md", description: "身份", fixed: true, disabled: false },
    { name: "taste.md", description: "品味", fixed: false, disabled: false },
    { name: "读书.md", description: "读过的书", fixed: false, disabled: true },
  ];
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async (path) => path === "/app/memory/l0" ? { text: "<unsafe>\n### profile.md" } : (path === "/app/memory/pages"
        ? { pages: structuredClone(pages) }
        : { root: "/m", configured_root: null, apps: {}, bosses: [], error: null, memory_error: null }),
      post: async (path, body) => {
        posts.push({ path, body });
        if (path.endsWith("/create") && body.name === "taste") throw new Error("已有同名页面：taste.md");
        if (path.endsWith("/create")) pages = [...pages, { name: `${body.name}.md`, description: body.description, fixed: false, disabled: false }];
        if (path.endsWith("/disable")) pages = pages.map((p) => (p.name === body.name ? { ...p, disabled: body.disabled } : p));
        if (path.endsWith("/delete")) pages = pages.filter((p) => p.name !== body.name);
        return { ok: true, failures: [] };
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  const row = (name) => root.findAll((n) => n.attrs["data-page"] === name)[0];
  const byKey = (key) => root.findAll((n) => n.attrs["data-focus-key"] === key)[0];
  const title = root.findAll((n) => n.tagName === "H2" && n.textContent.startsWith("页面"))[0];
  assert.match(title.children[0].textContent, /做梦模型.*记忆目录/);
  assert.equal(row("profile.md").findAll((n) => n.tagName === "INPUT" || n.tagName === "BUTTON").length, 0);
  assert.ok(byKey("page/taste.md/remove"));
  assert.ok(byKey("page/读书.md/remove"));
  const offBadge = (name) => row(name).findAll((n) => n.className?.includes("memory-page-off"))[0];

  // Every on-demand page has a switch; a page turned off says so and stays listed.
  assert.equal(byKey("page/taste.md/enabled").attrs.role, "switch");
  assert.equal(byKey("page/taste.md/enabled").checked, true);
  assert.equal(offBadge("taste.md"), undefined);
  assert.equal(byKey("page/读书.md/enabled").checked, false);
  assert.equal(offBadge("读书.md").textContent, "已停用");
  // Only the name and description fade: the switch and Delete keep their usual look.
  assert.match(row("读书.md").className, /\bis-page-off\b/);
  assert.doesNotMatch(row("读书.md").className, /\bis-off\b/);
  byKey("page/taste.md/enabled").listeners.change[0]();
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/pages/disable", body: { name: "taste.md", disabled: true } });
  assert.equal(byKey("page/taste.md/enabled").checked, false);
  assert.equal(offBadge("taste.md").textContent, "已停用");
  byKey("page/taste.md/enabled").listeners.change[0]();
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/pages/disable", body: { name: "taste.md", disabled: false } });
  assert.equal(offBadge("taste.md"), undefined);
  posts.length = 0;

  // Editing a description posts on Enter; an unchanged one posts nothing.
  // Names show without `.md`; a new name gets an example; descriptions are textareas that
  // unfold while focused.
  assert.equal(row("taste.md").findAll((n) => n.className?.includes("memory-page-name"))[0].textContent, "taste");
  assert.match(byKey("page/new/name").attrs.placeholder, /eg：reading/);
  const desc = byKey("page/taste.md/description");
  assert.equal(desc.tagName, "TEXTAREA");
  assert.equal(desc.attrs.rows, "1");
  assert.equal(desc.attrs["aria-label"], "taste 的说明");
  desc.listeners.keydown[0]({ key: "Enter" });
  assert.equal(posts.length, 0);
  desc.listeners.input[0]({ target: { value: " 具体作品与风格 " } });
  desc.listeners.keydown[0]({ key: "Enter" });
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/pages/describe", body: { name: "taste.md", description: "具体作品与风格" } });

  // Delete asks first, naming the page and its subpages; cancel posts nothing.
  const confirmBox = () => root.findAll((n) => n.className?.includes("disable-confirm"))[0];
  const before = posts.length;
  byKey("page/读书.md/remove").listeners.click[0]();
  assert.equal(posts.length, before);
  assert.match(confirmBox().attrs["aria-label"], /读书/);
  assert.match(confirmBox().findAll(() => true).map((n) => n.textContent).join(" "), /读书\.md 会连同子页目录 读书\/（如有）一起移到废纸篓/);
  byKey("page/读书.md/keep").listeners.click[0]();
  assert.equal(confirmBox(), undefined);
  assert.equal(posts.length, before);
  byKey("page/读书.md/remove").listeners.click[0]();
  byKey("page/读书.md/confirm").listeners.click[0]();
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/pages/delete", body: { name: "读书.md" } });
  assert.equal(row("读书.md"), undefined);
  assert.equal(confirmBox(), undefined);

  const id = (id) => root.findAll((n) => n.attrs.id === id)[0];
  await id("memory-open").listeners.click[0]();
  assert.equal(posts.at(-1).path, "/app/memory/open");
  await id("memory-preview").listeners.click[0]();
  assert.equal(id("memory-l0").textContent, "<unsafe>\n### profile.md");
  assert.equal(id("memory-l0").hidden, false);
  await id("memory-preview").listeners.click[0]();
  assert.equal(id("memory-l0").hidden, true);
  notice.textContent = "";
  byKey("page/new/name").listeners.keydown[0]({ key: "Enter", keyCode: 229 });
  assert.equal(notice.textContent, "");
  byKey("page/new/add").listeners.click[0]();
  assert.equal(notice.textContent, "请输入页面名");

  // A refused add keeps the draft and shows the reason; a good one clears it and lists the page.
  byKey("page/new/name").listeners.input[0]({ target: { value: "taste" } });
  byKey("page/new/description").listeners.input[0]({ target: { value: "重复" } });
  byKey("page/new/add").listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(notice.textContent, "已有同名页面：taste.md");
  assert.equal(byKey("page/new/name").attrs.value, "taste");
  byKey("page/new/name").listeners.input[0]({ target: { value: "travel" } });
  byKey("page/new/description").listeners.keydown[0]({ key: "Enter" });
  await new Promise(setImmediate);
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/pages/create", body: { name: "travel", description: "重复" } });
  assert.ok(row("travel.md"));
  assert.equal(byKey("page/new/name").attrs.value, "");
  assert.equal(notice.textContent, "已保存");
});

test("memory-settings returns focus to a page switch after saving and to Delete after a cancelled confirm", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const body = { tagName: "BODY" };
  const doc = { hidden: false, body, activeElement: body, addEventListener() {} };
  const focused = [];
  root.contains = (node) => root.findAll((n) => n === node).length > 0;
  root.querySelector = (selector) => {
    const m = /^\[data-focus-key="(.+)"\]$/.exec(selector);
    if (!m) return null;
    const hit = root.findAll((n) => n.attrs["data-focus-key"] === m[1])[0] || null;
    if (hit && !hit.focus) {
      hit.focus = () => {
        if (hit.disabled) return;
        doc.activeElement = hit;
        focused.push(hit.attrs["data-focus-key"]);
      };
    }
    return hit;
  };
  let pages = [{ name: "taste.md", description: "品味", fixed: false, disabled: false }];
  let resolvePost;
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      load: async (path) => (path === "/app/memory/pages"
        ? { pages: structuredClone(pages) }
        : { root: "/m", configured_root: null, apps: {}, bosses: [], error: null, memory_error: null }),
      post: (path, payload) => new Promise((resolve) => {
        resolvePost = () => {
          pages = pages.map((p) => (p.name === payload.name ? { ...p, disabled: payload.disabled } : p));
          resolve({ ok: true, failures: [] });
        };
      }),
    },
    document: doc,
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();
  // The browser drops focus to the body when a redraw removes the focused control.
  const origReplace = root.replaceChildren.bind(root);
  root.replaceChildren = (...kids) => {
    origReplace(...kids);
    if (doc.activeElement !== body && !root.contains(doc.activeElement)) doc.activeElement = body;
  };
  const byKey = (key) => root.findAll((n) => n.attrs["data-focus-key"] === key)[0];

  const toggle = byKey("page/taste.md/enabled");
  doc.activeElement = toggle;
  toggle.listeners.change[0]();
  assert.equal(byKey("page/taste.md/enabled").disabled, true);
  assert.equal(doc.activeElement, body);
  resolvePost();
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.equal(byKey("page/taste.md/enabled").checked, false);
  assert.equal(doc.activeElement, byKey("page/taste.md/enabled"));
  assert.deepEqual(focused, ["page/taste.md/enabled"]);

  focused.length = 0;
  byKey("page/taste.md/remove").listeners.click[0]();
  assert.equal(doc.activeElement, byKey("page/taste.md/keep"));
  byKey("page/taste.md/keep").listeners.click[0]();
  assert.equal(byKey("page/taste.md/keep"), undefined);
  assert.equal(doc.activeElement, byKey("page/taste.md/remove"));
  assert.deepEqual(focused, ["page/taste.md/keep", "page/taste.md/remove"]);
});

test("memory-dream keeps repo lessons in a folded block of their own, off the general activity, counts and filters", async () => {
  const nowIso = new Date().toISOString();
  const lessonRun = {
    run_id: "run-repo-only",
    scope: "general",
    bot: null,
    day: nowIso.slice(0, 10),
    at: nowIso,
    status: "completed",
    summary: "通用记忆：1 个来源，repo:demo-app/docs/lessons.md +1/-0。",
    sources: [],
    digests: [],
    applied: [
      {
        page: "repo:demo-app/docs/lessons.md",
        action: "replace",
        kind: "lesson",
        old_text: "- 旧行原文 [2026-12-01]",
        new_text: "- 现象：构建命中旧缓存；原因：未清 dist；避免方法：构建前清 dist；适用范围：demo-app [2026-12-17]",
        reason: "补记仓库踩坑经验",
        refs: ["S1#1"],
        stated: false,
      },
    ],
    unapplied: [
      { page: "R1", action: "add", kind: "lesson", new_text: "未开启时模型仍给的经验", reason: "", refs: ["S1#1"], stated: false, adoptable: false, reject_reason: "未开启补写项目踩坑经验" },
    ],
    files: [{ file: "repo:demo-app/docs/lessons.md", before: null, after: "abc" }],
    undone: false,
  };
  const mixedRun = {
    run_id: "run-mixed",
    scope: "general",
    bot: null,
    day: nowIso.slice(0, 10),
    at: nowIso,
    status: "completed",
    summary: "通用记忆：1 个来源，work.md +1/-0；repo:demo-app/docs/lessons.md +2/-0。",
    sources: [],
    digests: [],
    applied: [
      { page: "work.md", action: "add", kind: "fact", new_text: "- 在做 demo-app [2026-12-17]", reason: "", refs: ["S1#1"], stated: false },
      { page: "repo:demo-app/docs/lessons.md", action: "add", kind: "lesson", new_text: "- 另一条踩坑 [2026-12-17]", reason: "", refs: ["S1#1"], stated: false },
    ],
    unapplied: [
      { page: "profile.md", action: "add", kind: "fact", new_text: "- 待采纳的档案 [2026-12-17]", reason: "", refs: ["S1#1"], stated: true, adoptable: true },
    ],
    files: [],
    undone: false,
  };
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, seat: null, provider: null, account: null, model: null, effort: null },
      running: false,
      last: null,
      last_effective: null,
      runs: [mixedRun, lessonRun],
      seats: [],
      names: {},
      error: null,
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();
  const { byClass } = harness;
  const within = (node, cls) => node.findAll((el) => (el.className || "").split(/\s+/).includes(cls));
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();

  // The pending proposal stays in its own unfolded card on top.
  const pending = byClass("dream-pending-box")[0];
  assert.ok(pending);
  assert.notEqual(pending.tagName, "DETAILS");
  assert.match(textOf(pending), /待采纳的档案/);

  // Lessons: a closed <details> under the main card, with the switch (off) and every lesson row.
  const fold = byClass("dream-lessons")[0];
  assert.equal(fold.tagName, "DETAILS");
  assert.equal(fold.open, false);
  assert.ok(harness.root.children.indexOf(byClass("dream-main-card")[0]) < harness.root.children.indexOf(byClass("dream-lessons-slot")[0]));
  assert.match(textOf(fold.children[0]), /项目踩坑经验\s+3/);
  const lessonToggle = fold.findAll((n) => n.tagName === "INPUT")[0];
  assert.equal(lessonToggle.checked, false);
  const pages = within(fold, "dream-change-page").map((n) => n.textContent);
  assert.deepEqual(pages, ["demo-app · 踩坑经验", "demo-app · 踩坑经验", "R1"]);
  assert.equal(within(fold, "dream-change-page")[0].attrs.title, "repo:demo-app/docs/lessons.md");
  assert.equal(within(fold, "dream-open-btn").length, 0);
  assert.equal(within(fold, "dream-delete-btn").length, 0);
  assert.ok(within(fold, "dream-text-old").some((n) => n.textContent === "旧行原文"));
  assert.ok(within(fold, "dream-reject-reason").some((n) => n.textContent === "未开启补写项目踩坑经验"));

  // Recent: only the general memory; the summary counts it alone.
  const recentBox = byClass("dream-recent-box")[0];
  assert.deepEqual(within(recentBox, "dream-text-new").map((n) => n.textContent), ["在做 demo-app"]);
  assert.match(byClass("dream-last")[0].textContent, /通用记忆：新增 1 条$/);

  // All records: the lesson-only run disappears, the mixed one keeps its memory row only, and the
  // filter offers no repository page.
  byClass("dream-records-btn")[0].listeners.click[0]();
  const entries = byClass("dream-record-entry");
  assert.equal(entries.length, 1);
  assert.doesNotMatch(textOf(entries[0]), /踩坑|未开启/);
  assert.equal(within(entries[0], "dream-undo-btn").length, 1);
  const filterValues = byClass("dream-filter")[0].children.map((o) => o.attrs.value);
  assert.ok(filterValues.every((v) => !v.startsWith("repo:") && v !== "R1"), filterValues.join(","));

  // Opening the fold survives a redraw; the switch saves only `repo_lessons` on top of the schedule.
  fold.open = true;
  fold.listeners.toggle[0]();
  lessonToggle.checked = true;
  lessonToggle.listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1), {
    path: "/app/memory/dream/settings",
    body: { version: 1, enabled: false, seat: null, provider: null, account: null, model: null, effort: null, repo_lessons: true },
  });
  const reopened = byClass("dream-lessons")[0];
  assert.notEqual(reopened, fold);
  assert.equal(reopened.open, true);
  assert.equal(reopened.findAll((n) => n.tagName === "INPUT")[0].checked, true);

  // Turning it off drops the field instead of sending false.
  const offToggle = reopened.findAll((n) => n.tagName === "INPUT")[0];
  offToggle.checked = false;
  offToggle.listeners.change[0]();
  await harness.flush();
  assert.equal(Object.hasOwn(harness.posts.at(-1).body, "repo_lessons"), false);
});

test("memory-dream labels the lessons block and switch in English", async () => {
  const harness = createDreamHarness({
    lang: "en",
    state: { schedule: { version: 1, enabled: false }, running: false, last: null, last_effective: null, runs: [], seats: [], names: {}, error: null },
  });
  await harness.context.window.AgentNaveMemoryDream.load();
  const fold = harness.byClass("dream-lessons")[0];
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  assert.equal(textOf(fold.children[0]), "Project lessons");
  assert.equal(fold.findAll((n) => n.tagName === "INPUT")[0].attrs["aria-label"], "Backfill project lessons");
});

test("memory-dream renders 24h external [stated] lines safely and deletes via /app/memory/delete-line", async () => {
  const recentAt = new Date(Date.now() - 30 * 60 * 1000).toISOString();
  const xssLine = "- [stated] <img src=x onerror=alert(1)> 原话 [2026-12-18]";
  let current = {
    schedule: { version: 1, enabled: false },
    running: false,
    last: null,
    last_effective: null,
    runs: [],
    recent_external_stated: [
      { at: recentAt, by: "file-change", page: "preferences.md", line: xssLine },
    ],
    seats: [],
    names: {},
    error: null,
  };
  const harness = createDreamHarness({
    state: current,
    onLoad: (path) => (path === "/app/memory/dream" ? structuredClone(current) : undefined),
    onPost: (path, body) => {
      if (path === "/app/memory/delete-line") {
        current = {
          ...current,
          recent_external_stated: current.recent_external_stated.filter(
            (e) => !(e.page === body.page && e.line === body.line),
          ),
        };
        return { ok: true, page: body.page, failures: [] };
      }
      return undefined;
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();

  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const items = harness.byClass("is-external");
  assert.ok(items.length >= 1);
  const lineEl = harness.byClass("dream-external-line")[0];
  assert.equal(lineEl.textContent, xssLine);
  assert.match(textOf(harness.byClass("dream-recent-box")[0]), /外部新增原话/);

  const delBtn = harness.byClass("dream-external-delete-btn")[0];
  delBtn.listeners.click[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1), {
    path: "/app/memory/delete-line",
    body: { page: "preferences.md", line: xssLine },
  });
  assert.equal(harness.byClass("dream-external-line").length, 0);
});

test("memory-dream offers collect_disabled_apps checkboxes for disabled bosses and saves/clears cleanly", async () => {
  const harness = createDreamHarness({
    state: {
      schedule: { version: 1, enabled: false, collect_disabled_apps: ["zcode"] },
      running: false,
      last: null,
      last_effective: null,
      runs: [],
      seats: [],
      names: {},
      error: null,
    },
    settings: {
      memoryBosses: [
        { keys: ["claude"], labels: ["Claude Code"], enabled: true },
        { keys: ["zcode"], labels: ["ZCode"], enabled: false },
        { keys: ["codex", "grok"], labels: ["Codex", "Grok"], enabled: false },
      ],
    },
  });
  await harness.context.window.AgentNaveMemoryDream.load();

  const fold = harness.byClass("dream-collect-fold")[0];
  assert.ok(fold);
  const checks = harness.byClass("dream-collect-check");
  assert.equal(checks.length, 2);
  assert.equal(checks[0].checked, true);
  assert.equal(checks[1].checked, false);

  // Check Codex+Grok -> saves both keys alongside zcode
  checks[1].checked = true;
  checks[1].listeners.change[0]();
  await harness.flush();
  assert.deepEqual(harness.posts.at(-1).body.collect_disabled_apps, ["codex", "grok", "zcode"]);

  // Uncheck all -> omits collect_disabled_apps
  const nextChecks = harness.byClass("dream-collect-check");
  nextChecks[0].checked = false;
  nextChecks[0].listeners.change[0]();
  await harness.flush();
  const nextChecks2 = harness.byClass("dream-collect-check");
  nextChecks2[1].checked = false;
  nextChecks2[1].listeners.change[0]();
  await harness.flush();
  assert.equal(Object.hasOwn(harness.posts.at(-1).body, "collect_disabled_apps"), false);
});

test("memory-settings shows boss off-switch note and cloud sync conflict banner with open-folder button", async () => {
  const root = h("div"), notice = h("div"), pane = h("section");
  const posts = [];
  const state = {
    root: "/Users/me/.agentnave-memory",
    configured_root: null,
    apps: { claude: true, zcode: false },
    bosses: [
      { keys: ["claude"], labels: ["Claude Code"], ids: ["claude"], mark: "claude", enabled: true },
      { keys: ["zcode"], labels: ["ZCode"], ids: ["zcode"], mark: "zcode", enabled: false },
    ],
    conflict_copies: ["profile (conflicted copy).md", "work/api 2.md"],
    error: null,
    memory_error: null,
  };
  const context = vm.createContext({
    AN: {
      h,
      $: (id) => (id === "memory-settings" ? root : id === "notice" ? notice : id === "pane-memory" ? pane : null),
      L: (zh) => zh,
      plural: (_n, zh) => zh,
      load: async (path) => (path === "/app/memory" ? structuredClone(state) : {}),
      post: async (path, body) => {
        posts.push({ path, body });
        return { ok: true };
      },
    },
    document: { hidden: false, addEventListener() {} },
    addEventListener() {},
    window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../memory-settings.js`, "utf8"), context);
  await context.window.AgentNaveMemorySettings.load();

  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ").trim();
  const bossNote = root.findAll((n) => n.className.split(/\s+/).includes("memory-boss-note"))[0];
  assert.ok(bossNote);
  assert.match(bossNote.textContent, /关闭开关将同时停止写入常驻记忆和采集该客户端的聊天记录/);

  const banner = root.findAll((n) => n.className.split(/\s+/).includes("memory-conflict-note"))[0];
  assert.ok(banner);
  assert.match(textOf(banner), /云同步冲突副本/);
  assert.match(textOf(banner), /profile \(conflicted copy\)\.md/);
  assert.match(textOf(banner), /work\/api 2\.md/);

  const openBtn = root.findAll((n) => n.className.split(/\s+/).includes("memory-conflict-open"))[0];
  openBtn.listeners.click[0]();
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(JSON.parse(JSON.stringify(posts.at(-1))), { path: "/app/memory/open", body: {} });
});

test("with general memory off the block moves to the specialists page and keeps only their methods", async () => {
  const root = h("div"), notice = h("div"), general = h("section"), bots = h("section"), slot = h("div");
  general.hidden = true;
  const posts = [], listeners = {};
  let on = { memory_dream: false, specialists: true }, reads = 0;
  const at = new Date().toISOString();
  const state = {
    schedule: { version: 1, enabled: true, provider: "codex", model: "gpt-5.4", repo_lessons: true }, seats: [], running: false,
    last: { day: "2026-12-14", state: "finished", items: [{ bot: null, status: "failed", summary: "通用失败" }, { bot: "video", status: "completed", summary: "ok" }] },
    names: { video: "剪辑" }, recent_external_stated: [{ page: "work.md", line: "- 外部", at }],
    runs: [
      { run_id: "g", bot: null, at, applied: [{ action: "add", page: "work.md", new_text: "通用条目" }], unapplied: [{ action: "add", page: "profile.md", new_text: "待采纳", adoptable: true }] },
      { run_id: "s", bot: "video", at, applied: [{ action: "promote", page: "methods.md", new_text: "先出样片" }], unapplied: [] },
    ],
  };
  const context = vm.createContext({
    AN: {
      h, L: (zh) => zh, modelName: (id) => id, isHidden: () => false, onVisibility() {}, extensions: () => on,
      $: (id) => ({ "memory-dream": root, notice, "pane-memory": general, "pane-bots": bots, "bot-methods": slot })[id] || null,
      settings: {
        PROVIDERS: ["codex"], PROVIDER_NAMES: { codex: "Codex" }, SCENE_IDS: ["task", "discussion"], incDocVersion() {},
        detected: { codex: { installed: true, models: [{ id: "gpt-5.4", efforts: ["medium"] }] } },
        currentDoc: { version: 1, clis: {}, modes: {} }, accounts: [], clean: [], defaultLabels: {}, accountsError: null, share() {},
        memoryBosses: [{ enabled: false, keys: ["grok"], labels: ["Grok"] }],
      },
      load: async (path) => { if (path === "/app/memory/dream") reads += 1; return structuredClone(state); },
      post: async (path, body) => { posts.push([path, structuredClone(body)]); return structuredClone(state); },
    },
    document: { hidden: false, activeElement: null, addEventListener() {} },
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    setTimeout: () => 1, clearTimeout() {}, window: {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../member-models.js`, "utf8"), context);
  vm.runInContext(readFileSync(`${__dirname}/../memory-dream.js`, "utf8"), context);
  const flush = () => new Promise(setImmediate);
  await context.window.AgentNaveMemoryDream.load();
  const byClass = (cls) => root.findAll((n) => typeof n.className === "string" && n.className.split(" ").includes(cls));
  const textOf = (node) => [node.textContent || "", ...(node.children || []).map(textOf)].join(" ");

  assert.ok(slot.children.includes(root));
  assert.match(textOf(root), /方法自动整理/);
  assert.match(textOf(root), /先出样片/);
  assert.doesNotMatch(textOf(root), /通用|待采纳|外部|踩坑|采集例外/);
  for (const cls of ["dream-lessons", "dream-view-switch", "dream-filter", "dream-pending-box", "dream-collect-fold"]) assert.equal(byClass(cls).length, 0, cls);
  assert.equal(byClass("dream-model-picks").length, 1);

  byClass("dream-run-btn")[0].listeners.click[0]();
  await flush();
  byClass("dream-undo-btn")[0].listeners.click[0]();
  await flush();
  // The switch leaves the general settings it does not show as they are.
  const auto = byClass("switch-input")[0];
  auto.checked = false;
  auto.listeners.change[0]();
  await flush();
  assert.deepEqual(posts.map(([path]) => path), ["/app/memory/dream/run", "/app/memory/dream/undo", "/app/memory/dream/settings"]);
  assert.equal(posts[1][1].run_id, "s");
  assert.equal(posts[2][1].repo_lessons, true);

  on = { memory_dream: true, specialists: true };
  general.hidden = false; bots.hidden = true;
  for (const fn of listeners["agentnave:extensions"]) fn({});
  await flush();
  assert.ok(general.children.includes(root));
  assert.match(textOf(root), /待采纳/);
  assert.equal(byClass("dream-lessons").length, 1);

  on = { memory_dream: true, specialists: false };
  for (const fn of listeners["agentnave:extensions"]) fn({});
  await flush();
  byClass("dream-records-btn")[0].listeners.click[0]();
  assert.doesNotMatch(textOf(root), /先出样片|专业员工|剪辑/);

  // Neither: nothing is shown and nothing is read.
  on = { memory_dream: false, specialists: false };
  general.hidden = bots.hidden = true;
  const before = reads;
  for (const fn of listeners["agentnave:extensions"]) fn({});
  await context.window.AgentNaveMemoryDream.load();
  assert.equal(reads, before);
});

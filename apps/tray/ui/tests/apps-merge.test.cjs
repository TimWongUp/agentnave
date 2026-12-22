const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { mirrorSettings } = require("./helpers/settings.cjs");

function createNode(tag, attrs = {}, ...children) {
  const node = {
    tag: tag.split(".")[0],
    tagName: tag.split(".")[0].toUpperCase(),
    className: [tag.split(".").slice(1).join(" "), attrs?.className || attrs?.class || ""].filter(Boolean).join(" ").trim(),
    attrs: {},
    dataset: { ...(attrs?.dataset || {}) },
    children: children.flat(Infinity).filter((c) => c != null && c !== false),
    listeners: {},
    hidden: Boolean(attrs?.hidden),
    disabled: Boolean(attrs?.disabled),
    checked: Boolean(attrs?.checked),
    value: attrs?.value ?? "",
    textContent: "",
    classList: {
      toggle() {},
      add() {},
      remove() {},
      replace() {},
    },
    setAttribute(k, v) {
      if (k === "class") this.className = String(v);
      else if (k === "hidden") this.hidden = true;
      else if (k === "disabled") this.disabled = true;
      else if (k === "checked") this.checked = true;
      else if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }
      this.attrs[k] = String(v);
    },
    getAttribute(k) {
      if (k === "class") return this.className;
      return this.attrs[k] ?? null;
    },
    removeAttribute(k) {
      if (k === "hidden") this.hidden = false;
      if (k === "disabled") this.disabled = false;
      if (k === "checked") this.checked = false;
      delete this.attrs[k];
    },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    replaceChildren(...kids) { this.children = kids.flat(Infinity).filter((c) => c != null && c !== false); },
    append(...kids) { this.children.push(...kids.flat(Infinity).filter((c) => c != null && c !== false)); },
    appendChild(child) { if (child != null && child !== false) this.children.push(child); return child; },
    querySelector: () => null,
    querySelectorAll: () => [],
    focus() {},
    scrollIntoView() {},
  };
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || k === "className" || k === "class" || k === "dataset") continue;
    if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (typeof v === "boolean") {
      if (v) node.setAttribute(k, "");
    } else {
      node.setAttribute(k, v);
    }
  }
  return node;
}

function walk(root, pred, out = []) {
  if (!root || typeof root !== "object") return out;
  if (Array.isArray(root)) {
    for (const item of root) walk(item, pred, out);
    return out;
  }
  if (pred(root)) out.push(root);
  for (const child of root.children || []) walk(child, pred, out);
  return out;
}

function textOf(node) {
  if (node == null || node === false) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  return [node.textContent, ...(node.children || []).map(textOf)].filter(Boolean).join(" ");
}

async function bootAppsPage({ hostsPayload, membersPayload, orchestrationPayload, statusPayload, onPost, deferMembersGet = false, installServiceImpl } = {}) {
  const els = new Map();
  const getEl = (id) => {
    if (!els.has(id)) {
      const node = createNode("div");
      node.id = id;
      node.options = [];
      els.set(id, node);
    }
    return els.get(id);
  };
  const posts = [];
  const gets = [];
  let currentHosts = structuredClone(hostsPayload);
  let currentMembers = structuredClone(membersPayload);

  let serviceInstalled = statusPayload?.service?.state !== "idle";
  let installCalls = 0;
  let resolveDeferredMembers = null;

  const h = (tag, props = {}, ...kids) => createNode(tag, props, ...kids);
  const fetchMock = async (url, options = {}) => {
    const method = options.method || "GET";
    const body = options.body ? JSON.parse(options.body) : undefined;
    if (method === "POST") posts.push({ url, body });
    else gets.push(url);
    if (onPost && method === "POST") {
      const custom = await onPost(url, body, { currentHosts, currentMembers });
      if (custom !== undefined) {
        if (custom && typeof custom === "object" && custom.__fail) {
          return { ok: false, status: custom.status || 500, json: async () => ({ error: custom.error || "保存失败" }) };
        }
        return { ok: true, status: 200, json: async () => structuredClone(custom) };
      }
    }
    if (url === "/settings/members") {
      if (deferMembersGet && !resolveDeferredMembers) {
        return new Promise((resolve) => {
          resolveDeferredMembers = () => resolve({ ok: true, status: 200, json: async () => structuredClone(currentMembers) });
        });
      }
      return { ok: true, status: 200, json: async () => structuredClone(currentMembers) };
    }
    if (url === "/app/hosts") return { ok: true, status: 200, json: async () => structuredClone(currentHosts) };
    if (url === "/app/hosts/refresh") return { ok: true, status: 200, json: async () => structuredClone(currentHosts) };
    if (url === "/app/status") return { ok: true, status: 200, json: async () => structuredClone(statusPayload || { version: "1.22.1", service: { state: "done" } }) };
    if (url === "/app/orchestration") return { ok: true, status: 200, json: async () => structuredClone(orchestrationPayload || { document: { version: 1, preset: "split", host_cli: {} }, bosses: [] }) };
    if (url === "/app/settings") return { ok: true, status: 200, json: async () => ({ settings: { version: 1, max_running: 8, account_concurrency: {} } }) };
    if (url === "/app/cli-install-commands") return { ok: true, status: 200, json: async () => ({ grok: [{ label: "npm", command: "npm i -g @xai/grok" }] }) };
    if (url === "/app/cli-updates") return { ok: true, status: 200, json: async () => ({ clis: {} }) };
    if (url === "/app/members/toggle") {
      const { provider, enabled } = body || {};
      const doc = currentMembers.document ||= { version: 1, clis: {}, modes: { task: {}, discussion: {} } };
      doc.modes ||= { task: {}, discussion: {} };
      doc.modes.task ||= {};
      doc.modes.discussion ||= {};
      currentMembers.disabled_members ||= {};
      if (!enabled) {
        const stashed = {};
        for (const s of ["task", "discussion"]) {
          if (doc.modes[s]?.[provider]) {
            stashed[s] = structuredClone(doc.modes[s][provider]);
            delete doc.modes[s][provider];
          }
        }
        if (Object.keys(stashed).length) currentMembers.disabled_members[provider] = stashed;
      } else {
        const stashed = currentMembers.disabled_members[provider];
        if (stashed && Object.keys(stashed).length) {
          for (const [s, conf] of Object.entries(stashed)) doc.modes[s][provider] = structuredClone(conf);
          delete currentMembers.disabled_members[provider];
        } else {
          for (const s of ["task", "discussion"]) doc.modes[s][provider] ||= { models: [], overrides: {} };
        }
      }
      return { ok: true, status: 200, json: async () => ({ saved: true, document: structuredClone(doc), disabled_members: structuredClone(currentMembers.disabled_members) }) };
    }
    if (url === "/app/members") {
      const prev = currentMembers.document || { modes: {} };
      currentMembers.disabled_members ||= {};
      for (const provider of ["codex", "claude", "codebuddy", "grok", "antigravity", "pi", "deepseek", "zcode"]) {
        const nowOn = Boolean(body?.modes?.task?.[provider] || body?.modes?.discussion?.[provider]);
        if (nowOn) delete currentMembers.disabled_members[provider];
        else {
          const stashed = {};
          if (prev.modes?.task?.[provider]) stashed.task = structuredClone(prev.modes.task[provider]);
          if (prev.modes?.discussion?.[provider]) stashed.discussion = structuredClone(prev.modes.discussion[provider]);
          if (Object.keys(stashed).length) currentMembers.disabled_members[provider] = stashed;
        }
      }
      currentMembers.document = structuredClone(body);
      return { ok: true, status: 200, json: async () => ({ saved: true, document: structuredClone(currentMembers.document), disabled_members: structuredClone(currentMembers.disabled_members) }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };

  const listeners = {};
  const context = vm.createContext({
    fetch: fetchMock,
    localStorage: { getItem: () => null, setItem() {} },
    location: { hash: "#apps", href: "http://agentnave.localhost/settings/#apps" },
    history: { replaceState() {} },
    document: {
      hidden: false,
      visibilityState: "visible",
      activeElement: null,
      getElementById: getEl,
      createElement: (tag) => createNode(tag),
      createTextNode: (t) => String(t),
      createDocumentFragment: () => ({ children: [], appendChild(c) { this.children.push(c); } }),
      addEventListener() {},
      querySelector: () => null,
      querySelectorAll: () => [],
    },
    window: {
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      dispatchEvent(ev) { for (const fn of listeners[ev.type] || []) fn(ev); },
      scrollTo() {},
      scrollBy() {},
    },
    CustomEvent: class { constructor(type, opt) { this.type = type; this.detail = opt?.detail; } },
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    queueMicrotask: (fn) => fn(),
    structuredClone,
  });
  context.AN = {
    h,
    $: getEl,
    L: (zh) => zh,
    relTime: () => "1 分钟前",
    load: async (path) => (await fetchMock(path)).json(),
    post: async (path, body) => (await fetchMock(path, { method: "POST", body: JSON.stringify(body || {}) })).json(),
    installService: installServiceImpl || (async () => {
      installCalls += 1;
      serviceInstalled = true;
      currentHosts.service = { ...(currentHosts.service || {}), installed: true, launcher: "/bin/agentnave-mcp" };
    }),
    hostTile: (mark, label) => h("span.tile", { "data-mark": mark }, label),
    providerHealth: {
      names: { codex: "Codex CLI", claude: "Claude Code", codebuddy: "CodeBuddy Code", grok: "Grok CLI", antigravity: "Antigravity CLI", pi: "Pi Coding Agent", deepseek: "DeepSeek Harness", zcode: "ZCode" },
      rows: (providers) => {
        const out = [];
        for (const [provider, g] of Object.entries(providers || {})) {
          if (g?.default) out.push({ provider, item: g.default });
          for (const [model, item] of Object.entries(g?.models || {})) out.push({ provider, model, item });
        }
        return out;
      },
      name: (row) => row.provider,
      reason: (item) => item.code === "auth" ? "登录失效" : "额度用完",
      recovery: () => "稍后恢复",
    },
    settings: {},
  };

  for (const file of ["settings-state.js", "member-models.js", "member-updates.js", "host-copies.js", "hosts.js", "member-cards.js"]) {
    vm.runInContext(readFileSync(`${__dirname}/../${file}`, "utf8"), context, { filename: file });
  }
  context.AN.settings.el = (tag, attrs, ...kids) => createNode(tag, attrs, ...kids);
  context.AN.settings.textNode = (s) => String(s ?? "");
  context.AN.settings.seatConflicts = () => [];
  context.AN.settings.seatConflictText = () => "";
  context.AN.settings.renderReviewSeats = () => {};
  context.AN.settings.renderOrchestration = () => {};
  context.AN.settings.loadOrchestration = () => {};
  context.AN.settings.renderLeaveConfirm = () => {};
  context.AN.settings.renderAdvancedBar = () => {};
  context.AN.settings.advancedChanges = () => [];
  mirrorSettings(context);

  const loadPromise = context.AN.settings.loadMembers();
  if (!deferMembersGet) {
    await loadPromise;
  }
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  return {
    context, getEl, posts, gets,
    installCalls: () => installCalls,
    currentHosts: () => currentHosts,
    setCurrentHosts: (h) => { currentHosts = structuredClone(h); },
    currentMembers: () => currentMembers,
    resolveMembersGet: async () => { resolveDeferredMembers?.(); await loadPromise; await new Promise(setImmediate); },
  };
}

test("multi-row products group under one app with one switch, WorkBuddy shares CodeBuddy switch, Hermes shows chat-only", async () => {
  const host = (id, boss, label, status = "connected", tested = true) => ({
    id, boss, label, mark: boss, status, tested, installed: true,
    config_path: `/home/.${id}/config.json`,
    root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: status === "connected" }],
    skill: { state: status === "connected" ? "app" : "missing", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 1, skill: 0 },
      absent: [{ mark: "grok", label: "Grok CLI" }],
      hosts: [
        host("claude", "claude", "Claude", "connected"),
        host("claude-desktop", "claude", "Claude 桌面", "available"),
        host("claude@work", "claude", "Claude（工作）", "connected"),
        host("codex", "codex", "Codex", "connected"),
        host("codex@.codex-work", "codex", "Codex（.codex-work）", "available"),
        host("antigravity", "antigravity", "Antigravity", "connected"),
        host("antigravity@t3-abc", "antigravity", "Antigravity（T3 Code）", "available"),
        host("codebuddy", "codebuddy", "CodeBuddy Code", "connected"),
        host("workbuddy", "workbuddy", "WorkBuddy 桌面", "available"),
        host("hermes", "hermes", "Hermes", "connected"),
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { claude: { models: [], overrides: {} }, codex: { models: [], overrides: {} }, antigravity: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
          discussion: { claude: { models: [], overrides: {} }, codex: { models: [], overrides: {} }, antigravity: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
        },
      },
      detected: {
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: ["medium", "high"] },
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: ["medium", "high"] },
        antigravity: { installed: true, models: [{ id: "gemini-4" }], efforts: [] },
        codebuddy: { installed: true, models: [{ id: "cb-1" }], efforts: [] },
      },
      disabled_members: {},
    },
  });

  const items = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item"));
  assert.deepEqual(items.map((n) => n.dataset.app), ["codex", "claude", "codebuddy", "antigravity", "hermes"]);

  // CodeBuddy + WorkBuddy share exactly ONE switch and NO separate WorkBuddy app row.
  const switches = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-exec-switch"));
  assert.equal(switches.length, 4);
  const hermesItem = items.find((n) => n.dataset.app === "hermes");
  assert.equal(walk(hermesItem, (n) => n.className?.includes("app-exec-switch")).length, 0);
  assert.match(textOf(hermesItem), /仅聊天/);

  // Expanding Claude shows all 3 entries (claude, claude-desktop, claude@work) as individual connection rows.
  const claudePick = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:claude")[0];
  claudePick.listeners.click[0]();
  const connRows = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-conn-row"));
  assert.deepEqual(connRows.map((n) => n.dataset.host), ["claude", "claude-desktop", "claude@work"]);

  // Expanding CodeBuddy shows both CodeBuddy Code and WorkBuddy 桌面 as individual connection rows.
  const cbPick = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codebuddy")[0];
  cbPick.listeners.click[0]();
  const cbConns = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-conn-row"));
  assert.deepEqual(cbConns.map((n) => n.dataset.host), ["codebuddy", "workbuddy"]);
});

test("Rule 3: toggling Can run tasks OFF saves without confirmation (even for last CLI) and toggling ON restores defaults, effort, overrides and split scenes across reload", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": { effort: "high" }, "gpt-5": { effort: "low" } } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: { "gpt-6": { effort: "xhigh" } } } },
          discussion: { codex: { models: [], default: "gpt-5", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6", efforts: ["medium", "high", "xhigh"] }, { id: "gpt-5", efforts: ["low", "medium"] }], efforts: ["low", "medium", "high", "xhigh"] },
      },
      disabled_members: {},
    },
  });

  // Toggle OFF directly: no confirmation prompt, immediately persists empty modes and stashes settings.
  const swOff = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(swOff.checked, true);
  swOff.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);

  assert.equal(app.context.AN.settings.pendingDisable, null);
  const togglePosts = app.posts.filter((p) => p.url === "/app/members/toggle");
  assert.equal(togglePosts.length, 1);
  assert.deepEqual(togglePosts[0].body, { provider: "codex", enabled: false });
  assert.deepEqual(app.currentMembers().document.modes, { task: {}, discussion: {} });
  assert.ok(app.currentMembers().disabled_members.codex.task.default === "gpt-6");
  assert.ok(app.currentMembers().disabled_members.codex.discussion.default === "gpt-5");

  // Simulate full App restart (reload from backend /settings/members).
  await app.context.AN.settings.loadMembers();
  await new Promise(setImmediate);
  const swAfterRestart = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(swAfterRestart.checked, false);

  // Toggle ON again: exact task + discussion defaults and overrides are restored!
  await swAfterRestart.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  const restored = app.currentMembers().document;
  assert.equal(restored.modes.task.codex.default, "gpt-6");
  assert.deepEqual(restored.modes.task.codex.overrides, { "gpt-6": { effort: "xhigh" } });
  assert.equal(restored.modes.discussion.codex.default, "gpt-5");
  assert.equal(app.currentMembers().disabled_members.codex, undefined);
});

test("Rule 4 & Rule 6 & Rule 7: disconnect lives in Advanced with confirmation, alerts stay outside Advanced, and single Refresh updates both hosts and models", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        {
          id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true,
          config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
          layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
          skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" },
          reload: { state: "required", reason: "config", token: "t1", copies: [] },
          launcher: { stale: true, current: "/old/mcp", expected: "/new/mcp" },
        },
        {
          id: "pi", boss: "pi", label: "Pi", mark: "pi", status: "available", tested: false, installed: true,
          config_path: "/home/.pi/mcp.json", root: { path: "/home/.pi", source: "default" },
          layers: [{ path: "/home/.pi/mcp.json", scope: "user", has_entry: false }],
          skill: { state: "missing", path: "/home/.pi/skills", version: null },
          reload: { state: "not_connected" },
        },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { codex: { models: [], overrides: {} }, pi: { models: [], overrides: {} } },
          discussion: { codex: { models: [], overrides: {} }, pi: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      provider_health: { codex: { default: { code: "auth", until: null } } },
      disabled_members: {},
    },
  });

  // Rule 6: alerts (reload, stale launcher, auth expired) are visible while Advanced is closed!
  const codexAlerts = textOf(walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-alerts"))[0]);
  assert.match(codexAlerts, /接入配置已更新/);
  assert.match(codexAlerts, /启动器/);
  assert.match(codexAlerts, /登录失效/);
  // Disconnect button is NOT visible while Advanced is collapsed.
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.attrs?.["data-act"] === "remove").length, 0);

  // Open Advanced -> Disconnect button appears -> clicking opens 2-step confirmation.
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/adv")[0].listeners.click[0]();
  const disconnectBtn = walk(app.getEl("cli-cards"), (n) => n.attrs?.["data-act"] === "remove")[0];
  assert.ok(disconnectBtn);
  disconnectBtn.listeners.click[0]();
  assert.ok(walk(app.getEl("cli-cards"), (n) => n.attrs?.["data-act"] === "confirm")[0], "2-step confirmation shown");

  // Rule 4: Legacy unconnected-but-enabled Pi row keeps its switch ON and offers a Connect button.
  const piSwitch = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(piSwitch.checked, true);
  assert.ok(walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/quick-connect")[0]);

  // Rule 7: Single refreshAllApps triggers BOTH /app/hosts/refresh AND POST /settings/members.
  app.posts.length = 0;
  await app.context.AN.settings.refreshAllApps();
  assert.ok(app.posts.some((p) => p.url === "/app/hosts/refresh"));
  assert.ok(app.posts.some((p) => p.url === "/settings/members"));
});

test("Round 2 #1 & #2: fresh unconnected apps show Connect button only (no switch, no disabled note), and one-click installs service before connecting", async () => {
  const host = (id, boss, label, tested = true) => ({
    id, boss, label, mark: boss, status: "available", tested, installed: true,
    config_path: `/home/.${id}/config.json`,
    root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: false }],
    skill: { state: "missing", path: `/home/.${id}/skills`, version: null },
    reload: { state: "not_connected", copies: [] },
  });
  const app = await bootAppsPage({
    statusPayload: { version: "1.22.1", service: { state: "idle" } },
    hostsPayload: {
      service: { installed: false, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        host("codex", "codex", "Codex", true),
        host("claude", "claude", "Claude Code", true),
        host("pi", "pi", "Pi", false),
      ],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: {}, discussion: {} } },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect") {
        const h = state.currentHosts.hosts.find((x) => x.id === body.id);
        if (h) h.status = "connected";
        state.currentMembers.document.modes.task[body.id] = { models: [], overrides: {} };
        state.currentMembers.document.modes.discussion[body.id] = { models: [], overrides: {} };
        return state.currentHosts;
      }
      return undefined;
    },
  });

  // No switches, no switch column header, every row has a clickable Connect button even before service is installed.
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-exec-switch")).length, 0);
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.className?.includes("apps-cap")).length, 0);
  const quickBtns = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey?.endsWith("/quick-connect"));
  assert.equal(quickBtns.length, 3);
  assert.ok(quickBtns.every((b) => !b.disabled));

  // Never-connected app detail does NOT show "已关闭执行任务".
  assert.doesNotMatch(textOf(app.getEl("cli-cards")), /已关闭执行任务/);

  // Top banner offers one-click install + connect for tested apps (excluding untested Pi).
  const bannerInstallConnect = walk(app.getEl("svc-banner"), (n) => n.attrs?.["data-act"] === "install-connect")[0];
  assert.ok(bannerInstallConnect, "one-click install+connect button shown in #svc-banner");

  // Clicking row Connect on Codex installs service first, then connects Codex.
  const codexBtn = quickBtns.find((b) => b.dataset.focusKey === "codex/quick-connect");
  await codexBtn.listeners.click[0]({ stopPropagation() {} });
  assert.equal(app.installCalls(), 1);
  assert.ok(app.posts.some((p) => p.url === "/app/hosts/connect" && p.body.id === "codex"));
});

test("Round 2 #3 & #4: Advanced host entries collapse technical details by default, surface Skill issues outside folds, and deduplicate row error markers", async () => {
  const host = (id, boss, label, extra = {}) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`,
    root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true, command: "/bin/agentnave-mcp" }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
    ...extra,
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        host("claude", "claude", "Claude Code", { skill: { state: "blocked", reason: "目录只读", path: "/home/.claude/skills" } }),
        host("claude-desktop", "claude", "Claude 桌面"),
        host("claude@work", "claude", "Claude（工作）"),
        host("codebuddy", "codebuddy", "CodeBuddy Code", { status: "needs_attention", problem: "JSON 损坏" }),
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { claude: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
          discussion: { claude: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
        },
      },
      detected: {
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
        codebuddy: { installed: true, models: [{ id: "cb-1" }], efforts: [] },
      },
      disabled_members: {},
    },
  });

  // #3: Blocked Skill alert is visible OUTSIDE Advanced on the Claude card and in alerts.
  const claudeItem = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.dataset.app === "claude")[0];
  assert.match(textOf(claudeItem), /Skill 无法安装/);
  assert.match(textOf(claudeItem), /符号链接/);

  // Open Advanced -> 3 compact host rows, each with collapsed "接入详情" (aria-expanded="false"), technical metadata hidden until expanded.
  walk(claudeItem, (n) => n.dataset?.focusKey === "claude/adv")[0].listeners.click[0]();
  const detailToggles = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-detail-toggle"));
  assert.equal(detailToggles.length, 3);
  assert.ok(detailToggles.every((btn) => btn.getAttribute("aria-expanded") === "false"));
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-host-details")).length, 0);

  // Expanding one entry's "接入详情" reveals its config path and root.
  detailToggles[0].listeners.click[0]();
  const expandedDetails = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-host-details"));
  assert.equal(expandedDetails.length, 1);
  assert.match(textOf(expandedDetails[0]), /config\.json/);
  assert.match(textOf(expandedDetails[0]), /已写入的配置/);

  // #4: CodeBuddy has "需要处理" badge -> NO duplicate red "!" icon and NO duplicate "需要处理" in subtitle.
  const cbItem = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.dataset.app === "codebuddy")[0];
  const cbMain = walk(cbItem, (n) => n.className?.includes("app-row-main"))[0];
  assert.equal(walk(cbMain, (n) => n.className?.includes("app-err-dot")).length, 0);
  const cbSub = walk(cbMain, (n) => n.className?.includes("app-sub"))[0];
  assert.doesNotMatch(textOf(cbSub), /需要处理/);
});

test("review #1: switch stays disabled and ignores clicks before initial /settings/members GET completes", async () => {
  const app = await bootAppsPage({
    deferMembersGet: true,
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": { effort: "high" } } } },
        modes: { task: { codex: { models: [], default: "gpt-6", overrides: {} } }, discussion: {} },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: ["high"] } },
      disabled_members: {},
    },
  });

  // Hosts already rendered the row while /settings/members is still pending.
  const swBefore = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.ok(swBefore, "codex switch rendered from hosts");
  assert.equal(swBefore.disabled, true, "switch MUST be disabled until initial members GET finishes");
  await swBefore.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url.startsWith("/app/members")).length, 0, "must not POST before initial GET finishes");

  // Once GET finishes, switch enables and reflects real server state.
  await app.resolveMembersGet();
  const swAfter = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(swAfter.disabled, false);
  assert.equal(swAfter.checked, true);
});

test("review #2: failed toggle ON preserves disk stash and discussion-only scope on retry without reload", async () => {
  let failOnce = true;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: { version: 1, clis: { codex: { models: { "gpt-6": {} } } }, modes: { task: {}, discussion: {} } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: ["high"] } },
      disabled_members: {
        codex: { discussion: { models: [], default: "gpt-6", overrides: { "gpt-6": { notes: "只开会" } } } },
      },
    },
    onPost: async (url) => {
      if ((url === "/app/members" || url === "/app/members/toggle") && failOnce) {
        failOnce = false;
        return { __fail: true, status: 500, error: "模拟保存失败" };
      }
      return undefined;
    },
  });

  // First attempt fails -> switch snaps back OFF and disk stash stays intact.
  const sw1 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  await sw1.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  const swAfterFail = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(swAfterFail.checked, false);

  // Retry immediately WITHOUT reload -> must restore discussion-only with default & overrides (NOT open task).
  await swAfterFail.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().document.modes.task.codex, undefined, "must not open task for discussion-only stashed CLI");
  assert.equal(app.currentMembers().document.modes.discussion.codex?.default, "gpt-6");
  assert.deepEqual(app.currentMembers().document.modes.discussion.codex?.overrides, { "gpt-6": { notes: "只开会" } });
});

test("review #3: disabling last scene via split-scene selector then toggling row switch ON restores that scene", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": { effort: "high" } } } },
        modes: {
          task: {},
          discussion: { codex: { models: [], default: "gpt-6", overrides: { "gpt-6": { notes: "讨论专用" } } } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6", efforts: ["medium", "high"] }], efforts: ["medium", "high"] } },
      disabled_members: {},
    },
  });

  // Disable the last remaining scene via split-scene changeSlot.
  app.context.AN.settings.changeSlot("codex", "discussion", { enabled: false });
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().document.modes.discussion.codex, undefined);
  assert.equal(app.currentMembers().disabled_members.codex?.discussion?.default, "gpt-6");

  // Immediately flip row switch ON without reloading -> must restore discussion-only with saved default/overrides.
  const sw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(sw.checked, false);
  await sw.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().document.modes.task.codex, undefined, "must not open task");
  assert.equal(app.currentMembers().document.modes.discussion.codex?.default, "gpt-6");
  assert.deepEqual(app.currentMembers().document.modes.discussion.codex?.overrides, { "gpt-6": { notes: "讨论专用" } });
});

test("review #6: failed installSvc clears installing banner and re-enables Connect buttons for retry", async () => {
  const app = await bootAppsPage({
    statusPayload: { version: "1.22.1", service: { state: "idle" } },
    installServiceImpl: async () => { throw new Error("安装超时"); },
    hostsPayload: {
      service: { installed: false, launcher: null },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: false,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: false }],
        skill: { state: "missing", path: "/home/.codex/skills", version: null }, reload: { state: "not_connected", copies: [] },
      }],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: {}, discussion: {} } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
  });

  const btn = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/quick-connect")[0];
  await btn.listeners.click[0]();
  await new Promise(setImmediate);

  const bannerText = textOf(app.getEl("svc-banner"));
  assert.match(bannerText, /安装超时/, "banner must show install failure message");
  assert.doesNotMatch(bannerText, /安装中…/, "banner must not stay stuck in installing state");
  const btnAfter = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/quick-connect")[0];
  assert.equal(btnAfter.disabled, false, "Connect button must be re-enabled for retry");
});

test("review #7: refreshClaudeFlags updates badges in place without rebuilding Claude DOM or account input", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "claude", boss: "claude", label: "Claude Code", mark: "claude", status: "connected", tested: true, installed: true, has_host_env: true,
        config_path: "/home/.claude/config.json", root: { path: "/home/.claude", source: "default" },
        layers: [{ path: "/home/.claude/config.json", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.claude/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: { claude: { models: [], overrides: {} } }, discussion: { claude: { models: [], overrides: {} } } } },
      detected: { claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] } },
      disabled_members: {},
    },
  });

  // Wire querySelector on mock document + row top so refreshClaudeFlags can find the existing Claude item.
  const cards = app.getEl("cli-cards");
  const claudeItem = walk(cards, (n) => n.className?.includes("app-item") && n.dataset.app === "claude")[0];
  const rowTop = walk(claudeItem, (n) => n.className?.includes("app-row-top"))[0];
  const sentinelInput = createNode("input", { className: "account-detail-input", value: "测试" });
  claudeItem.appendChild(sentinelInput);
  rowTop.querySelector = (sel) => {
    if (sel.includes("is-dirty")) return walk(rowTop, (n) => n.className?.includes("is-dirty"))[0] || null;
    if (sel.includes("is-error")) return walk(rowTop, (n) => n.className?.includes("is-error"))[0] || null;
    return null;
  };
  claudeItem.querySelector = (sel) => (sel === ".app-row-top" ? rowTop : null);
  app.context.document.querySelector = (sel) => (sel === '.app-item[data-app="claude"]' ? claudeItem : null);

  let dirtyFlag = true;
  app.context.AN.settings.accountHasDirty = () => dirtyFlag;
  app.context.AN.settings.accountHasError = () => false;

  app.context.AN.settings.refreshClaudeFlags();
  // The exact same claudeItem & sentinelInput instance must remain in place (NOT replaced by renderCards).
  const claudeAfter = walk(cards, (n) => n.className?.includes("app-item") && n.dataset.app === "claude")[0];
  assert.equal(claudeAfter, claudeItem, "refreshClaudeFlags must not rebuild the Claude item DOM");
  assert.ok(claudeAfter.children.includes(sentinelInput), "rename input must stay mounted");
  assert.ok(walk(rowTop, (n) => n.className?.includes("is-dirty")).length === 1, "dirty badge added in place");
});

test("review #8: host poll reload skips re-render while focus is on an app form control outside Advanced or while settings are dirty", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{
        id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true,
        config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
        layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: true }],
        skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
      }],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: { codex: { models: [], overrides: {} } }, discussion: { codex: { models: [], overrides: {} } } } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
  });

  let renders = 0;
  const origRender = app.context.AN.settings.renderCards;
  app.context.AN.settings.renderCards = () => { renders += 1; origRender(); };

  // Focus is on a model select outside .app-adv-body inside #pane-apps.
  app.context.document.activeElement = {
    closest: (sel) => sel.includes("#pane-apps select") || sel.includes(".member-model"),
  };
  const updated = structuredClone(app.currentHosts());
  updated.hosts[0].last_action = { ok: true, message: "ok", at: "2026-12-22T06:00:00Z" };
  app.setCurrentHosts(updated);
  await app.context.AN.hosts.reload();
  assert.equal(renders, 0, "poll reload must not rebuild DOM while user holds focus on a control in #pane-apps");

  // Clear focus, mark settings dirty -> poll reload must STILL skip rebuild.
  app.context.document.activeElement = null;
  app.context.AN.settings.dirty = true;
  await app.context.AN.hosts.reload();
  assert.equal(renders, 0, "poll reload must not rebuild DOM while settings have unsaved changes");
});

test("review #10 & #11: legacy unconnected app keeps switch after toggling OFF (via stash), and multi-entry host_cli rows carry entry names", async () => {
  const host = (id, boss, label, status = "connected") => ({
    id, boss, label, mark: boss, status, tested: true, installed: true, has_host_env: status === "connected",
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: status === "connected" }],
    skill: { state: status === "connected" ? "app" : "missing", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    orchestrationPayload: {
      document: { version: 1, preset: "split", host_cli: {} },
      bosses: [
        { keys: ["claude"], ids: ["claude"], labels: ["Claude Code"], mark: "claude" },
        { keys: ["claude@work"], ids: ["claude@work"], labels: ["Claude（工作）"], mark: "claude" },
      ],
    },
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        host("claude", "claude", "Claude Code", "connected"),
        host("claude@work", "claude", "Claude（工作）", "connected"),
        host("pi", "pi", "Pi", "available"),
        host("grok", "grok", "Grok", "available"),
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { claude: { models: [], overrides: {} }, pi: { models: [], overrides: {} } },
          discussion: { claude: { models: [], overrides: {} }, pi: { models: [], overrides: {} } },
        },
      },
      detected: {
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
        grok: { installed: true, models: [{ id: "grok-1" }], efforts: [] },
      },
      disabled_members: {},
    },
  });

  // #10: Newly detected unconnected Grok has NO switch; legacy unconnected-but-enabled Pi HAS switch.
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "grok/membership").length, 0);
  const piSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(piSw.checked, true);

  // Turning Pi OFF stashes it on disk -> switch MUST STAY visible (unchecked) so user can turn it back ON!
  await piSw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  const piSwOff = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.ok(piSwOff, "legacy unconnected Pi must still keep its switch after turning OFF");
  assert.equal(piSwOff.checked, false);

  // Turn Pi back ON cleanly.
  await piSwOff.listeners.change[0]({ target: { checked: true } });
  await new Promise(setImmediate);
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0].checked, true);

  // #11: Claude has 2 distinct host_cli entries -> each row in Advanced includes its entry label.
  if (!walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/adv").length) {
    walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:claude")[0].listeners.click[0]();
  }
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/adv")[0].listeners.click[0]();
  const hostCliRows = walk(app.getEl("cli-cards"), (n) => n.className?.includes("hc-hostcli"));
  assert.equal(hostCliRows.length, 2);
  const labels = hostCliRows.map((r) => textOf(r));
  assert.ok(labels.some((t) => t.includes("同款 CLI 的任务（Claude Code）")));
  assert.ok(labels.some((t) => t.includes("同款 CLI 的任务（Claude（工作））")));
});

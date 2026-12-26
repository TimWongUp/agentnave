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

async function bootAppsPage({ hostsPayload, membersPayload, orchestrationPayload, statusPayload, onPost, onGet, deferMembersGet = false, installServiceImpl, beforeLoad } = {}) {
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
    if (onGet && method === "GET") {
      const custom = await onGet(url, { currentHosts, currentMembers });
      if (custom !== undefined) {
        if (custom && typeof custom === "object" && custom.__fail) {
          return { ok: false, status: custom.status || 500, json: async () => ({ error: custom.error || "读取失败" }) };
        }
        return { ok: true, status: 200, json: async () => structuredClone(custom) };
      }
    }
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
      const base = body?.base;
      const doc = body?.document;
      if (!base || !doc) return { ok: false, status: 400, json: async () => ({ error: "请求体必须含 base 与 document" }) };
      const cur = structuredClone(currentMembers.document || { version: 1, clis: {}, modes: { task: {}, discussion: {} } });
      cur.clis ||= {};
      cur.modes ||= {};
      const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
      const normScene = (s) => (s ? { overrides: {}, ...s } : null);
      const providers = ["codex", "claude", "codebuddy", "grok", "antigravity", "pi", "deepseek", "zcode"];
      for (const p of providers) {
        const baseOn = Boolean(base.modes?.task?.[p] || base.modes?.discussion?.[p]);
        const curOn = Boolean(cur.modes?.task?.[p] || cur.modes?.discussion?.[p]);
        const docOn = Boolean(doc.modes?.task?.[p] || doc.modes?.discussion?.[p]);
        if (baseOn && !curOn && docOn) {
          const edited = ["task", "discussion"].some((s) => !same(normScene(doc.modes?.[s]?.[p]), normScene(base.modes?.[s]?.[p])));
          if (edited) return { ok: false, status: 409, json: async () => ({ error: `${p} 已在其他位置关闭，未保存本次场景修改；请先重新开启后再修改` }) };
        }
      }
      const merged = structuredClone(cur);
      delete merged.defaults;
      for (const p of providers) {
        const bCli = base.clis?.[p] ?? null;
        const dCli = doc.clis?.[p] ?? null;
        if (!same(dCli, bCli)) {
          const nextCli = structuredClone(merged.clis[p] || { models: {} });
          nextCli.models ||= {};
          for (const field of ["allowed_models", "executable_source"]) {
            if (!same(dCli?.[field], bCli?.[field]) || (dCli && Object.hasOwn(dCli, field)) !== (bCli && Object.hasOwn(bCli, field))) {
              if (dCli && Object.hasOwn(dCli, field)) nextCli[field] = structuredClone(dCli[field]);
              else delete nextCli[field];
            }
          }
          const keys = new Set([...Object.keys(bCli?.models || {}), ...Object.keys(dCli?.models || {}), ...Object.keys(nextCli.models)]);
          for (const m of keys) {
            const bm = bCli?.models && Object.hasOwn(bCli.models, m) ? bCli.models[m] : undefined;
            const dm = dCli?.models && Object.hasOwn(dCli.models, m) ? dCli.models[m] : undefined;
            if (!same(dm, bm) || (dm === undefined) !== (bm === undefined)) {
              if (dm === undefined) delete nextCli.models[m];
              else nextCli.models[m] = structuredClone(dm);
            }
          }
          if (!dCli && !Object.keys(nextCli.models).length && !Object.hasOwn(nextCli, "allowed_models") && !Object.hasOwn(nextCli, "executable_source")) {
            delete merged.clis[p];
          } else {
            merged.clis[p] = nextCli;
          }
        }
        for (const s of ["task", "discussion"]) {
          if (!Object.hasOwn(cur.modes, s)) {
            merged.modes[s] = structuredClone(doc.modes?.[s] || {});
            continue;
          }
          merged.modes[s] ||= {};
          const bs = normScene(base.modes?.[s]?.[p]);
          const ds = normScene(doc.modes?.[s]?.[p]);
          if (!same(ds, bs)) {
            if (doc.modes?.[s]?.[p]) merged.modes[s][p] = structuredClone(doc.modes[s][p]);
            else delete merged.modes[s][p];
          }
        }
      }
      currentMembers.disabled_members ||= {};
      for (const provider of providers) {
        const nowOn = Boolean(merged.modes?.task?.[provider] || merged.modes?.discussion?.[provider]);
        if (nowOn) delete currentMembers.disabled_members[provider];
        else {
          const stashed = {};
          if (cur.modes?.task?.[provider]) stashed.task = structuredClone(cur.modes.task[provider]);
          if (cur.modes?.discussion?.[provider]) stashed.discussion = structuredClone(cur.modes.discussion[provider]);
          if (Object.keys(stashed).length) currentMembers.disabled_members[provider] = stashed;
        }
      }
      currentMembers.document = structuredClone(merged);
      return { ok: true, status: 200, json: async () => ({ saved: true, document: structuredClone(merged), disabled_members: structuredClone(currentMembers.disabled_members) }) };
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
      querySelectorAll: (sel) => (sel === ".app-exec-switch"
        ? walk(getEl("cli-cards"), (n) => String(n.className || "").split(/\s+/).includes("app-exec-switch"))
        : []),
    },
    window: {
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      dispatchEvent(ev) { for (const fn of listeners[ev.type] || []) fn(ev); },
      scrollTo() {},
      scrollBy() {},
    },
    CustomEvent: class { constructor(type, opt) { this.type = type; this.detail = opt?.detail; } },
    setTimeout: (fn, ms = 0) => {
      if (ms <= 50) {
        const t = globalThis.setTimeout(fn, ms);
        t.unref?.();
        return t;
      }
      return 1;
    },
    clearTimeout: (id) => {
      if (id && typeof id === "object") globalThis.clearTimeout(id);
    },
    setInterval: () => 1,
    clearInterval() {},
    queueMicrotask: (fn) => fn(),
    AbortController: globalThis.AbortController,
    structuredClone,
  });
  const commonCtx = vm.createContext({
    document: { documentElement: { lang: "zh", dataset: {}, classList: { toggle() {} } }, querySelectorAll: () => [], querySelector: () => null, addEventListener() {} },
    navigator: { clipboard: { writeText: async () => {} } },
    window: { ANAppearance: { applyTheme() {}, reducedMotion: { matches: true } }, addEventListener() {}, dispatchEvent() {} },
    CustomEvent: class { constructor(type, opt) { this.type = type; this.detail = opt?.detail; } },
    localStorage: { getItem: () => null, setItem() {} },
    fetch: fetchMock,
    AbortController: globalThis.AbortController,
    setTimeout: context.setTimeout,
    clearTimeout: context.clearTimeout,
    setInterval: () => 1,
    clearInterval() {},
  });
  vm.runInContext(readFileSync(`${__dirname}/../common.js`, "utf8"), commonCtx, { filename: "common.js" });

  context.AN = {
    h,
    $: getEl,
    L: (zh) => zh,
    relTime: () => "1 分钟前",
    fetchJson: commonCtx.window.AN.fetchJson,
    load: commonCtx.window.AN.load,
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
  Object.assign(context.AN.settings, { renderBadge() {}, orchestrationUnsaved: () => false });
  context.AN.settings.advancedChanges = () => [];
  mirrorSettings(context);

  if (typeof beforeLoad === "function") beforeLoad(context);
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

  // Expand Codex to inspect its detail alerts and Advanced fold.
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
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

  // Expand Claude to inspect its alerts and Advanced fold.
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:claude")[0].listeners.click[0]();
  // #3: Blocked Skill alert is visible OUTSIDE Advanced on the Claude card and in alerts.
  const claudeItem = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.dataset.app === "claude")[0];
  assert.match(textOf(claudeItem), /Skill 无法安装/);
  assert.match(textOf(claudeItem), /符号链接/);

  // The per-account limit is in plain sight before Advanced is opened, and in no second place after.
  const limits = () => walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/concurrency");
  const inAdvanced = () => walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-body")).flatMap((body) => walk(body, (n) => n.dataset?.focusKey === "claude/concurrency"));
  assert.equal(walk(claudeItem, (n) => n.dataset?.focusKey === "claude/adv")[0].getAttribute("aria-expanded"), "false");
  assert.equal(limits().length, 1);

  // Open Advanced -> 3 compact host rows, each with collapsed "接入详情" (aria-expanded="false"), technical metadata hidden until expanded.
  walk(claudeItem, (n) => n.dataset?.focusKey === "claude/adv")[0].listeners.click[0]();
  const detailToggles = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-detail-toggle"));
  assert.equal(detailToggles.length, 3);
  assert.deepEqual([limits().length, inAdvanced().length], [1, 0]);
  assert.ok(detailToggles.every((btn) => btn.getAttribute("aria-expanded") === "false"));
  assert.equal(walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-host-details")).length, 0);

  // Expanding one entry's "接入详情" reveals its config path and root.
  detailToggles[0].listeners.click[0]();
  const expandedDetails = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-adv-host-details"));
  assert.equal(expandedDetails.length, 1);
  assert.match(textOf(expandedDetails[0]), /config\.json/);
  assert.match(textOf(expandedDetails[0]), /已写入的配置/);

  // #4: CodeBuddy has "需要处理" badge -> NO duplicate "需要处理" in subtitle; Claude suppresses red "!" once a bad badge is already shown.
  assert.equal(walk(claudeItem, (n) => n.className?.includes("app-row-sub")).length, 1, "subtitle class .app-row-sub is rendered on app rows");
  const cbItem = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.dataset.app === "codebuddy")[0];
  const cbMain = walk(cbItem, (n) => n.className?.includes("app-row-main"))[0];
  const cbBadBadges = walk(cbMain, (n) => n.className?.includes("badge-bad"));
  assert.equal(cbBadBadges.length, 1);
  assert.equal(textOf(cbBadBadges[0]), "需要处理");
  const cbSub = walk(cbMain, (n) => n.className?.includes("app-row-sub"))[0];
  assert.doesNotMatch(textOf(cbSub), /需要处理/);

  const errFlags = (appKey) => {
    const item = walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.dataset.app === appKey)[0];
    return walk(item, (n) => n.className?.includes("member-item-flag") && n.className?.includes("is-error"));
  };
  app.context.AN.settings.accountHasError = () => true;
  app.context.AN.settings.renderCards();
  assert.equal(errFlags("claude").length, 1, "unlabeled Claude account error shows red ! flag");
  app.context.AN.hosts.data.hosts[0].status = "needs_attention";
  app.context.AN.settings.renderCards();
  assert.equal(errFlags("claude").length, 0, "red ! flag is suppressed when a bad badge is already shown");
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

test("review #8: host poll reload skips re-render during active text typing, open select, or pointerdown", async () => {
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

  // Focus is in a text input -> poll reload skips rebuild.
  app.context.document.activeElement = { tagName: "INPUT", type: "text", getAttribute: () => "text" };
  const updated = structuredClone(app.currentHosts());
  updated.hosts[0].last_action = { ok: true, message: "ok", at: "2026-12-22T06:00:00Z" };
  app.setCurrentHosts(updated);
  await app.context.AN.hosts.reload();
  assert.equal(renders, 0, "poll reload must not rebuild DOM while user is typing in a text input");

  // Pointer held down between pointerdown and pointerup -> poll reload skips rebuild.
  app.context.document.activeElement = null;
  app.context.window.dispatchEvent({ type: "pointerdown" });
  await app.context.AN.hosts.reload();
  assert.equal(renders, 0, "poll reload must not rebuild DOM while pointer is held down");
  app.context.window.dispatchEvent({ type: "pointerup" });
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

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

test("r2 A.1: toggling Pi OFF while editing Codex model before toggle returns keeps both Pi OFF and Codex new model", async () => {
  const host = (id, boss, label) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" }, reload: { state: "ok", copies: [] },
  });
  const toggleGate = deferred();
  const order = [];
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex"), host("pi", "pi", "Pi")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-5": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, pi: { models: [], overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, pi: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-5" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body) => {
      order.push(`start:${url}`);
      if (url === "/app/members/toggle") {
        await toggleGate.promise;
        order.push(`done:${url}`);
        return undefined;
      }
      order.push(`done:${url}`);
      return undefined;
    },
  });

  // Start toggling Pi OFF (paused in flight), then immediately edit Codex's model.
  const piSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  const toggleP = piSw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  app.context.AN.settings.changeSlot("codex", null, { model: "gpt-5" });
  await new Promise(setImmediate);

  // /app/members MUST NOT have fired while /app/members/toggle is still in flight!
  assert.deepEqual(order, ["start:/app/members/toggle"], "saveMembers must wait in serial queue behind toggle");

  toggleGate.resolve();
  await toggleP;
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  assert.deepEqual(order, [
    "start:/app/members/toggle",
    "done:/app/members/toggle",
    "start:/app/members",
    "done:/app/members",
  ]);
  const disk = app.currentMembers().document;
  assert.equal(disk.modes.task.pi, undefined, "disk must have Pi OFF");
  assert.equal(disk.modes.discussion.pi, undefined, "disk must have Pi OFF in discussion");
  assert.equal(disk.modes.task.codex.default, "gpt-5", "disk must keep Codex's new model");
  assert.equal(app.context.AN.settings.currentDoc.modes.task.pi, undefined, "UI doc must match disk (Pi OFF)");
  assert.equal(app.context.AN.settings.currentDoc.modes.task.codex.default, "gpt-5", "UI doc must match disk (Codex gpt-5)");
  assert.equal(app.context.AN.settings.dirty, false, "dirty must be false when synced");
});

test("r2 A.2: connecting Pi while Codex has an invalid draft merges Pi so completing Codex draft keeps Pi", async () => {
  const host = (id, boss, label, status = "connected") => ({
    id, boss, label, mark: boss, status, tested: true, installed: true, has_host_env: status === "connected",
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: status === "connected" }],
    skill: { state: status === "connected" ? "app" : "missing", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex", "connected"), host("pi", "pi", "Pi", "available")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect" && body.id === "pi") {
        const pi = state.currentHosts.hosts.find((x) => x.id === "pi");
        pi.status = "connected";
        pi.last_action = { ok: true, message: "已接入 Pi", at: "2026-12-22T07:00:00Z" };
        state.currentMembers.document.modes.task.pi = { models: [], overrides: {} };
        state.currentMembers.document.modes.discussion.pi = { models: [], overrides: {} };
        return { ok: true, message: "已接入 Pi", host: pi };
      }
      return undefined;
    },
  });

  // Ensure initial agentnave:hosts sync has settled (as in real app after boot).
  app.context.window.dispatchEvent(new app.context.CustomEvent("agentnave:hosts", { detail: app.context.AN.hosts.data }));
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  // Create an invalid draft on Codex (empty allowed_models pool -> dirty=true, save blocked).
  app.context.AN.settings.writePool("codex", []);
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.dirty, true);

  // Connect Pi while Codex draft is invalid.
  await app.context.AN.hosts.connect(app.currentHosts().hosts.find((h) => h.id === "pi"));
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  assert.equal(app.context.AN.hosts.data.hosts.find((h) => h.id === "pi").status, "connected", "hosts.data must reflect connected Pi");
  assert.ok(app.context.AN.settings.currentDoc.modes.task.pi, "Pi must be merged into currentDoc after connect");
  assert.equal(app.context.AN.settings.dirty, true, "Codex's invalid draft must still be preserved");

  // Fix Codex's draft -> auto-save commits BOTH Codex fix AND newly connected Pi!
  app.context.AN.settings.writePool("codex", ["gpt-6"]);
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  assert.ok(app.currentMembers().document.modes.task.pi, "disk must KEEP Pi after Codex draft is completed and saved");
  assert.ok(app.currentMembers().document.modes.discussion.pi, "disk must KEEP Pi in discussion too");
  assert.equal(app.context.AN.settings.dirty, false);
});

test("r2 A.3: toggling an app with unsaved changes is refused without losing draft while unrelated clean app still toggles", async () => {
  const host = (id, boss, label) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" }, reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex"), host("pi", "pi", "Pi"), host("claude", "claude", "Claude Code")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, pi: { models: [], overrides: {} }, claude: { models: [], overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, pi: { models: [], overrides: {} }, claude: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
      },
      disabled_members: {},
    },
  });

  // Make Codex invalid (blocking whole-doc save) AND change Pi to discussion-only (unsaved!).
  app.context.AN.settings.writePool("codex", []);
  app.context.AN.settings.changeSlot("pi", "task", { enabled: false });
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.currentDoc.modes.task.pi, undefined, "Pi draft is discussion-only");

  // Attempting to toggle Pi OFF MUST be refused, preserving Pi's unsaved discussion-only draft.
  app.posts.length = 0;
  const piSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  await piSw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url === "/app/members/toggle").length, 0, "must not toggle Pi while Pi has unsaved draft");
  assert.equal(app.context.AN.settings.currentDoc.modes.task.pi, undefined, "Pi's discussion-only draft must stay intact");
  assert.ok(app.context.AN.settings.currentDoc.modes.discussion.pi, "Pi must remain enabled in discussion");
  assert.match(textOf(app.getEl("notice")), /未保存|先补完/);

  // Also verify same-app invalid draft (model picked without required effort) refuses toggle without losing model.
  app.context.AN.settings.detected.pi.efforts = ["low", "high"];
  app.context.AN.settings.changeSlot("pi", "discussion", { model: "pi-1", effort: "" });
  await new Promise(setImmediate);
  app.posts.length = 0;
  const piSw2 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  await piSw2.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url === "/app/members/toggle").length, 0, "must refuse toggle when same app has invalid draft");
  assert.equal(app.context.AN.settings.currentDoc.modes.discussion.pi?.default, "pi-1", "picked model must stay intact");

  // Meanwhile unrelated clean Claude CAN still toggle OFF cleanly without dropping Codex's or Pi's drafts!
  const claudeSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/membership")[0];
  await claudeSw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().document.modes.task.claude, undefined, "unrelated Claude toggled OFF on disk");
  assert.equal(app.context.AN.settings.currentDoc.modes.task.claude, undefined, "Claude OFF in UI doc");
  assert.equal(app.context.AN.settings.currentDoc.modes.task.pi, undefined, "Pi's draft still intact");
  assert.deepEqual(Array.from(app.context.AN.settings.currentDoc.clis.codex.allowed_models), [], "Codex's draft still intact");
});

test("r2 A-interleaving: controllable request ordering across toggle, model edit, connect, and draft completion keeps disk/UI/dirty consistent", async () => {
  const host = (id, boss, label, status = "connected") => ({
    id, boss, label, mark: boss, status, tested: true, installed: true, has_host_env: status === "connected",
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: status === "connected" }],
    skill: { state: status === "connected" ? "app" : "missing", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const saveGate = deferred();
  let gateSave = false;
  const syncGetGate = deferred();
  let gateNextMembersGet = false;

  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        host("codex", "codex", "Codex", "connected"),
        host("claude", "claude", "Claude Code", "connected"),
        host("pi", "pi", "Pi", "available"),
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-5": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-5" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/settings/members" && gateNextMembersGet) {
        gateNextMembersGet = false;
        await syncGetGate.promise;
      }
      return undefined;
    },
    onPost: async (url, body, state) => {
      if (url === "/app/members" && gateSave) {
        gateSave = false;
        await saveGate.promise;
        return undefined;
      }
      if (url === "/app/hosts/connect" && body.id === "pi") {
        const pi = state.currentHosts.hosts.find((x) => x.id === "pi");
        pi.status = "connected";
        pi.last_action = { ok: true, message: "已接入 Pi", at: "2026-12-22T07:05:00Z" };
        state.currentMembers.document.modes.task.pi = { models: [], overrides: {} };
        state.currentMembers.document.modes.discussion.pi = { models: [], overrides: {} };
        return { ok: true, message: "已接入 Pi", host: pi };
      }
      return undefined;
    },
  });

  // Reverse order: Codex model save starts first (gated), then Claude toggle OFF is triggered mid-flight.
  gateSave = true;
  app.context.AN.settings.changeSlot("codex", null, { model: "gpt-5" });
  await new Promise(setImmediate);
  const toggleClaudeP = app.context.AN.settings.toggleProvider("claude", false);
  await new Promise(setImmediate);
  saveGate.resolve();
  await toggleClaudeP;
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().document.modes.task.codex.default, "gpt-5");
  assert.equal(app.currentMembers().document.modes.task.claude, undefined);
  assert.equal(app.context.AN.settings.dirty, false);

  // Interleave ALL external write sources (onboarding connect, another window, listPickModel)
  // while Codex has an unsaved draft -> 3-way merge keeps EVERY single one intact!
  app.context.AN.settings.writePool("codex", []);
  await new Promise(setImmediate);

  // Source 1: Onboarding connects Pi directly on backend (without settings queue knowing).
  app.currentMembers().document.modes.task.pi = { models: [], overrides: {} };
  app.currentMembers().document.modes.discussion.pi = { models: [], overrides: {} };

  // Source 2: Another window adds a shared model entry for Claude + toggles Claude OFF/ON or adds grok.
  app.currentMembers().document.clis.claude = { models: { "claude-extra": {} } };
  app.currentMembers().document.modes.discussion.grok = { models: [], overrides: {} };

  // Source 3: listPickModel-style save adds a model to Codex on disk via { base, document }.
  const savedSnap = JSON.parse(app.context.AN.settings.savedSnapshot);
  const withPicked = structuredClone(savedSnap);
  withPicked.clis.codex.models["gpt-picked-seat"] = {};
  const listPickResp = await app.context.AN.settings.apiPostMembers(withPicked, savedSnap);
  app.context.AN.settings.applyServerMembers(listPickResp.document, listPickResp.disabled_members);

  // Source 4: Active connect on Pi triggers syncHosts (gated) while user completes Codex draft!
  gateNextMembersGet = true;
  const connectP = app.context.AN.hosts.connect(app.currentHosts().hosts.find((h) => h.id === "pi"));
  await new Promise(setImmediate);
  app.context.AN.settings.writePool("codex", ["gpt-5"]);
  await new Promise(setImmediate);
  syncGetGate.resolve();
  await connectP;
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const finalDisk = app.currentMembers().document;
  assert.ok(finalDisk.modes.task.pi, "disk must preserve onboarding/connect Pi");
  assert.ok(finalDisk.modes.discussion.grok, "disk must preserve another window's grok");
  assert.ok(finalDisk.clis.claude?.models?.["claude-extra"], "disk must preserve another window's claude model");
  assert.ok(finalDisk.clis.codex?.models?.["gpt-picked-seat"], "disk must preserve listPickModel model");
  assert.equal(finalDisk.modes.task.claude, undefined, "disk must keep Claude OFF");
  assert.deepEqual(finalDisk.clis.codex.allowed_models, ["gpt-5"], "disk must have completed Codex pool");
  assert.deepEqual(JSON.parse(JSON.stringify(app.context.AN.settings.currentDoc)), finalDisk, "UI currentDoc must match disk exactly");
  assert.equal(app.context.AN.settings.dirty, false, "dirty must be false after all ops settle");
});

test("r2 B.4: active host action forces host refresh even while model picker is open or settings are dirty, keeping drafts intact", async () => {
  const host = (id, boss, label) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" }, reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex"), host("claude", "claude", "Claude Code")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/remove" && body.id === "claude") {
        const c = state.currentHosts.hosts.find((x) => x.id === "claude");
        c.status = "available";
        c.last_action = { ok: true, message: "已断开 Claude Code", at: "2026-12-22T07:10:00Z" };
        return { ok: true, message: "已断开 Claude Code", host: c };
      }
      return undefined;
    },
  });

  // Open model picker AND leave an invalid draft on Codex, then actively disconnect Claude.
  app.context.AN.settings.pickerOpen = "codex/pool";
  app.context.AN.settings.writePool("codex", []);
  await app.context.AN.hosts.removeEntry(app.currentHosts().hosts.find((h) => h.id === "claude"));
  await new Promise(setImmediate);

  assert.equal(app.context.AN.hosts.data.hosts.find((h) => h.id === "claude").status, "available", "active disconnect MUST update host state immediately");
  assert.equal(app.context.AN.settings.pickerOpen, "codex/pool", "open model picker state must be preserved");
  assert.deepEqual(Array.from(app.context.AN.settings.currentDoc.clis.codex.allowed_models), [], "unsaved Codex draft must be preserved");
});

test("r2 B.5: background poll does not block on focused switch, skips while select is actively open, and applies on next poll after select change", async () => {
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

  // 1) Focus resting on a checkbox switch MUST NOT block background poll.
  app.context.document.activeElement = {
    tagName: "INPUT",
    type: "checkbox",
    getAttribute: (k) => (k === "type" ? "checkbox" : null),
  };
  const next1 = structuredClone(app.currentHosts());
  next1.hosts[0].last_action = { ok: true, message: "poll1", at: "2026-12-22T07:11:00Z" };
  app.setCurrentHosts(next1);
  await app.context.AN.hosts.reload();
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "poll1", "focused checkbox switch must not block poll");

  // 2) Actively opened <select> (via pointerdown) skips poll; once `change` fires, even if focus
  // remains on the <select>, the NEXT poll updates normally without blocking indefinitely!
  const selEl = { tagName: "SELECT" };
  app.context.document.activeElement = selEl;
  for (const fn of app.getEl("pane-apps").listeners.pointerdown || []) fn({ target: selEl });
  const next2 = structuredClone(app.currentHosts());
  next2.hosts[0].last_action = { ok: true, message: "poll2", at: "2026-12-22T07:12:00Z" };
  app.setCurrentHosts(next2);
  await app.context.AN.hosts.reload();
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "poll1", "actively opened select skips current poll");

  // User picks an option -> `change` fires, focus still rests on `selEl` -> next poll applies!
  for (const fn of app.getEl("pane-apps").listeners.change || []) fn({ target: selEl });
  await app.context.AN.hosts.reload();
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "poll2", "next poll applies after select change even while focus stays on select");
});

test("r2 B.6: agentnave:status install failed exits installing banner and re-enables Connect buttons even when /app/hosts is unchanged", async () => {
  const app = await bootAppsPage({
    statusPayload: { version: "1.22.1", service: { state: "installing" } },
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

  // Push failed install via agentnave:status while /app/hosts returns unchanged payload.
  app.context.window.dispatchEvent(new app.context.CustomEvent("agentnave:status", {
    detail: { version: "1.22.1", service: { state: "failed", error: "下载超时" } },
  }));
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const bannerText = textOf(app.getEl("svc-banner"));
  assert.match(bannerText, /下载超时/, "banner must display pushed install error");
  assert.doesNotMatch(bannerText, /安装中…/, "banner must exit installing state");
  const btn = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/quick-connect")[0];
  assert.equal(btn.disabled, false, "Connect button must re-enable after pushed install failure");
});

test("r2 C.7 & C.8: switch restores keyboard focus on success & failure, and stashed-only undetected provider stays out of missing", async () => {
  let failSecond = false;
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
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        grok: { installed: false, models: [], efforts: [] },
      },
      disabled_members: {
        grok: { task: { models: [], default: "grok-3", overrides: {} } },
      },
    },
    onPost: async (url) => {
      if (url === "/app/members/toggle" && failSecond) {
        failSecond = false;
        return { __fail: true, status: 500, error: "模拟失败" };
      }
      return undefined;
    },
  });

  // C.8: Stashed-only undetected Grok stays in main app list with an OFF switch (NOT missing!).
  const grokSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "grok/membership")[0];
  assert.ok(grokSw, "stashed undetected provider must keep its row and switch so user can re-enable it");
  assert.equal(grokSw.checked, false);

  // C.7: Simulate real browser focus loss when switch becomes disabled during toggle (activeElement -> body).
  const cards = app.getEl("cli-cards");
  let focusedKey = null;
  cards.querySelectorAll = (sel) => {
    if (sel !== "[data-focus-key]") return [];
    const found = walk(cards, (n) => n.dataset?.focusKey);
    for (const node of found) {
      node.focus = () => { focusedKey = node.dataset.focusKey; };
    }
    return found;
  };

  const codexSw = walk(cards, (n) => n.dataset?.focusKey === "codex/membership")[0];
  app.context.document.activeElement = codexSw;
  const pOff = codexSw.listeners.change[0]({ target: { checked: false } });
  // Browser blurs disabled control -> activeElement drops to body while request is in flight!
  app.context.document.activeElement = null;
  await pOff;
  await new Promise(setImmediate);
  assert.equal(focusedKey, "codex/membership", "focus must return to switch after toggle succeeds");

  // Also test focus restore when toggle FAILS!
  focusedKey = null;
  failSecond = true;
  const codexSwOff = walk(cards, (n) => n.dataset?.focusKey === "codex/membership")[0];
  app.context.document.activeElement = codexSwOff;
  const pFail = codexSwOff.listeners.change[0]({ target: { checked: true } });
  app.context.document.activeElement = null;
  await pFail;
  await new Promise(setImmediate);
  assert.equal(focusedKey, "codex/membership", "focus must return to switch after toggle fails");
});

test("r3 #1: completing Codex draft before /app/hosts returns after Pi connected preserves Pi via 3-way merge", async () => {
  const host = (id, boss, label, status = "connected") => ({
    id, boss, label, mark: boss, status, tested: true, installed: true, has_host_env: status === "connected",
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: status === "connected" }],
    skill: { state: status === "connected" ? "app" : "missing", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex", "connected"), host("pi", "pi", "Pi", "available")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-5": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-5" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] },
      },
      disabled_members: {},
    },
  });

  // 1) Codex has an invalid draft (empty pool).
  app.context.AN.settings.writePool("codex", []);
  await new Promise(setImmediate);

  // 2) Pi connects on backend (e.g., onboarding or connect before /app/hosts returns to settings!).
  app.currentMembers().document.modes.task.pi = { models: [], overrides: {} };
  app.currentMembers().document.modes.discussion.pi = { models: [], overrides: {} };

  // 3) User fixes Codex draft BEFORE /app/hosts or syncHosts() has ever returned!
  app.context.AN.settings.writePool("codex", ["gpt-6"]);
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  const memberPost = app.posts.filter((p) => p.url === "/app/members").at(-1);
  assert.ok(memberPost?.body?.base && memberPost?.body?.document, "POST /app/members must send { base, document }");
  assert.ok(app.currentMembers().document.modes.task.pi, "disk MUST preserve Pi connected outside frontend queue");
  assert.ok(app.currentMembers().document.modes.discussion.pi, "disk MUST preserve Pi in discussion");
  assert.ok(app.context.AN.settings.currentDoc.modes.task.pi, "UI currentDoc must adopt merged Pi from server response");
  assert.equal(app.context.AN.settings.dirty, false);
});

test("r3 #2: while toggling Codex, Codex controls are locked (preventing lost edits) while other apps remain editable", async () => {
  const host = (id, boss, label) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`, root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" }, reload: { state: "ok", copies: [] },
  });
  const toggleGate = deferred();
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [host("codex", "codex", "Codex"), host("claude", "claude", "Claude Code")],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-5": {} } }, claude: { models: { sonnet: {}, opus: {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], default: "sonnet", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], default: "sonnet", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-5" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }, { id: "opus" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url) => {
      if (url === "/app/members/toggle") {
        await toggleGate.promise;
        return undefined;
      }
      return undefined;
    },
  });

  // Expand Codex so its detail controls are rendered, then start toggling Codex OFF (held in flight).
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
  const codexSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  const toggleP = codexSw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);

  // Codex's own model selector MUST be disabled while Codex is toggling, whereas Claude's switch stays enabled!
  const codexModel = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  const claudeSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/membership")[0];
  assert.equal(codexModel.disabled, true, "toggling app's model selector must be disabled during toggle");
  assert.equal(claudeSw.disabled, false, "other app's controls must stay editable while Codex is toggling");

  // Even programmatic changeSlot on Codex during toggle must be ignored rather than silently lost.
  app.context.AN.settings.changeSlot("codex", null, { model: "gpt-5" });
  toggleGate.resolve();
  await toggleP;
  await new Promise(setImmediate);
  assert.equal(app.currentMembers().disabled_members.codex?.task?.default, "gpt-6", "original stashed model preserved without silently accepting/dropping mid-toggle edit");
  assert.equal(app.context.AN.settings.dirty, false);
});

test("r3 #3: focusout never rebuilds DOM or detaches clicked button (pendingReload/flushPendingReload removed)", async () => {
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

  assert.equal(app.context.AN.hosts.flushPendingReload, undefined, "flushPendingReload must be removed");

  // Simulate background poll while user is typing in a text input, then focusout when clicking a button.
  app.context.document.activeElement = { tagName: "INPUT", type: "text", getAttribute: () => "text" };
  const updated = structuredClone(app.currentHosts());
  updated.hosts[0].last_action = { ok: true, message: "bg", at: "2026-12-22T07:30:00Z" };
  app.setCurrentHosts(updated);
  await app.context.AN.hosts.reload();

  const advBtnBefore = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/adv")[0];
  app.context.document.activeElement = null;
  for (const fn of app.getEl("pane-apps").listeners.focusout || []) fn();
  await new Promise(setImmediate);
  const advBtnAfter = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/adv")[0];
  assert.equal(advBtnAfter, advBtnBefore, "focusout MUST NOT rebuild DOM or replace clicked button");
});

test("r3 #4: out-of-order older reload() response never overwrites newer reload(true) data", async () => {
  const slowGate = deferred();
  let gateFirstHostsGet = false;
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
    onGet: async (url, state) => {
      if (url === "/app/hosts" && gateFirstHostsGet) {
        gateFirstHostsGet = false;
        const staleSnapshot = structuredClone(state.currentHosts);
        staleSnapshot.hosts[0].last_action = { ok: true, message: "stale", at: "2026-12-22T07:00:00Z" };
        await slowGate.promise;
        return staleSnapshot;
      }
      return undefined;
    },
  });

  // Start slow reload (seq 1)
  gateFirstHostsGet = true;
  const slowP = app.context.AN.hosts.reload();
  await new Promise(setImmediate);

  // Newer reload(true) (seq 2) finishes with fresh data!
  const fresh = structuredClone(app.currentHosts());
  fresh.hosts[0].last_action = { ok: true, message: "fresh", at: "2026-12-22T07:40:00Z" };
  app.setCurrentHosts(fresh);
  await app.context.AN.hosts.reload(true);
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "fresh");

  // Now older slow reload (seq 1) resolves late -> MUST be ignored!
  slowGate.resolve();
  await slowP;
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "fresh", "late stale reload must not overwrite newer reload(true)");

  // Even if a background reload(false) overtakes an in-flight reload(true) while a text input is focused,
  // the pending force must still apply once the newest reload resolves.
  app.context.document.activeElement = { tagName: "INPUT", type: "text" };
  const afterForce = structuredClone(app.currentHosts());
  afterForce.hosts[0].last_action = { ok: true, message: "after-force-poll", at: "2026-12-22T07:50:00Z" };
  app.setCurrentHosts(afterForce);
  const pForce = app.context.AN.hosts.reload(true);
  const pPoll = app.context.AN.hosts.reload(false);
  await Promise.all([pForce, pPoll]);
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "after-force-poll", "overtaking background poll must preserve pending force");
});

test("r4 #1: connecting an app locks its switch until synced, and toggling an app locks its connect buttons & skips batch connect", async () => {
  const connectGate = deferred();
  const toggleGate = deferred();
  const connectedIds = [];
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        {
          id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: true,
          config_path: "/home/.codex/config.toml", root: { path: "/home/.codex", source: "default" },
          layers: [{ path: "/home/.codex/config.toml", scope: "user", has_entry: false }],
          skill: { state: "app", path: "/home/.codex/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
        },
        {
          id: "pi", boss: "pi", label: "Pi", mark: "pi", status: "available", tested: true, installed: true, has_host_env: true,
          config_path: "/home/.pi/config.json", root: { path: "/home/.pi", source: "default" },
          layers: [{ path: "/home/.pi/config.json", scope: "user", has_entry: false }],
          skill: { state: "app", path: "/home/.pi/skills", version: "1.22.1" }, reload: { state: "ok", copies: [] },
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
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect") {
        connectedIds.push(body.id);
        if (body.id === "codex") await connectGate.promise;
        const h = state.currentHosts.hosts.find((x) => x.id === body.id);
        if (h) {
          h.status = "connected";
          h.last_action = { ok: true, message: "ok", at: "2026-12-22T08:00:00Z" };
        }
        return { ok: true, message: "connected" };
      }
      if (url === "/app/members/toggle") {
        await toggleGate.promise;
        delete state.currentMembers.document.modes.task[body.provider];
        delete state.currentMembers.document.modes.discussion[body.provider];
        state.currentMembers.disabled_members[body.provider] = { task: { models: [], overrides: {} } };
        return { saved: true, document: structuredClone(state.currentMembers.document), disabled_members: structuredClone(state.currentMembers.disabled_members) };
      }
      return undefined;
    },
  });

  // Part A: While codex connect is in flight, codex switch is disabled & blocked, while pi switch stays usable.
  const codexHost = app.currentHosts().hosts[0];
  const connectP = app.context.AN.hosts.connect(codexHost);
  await new Promise(setImmediate);
  const codexSwitchDuringConnect = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  const piSwitchDuringConnect = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(codexSwitchDuringConnect.disabled, true, "codex switch must lock while connecting codex");
  assert.equal(Boolean(piSwitchDuringConnect.disabled), false, "unrelated pi switch must stay enabled");

  // Part B: While pi toggle is in flight, pi's quick-connect and detail connect buttons are disabled, and connectAll skips pi.
  const togglePiP = app.context.AN.settings.toggleProvider("pi", false);
  const piQuickBtn = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/quick-connect")[0];
  assert.equal(piQuickBtn.disabled, true, "pi quick-connect must lock while pi toggle is in flight");
  const piDetailBtn = app.context.AN.hosts.renderHostConnectButton(app.currentHosts().hosts[1]).find((n) => n.tagName === "BUTTON");
  assert.equal(piDetailBtn.disabled, true, "pi detail connect button must lock while pi toggle is in flight");

  await app.context.AN.hosts.connectAll(["pi"]);
  assert.equal(connectedIds.includes("pi"), false, "batch connect must skip provider whose toggle is in flight");

  toggleGate.resolve();
  await togglePiP;
  connectGate.resolve();
  await connectP;
});

test("r4 #1b: switch unlocks cleanly even when post-connect members read fails or hangs past timeout", async () => {
  let mode = "ok";
  const neverRead = new Promise(() => {});
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        {
          id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: true,
          config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] },
        },
        {
          id: "pi", boss: "pi", label: "Pi", mark: "pi", status: "available", tested: true, installed: true, has_host_env: true,
          config_path: "/p", root: { path: "/p", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] },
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
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/settings/members" && mode === "fail") return { __fail: true, status: 500, error: "read down" };
      if (url === "/settings/members" && mode === "hang") return neverRead;
      return undefined;
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect") {
        const h = state.currentHosts.hosts.find((x) => x.id === body.id);
        if (h) {
          h.status = "connected";
          h.last_action = { ok: true, message: "ok", at: `2026-12-22T08:0${body.id === "pi" ? 2 : 1}:00Z` };
        }
        return { ok: true, message: "connected" };
      }
      return undefined;
    },
  });

  // Case 1: post-connect members read returns 500 -> connect resolves and unlocks switch.
  mode = "fail";
  await app.context.AN.hosts.connect(app.currentHosts().hosts[0]);
  assert.equal(app.context.AN.hosts.isAppConnecting("codex"), false, "connecting lock must clear on read failure");
  const codexSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(Boolean(codexSw.disabled), false, "codex switch must unlock after read failure");

  // Case 2: post-connect members read hangs indefinitely -> bounded timeout releases connect and unlocks switch.
  app.context.AN.settings.readTimeoutMs = 20;
  mode = "hang";
  await app.context.AN.hosts.connect(app.currentHosts().hosts[1]);
  assert.equal(app.context.AN.hosts.isAppConnecting("pi"), false, "connecting lock must clear on hung read timeout");
  const piSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(Boolean(piSw.disabled), false, "pi switch must unlock after bounded timeout");
});

test("r5 #1a: connectAll locks every queued app (switch & scene controls) upfront and unlocks all on mid-batch failure", async () => {
  const firstGate = deferred();
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
        { id: "pi", boss: "pi", label: "Pi", mark: "pi", status: "available", tested: true, installed: true, has_host_env: true, config_path: "/p", root: { path: "/p", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { pi: { models: { "pi-1": {}, "pi-2": {} } } },
        modes: {
          task: { codex: { models: [], overrides: {} }, pi: { models: [], default: "pi-1", overrides: {} } },
          discussion: { codex: { models: [], overrides: {} }, pi: { models: [], default: "pi-1", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        pi: { installed: true, models: [{ id: "pi-1" }, { id: "pi-2" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body) => {
      if (url === "/app/hosts/connect" && body.id === "codex") {
        await firstGate.promise;
        return { __fail: true, status: 500, error: "connect boom" };
      }
      if (url === "/app/hosts/connect" && body.id === "pi") {
        return { __fail: true, status: 500, error: "pi boom" };
      }
      return undefined;
    },
  });

  // Expand Pi so its scene controls render.
  const piPick = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:pi")[0];
  piPick.listeners.click[0]();

  app.posts.length = 0;
  const batchP = app.context.AN.hosts.connectAll(["codex", "pi"]);
  await new Promise(setImmediate);

  // While codex (first) is still pending, queued Pi must ALREADY have its switch AND model select disabled!
  const piSw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  const piModelSel = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/both/model")[0];
  assert.equal(piSw.disabled, true, "queued second app switch must be disabled during connectAll");
  assert.equal(piModelSel.disabled, true, "queued second app model select must be disabled during connectAll");

  // Directly invoking their event handlers must NOT fire any save or toggle POST.
  await piSw.listeners.change[0]({ target: { checked: false } });
  piModelSel.listeners.change[0]({ target: { value: "pi-2" } });
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url === "/app/members/toggle" || p.url === "/app/members").length, 0, "handlers on locked queued app must send no member requests");

  // Failing mid-batch must unlock both apps cleanly.
  firstGate.resolve();
  await batchP;
  assert.equal(app.context.AN.settings.isProviderLocked?.("codex"), false);
  assert.equal(app.context.AN.settings.isProviderLocked?.("pi"), false);
  const piSwAfter = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(Boolean(piSwAfter.disabled), false, "queued app switch must unlock after batch failure");
});

test("r5 #1b: single connect in flight blocks scene Off select and split toggle handlers without firing POST", async () => {
  const connectGate = deferred();
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-7": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-7", overrides: {} } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }], efforts: [] } },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect") {
        await connectGate.promise;
        state.currentHosts.hosts[0].status = "connected";
        state.currentHosts.hosts[0].last_action = { ok: true, message: "ok", at: "2026-12-22T09:10:00Z" };
        return { ok: true, message: "ok" };
      }
      return undefined;
    },
  });

  // Expand Codex and open Advanced so split toggle button renders.
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
  const advBtn = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/adv")[0];
  advBtn.listeners.click[0]();

  app.posts.length = 0;
  const connectP = app.context.AN.hosts.connect(app.currentHosts().hosts[0]);
  await new Promise(setImmediate);

  const taskSel = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/task/model")[0];
  const joinBtn = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/split/false")[0];
  assert.equal(taskSel.disabled, true, "scene select must be disabled during connect");
  assert.equal(joinBtn.disabled, true, "split toggle button must be disabled during connect");

  // Directly invoking handlers must NOT mutate doc or send /app/members POST.
  taskSel.listeners.change[0]({ target: { value: app.context.AN.settings.OFF } });
  joinBtn.listeners.click[0]();
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url === "/app/members").length, 0, "locked scene handlers must not POST /app/members");
  assert.ok(app.context.AN.settings.currentDoc.modes.task.codex, "task scene must stay intact");
  assert.equal(app.context.AN.settings.isSplit("codex"), true, "split state must stay intact");

  connectGate.resolve();
  await connectP;
});

test("r5 #2: hung post-connect members read times out inside apiGetMembers, frees queue, and real switch click posts toggle", async () => {
  let hangMembers = false;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "available", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { codex: { models: [], overrides: {} } },
          discussion: { codex: { models: [], overrides: {} } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/settings/members" && hangMembers) return new Promise(() => {});
      return undefined;
    },
    onPost: async (url, body, state) => {
      if (url === "/app/hosts/connect") {
        state.currentHosts.hosts[0].status = "connected";
        state.currentHosts.hosts[0].last_action = { ok: true, message: "ok", at: "2026-12-22T09:20:00Z" };
        return { ok: true, message: "connected" };
      }
      return undefined;
    },
  });

  app.context.AN.settings.readTimeoutMs = 20;
  hangMembers = true;
  await app.context.AN.hosts.connect(app.currentHosts().hosts[0]);

  // Now real switch event must actually send /app/members/toggle (queue is NOT wedged by hung syncHosts!).
  app.posts.length = 0;
  const sw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(Boolean(sw.disabled), false, "switch must unlock after timed-out read");
  await sw.listeners.change[0]({ target: { checked: false } });
  await new Promise(setImmediate);
  assert.equal(app.posts.filter((p) => p.url === "/app/members/toggle").length, 1, "toggle POST must fire immediately after read timeout");
});

test("r5 #3: 500 and network failures revert clean draft to savedSnapshot, while 400 validation error keeps draft", async () => {
  let postBehavior = "500";
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-7": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }], efforts: [] } },
      disabled_members: {},
    },
    onPost: async (url) => {
      if (url === "/app/members") {
        if (postBehavior === "500") return { __fail: true, status: 500, error: "磁盘写入失败" };
        if (postBehavior === "net") throw new Error("network disconnected");
        if (postBehavior === "400") return { __fail: true, status: 400, error: "默认模型不在允许范围内" };
      }
      return undefined;
    },
  });

  // Expand Codex to edit its default model selector.
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
  // 1) 500 -> reverts to savedSnapshot ("gpt-6"), dirty=false
  postBehavior = "500";
  const sel1 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel1.listeners.change[0]({ target: { value: "gpt-7" } });
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.currentDoc.modes.task.codex.default, "gpt-6", "500 must revert to savedSnapshot");
  assert.equal(app.context.AN.settings.dirty, false, "500 revert must clear dirty");

  // 2) Network failure -> reverts to savedSnapshot ("gpt-6"), dirty=false
  postBehavior = "net";
  const sel2 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel2.listeners.change[0]({ target: { value: "gpt-7" } });
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.currentDoc.modes.task.codex.default, "gpt-6", "network error must revert to savedSnapshot");
  assert.equal(app.context.AN.settings.dirty, false, "network revert must clear dirty");

  // 3) 400 validation failure -> keeps user's draft ("gpt-7"), dirty=true
  postBehavior = "400";
  const sel3 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel3.listeners.change[0]({ target: { value: "gpt-7" } });
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.currentDoc.modes.task.codex.default, "gpt-7", "400 validation error must preserve user draft");
  assert.equal(app.context.AN.settings.dirty, true, "400 validation error must keep dirty=true");
});

test("r5 #4: HTTP 200 read with error + empty document preserves baseline and draft, and recovers once file is healthy", async () => {
  let brokenRead = false;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-7": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }], efforts: [] } },
      disabled_members: { claude: { task: { models: [], overrides: {} } } },
    },
    onGet: async (url) => {
      if (url === "/settings/members" && brokenRead) {
        return { error: "members.json 解析失败", document: { version: 1, clis: {}, modes: {} }, detected: {}, disabled_members: {} };
      }
      return undefined;
    },
  });

  // Create an invalid draft on codex (so it stays unsaved in currentDoc).
  const S = app.context.AN.settings;
  const savedBefore = S.savedSnapshot;
  S.writePool("codex", []);
  assert.equal(S.dirty, true);

  // Trigger host publish -> syncHosts reads HTTP 200 with error + empty document.
  brokenRead = true;
  const h = structuredClone(app.currentHosts());
  h.hosts[0].last_action = { ok: true, message: "reconnected", at: "2026-12-22T09:30:00Z" };
  app.context.window.dispatchEvent({ type: "agentnave:hosts", detail: h });
  await new Promise(setImmediate);

  assert.equal(S.savedSnapshot, savedBefore, "error payload must NOT clobber savedSnapshot with empty doc");
  assert.deepEqual(Array.from(S.currentDoc.clis.codex.allowed_models), [], "error payload must NOT wipe local draft");
  assert.ok(S.disabledMembers.claude, "error payload must NOT wipe disabledMembers");
  assert.match(S.documentError || "", /解析失败/);

  // Once file recovers, syncHosts succeeds, clears documentError, and fixing draft saves cleanly.
  brokenRead = false;
  await S.syncHosts();
  assert.equal(S.documentError, null, "documentError must clear after healthy sync");
  S.writePool("codex", ["gpt-6", "gpt-7"]);
  await new Promise(setImmediate);
  assert.equal(S.dirty, false, "draft must save cleanly after recovery");
});

test("r5 #5: back-to-back saves preserve dropped_providers notice from the first save", async () => {
  const firstSave = deferred();
  let saveCalls = 0;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
        { id: "claude", boss: "claude", label: "Claude", mark: "claude", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/cl", root: { path: "/cl", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-7": {}, "gpt-8": {} } }, claude: { models: { sonnet: {}, opus: {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], default: "sonnet", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} }, claude: { models: [], default: "sonnet", overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }, { id: "gpt-8" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }, { id: "opus" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/members") {
        saveCalls += 1;
        const merged = structuredClone(body.document);
        delete merged.modes.task.claude;
        delete merged.modes.discussion.claude;
        state.currentMembers.document = merged;
        if (saveCalls === 1) {
          await firstSave.promise;
          return { saved: true, document: structuredClone(merged), disabled_members: {}, dropped_providers: ["claude"] };
        }
        return { saved: true, document: structuredClone(merged), disabled_members: {}, dropped_providers: [] };
      }
      return undefined;
    },
  });

  // Expand Codex and make two back-to-back model edits (first POST held on firstSave).
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
  // First edit triggers first POST (held on firstSave)
  const sel1 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel1.listeners.change[0]({ target: { value: "gpt-7" } });
  // Second edit queues follow-up save in same saveMembers loop
  const sel2 = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel2.listeners.change[0]({ target: { value: "gpt-8" } });

  firstSave.resolve();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(saveCalls, 2, "both queued saves should run");
  assert.match(app.getEl("notice").textContent, /Claude.*已在其他位置关闭/, "final notice must keep dropped_providers from first save");
});

test("r5 #6: unconnected app never flashes a switch when /app/hosts arrives later than /settings/members", async () => {
  const hostsGate = deferred();
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "pi", boss: "pi", label: "Pi", mark: "pi", status: "available", tested: true, installed: true, has_host_env: true, config_path: "/p", root: { path: "/p", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: {}, discussion: {} } },
      detected: { pi: { installed: true, models: [{ id: "pi-1" }], efforts: [] } },
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/app/hosts") {
        await hostsGate.promise;
        return undefined;
      }
      return undefined;
    },
  });

  // /settings/members has already loaded while /app/hosts is still pending!
  const piSwBeforeHosts = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(piSwBeforeHosts, undefined, "unconnected app must NOT flash a switch before /app/hosts resolves");

  // Not read yet is not "not connected": every connected app would look disconnected at start-up.
  assert.match(textOf(app.getEl("cli-cards")), /正在读取接入状态/);
  assert.doesNotMatch(textOf(app.getEl("cli-cards")), /未接入/);

  hostsGate.resolve();
  await new Promise((r) => setTimeout(r, 10));
  assert.match(textOf(app.getEl("cli-cards")), /未接入/);
  assert.doesNotMatch(textOf(app.getEl("cli-cards")), /正在读取接入状态/);
  const piSwAfterHosts = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "pi/membership")[0];
  assert.equal(piSwAfterHosts, undefined, "unconnected app still has no switch after /app/hosts resolves");
});

test("r6 #1: initial loadMembers waits past short sync timeout without showing load error and stays editable", async () => {
  const slowInitial = deferred();
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: { codex: { models: { "gpt-6": {}, "gpt-7": {} } } },
        modes: {
          task: { codex: { models: [], default: "gpt-6", overrides: {} } },
          discussion: { codex: { models: [], default: "gpt-6", overrides: {} } },
        },
      },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }], efforts: [] } },
      disabled_members: {},
    },
    beforeLoad: (ctx) => {
      ctx.AN.settings.readTimeoutMs = 15;
    },
    onGet: async (url, state) => {
      if (url === "/settings/members") {
        setTimeout(() => slowInitial.resolve(), 45);
        await slowInitial.promise;
        return state.currentMembers;
      }
      return undefined;
    },
  });

  assert.equal(app.context.AN.settings.documentError, null, "initial loadMembers must not abort on short sync timeout");
  assert.equal(app.context.AN.settings.documentLoadFailed, false, "initial loadMembers must not enter load-failed read-only mode");
  const sw = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/membership")[0];
  assert.equal(Boolean(sw.disabled), false, "app switch must be editable after slow initial load");
  walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0].listeners.click[0]();
  const sel = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "codex/both/model")[0];
  sel.listeners.change[0]({ target: { value: "gpt-7" } });
  await new Promise(setImmediate);
  assert.equal(app.context.AN.settings.currentDoc.modes.task.codex.default, "gpt-7", "model edit must work after slow initial load");
});

test("r6 #2: /app/hosts timeout keeps existing data without error banner and recovers on next poll", async () => {
  let hangHosts = false;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] }, last_action: { ok: true, message: "v1", at: "2026-12-22T09:00:00Z" } },
      ],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: { codex: { models: [], overrides: {} } }, discussion: { codex: { models: [], overrides: {} } } } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/app/hosts" && hangHosts) return new Promise(() => {});
      return undefined;
    },
  });

  app.context.AN.hosts.readTimeoutMs = 20;
  hangHosts = true;
  await app.context.AN.hosts.reload(false);

  // Timed-out reload keeps existing data and does NOT show an error notice.
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action.message, "v1", "timeout must preserve previous hosts data");
  assert.equal(String(app.getEl("notice").className || "").includes("error"), false, "timeout must not flash error notice");

  // Next poll recovers cleanly with fresh data.
  hangHosts = false;
  const updated = structuredClone(app.currentHosts());
  updated.hosts[0].last_action = { ok: true, message: "v2", at: "2026-12-22T09:10:00Z" };
  app.setCurrentHosts(updated);
  await app.context.AN.hosts.reload(false);
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action.message, "v2", "next reload after timeout must update data");
});

test("r4 #2: dropped_providers keeps closed scene closed, notifies user, and lets other edits & re-enabling proceed", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
        { id: "claude", boss: "claude", label: "Claude", mark: "claude", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/cl", root: { path: "/cl", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {
          codex: { models: { "gpt-6": {}, "gpt-7": {} } },
          claude: { models: { sonnet: {}, opus: {} } },
        },
        modes: {
          task: {
            codex: { models: [], default: "gpt-6", overrides: {} },
            claude: { models: [], default: "sonnet", overrides: {} },
          },
          discussion: {
            codex: { models: [], default: "gpt-6", overrides: {} },
            claude: { models: [], default: "sonnet", overrides: {} },
          },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }, { id: "gpt-7" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }, { id: "opus" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/members") {
        const merged = structuredClone(body.document);
        delete merged.modes.task.claude;
        delete merged.modes.discussion.claude;
        state.currentMembers.document = merged;
        state.currentMembers.disabled_members.claude = {
          task: { models: [], default: "sonnet", overrides: {} },
          discussion: { models: [], default: "sonnet", overrides: {} },
        };
        return {
          saved: true,
          document: structuredClone(merged),
          disabled_members: structuredClone(state.currentMembers.disabled_members),
          dropped_providers: ["claude"],
        };
      }
      return undefined;
    },
  });

  const S = app.context.AN.settings;
  S.currentDoc.modes.task.claude.default = "opus";
  S.currentDoc.modes.task.codex.default = "gpt-7";
  S.incDocVersion();
  await S.saveMembers();

  assert.equal(S.currentDoc.modes.task.codex.default, "gpt-7", "unrelated codex change must be saved");
  assert.equal(S.currentDoc.modes.task.claude, undefined, "claude closed elsewhere must remain closed");
  assert.equal(S.dirty, false, "page should not stay stuck dirty after partial drop");
  assert.match(app.getEl("notice").textContent, /已在其他位置关闭/, "notice must report dropped provider");

  // Local draft rebase must also refuse re-inserting a scene deleted on server.
  const base = { version: 1, clis: {}, modes: { task: { claude: { models: [], default: "sonnet", overrides: {} } }, discussion: {} } };
  const local = { version: 1, clis: {}, modes: { task: { claude: { models: [], default: "opus", overrides: {} } }, discussion: {} } };
  const server = { version: 1, clis: {}, modes: { task: {}, discussion: {} } };
  const rebased = S.rebaseMembers(base, local, server);
  assert.equal(rebased.modes.task.claude, undefined, "rebaseMembers must not re-insert a scene deleted on server");
});

test("r4 #3: renderCards/renderAll defer while primary pointer is pressed (and through pointerup microtasks) without blocking selects", async () => {
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{ id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } }],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: { codex: { models: [], overrides: {} } }, discussion: { codex: { models: [], overrides: {} } } } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
  });

  const btnBefore = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0];
  assert.ok(btnBefore);

  app.context.window.dispatchEvent({ type: "pointerdown", button: 0, target: btnBefore });
  app.context.AN.settings.renderCards();
  const btnDuringPress = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0];
  assert.equal(btnDuringPress, btnBefore, "renderCards must defer while primary pointer is down");

  app.context.window.dispatchEvent({ type: "pointerup", button: 0, target: btnBefore });
  await Promise.resolve();
  const btnInMicrotask = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0];
  assert.equal(btnInMicrotask, btnBefore, "microtask right after pointerup must still wait for click dispatch");

  await new Promise((r) => setTimeout(r, 10));
  const btnAfterClick = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0];
  assert.notEqual(btnAfterClick, btnBefore, "deferred render must flush after click finishes");

  const selectTarget = { tagName: "SELECT", closest: (s) => (s.includes("select") ? {} : null) };
  app.context.window.dispatchEvent({ type: "pointerdown", button: 0, target: selectTarget });
  app.context.AN.settings.renderCards();
  const btnAfterSelectDown = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:codex")[0];
  assert.notEqual(btnAfterSelectDown, btnAfterClick, "pointerdown on <select> must not block renders");
});

test("r4 #4: failed refreshAll and host-cli change do not drop an in-flight reload(true)", async () => {
  const reloadGate = deferred();
  let gateHostsGet = false;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [{ id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } }],
    },
    membersPayload: {
      document: { version: 1, clis: {}, modes: { task: { codex: { models: [], overrides: {} } }, discussion: { codex: { models: [], overrides: {} } } } },
      detected: { codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] } },
      disabled_members: {},
    },
    onGet: async (url, state) => {
      if (url === "/app/hosts" && gateHostsGet) {
        gateHostsGet = false;
        await reloadGate.promise;
        const updated = structuredClone(state.currentHosts);
        updated.hosts[0].last_action = { ok: true, message: "from-in-flight-force", at: "2026-12-22T09:00:00Z" };
        return updated;
      }
      return undefined;
    },
    onPost: async (url) => {
      if (url === "/app/hosts/refresh") throw new Error("network down");
      return undefined;
    },
  });

  gateHostsGet = true;
  const forceP = app.context.AN.hosts.reload(true);
  await new Promise(setImmediate);

  await app.context.AN.hosts.refreshAll();
  reloadGate.resolve();
  await forceP;
  assert.equal(app.context.AN.hosts.data.hosts[0].last_action?.message, "from-in-flight-force", "failed refreshAll must not drop in-flight reload(true)");
});

test("r4 #5: toggling two apps back-to-back locks and keeps target checked state for the queued second app immediately", async () => {
  const firstGate = deferred();
  const secondGate = deferred();
  let calls = 0;
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        { id: "codex", boss: "codex", label: "Codex", mark: "codex", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/c", root: { path: "/c", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
        { id: "claude", boss: "claude", label: "Claude", mark: "claude", status: "connected", tested: true, installed: true, has_host_env: true, config_path: "/cl", root: { path: "/cl", source: "default" }, layers: [], skill: { state: "app", path: "/s", version: "1.22.1" }, reload: { state: "ok", copies: [] } },
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { codex: { models: [], overrides: {} }, claude: { models: [], overrides: {} } },
          discussion: { codex: { models: [], overrides: {} }, claude: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: [] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: [] },
      },
      disabled_members: {},
    },
    onPost: async (url, body, state) => {
      if (url === "/app/members/toggle") {
        calls += 1;
        await (calls === 1 ? firstGate.promise : secondGate.promise);
        delete state.currentMembers.document.modes.task[body.provider];
        delete state.currentMembers.document.modes.discussion[body.provider];
        state.currentMembers.disabled_members[body.provider] = { task: { models: [], overrides: {} } };
        return { saved: true, document: structuredClone(state.currentMembers.document), disabled_members: structuredClone(state.currentMembers.disabled_members) };
      }
      return undefined;
    },
  });

  const p1 = app.context.AN.settings.toggleProvider("codex", false);
  const p2 = app.context.AN.settings.toggleProvider("claude", false);

  assert.equal(app.context.AN.settings.isProviderToggling("claude"), true, "queued second app must be marked toggling synchronously");
  const claudeSwitch = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/membership")[0];
  assert.equal(claudeSwitch.disabled, true, "queued second app switch must be disabled immediately");
  assert.equal(claudeSwitch.checked, false, "queued second app switch must keep user-selected target state");

  firstGate.resolve();
  await p1;
  const claudeSwitchMid = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "claude/membership")[0];
  assert.equal(claudeSwitchMid.disabled, true);
  assert.equal(claudeSwitchMid.checked, false);

  secondGate.resolve();
  await p2;
});

test("apps page starts with all apps collapsed, opens only targeted app, and preserves open/collapsed state across rerenders", async () => {
  let cliUpdateVersion = 0;
  const host = (id, boss, label) => ({
    id, boss, label, mark: boss, status: "connected", tested: true, installed: true, has_host_env: true,
    config_path: `/home/.${id}/config.json`,
    root: { path: `/home/.${id}`, source: "default" },
    layers: [{ path: `/home/.${id}/config.json`, scope: "user", has_entry: true }],
    skill: { state: "app", path: `/home/.${id}/skills`, version: "1.22.1" },
    reload: { state: "ok", copies: [] },
  });
  const app = await bootAppsPage({
    hostsPayload: {
      service: { installed: true, launcher: "/bin/agentnave-mcp" },
      backups: { dir: "/home/backups", config: 0, skill: 0 },
      absent: [],
      hosts: [
        host("codex", "codex", "Codex"),
        host("claude", "claude", "Claude Code"),
        host("codebuddy", "codebuddy", "CodeBuddy Code"),
      ],
    },
    membersPayload: {
      document: {
        version: 1,
        clis: {},
        modes: {
          task: { codex: { models: [], overrides: {} }, claude: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
          discussion: { codex: { models: [], overrides: {} }, claude: { models: [], overrides: {} }, codebuddy: { models: [], overrides: {} } },
        },
      },
      detected: {
        codex: { installed: true, models: [{ id: "gpt-6" }], efforts: ["medium", "high"] },
        claude: { installed: true, models: [{ id: "sonnet" }], efforts: ["medium", "high"] },
        codebuddy: { installed: true, models: [{ id: "cb-1" }], efforts: [] },
      },
      disabled_members: {},
    },
    onGet: async (url) => {
      if (url === "/app/cli-updates") {
        cliUpdateVersion += 1;
        return {
          clis: cliUpdateVersion > 1
            ? { codebuddy: { version: "2.190.0", latest: "2.191.6", update: true, command: "brew upgrade codebuddy-code" } }
            : {},
        };
      }
      return undefined;
    },
  });

  const openApps = () => walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-item") && n.className?.includes("is-open")).map((n) => n.dataset.app);
  const details = () => walk(app.getEl("cli-cards"), (n) => n.className?.includes("app-detail"));

  // Initial load: all apps collapsed even though all three are connected and enabled.
  assert.deepEqual(openApps(), [], "no app should be expanded by default on initial load");
  assert.equal(details().length, 0);

  // Refresh, update check completion, and saving settings keep all apps collapsed.
  await app.context.AN.settings.refreshAllApps();
  assert.deepEqual(openApps(), [], "refresh must keep all apps collapsed");
  await app.context.AN.settings.loadCliUpdates();
  assert.deepEqual(openApps(), [], "update check completion must keep all apps collapsed");
  await app.context.AN.settings.toggleProvider("codebuddy", false);
  assert.deepEqual(openApps(), [], "saving toggle must keep all apps collapsed");

  // Explicit open helpers expand only the target app.
  app.context.AN.settings.openApp("claude");
  assert.deepEqual(openApps(), ["claude"]);
  app.context.AN.settings.openAppByHost({ id: "workbuddy", boss: "workbuddy" });
  assert.deepEqual(openApps(), ["codebuddy"]);
  app.context.AN.settings.cleanProviders = ["codex", "claude"];
  app.context.AN.settings.openClientEnvironment("codex");
  assert.deepEqual(openApps(), ["codex"]);

  // User-clicked open state persists across refresh, update check, and save.
  const claudePick = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:claude")[0];
  claudePick.listeners.click[0]();
  assert.deepEqual(openApps(), ["claude"]);
  await app.context.AN.settings.refreshAllApps();
  assert.deepEqual(openApps(), ["claude"], "refresh must preserve user-expanded app");
  await app.context.AN.settings.loadCliUpdates();
  assert.deepEqual(openApps(), ["claude"], "update check must preserve user-expanded app");
  app.context.AN.settings.changeSlot("claude", null, { model: "sonnet", effort: "high" });
  await app.context.AN.settings.saveMembers();
  assert.deepEqual(openApps(), ["claude"], "saveMembers must preserve user-expanded app");

  // Clicking the expanded app collapses it again, and subsequent rerenders keep it collapsed.
  const claudePickOpen = walk(app.getEl("cli-cards"), (n) => n.dataset?.focusKey === "select/cli:claude")[0];
  claudePickOpen.listeners.click[0]();
  assert.deepEqual(openApps(), []);
  await app.context.AN.settings.refreshAllApps();
  assert.deepEqual(openApps(), []);
});

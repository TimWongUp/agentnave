const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { mirrorSettings } = require("./helpers/settings.cjs");

const ROLES = [
  { group: "explorer", name_zh: "通用探索", name_en: "General exploration", scope_zh: "读代码", access: "read", fallback_group: null, legacy_enabled: true },
  { group: "worker", name_zh: "通用执行", name_en: "General execution", scope_zh: "改代码", access: "write", fallback_group: null, legacy_enabled: true },
];
const PRESETS = JSON.parse(readFileSync(`${__dirname}/../../../../src/agentnave/seat_presets.json`, "utf8"));

const SAMPLE_T3 = {
  detected: true,
  instances: [
    {
      instance: "claudeAgent",
      driver: "claudeAgent",
      name: "Claude Code",
      available: true,
      stale: false,
      models: [
        {
          slug: "claude-opus-4-6",
          name: "Claude Opus 4.6",
          legacy: false,
          hidden: false,
          default: true,
          reasoning: { id: "effort", label: "Reasoning", options: [{ value: "low", label: "Low" }, { value: "high", label: "High" }, { value: "max", label: "Max" }] },
        },
        { slug: "claude-old", name: "Claude Old", legacy: true, hidden: false, default: false, reasoning: null },
      ],
    },
    {
      instance: "claudeAgent_work",
      driver: "claudeAgent",
      name: "Claude (Work)",
      available: true,
      stale: false,
      models: [
        {
          slug: "claude-opus-4-6",
          name: "Claude Opus 4.6",
          legacy: false,
          hidden: false,
          default: true,
          reasoning: { id: "effort", label: "Reasoning", options: [{ value: "high", label: "High" }] },
        },
      ],
    },
    {
      instance: "codex",
      driver: "codex",
      name: "Codex",
      available: true,
      stale: false,
      models: [
        {
          slug: "gpt-6.2-astra",
          name: "GPT 6.2 Astra",
          legacy: false,
          hidden: false,
          default: true,
          reasoning: { id: "reasoningEffort", label: "Reasoning", options: [{ value: "low", label: "Low" }, { value: "xhigh", label: "Extra High" }] },
        },
        { slug: "gpt-hidden", name: "GPT Hidden", legacy: false, hidden: true, default: false, reasoning: null },
      ],
    },
    {
      instance: "antigravity",
      driver: "antigravity",
      name: "Antigravity",
      available: true,
      stale: false,
      models: [
        {
          slug: "gemini-4-neon",
          name: "Gemini 4 Neon",
          legacy: false,
          hidden: false,
          default: false,
          reasoning: { id: "thought_level", label: "Thinking Level", options: [{ value: "low", label: "Low" }, { value: "high", label: "High" }, { value: "xhigh", label: "Extra" }] },
        },
      ],
    },
    {
      instance: "grok",
      driver: "grok",
      name: "Grok",
      available: true,
      stale: false,
      models: [
        {
          slug: "grok-4",
          name: "Grok 4",
          legacy: false,
          hidden: false,
          default: true,
          reasoning: { id: "reasoningEffort", label: "Reasoning", options: [{ value: "high", label: "High" }] },
        },
      ],
    },
    {
      instance: "acpRegistry_codebuddy_code",
      driver: "acpRegistry",
      name: "CodeBuddy",
      available: true,
      stale: false,
      models: [{ slug: "glm-5", name: "GLM 5", legacy: false, hidden: false, default: false, reasoning: null }],
    },
    {
      instance: "acpRegistry_other",
      driver: "acpRegistry",
      name: "Other ACP",
      available: true,
      stale: false,
      models: [{ slug: "glm-5", name: "GLM 5", legacy: false, hidden: false, default: false, reasoning: null }],
    },
    {
      instance: "codex_stale",
      driver: "codex",
      name: "Stale Codex",
      available: true,
      stale: true,
      models: [{ slug: "gpt-old", name: "GPT Old", legacy: false, hidden: false, default: true, reasoning: null }],
    },
  ],
};

const SAVED_WORKER = {
  version: 1, enabled: false, random_candidates: false, review: {},
  seats: [{ id: "t3-w", kind: "worker", role: "通用执行", description: "改代码", access: "write", difficulty: "easy", candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }] }],
};

function makeHarness({ t3State, decisionState = null, orchestrationDoc = null, reviewSeats = {}, postError = null, postStatus = 400, postFailures = [] } = {}) {
  const calls = [];
  const fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : null;
    calls.push({ url, method: options.method || "GET", body });
    if (url === "/app/t3-seats" && !options.method) {
      return { ok: true, json: async () => structuredClone(t3State) };
    }
    if (url === "/app/t3-seats" && options.method === "POST") {
      if (postError) return { ok: false, status: postStatus, json: async () => ({ error: postError }) };
      return {
        ok: true,
        json: async () => ({
          saved: true,
          failures: postFailures,
          files: [{ path: "/home/.claude/CLAUDE.md", readers: ["Claude Code"], exists: true, target: Boolean(body.enabled), current: Boolean(body.enabled), blocked: false }],
          bosses: bosses(),
        }),
      };
    }
    if (url === "/app/seats" && !options.method) {
      return { ok: true, json: async () => structuredClone(decisionState || { document: { version: 1 }, error: null, model: null, key_set: false, key_error: null }) };
    }
    if (url === "/app/review-slots" && !options.method) {
      return { ok: true, json: async () => ({ document: { version: 1, local: structuredClone(reviewSeats), t3: {} }, error: null }) };
    }
    return { ok: true, json: async () => ({ saved: true, files: [], bosses: bosses() }) };
  };
  const bosses = () => JSON.parse(run("JSON.stringify(orchestration.bosses)"));

  const nodes = new Map();
  const makeNode = (tag) => ({
    tagName: tag,
    attrs: {},
    children: [],
    dataset: {},
    listeners: {},
    options: [],
    value: "",
    checked: false,
    disabled: false,
    hidden: false,
    classList: { toggle() {} },
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { this.listeners[type] = fn; },
    appendChild(child) { this.children.push(child); },
    replaceChildren(...kids) { this.children = kids; },
    querySelectorAll: () => [],
    querySelector: () => null,
  });

  const context = vm.createContext({
    AN: { L: (zh) => zh, shellOS: () => "macos", art: { url: (n) => `/art/${n}` } },
    CSS: { escape: (s) => s },
    structuredClone,
    fetch,
    setTimeout: () => 0,
    document: {
      getElementById: (id) => nodes.get(id) || nodes.set(id, makeNode("div")).get(id),
      createElement: makeNode,
      createTextNode: (text) => text,
    },
    window: { addEventListener() {} },
  });
  const run = (code) => vm.runInContext(code, context);
  const load = (file) => {
    run(readFileSync(`${__dirname}/../${file}`, "utf8"));
    if (context.AN.settings) mirrorSettings(context);
  };
  for (const file of ["provider-health.js", "settings-state.js", "member-models.js", "seat-rows.js", "autosave.js", "meeting-seats.js", "advanced.js", "seats.js", "t3-seats-image.js", "t3-seats.js"]) {
    load(file);
  }
  run(`
    updateControls = () => { renderBadge(); };
    AN.settings.renderCards = () => {};
    AN.settings.renderErrorBanner = () => {};
    refreshDirty = () => {};
    window.AgentNaveSkills = { save: async () => [], discard() {}, changed: () => false };
    detected = { codex: { installed: true, models: [{ id: "gpt-6.2-astra" }] } };
    orchestration = {
      error: null,
      files: [],
      bosses: [{ keys: ["claude"], ids: ["claude"], labels: ["Claude Code"], mark: "claude" }],
      roles: ${JSON.stringify(ROLES)}, seat_presets: ${JSON.stringify(PRESETS)},
      presets: {
        meetings: "meetings-rule",
        split: "split-rule",
        decision: "decision-rule",
        t3: {
          split: "\\n- T3-BOSS",
          decision: "\\n- T3-DECISION",
          custom: "\\n- T3-BOSS",
        },
      },
      document: ${JSON.stringify(orchestrationDoc || { version: 1, preset: "off" })},
    };
    reviewSeats = ${JSON.stringify(reviewSeats)};
    discardAdvanced(); // The page shows the mode of the document just given.
    // Leaves the field being typed in and waits until the page has saved what it can.
    globalThis.settled = async () => {
      AN.settings.advancedEdited();
      while (AN.settings.savingNow()) await AN.settings.savingNow();
    };
  `);

  function findKey(node, key) {
    if (!node || typeof node !== "object") return null;
    if (node.dataset?.focusKey === key) return node;
    for (const child of [node.children].flat(Infinity)) {
      const found = findKey(child, key);
      if (found) return found;
    }
    return null;
  }

  function findEnding(node, suffix) {
    if (!node || typeof node !== "object") return null;
    if (typeof node.dataset?.focusKey === "string" && node.dataset.focusKey.endsWith(suffix)) return node;
    for (const child of [node.children].flat(Infinity)) {
      const found = findEnding(child, suffix);
      if (found) return found;
    }
    return null;
  }

  return {
    run,
    calls,
    t3: (fn) => run(`(${fn})(window.AgentNaveT3Seats)`),
    find: (key) => findKey(run('$("t3-seats-section")'), key)
      || findKey(run('$("t3-review-seats")'), key)
      || findKey(run('$("orchestration-scope")'), key)
      || findKey(run('$("review-scope")'), key),
    findEnding: (suffix) => findEnding(run('$("t3-seats-section")'), suffix),
    section: () => run('$("t3-seats-section")'),
    seatSectionTitles: () => run('$("t3-seats-section")').children
      .filter((c) => c.children?.[0]?.className === "s-title" && c.children[0].children[0] !== "应用到" && c.children[0].children[0] !== "Apply to")
      .map((c) => c.children[0].children[0]),
    generalSectionTitles: () => run('$("orchestration-roles")').children
      .filter((c) => c.children?.[0]?.className === "s-title")
      .map((c) => c.children[0].children[0]),
    customRows: () => {
      const group = run('$("t3-seats-section")').children.find((c) => c.className?.includes("custom-seat-list"));
      const card = group?.children.find((c) => c?.className?.includes("seat-rows-card"));
      return card ? card.children : [];
    },
    ownRows() { return this.customRows(); },
    groupRow(group) {
      return this.section().children.flatMap((section) => section.children[1]?.children || [])
        .find((row) => row.dataset?.cid === `t3/${group}`);
    },
    imageRows: () => {
      const group = run('$("t3-seats-section")').children.find((c) => c.className?.includes("image-seat-list"));
      return group?.children[1]?.children || [];
    },
    rowNamed(name) { return this.customRows().find((row) => row.children[0].children[0].children[0].children[1].children[0] === name); },
    settled: () => run("settled()"),
    seatPosts: () => calls.filter((c) => c.url === "/app/t3-seats" && c.method === "POST").map((c) => c.body),
    // Why a card (by its handle) is not saved, as the hint in its open row says it, or null.
    hint(cid) {
      const row = this.section().children.flatMap((section) => section.children[1]?.children || []).find((one) => one.dataset?.cid === cid);
      const body = row.children[1];
      body?.listeners.input?.();
      const hint = body?.children.at(-1);
      return (hint?.className === "seat-row-problem" && hint.textContent?.replace("，补全后自动保存", "")) || null;
    },
    doc: () => JSON.parse(run("JSON.stringify(window.AgentNaveT3Seats.document())")),
  };
}

test("hides entire T3 Code block when detected=false and no saved document", async () => {
  const h = makeHarness({
    t3State: { document: null, error: null, t3: { detected: false, instances: [] } },
  });
  await h.t3((t) => t.load());
  assert.equal(h.t3((t) => t.visible()), false);
  assert.equal(h.section().hidden, true);
  assert.equal(h.section().children.length, 0);
  assert.equal(h.t3((t) => t.changed()), false);
});

test("opens blank the first time: matches AgentNave three section layout, group switches toggle cards, and removes old mixed add dropdown", async () => {
  const h = makeHarness({
    t3State: { document: null, error: null, t3: SAMPLE_T3 },
    decisionState: {
      document: { version: 1, seats: [{ id: "ds-1", kind: "custom", role: "专项脚本", description: "写构建脚本", access: "write", difficulty: "hard", provider: "codex", model: "gpt-6.2-astra" }] },
      error: null, key_set: false, key_error: null,
    },
    orchestrationDoc: {
      version: 1, preset: "split", explorer: { easy: { provider: "codex", model: "gpt-6.2-astra" } },
      image_generation: { provider: "codex", model: "gpt-6.2-astra" },
    },
    reviewSeats: { "review-main": { provider: "codex", model: "gpt-6.2-astra" } },
  });
  h.run("bindAdvanced()");
  await h.run("window.AgentNaveSeats.load()");
  h.run('setMode("split")');
  await h.t3((t) => t.load());
  assert.equal(h.t3((t) => t.changed()), false);
  assert.deepEqual(h.doc(), { version: 1, enabled: false, random_candidates: false, seats: [], review: {} });
  // T3 has the exact same three section headings in the exact same order as the AgentNave side, with no old mixed add dropdown.
  assert.deepEqual(h.generalSectionTitles(), ["通用", "自定义", "生图"]);
  assert.deepEqual(h.seatSectionTitles(), h.generalSectionTitles());
  assert.equal(h.find("t3/add"), null);
  assert.equal(h.find("t3/random"), null);
  for (const role of ROLES) {
    assert.equal(h.find(`t3/${role.group}/enabled`).checked, false, `${role.group} starts off when unsaved`);
  }
  assert.equal(h.ownRows().length, 0);
  assert.equal(h.imageRows().length, 0);
  assert.equal(h.find("t3/enabled").disabled, true);

  // Turning on a group switch creates its card with easy/medium/hard rows; saving requires at least one tier.
  h.find("t3/worker/enabled").listeners.change({ target: { checked: true } });
  assert.equal(h.find("t3/worker/enabled").checked, true);
  assert.ok(h.find("t3/worker/easy/c0/instance") && h.find("t3/worker/medium/c0/instance") && h.find("t3/worker/hard/c0/instance"));
  assert.equal(h.hint("t3/worker"), "至少要设置一档");
  await h.settled();
  assert.equal(h.seatPosts().length, 0, "an empty group is not written");
  assert.equal(h.groupRow("worker").dataset.invalid, "true");
  h.find("t3/worker/easy/c0/instance").listeners.change({ target: { value: "codex" } });
  assert.equal(h.hint("t3/worker"), null);
  await h.settled();
  const post = h.calls.find((c) => c.url === "/app/t3-seats" && c.method === "POST");
  assert.deepEqual(post.body.seats.map((seat) => [seat.kind, seat.difficulty]), [["worker", "easy"]]);
  assert.equal(h.find("t3/worker/enabled").checked, true);
  assert.equal(h.find("t3/explorer/enabled").checked, false);

  h.find("t3/add-custom").value = "2";
  h.find("t3/add-custom").listeners.change();
  const cid = h.rowNamed("网页调研").dataset.cid;
  h.find(`t3/${cid}/role`).listeners.input({ target: { value: "查证" } });
  h.find(`t3/${cid}/hard/c0/instance`).listeners.change({ target: { value: "codex" } });
  const custom = h.doc().seats.find((seat) => seat.kind === "custom");
  assert.match(custom.id, /^t3-[0-9a-f]+$/);
  assert.equal(custom.role, "查证");
  assert.equal(custom.access, undefined);
  assert.equal(custom.description, PRESETS[2].scope_zh);
  h.find(`t3/${cid}/remove`).listeners.click();
  await h.settled();
  assert.equal(h.t3((t) => t.changed()), false);

  // Turning a saved group off and on again brings its candidates back.
  h.find("t3/worker/enabled").listeners.change({ target: { checked: false } });
  await h.settled();
  h.find("t3/worker/enabled").listeners.change({ target: { checked: true } });
  await h.settled();
  assert.deepEqual(h.seatPosts().slice(-2).map((body) => body.seats.length), [0, 1]);
  assert.deepEqual(h.seatPosts().at(-1).seats, post.body.seats);

  // Turning off an already-saved group drops its card and saves an empty seat list that stays off on reload.
  h.find("t3/worker/enabled").listeners.change({ target: { checked: false } });
  assert.equal(h.t3((t) => t.problem()), null);
  assert.equal(h.t3((t) => t.changed()), true);
  await h.settled();
  assert.deepEqual(h.calls.filter((c) => c.url === "/app/t3-seats" && c.method === "POST").at(-1).body.seats, []);
  assert.equal(h.find("t3/worker/enabled").checked, false);
});

test("the decision model and the seat table come back as saved and do not make T3 or the page dirty", async () => {
  const table = { version: 1, picker: "decision", random_candidates: true, enabled_roles: ["explorer"], seats: [] };
  const model = { version: 1, decision_provider: "openrouter", decision_model: "liquid/d1.2" };
  const h = makeHarness({
    t3State: { document: null, error: null, t3: SAMPLE_T3 },
    decisionState: { document: table, model, error: null, key_set: false, keys: { gemini: false }, key_error: null, providers: [
      { id: "gemini", name_zh: "Google Gemini", name_en: "Google Gemini", key: "required", fixed_model: false, default_model: "gemini-decision-2", models: ["gemini-decision-2", "gemini-decision-1"], catalog: false, custom_url: false },
      { id: "openrouter", name_zh: "OpenRouter", name_en: "OpenRouter", key: "required", fixed_model: false, default_model: "liquid/d1.2-ultra", models: [], catalog: true, custom_url: false },
    ] },
  });
  await h.run("window.AgentNaveSeats.load()");
  await h.t3((t) => t.load());
  assert.deepEqual(JSON.parse(h.run("JSON.stringify(window.AgentNaveSeats.document())")), table);
  assert.deepEqual(JSON.parse(h.run("JSON.stringify(window.AgentNaveSeats.modelDocument())")), model);
  assert.equal(h.run("window.AgentNaveSeats.changed()"), false);
  assert.equal(h.t3((t) => t.changed()), false);
});

test("an added fallback starts unset and stays out of the file until the user picks it", async () => {
  const h = makeHarness({ t3State: { document: null, error: null, t3: SAMPLE_T3 } });
  await h.t3((t) => t.load());
  h.find("t3/worker/enabled").listeners.change({ target: { checked: true } });
  h.find("t3/worker/easy/c0/instance").listeners.change({ target: { value: "codex" } });
  h.find("t3/worker/easy/add").listeners.click();
  assert.deepEqual(h.doc().seats[0].candidates[1], { instance: "", model: "", options: [] });
  const waiting = (box) => JSON.stringify(box).includes("这个备选会自动保存");
  assert.equal(waiting(h.section()), true);
  await h.settled();
  assert.equal(h.seatPosts().at(-1).seats[0].candidates.length, 1);
  assert.equal(h.find("t3/worker/easy/add").disabled, true);
  h.find("t3/worker/easy/c1/instance").listeners.change({ target: { value: "grok" } });
  assert.equal(waiting(h.section()), false);
  assert.deepEqual(h.doc().seats[0].candidates[1], { instance: "grok", model: "grok-4", options: [] });
  h.find("t3/worker/easy/add").listeners.click();
  h.find("t3/worker/easy/c2/remove").listeners.click();
  assert.equal(waiting(h.section()), false);

  // A review slot's blank fallback waits too.
  h.find("t3/review/review-verify/c0/instance").listeners.change({ target: { value: "codex" } });
  h.find("t3/review/review-verify/add").listeners.click();
  assert.equal(waiting(h.run('$("t3-review-seats")')), true);
  await h.settled();
  const review = h.calls.filter((c) => c.url === "/app/review-slots" && c.method === "POST").at(-1).body;
  assert.deepEqual(review.t3["review-verify"], [{ instance: "codex", model: "gpt-6.2-astra", options: [] }]);
  assert.equal(h.t3((t) => t.reviewShown())["review-verify"].length, 2, "still on the page");
});

test("round-trips image seats without marking the page dirty, treating difficulty null as absent", async () => {
  const savedDoc = {
    version: 1,
    enabled: false,
    random_candidates: false,
    seats: [
      {
        id: "t3-img-1",
        kind: "image",
        role: "插画",
        description: "手绘插画",
        access: "write",
        difficulty: null,
        candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }],
      },
      {
        id: "t3-img-2",
        kind: "image",
        role: "写实",
        description: "写实照片",
        access: "write",
        candidates: [],
      },
    ],
    review: {},
  };
  const h = makeHarness({ t3State: { document: savedDoc, error: null, t3: SAMPLE_T3 } });
  await h.t3((t) => t.load());
  assert.equal(h.t3((t) => t.changed()), false);
  assert.equal(h.imageRows().length, 2, "image seats render directly in the image section");

  const doc = h.doc();
  assert.equal(doc.seats.length, 2);
  assert.deepEqual(doc.seats[0], {
    id: "t3-img-1", kind: "image", role: "插画", description: "手绘插画", access: "write",
    candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }],
  });
  assert.deepEqual(doc.seats[1], {
    id: "t3-img-2", kind: "image", role: "写实", description: "写实照片", access: "write", candidates: [],
  });

  h.find("t3/image/t3r1/toggle").listeners.click();
  h.find("t3/image/t3r1/description").listeners.input({ target: { value: "绘制分镜" } });
  assert.equal(h.t3((t) => t.changed()), true);
  h.find("t3/image/t3r1/role").listeners.input({ target: { value: "漫画" } });
  assert.equal(h.t3((t) => t.changed()), true);
  const edited = h.doc().seats.find((seat) => seat.id === "t3-img-1");
  assert.equal(edited.role, "漫画");
  assert.equal(edited.description, "绘制分镜");
});

test("adds and removes image rows, keeps empty or repeated names out of the file, and saves rows still waiting for a model", async () => {
  const h = makeHarness({
    t3State: { document: { version: 1, enabled: false, random_candidates: false, seats: [], review: {} }, error: null, t3: SAMPLE_T3 },
  });
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());

  const imageTitle = h.run('$("t3-seats-section")').children.find((c) => c.className?.includes("image-seat-list")).children[0];
  assert.deepEqual(imageTitle.children.map((c) => c.dataset?.focusKey || c), ["生图", "t3/add-image"], "the + sits beside the title");
  h.find("t3/add-image").listeners.click();
  assert.equal(h.hint("t3/image/t3r1"), "还没有名称");
  assert.equal(h.find("t3/image/t3r1/role").attrs.placeholder, "名称");
  h.find("t3/image/t3r1/role").listeners.input({ target: { value: "写实风格" } });
  // A row without a model may be saved and shows as unset.
  assert.equal(h.hint("t3/image/t3r1"), null);
  await h.settled();
  assert.deepEqual(h.seatPosts().at(-1).seats[0].candidates, []);
  h.t3((t) => t.render());
  assert.equal(h.find("t3/image/t3r1/role").attrs.value, "写实风格");
  const waiting = h.doc().seats[0];
  assert.equal(waiting.kind, "image");
  assert.deepEqual(waiting.candidates, []);

  // Pick a model for the first row.
  h.find("t3/image/t3r1/c0/instance").listeners.change({ target: { value: "codex" } });
  assert.deepEqual(h.doc().seats[0].candidates, [
    { instance: "codex", model: "gpt-6.2-astra", options: [] },
  ]);

  // A second row without a name of its own waits.
  h.find("t3/add-image").listeners.click();
  assert.equal(h.hint("t3/image/t3r2"), "还没有名称");
  // A row that cannot be saved is marked and stays open, as custom cards do.
  assert.equal(h.imageRows()[1].dataset.invalid, "true");
  h.find("t3/image/t3r2/toggle").listeners.click();
  assert.equal(h.imageRows()[1].dataset.expanded, "true", "an invalid image row cannot be collapsed");
  assert.equal(h.imageRows()[0].dataset.invalid, "false");
  h.find("t3/image/t3r2/role").listeners.input({ target: { value: "写实风格" } });
  assert.equal(h.hint("t3/image/t3r2"), "名称与另一张卡片重复");
  await h.settled();
  assert.deepEqual(h.seatPosts().at(-1).seats.map((seat) => seat.role), ["写实风格"]);
  h.t3((t) => t.render());
  assert.equal(h.imageRows()[1].dataset.invalid, "true");
  h.find("t3/image/t3r2/toggle").listeners.click();
  assert.equal(h.imageRows()[1].dataset.expanded, "true", "a repeated name keeps the row open");
  h.find("t3/image/t3r2/role").listeners.input({ target: { value: "二次元风格" } });
  assert.equal(h.find("t3/image/t3r2/description").attrs.maxlength, "200", "the field takes no more than the file does");
  assert.equal(h.hint("t3/image/t3r2"), null);
  assert.deepEqual(h.doc().seats.map((seat) => seat.role), ["写实风格", "二次元风格"]);
  assert.equal(new Set(h.doc().seats.map((seat) => seat.id)).size, 2, "each row keeps a unique id");

  // Deleting every row leaves the blank image section, with nothing to save.
  h.find("t3/image/t3r2/remove").listeners.click();
  h.find("t3/image/t3r1/remove").listeners.click();
  await h.settled();
  assert.equal(h.t3((t) => t.changed()), false);
});

test("counts image rows' instances as saved references, keeping their stale instances listed", async () => {
  const savedDoc = {
    version: 1,
    enabled: false,
    random_candidates: false,
    seats: [
      {
        id: "t3-img-1",
        kind: "image",
        role: "插画",
        description: "手绘插画",
        access: "write",
        candidates: [{ instance: "codex_stale", model: "gpt-old", options: [] }],
      },
      {
        id: "t3-img-2",
        kind: "image",
        role: "写实",
        description: "写实照片",
        access: "write",
        candidates: [{ instance: "claudeAgent", model: "claude-opus-4-6", options: [] }],
      },
    ],
    review: {},
  };
  const h = makeHarness({ t3State: { document: savedDoc, error: null, t3: SAMPLE_T3 } });
  await h.t3((t) => t.load());
  // The second row does not use the stale instance itself, so it is listed only through the saved reference.
  h.find("t3/image/t3r2/toggle").listeners.click();
  const instOpts = h.find("t3/image/t3r2/c0/instance").children.flat().map((o) => o.attrs.value);
  assert.ok(instOpts.includes("codex_stale"));
});

test("switch cannot open without candidates, dropdown hides legacy/hidden/stale, and unlisted saved entries stay marked", async () => {
  const savedDoc = {
    version: 1,
    enabled: false,
    random_candidates: false,
    seats: [
      {
        id: "t3-saved",
        kind: "custom",
        role: "架构",
        description: "架构",
        access: "read",
        difficulty: "hard",
        candidates: [
          { instance: "removed_inst", model: "missing-model", options: [{ id: "effort", value: "turbo" }] },
          { instance: "codex", model: "gpt-hidden", options: [] },
        ],
      },
    ],
    review: {},
  };
  const h = makeHarness({
    t3State: { document: savedDoc, error: null, t3: SAMPLE_T3 },
  });
  await h.t3((t) => t.load());
  // Valid loaded card starts collapsed; expand it to inspect candidate controls.
  assert.equal(h.ownRows()[0].dataset.expanded, "false");
  h.find("t3/t3c1/toggle").listeners.click();
  assert.equal(h.ownRows()[0].dataset.expanded, "true");

  const instSel = h.find("t3/t3c1/hard/c0/instance");
  const instOpts = instSel.children.flat().map((o) => [o.attrs.value, o.children[0]]);
  // Stale instance not referenced by saved doc is excluded; unlisted saved instance is kept and tagged.
  assert.ok(!instOpts.some(([v]) => v === "codex_stale"));
  assert.ok(instOpts.some(([v, text]) => v === "removed_inst" && text.includes("T3 未列出")));
  // Unlisted saved model and reasoning option stay preserved and tagged.
  const modelSel = h.find("t3/t3c1/hard/c0/model");
  assert.ok(modelSel.children.flat().some((o) => o.attrs.value === "missing-model" && o.children[0].includes("T3 未列出")));
  const reasonSel = h.find("t3/t3c1/hard/c0/reasoning");
  assert.equal(reasonSel.children.flat()[0].children[0], "默认");
  assert.ok(reasonSel.children.flat().some((o) => o.attrs.value === "turbo" && o.children[0].includes("T3 未列出")));

  // Hidden model is shown on fallback row because it is currently selected, while legacy model on claudeAgent is hidden unless selected.
  const fbModel = h.find("t3/t3c1/hard/c1/model");
  assert.ok(fbModel.children.flat().some((o) => o.attrs.value === "gpt-hidden"));
  // Models without reasoning options omit the reasoning select altogether.
  assert.equal(h.find("t3/t3c1/hard/c1/reasoning"), null);

  // Empty catalog disables the enable switch.
  const empty = makeHarness({
    t3State: { document: { version: 1, enabled: false, random_candidates: false, seats: [], review: {} }, error: null, t3: SAMPLE_T3 },
  });
  await empty.t3((t) => t.load());
  assert.equal(empty.find("t3/enabled").disabled, true);
});

test("a candidate saved under the other name of a listed Codex model shows that model, not as unlisted", async () => {
  const t3 = { detected: true, instances: [{
    instance: "codex", driver: "codex", name: "Codex", available: true, stale: false,
    models: [
      { slug: "codex/gpt-6.2-sol", name: "GPT-6.2 Sol", legacy: false, hidden: false, default: true, aliases: ["gpt-6.2-sol"],
        reasoning: { id: "reasoningEffort", label: "Reasoning", options: [{ value: "high", label: "High" }] } },
      { slug: "gpt-6.1-terra", name: "GPT-6.1 Terra", legacy: false, hidden: false, default: false, aliases: ["codex/gpt-6.1-terra"], reasoning: null },
    ],
  }] };
  const savedDoc = {
    version: 1, enabled: false, random_candidates: false, review: {},
    seats: [{
      id: "t3-saved", kind: "custom", role: "架构", description: "架构", access: "read", difficulty: "hard",
      candidates: [
        { instance: "codex", model: "gpt-6.2-sol", options: [{ id: "reasoningEffort", value: "high" }] },
        { instance: "codex", model: "codex/gpt-6.1-terra", options: [] },
      ],
    }],
  };
  const h = makeHarness({ t3State: { document: savedDoc, error: null, t3 } });
  await h.t3((t) => t.load());
  h.find("t3/t3c1/toggle").listeners.click();
  const options = (key) => h.find(key).children.flat().map((o) => [o.attrs.value ?? o.value, o.children[0], "selected" in o.attrs, "disabled" in o.attrs]);
  assert.deepEqual(options("t3/t3c1/hard/c0/model"), [
    ["codex/gpt-6.2-sol", "GPT-6.2 Sol", true, false],
    ["gpt-6.1-terra", "GPT-6.1 Terra", false, true],
  ], "the saved name selects its listed model, and the fallback's other name counts as taken");
  assert.deepEqual(options("t3/t3c1/hard/c1/model").map(([value, , selected]) => [value, selected]), [
    ["codex/gpt-6.2-sol", false],
    ["gpt-6.1-terra", true],
  ]);
  assert.ok(options("t3/t3c1/hard/c0/reasoning").some(([value, text]) => value === "high" && text === "High"), "the listed model's reasoning applies");
});

test("saves by itself, updates rule files, and unifies rules preview by mode", async () => {
  const h = makeHarness({
    t3State: { document: SAVED_WORKER, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split" },
  });
  h.run("bindAdvanced()");
  await h.run("window.AgentNaveSeats.load()");
  await h.t3((t) => t.load());
  // No separate rule fold inside T3 section; unified orchestration-text-fold shows mode full text.
  const hasT3RuleFold = () => h.section().children.some((c) => c.children?.[1]?.className === "s-card is-pre");
  assert.equal(hasT3RuleFold(), false);

  h.run('setMode("split")');
  assert.equal(h.run('$("orchestration-text-fold").hidden'), false);
  assert.equal(h.run('$("orchestration-text").textContent'), "split-rule");

  // Toggle enabled on -> the unified rules fold appends split T3 text.
  h.find("t3/enabled").listeners.change({ target: { checked: true } });
  assert.equal(hasT3RuleFold(), false);
  assert.equal(h.run('$("orchestration-text").textContent'), "split-rule\n- T3-BOSS");

  // T3 follows who picks the seats: the decision model's T3 sentence in split work and custom text.
  h.run('window.AgentNaveSeats.setPicker("decision")');
  assert.equal(h.run('$("orchestration-text").textContent'), "split-rule\n- T3-DECISION");
  h.run('setMode("custom")');
  assert.equal(h.run('$("custom-text").value'), "split-rule");
  assert.equal(h.run('$("orchestration-text-fold").hidden'), false);
  assert.equal(h.run('$("orchestration-text").textContent'), "- T3-DECISION");
  h.run('window.AgentNaveSeats.setPicker("boss")');
  assert.equal(h.run('$("orchestration-text").textContent'), "- T3-BOSS");

  // Meetings and off never append T3 text.
  h.run('setMode("meetings")');
  assert.equal(h.run('$("orchestration-text").textContent'), "meetings-rule");
  h.run('setMode("off")');
  assert.equal(h.run('$("orchestration-text-fold").hidden'), true);

  // Switched off again, custom has nothing to add.
  h.find("t3/enabled").listeners.change({ target: { checked: false } });
  await h.settled();
  assert.equal(h.t3((t) => t.changed()), false);
  assert.equal(h.seatPosts().at(-1).enabled, false, "a later edit while a save is under way is saved after it");
  h.run('setMode("custom")');
  assert.equal(h.run('$("orchestration-text-fold").hidden'), true);
  h.run('setMode("split")');
  assert.equal(h.run('$("orchestration-text").textContent'), "split-rule");

  // Toggle enabled on and save; the T3 file keeps its own random_candidates as saved.
  h.find("t3/enabled").listeners.change({ target: { checked: true } });
  assert.equal(h.find("t3/random"), null);
  await h.settled();

  const saved = h.seatPosts().at(-1);
  assert.equal(saved.enabled, true);
  assert.equal(saved.random_candidates, false);
  assert.equal(h.t3((t) => t.changed()), false);
  assert.equal(h.run('$("notice").textContent'), "设置已保存");
  assert.equal(h.run("orchestration.files[0].current"), true);
});

test("a refused save keeps the edit and says why, any other failure shows what is saved", async () => {
  const h = makeHarness({
    t3State: { document: SAVED_WORKER, error: null, t3: SAMPLE_T3 },
    postError: "磁盘已满",
  });
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  h.find("t3/enabled").listeners.change({ target: { checked: true } });
  await h.settled();
  assert.match(h.run('$("notice").textContent'), /T3 Code 工位：磁盘已满/);
  assert.equal(h.t3((t) => t.changed()), true);
  assert.equal(h.find("t3/enabled").checked, true);
  assert.match(JSON.stringify(h.run('$("orchestration-alerts")')), /T3 Code 工位没有保存.*磁盘已满/);
  await h.settled();
  assert.equal(h.seatPosts().length, 1, "the same edit is not sent again");

  const failed = makeHarness({ t3State: { document: SAVED_WORKER, error: null, t3: SAMPLE_T3 }, postError: "磁盘已满", postStatus: 500 });
  await failed.t3((t) => t.load());
  failed.find("t3/enabled").listeners.change({ target: { checked: true } });
  await failed.settled();
  assert.equal(failed.t3((t) => t.changed()), false);
  assert.equal(failed.find("t3/enabled").checked, false);

  // A card still without a name was never sent, so the failure leaves it on the page.
  failed.t3((t) => t.addCard("custom"));
  failed.find("t3/enabled").listeners.change({ target: { checked: true } });
  await failed.settled();
  assert.equal(failed.find("t3/enabled").checked, false);
  assert.equal(failed.t3((t) => t.changed()), true);
});

test("supports adding/removing up to 4 candidates, reasoning selection to default, custom card validation, and 3 review slots on the review page", async () => {
  const h = makeHarness({
    t3State: { document: { version: 1, enabled: false, random_candidates: false, seats: [], review: {} }, error: null, t3: SAMPLE_T3 },
  });
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());

  // Add custom card via button -> auto-expands; missing name blocks save; duty writes into description; duplicate name blocks save.
  Object.assign(h.find("t3/add-custom"), { value: "blank" }).listeners.change();
  const cid = h.ownRows()[0].dataset.cid;
  assert.equal(h.hint(cid), "还没有名称");
  assert.equal(h.ownRows()[0].dataset.expanded, "true");
  assert.equal(h.find(`t3/${cid}/role`).attrs.placeholder, "名称");
  assert.equal(h.find(`t3/${cid}/description`).attrs.placeholder, "一句话职责");
  h.find(`t3/${cid}/role`).listeners.input({ target: { value: "前端" } });
  h.find(`t3/${cid}/description`).listeners.input({ target: { value: "负责 React 组件与样式" } });
  assert.equal(h.hint(cid), "至少要设置一档");

  // Pick claudeAgent on medium -> reasoning dropdown appears with 默认 first; description writes to t3-seats.json; select high then back to 默认.
  h.find(`t3/${cid}/medium/c0/instance`).listeners.change({ target: { value: "claudeAgent" } });
  assert.equal(h.hint(cid), null);
  assert.equal(h.doc().seats[0].description, "负责 React 组件与样式");

  // Duplicate custom card name uses 名称 wording and force-opens colliding card.
  Object.assign(h.find("t3/add-custom"), { value: "blank" }).listeners.change();
  const secondCid = h.ownRows()[1].dataset.cid;
  h.find(`t3/${secondCid}/role`).listeners.input({ target: { value: "前端" } });
  assert.equal(h.hint(secondCid), "名称与另一张卡片重复");
  h.find(`t3/${secondCid}/remove`).listeners.click();
  assert.equal(h.hint(cid), null);
  const reason = () => h.find(`t3/${cid}/medium/c0/reasoning`);
  assert.equal(reason().children.flat()[0].children[0], "默认");
  reason().listeners.change({ target: { value: "high" } });
  assert.deepEqual(h.doc().seats[0].candidates[0].options, [{ id: "effort", value: "high" }]);
  reason().listeners.change({ target: { value: "" } });
  assert.deepEqual(h.doc().seats[0].candidates[0].options, []);

  // Add 3 fallbacks -> capped at 4, then remove one.
  for (const [index, instance] of ["claudeAgent_work", "codex", "grok"].entries()) {
    h.find(`t3/${cid}/medium/add`).listeners.click();
    h.find(`t3/${cid}/medium/c${index + 1}/instance`).listeners.change({ target: { value: instance } });
  }
  assert.equal(h.doc().seats[0].candidates.length, 4);
  assert.equal(h.find(`t3/${cid}/medium/add`), null);
  h.find(`t3/${cid}/medium/c1/remove`).listeners.click();
  assert.equal(h.doc().seats[0].candidates.length, 3);

  // The 3 review slots sit on the review page under the shared "评审工位" heading; an edit there saves to /app/review-slots without writing new slot ids into t3-seats.json.
  assert.equal(h.run('$("t3-review-seats")').children[0].children[0], "评审工位");
  assert.equal(h.run('$("t3-review-seats")').children[1].children.length, 3);
  assert.equal(h.t3((t) => t.reviewChanged()), false);
  h.find("t3/review/review-verify/c0/instance").listeners.change({ target: { value: "codex" } });
  assert.equal(h.t3((t) => t.reviewShown())["review-verify"].length, 1);
  assert.equal(Object.hasOwn(h.doc().review, "review-verify"), false, "new slot ids are never written into t3-seats.json");
  assert.equal(h.t3((t) => t.reviewChanged()), true);
  await h.settled();
  h.find(`t3/${cid}/remove`).listeners.click();
  await h.settled();
  assert.equal(h.t3((t) => t.seatsChanged()), false);
  const seatPosts = h.seatPosts().length;
  h.find("t3/review/review-verify/c0/instance").listeners.change({ target: { value: "" } });
  h.find("t3/review/review-verify/c0/instance").listeners.change({ target: { value: "codex" } });
  await h.settled();
  const reviewPost = h.calls.filter((c) => c.url === "/app/review-slots" && c.method === "POST").at(-1);
  assert.ok(reviewPost, "saving T3 review slots posts to /app/review-slots");
  assert.equal(reviewPost.body.t3["review-verify"].length, 1);
  assert.equal(h.seatPosts().length, seatPosts, "saving only T3 review slots does not post t3-seats.json");
  h.t3((t) => t.addCard("custom"));
  assert.equal(h.t3((t) => t.seatsChanged()), true);
  const readded = h.ownRows()[0].dataset.cid;
  h.find(`t3/${readded}/role`).listeners.input({ target: { value: "前端" } });
  h.find(`t3/${readded}/medium/c0/instance`).listeners.change({ target: { value: "claudeAgent" } });

  // Turning enabled on then clearing all candidates blocks save with Chinese reason.
  h.find("t3/enabled").listeners.change({ target: { checked: true } });
  h.find(`t3/${readded}/medium/c0/instance`).listeners.change({ target: { value: "" } });
  h.find("t3/review/review-verify/c0/instance").listeners.change({ target: { value: "" } });
  h.find(`t3/${readded}/remove`).listeners.click();
  assert.equal(h.doc().enabled, true);
  assert.equal(h.t3((t) => t.hasCandidates()), false);
  assert.match(h.t3((t) => t.problem()), /开启 T3 编排前/);
});

test("shared General / T3 Code segment follows orchestration mode (hidden on meetings only), and keeps review unaffected", async () => {
  // Hidden when T3 is not visible.
  const hidden = makeHarness({
    t3State: { document: null, error: null, t3: { detected: false, instances: [] } },
  });
  hidden.run('setMode("split")');
  await hidden.t3((t) => t.load());
  assert.equal(hidden.run('$("orchestration-scope").hidden'), true);
  assert.equal(hidden.run('$("review-scope").hidden'), true);
  assert.equal(hidden.run('$("orchestration-general").hidden'), false);
  assert.equal(hidden.run('$("review-seats-group").hidden'), false);
  assert.equal(hidden.run('$("t3-seats-section").hidden'), true);
  assert.equal(hidden.run('$("t3-review-seats").hidden'), true);

  // Visible when T3 is detected: orchestration scope hides on meetings only (off still gets the
  // T3-only block) while review scope stays visible.
  const h = makeHarness({
    t3State: { document: SAVED_WORKER, error: null, t3: SAMPLE_T3 },
  });
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  h.run('setMode("meetings")');
  assert.equal(h.run('$("orchestration-scope").hidden'), true);
  assert.equal(h.run('$("orchestration-general").hidden'), false);
  assert.equal(h.run('$("t3-seats-section").hidden'), true);
  assert.equal(h.run('$("review-scope").hidden'), false);
  h.run('setMode("off")');
  assert.equal(h.run('$("orchestration-scope").hidden'), false);
  assert.equal(h.run('$("review-scope").hidden'), false);

  // On split/decision/custom, orchestration scope appears and defaults to General.
  h.run('setMode("split")');
  assert.equal(h.run('$("orchestration-scope").hidden'), false);
  assert.equal(h.run('$("review-scope").hidden'), false);
  assert.equal(h.run('$("orchestration-general").hidden'), false);
  assert.equal(h.run('$("t3-seats-section").hidden'), true);
  assert.equal(h.run('$("review-seats-group").hidden'), false);
  assert.equal(h.run('$("t3-review-seats").hidden'), true);

  assert.equal(h.find("scope/orchestration/general").children[0], "AgentNave");
  assert.equal(h.find("scope/review/general").children[0], "AgentNave");
  assert.equal(h.find("scope/orchestration/t3").children[0], "T3 Code");
  assert.equal(h.find("scope/orchestration/t3").dataset.reserve, "T3 Code · 已开");
  assert.equal(h.find("scope/review/t3").children[0], "T3 Code");

  // Toggling T3 enabled immediately updates the T3 button label in both places while keeping reserve width.
  h.find("t3/enabled").listeners.change({ target: { checked: true } });
  assert.equal(h.find("scope/orchestration/t3").children[0], "T3 Code · 已开");
  assert.equal(h.find("scope/orchestration/t3").dataset.reserve, "T3 Code · 已开");
  assert.equal(h.find("scope/review/t3").children[0], "T3 Code · 已开");

  // Switch to T3 Code -> switches both the seats and the review seats.
  h.find("scope/orchestration/t3").listeners.click();
  assert.equal(h.run('$("orchestration-general").hidden'), true);
  assert.equal(h.run('$("t3-seats-section").hidden'), false);
  assert.equal(h.run('$("review-seats-group").hidden'), true);
  assert.equal(h.run('$("t3-review-seats").hidden'), false);

  // Switching to meetings hides orchestration scope & T3 seats, while Review stays on T3;
  // switching to decision or custom brings orchestration scope & T3 seats right back.
  h.run('setMode("meetings")');
  assert.equal(h.run('$("orchestration-scope").hidden'), true);
  assert.equal(h.run('$("orchestration-general").hidden'), false);
  assert.equal(h.run('$("t3-seats-section").hidden'), true);
  assert.equal(h.run('$("review-scope").hidden'), false);
  assert.equal(h.run('$("t3-review-seats").hidden'), false);
  for (const t3Mode of ["custom", "split"]) {
    h.run(`setMode("${t3Mode}")`);
    assert.equal(h.run('$("orchestration-scope").hidden'), false, t3Mode);
    assert.equal(h.run('$("orchestration-general").hidden'), true, t3Mode);
    assert.equal(h.run('$("t3-seats-section").hidden'), false, t3Mode);
  }

  // Switching back from the review seats' button moves both again.
  h.find("scope/review/general").listeners.click();
  assert.equal(h.run('$("orchestration-general").hidden'), false);
  assert.equal(h.run('$("review-seats-group").hidden'), false);
  h.find("t3/enabled").listeners.change({ target: { checked: false } });
  assert.equal(h.find("scope/orchestration/t3").children[0], "T3 Code");
  assert.equal(h.find("scope/review/t3").children[0], "T3 Code");
});

test("T3 custom seat rows summarize primary model display names, preserve expand state and duty tooltip, force-open invalid cards, and save collapsed edits", async () => {
  const savedDoc = {
    version: 1,
    enabled: false,
    random_candidates: false,
    seats: [
      {
        id: "t3-1",
        kind: "custom",
        role: "前端专项",
        description: "负责组件与动效",
        access: "write",
        difficulty: "easy",
        candidates: [{ instance: "claudeAgent", model: "claude-opus-4-6", options: [] }],
      },
      {
        id: "t3-2",
        kind: "custom",
        role: "前端专项",
        description: "负责组件与动效",
        access: "write",
        difficulty: "hard",
        candidates: [
          { instance: "antigravity", model: "gemini-4-neon", options: [] },
          { instance: "codex", model: "gpt-6.2-astra", options: [] },
        ],
      },
    ],
    review: {},
  };
  const h = makeHarness({ t3State: { document: savedDoc, error: null, t3: SAMPLE_T3 } });
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());

  // No outer t3-task-fold; one custom seat row starting collapsed with model display names (primary only) and duty tip.
  assert.equal(h.find("t3/task-fold"), null);
  assert.equal(h.ownRows().length, 1);
  assert.equal(h.rowNamed("前端专项").dataset.expanded, "false");
  const summaryOf = (row) => row.children[0].children[1].children[0].children[0];
  assert.equal(summaryOf(h.rowNamed("前端专项")), "简单 Claude Opus 4.6 · 困难 Gemini 4 Neon");
  assert.equal(h.rowNamed("前端专项").children[0].children[0].children[1].attrs["aria-label"], "负责组件与动效");

  // Expand, change medium tier and duty description, collapse again -> edits stay intact on save.
  const cid = h.rowNamed("前端专项").dataset.cid;
  h.find(`t3/${cid}/toggle`).listeners.click();
  assert.equal(h.rowNamed("前端专项").dataset.expanded, "true");
  assert.equal(h.find(`t3/${cid}/description`).attrs.value, "负责组件与动效");
  h.find(`t3/${cid}/description`).listeners.input({ target: { value: "负责界面组件、动效与无障碍" } });
  h.find(`t3/${cid}/medium/c0/instance`).listeners.change({ target: { value: "codex" } });
  assert.equal(h.rowNamed("前端专项").dataset.expanded, "true", "re-render keeps row expanded");
  assert.equal(summaryOf(h.rowNamed("前端专项")), "简单 Claude Opus 4.6 · 中等 GPT 6.2 Astra · 困难 Gemini 4 Neon");
  h.find(`t3/${cid}/toggle`).listeners.click();
  assert.equal(h.rowNamed("前端专项").dataset.expanded, "false");

  await h.settled();
  const saved = h.seatPosts().at(-1);
  assert.equal(saved.seats.length, 3, "collapsed seat row saves all 3 tiers");
  assert.ok(saved.seats.every((seat) => seat.description === "负责界面组件、动效与无障碍"));

  // A custom card with no tiers is forced open and shows 未设置 until configured.
  h.t3((t) => t.addCard("custom"));
  const added = h.ownRows()[1];
  assert.equal(added.dataset.expanded, "true");
  assert.equal(added.dataset.invalid, "true");
  assert.equal(summaryOf(added), "未设置");
  h.find(`t3/${added.dataset.cid}/toggle`).listeners.click();
  assert.equal(h.ownRows()[1].dataset.expanded, "true", "invalid card cannot be collapsed");
});

test("the T3 page picks its own bosses: only CLIs both support and AgentNave recognises in T3, following the orchestration page until picked", async () => {
  const h = makeHarness({
    t3State: { document: { ...SAVED_WORKER, enabled: true }, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split", apps: { antigravity: "off" } },
  });
  const group = (id, label) => `{ keys: ["${id}"], ids: ["${id}"], labels: ["${label}"], mark: "${id}" }`;
  h.run(`orchestration.bosses = [${group("claude", "Claude Code")}, ${group("codex", "Codex")}, ${group("antigravity", "Antigravity")}, ${group("grok", "Grok")}, ${group("workbuddy", "WorkBuddy")}];`);
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  const chip = (id) => h.find(`t3/boss/${id}`);
  const on = (id) => chip(id).attrs["aria-pressed"] === "true";
  const chosen = () => [...h.t3((t) => t.bosses())];

  // Default: the supported bosses that are on; WorkBuddy, which T3 does not support, and Grok,
  // which AgentNave cannot tell apart inside T3, have no chip.
  assert.ok(chip("claude") && chip("codex") && chip("antigravity"));
  assert.equal(chip("workbuddy"), null);
  assert.equal(chip("grok"), null);
  assert.deepEqual([on("claude"), on("codex"), on("antigravity")], [true, true, false]);
  assert.deepEqual(chosen(), ["claude", "codex"]);
  assert.equal(h.t3((t) => t.changed()), false);
  assert.equal("bosses" in h.doc(), false);
  // Until picked it follows the orchestration page.
  h.run('AN.settings.setBossMode(["antigravity"], "split")');
  assert.equal(on("antigravity"), true);
  h.run('AN.settings.setBossMode(["antigravity"], "off")');

  // Picking saves an explicit list in the supported order, and the Rules preview follows it.
  chip("antigravity").listeners.click();
  chip("claude").listeners.click();
  assert.deepEqual(h.doc().bosses, ["codex", "antigravity"]);
  assert.equal(h.t3((t) => t.changed()), true);
  h.run('setMode("split")');
  assert.equal(h.run('$("orchestration-text").textContent'), "split-rule\n- T3-BOSS");
  h.run('AN.settings.setBossMode(["claude"], "off")');
  assert.deepEqual(chosen(), ["codex", "antigravity"]);
  await h.settled();
  assert.deepEqual(h.seatPosts().at(-1).bosses, ["codex", "antigravity"]);
  assert.equal(h.t3((t) => t.changed()), false);

  // Picked once, the orchestration page no longer moves it.
  h.run('AN.settings.setBossMode(["claude"], "split")');
  assert.deepEqual(chosen(), ["codex", "antigravity"]);
});

test("picking the followed CLIs again goes back to following instead of saving a list", async () => {
  const h = makeHarness({
    t3State: { document: { ...SAVED_WORKER, enabled: true }, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split", apps: { antigravity: "off" } },
  });
  const group = (id, label) => `{ keys: ["${id}"], ids: ["${id}"], labels: ["${label}"], mark: "${id}" }`;
  h.run(`orchestration.bosses = [${group("claude", "Claude Code")}, ${group("codex", "Codex")}, ${group("antigravity", "Antigravity")}];`);
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  const chip = (id) => h.find(`t3/boss/${id}`);

  chip("antigravity").listeners.click();
  assert.deepEqual(h.doc().bosses, ["claude", "codex", "antigravity"]);
  assert.equal(h.t3((t) => t.changed()), true);
  chip("antigravity").listeners.click();
  assert.equal("bosses" in h.doc() && h.doc().bosses !== null, false);
  await h.settled();
  assert.equal(Object.hasOwn(h.seatPosts().at(-1), "bosses"), false);
  assert.equal(h.t3((t) => t.changed()), false);
  // Still following: a later orchestration change moves it.
  h.run('AN.settings.setBossMode(["antigravity"], "split")');
  assert.equal(chip("antigravity").attrs["aria-pressed"], "true");
});
test("a grok saved in the boss choice before is dropped on load while pi stays selectable", async () => {
  const h = makeHarness({
    t3State: { document: { ...SAVED_WORKER, enabled: true, bosses: ["codex", "grok", "pi"] }, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split" },
  });
  const group = (id, label) => `{ keys: ["${id}"], ids: ["${id}"], labels: ["${label}"], mark: "${id}" }`;
  h.run(`orchestration.bosses = [${group("claude", "Claude Code")}, ${group("codex", "Codex")}, ${group("grok", "Grok")}, ${group("pi", "Pi")}];`);
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  assert.deepEqual([...h.t3((t) => t.bosses())], ["codex", "pi"]);
  assert.equal(h.t3((t) => t.changed()), false);
  assert.equal(h.find("t3/boss/grok"), null);
  assert.equal(h.find("t3/boss/pi").attrs["aria-pressed"], "true");
});

test("a saved choice of grok alone stays an explicit empty choice, not following the orchestration page", async () => {
  const h = makeHarness({
    t3State: { document: { ...SAVED_WORKER, enabled: true, bosses: ["grok"] }, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split" },
  });
  const group = (id, label) => `{ keys: ["${id}"], ids: ["${id}"], labels: ["${label}"], mark: "${id}" }`;
  h.run(`orchestration.bosses = [${group("claude", "Claude Code")}, ${group("codex", "Codex")}];`);
  h.run("bindAdvanced()");
  await h.t3((t) => t.load());
  assert.deepEqual([...h.t3((t) => t.bosses())], []);
  assert.equal(h.t3((t) => t.changed()), false);
  assert.deepEqual(h.doc().bosses, []);
});

test("hasCandidates ignores retained legacy t3-seats.json review entries when review-slots.json t3 is empty", async () => {
  const legacyOnly = {
    version: 1,
    enabled: true,
    seats: [],
    review: { "correctness-reviewer": [{ instance: "codex", model: "gpt-6.2-astra", options: [] }] },
  };
  const h = makeHarness({
    t3State: { document: legacyOnly, error: null, t3: SAMPLE_T3 },
    reviewSlotsState: { document: { version: 1, local: {}, t3: {} }, error: null },
  });
  h.run("bindAdvanced()");
  await h.run("loadReviewSlots()");
  await h.t3((t) => t.load());
  assert.equal(h.t3((t) => t.hasCandidates()), false);
  assert.equal(h.t3((t) => t.enabled()), false);
});

test("collapsed T3 custom seat rows surface bad and partial candidate health badges, disambiguate duplicate names, and flag mismatched option IDs", async () => {
  const t3 = structuredClone(SAMPLE_T3);
  t3.instances.find((x) => x.instance === "grok").stale = true;
  t3.instances.push({
    instance: "acpRegistry_grok",
    driver: "acpRegistry",
    name: "Grok",
    available: true,
    stale: false,
    models: [
      {
        slug: "grok-4.7",
        name: "Grok 4.7",
        legacy: false,
        hidden: false,
        default: true,
        reasoning: { id: "reasoning_effort", label: "Reasoning Effort", options: [{ value: "high", label: "High" }] },
      },
    ],
  });
  const doc = {
    version: 1,
    enabled: true,
    seats: [
      // worker group: medium has stale grok -> dropdown disambiguates both Groks by instance ID.
      {
        id: "t3-w2",
        kind: "worker",
        role: "通用执行",
        description: "改代码",
        access: "write",
        difficulty: "medium",
        candidates: [{ instance: "grok", model: "grok-4", options: [] }],
      },
      // custom 1: easy healthy, medium partial (one healthy + one stale grok) -> warning badge.
      {
        id: "t3-e1",
        kind: "custom",
        role: "架构探索",
        description: "读代码",
        access: "read",
        difficulty: "easy",
        candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }],
      },
      {
        id: "t3-e2",
        kind: "custom",
        role: "架构探索",
        description: "读代码",
        access: "read",
        difficulty: "medium",
        candidates: [
          { instance: "codex", model: "gpt-6.2-astra", options: [] },
          { instance: "grok", model: "grok-4", options: [] },
        ],
      },
      // custom 2: easy healthy, medium has ONLY stale grok -> partial tier unavailable (bad badge).
      {
        id: "t3-p1",
        kind: "custom",
        role: "脚本迁移",
        description: "改脚本",
        access: "write",
        difficulty: "easy",
        candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }],
      },
      {
        id: "t3-p2",
        kind: "custom",
        role: "脚本迁移",
        description: "改脚本",
        access: "write",
        difficulty: "medium",
        candidates: [{ instance: "grok", model: "grok-4", options: [] }],
      },
      // custom 3: ONLY candidate has mismatched reasoning option id -> unavailable (bad badge).
      {
        id: "t3-c1",
        kind: "custom",
        role: "社媒调研",
        description: "社媒调研",
        access: "read",
        difficulty: "easy",
        candidates: [{ instance: "acpRegistry_grok", model: "grok-4.7", options: [{ id: "reasoningEffort", value: "high" }] }],
      },
      // custom 4: healthy -> no badge.
      {
        id: "t3-h1",
        kind: "custom",
        role: "文档校对",
        description: "校对文档",
        access: "read",
        difficulty: "easy",
        candidates: [{ instance: "codex", model: "gpt-6.2-astra", options: [] }],
      },
    ],
    review: {},
  };
  const h = makeHarness({ t3State: { document: doc, error: null, t3 } });
  await h.t3((t) => t.load());

  const rows = h.customRows();
  const byCid = (name) => rows.find((r) => JSON.stringify(r).includes(name)).dataset.cid;
  const explorerStatus = h.find(`t3/${byCid("架构探索")}/status`);
  const partialStatus = h.find(`t3/${byCid("脚本迁移")}/status`);
  const customStatus = h.find(`t3/${byCid("社媒调研")}/status`);
  const healthyStatus = h.find(`t3/${byCid("文档校对")}/status`);

  assert.equal(explorerStatus.children[0], "有候选不可用");
  assert.equal(explorerStatus.dataset.status, "warning");
  assert.equal(partialStatus.children[0], "部分不可用");
  assert.equal(partialStatus.dataset.status, "bad");
  assert.equal(customStatus.children[0], "不可用");
  assert.equal(customStatus.dataset.status, "bad");
  assert.equal(healthyStatus, null);

  // The enabled worker starts collapsed, summarizes its tiers and exposes the switch in the header.
  const worker = h.groupRow("worker");
  const [head] = worker.children;
  const [, meta, enableSwitch] = head.children;
  assert.equal(worker.dataset.expanded, "false");
  assert.equal(h.find("t3/worker/medium/c0/instance"), null);
  assert.equal(meta.children[0].children[0], "可写");
  assert.match(meta.children[1].children[0], /简单 未设置 · 中等 .+ · 困难 未设置/);
  assert.equal(enableSwitch, h.find("t3/worker/enabled"));
  assert.equal(enableSwitch.checked, true);
  head.listeners.click({ target: { closest: (selector) => selector.includes("input") ? enableSwitch : null } });
  assert.equal(h.groupRow("worker").dataset.expanded, "false");
  h.find("t3/worker/toggle").listeners.click();
  assert.equal(h.groupRow("worker").dataset.expanded, "true");
  assert.ok(h.find("t3/worker/easy/c0/instance") && h.find("t3/worker/hard/c0/instance"));
  assert.equal(h.t3((t) => t.changed()), false);

  // The expanded worker shows both Groks disambiguated by instance ID.
  const instOpts = h.find("t3/worker/medium/c0/instance").children.flat().map((o) => [o.attrs.value, o.children[0]]);
  assert.ok(instOpts.some(([v, text]) => v === "acpRegistry_grok" && text === "Grok · acpRegistry_grok"));
  assert.ok(instOpts.some(([v, text]) => v === "grok" && text === "Grok · grok（T3 未列出）"));

  // Expanding custom card shows mismatched reasoning option ID as unlisted, and picking High fixes its id.
  const customCid = byCid("社媒调研");
  h.find(`t3/${customCid}/toggle`).listeners.click();
  const reasonSel = h.find(`t3/${customCid}/easy/c0/reasoning`);
  const reasonOpts = reasonSel.children.flat().map((o) => [o.attrs.value, o.children[0], Object.hasOwn(o.attrs, "selected")]);
  assert.ok(reasonOpts.some(([v, text, sel]) => v === "reasoningEffort:high" && text.includes("T3 未列出") && sel));
  reasonSel.listeners.change({ target: { value: "high" } });
  const fixedSeat = h.doc().seats.find((s) => s.id === "t3-c1");
  assert.deepEqual(fixedSeat.candidates[0].options, [{ id: "reasoning_effort", value: "high" }]);
  assert.equal(h.find(`t3/${customCid}/status`), null);
});

test("seat UI copy unifies scope switch as AgentNave | T3 Code, matches three section titles in English too, and eliminates legacy 专业工位 / 专业与读写 wording", async () => {
  const h = makeHarness({
    t3State: { document: null, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split" },
  });
  h.run("bindAdvanced()");
  await h.run("window.AgentNaveSeats.load()");
  h.run('setMode("split")');
  await h.t3((t) => t.load());
  h.run("window.AgentNaveSeats.addCard()");
  Object.assign(h.find("t3/add-custom"), { value: "blank" }).listeners.change();
  h.find("t3/add-image").listeners.click();

  assert.equal(h.find("scope/orchestration/general").children[0], "AgentNave");
  assert.equal(h.find("scope/review/general").children[0], "AgentNave");
  assert.deepEqual(h.seatSectionTitles(), ["通用", "自定义", "生图"]);
  assert.deepEqual(h.seatSectionTitles(), h.generalSectionTitles());

  const rendered = JSON.stringify([
    h.run('$("orchestration-scope")'),
    h.run('$("review-scope")'),
    h.run('$("orchestration-roles")'),
    h.run('$("t3-seats-section")'),
  ]);
  for (const forbidden of ["专业工位", "专业与读写", "缺少专业"]) {
    assert.equal(rendered.includes(forbidden), false, `rendered DOM must not contain ${forbidden}`);
  }
  for (const file of ["seat-rows.js", "t3-seats.js", "t3-seats-image.js"]) {
    const src = readFileSync(`${__dirname}/../${file}`, "utf8");
    for (const forbidden of ["专业工位", "专业与读写", "缺少专业"]) {
      assert.equal(src.includes(forbidden), false, `${file} must not contain ${forbidden}`);
    }
  }

  // English locale also renders AgentNave | T3 Code and matching 3 section titles on both sides.
  const en = makeHarness({
    t3State: { document: SAVED_WORKER, error: null, t3: SAMPLE_T3 },
    orchestrationDoc: { version: 1, preset: "split" },
  });
  en.run("AN.L = (_zh, enText) => enText;");
  // Reload modules under English AN.L so top-level constants pick up English strings.
  for (const file of ["seat-rows.js", "autosave.js", "meeting-seats.js", "advanced.js", "seats.js", "t3-seats-image.js", "t3-seats.js"]) {
    en.run(readFileSync(`${__dirname}/../${file}`, "utf8"));
  }
  en.run(`
    orchestration = {
      error: null, files: [],
      bosses: [{ keys: ["claude"], ids: ["claude"], labels: ["Claude Code"], mark: "claude" }],
      roles: ${JSON.stringify(ROLES)}, seat_presets: ${JSON.stringify(PRESETS)},
      presets: { split: "split-rule" },
      document: { version: 1, preset: "split" },
    };
  `);
  await en.run("window.AgentNaveSeats.load()");
  en.run('setMode("split")');
  await en.t3((t) => t.load());
  assert.equal(en.find("scope/orchestration/general").children[0], "AgentNave");
  assert.equal(en.find("scope/review/general").children[0], "AgentNave");
  assert.equal(en.find("scope/orchestration/t3").dataset.reserve, "T3 Code · On");
  assert.deepEqual(en.generalSectionTitles(), ["General", "Custom", "Image generation"]);
  assert.deepEqual(en.seatSectionTitles(), en.generalSectionTitles());
});

test("collapsed custom seat rows surface status badges when a CLI is disabled or model is unlisted", async () => {
  const table = {
    version: 1,
    seats: [
      { id: "s-1", kind: "custom", role: "迁移", description: "改代码", access: "write", difficulty: "easy", provider: "codex", model: "missing-model" },
    ],
  };
  const h = makeHarness({
    t3State: { document: null, error: null, t3: { detected: false, instances: [] } },
    decisionState: { document: table, error: null, key_set: true, key_error: null },
  });
  h.run('AN.settings.detected.codex = { ok: true, models: ["gpt-6.2-sol"] };');
  await h.run("window.AgentNaveSeats.load()");
  const section = h.run("window.AgentNaveSeats.customSection()");
  const rows = section.children.find((child) => child?.className?.includes("seat-rows-card")).children;
  assert.equal(rows.length, 1);
  const cid = rows[0].dataset.cid;
  const serialized = JSON.stringify(rows[0]);
  assert.ok(serialized.includes(`seats/${cid}/status`));
  assert.ok(serialized.includes("不可用"));
});

test("renderRuleFiles uses compact .rule-file-row with path title tooltip", () => {
  const h = makeHarness();
  h.run(`
    orchestration.files = [
      { readers: ["Claude Code"], path: "/Users/me/.claude/CLAUDE.md", exists: true, target: "split", current: true, blocked: false },
      { readers: ["Codex"], path: "/Users/me/.codex/AGENTS.md", exists: false, target: "split", current: false, blocked: false }
    ];
    AN.settings.renderRuleFiles();
  `);
  const list = h.run('document.getElementById("rule-files")');
  assert.equal(list.children.length, 2);
  const [first, second] = list.children;
  assert.equal(first.className, "s-row rule-file-row");
  assert.equal(second.className, "s-row rule-file-row");
  const code0 = first.children[1].children[0];
  assert.equal(code0.className, "s-value is-mono rule-file-path");
  assert.equal(code0.attrs.title, "/Users/me/.claude/CLAUDE.md");
  assert.equal(first.children[1].children.at(-1).children[0], "打开");
  assert.equal(second.children[1].children.at(-1).children[0], "未找到");
});

// ---- Candidate weights of a random draw (ADR-0093) ----

const selectedOption = (select) => select.children.find((option) => "selected" in option.attrs)?.attrs.value
  ?? select.children.find((option) => "selected" in option.attrs)?.children[0];
const textOf = (node) => (node ? [node.children].flat(Infinity).filter((one) => typeof one === "string").join("") : null);
const findIn = (node, key) => {
  if (!node || typeof node !== "object") return null;
  if (node.dataset?.focusKey === key) return node;
  for (const child of [node.children].flat(Infinity)) {
    const found = findIn(child, key);
    if (found) return found;
  }
  return null;
};
const findClass = (node, name) => {
  if (!node || typeof node !== "object") return null;
  if (String(node.className || "").split(" ").includes(name)) return node;
  for (const child of [node.children].flat(Infinity)) {
    const found = findClass(child, name);
    if (found) return found;
  }
  return null;
};
const collectText = (node) => (!node || typeof node !== "object" ? (typeof node === "string" ? [node] : [])
  : [node.children].flat(Infinity).flatMap(collectText));

const WEIGHTED_T3 = {
  version: 1, enabled: false, random_candidates: false,
  review: { "correctness-reviewer": [{ instance: "codex", model: "gpt-6.2-astra", options: [] }, { instance: "grok", model: "grok-4", options: [] }] },
  seats: [{
    id: "t3-w", kind: "worker", role: "通用执行", description: "改代码", access: "write", difficulty: "easy",
    candidates: [
      { instance: "codex", model: "gpt-6.2-astra", options: [], weight: 3 },
      { instance: "grok", model: "grok-4", options: [] },
    ],
  }],
};

async function weightedHarness(random, english = false) {
  const h = makeHarness({
    t3State: { document: structuredClone(WEIGHTED_T3), error: null, t3: SAMPLE_T3 },
    decisionState: { document: { version: 1, random_candidates: random, seats: [] }, error: null, key_set: false, key_error: null },
  });
  if (english) {
    h.run("AN.L = (_zh, enText) => enText;");
    for (const file of ["seat-rows.js", "t3-seats.js"]) {
      h.run(readFileSync(`${__dirname}/../${file}`, "utf8"));
    }
  }
  await h.run("window.AgentNaveSeats.load()");
  await h.t3((t) => t.load());
  h.find("t3/worker/toggle")?.listeners.click?.();
  return h;
}

test("T3 task seats show every candidate's weight with its chance while random is on, refreshed as it changes", async () => {
  const h = await weightedHarness(true);
  assert.equal(selectedOption(h.find("t3/worker/easy/c0/weight")), "3");
  assert.equal(textOf(h.find("t3/worker/easy/c0/share")), "抽中 75%");
  assert.equal(textOf(h.find("t3/worker/easy/c1/share")), "抽中 25%");
  // The weight picker carries a visible label; screen readers keep the select's own name.
  const label = findClass(h.section(), "seat-weight-label");
  assert.equal(textOf(label), "权重");
  assert.equal(label.attrs["aria-hidden"], "true");
  assert.ok(collectText(h.section()).includes("候选 2"));
  assert.ok(!collectText(h.section()).includes("备选 1"));
  assert.ok(collectText(h.section()).includes("添加候选"));
  assert.equal(h.t3((t) => t.changed()), false);

  h.find("t3/worker/easy/c1/weight").listeners.change({ target: { value: "3" } });
  assert.equal(textOf(h.find("t3/worker/easy/c0/share")), "抽中 50%");
  assert.equal(textOf(h.find("t3/worker/easy/c1/share")), "抽中 50%");
  assert.equal(h.doc().seats[0].candidates[1].weight, 3);
  assert.equal(h.t3((t) => t.changed()), true);
  // Back to 1, the weight leaves the file again and the page is clean.
  h.find("t3/worker/easy/c1/weight").listeners.change({ target: { value: "1" } });
  assert.equal("weight" in h.doc().seats[0].candidates[1], false);
  assert.equal(h.t3((t) => t.changed()), false);

  // A new instance or model takes the candidate's place and keeps its weight.
  h.find("t3/worker/easy/c0/instance").listeners.change({ target: { value: "antigravity" } });
  assert.equal(h.doc().seats[0].candidates[0].weight, 3);
  assert.equal(h.doc().seats[0].candidates[0].instance, "antigravity");

  // Review slots keep their order: no weight even with two candidates and random on.
  assert.equal(findIn(h.run('$("t3-review-seats")'), "t3/review/correctness-reviewer/c0/weight"), null);
  assert.equal(h.find("t3/review/review-main/c0/weight"), null);
});

test("T3 weights read as a labelled weight and a chance in English too", async () => {
  const h = await weightedHarness(true, true);
  assert.equal(textOf(findClass(h.section(), "seat-weight-label")), "Weight");
  assert.equal(selectedOption(h.find("t3/worker/easy/c0/weight")), "3");
  assert.equal(textOf(h.find("t3/worker/easy/c0/share")), "75% chance");
  assert.equal(textOf(h.find("t3/worker/easy/c1/share")), "25% chance");
});

test("T3 weights hide with random off or one candidate left, keep their value, and come back", async () => {
  const h = await weightedHarness(false);
  assert.equal(h.find("t3/worker/easy/c0/weight"), null);
  assert.equal(h.find("t3/worker/easy/c0/share"), null);
  assert.ok(collectText(h.section()).includes("备选 1"));
  assert.equal(h.doc().seats[0].candidates[0].weight, 3);
  assert.equal(h.t3((t) => t.changed()), false);

  h.run("window.AgentNaveSeats.setRandomCandidates(true)");
  assert.equal(textOf(h.find("t3/worker/easy/c0/share")), "抽中 75%");
  // One candidate left: nothing to draw between, so no weight, but the saved one stays.
  h.find("t3/worker/easy/c1/remove").listeners.click();
  assert.equal(h.find("t3/worker/easy/c0/weight"), null);
  assert.equal(h.doc().seats[0].candidates[0].weight, 3);
  // A new candidate without a model is not drawn yet; once picked, both show again.
  h.find("t3/worker/easy/add").listeners.click();
  assert.equal(h.find("t3/worker/easy/c0/weight"), null);
  h.find("t3/worker/easy/c1/instance").listeners.change({ target: { value: "grok" } });
  assert.equal(textOf(h.find("t3/worker/easy/c0/share")), "抽中 75%");
  assert.equal(textOf(h.find("t3/worker/easy/c1/share")), "抽中 25%");
});

test("T3 image seats never show a weight", async () => {
  const h = makeHarness({
    t3State: { document: {
      version: 1, enabled: false, random_candidates: false, review: {},
      seats: [{ id: "t3-img", kind: "image", role: "插画", description: "插画", access: "write", candidates: [
        { instance: "codex", model: "gpt-6.2-astra", options: [] }, { instance: "grok", model: "grok-4", options: [] }] }],
    }, error: null, t3: SAMPLE_T3 },
    decisionState: { document: { version: 1, random_candidates: true, seats: [] }, error: null, key_set: false, key_error: null },
  });
  await h.run("window.AgentNaveSeats.load()");
  await h.t3((t) => t.load());
  const row = h.imageRows()[0];
  row?.children[0]?.children[0]?.children[0]?.listeners?.click?.();
  assert.ok(JSON.stringify(h.section()).includes("/c1/instance"));
  assert.equal(h.findEnding("/weight"), null);
  assert.equal(h.findEnding("/share"), null);
});

test("AgentNave custom seats show weights and chances while random is on and keep hidden weights through saves", async () => {
  const seat = {
    id: "s-1", kind: "custom", role: "排查", description: "排查", access: "read", difficulty: "easy",
    provider: "codex", model: "gpt-6.2-astra", weight: 4,
    fallbacks: [{ provider: "codex", model: "gpt-6.2-sol" }],
  };
  const image = { id: "image-generator", kind: "image", role: "生图", description: "生图", access: "write",
    provider: "codex", model: "gpt-6.2-astra", fallbacks: [{ provider: "codex", model: "gpt-6.2-sol" }] };
  const table = { version: 1, picker: "boss", random_candidates: true, enabled_roles: ["explorer", "worker"], seats: [seat, image] };
  const h = makeHarness({
    t3State: { document: null, error: null, t3: { detected: false, instances: [] } },
    decisionState: { document: structuredClone(table), error: null, key_set: false, key_error: null },
  });
  h.run('AN.settings.detected.codex = { ok: true, models: ["gpt-6.2-astra", "gpt-6.2-sol"] };');
  await h.run("window.AgentNaveSeats.load()");
  const section = () => h.run("window.AgentNaveSeats.customSection()");
  const cid = findIn(section(), "seats/c1/toggle") ? "c1" : section().children.find((c) => c?.className?.includes("seat-rows-card")).children[0].dataset.cid;
  findIn(section(), `seats/${cid}/toggle`).listeners.click();
  const key = `seats/${cid}/easy`;
  assert.equal(selectedOption(findIn(section(), `${key}/weight`)), "4");
  assert.equal(textOf(findIn(section(), `${key}/share`)), "抽中 80%");
  assert.equal(textOf(findIn(section(), `${key}/fb0/share`)), "抽中 20%");
  assert.ok(collectText(section()).includes("候选 2"));
  assert.equal(h.run("window.AgentNaveSeats.changed()"), false);

  findIn(section(), `${key}/fb0/weight`).listeners.change({ target: { value: "6" } });
  assert.equal(textOf(findIn(section(), `${key}/share`)), "抽中 40%");
  assert.equal(textOf(findIn(section(), `${key}/fb0/share`)), "抽中 60%");
  const doc = () => JSON.parse(h.run("JSON.stringify(window.AgentNaveSeats.document())"));
  assert.deepEqual(doc().seats[0].fallbacks, [{ provider: "codex", model: "gpt-6.2-sol", weight: 6 }]);
  assert.equal(h.run("window.AgentNaveSeats.changed()"), true);
  findIn(section(), `${key}/fb0/weight`).listeners.change({ target: { value: "1" } });
  assert.deepEqual(doc().seats[0].fallbacks, [{ provider: "codex", model: "gpt-6.2-sol" }]);
  assert.equal(h.run("window.AgentNaveSeats.changed()"), false);

  // Random off hides weights and chances and calls the rows fallbacks; the weight stays saved.
  h.run("window.AgentNaveSeats.setRandomCandidates(false)");
  assert.equal(findIn(section(), `${key}/weight`), null);
  assert.equal(findIn(section(), `${key}/share`), null);
  assert.ok(collectText(section()).includes("备选 1"));
  assert.equal(doc().seats[0].weight, 4);
  h.run("window.AgentNaveSeats.setRandomCandidates(true)");
  assert.equal(textOf(findIn(section(), `${key}/share`)), "抽中 80%");

  // The image seat and review slots never draw by weight.
  const imageModel = (k, name, pick, set) => h.run("AN.settings.seatBlock")(h.run('AN.settings.el("div", { className: "s-row" }, AN.settings.el("div", { className: "s-seat" }))'), k, name, pick, set);
  const images = h.run("window.AgentNaveSeats.imageSection")(imageModel);
  assert.equal(JSON.stringify(images).includes("/weight"), false);
  assert.equal(doc().seats[1].fallbacks.length, 1);
});

test("AgentNave group seats draw by weight too, while review and meeting seats never show one", async () => {
  const explorer = {
    id: "explorer-easy", kind: "explorer", role: "通用探索", description: "读代码", access: "read", difficulty: "easy",
    provider: "codex", model: "gpt-6.2-astra", fallbacks: [{ provider: "codex", model: "gpt-6.2-sol", weight: 9 }],
  };
  const table = { version: 1, picker: "boss", random_candidates: true, enabled_roles: ["explorer", "worker"], seats: [explorer] };
  const h = makeHarness({
    t3State: { document: null, error: null, t3: { detected: false, instances: [] } },
    decisionState: { document: structuredClone(table), error: null, key_set: false, key_error: null },
    orchestrationDoc: { version: 1, preset: "split" },
    reviewSeats: { "review-main": { provider: "codex", model: "gpt-6.2-astra", fallbacks: [{ provider: "codex", model: "gpt-6.2-sol" }] } },
  });
  h.run('AN.settings.detected.codex = { ok: true, models: ["gpt-6.2-astra", "gpt-6.2-sol"] };');
  h.run("bindAdvanced()");
  await h.run("window.AgentNaveSeats.load()");
  h.run('setMode("split")');
  const roles = () => h.run('$("orchestration-roles")');
  findIn(roles(), "explorer/toggle").listeners.click();
  assert.equal(textOf(findIn(roles(), "explorer/easy/share")), "抽中 10%");
  assert.equal(textOf(findIn(roles(), "explorer/easy/fb0/share")), "抽中 90%");
  findIn(roles(), "explorer/easy/weight").listeners.change({ target: { value: "9" } });
  assert.equal(textOf(findIn(roles(), "explorer/easy/share")), "抽中 50%");
  const doc = () => JSON.parse(h.run("JSON.stringify(window.AgentNaveSeats.document())"));
  assert.equal(doc().seats[0].weight, 9);
  assert.equal(doc().seats[0].fallbacks[0].weight, 9);
  // A new model keeps the candidate's weight.
  findIn(roles(), "explorer/easy/fb0/model").listeners.change({ target: { value: "gpt-6.2-sol" } });
  assert.equal(doc().seats[0].fallbacks[0].weight, 9);

  h.run("markSaved()"); // 应用's models are read.
  await h.run("loadReviewSlots()");
  const review = JSON.stringify(h.run('$("review-seats")'));
  assert.ok(review.includes("review-main/fb0"));
  assert.equal(review.includes("/weight"), false);
  assert.equal(review.includes("/share"), false);
});

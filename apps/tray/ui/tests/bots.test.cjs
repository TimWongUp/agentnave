const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage, settle } = require("./helpers/dom.cjs");

// Bodies come from the page's realm; copy them so deepEqual compares plain values.
const plain = (value) => JSON.parse(JSON.stringify(value));
const bodies = (page, path) => page.posts(path).map((request) => plain(request.body));

const bot = (id, name, extra = {}) => ({
  id, name, description: "简介", provider: "claude", account: "c1", model: "opus", effort: null, dir: `/bots/${id}`,
  profile_limit_bytes: 8192, log_window_bytes: null, references: ["/notes.md"], persona_filename: "CLAUDE.md",
  persona_text: "# 严格评审\n细节", dir_exists: true, ...extra,
});
const botsView = (extra = {}) => ({
  preview: false, bots_root: "/home/.agentnave-bots", bots_error: null, rooms_error: null,
  clean_accounts: [{ id: "c1", provider: "claude", label: "干净 Claude", dir: "/a/c1" }],
  models_by_provider: { claude: ["opus"], codex: [], antigravity: [] },
  bots: [bot("reviewer", "老王"), bot("coder", "小码")],
  rooms: [{ id: "squad", kind: "group", title: "小队", bots: ["reviewer", "coder"], lead_bot: "reviewer", cwd: null, conversation_id: null }],
  ...extra,
});

// The client settings the real seat controls read: Claude with two models and a work account, Codex
// with one model.
const MEMBERS = {
  version: 1,
  clis: { claude: { models: { opus: {}, sonnet: {} } }, codex: { models: { o3: {} } } },
  modes: { task: { claude: { models: [], overrides: {}, default: "opus" }, codex: { models: [], overrides: {}, default: "o3" } } },
};
const shown = (page, key) => page.$(`dialog [data-focus-key="bot-seat/${key}"] option[selected]`)?.getAttribute("value");
const pick = async (page, key, value) => {
  const node = page.$(`dialog [data-focus-key="bot-seat/${key}"]`);
  assert.ok(node, `missing seat control ${key}`);
  node.value = value;
  node.emit("change");
  await settle();
};

// ---------------------------------------------------------------- settings
async function settings(routes = {}, overrides = {}) {
  const page = createPage({
    "/app/bots": botsView(), "/app/members": { ok: true },
    "/app/bots/library": {
      library: { version: 1, skills: [], mcps: [], bot_mcps: {} },
      skill_statuses: [], configured_secret_keys: {}, masked_keys: {}, native_mcp_names: [], proposals: [],
    },
    "/app/bots/memory": {
      bot: "reviewer", profile: "档案", profile_sha: "sha-1", profile_bytes: 6, profile_limit_bytes: 4096,
      facts: [{ date: "2026-12-01", fact_id: "f-1", text: "事实一", file: "a" }], export_prompt: "导出五类记忆", import_job: null,
    },
    "/app/bots/memory/recall": { matches: [{ date: "2026-12-02", fact_id: "f-2", text: "命中的事实" }] },
    "/app/memory/l0": { root: "/home/.agentnave-memory", text: "# 身份\n- [stated] 测试用户" },
    "/app/bots/save": { ok: true }, "/app/bots/delete": { ok: true, removed_dir: false },
    "/app/bots/memory/save-profile": { ok: true, profile_sha: "sha-2" },
    "/app/bots/memory/import": { ok: true, invocation_id: "i" }, "/app/bots/memory/dismiss-import": { ok: true },
    ...routes,
  });
  const root = page.add("div", { id: "bots-settings" });
  for (const file of ["provider-health.js", "settings-state.js", "member-models.js", "seat-rows.js", "autosave.js", "meeting-seats.js", "advanced.js"]) page.load(file);
  const S = page.context.AN.settings;
  Object.assign(S, {
    orchestration: { document: { preset: "off" }, seat_presets: JSON.parse(readFileSync(`${__dirname}/../../../../src/agentnave/seat_presets.json`, "utf8")) },
    detected: { claude: { installed: true }, codex: { installed: true } },
    currentDoc: structuredClone(MEMBERS), savedSnapshot: JSON.stringify(MEMBERS),
    accounts: [{ id: "work", provider: "claude", label: "工作" }],
    clean: [{ id: "c1", provider: "claude", label: "干净 Claude", kind: "clean" }],
    refreshDirty() {},
    ...overrides,
  });
  page.load("bots-library.js");
  page.load("bots-settings.js");
  const api = page.context.window.AgentNaveBotsSettings;
  await api.load();
  await settle();
  const $ = (selector) => page.document.body.querySelector(selector);
  const click = async (selector) => {
    assert.ok($(selector), `missing ${selector}`);
    $(selector).click();
    await settle();
  };
  return { ...page, api, root, $, click };
}

for (const [failure, loadOrchestration] of [
  ["rejects", async () => { throw new Error("Incomplete orchestration settings"); }],
  ["never resolves", () => new Promise(() => {})],
]) {
  test(`specialists, pending proposals and creation work when orchestration ${failure}`, async () => {
    const page = await Promise.race([
      settings({
        "/app/bots/library": { proposals: [{ id: "pending", source_host: "claude", summary: "新建员工" }] },
      }, { orchestration: null, loadOrchestration }),
      settle().then(settle),
    ]);
    assert.ok(page, "Specialist page waited for orchestration");
    assert.ok(page.$('.bot-card[data-bot="reviewer"]'));
    assert.ok(page.$('.bot-proposal-card[data-proposal-id="pending"] .bot-proposal-confirm'));
    await page.click(".bot-new");
    assert.equal(page.$(".bot-templates").textContent, "空白");
    assert.equal(shown(page, "cli"), "codex");
    page.$("dialog [name=name]").type("写作");
    page.$("dialog [name=description]").type("写报告");
    assert.equal(page.$(".bot-dialog-ok").disabled, false);
  });
}

test("a late member snapshot fills an empty seat without replacing the draft", async () => {
  const page = await settings({}, { detected: {} });
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("CON");
  page.$("dialog [name=description]").type("写报告");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  page.context.AN.settings.detected = { codex: { installed: true } };
  page.api.refreshSeat();
  assert.equal(shown(page, "cli"), "codex");
  assert.equal(page.$("dialog [name=id]").value, "con-2");
  assert.equal(page.$("dialog [name=description]").value, "写报告");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
});

test("bots are listed, and a new one is saved with the ID that follows its name", async () => {
  const page = await settings();
  assert.equal(page.root.querySelectorAll(".bot-card").length, 2); // no steward setup card any more
  assert.equal(page.root.querySelector(".bot-desc").textContent, "简介");
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("Doc Writer");
  assert.equal(page.$("dialog [name=id]").value, "doc-writer");
  assert.equal(page.$("dialog [name=dir]").value, "/home/.agentnave-bots/doc-writer");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.api.hasDrafts(), true);
  page.$("dialog [name=description]").type("写文档");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save"), [{
    id: "doc-writer", auto_id: true, description: "写文档", persona_text: "", name: "Doc Writer",
    provider: "codex", account: null, acp_profile: null, model: "o3", effort: null, fast: null, fallbacks: [],
  }]);
  assert.equal(page.posts("/app/bots/save")[0].action, "1");
  assert.equal(page.api.hasDrafts(), false);
});

test("templates fill untouched fields only, keep drafts across both libraries and save a unique fixed seat", async () => {
  const page = await settings({ "/app/bots": botsView({ bots: [bot("specialist", "写手")] }) });
  page.context.AN.settings.detected.codex.installed = false;
  await page.click(".bot-new");
  const buttons = page.$(".bot-templates").querySelectorAll("button");
  assert.equal(buttons.length, 7);
  buttons[2].click();
  assert.equal(page.$("dialog [name=name]").value, "写作");
  assert.equal(page.$("dialog [name=description]").value, "写、改、翻译给人看的文章、文案和报告。");
  assert.match(page.context.AN.settings.seatPresets()[1].scope_zh, /归通用执行/);
  buttons[0].click();
  assert.equal(page.$("dialog [name=name]").value, "");
  assert.equal(page.$("dialog [name=description]").value, "");
  page.$("dialog [name=name]").type("文案");
  buttons[1].click();
  assert.equal(page.$("dialog [name=name]").value, "文案");
  assert.match(page.$("dialog [name=description]").value, /界面/);
  page.$("dialog [name=description]").type("写文案");
  buttons[2].click();
  page.$("dialog [name=persona]").type("简洁");
  for (const tab of ["skills", "mcps"]) {
    await page.click(`.bot-open-${tab}-lib`);
    assert.equal(page.$("dialog"), null);
    assert.equal(page.api.hasDrafts(), true);
    await page.click(tab === "skills" ? ".bot-resume" : '[data-library-tab="specialists"]');
    assert.equal(page.$("dialog [name=id]").value, "specialist-2");
    assert.equal(page.$("dialog [name=description]").value, "写文案");
    assert.equal(page.$("dialog [name=persona]").value, "简洁");
  }
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save"), [{
    id: "specialist-2", auto_id: true, name: "文案", description: "写文案", persona_text: "简洁",
    provider: "claude", account: null, acp_profile: null, model: "opus", effort: null, fast: null, fallbacks: [],
  }]);
  assert.equal(page.posts("/app/bots/library/bot-mcps").length, 0);
});

test("new specialists require a usable seat, and manual IDs stay locked to the user's input", async () => {
  const page = await settings();
  page.context.AN.settings.detected = {};
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("All");
  page.$("dialog [name=description]").type("写文档");
  assert.equal(page.$("dialog [name=id]").value, "all-2");
  page.$("dialog [name=id]").type("reviewer");
  page.$("dialog [name=name]").type("Other");
  assert.equal(page.$("dialog [name=id]").value, "reviewer");
  assert.match(page.$(".bot-id-error").textContent, /已被/);
  page.$("dialog [name=id]").type("doc");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  await page.click(".bot-seat-empty button");
  assert.equal(page.context.location.hash, "apps");
  assert.equal(page.posts("/app/bots/save").length, 0);
});

test("library and specialist skills hide paths but keep names, descriptions and errors visible", async () => {
  const skill = { id: "cut", name: "剪辑", description: "剪掉停顿", root: "/lib", path: "cut/SKILL.md" };
  const page = await settings({ "/app/bots/library": {
    library: { skills: [skill] },
    skill_statuses: [{ id: "cut", ok: false, reason: "文件不存在" }],
  } });
  await page.click('[data-library-tab="skills"]');
  const row = page.$(".bot-lib-skill-row .bot-row-main");
  assert.equal(row.getAttribute("tabindex"), "0");
  await page.click('[data-library-tab="specialists"]');
  await page.click(".bot-new");
  for (const item of [row, page.$("dialog .bot-lib-check-main")]) {
    assert.equal(item.getAttribute("data-skill-path"), "/lib/cut/SKILL.md");
    assert.match(item.textContent, /剪辑.*剪掉停顿.*文件不存在/);
    assert.doesNotMatch(item.textContent, /\/lib|SKILL.md/);
  }
});

test("editing a bot locks its stable ID, allows renaming display name, and keeps hidden settings", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(page.$("dialog [name=id]").getAttribute("readonly"), "");
  page.$("dialog [name=name]").type("资深老王");
  await page.click(".bot-dialog-ok");
  const [body] = bodies(page, "/app/bots/save");
  assert.equal(body.original_id, "reviewer");
  assert.equal(body.id, "reviewer");
  assert.equal(body.name, "资深老王");
  // A seat nobody touched is not sent, so the server keeps it.
  for (const key of ["provider", "account", "model", "effort", "fallbacks"]) assert.equal(key in body, false, key);
  assert.equal(body.profile_limit_bytes, 8192);
  assert.deepEqual(body.references, ["/notes.md"]);
});

test("a specialist's own seat is picked in its form, with fallbacks in order, and can be cleared", async () => {
  const page = await settings();
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("Video Maker");
  page.$("dialog [name=description]").type("剪辑");
  assert.equal(shown(page, "cli"), "codex");
  assert.ok(page.$('dialog details [data-focus-key="bot-seat/fb-add"]'));
  await page.click(".bot-seat-choice");
  await pick(page, "cli", "claude@work");
  await pick(page, "model", "sonnet");
  await page.click('dialog [data-focus-key="bot-seat/fb-add"]');
  await pick(page, "fb0/cli", "claude");
  await page.click('dialog [data-focus-key="bot-seat/fb-add"]');
  await pick(page, "fb1/cli", "codex");
  // The rest of the form is as typed.
  assert.equal(page.$("dialog [name=name]").value, "Video Maker");
  await page.click(".bot-dialog-ok");
  const seatOf = ({ provider, account, model, effort, fallbacks }) => ({ provider, account, model, effort, fallbacks });
  const [created] = bodies(page, "/app/bots/save");
  assert.deepEqual(seatOf(created), {
    provider: "claude", account: "work", model: "sonnet", effort: null,
    fallbacks: [{ provider: "claude", model: "opus" }, { provider: "codex", model: "o3" }],
  });

  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(shown(page, "cli"), "claude@c1");
  await pick(page, "cli", "");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(seatOf(bodies(page, "/app/bots/save")[1]), { provider: null, account: null, model: null, effort: null, fallbacks: [] });
});

test("a specialist's seat offers fast for a model that has it, saves it and drops it with the model", async () => {
  const page = await settings({ "/app/bots": botsView({ bots: [bot("reviewer", "老王", { fast: true })] }) });
  page.context.AN.settings.detected.claude.models = [{ id: "opus", fast: true }, { id: "sonnet" }];
  const fast = () => page.$('dialog [data-focus-key="bot-seat/fast"]');
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(fast().checked, true, "read back from the file");
  await pick(page, "model", "sonnet");
  assert.equal(fast(), null);
  await page.click(".bot-dialog-ok");
  assert.equal(bodies(page, "/app/bots/save")[0].fast, null);

  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  await pick(page, "model", "opus");
  assert.equal(fast().checked, false);
  fast().checked = true;
  fast().emit("change");
  await settle();
  await page.click(".bot-dialog-ok");
  assert.equal(bodies(page, "/app/bots/save")[1].fast, true);
});

test("a specialist's form opens before the client settings are read", async () => {
  const page = await settings();
  Object.assign(page.context.AN.settings, { detected: {}, currentDoc: { version: 1, clis: {}, modes: {} }, savedSnapshot: "", accounts: [], clean: [] });
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(shown(page, "cli"), "claude@c1");
  page.$("dialog [name=name]").type("资深老王");
  await page.click(".bot-dialog-ok");
  assert.equal("provider" in bodies(page, "/app/bots/save")[0], false);
});

test("the steward, team rosters, rooms, chats and tuning terminals are no longer made here (ADR-0153)", async () => {
  const page = await settings({ "/app/bots": botsView({
    steward_enabled: false,
    bots: [
      bot("steward", "总管", { description: "引导建 Bot 并转交任务" }),
      bot("reviewer", "老王", { team: [{ kind: "bot", id: "coder" }] }),
      bot("coder", "小码"),
    ],
    rooms: [
      { id: "dm-steward", kind: "direct", title: "总管", bots: ["steward"], lead_bot: null, cwd: null, conversation_id: "c-s" },
      { id: "squad", kind: "group", title: "小队", bots: ["reviewer", "ghost"], lead_bot: "reviewer", cwd: null, conversation_id: null },
    ],
  }) });
  for (const gone of [".bot-steward-switch", ".bot-steward-setup", ".bot-room-new", ".bot-chat", ".bot-terminal", ".bot-room-edit", ".bot-room-delete"])
    assert.equal(page.$(gone), null, gone);
  // No old steward card, no "总管" title/entry/promotional copy; read-only memory archive stays accessible.
  assert.equal(page.$('.bot-card[data-bot="steward"]'), null);
  assert.doesNotMatch(page.root.textContent, /总管|引导建 Bot/);
  assert.equal(page.$(".bot-archive-summary").textContent, "历史归档（只读）");
  const archive = page.$('.bot-archive-row[data-archive-bot="steward"]');
  assert.ok(archive);
  assert.match(archive.textContent, /历史档案/);
  assert.match(archive.textContent, /只读/);
  assert.equal(archive.querySelector(".bot-edit"), null);
  assert.equal(archive.querySelector(".bot-delete"), null);
  assert.ok(archive.querySelector(".bot-open-memory"));
  assert.equal(page.$('[data-target="steward"]').textContent, "历史档案");
  // Old bot rooms are no longer shown or linked from settings even when legacy rooms exist.
  assert.equal(page.root.querySelectorAll(".bot-room-row").length, 0);
  assert.equal(page.$(".bot-room-open"), null);
  assert.doesNotMatch(page.root.textContent, /旧房间/);
  // User custom-named archive preserves the custom name without reintroducing "总管".
  const renamed = await settings({ "/app/bots": botsView({ bots: [bot("steward", "阿福"), bot("reviewer", "老王")] }) });
  assert.match(renamed.$('.bot-archive-row[data-archive-bot="steward"]').textContent, /阿福/);
  assert.equal(renamed.$('[data-target="steward"]').textContent, "阿福");
  assert.doesNotMatch(renamed.root.textContent, /总管/);
  // A saved bot carries no roster: the old one stays on the server as it was.
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(page.$("dialog .bot-team-target"), null);
  await page.click(".bot-dialog-ok");
  assert.equal("team" in bodies(page, "/app/bots/save")[0], false);
  assert.equal(page.posts().filter((request) => /rooms|steward|terminal/.test(request.url)).length, 0);
});

test("deleting a bot keeps its folder unless the box is ticked", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="coder"] .bot-delete');
  assert.equal(page.$("dialog [name=remove_dir]").checked, false);
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/delete"), [{ id: "coder", remove_dir: false }]);
  await page.click('.bot-card[data-bot="coder"] .bot-delete');
  page.$("dialog [name=remove_dir]").check();
  await page.click(".bot-dialog-ok");
  assert.equal(bodies(page, "/app/bots/delete")[1].remove_dir, true);
});

test("the page says specialists keep to their own seats, with or without isolated environments", async () => {
  for (const clean_accounts of [[], botsView().clean_accounts]) {
    const page = await settings({ "/app/bots": botsView({ clean_accounts, bots: [] }) });
    assert.equal(page.$(".bot-new").disabled, false);
    assert.match(page.$(".bot-env-note").textContent, /每位员工只用自己的固定工位，与普通工位互不相通/);

    // Nothing to set up first: saving asks for no environment.
    await page.click(".bot-new");
    page.$("dialog [name=name]").type("Video Maker");
    page.$("dialog [name=description]").type("产品演示与剪辑");
    await page.click(".bot-dialog-ok");
    assert.equal(page.root.querySelectorAll(".s-alert").length, 0);

    await page.click(".bot-env-manage");
    assert.equal(page.context.location.hash, "apps");
  }
});

test("legacy unowned clean permissions stay off the page, and a missing seat or removed account is named", async () => {
  const page = await settings({
    "/app/bots": botsView({
      clean_accounts: [
        { id: "c1", provider: "claude", label: "干净 A", dir: "/a/c1", shares: null },
        { id: "c2", provider: "claude", label: "干净 B", dir: "/a/c2", shares: null },
      ],
      legacy_clean_permissions: [{
        account_id: "c1",
        account_label: "干净 A",
        provider: "claude",
        config_path: "/a/c1/settings.json",
        setting_key: "permissions.additionalDirectories",
        paths: ["/home/.agentnave-memory"],
        includes_memory_root: true,
        message: "独立环境「干净 A」（claude）的 /a/c1/settings.json 仍保留 permissions.additionalDirectories，未自动撤销。",
      }],
      bots: [
        bot("solo", "独立专家", { provider: null, account: null, model: null, persona_filename: "PERSONA.md" }),
        bot("legacy-gone", "旧员工", { account: "deleted-env" }),
        bot("backed", "有备选", { account: "work", effort: "high", fallbacks: [{ provider: "codex", model: "o3" }] }),
      ],
    }),
  });
  // Residual permissions are listed once, under General memory; the specialists page stays quiet.
  assert.equal(page.$(".bot-legacy-perm"), null);
  assert.doesNotMatch(page.root.textContent, /未自动撤销/);
  assert.match(page.$('.bot-card[data-bot="solo"] .bot-meta').textContent, /未设固定工位，暂时不能派活/);
  assert.match(page.$('.bot-card[data-bot="legacy-gone"] .bot-meta').textContent, /账号已移除/);
  const backed = page.$('.bot-card[data-bot="backed"] .bot-seat-summary');
  assert.match(backed.textContent, /Claude.*工作.*high · 1 个备选/);
  assert.match(backed.getAttribute("title"), /\nCodex/);
});

test("bots have no memory switch (ADR-0152)", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(page.$("dialog [name=memory]"), null);
  await page.click(".bot-dialog-ok");
  assert.equal("memory" in bodies(page, "/app/bots/save")[0], false);
});

test("the general memory page is read-only: the memory root and the L0 text, or an empty state", async () => {
  const page = await settings();
  assert.equal(page.$(".bot-general").hidden, false);
  assert.equal(page.$(".bot-memory-body").hidden, true);
  assert.equal(page.$(".bot-general code").textContent, "/home/.agentnave-memory");
  assert.match(page.$(".bot-l0 pre").textContent, /测试用户/);
  assert.equal(page.$(".bot-general textarea"), null);
  assert.equal(page.$(".bot-general button"), null);
  assert.deepEqual(page.posts().map((request) => request.path), []);
  await page.click('[data-target="reviewer"]');
  assert.equal(page.$(".bot-general").hidden, true);
  assert.equal(page.$(".bot-memory-body").hidden, false);
  const empty = await settings({ "/app/memory/l0": { root: "/home/.agentnave-memory", text: null } });
  assert.equal(empty.$(".bot-l0 pre"), null);
  assert.match(empty.$(".bot-l0").textContent, /暂无通用记忆/);
});

test("an edited profile is a draft until saved against the version it started from", async () => {
  const page = await settings();
  await page.click('[data-target="reviewer"]');
  page.$(".bot-profile").type("新档案");
  assert.equal(page.api.hasDrafts(), true);
  assert.equal(page.$(".bot-usage").textContent, "9 B / 4 KB");
  await page.click('[data-target="coder"]');
  await page.click('[data-target="_general"]');
  await page.click('[data-target="reviewer"]');
  assert.equal(page.$(".bot-profile").value, "新档案");
  await page.click(".bot-save-profile");
  assert.deepEqual(bodies(page, "/app/bots/memory/save-profile"), [{ bot: "reviewer", profile: "新档案", expected_profile_sha: "sha-1" }]);
  assert.equal(page.api.hasDrafts(), false);
});

test("a bot's facts are listed newest first and searched by recall", async () => {
  const page = await settings();
  await page.click('[data-target="reviewer"]');
  assert.deepEqual(page.root.querySelectorAll(".bot-fact").map((node) => node.textContent), ["2026-12-01事实一"]);
  page.$(".bot-recall").type("命中");
  await new Promise((resolve) => setTimeout(resolve, 250));
  await settle();
  assert.deepEqual(page.root.querySelectorAll(".bot-fact").map((node) => node.textContent), ["2026-12-02命中的事实"]);
});

test("import copies the export prompt and sends the paste for the bot alone, without a scope", async () => {
  const page = await settings();
  await page.click('[data-target="reviewer"]');
  await page.click(".bot-import");
  await page.click(".bot-copy-prompt");
  assert.deepEqual(page.copied, ["导出五类记忆"]);
  assert.equal(page.$("dialog [name=raw_text]").getAttribute("maxlength"), "100000");
  assert.equal(page.$("dialog [name=scope]"), null);
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  page.$("dialog [name=raw_text]").type("- 旧记忆");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/memory/import"), [{ bot: "reviewer", raw_text: "- 旧记忆" }]);
});

test("import runs on the specialist's own seat and is blocked until it has one", async () => {
  const page = await settings({
    "/app/bots": botsView({
      bots: [bot("solo", "独立员工", { provider: null, account: null, model: null }), bot("reviewer", "老王")],
    }),
  });
  await page.click('[data-target="solo"]');
  await page.click(".bot-import");
  assert.equal(page.$("dialog [name=seat]"), null);
  page.$("dialog [name=raw_text]").type("- 员工记忆");
  assert.equal(page.$(".bot-import-seat-note").hidden, false);
  assert.equal(page.$(".bot-dialog-ok").disabled, true);

  page.$("dialog [name=bot]").value = "reviewer";
  page.$("dialog [name=bot]").emit("change");
  assert.equal(page.$(".bot-import-seat-note").hidden, true);
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/memory/import"), [{ bot: "reviewer", raw_text: "- 员工记忆" }]);
});

test("retired steward memory is read-only and excluded from import targets", async () => {
  const withSteward = botsView();
  withSteward.bots.unshift(bot("steward", "总管"));
  const stewardMemory = {
    bot: "steward", profile: "只读旧档案", profile_sha: "sha-s", profile_bytes: 15, profile_limit_bytes: 4096,
    facts: [], export_prompt: "导出五类记忆", import_job: null,
  };
  const page = await settings({
    "/app/bots": withSteward,
    "/app/bots/memory?bot=steward": stewardMemory,
  });
  await page.click('[data-target="steward"]');
  assert.equal(page.$(".bot-profile").readOnly, true);
  assert.equal(page.$(".bot-profile").getAttribute("readonly"), "");
  assert.equal(page.$(".bot-save-profile").hidden, true);
  assert.equal(page.$(".bot-save-profile").disabled, true);
  page.$(".bot-profile").type("试图改写");
  assert.equal(page.api.hasDrafts(), false);
  await page.click(".bot-save-profile");
  assert.deepEqual(bodies(page, "/app/bots/memory/save-profile"), []);
  // Import remains available for ordinary bots, never offering steward.
  assert.equal(page.$(".bot-import").disabled, false);
  await page.click(".bot-import");
  assert.deepEqual(page.$("dialog [name=bot]").querySelectorAll("option").map((n) => n.getAttribute("value")), ["reviewer", "coder"]);
  assert.equal(page.$("dialog [name=bot]").value, "reviewer");

  // When only steward remains, import is disabled.
  const stewardOnly = { ...withSteward, bots: [withSteward.bots[0]] };
  const solo = await settings({
    "/app/bots": stewardOnly,
    "/app/bots/memory?bot=steward": stewardMemory,
  });
  await solo.click('[data-target="steward"]');
  assert.equal(solo.$(".bot-import").disabled, true);
});

test("a refused write shows the server's own words", async () => {
  const refuse = () => { throw { status: 403, error: "预览版只读" }; };
  const page = await settings({ "/app/bots/memory/save-profile": refuse, "/app/bots/delete": refuse });
  await page.click('[data-target="reviewer"]');
  page.$(".bot-profile").type("新档案");
  await page.click(".bot-save-profile");
  assert.equal(page.$(".bot-toast").textContent, "预览版只读");
  await page.click('.bot-card[data-bot="coder"] .bot-delete');
  await page.click(".bot-dialog-ok");
  assert.equal(page.$("dialog .upd-error").textContent, "预览版只读");
});

test("skills can be added from multiple libraries, relinked when missing, omitted when untouched, and cleared with []", async () => {
  let rootPickCount = 0;
  let filePickCount = 0;
  const page = await settings({
    "/app/bots": botsView({
      bots: [
        bot("editor", "视频制作师", {
          provider: null, account: null, model: null, description: "产品宣传视频与剪辑",
          skills: [
            { root: "/old-mac/skills", path: "video/edit/SKILL.md" },
            { root: "/local/skills", path: "audio/mix/SKILL.md" },
          ],
          skill_statuses: [
            { root: "/old-mac/skills", path: "video/edit/SKILL.md", ok: false, status: "missing_root", resolved_path: null, reason: "技能库目录不存在" },
            { root: "/local/skills", path: "audio/mix/SKILL.md", ok: true, status: "ok", resolved_path: "/local/skills/audio/mix/SKILL.md", reason: null },
          ],
        }),
      ],
    }),
    "/app/bots/skills/pick-root": () => ({ root: ++rootPickCount === 1 ? "/lib-two" : "/lib-three" }),
    "/app/bots/skills/pick-file": (body) => ({
      skills: [{
        root: body.root,
        path: ++filePickCount === 1 ? "design/cover/SKILL.md" : "design/motion/SKILL.md",
        ok: true,
        status: "ok",
        resolved_path: `${body.root}/design/SKILL.md`,
        reason: null,
      }],
      rejected: [],
    }),
    "/app/bots/skills/relink": (body) => ({
      cancelled: false,
      skill: {
        root: body.mode === "root" ? "/relinked/skills" : body.root,
        path: body.mode === "root" ? body.path : "audio/relinked/SKILL.md",
        ok: true,
        status: "ok",
        resolved_path: "/relinked/skills/video/edit/SKILL.md",
        reason: null,
      },
    }),
  });

  // Row shows clear name, responsibility, missing skill summary, and direct relink button.
  const row = page.$('.bot-card[data-bot="editor"]');
  assert.match(row.querySelector(".bot-name").textContent, /视频制作师/);
  assert.match(row.querySelector(".bot-desc").textContent, /产品宣传视频与剪辑/);
  assert.match(row.querySelector(".bot-skill-summary").textContent, /1\/2 项缺失/);
  assert.ok(row.querySelector(".bot-relink-open"));

  // Editing without touching skills omits `skills` from POST /app/bots/save.
  await page.click('.bot-card[data-bot="editor"] .bot-edit');
  assert.equal(page.document.body.querySelectorAll("dialog .bot-skill-item").length, 2);
  const legacy = page.$("dialog .bot-skill-info");
  assert.equal(legacy.getAttribute("tabindex"), "0");
  assert.equal(legacy.getAttribute("data-skill-path"), "/old-mac/skills/video/edit/SKILL.md");
  assert.match(legacy.textContent, /edit.*技能库目录不存在/);
  assert.doesNotMatch(legacy.textContent, /old-mac|SKILL.md/);
  page.$("dialog [name=name]").type("资深视频制作师");
  await page.click(".bot-dialog-ok");
  assert.equal("skills" in bodies(page, "/app/bots/save")[0], false);

  // Relink missing skill + toggle library skills -> submits updated skills array.
  const withLib = await settings({
    "/app/bots": botsView({
      bots: [bot("editor", "视频制作师", {
        description: "产品宣传视频与剪辑",
        skills: [
          { root: "/old/skills", path: "video/edit/SKILL.md" },
          { root: "/local/skills", path: "audio/mix/SKILL.md" },
        ],
        skill_statuses: [
          { root: "/old/skills", path: "video/edit/SKILL.md", ok: false, status: "missing_root", reason: "技能库目录缺失，请重新关联" },
          { root: "/local/skills", path: "audio/mix/SKILL.md", ok: true, status: "ok", resolved_path: "/local/skills/audio/mix/SKILL.md", reason: null },
        ],
      })],
    }),
    "/app/bots/library": {
      library: {
        version: 1,
        skills: [
          { id: "cover", name: "封面设计", description: "设计封面", root: "/lib-two", path: "design/cover/SKILL.md" },
          { id: "motion", name: "动效制作", description: "", root: "/lib-two", path: "design/motion/SKILL.md" },
        ],
        mcps: [],
        bot_mcps: {},
      },
      skill_statuses: [],
      configured_secret_keys: {},
      masked_keys: {},
      native_mcp_names: [],
      proposals: [],
    },
    "/app/bots/skills/relink": (body) => ({
      cancelled: false,
      skill: {
        root: body.mode === "root" ? "/relinked/skills" : body.root,
        path: body.mode === "root" ? body.path : "audio/relinked/SKILL.md",
        ok: true,
        status: "ok",
        resolved_path: "/relinked/skills/video/edit/SKILL.md",
        reason: null,
      },
    }),
  });
  await withLib.click('.bot-card[data-bot="editor"] .bot-relink-open');
  await withLib.click('dialog .bot-skill-item[data-skill-index="0"] .bot-skill-relink');
  assert.deepEqual(bodies(withLib, "/app/bots/skills/relink")[0], { mode: "root", path: "video/edit/SKILL.md" });
  withLib.$('dialog input[data-pick-skill="cover"]').check();
  withLib.$('dialog input[data-pick-skill="motion"]').check();
  await settle();
  await withLib.click(".bot-dialog-ok");
  assert.deepEqual(bodies(withLib, "/app/bots/save")[0].skills, [
    { root: "/relinked/skills", path: "video/edit/SKILL.md" },
    { root: "/local/skills", path: "audio/mix/SKILL.md" },
    { root: "/lib-two", path: "design/cover/SKILL.md" },
    { root: "/lib-two", path: "design/motion/SKILL.md" },
  ]);

  // Removing all skills sends explicit `skills: []` to clear.
  await page.click('.bot-card[data-bot="editor"] .bot-edit');
  await page.click('dialog .bot-skill-item[data-skill-index="0"] .bot-skill-remove');
  await page.click('dialog .bot-skill-item[data-skill-index="0"] .bot-skill-remove');
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save")[1].skills, []);
});

test("preview refusal on skill library folder scan surfaces the server error", async () => {
  const refuse = () => { throw { status: 403, error: "预览版只读" }; };
  const page = await settings({ "/app/bots/library/skills/scan-folder": refuse });
  await page.click('[data-library-tab="skills"]');
  await page.click(".bot-lib-scan-skills");
  assert.equal(page.$(".bot-toast").textContent, "预览版只读");
});

test("specialists library 3-tabs: proposals approve/reject, test connection, and bot MCP binding", async () => {
  let libState = {
    library: {
      version: 1,
      skills: [{ id: "cut", name: "剪辑技能", description: "剪辑", root: "/skills", path: "cut/SKILL.md" }],
      mcps: [{
        id: "chatcut", name: "ChatCut", description: "本地剪辑", command: "npx", args: ["-y", "@chatcut/mcp"],
        env: {}, secret_env_keys: ["CHATCUT_API_KEY"], cwd: null, source_host: "claude",
      }],
      bot_mcps: { reviewer: ["chatcut"] },
    },
    skill_statuses: [{ id: "cut", ok: true, status: "ok", resolved_path: "/skills/cut/SKILL.md", reason: null }],
    configured_secret_keys: { chatcut: ["CHATCUT_API_KEY"] },
    masked_keys: { chatcut: { CHATCUT_API_KEY: "sk-s…9999" } },
    native_mcp_names: ["chatcut"],
    proposals: [{
      id: "prop-1", proposal_sha256: "sha-prop-1", created_at: "2026-12-20T00:00:00Z", source_host: "claude",
      summary: "给老王加上 ChatCut", skills: [], mcps: [],
      bot_assignments: [{ bot: "coder", add_skills: ["cut"], remove_skills: [], add_mcps: ["chatcut"], remove_mcps: [] }],
    }],
  };
  const page = await settings({
    "/app/bots/library": () => libState,
    "/app/bots/library/proposals/confirm": () => { libState = { ...libState, proposals: [] }; return { ok: true }; },
    "/app/bots/library/proposals/reject": () => { libState = { ...libState, proposals: [] }; return { ok: true }; },
    "/app/bots/library/bot-mcps": () => ({ ok: true }),
    "/app/bots/library/mcps/test": () => ({ ok: true, tool_count: 12, tools: ["cut"], warning: null, error: null }),
  });

  const tab = () => page.$('[data-library-tab="specialists"]').textContent;
  assert.equal(tab(), "员工 · 1 条待确认");
  // Proposal card is visible at top and can be approved in one click.
  assert.ok(page.$('.bot-proposal-card[data-proposal-id="prop-1"]'));
  assert.match(page.$('.bot-card[data-bot="reviewer"] .bot-meta').textContent, /1 个 MCP · ChatCut/);
  await page.click(".bot-proposal-confirm");
  assert.deepEqual(bodies(page, "/app/bots/library/proposals/confirm"), [{ id: "prop-1", proposal_sha256: "sha-prop-1" }]);
  assert.equal(page.$(".bot-proposal-card"), null);

  assert.equal(tab(), "员工");
  // Edit specialist: toggle MCP checkbox and save -> posts /app/bots/library/bot-mcps.
  await page.click('.bot-card[data-bot="coder"] .bot-edit');
  page.$('dialog input[data-pick-mcp="chatcut"]').check();
  await settle();
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/library/bot-mcps"), [{ bot_id: "coder", mcp_ids: ["chatcut"] }]);

  // Switch to MCP tab: masked key & native hint shown, test connection works.
  await page.click('[data-library-tab="mcps"]');
  assert.match(page.$('.bot-lib-mcp-row[data-lib-mcp="chatcut"]').textContent, /默认账号已自带/);
  assert.match(page.$('.bot-lib-mcp-row[data-lib-mcp="chatcut"]').textContent, /sk-s…9999/);
  await page.click(".bot-lib-mcp-test");
  assert.deepEqual(bodies(page, "/app/bots/library/mcps/test"), [{ id: "chatcut" }]);
  assert.match(page.$('.bot-lib-mcp-row[data-lib-mcp="chatcut"]').textContent, /已连接 · 12 个工具/);

});

test("a proposal shows a new specialist whole, each skill once with what it does, and is confirmed once", async () => {
    // A proposal that updates a shared MCP while only removing it from a specialist must STILL
    // display the updated MCP command & update badge (F-01 / V-01).
    let updateRemovedState = {
      library: {
        version: 1,
        skills: [],
        mcps: [{ id: "report", name: "报告服务", description: "旧说明", command: "/bin/old-report", args: [], env: {}, secret_env_keys: [] }],
        bot_mcps: { coder: ["report"], reviewer: ["report"] },
      },
      skill_statuses: [], configured_secret_keys: {}, masked_keys: {}, native_mcp_names: [],
      proposals: [{
        id: "prop-upd-rm", proposal_sha256: "sha-upd-rm", created_at: "2026-12-25T00:00:00Z", source_host: "claude",
        summary: "更新报告服务并从 coder 解绑",
        skills: [],
        mcps: [{ id: "report", name: "报告服务", description: "新说明", command: "/bin/new-report", args: ["--flag"], env: {}, secret_env_keys: [] }],
        bot_assignments: [{ bot: "coder", add_skills: [], remove_skills: [], add_mcps: [], remove_mcps: ["report"] }],
        new_bots: [],
      }],
    };
    const updatePage = await settings({ "/app/bots/library": () => updateRemovedState });
    const updateCard = updatePage.$(".bot-proposal-card").textContent;
    assert.match(updateCard, /移除：报告服务/);
    assert.match(updateCard, /更新库中已有项/);
    assert.match(updateCard, /\/bin\/new-report --flag/);

    let libState = {
      library: {
        version: 1,
        skills: [{ id: "old", name: "旧技能", description: "旧说明", root: "/old", path: "old/SKILL.md" }],
        mcps: [], bot_mcps: {},
      },
      skill_statuses: [], configured_secret_keys: {}, masked_keys: {}, native_mcp_names: [],
      proposals: [{
        id: "prop-new", proposal_sha256: "sha-prop-new", created_at: "2026-12-25T00:00:00Z", source_host: "claude", summary: "新建视频制作师",
        skills: [
          { id: "cut", name: "chatcut-cut", description: "粗剪和精剪", root: "/skills", path: "cut/SKILL.md" },
          { id: "old", name: "旧技能", description: "新说明", root: "/skills", path: "old/SKILL.md" },
          { id: "spare", name: "备用", description: "", root: "/skills", path: "spare/SKILL.md" },
        ],
        mcps: [{ id: "chatcut", name: "ChatCut", description: "操作剪辑工程", command: "/bin/chatcut", args: ["--stdio"], env: {}, secret_env_keys: [] }],
        bot_assignments: [
          { bot: "video-maker", add_skills: ["cut", "old"], remove_skills: [], add_mcps: ["chatcut"], remove_mcps: [] },
          { bot: "coder", add_skills: [], remove_skills: ["old"], add_mcps: [], remove_mcps: [] },
        ],
        new_bots: [{
          id: "video-maker", name: "视频制作师", description: "做宣传片", persona: "先交脚本", provider: "claude", account: "work",
          model: "haiku", effort: "high", fallbacks: [{ provider: "claude", account: "c1", model: "opus", effort: "high" }],
        }],
      }],
    };
    const updatedMembers = {
      version: 1,
      clis: { claude: { models: { opus: {}, sonnet: {}, haiku: {} } } },
      modes: { task: { claude: { models: ["opus"] } }, discussion: {} },
    };
    const page = await settings({
      "/app/bots/library": () => libState,
      "/app/bots/library/proposals/confirm": () => {
        libState = { ...libState, proposals: [] };
        return { ok: true, members_document: updatedMembers, failures: [{ error: "规则同步失败" }] };
      },
    });
    const maker = page.$('[data-proposal-bot="video-maker"]');
    assert.match(maker.textContent, /新员工：视频制作师/);
    assert.match(maker.textContent, /工作.*high/);
    assert.match(maker.textContent, /备选 1.*干净 Claude/);
    assert.match(maker.textContent, /先交脚本/);
    const items = maker.querySelectorAll('[data-kind="skills"] .bot-proposal-item');
    assert.equal(items.length, 2);
    assert.match(items[0].textContent, /chatcut-cut.*粗剪和精剪/);
    assert.equal(items[0].getAttribute("title"), "/skills/cut/SKILL.md");
    assert.match(items[1].textContent, /更新库中已有项.*新说明/);
    // What will run on this machine stays in view.
    assert.match(maker.querySelector('[data-kind="mcps"]').textContent, /操作剪辑工程.*\/bin\/chatcut --stdio/);
    const card = page.$(".bot-proposal-card").textContent;
    assert.equal(card.split("chatcut-cut").length, 2);
    assert.match(page.$('[data-proposal-bot="coder"]').textContent, /小码.*移除：旧技能/);
    assert.match(card, /只加入库.*备用/);

    await page.click(".bot-proposal-confirm");
    // No pre-confirm POST /app/members write (V-04); confirm sends proposal_sha256 (E-01).
    assert.deepEqual(bodies(page, "/app/members"), []);
    assert.deepEqual(bodies(page, "/app/bots/library/proposals/confirm"), [{ id: "prop-new", proposal_sha256: "sha-prop-new" }]);
    assert.deepEqual(JSON.parse(page.context.AN.settings.savedSnapshot), updatedMembers);
    assert.equal(page.$(".bot-toast").textContent, "规则同步失败");
});

test("switching tab during async MCP test does not overwrite active tab, and failed bot-mcps still reloads saved bot", async () => {
  let resolveTest;
  const page = await settings({
    "/app/bots/library": {
      library: {
        version: 1,
        skills: [{ id: "cut", name: "剪辑技能", description: "", root: "/skills", path: "cut/SKILL.md" }],
        mcps: [{ id: "chatcut", name: "ChatCut", description: "", command: "npx", args: [], env: {}, secret_env_keys: [], cwd: null, source_host: null }],
        bot_mcps: {},
      },
      skill_statuses: [], configured_secret_keys: {}, masked_keys: {}, native_mcp_names: [], proposals: [],
    },
    "/app/bots/library/mcps/test": () => new Promise((resolve) => { resolveTest = resolve; }),
    "/app/bots/save": { ok: true, bot: { id: "new-bot-2" } },
    "/app/bots/library/bot-mcps": () => { throw { status: 409, error: "MCP 已删除" }; },
  });

  // Start async MCP test, then immediately switch to Skills tab; resolving test must keep Skills tab intact.
  await page.click('[data-library-tab="mcps"]');
  await page.click(".bot-lib-mcp-test");
  await page.click('[data-library-tab="skills"]');
  resolveTest({ ok: true, tool_count: 2, tools: ["a", "b"], warning: null, error: null });
  await settle();
  assert.ok(page.$(".bot-lib-skill-row"));
  assert.equal(page.$(".bot-lib-mcp-row"), null);

  // Saving a new bot when bot-mcps fails still closes dialog, reloads, and shows toast warning.
  await page.click('[data-library-tab="specialists"]');
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("New Bot");
  page.$("dialog [name=description]").type("desc");
  page.$('dialog input[data-pick-mcp="chatcut"]').check();
  await settle();
  await page.click(".bot-dialog-ok");
  assert.equal(page.$("dialog"), null);
  assert.equal(bodies(page, "/app/bots/library/bot-mcps")[0].bot_id, "new-bot-2");
  assert.match(page.$(".bot-toast").textContent, /MCP 绑定失败/);
});

test("a failed import is shown on the bot's page and dismissed by its bot, and deleting warns when the folder is kept", async () => {
  const page = await settings({
    "/app/bots/memory": {
      bot: "reviewer", profile: "档案", profile_sha: "sha-1", profile_bytes: 6, profile_limit_bytes: 4096, facts: [], export_prompt: "导出五类记忆",
      import_job: { bot: "reviewer", invocation_id: "inv-import", status: "failed", error: "导入失败" },
    },
  });
  await page.click('[data-target="reviewer"]');
  assert.match(page.$(".bot-jobs").textContent, /导入失败/);
  await page.click(".bot-import-dismiss");
  assert.deepEqual(bodies(page, "/app/bots/memory/dismiss-import"), [{ bot: "reviewer" }]);
  await page.click(".bot-delete");
  page.$("dialog.bot-dialog input[name=remove_dir]").check();
  await page.click("dialog.bot-dialog .bot-dialog-ok");
  assert.match(page.$(".bot-toast").textContent, /已保留/);
});

test("phase 6 onboarding path: fresh install hides technical fields, routes straight to installed client, and stops re-nagging after skip", async () => {
  let savedBots = [];
  const page = await settings({
    "/app/bots": () => botsView({ bots_version: 1, clean_accounts: [], bots: savedBots }),
    "/app/bots/save": (body) => {
      savedBots = [...savedBots, {
        id: body.id, name: body.name || body.id, description: body.description,
        provider: null, account: null, model: null, effort: null,
        dir: `/home/.agentnave-bots/${body.id}`, persona_filename: "PERSONA.md",
        persona_text: body.persona_text || "", dir_exists: true,
      }];
      return { ok: true };
    },
  });
  // Fresh install (no bots.json -> bots_version: 1, bots: []) must not warn about old format.
  assert.equal(page.$(".bot-upgrade-note"), null);
  await page.click(".bot-new");
  assert.equal(page.$("dialog .bot-upgrade-note"), null);
  await page.click("dialog .upd-row button");

  // Empty state has no duplicate primary button next to the header button.
  assert.equal(page.$(".bot-empty-new"), null);

  // Create first specialist using only a Chinese name & responsibility; the folder stays in Advanced.
  await page.click(".bot-new");
  const advanced = page.$("dialog details.bot-form-advanced");
  assert.ok(advanced);
  assert.equal(advanced.hasAttribute("open"), false);
  assert.ok(advanced.querySelector("[name=id]"));
  assert.ok(advanced.querySelector("[name=dir]"));

  // Typing only responsibility without a name surfaces a visible required-name hint.
  page.$("dialog [name=description]").type("剪辑演示视频");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.$("dialog .bot-name-error").hidden, false);

  page.$("dialog [name=name]").type("视频剪辑师");
  assert.equal(page.$("dialog [name=id]").value, "specialist");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  assert.equal(page.$("dialog .bot-id-error").hidden, true);
  assert.equal(page.$("dialog .bot-name-error").hidden, true);

  page.$("dialog [name=id]").type("steward");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.$("dialog .bot-id-error").hidden, false);
  page.$("dialog [name=id]").type("video-editor");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  assert.equal(page.$("dialog .bot-id-error").hidden, true);

  await page.click(".bot-dialog-ok");
  // Specialist card hides the raw ID tag and says it still needs a seat.
  assert.equal(page.$('.bot-card[data-bot="video-editor"] .bot-id-tag'), null);
  assert.match(page.$('.bot-card[data-bot="video-editor"] .bot-meta').textContent, /未设固定工位/);

  await page.click(".bot-new");
  page.$("dialog [name=name]").type("文档编辑");
  page.$("dialog [name=id]").type("doc-editor");
  page.$("dialog [name=description]").type("润色文档");
  await page.click(".bot-dialog-ok");
  assert.equal(savedBots.length, 2);
});

test("a seat saved before the form could edit it stays as it was", async () => {
  let savedBots = [bot("legacy-rev", "老王")];
  const page = await settings({
    "/app/bots": () => botsView({
      clean_accounts: [{ id: "c1", provider: "claude", label: "干净 Claude", dir: "/a/c1", shares: null }],
      bots: savedBots,
    }),
    "/app/bots/save": (body) => {
      if (!body.original_id) {
        savedBots = [...savedBots, {
          id: body.id, name: body.name || body.id, description: body.description,
          provider: null, account: null, model: null, effort: null,
          dir: `/home/.agentnave-bots/${body.id}`, persona_filename: "PERSONA.md",
          persona_text: body.persona_text || "", dir_exists: true,
        }];
      }
      return { ok: true };
    },
  });

  assert.match(page.$('.bot-card[data-bot="legacy-rev"] .bot-meta').textContent, /Claude.*干净 Claude/);

  await page.click('.bot-card[data-bot="legacy-rev"] .bot-edit');
  assert.equal(page.$("dialog details.bot-form-advanced").hasAttribute("open"), false);
  assert.equal(shown(page, "cli"), "claude@c1");
  await page.click(".bot-dialog-ok");
  assert.equal("provider" in bodies(page, "/app/bots/save")[0], false);

  await page.click(".bot-new");
  page.$("dialog [name=name]").type("测试助手");
  page.$("dialog [name=id]").type("tester");
  page.$("dialog [name=description]").type("写回归测试");
  await page.click(".bot-dialog-ok");
  assert.equal(savedBots.length, 2);
});

test("phase 6 specialist root upgrade notice and migration block do not duplicate alerts", async () => {
  let state = botsView({
    bots_version: 2,
    bots_migration: null,
    bots: [bot("designer", "设计师", {
      provider: null, account: null, model: null,
      skills: [{ root: "/skills", path: "ui/SKILL.md" }],
      skill_statuses: [{ root: "/skills", path: "ui/SKILL.md", ok: false, status: "missing_file", reason: "文件缺失" }],
    })],
  });
  const page = await settings({ "/app/bots": () => state });

  // Old format (< v3) keeps the page quiet and controls usable, also after re-entering.
  await page.api.load();
  assert.equal(page.$(".bot-upgrade-note"), null);
  assert.equal(page.$(".bot-migration-alert"), null);
  assert.equal(page.$(".bot-new").disabled, false);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-edit').disabled, false);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-relink-open').disabled, false);

  // The forms that save, and so may upgrade, say it next to Save; deleting does not.
  for (const opener of [".bot-new", '.bot-card[data-bot="designer"] .bot-edit']) {
    await page.click(opener);
    assert.match(page.$("dialog .bot-upgrade-note").textContent, /旧版应用不能再写入员工经验/);
    await page.click("dialog .upd-row button");
  }
  await page.click('.bot-card[data-bot="designer"] .bot-delete');
  assert.equal(page.$("dialog .bot-upgrade-note"), null);
  await page.click("dialog .upd-row button");

  // Active migration stays on the page and disables all write controls including memory profile/import.
  state = { ...state, bots_migration: "专业员工根目录正在迁移，暂不可修改" };
  await page.api.load();
  await page.click('[data-target="designer"]');
  assert.equal(page.$(".bot-upgrade-note"), null);
  assert.match(page.$(".bot-migration-alert").textContent, /正在迁移/);
  assert.equal(page.$(".bot-new").disabled, true);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-edit').disabled, true);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-delete').disabled, true);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-relink-open').disabled, true);
  assert.equal(page.$(".bot-profile").readOnly, true);
  assert.equal(page.$(".bot-save-profile").disabled, true);
  assert.equal(page.$(".bot-import").disabled, true);
});

test("old-format and permission notices never stand on the specialists page, and v3 forms say nothing", async () => {
  const legacy_clean_permissions = [{ account_id: "c1", message: "仍保留目录权限，未自动撤销。" }];
  for (const [bots_version, bots] of [[1, [bot("steward", "总管")]], [1, [bot("reviewer", "老王")]], [2, [bot("reviewer", "老王")]], [3, [bot("steward", "总管")]]]) {
    const page = await settings({ "/app/bots": botsView({ bots_version, bots, legacy_clean_permissions }) });
    for (let visit = 0; visit < 2; visit += 1) {
      assert.equal(page.root.querySelectorAll(".s-alert.is-warn").length, 0, `v${bots_version}`);
      await page.api.load();
    }
    await page.click(".bot-new");
    assert.equal(Boolean(page.$("dialog .bot-upgrade-note")), bots_version < 3, `v${bots_version}`);
  }
  const broken = await settings({ "/app/bots": botsView({ bots_error: "bots.json 损坏", bots: [] }) });
  assert.match(broken.$(".s-alert.is-bad").textContent, /损坏/);
});

test("with general memory off the specialists page has no general memory tab", async () => {
  const routes = { "/app/memory/l0": { root: "/m", text: "通用正文" }, "/app/bots/memory": { profile: "档案", profile_sha: "x", facts: [] } };
  const page = await settings(routes);
  assert.ok(page.$('[data-target="_general"]'));
  page.context.AN.extensions = () => ({ memory_dream: false, specialists: true });
  await page.api.load();
  await settle();
  assert.equal(page.$('[data-target="_general"]'), null);
  assert.equal(page.$('[data-target="reviewer"]').getAttribute("aria-selected"), "true");
  assert.equal(page.$(".bot-general").hidden, true);
  assert.ok(page.$(".bot-methods"));
});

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

// ---------------------------------------------------------------- settings
async function settings(routes = {}) {
  const page = createPage({
    "/app/bots": botsView(),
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

test("bots are listed, and a new one is saved with the ID that follows its name without requiring CLI/account/model", async () => {
  const page = await settings();
  assert.equal(page.root.querySelectorAll(".bot-card").length, 2); // no steward setup card any more
  assert.equal(page.root.querySelector(".bot-desc").textContent, "简介");
  await page.click(".bot-new");
  assert.equal(page.$("dialog [name=provider]"), null);
  assert.equal(page.$("dialog [name=account]"), null);
  assert.equal(page.$("dialog [name=model]"), null);
  page.$("dialog [name=name]").type("Doc Writer");
  assert.equal(page.$("dialog [name=id]").value, "doc-writer");
  assert.equal(page.$("dialog [name=dir]").value, "/home/.agentnave-bots/doc-writer");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.api.hasDrafts(), true);
  page.$("dialog [name=description]").type("写文档");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save"), [{
    id: "doc-writer", description: "写文档", persona_text: "", name: "Doc Writer",
  }]);
  assert.equal(page.posts("/app/bots/save")[0].action, "1");
  assert.equal(page.api.hasDrafts(), false);
});

test("editing a bot locks its stable ID, allows renaming display name, and keeps hidden settings", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  assert.equal(page.$("dialog [name=id]").getAttribute("readonly"), "");
  assert.match(page.$("dialog [name=legacy_source]").value, /Claude/);
  page.$("dialog [name=name]").type("资深老王");
  await page.click(".bot-dialog-ok");
  const [body] = bodies(page, "/app/bots/save");
  assert.equal(body.original_id, "reviewer");
  assert.equal(body.id, "reviewer");
  assert.equal(body.name, "资深老王");
  assert.equal("provider" in body, false);
  assert.equal("account" in body, false);
  assert.equal("model" in body, false);
  assert.equal(body.profile_limit_bytes, 8192);
  assert.deepEqual(body.references, ["/notes.md"]);
});

test("the steward, team rosters, rooms, chats and tuning terminals are no longer made here (ADR-0153)", async () => {
  const page = await settings({ "/app/bots": botsView({
    steward_enabled: false,
    bots: [bot("steward", "总管"), bot("reviewer", "老王", { team: [{ kind: "bot", id: "coder" }] }), bot("coder", "小码")],
    rooms: [
      { id: "dm-steward", kind: "direct", title: "总管", bots: ["steward"], lead_bot: null, cwd: null, conversation_id: "c-s" },
      { id: "squad", kind: "group", title: "小队", bots: ["reviewer", "ghost"], lead_bot: "reviewer", cwd: null, conversation_id: null },
    ],
  }) });
  for (const gone of [".bot-steward-switch", ".bot-steward-setup", ".bot-room-new", ".bot-chat", ".bot-terminal", ".bot-room-edit", ".bot-room-delete"])
    assert.equal(page.$(gone), null, gone);
  // The steward stays listed for its history and assets, read-only, its memory still open.
  const steward = page.$('.bot-card[data-bot="steward"]');
  assert.match(steward.textContent, /只读/);
  assert.equal(steward.querySelector(".bot-edit"), null);
  assert.equal(steward.querySelector(".bot-delete"), null);
  assert.ok(steward.querySelector(".bot-open-memory"));
  assert.ok(page.$('[data-target="steward"]'));
  // Every old room is listed, the steward's although its switch was off, a deleted member by id.
  assert.deepEqual(page.root.querySelectorAll(".bot-room-row").map((node) => node.getAttribute("data-room")), ["dm-steward", "squad"]);
  assert.match(page.$('.bot-room-row[data-room="squad"]').textContent, /老王、ghost/);
  await page.click('.bot-room-row[data-room="dm-steward"] .bot-room-open');
  assert.equal(page.context.location.href, "/chat/?botRoom=dm-steward");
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

test("without a clean account specialists can still be created and a skippable setup prompt appears", async () => {
  const page = await settings({ "/app/bots": botsView({ clean_accounts: [], bots: [] }) });
  assert.equal(page.$(".bot-new").disabled, false);
  assert.equal(page.$(".bot-clean-entry").hidden, false);
  assert.match(page.$(".bot-env-status").textContent, /尚未配置/);

  await page.click(".bot-new");
  page.$("dialog [name=name]").type("Video Maker");
  page.$("dialog [name=description]").type("产品演示与剪辑");
  await page.click(".bot-dialog-ok");
  assert.equal(page.$(".bot-env-prompt").hidden, false);
  assert.match(page.$(".bot-env-prompt").textContent, /已登记不代表已登录/);

  await page.click(".bot-env-skip");
  assert.equal(page.$(".bot-env-prompt").hidden, true);

  await page.click(".bot-clean-entry");
  assert.equal(page.context.location.hash, "members");
});

test("environment status flags same-source ambiguity and legacy unowned clean permissions are warned", async () => {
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
      ],
    }),
  });
  assert.match(page.$(".bot-env-status").textContent, /已登记不代表已登录/);
  assert.match(page.$(".bot-env-status").textContent, /同源存在多个独立环境/);
  assert.match(page.$(".bot-legacy-perm").textContent, /未自动撤销/);
  assert.match(page.$('.bot-card[data-bot="solo"] .bot-meta').textContent, /独立身份/);
  assert.match(page.$('.bot-card[data-bot="legacy-gone"] .bot-meta').textContent, /原环境已移除/);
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

test("import lets unbound specialists pick a configured seat and blocks when none exist", async () => {
  const page = await settings({
    "/app/bots": botsView({
      import_seats: [{ id: "impl-codex", label: "主力实现 (impl-codex)", provider: "codex", model: "o3" }],
      bots: [
        bot("solo", "独立员工", { provider: null, account: null, model: null }),
        bot("reviewer", "老王"),
      ],
    }),
  });
  await page.click('[data-target="solo"]');
  await page.click(".bot-import");
  assert.equal(page.$("dialog [name=seat]").value, "impl-codex");
  page.$("dialog [name=raw_text]").type("- 独立员工记忆");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/memory/import"), [
    { bot: "solo", raw_text: "- 独立员工记忆", seat: "impl-codex" },
  ]);

  // Without any local seat configured, importing for an unbound specialist explains and disables submit.
  const noSeats = await settings({
    "/app/bots": botsView({
      import_seats: [],
      bots: [bot("solo", "独立员工", { provider: null, account: null, model: null })],
    }),
  });
  await noSeats.click('[data-target="solo"]');
  await noSeats.click(".bot-import");
  noSeats.$("dialog [name=raw_text]").type("- 独立员工记忆");
  assert.equal(noSeats.$(".bot-import-seat-note").hidden, false);
  assert.equal(noSeats.$(".bot-dialog-ok").disabled, true);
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
  page.$("dialog [name=name]").type("资深视频制作师");
  await page.click(".bot-dialog-ok");
  assert.equal("skills" in bodies(page, "/app/bots/save")[0], false);

  // Relink missing skill + add from another library + add another from same library -> submits updated skills array.
  await page.click('.bot-card[data-bot="editor"] .bot-relink-open');
  await page.click('dialog .bot-skill-item[data-skill-index="0"] .bot-skill-relink');
  assert.deepEqual(bodies(page, "/app/bots/skills/relink")[0], { mode: "root", path: "video/edit/SKILL.md" });
  await page.click("dialog .bot-skill-add");
  await page.click("dialog .bot-skill-add-same");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save")[1].skills, [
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
  assert.deepEqual(bodies(page, "/app/bots/save")[2].skills, []);
});

test("preview refusal on skill picker surfaces the server error inside the dialog", async () => {
  const refuse = () => { throw { status: 403, error: "预览版只读" }; };
  const page = await settings({ "/app/bots/skills/pick-root": refuse });
  await page.click(".bot-new");
  await page.click("dialog .bot-skill-add");
  assert.equal(page.$("dialog .upd-error").textContent, "预览版只读");
});

// ---------------------------------------------------------------- the office drawer
async function office(view = botsView(), routes = {}) {
  const drawn = [];
  const page = createPage({ "/app/bots": view, ...routes }, { history: { replaceState() {} } });
  page.add("div", { id: "app" });
  for (const id of ["bot-room-bar", "bot-approval-dock", "bot-composer"]) page.add("div", { id, hidden: "" });
  page.context.drawn = drawn;
  page.run(`
    const node = () => document.createElement("div");
    const el = Object.fromEntries(["app", "drawer", "office", "head", "blank", "ticker", "convToggle", "drAll", "drIco", "drTitle", "drSub", "tl", "inner", "jump"].map((key) => [key, node()]));
    const state = { selected: "botroom-squad", nodes: new Map(), seenIds: new Set(), expanded: new Set() };
    const overlay = { matches: false };
    const went = [];
    const go = (path) => went.push(path);
    const nearBottom = () => true;
    const threaded = (list) => list;
    const contextOf = (chat) => ({ c: chat });
    const renderConversationMessages = (shown) => drawn.push(shown);
  `);
  page.load("chat-bot-rooms.js");
  page.run("globalThis.rooms = ChatBotRooms");
  const rooms = page.context.rooms;
  const poll = async (id = "squad") => {
    await rooms.refresh();
    await rooms.show(id);
    await settle();
  };
  await poll();
  const $ = (selector) => page.document.body.querySelector(selector);
  const all = (selector) => page.document.body.querySelectorAll(selector);
  return { ...page, rooms, drawn, poll, $, all };
}

test("an old room is read-only: no composer, approvals or runtime, only a note pointing at the host", async () => {
  const page = await office();
  for (const gone of [".bot-input", ".bot-send", ".bot-stop", ".bot-prompt", ".bot-mention"]) assert.equal(page.$(gone), null, gone);
  assert.equal(page.document.getElementById("bot-composer").hidden, false);
  assert.match(page.$(".bot-readonly").textContent, /宿主/);
  assert.equal(page.document.getElementById("bot-approval-dock").hidden, true);
  assert.deepEqual(page.all(".bot-member").map((node) => node.getAttribute("data-bot")), ["reviewer", "coder"]);
  assert.equal(page.all("button.bot-member").length, 0);
  assert.equal(page.posts().length, 0);
});

test("rooms with the steward or deleted members stay listed and readable, whatever the old switch said", async () => {
  const view = botsView({
    steward_enabled: false,
    rooms: [
      { id: "dm-steward", kind: "direct", title: "总管", bots: ["steward"], lead_bot: null, cwd: null, conversation_id: null },
      { id: "squad", kind: "group", title: "小队", bots: ["reviewer", "ghost"], lead_bot: "reviewer", cwd: null, conversation_id: null },
    ],
  });
  const page = await office(view);
  const [, ...items] = page.rooms.nodes("");
  assert.equal(items.length, 2);
  await page.poll("dm-steward");
  assert.equal(page.run("el.drTitle.textContent"), "总管");
  await page.poll("squad");
  const ghost = page.$('.bot-member[data-bot="ghost"]');
  assert.equal(ghost.getAttribute("data-gone"), "1");
  assert.match(ghost.textContent, /ghost/);
  assert.equal(page.rooms.nodes("ghost").length, 2);
});

test("a room's messages come from its workspace, without skipped seats, signed by bot name", async () => {
  const say = (id, kind, extra) => ({ id, kind, conversation: "conv-1", text: id, ...extra });
  const chat = {
    rooms: [{ id: "conv-1", seats: [{ seat: "reviewer", desk: "d1", bot: "reviewer" }] }],
    messages: [
      say("ask", "prompt", { speaker: { role: "manager" } }),
      say("answer", "reply", { desk: "d1", speaker: { role: "member" } }),
      say("[PASS]", "reply", { desk: "d1" }),
      say("quiet", "reply", { desk: "d1", skipped: true }),
      say("tool", "approval", { desk: "d1" }),
      say("other", "reply", { conversation: "conv-2" }),
    ],
  };
  const view = botsView();
  view.rooms[0].conversation_id = "conv-1";
  const page = await office(view, {
    "/app/chats/s-1/focus/conv-1": chat,
    "/app/chats/s-1": { conversations: [{ id: "conv-1" }] },
  });
  assert.equal(page.rooms.agents([{ group: "s-1", host: "bot-room" }, { group: "s-2", host: "claude" }]).length, 1);
  await page.poll();
  const shown = plain(page.drawn.at(-1));
  assert.deepEqual(shown.map((m) => [m.id, m.speaker?.role, m.bot_name]), [["ask", "user", undefined], ["answer", "member", "老王"]]);
});

test("every segment of an old room stays readable: the newest first, an earlier one picked", async () => {
  const say = (conversation, text) => ({ id: `${conversation}:${text}`, kind: "prompt", conversation, text, speaker: { role: "manager" } });
  const chat = (conversation, text) => ({ rooms: [{ id: conversation, seats: [] }], messages: [say(conversation, text)] });
  const view = botsView();
  Object.assign(view.rooms[0], { conversation_id: "c-3", conversations: ["c-3", "c-2", "c-1"] });
  view.rooms.push({ id: "gone", kind: "direct", title: "gone", bots: ["ghost"], removed: true, conversation_id: "c-0", conversations: ["c-0"] });
  const page = await office(view, {
    "/app/chats/s-1": { conversations: [{ id: "c-3" }, { id: "c-2" }, { id: "c-1" }, { id: "c-0" }] },
    "/app/chats/s-1/focus/c-3": chat("c-3", "重置后"),
    "/app/chats/s-1/focus/c-1": chat("c-1", "最早一段"),
    "/app/chats/s-1/focus/c-0": chat("c-0", "被删房间"),
  });
  page.rooms.agents([{ group: "s-1", host: "bot-room" }]);
  await page.poll();
  const text = () => plain(page.drawn.at(-1)).map((m) => m.text);
  assert.deepEqual(text(), ["重置后"]);
  const pick = page.$(".bot-segment");
  assert.deepEqual(pick.querySelectorAll("option").map((node) => [node.getAttribute("value"), node.textContent]),
    [["c-1", "第 1 段"], ["c-2", "第 2 段"], ["c-3", "第 3 段（最新）"]]);
  pick.value = "c-1";
  pick.emit("change");
  await settle();
  assert.deepEqual(text(), ["最早一段"]);
  await page.poll(); // a poll keeps the segment picked
  assert.deepEqual(text(), ["最早一段"]);
  // A room an old version deleted is still listed and read, its title saying so.
  await page.poll("gone");
  assert.match(page.run("el.drTitle.textContent"), /gone · 房间已删除/);
  assert.equal(page.$(".bot-segment"), null);
  assert.deepEqual(text(), ["被删房间"]);
  assert.equal(page.posts().length, 0);
});

test("switching segments quickly ignores stale async responses from an earlier segment", async () => {
  const say = (conversation, text) => ({ id: `${conversation}:${text}`, kind: "prompt", conversation, text, speaker: { role: "manager" } });
  const chat = (conversation, text) => ({ rooms: [{ id: conversation, seats: [] }], messages: [say(conversation, text)] });
  const view = botsView();
  Object.assign(view.rooms[0], { conversation_id: "c-3", conversations: ["c-3", "c-2", "c-1"] });
  let releaseOld;
  const page = await office(view, {
    "/app/chats/s-1": { conversations: [{ id: "c-3" }, { id: "c-2" }, { id: "c-1" }] },
    "/app/chats/s-1/focus/c-3": chat("c-3", "最新段"),
    "/app/chats/s-1/focus/c-1": () => new Promise((resolve) => { releaseOld = () => resolve(chat("c-1", "慢返回旧段")); }),
    "/app/chats/s-1/focus/c-2": chat("c-2", "目标段"),
  });
  page.rooms.agents([{ group: "s-1", host: "bot-room" }]);
  await page.poll();
  const text = () => plain(page.drawn.at(-1)).map((m) => m.text);
  assert.deepEqual(text(), ["最新段"]);
  const pick = page.$(".bot-segment");
  pick.value = "c-1";
  pick.emit("change");
  await settle();
  pick.value = "c-2";
  pick.emit("change");
  await settle();
  assert.deepEqual(text(), ["目标段"]);
  releaseOld();
  await settle();
  assert.deepEqual(text(), ["目标段"]);
});

test("the sidebar lists old rooms read-only and opens them", async () => {
  const page = await office();
  const [head, item] = page.rooms.nodes("");
  assert.match(head.textContent, /只读/);
  assert.equal(head.querySelector(".bot-rooms-add"), null);
  assert.equal(item.querySelector(".bot-running"), null);
  item.click();
  assert.deepEqual(plain(page.run("went")), ["/chat/?botRoom=squad"]);
  assert.equal(page.rooms.nodes("没有这个").length, 0);
});

test("a steward's proposal card is shown as it was, with no create, edit or ignore", async () => {
  const view = botsView({ created_offers: { "o-made": "reviewer", "o-gone": "nobody" } });
  const page = await office(view);
  const card = (offer_id) => {
    const rec = { md: page.document.createElement("div") };
    page.rooms.renderOfferCard(rec, { bot_offer: { offer_id, id: "doc", name: "文档员", description: "写文档", persona: "# 人设" } });
    return rec.md;
  };
  assert.equal(card("o-open").querySelector(".bot-offer-card").getAttribute("data-status"), "closed");
  assert.equal(card("o-made").querySelector(".bot-offer-card").getAttribute("data-status"), "created");
  assert.equal(card("o-gone").querySelector(".bot-offer-card").getAttribute("data-status"), "deleted");
  assert.equal(card("o-open").querySelector("button"), null);
  assert.equal(page.posts().length, 0);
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
  const jumped = [];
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

  // Wire installed clean-capable clients and direct jump hook (as in full Settings page).
  page.context.AN.settings.cleanProviders = ["claude", "codex"];
  page.context.AN.settings.detected = { claude: { installed: true }, codex: { installed: true } };
  page.context.AN.settings.openClientEnvironment = (provider) => jumped.push(provider);

  // Empty state has no duplicate primary button next to the header button.
  assert.equal(page.$(".bot-empty-new"), null);

  // Create first specialist using only a Chinese name & responsibility; ID/dir stay folded in Advanced.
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
  assert.equal(page.$("dialog .bot-name-error").hidden, true);

  // Expert can still customize ID inside Advanced and sees inline validation on reserved IDs.
  page.$("dialog [name=id]").type("steward");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.$("dialog .bot-id-error").hidden, false);
  page.$("dialog [name=id]").type("video-editor");
  assert.equal(page.$(".bot-dialog-ok").disabled, false);
  assert.equal(page.$("dialog .bot-id-error").hidden, true);

  await page.click(".bot-dialog-ok");
  // Prompt appears, duplicate status line and header clean-entry button hide, and direct client buttons target installed CLIs.
  assert.equal(page.$(".bot-env-prompt").hidden, false);
  assert.equal(page.$(".bot-env-status").hidden, true);
  assert.equal(page.$(".bot-clean-entry").hidden, true);
  assert.equal(page.$('.bot-env-prompt [data-provider="claude"]').textContent, "去配置 Claude Code");
  assert.equal(page.$('.bot-env-prompt [data-provider="codex"]').textContent, "去配置 Codex");
  await page.click('.bot-env-prompt [data-provider="codex"]');
  assert.deepEqual(jumped, ["codex"]);

  // Specialist card hides raw ID tag and internal seat wording.
  assert.equal(page.$('.bot-card[data-bot="video-editor"] .bot-id-tag'), null);
  assert.doesNotMatch(page.$('.bot-card[data-bot="video-editor"] .bot-meta').textContent, /工位/);

  // Skipping hides the prompt, restores the status line and header entry, and creating a 2nd specialist does not re-nag.
  await page.click(".bot-env-skip");
  assert.equal(page.$(".bot-env-prompt").hidden, true);
  assert.equal(page.$(".bot-env-status").hidden, false);
  assert.equal(page.$(".bot-clean-entry").hidden, false);

  await page.click(".bot-new");
  page.$("dialog [name=name]").type("文档编辑");
  page.$("dialog [name=description]").type("润色文档");
  await page.click(".bot-dialog-ok");
  assert.equal(page.$(".bot-env-prompt").hidden, true);
  assert.equal(savedBots.length, 2);
});

test("phase 6 existing environment reuse & legacy specialist preservation", async () => {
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

  // Existing environment explicitly states reuse, offers a daily manage link, and never equates registered with signed in.
  const managedJumps = [];
  page.context.AN.settings.openClientEnvironment = (provider) => managedJumps.push(provider);
  assert.match(page.$(".bot-env-status").textContent, /已登记不代表已登录，可复用于多位员工/);
  await page.click(".bot-env-manage");
  assert.deepEqual(managedJumps, ["claude"]);
  assert.match(page.$('.bot-card[data-bot="legacy-rev"] .bot-meta').textContent, /沿用旧绑定/);

  // Editing legacy specialist keeps legacy_source inside collapsed Advanced without forcing migration.
  await page.click('.bot-card[data-bot="legacy-rev"] .bot-edit');
  const advanced = page.$("dialog details.bot-form-advanced");
  assert.equal(advanced.hasAttribute("open"), false);
  assert.ok(advanced.querySelector("[name=legacy_source]"));
  await page.click(".bot-dialog-ok");

  // Creating a new specialist with existing clean env shows no setup prompt.
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("测试助手");
  page.$("dialog [name=description]").type("写回归测试");
  await page.click(".bot-dialog-ok");
  assert.equal(page.$(".bot-env-prompt").hidden, true);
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

  // Old format (< v3) shows one concise upgrade note while keeping controls usable.
  assert.match(page.$(".bot-upgrade-note").textContent, /v2.*v3/);
  assert.equal(page.$(".bot-migration-alert"), null);
  assert.equal(page.$(".bot-new").disabled, false);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-edit').disabled, false);
  assert.equal(page.$('.bot-card[data-bot="designer"] .bot-relink-open').disabled, false);

  // Active migration replaces the upgrade note (no duplicate) and disables all write controls including memory profile/import.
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

test("bot-env-prompt alert body resets flex-basis when .s-alert stacks vertically at <=600px", () => {
  const css = readFileSync(`${__dirname}/../bots-settings.css`, "utf8");
  assert.match(css, /\.bot-env-prompt\s*>\s*\.s-alert\s*\{\s*flex-wrap:\s*wrap;\s*\}/);
  assert.match(css, /\.bot-env-prompt\s*>\s*\.s-alert\s*>\s*\.s-alert-body\s*\{\s*flex:\s*1 1 260px;\s*\}/);
  assert.match(
    css,
    /@media\s*\(max-width:\s*600px\)\s*\{[^}]*\.bot-env-prompt\s*>\s*\.s-alert\s*>\s*\.s-alert-body\s*\{\s*flex:\s*0 1 auto;\s*\}/s,
  );
});

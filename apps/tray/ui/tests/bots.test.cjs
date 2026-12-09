const test = require("node:test");
const assert = require("node:assert/strict");
const { createPage, settle } = require("./helpers/dom.cjs");

// Bodies come from the page's realm; copy them so deepEqual compares plain values.
const plain = (value) => JSON.parse(JSON.stringify(value));
const bodies = (page, path) => page.posts(path).map((request) => plain(request.body));

const bot = (id, name, extra = {}) => ({
  id, name, description: "简介", provider: "claude", account: "c1", model: "opus", effort: null, dir: `/bots/${id}`,
  profile_limit_bytes: 8192, log_window_bytes: null, references: ["/notes.md"], persona_filename: "CLAUDE.md",
  persona_text: "# 严格评审\n细节", dir_exists: true, pending_count: 0, dream_needed: false, ...extra,
});
const botsView = (extra = {}) => ({
  preview: false, default_bots_root: "/home/.agentnave-bots", bots_error: null, rooms_error: null,
  clean_accounts: [{ id: "c1", provider: "claude", label: "干净 Claude", dir: "/a/c1" }],
  models_by_provider: { claude: ["opus"], codex: [], antigravity: [] },
  bots: [bot("reviewer", "老王", { pending_count: 1, dream_needed: true }), bot("coder", "小码")],
  shared_pending_count: 1, shared_dream_needed: false,
  rooms: [{ id: "squad", kind: "group", title: "小队", bots: ["reviewer", "coder"], lead_bot: "reviewer", cwd: null, access: "read", conversation_id: null }],
  ...extra,
});

// ---------------------------------------------------------------- settings
async function settings(routes = {}) {
  const pending = (id, source_bot, extra = {}) => ({ id, source_bot, scope: "private", tier: "log", action: "write", text: `提议 ${id}`, created_at: "2026-12-01T00:00:00Z", status: "pending", ...extra });
  const page = createPage({
    "/app/bots": botsView(),
    "/app/bots/memory": (_, url) => {
      const shared = url.includes("scope=shared");
      return {
        profile: "档案", profile_sha: "sha-1", profile_bytes: 6, profile_limit_bytes: 4096, dream_needed: !shared,
        facts: [{ date: "2026-12-01", fact_id: "f-1", text: "事实一", file: "a" }],
        pending: shared ? [pending("p-s", "coder", { scope: "shared" })] : [pending("p-1", "reviewer", { tier: "profile" }), pending("done", "reviewer", { status: "approved" })],
        updates: [{ created_at: "2026-12-01T00:00:00Z", summary: "合并重复" }], export_prompt: "导出五类记忆",
      };
    },
    "/app/bots/save": { ok: true }, "/app/bots/delete": { ok: true, removed_dir: false },
    "/app/bots/rooms/save": (body) => ({ ok: true, room: { ...body, conversation_id: null } }),
    "/app/bots/memory/resolve": { ok: true }, "/app/bots/memory/save-profile": { ok: true },
    "/app/bots/memory/promote": { ok: true, result: { created: ["f-1"], already_in_shared: [], skipped_sensitive: [], missing: [] } },
    "/app/bots/memory/import": { ok: true, invocation_id: "i" }, "/app/bots/memory/dream": { ok: true, invocation_id: "d" },
    ...routes,
  });
  const root = page.add("div", { id: "bots-settings" });
  const badge = page.add("span", { id: "bots-pending-badge", hidden: "" });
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
  return { ...page, api, root, badge, $, click };
}

test("bots are listed, and a new one is saved with the folder and ID that follow its name", async () => {
  const page = await settings();
  assert.equal(page.root.querySelectorAll(".bot-card").length, 3); // two bots and the steward's setup card
  assert.equal(page.root.querySelector(".bot-persona").textContent, "严格评审");
  assert.equal(page.badge.hidden, false);
  await page.click(".bot-new");
  page.$("dialog [name=name]").type("Doc Writer");
  assert.equal(page.$("dialog [name=id]").value, "doc-writer");
  assert.equal(page.$("dialog [name=dir]").value, "/home/.agentnave-bots/doc-writer");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  assert.equal(page.api.hasDrafts(), true);
  page.$("dialog [name=description]").type("写文档");
  page.$("dialog [name=model]").type("opus");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save"), [{
    id: "doc-writer", description: "写文档", provider: "claude", account: "c1", model: "opus",
    dir: "/home/.agentnave-bots/doc-writer", persona_text: "", team: [], name: "Doc Writer",
  }]);
  assert.equal(page.posts("/app/bots/save")[0].action, "1");
  assert.equal(page.api.hasDrafts(), false);
});

test("editing a bot keeps the settings the form does not show", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  await page.click(".bot-dialog-ok");
  const [body] = bodies(page, "/app/bots/save");
  assert.equal(body.original_id, "reviewer");
  assert.equal(body.profile_limit_bytes, 8192);
  assert.deepEqual(body.references, ["/notes.md"]);
});

test("a bot's team is picked from other bots and AgentNave seats, edited and saved", async () => {
  const seats = [
    { id: "doc-seat", label: "文档", source: "decision" },
    { id: "review-main", label: "主审", source: "review" },
  ];
  const page = await settings({ "/app/bots": botsView({
    available_seats: seats,
    bots: [bot("reviewer", "老王", { team: [{ kind: "seat", id: "review-main", description: "主审" }] }), bot("coder", "小码")],
  }) });
  assert.match(page.$('.bot-card[data-bot="reviewer"] .bot-card-head').textContent, /团队 1/);
  assert.doesNotMatch(page.$('.bot-card[data-bot="coder"] .bot-card-head').textContent, /团队/);
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  const options = () => page.$("dialog .bot-team-target").querySelectorAll("option").map((node) => node.value);
  // Never itself, and nothing already listed.
  assert.deepEqual(options(), ["bot:coder", "seat:doc-seat"]);
  assert.equal(page.$('dialog .bot-team-row[data-member="seat:review-main"] .bot-team-name').textContent, "主审");
  page.$('dialog .bot-team-row[data-member="seat:review-main"] .bot-team-note').type("看完整 diff");
  page.$("dialog .bot-team-target").value = "bot:coder";
  page.$("dialog [name=team_note]").type("写代码");
  await page.click("dialog .bot-team-add");
  assert.deepEqual(options(), ["seat:doc-seat"]);
  await page.click('dialog .bot-team-row[data-member="seat:review-main"] .bot-team-remove');
  assert.deepEqual(options(), ["seat:doc-seat", "seat:review-main"]);
  page.$("dialog .bot-team-target").value = "seat:doc-seat";
  await page.click("dialog .bot-team-add");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save")[0].team, [
    { kind: "bot", id: "coder", description: "写代码" },
    { kind: "seat", id: "doc-seat" },
  ]);
  // Emptied, the team is saved as an empty list.
  await page.click('.bot-card[data-bot="reviewer"] .bot-edit');
  await page.click('dialog .bot-team-row[data-member="seat:review-main"] .bot-team-remove');
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/save")[1].team, []);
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

test("without a clean account the page points at the employees section", async () => {
  const page = await settings({ "/app/bots": botsView({ clean_accounts: [] }) });
  assert.equal(page.$(".bot-new").disabled, true);
  assert.equal(page.$(".bot-clean-entry").hidden, false);
  await page.click(".bot-clean-entry");
  assert.equal(page.context.location.hash, "members");
});

test("chat makes the direct room once and opens it; discussing a proposal prefills the draft", async () => {
  const page = await settings();
  await page.click('.bot-card[data-bot="reviewer"] .bot-chat');
  assert.deepEqual(bodies(page, "/app/bots/rooms/save"), [{ id: "dm-reviewer", kind: "direct", title: "老王", bots: ["reviewer"] }]);
  assert.equal(page.context.location.href, "/chat/?botRoom=dm-reviewer");
  await page.click(".bot-discuss"); // the shared page's proposal came from 小码
  assert.equal(page.context.location.href, `/chat/?botRoom=dm-coder&draft=${encodeURIComponent("提议 p-s")}`);
});

test("proposals are approved or rejected in their own scope, and facts promote to shared", async () => {
  const page = await settings();
  await page.click(".bot-approve");
  await page.click('[data-target="reviewer"]');
  assert.equal(page.root.querySelectorAll(".bot-pending-item").length, 1);
  await page.click(".bot-reject");
  assert.deepEqual(bodies(page, "/app/bots/memory/resolve"), [
    { scope: "shared", item_id: "p-s", decision: "approve" },
    { scope: "private", bot: "reviewer", item_id: "p-1", decision: "reject" },
  ]);
  assert.equal(page.$(".bot-promote").disabled, true);
  page.$('[data-fact="f-1"] input').check();
  await page.click(".bot-promote");
  assert.deepEqual(bodies(page, "/app/bots/memory/promote"), [{ bot: "reviewer", fact_ids: ["f-1"] }]);
});

test("an edited profile is a draft until saved against the version it started from", async () => {
  const page = await settings();
  page.$(".bot-profile").type("新档案");
  assert.equal(page.api.hasDrafts(), true);
  assert.equal(page.$(".bot-usage").textContent, "9 B / 4 KB");
  await page.click('[data-target="reviewer"]');
  await page.click('[data-target="_shared"]');
  assert.equal(page.$(".bot-profile").value, "新档案");
  await page.click(".bot-save-profile");
  assert.deepEqual(bodies(page, "/app/bots/memory/save-profile"), [{ scope: "shared", profile: "新档案", expected_profile_sha: "sha-1" }]);
  assert.equal(page.api.hasDrafts(), false);
});

test("import copies the export prompt and sends the paste; Dream runs for the open page", async () => {
  const page = await settings();
  await page.click('[data-target="reviewer"]');
  await page.click(".bot-import");
  await page.click(".bot-copy-prompt");
  assert.deepEqual(page.copied, ["导出五类记忆"]);
  assert.equal(page.$("dialog [name=raw_text]").getAttribute("maxlength"), "100000");
  assert.equal(page.$(".bot-dialog-ok").disabled, true);
  page.$("dialog [name=raw_text]").type("- 旧记忆");
  await page.click(".bot-dialog-ok");
  assert.deepEqual(bodies(page, "/app/bots/memory/import"), [{ bot: "reviewer", scope: "private", raw_text: "- 旧记忆" }]);
  assert.equal(page.$(".bot-dream").classList.contains("needed"), true);
  await page.click(".bot-dream");
  assert.deepEqual(bodies(page, "/app/bots/memory/dream"), [{ bot: "reviewer", scope: "private" }]);
  assert.match(page.$(".bot-updates").textContent, /合并重复/);
});

test("a refused write shows the server's own words", async () => {
  const refuse = () => { throw { status: 403, error: "预览版只读" }; };
  const page = await settings({ "/app/bots/memory/resolve": refuse, "/app/bots/delete": refuse });
  await page.click(".bot-approve");
  assert.equal(page.$(".bot-toast").textContent, "预览版只读");
  await page.click('.bot-card[data-bot="coder"] .bot-delete');
  await page.click(".bot-dialog-ok");
  assert.equal(page.$("dialog .upd-error").textContent, "预览版只读");
});

// ---------------------------------------------------------------- the office drawer
const runtime = (extra = {}) => ({
  room_id: "squad", conversation_id: null, active_round_id: null, running: false, seat_stages: {},
  queued_messages: [], pending_prompts: [], last_error: null, ...extra,
});

async function office(initial = runtime(), routes = {}) {
  let current = initial;
  const drawn = [];
  const reply = () => ({ ok: true, runtime: current });
  const page = createPage({
    "/app/bots": botsView(),
    "/app/bots/rooms/runtime": () => ({ rooms: { squad: current } }),
    "/app/bots/rooms/send": reply, "/app/bots/rooms/cancel": reply, "/app/bots/rooms/answer-prompt": reply,
    ...routes,
  }, { history: { replaceState() {} } });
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
  const poll = async () => {
    await rooms.refresh();
    await rooms.show("squad");
    await settle();
  };
  await poll();
  const $ = (selector) => page.document.body.querySelector(selector);
  const all = (selector) => page.document.body.querySelectorAll(selector);
  const click = async (selector) => {
    assert.ok($(selector), `missing ${selector}`);
    $(selector).click();
    await settle();
  };
  const set = async (next) => { current = next; await poll(); };
  const input = () => $(".bot-input");
  const key = async (name, props = {}) => { input().emit("keydown", { key: name, ...props }); await settle(); };
  return { ...page, rooms, drawn, poll, set, $, all, click, input, key };
}

test("@ completes members and everyone, and the message carries what it names", async () => {
  const page = await office();
  page.input().type("看下 @");
  assert.deepEqual(page.all(".bot-mention").map((node) => node.getAttribute("data-id")), ["reviewer", "coder", "all"]);
  await page.key("ArrowDown");
  await page.key("Enter");
  assert.equal(page.input().value, "看下 @coder ");
  assert.equal(page.posts().length, 0);
  page.input().type("看下 @coder 和 @老");
  await page.key("Enter");
  assert.equal(page.input().value, "看下 @coder 和 @reviewer ");
  await page.key("Enter", { isComposing: true });
  assert.equal(page.posts().length, 0);
  await page.key("Enter");
  assert.deepEqual(bodies(page, "/app/bots/rooms/send"), [{ room_id: "squad", prompt: "看下 @coder 和 @reviewer", mentions: ["coder", "reviewer"] }]);
  assert.equal(page.input().value, "");
  page.input().type("@everyone 表态，邮箱 a@coder.dev 不算");
  await page.click(".bot-send");
  assert.deepEqual(bodies(page, "/app/bots/rooms/send")[1], { room_id: "squad", prompt: "@everyone 表态，邮箱 a@coder.dev 不算", all_members: true });
});

test("the composer stays open while a round runs: sends queue, one or the round can be cancelled", async () => {
  const queued = [{ id: "q-1", text: "先排队", mentions: [], all_members: false }];
  const page = await office(runtime({ running: true, active_round_id: "r1", queued_messages: queued }));
  assert.equal(page.input().disabled, false);
  assert.equal(page.$(".bot-stop").hidden, false);
  assert.equal(page.all(".bot-queued").length, 1);
  page.input().type("再来一条");
  await page.click(".bot-send");
  await page.click(".bot-unqueue");
  await page.click(".bot-stop");
  assert.equal(bodies(page, "/app/bots/rooms/send").length, 1);
  assert.deepEqual(bodies(page, "/app/bots/rooms/cancel"), [{ room_id: "squad", queue_id: "q-1" }, { room_id: "squad" }]);
});

test("a refused send keeps the text and says why", async () => {
  const page = await office(runtime(), { "/app/bots/rooms/send": () => { throw { status: 403, error: "预览版只读" }; } });
  page.input().type("你好");
  await page.click(".bot-send");
  assert.equal(page.input().value, "你好");
  assert.equal(page.$(".bot-error").textContent, "预览版只读");
});

test("member states only move forward within a round", async () => {
  const stages = (page) => page.all(".bot-member").map((node) => node.getAttribute("data-stage"));
  const round = (id, seat_stages) => runtime({ running: true, active_round_id: id, seat_stages });
  const page = await office();
  assert.deepEqual(stages(page), ["idle", "idle"]);
  await page.set(round("r1", { reviewer: "working", coder: "reading" }));
  assert.deepEqual(stages(page), ["working", "reading"]);
  await page.set(round("r1", { reviewer: "reading", coder: "skipped" }));
  assert.deepEqual(stages(page), ["working", "skipped"]);
  await page.set(runtime());
  assert.deepEqual(stages(page), ["idle", "skipped"]);
  await page.set(round("r2", { coder: "reading" }));
  assert.deepEqual(stages(page), ["idle", "reading"]);
  await page.click(".bot-member");
  assert.equal(page.input().value, "@reviewer ");
});

test("permission cards page through the waiting prompts and answer each one", async () => {
  const prompts = [
    { invocation_id: "i1", prompt_id: "p1", seat_id: "reviewer", kind: "permission", tool_name: "Bash", tool_input: { command: "rm -rf build", description: "清理" } },
    { invocation_id: "i2", prompt_id: "p2", seat_id: "coder", kind: "question", tool_name: "AskUserQuestion", tool_input: {}, questions: [{ question: "选哪个？", options: [{ label: "甲" }, { label: "乙" }] }] },
  ];
  const page = await office(runtime({ running: true, active_round_id: "r1", pending_prompts: prompts }));
  assert.equal(page.$(".bot-tool-input").textContent, "rm -rf build");
  assert.match(page.$(".bot-tool-full").textContent, /清理/);
  assert.match(page.$(".bot-pager").textContent, /1 \/ 2/);
  await page.click(".bot-allow");
  await page.click(".bot-deny");
  await page.click(".bot-next");
  assert.equal(page.$(".bot-submit").disabled, true);
  page.$(".bot-option input").check();
  await page.poll(); // a poll leaves the half-answered card alone
  assert.equal(page.$(".bot-submit").disabled, false);
  await page.click(".bot-submit");
  assert.deepEqual(bodies(page, "/app/bots/rooms/answer-prompt"), [
    { room_id: "squad", invocation_id: "i1", prompt_id: "p1", decision: "allow" },
    { room_id: "squad", invocation_id: "i1", prompt_id: "p1", decision: "deny" },
    { room_id: "squad", invocation_id: "i2", prompt_id: "p2", answers: { "选哪个？": "甲" } },
  ]);
  await page.set(runtime());
  assert.equal(page.document.getElementById("bot-approval-dock").hidden, true);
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
  const page = await office(runtime({ conversation_id: "conv-1" }), {
    "/app/chats/s-1/focus/conv-1": chat,
    "/app/chats/s-1": { conversations: [{ id: "conv-1" }] },
  });
  assert.equal(page.rooms.agents([{ group: "s-1", host: "bot-room" }, { group: "s-2", host: "claude" }]).length, 1);
  await page.poll();
  const shown = plain(page.drawn.at(-1));
  assert.deepEqual(shown.map((m) => [m.id, m.speaker?.role, m.bot_name]), [["ask", "user", undefined], ["answer", "member", "老王"]]);
});

test("the sidebar lists rooms with their running dot and waiting count, and opens them", async () => {
  const page = await office(runtime({ running: true, pending_prompts: [{ invocation_id: "i", prompt_id: "p", seat_id: "coder", kind: "permission", tool_name: "Bash", tool_input: "ls" }] }));
  const [head, item] = page.rooms.nodes("");
  assert.equal(item.querySelector(".bot-running").hidden, false);
  assert.equal(item.querySelector(".bot-waiting").textContent, "1");
  item.click();
  head.querySelector(".bot-rooms-add").click();
  assert.deepEqual(plain(page.run("went")), ["/chat/?botRoom=squad", "/settings/#bots"]);
  assert.equal(page.rooms.nodes("没有这个").length, 0);
});

test("memory center renders Dream proposal for explicit approval and warns when folder is kept on delete", async () => {
  const page = await settings({
    "/app/bots/memory": () => ({
      profile: "档案", profile_sha: "sha-shared", profile_bytes: 6, profile_limit_bytes: 4096, dream_needed: false,
      facts: [{ date: "2026-12-01", fact_id: "f-00000001", text: "旧日志", file: "a" }],
      pending: [], updates: [], export_prompt: "导出五类记忆",
      dream_job: {
        key: "shared",
        scope: "shared",
        bot: "reviewer",
        target_dir: "/tmp/bots/_shared",
        invocation_id: "inv-dream",
        dream_id: "dream-1",
        base_profile_sha: "sha-shared",
        status: "ready",
        new_profile: "- 精简后的全局档案\n",
        forget_fact_ids: ["f-00000001"],
        summary_text: "合并 2 条全局日志",
      },
      import_job: {
        key: "shared",
        scope: "shared",
        bot: "reviewer",
        invocation_id: "inv-import",
        status: "failed",
        error: "导入失败",
      },
    }),
    "/app/bots/memory/apply-dream": { ok: true, profile_updated: true },
    "/app/bots/memory/dismiss-import": { ok: true },
    "/app/bots/delete": { ok: true, removed_dir: false },
  });
  assert.match(page.$(".bot-dream-preview").textContent, /精简后的全局档案/);
  await page.click(".bot-dream-apply");
  assert.deepEqual(bodies(page, "/app/bots/memory/apply-dream"), [{
    scope: "shared",
    new_profile: "- 精简后的全局档案\n",
    fact_ids: ["f-00000001"],
    summary_text: "合并 2 条全局日志",
    expected_profile_sha: "sha-shared",
    dream_id: "dream-1",
    expected_dir: "/tmp/bots/_shared",
  }]);
  await page.click(".bot-import-dismiss");
  assert.deepEqual(bodies(page, "/app/bots/memory/dismiss-import"), [{ scope: "shared" }]);
  await page.click(".bot-delete");
  page.$("dialog.bot-dialog input[name=remove_dir]").check();
  await page.click("dialog.bot-dialog .bot-dialog-ok");
  assert.match(page.$(".bot-toast").textContent, /已保留/);
});

test("stop button is shown while a room round is starting", async () => {
  const page = await office(runtime({ running: false, starting: true }));
  assert.equal(page.$(".bot-stop").hidden, false);
  await page.click(".bot-stop");
  assert.deepEqual(bodies(page, "/app/bots/rooms/cancel"), [{ room_id: "squad" }]);
});

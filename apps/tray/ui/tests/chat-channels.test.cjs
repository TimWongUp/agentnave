const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage } = require("./helpers/dom.cjs");

function office() {
  const page = createPage({});
  const { context, add, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  Object.defineProperties(proto, {
    firstChild: { get() { return this.children[0]; } },
    lastChild: { get() { return this.children.at(-1); } },
  });
  Object.assign(proto, {
    after() {}, before() {},
    toggleAttribute(name, on) { if (on) this.setAttribute(name, ""); else this.removeAttribute(name); },
  });
  const buttons = add("div", { id: "floor-layout" });
  const orbit = add("button", { "data-layout": "orbit" }, buttons);
  const linear = add("button", { "data-layout": "linear" }, buttons);
  const el = Object.fromEntries(["floor", "wires", "fx", "hive", "channels", "drawer", "memberTerminal", "drAll", "tl"].map(key => [key, add("div")]));
  let saved = "linear";
  const state = { deskRecs: new Map(), roomRecs: new Map(), drawer: { kind: "channel", lead: "a", key: "x" }, nodes: new Map(), expanded: new Set() };
  const opened = [];
  Object.assign(context, context.AN, {
    el, state, openScope: scope => opened.push(scope), deskChar: d => d.key,
    store: (key, value) => { assert.equal(key, "agentnave.office.layout"); saved = value; },
    stored: () => saved, addEventListener() {}, measureAll() {},
    ART: { ...context.AN.art, character: () => "boss", head: () => add("span"), version: () => 1 },
    ResizeObserver: class { observe() {} },
  });
  for (const name of ["chat-swarm", "chat-office", "chat-messages", "chat-topics", "chat-terminal"]) page.load(name + ".js");
  const swarm = page.run("ChatSwarm");
  const desks = new Map(["a", "b", "x", "y", "solo", "bot", "seat"].map(key => [key, { key, role: key, status: "running" }]));
  desks.get("x").swarm = { lead: "a" };
  desks.get("y").swarm = { lead: "b" };
  desks.get("seat").room = "m1";
  desks.get("bot").bot = "artist";
  const rooms = new Map(["m1", "m2"].map(id => [id, { id, title: id, seats: [] }]));
  const delegations = new Map(["a", "b", "x", "y"].map(key => [key, {
    invocation_id: key, desk: key, message: "task:" + key, parent_invocation_id: desks.get(key).swarm?.lead,
    swarm_role: desks.get(key).swarm ? "worker" : "sub_boss",
  }]));
  const c = { group: "ws", rooms: [...rooms.values()], messages: [] };
  const ctx = { c, rooms, desks, delegations, aliases: new Map() };
  const load = messages => {
    c.messages = messages;
    ctx.channels = swarm.channels(ctx);
  };
  load([]);
  return { ...page, el, state, swarm, ctx, opened, load, orbit, linear, saved: () => saved };
}
// What the canvas has drawn, as renderOffice leaves it for the hive: everyone but who is named.
function drawn({ ctx, swarm }, ...folded) {
  for (const key of ["a", "b"]) ctx.desks.get(key).swarm = { lead: null };
  ctx.fullRooms ||= new Set();
  ctx.teams = swarm.teams(ctx);
  ctx.floor = [...ctx.desks.values()].filter((d) => !folded.includes(d.key));
  return ctx;
}
test("linear conversation header refreshes when the supervisor model or first seat arrives", () => {
  const { ctx, context, state, run } = office();
  const src = readFileSync(__dirname + "/../chat.js", "utf8");
  run(src.slice(src.indexOf("function scopeHead("), src.indexOf("function threaded(")));
  context.roundText = () => "1";
  ctx.logo = d => d.model;
  const head = () => context.scopeHead(ctx.c, ctx, []);
  state.drawer = { kind: "channel", lead: null };
  ctx.c.boss_art_model = "opus";
  const before = head().key;
  ctx.c.boss_art_model = "gpt";
  assert.notEqual(head().key, before);
  assert.equal(head().ico(), "gpt");
  state.drawer = { kind: "room", id: "m1" };
  const empty = head().key;
  ctx.rooms.get("m1").seats.push({ desk: "seat" });
  ctx.desks.get("seat").model = "gemini";
  assert.notEqual(head().key, empty);
  assert.equal(head().ico(), "gemini");
});

const prompt = key => ({
  id: "task:" + key, kind: "prompt", time: "2026-12-23T00:00:00Z", desk: key, text: "Check " + key,
  speaker: { role: "manager" }, thread: { kind: "desk", key }, delegation: { invocation_id: key },
});

test("a message is in the lists of the two layers it passes between and no other, even across desk reassignments", () => {
  const { ctx, load, swarm, context } = office();
  const tasks = ["a", "b", "x", "y", "solo", "bot"].map(prompt);
  const room = id => ({ id, conversation: id, thread: { kind: "room", id }, desk: "x" });
  const extra = ["steer", "typing", "approval", "reply"].map(kind => ({ kind, id: kind, desk: "x", reply_to: "task:x" }));
  ctx.desks.get("x").swarm.lead = "b";
  load([...tasks, ...extra, room("m1"), room("m2")]);
  const ids = (lead, key = lead) => Array.from(swarm.channelMessages(ctx, { lead, key }), m => m.id);
  assert.deepEqual(ids(null), ["task:a", "task:b", "task:solo", "task:bot"]);
  assert.deepEqual(ids("a"), ["task:a", "task:x", "steer", "typing", "approval", "reply"]);
  assert.deepEqual(ids("b"), ["task:b", "task:y"]);
  assert.deepEqual(ids("a", "x"), ["task:x", "steer", "typing", "approval", "reply"], "what x did for a stays between those two");
  assert.deepEqual(ids("b", "x"), [], "and is not taken along to b");
  for (const id of ["m1", "m2"]) assert.equal(context.tpScopeOf(room(id), ctx).id, id);
  assert.equal(swarm.deskScope("seat", ctx).id, "m1");
  assert.equal(swarm.deskScope("a", ctx).lead, "a");
  assert.equal(swarm.deskScope("bot", ctx).lead, null);
  assert.equal(swarm.deskScope("x", ctx).lead, "b");
  assert.equal(context.tpScopeOf(extra[0], ctx).lead, "a");
  assert.deepEqual({ ...context.tpScopeOf(tasks[0], ctx) }, { kind: "channel", lead: "a", key: "a" }, "a lead's own task leads to the lead's list");
  load(extra);
  assert.deepEqual(ids("a"), ["steer", "typing", "approval", "reply"], "dispatch outside the 300-message window");
});

test("a reused worker desk keeps its bot and nested swarm dispatches in the original channels", () => {
  const { ctx, load, swarm } = office();
  ctx.desks.get("x").swarm.lead = "b";
  for (const [id, parent, root] of [["bot", null, "bot"], ["sub", "bot", "bot"], ["nested", "x", "a"]]) {
    ctx.delegations.set(id, { invocation_id: id, message: "task:" + id, parent_invocation_id: parent,
      root_invocation_id: root, swarm_role: null, desk: id === "bot" ? "bot" : "x" });
  }
  load(["sub", "nested"].flatMap(id => [
    { ...prompt(id), desk: "x" }, { id: id + "-steer", kind: "steer", desk: "x", reply_to: "task:" + id },
  ]));
  const ids = lead => Array.from(swarm.channelMessages(ctx, { lead }), m => m.id);
  assert.deepEqual(ids(null), ["task:sub", "sub-steer"]);
  assert.deepEqual(ids("a"), ["task:nested", "nested-steer"]);
  assert.deepEqual(ids("b"), []);
});

// The page around the conversation, with the real chat.js deciding what is in it. `shown()` is what the reader gets.
function conversation() {
  const o = office(), { context, run, el, state, ctx, add } = o;
  const src = readFileSync(__dirname + "/../chat.js", "utf8");
  run(src.slice(src.indexOf("function openScope("), src.indexOf("function closeConv(")));
  run(src.slice(src.indexOf("function inScope("), src.indexOf("function renderConversationMessages(")));
  run(src.slice(src.indexOf("function contextOf("), src.indexOf("function renderAll(")));
  let shown = [];
  Object.assign(context, { overlay: { matches: false }, setCollapsed() {}, fullRoom: () => false, flash() {},
    applyConvHead: head => { state.head = head; }, renderConversationMessages: list => { shown = list; } });
  context.AN.voice = { controls() {}, decorate() {} };
  Object.assign(el, { convToggle: add("button"), inner: add("div") });
  Object.assign(state, { ctx, chat: ctx.c, seenIds: new Set() });
  Object.assign(ctx, { aliases: new Map([["old-x", "x"]]), fullRooms: new Set(["m1"]), drawn: new Set(["a", "b", "x", "y", "solo"]) });
  context.renderAll = () => context.renderConv(ctx.c, ctx);
  return { ...o, shown: () => Array.from(shown, m => m.id), title: () => context.channelTitle(ctx, state.drawer), sub: () => context.channelHead(ctx, state.drawer, shown).sub };
}
// A day in the office: a has two members, b was only just given its task, solo and bot answer to the supervisor.
function day() {
  const o = conversation(), { ctx } = o;
  let clock = 0;
  const time = () => new Date(Date.UTC(2026, 11, 24, 8, clock++)).toISOString();
  const boss = { role: "manager", label: "主管" }, said = (id, desk, kind, extra = {}) => ({ id, desk, kind, time: time(), text: id, reply_to: "task:" + desk, speaker: { role: "member" }, ...extra });
  const task = (key, by) => ({ ...prompt(key), time: time(), speaker: by ? { role: "delegator", label: by, desk: by } : boss });
  ctx.desks.set("z", { key: "z", role: "z", status: "running", swarm: { lead: "a" } });
  ctx.delegations.set("z", { invocation_id: "z", desk: "z", message: "task:z", parent_invocation_id: "a", swarm_role: "worker" });
  ctx.desks.delete("y"); // b has nobody yet
  ctx.delegations.delete("y");
  o.load([task("a"), task("solo"), task("x", "a"), task("b"), task("z", "a"), said("x-steer", "x", "steer", { speaker: { role: "delegator", desk: "a" } }), said("x-reply", "x", "reply"),
    said("a-steer", "a", "steer", { speaker: boss }), said("b-steer", "b", "steer", { speaker: boss }), said("z-reply", "z", "reply"), task("bot"), said("solo-reply", "solo", "reply"), said("a-reply", "a", "reply"),
    said("b-typing", "b", "typing", { status: "running" }), { id: "seat-1", conversation: "m1", thread: { kind: "room", id: "m1" }, desk: "seat", kind: "reply", time: time() }]);
  return o;
}
const VIEWS = [
  // the supervisor: everyone on the second layer
  ["@boss", ["task:a", "task:solo", "task:b", "a-steer", "b-steer", "task:bot", "solo-reply", "a-reply", "b-typing"], "主管大群", /组长与直属员工/],
  // a lead: the supervisor above and every member below, on one time line
  ["a", ["task:a", "task:x", "task:z", "x-steer", "x-reply", "a-steer", "z-reply", "a-reply"], "a · 小组群", /与主管、2 位组员的对话/],
  // a lead who has nobody yet: what came down from the supervisor, and the lead's own words as they come
  ["b", ["task:b", "b-steer", "b-typing"], "b · 小组群", /与主管的对话 · 还没派组员/],
  // someone who answers to the supervisor directly: those two
  ["solo", ["task:solo", "solo-reply"], "solo", /与主管的对话$/],
  ["bot", ["task:bot"], "bot", /与主管的对话$/],
  // the third layer: that member and their lead
  ["x", ["task:x", "x-steer", "x-reply"], "x", /与组长「a」的对话/],
  ["z", ["task:z", "z-reply"], "z", /与组长「a」的对话/],
];

test("whoever is clicked, the list is them with the layer above and the layer below, in orbit and in linear", () => {
  const o = day(), { context, ctx, state, orbit, linear } = o;
  o.el.office = {};
  context.layoutRooms = context.drawWires = () => {};
  for (const layout of [orbit, linear]) {
    layout.onclick();
    for (const [key, list, title, about] of VIEWS) {
      if (key === "@boss") context.openScope({ kind: "channel", lead: null });
      else context.createDesk(ctx.desks.get(key)).el.click();
      assert.deepEqual(o.shown(), list, `${layout.getAttribute("data-layout")}: ${key}`);
      assert.deepEqual([o.title(), about.test(o.sub())], [title, true], o.sub());
      const times = list.map(id => ctx.c.messages.find(m => m.id === id).time);
      assert.deepEqual(times, [...times].sort(), "on one time line");
    }
    // A meeting is a chat of its own, whoever at the table is clicked.
    context.createDesk(ctx.desks.get("seat")).el.click();
    assert.deepEqual([{ ...state.drawer }, o.shown()], [{ kind: "room", id: "m1", key: "seat" }, ["seat-1"]]);
  }
  assert.equal(new Set(VIEWS.slice(1).map(([key]) => o.run("scopeKeyOf")("ws", o.swarm.deskScope(key, ctx)))).size, 6, "each is a list of its own");
  // The desk's old name still finds it.
  context.openScope({ kind: "channel", lead: "a", key: "old-x" });
  assert.deepEqual(o.shown(), ["task:x", "x-steer", "x-reply"]);
});

test("the hive and the list of the finished open the same views", () => {
  const o = day(), { context, ctx, el } = o, views = new Map(VIEWS.map(([key, list]) => [key, list]));
  o.swarm.drawHive(drawn(o, "bot"));
  const units = el.hive.querySelectorAll(".u").filter(n => views.has(n.getAttribute("data-unit")));
  assert.deepEqual(units.map(n => n.getAttribute("data-unit")).sort(), ["@boss", "a", "b", "solo"], "bot has finished and is in the corner, not here");
  for (const unit of units) {
    unit.onclick();
    assert.deepEqual(o.shown(), views.get(unit.getAttribute("data-unit")), unit.getAttribute("data-unit"));
  }
  el.hive.querySelectorAll(".u").find(n => n.getAttribute("data-unit") === "room:m1").onclick();
  assert.deepEqual(o.shown(), ["seat-1"]);
  // Everyone finished: the corner's list has them all, by team.
  o.state.optimizedOpen = true;
  context.sources = () => [];
  const desks = ["a", "x", "z", "b", "solo", "bot"].map(key => ctx.desks.get(key));
  const node = context.optimizedNode({ count: desks.length, desks }, ctx);
  const rows = node.querySelectorAll(".desk");
  assert.deepEqual(rows.map(n => n.dataset.key).sort(), desks.map(d => d.key).sort());
  for (const row of rows) {
    row.click();
    assert.deepEqual(o.shown(), views.get(row.dataset.key), `finished ${row.dataset.key}`);
  }
});

test("in a lead's list every answer says which way it goes, and none of the lists can be written in", () => {
  const { ctx, context, state } = day();
  const way = id => {
    const m = ctx.c.messages.find(one => one.id === id), rec = context.createMessage(m);
    context.updateMessage(rec, m, ctx, id);
    assert.equal(rec.el.querySelector("input,textarea,[contenteditable]"), null);
    return [rec.way.textContent, rec.el.classList.contains("boss")];
  };
  state.drawer = { kind: "channel", lead: "a", key: "a" };
  assert.deepEqual(["a-reply", "x-reply", "z-reply"].map(way), [["↑ 主管", false], ["↑ 组长", false], ["↑ 组长", false]]);
  assert.deepEqual(["task:a", "a-steer", "task:x"].map(way), [["", true], ["", true], ["", true]], "what goes down is on the other side and names its addressee");
  for (const drawer of [{ kind: "channel", lead: null }, { kind: "channel", lead: "a", key: "x" }, { kind: "channel", lead: null, key: "solo" }, { kind: "all" }]) {
    state.drawer = drawer;
    assert.deepEqual(way("x-reply"), ["", false], "with only two sides there is nothing to tell apart");
  }
});

test("a native session rename preserves reading, member output and ongoing group listening", async () => {
  const { office: player, flush, message } = require("./helpers/voice.cjs");
  const app = await player(false);
  const { el, state, context, run, add, ctx } = office();
  const src = readFileSync(__dirname + "/../chat.js", "utf8");
  run(src.slice(src.indexOf("function inScope("), src.indexOf("function renderConversationMessages(")));
  run(src.slice(src.indexOf("function contextOf("), src.indexOf("function renderAll(")));
  Object.assign(context, { overlay: { matches: false }, fullRoom: () => false, applyConvHead() {}, renderConversationMessages() {} });
  context.AN.voice = app.voice;
  el.convToggle = add("button");
  el.inner = add("div");
  state.seenIds = new Set();
  const poll = (lead, worker, messages) => {
    const chat = { group: "workspace", messages, rooms: [], desks: [
      { key: lead, role: "Design", aliases: lead === "a" ? [] : ["a"] },
      { key: worker, swarm: { lead }, aliases: worker === "x" ? [] : ["x"] },
    ], delegations: [...ctx.delegations.values()] };
    const next = context.contextOf(chat);
    context.followAlias(chat, next);
    context.renderConv(chat, next);
    return chat;
  };
  const first = message("first", "2026-11-01T00:00:01Z", { desk: "x", reply_to: "task:x" });
  const initial = poll("a", "x", [first]);
  el.channels.querySelector('[data-output="wide"]').onclick();
  const output = el.memberTerminal.lastChild;
  state.expanded.add("first");
  el.tl.scrollTop = 123;
  app.rooms.set("/app/chats/workspace/history", initial);
  const column = app.nodes.filter(n => n.tag === "button.listen-here")[1];
  column.listeners.click();
  await flush();
  assert.equal(app.published.at(-1).follow.title, "未记录身份", "listening follows the member's own list");
  await app.end();
  const after = poll("thread:a", "thread:x", [
    { ...first, desk: "thread:x" },
    message("next", "2026-11-01T00:00:02Z", { desk: "thread:x", reply_to: "task:x" }),
    message("other", "2026-11-01T00:00:03Z", { desk: "y", reply_to: "task:y" }),
  ]);
  assert.equal(state.drawer.lead, "thread:a");
  assert.equal(state.drawer.key, "thread:x");
  assert.equal(el.tl.scrollTop, 123);
  assert.ok(state.expanded.has("first"));
  assert.ok(el.drawer.classList.contains("member-wide"));
  assert.equal(el.memberTerminal.lastChild, output);
  assert.match(output.textContent, /next/);
  assert.equal(column.attributes["aria-pressed"], "true");
  app.voice.controls(false);
  app.voice.ingest(after, { whole: true });
  await flush();
  assert.deepEqual(app.sounds.map(sound => sound.text), ["first", "next"]);
  state.drawer = { kind: "channel", lead: "thread:a", key: "thread:a" };
  poll("thread:a", "thread:x", after.messages);
  assert.equal(el.memberTerminal.hidden, true);
});

test("the supervisor roster uses the latest manager in its own channel after a handoff", async () => {
  const { office: player } = require("./helpers/voice.cjs");
  const app = await player(false);
  const messages = ["here", "elsewhere"].map((id, i) => ({
    id, time: "2026-11-01T00:00:0" + i + "Z", kind: "prompt", speaker: { role: "manager", provider: "claude", model: id },
  }));
  await app.feed(messages);
  const channel = { lead: null, ids: new Set(["here"]), members: [] };
  app.voice.controls(true, null, { ...app.ctx, channel }, "channel:@boss");
  const roster = app.nodes.find(n => n.tag === "div.voice-roster");
  assert.equal(roster.children[0].children[0].children[0].attributes.name, "here");
});

test("lead dispatches and steers are right-aligned, replies quote their source and pending questions keep literal options", () => {
  const { ctx, context, load, state } = office();
  const task = { ...prompt("x"), speaker: { role: "delegator", label: "Lead A", desk: "a" } };
  const steer = { ...prompt("x"), delegation: undefined, kind: "steer", id: "steer", reply_to: task.id, status: "delivered_to_runtime" };
  const reply = { ...task, kind: "reply", id: "reply", speaker: { role: "member" }, reply_to: task.id };
  const approval = { ...reply, kind: "approval", id: "ask", approval: { status: "pending", kind: "question",
    questions: [{ question: "Which?", options: [{ label: "<script>choice</script>" }] }] } };
  load([task, steer, reply, approval]);
  const render = m => {
    const rec = context.createMessage(m);
    context.updateMessage(rec, m, ctx, m.id);
    state.nodes.set(m.id, rec);
    return rec;
  };
  const dispatch = render(task);
  assert.equal(dispatch.rank.textContent, "组长");
  assert.ok(dispatch.el.classList.contains("boss"));
  const sent = render(steer);
  assert.ok(sent.el.classList.contains("boss"));
  assert.equal(sent.rank.textContent, "主管");
  assert.equal(sent.verb2.textContent, "已确认送达");
  const result = render(reply);
  assert.ok(!result.el.classList.contains("boss"));
  assert.match(result.quote.textContent, /Lead A · Check x/);
  let jumped;
  context.flash = node => { jumped = node; };
  result.quote.click();
  assert.equal(jumped, dispatch.el);
  const ask = render(approval);
  assert.ok(ask.el.classList.contains("ask-card"));
  assert.match(ask.question.textContent, /Which.*<script>choice/);
  assert.equal(ask.el.querySelector("input,textarea,script,[contenteditable]"), null);
  approval.approval.status = "closed";
  context.updateMessage(ask, approval, ctx, approval.id);
  assert.equal(ask.pending.hidden, true);
  assert.equal(ask.el.classList.contains("ask-card"), false);
});

test("a figure always opens the same one list, however often it is clicked, and takes the reader to its latest message", () => {
  const { ctx, context, state, load, run } = office();
  const src = readFileSync(__dirname + "/../chat.js", "utf8");
  const located = [], drawn = [];
  Object.assign(context, { overlay: { matches: false }, setCollapsed() {}, applyConvHead() {}, fullRoom: () => false, flash: (node, jump) => located.push([node, jump]) });
  run(src.slice(src.indexOf("function openScope("), src.indexOf("function closeConv(")));
  run(src.slice(src.indexOf("function inScope("), src.indexOf("function threaded(")));
  const say = (id, desk, extra) => ({ ...prompt(desk), id, kind: "reply", reply_to: "task:" + desk, ...extra });
  load(["a", "b", "x", "y", "solo", "bot"].map(prompt).concat(say("x1", "x"), say("x2", "x"), say("solo1", "solo")));
  Object.assign(state, { ctx, chat: ctx.c });
  // What renderConv does with the open scope: its messages, on a list that is built anew only for another scope.
  context.renderAll = () => {
    const key = run("scopeKeyOf")(ctx.c.group, state.drawer);
    if (key !== state.scopeKey) { state.nodes.clear(); drawn.push(key); }
    state.scopeKey = key;
    for (const m of run("ChatSwarm").channelMessages(ctx, state.drawer)) if (!state.nodes.has(m.id)) state.nodes.set(m.id, { message: m, el: m.id });
  };
  const list = () => [...state.nodes.keys()];
  const team = ["task:x", "x1", "x2"];
  for (const [key, lead, messages, last] of [["a", "a", ["task:a", ...team], null], ["x", "a", team, "x2"], ["solo", null, ["task:solo", "solo1"], "solo1"], ["bot", null, ["task:bot"], "task:bot"], ["b", "b", ["task:b", "task:y"], null]]) {
    const node = context.createDesk(ctx.desks.get(key)).el;
    for (let click = 0; click < 3; click++) {
      located.length = 0;
      node.click();
      assert.deepEqual({ ...state.drawer }, { kind: "channel", lead, key }, `${key}, click ${click + 1}`);
      assert.deepEqual(list(), messages);
      assert.equal(located[0]?.[0] ?? null, last, "the reader is taken to that member's latest message");
    }
  }
  assert.equal(drawn.length, 5, "one list each, built once however often it is asked for");
  context.createDesk(ctx.desks.get("seat")).el.click();
  assert.deepEqual({ ...state.drawer }, { kind: "room", id: "m1", key: "seat" });
  // A list that has just appeared starts at the member; within one the reader travels.
  context.createDesk(ctx.desks.get("x")).el.click();
  assert.equal(located.at(-1)[1], true);
  context.createDesk(ctx.desks.get("x")).el.click();
  assert.equal(located.at(-1)[1], false);
});

test("the tabs name the supervisor's chat, the teams and the meetings, and nothing else", () => {
  const { ctx, context, el, state } = office();
  const names = () => el.channels.querySelectorAll(".channel-list button").map((n) => n.textContent);
  const every = ["主管大群", "a", "b", "会议 · m1", "会议 · m2"];
  for (const drawer of [{ kind: "channel", lead: null }, { kind: "channel", lead: null, key: "solo" }, { kind: "channel", lead: "a", key: "x" }, { kind: "channel", lead: "a", key: "a" }, { kind: "room", id: "m1" }]) {
    state.drawer = drawer;
    context.renderChannels(ctx);
    assert.deepEqual(names(), every);
    assert.equal(el.channels.querySelectorAll('.channel-list [aria-pressed="true"]').length, 1);
    assert.equal(Boolean(el.channels.querySelector(".channel-output")), Boolean(drawer.key), "one member's own output is a view beside it, not a list");
  }
  // An office that never had a swarm: everyone reports to the supervisor, and all of it is in their chat.
  const old = office();
  for (const d of old.ctx.desks.values()) delete d.swarm;
  old.ctx.delegations.clear();
  old.load(["a", "x", "solo"].map((key) => ({ ...prompt(key), delegation: undefined })));
  old.state.drawer = old.swarm.deskScope("x", old.ctx);
  assert.deepEqual({ ...old.state.drawer }, { kind: "channel", lead: null, key: "x" });
  old.context.renderChannels(old.ctx);
  assert.deepEqual(old.el.channels.querySelectorAll(".channel-list button").map((n) => n.textContent), ["主管大群", "会议 · m1", "会议 · m2"]);
  assert.equal(old.swarm.channelMessages(old.ctx, { lead: null }).length, 3);
});

test("group navigation and hive select the requested scope, split view only shows the selected desk's output", () => {
  const o = office(), { ctx, context, el, state, load, swarm, opened } = o;
  const tail = { ...prompt("x"), kind: "typing", tools: ["Read theme.css"], text: "working" };
  load([tail, { ...tail, id: "other", desk: "y", text: "not this desk" }]);
  swarm.drawHive(drawn(o));
  el.hive.querySelector('[title="b"]').onclick();
  assert.equal(opened.pop().lead, "b");
  context.renderChannels(ctx);
  const tabs = el.channels.querySelector(".channel-list");
  const controls = el.channels.querySelector(".channel-output");
  assert.deepEqual(el.channels.children, [tabs, controls]);
  assert.equal(tabs.querySelector("[data-output]"), null);
  assert.equal(controls.querySelectorAll("[data-output]").length, 2);
  el.channels.querySelector(".channel-list button").onclick();
  assert.equal(opened.pop().lead, null);
  el.channels.querySelector('[data-output="wide"]').onclick();
  assert.ok(el.drawer.classList.contains("member-wide"));
  assert.match(el.memberTerminal.textContent, /Read theme.css/);
  assert.doesNotMatch(el.memberTerminal.textContent, /not this desk/);
  tail.text = "updated";
  context.renderChannels(ctx);
  assert.match(el.memberTerminal.textContent, /updated/);
  el.channels.querySelector('[data-output="only"]').onclick();
  assert.ok(el.drawer.classList.contains("member-only"));
  state.drawer = { kind: "room", id: "m1" };
  context.renderChannels(ctx);
  assert.equal(el.memberTerminal.hidden, true);
  assert.equal(el.channels.querySelector(".channel-output"), null);
  assert.ok(!el.drawer.classList.contains("member-only"));
});

test("layout restores and persists the choice, with one default grid column, fixed hive and read-only chat", () => {
  const { context, el, orbit, linear, saved } = office();
  context.layoutRooms = context.drawWires = () => {};
  el.office = {};
  assert.equal(el.floor.dataset.layout, "linear");
  orbit.onclick();
  assert.equal(saved(), "orbit");
  assert.equal(orbit.getAttribute("aria-pressed"), "true");
  linear.onclick();
  assert.equal(saved(), "linear");
  assert.equal(el.floor.dataset.layout, "linear");
  const css = readFileSync(__dirname + "/../chat.css", "utf8");
  assert.match(css, /#hive \{ height: 226px; flex: 0 0 226px/);
  assert.match(css, /\.floor \{[^}]+grid-template-columns: minmax\(0, 1fr\)/);
  // Orbit is a canvas instead of columns: a frameless stage clips the world its camera moves.
  assert.match(css, /\.stage \{[^}]*overflow: hidden; cursor: grab; touch-action: none/);
  assert.match(css, /\.stage > \.floor \{ position: absolute;[^}]*transform-origin: 0 0/);
  const html = readFileSync(__dirname + "/../chat.html", "utf8");
  assert.equal(html.match(/<input|<textarea|contenteditable/g).length, 1);
  assert.match(html, /<input id="side-search-input"/);
  const rect = (left, top) => ({ left, top, width: 100, height: 100 });
  assert.equal(context.wirePath(rect(10, 0), rect(142, 0), rect(0, 0)), "M110 50 H142");
  assert.equal(context.wirePath(rect(10, 0), rect(10, 132), rect(0, 0)), "M60 100 V132");
});

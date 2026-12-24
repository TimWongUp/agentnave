"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../chat-timeline.js"), "utf8");
const events = fs.readFileSync(path.join(__dirname, "../../../../tests/fixtures/app-files/timeline/valid-v1.jsonl"), "utf8").trim().split(/\r?\n/).map(JSON.parse);
const task = { cid: "c123", tid: "t456" };
const page = (events, snapshot = {}) => ({ v: 1, conversation_id: task.cid, task_id: task.tid, cursor: "abc", events,
  snapshot: { status: "running", turn_index: 2, ...snapshot } });
function fixture() {
  const requests = [];
  function h(tag, props, ...children) {
    return { tag, children, isConnected: true, dataset: {}, ...props,
      append(...kids) { this.children.push(...kids); }, replaceChildren(...kids) { this.children = kids; },
      get firstChild() { return this.children[0]; }, get lastChild() { return this.children.at(-1); },
      setAttribute(k, v) { this[k] = v; }, toggleAttribute(k, v) { this[k] = v; },
      getBoundingClientRect: () => ({ top: 0, bottom: 10, height: 10 }) };
  }
  const state = { scopeKey: "one", selected: "office", convVisible: true, unseen: 0, nodes: new Map() };
  const tl = { scrollTop: 150, scrollHeight: 2000, getBoundingClientRect: () => ({ top: 0 }) };
  const context = { h, state, el: { tl }, document: {}, AbortController,
    AN: { fetchJson(url, { signal }) { return new Promise(resolve => requests.push({ url, signal, resolve })); } },
    setText(node, text) { node.text = text; }, setHidden(node, on) { node.hidden = on; }, setAttr(node, key, value) { node[key] = value; }, L: zh => zh, steerDelivery: value => value, nearBottom: () => false,
    updateJump() {}, reconcile(node, children) { node.children = children; tl.scrollTop = 800; } };
  vm.runInNewContext(source, context);
  const api = context.ChatTimeline;
  // A recorded task nobody has answered keeps its steps under the dispatch, where only the reader opens them.
  function mount(open = true, thread = "desk") {
    const message = { id: "c123:task:t456:prompt", conversation: task.cid, task_id: task.tid, kind: "prompt", has_timeline: true, thread: { kind: thread } };
    const rec = { id: message.id, el: h("div"), message };
    state.nodes.set(message.id, rec);
    api.sync(rec, message);
    if (open) rec.flow?.section.firstChild.onclick();
    return rec;
  }
  return { api, state, mount, requests, tl };
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test("golden file folds reverse completions by ID, keeps a single final and resets the cursor", () => {
  const { api } = fixture();
  const flow = { ...task };
  api.merge(flow, page(events.slice(0, 5)));
  assert.equal(flow.items.get(events[2].item_id).state, "running");
  assert.equal(flow.items.get(events[3].item_id).state, "failed");
  api.merge(flow, page(events, { status: "succeeded", final: { output: "你好，世界" } }));
  const rows = api.rows(flow);
  assert.equal(rows.filter(e => e.kind === "final").length, 1);
  assert.equal(rows.filter(e => e.kind === "assistant").length, 0);
  assert.equal(rows.find(e => e.kind === "tools").tools[0].data.exit_code, 0);
  assert.equal(rows.find(e => e.kind === "tool").data.exit_code, 1);
  assert.equal(rows.filter(e => e.kind === "gap").length, 1);
  api.merge(flow, { ...page([events[0]]), reset: true });
  assert.equal(flow.items.size, 1);
  assert.equal(flow.seq, 1);
});

test("a zero-byte ACK updates the existing steer, keeps folds and preserves a reader's position", async () => {
  const { api, mount, requests, tl, state } = fixture();
  const flow = mount().flow;
  const steer = { steer_id: "s", sent_at: events[1].at, message: "also" };
  requests[0].resolve(page(events.slice(0, 6), { steers: [{ ...steer, delivery_status: "delivery_unknown" }] }));
  await tick();
  const node = flow.nodes.get("steer:s"), group = flow.nodes.get(`tools:${events[2].item_id}`);
  assert.equal(node.firstChild.text, "主管插话 · delivery_unknown");
  assert.equal(group.open, false);
  group.open = true;
  api.refresh();
  assert.match(requests[1].url, /\/after\/abc$/);
  requests[1].resolve(page([], { steers: [{ ...steer, delivery_status: "delivered_to_runtime" }] }));
  await tick();
  assert.equal(flow.nodes.get("steer:s"), node);
  assert.equal(node.firstChild.text, "主管插话 · delivered_to_runtime");
  assert.equal(flow.nodes.get(`tools:${events[2].item_id}`).open, true);
  assert.equal(state.unseen, 0);
  api.refresh();
  requests[2].resolve(page(events.slice(6), { steers: [steer] }));
  await tick();
  assert.ok(state.unseen > 0);
  assert.equal(tl.scrollTop, 150);
});

test("an expanded group stays open when an earlier call finishes last", async () => {
  const { api, mount, requests } = fixture();
  const flow = mount().flow;
  const done = { ...events[4], state: "succeeded", data: { exit_code: 0 } };
  requests[0].resolve(page([...events.slice(0, 4), done]));
  await tick();
  flow.nodes.get(`tools:${done.item_id}`).open = true;
  api.refresh();
  requests[1].resolve(page([events[5]]));
  await tick();
  const combined = flow.nodes.get(`tools:${events[2].item_id}`);
  assert.equal(combined.open, true);
  assert.equal(combined.toolIds.length, 2);
});

test("group fetch is explicit, never opens peers or meetings, and drops late responses after switching", async () => {
  const { api, mount, requests, state } = fixture();
  assert.equal(mount(true, "room").flow, undefined);
  const rec = mount(false);
  assert.equal(requests.length, 0);
  const toggle = rec.el.firstChild.firstChild;
  toggle.onclick();
  assert.equal(requests.length, 1);
  toggle.onclick();
  assert.ok(requests[0].signal.aborted);
  toggle.onclick();
  state.scopeKey = "another";
  api.refresh();
  assert.ok(requests[1].signal.aborted);
  for (const req of requests) req.resolve(page(events));
  await tick();
  assert.equal(rec.flow.nodes.size, 0);
  assert.doesNotMatch(source, /innerHTML|\.post\(|method:\s*['"]POST|<textarea|contenteditable/i);
});

test("permanent gaps survive empty pages but an unfinished final line can recover", () => {
  const { api } = fixture();
  const flow = { ...task };
  api.merge(flow, { ...page([]), incomplete: true, damaged: true });
  api.merge(flow, page([]));
  assert.equal(api.rows(flow).at(-1).kind, "gap");
  api.merge(flow, { ...page([]), reset: true, incomplete: true });
  api.merge(flow, page([events[0]]));
  assert.equal(api.rows(flow).at(-1).kind, "thinking");
});

test("an active lead still polls after a saved empty turn, settled streams stop even without a finish", async () => {
  const { api, mount, requests } = fixture();
  const rec = mount();
  rec.message.delegation = { invocation_id: "x" };
  requests[0].resolve(page([], { status: "succeeded", waiting_for_children: true }));
  await tick();
  api.refresh();
  assert.equal(requests.length, 2);
  requests[1].resolve(page([{ ...events[0], kind: "phase", data: { phase: "waiting_children" } }], { status: "succeeded", waiting_for_children: true }));
  await tick();
  assert.equal(rec.flow.items.size, 1);
  api.refresh();
  requests[2].resolve(page([{ ...events[1], kind: "gap", data: { reason: "overflow" } }], { status: "succeeded" }));
  await tick();
  api.refresh();
  assert.equal(requests.length, 3);
});

test("wrong task and mixed event payloads cannot populate an open task", async () => {
  const { api, mount, requests } = fixture();
  const flow = mount().flow;
  requests[0].resolve({ ...page(events), task_id: "foreign" });
  await tick();
  assert.equal(flow.nodes.size, 0);
  api.refresh();
  requests[1].resolve(page(events.map(e => ({ ...e, conversation_id: "other" }))));
  await tick();
  assert.equal(flow.nodes.size, 0);
});

// The same module on the page's real message nodes: which bubble holds the steps, and what is left once a task ends.
function conversation() {
  const page = require("./helpers/dom.cjs").createPage({});
  const { context, add, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  Object.defineProperty(proto, "isConnected", { configurable: true, get() { return document.documentElement.contains(this); } });
  Object.assign(proto, {
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
  });
  const tl = Object.assign(add("div"), { scrollTop: 0, scrollHeight: 900, clientHeight: 400 });
  const requests = [];
  const state = { nodes: new Map(), expanded: new Set(), peers: new Set(), drawer: { kind: "channel", lead: null },
    scopeKey: "one", selected: "office", convVisible: true, unseen: 0 };
  Object.assign(context, context.AN, { AbortController, state, el: { tl }, nearBottom: () => true, updateJump() {}, deskChar: () => "codex",
    ART: { ...context.AN.art, character: () => "codex", head: () => add("span"), version: () => 1 } });
  context.AN.fetchJson = (url, { signal }) => new Promise(resolve => requests.push({ url, signal, resolve }));
  page.load("chat-messages.js");
  page.load("chat-timeline.js");
  const speaker = { role: "member", provider: "codex", model: "m" };
  const base = { conversation: "c123", desk: "x", thread: { kind: "desk", key: "x" }, visibility: "private", time: events[0].at, to: [] };
  const id = (tid, end) => `c123:task:${tid}:${end}`;
  const message = {
    prompt: (tid = "t456", has_timeline = true) => ({ ...base, id: id(tid, "prompt"), kind: "prompt", task_id: tid, turn_index: 1, text: "核对两份文件", has_timeline, speaker: { role: "manager" } }),
    // As the tray sends it: one typing bubble per desk, whatever the turn, and no task id of its own.
    typing: (tid = "t456", text = "片段", extra = {}) => ({ ...base, id: "typing:x:c123:", kind: "typing", text, tools: ["Read"], speaker, reply_to: id(tid, "prompt"), ...extra }),
    reply: (tid = "t456", text = "你好，世界") => ({ ...base, id: id(tid, "result"), kind: "reply", task_id: tid, status: "succeeded", text, speaker, reply_to: id(tid, "prompt") }),
    notice: (tid = "t456") => ({ ...base, id: id(tid, "result"), kind: "notice", task_id: tid, status: "failed", text: "失败", detail: "exit 1", speaker, reply_to: id(tid, "prompt") }),
    steer: (tid = "t456") => ({ ...base, id: id(tid, "steer:s"), kind: "steer", status: "delivered_to_runtime", text: "先看深色", speaker: { role: "manager" }, reply_to: id(tid, "prompt") }),
  };
  // One poll of the chat, as chat.js draws it.
  const draw = (...messages) => {
    const ctx = { c: { group: "ws", host: "pi", messages }, desks: new Map([["x", { key: "x", provider: "codex", role: "" }]]), rooms: new Map(), aliases: new Map(), sources: new Map(), delegations: new Map() };
    for (const m of messages) {
      let rec = state.nodes.get(m.id);
      if (!rec || rec.kind !== m.kind) state.nodes.set(m.id, (rec = context.createMessage(m)));
      context.updateMessage(rec, m, ctx, m.id);
    }
    const keep = messages.map((m) => m.id);
    for (const key of state.nodes.keys()) if (!keep.includes(key)) state.nodes.delete(key);
    tl.replaceChildren(...keep.map((key) => state.nodes.get(key).el));
    context.ChatTimeline.refresh();
  };
  const node = (m) => state.nodes.get(m.id);
  const answer = async (body) => { requests.at(-1).resolve(body); await tick(); };
  return { ...page, state, tl, requests, message, draw, node, answer, list: () => tl.querySelectorAll(".execution-flow"), shown: (n) => !n.hidden,
    // What a running bubble says: the one line on top, and the words below it.
    strip: (rec) => { assert.equal(rec.roll.children.length, 1, "one line, never a list"); return rec.roll.textContent; },
    words: (rec) => rec.stream.children.map((part) => part.textContent),
    // The entry under a message: null where nothing is offered.
    entry: (rec) => { const box = rec.el.querySelector(".execution"); return !box || box.hidden ? null : box.children[0]; } };
}

const at = (seq, kind, op, state, item, data = {}) => ({ ...events[0], seq, at: `2026-12-24T00:00:${String(seq).padStart(2, "0")}.000+00:00`, kind, op, state, item_id: item, data });
const work = [
  at(1, "thinking", "start", "running", "k1"),
  at(2, "thinking", "finish", "succeeded", "k1", { duration_ms: 1000 }),
  at(3, "assistant", "append", "running", "a1", { text: "先看**配色**" }),
  at(4, "tool", "start", "running", "t1", { category: "command", name: "Bash" }),
  at(5, "tool", "finish", "succeeded", "t1", { exit_code: 0, duration_ms: 240 }),
  at(6, "tool", "start", "running", "t2", { category: "file", name: "Read" }),
  at(7, "assistant", "append", "running", "a2", { text: "两份文件" }),
  at(8, "assistant", "append", "running", "a2", { text: "都已核对" }),
];

test("a running bubble rolls its steps through one line and streams the words below, and the finished one holds the result alone", async () => {
  const c = conversation();
  const { prompt, typing, reply } = c.message;
  c.draw(prompt(), typing());
  assert.equal(c.requests.length, 1, "a group follows what its members are doing without being asked");
  const live = c.node(typing());
  // Until the record is read, the bubble says what the poll knows.
  assert.deepEqual([c.strip(live), c.words(live)], ["Read", ["片段"]]);
  const seen = [];
  for (const [upto, line, words] of [
    [1, "思考中", ["片段"]],
    [3, "思考", ["先看配色"]],
    [4, "Bash", ["先看配色"]],
    [5, "Bash", ["先看配色"]],
    [7, "Read", ["先看配色", "两份文件"]],
    [8, "Read", ["先看配色", "两份文件都已核对"]],
  ]) {
    if (upto > 1) c.draw(prompt(), typing());
    await c.answer(page(work.slice(seen.length, upto)));
    seen.push(...work.slice(seen.length, upto));
    assert.deepEqual([c.strip(live), c.words(live)], [line, words], `after ${upto} events`);
  }
  assert.equal(live.stream.querySelector("strong").textContent, "配色", "what it writes is formatted as it comes");
  assert.equal(live.roll.closest(".bub"), live.bub);
  assert.equal(live.stream.closest(".bub"), live.bub, "both are inside the bubble");
  assert.equal(live.bub.querySelector(".execution"), null, "and no tree of steps with them");
  // The whole record is folded below; unfolded it does not repeat the words that stream above.
  const toggle = c.entry(live);
  assert.deepEqual([toggle.textContent, toggle.getAttribute("aria-expanded"), c.shown(c.list()[0])], ["查看执行过程", "false", false]);
  toggle.onclick();
  assert.ok(c.shown(c.list()[0]) && c.list()[0].children.length > 2);
  assert.doesNotMatch(c.list()[0].textContent, /已核对/);
  toggle.onclick();

  // The record ends before the chat hears of it, then the result comes.
  c.draw(prompt(), typing());
  await c.answer(page([at(9, "tool", "finish", "succeeded", "t2", { duration_ms: 12 }), at(10, "phase", "finish", "", "p", { phase: "finished" })], { status: "succeeded", final: { output: "你好，世界" } }));
  assert.equal(c.strip(live), "Read");
  c.draw(prompt(), reply());
  const done = c.node(reply());
  assert.equal(done.md.textContent, "你好，世界");
  assert.equal(done.bub.querySelector(".run-strip, .run-text, .execution"), null, "only the result is left in the bubble");
  assert.doesNotMatch(done.bub.textContent, /Read|Bash|先看配色|都已核对/);
  assert.equal(c.shown(c.list()[0]), false, "the record stays folded");
  const entry = c.entry(done);
  assert.deepEqual([entry.textContent, entry.getAttribute("aria-expanded")], ["查看执行过程", "false"]);
  entry.onclick();
  assert.match(c.list()[0].textContent, /先看\*\*配色\*\*.*两份文件都已核对/, "unfolded, all of it is there");
  c.draw(prompt(), reply());
  assert.ok(c.shown(c.list()[0]), "and polls leave it open");
});

test("the line rolls: a new step pushes the old one up and one line is left, with less motion it just changes", () => {
  for (const reduced of [false, true]) {
    const c = conversation(), { prompt, typing } = c.message;
    const runs = [];
    c.context.ANMotion = { EASE_OUT: "ease", visibleAndFocused: () => true, reduced: () => reduced, ms: () => 0 };
    Object.getPrototypeOf(c.document.body).animate = function (frames) { const run = { frames, node: this, cancel() {} }; runs.push(run); return run; };
    c.draw(prompt(), typing("t456", "", { doing: "tool:Read", doing_since: events[0].at }));
    const { roll } = c.node(typing());
    c.draw(prompt(), typing("t456", "", { doing: "tool:Read", doing_since: events[0].at }));
    assert.equal(runs.length, 0, "the same step again is no news");
    c.draw(prompt(), typing("t456", "", { doing: "tool:Bash", doing_since: events[1].at }));
    if (!reduced) {
      assert.deepEqual([runs.length, runs[0].node === roll, runs[0].frames[1].transform], [1, true, "translateY(-20px)"]);
      assert.deepEqual(roll.children.map((n) => n.textContent), ["Read", "Bash"]);
      runs[0].onfinish();
    }
    assert.equal(runs.length, reduced ? 0 : 1);
    assert.equal(c.strip(c.node(typing())), "Bash");
  }
  const css = fs.readFileSync(path.join(__dirname, "../chat-timeline.css"), "utf8");
  assert.match(css, /\.run-window \{[^}]*height: 20px; overflow: hidden/);
  assert.match(css, /\.run-step \{[^}]*height: 20px;[^}]*white-space: nowrap/);
  assert.match(source + fs.readFileSync(path.join(__dirname, "../chat-messages.js"), "utf8"), /const STEP_LINE = 20;/);
  assert.match(css, /\.run-text \{[^}]*max-height: [^;]+;[^}]*overflow: hidden auto/, "a long run scrolls inside its bubble");
});

test("only a task that is running or left a record offers its execution", async () => {
  const c = conversation();
  const { prompt, typing, reply, notice } = c.message;
  const old = prompt("t1", false), recorded = prompt("t2");
  c.draw(old, reply("t1"), recorded, reply("t2"), prompt("t3", false), notice("t3"));
  assert.equal(c.requests.length, 0, "asking costs nothing: the tray says which are there");
  assert.equal(c.entry(c.node(reply("t1"))), null);
  assert.equal(c.entry(c.node(reply("t2"))).textContent, "查看执行过程");
  assert.equal(c.entry(c.node(prompt("t3", false))), null);
  // A tray that does not say yet: nothing is promised.
  const silent = { ...prompt("t4") };
  delete silent.has_timeline;
  c.draw(silent, reply("t4"));
  assert.equal(c.entry(c.node(reply("t4"))), null);

  // A running task has the entry before its first step is written, and an empty one says so instead of an error.
  const run = conversation();
  run.draw(prompt("t456", false), typing());
  await run.answer({ ...page([]), missing: true });
  const live = run.node(typing());
  run.entry(live).onclick();
  assert.match(run.list()[0].textContent, /还没有记录/);
  assert.doesNotMatch(run.list()[0].textContent, /不可用/);
  // It ended without ever writing one: the entry goes with the run, even though it was open.
  run.draw(prompt("t456", false), reply());
  assert.equal(run.entry(run.node(reply())), null);
  assert.equal(run.shown(run.list()[0]), false);

  // Damage is still told.
  const bad = conversation();
  bad.draw(prompt(), reply());
  bad.entry(bad.node(reply())).onclick();
  await bad.answer({ ...page([], { status: "succeeded" }), missing: false, incomplete: true });
  assert.match(bad.list()[0].textContent, /部分执行过程不可用/);
});

test("a finished task opens folded and unread, and what the reader opened stays open", async () => {
  const past = conversation();
  past.draw(past.message.prompt(), past.message.reply());
  assert.equal(past.requests.length, 0);
  assert.equal(past.shown(past.list()[0]), false);
  assert.equal(past.list()[0].closest(".msg"), past.node(past.message.reply()).el);

  const c = conversation();
  const { prompt, typing, reply, steer } = c.message;
  c.draw(prompt("t456", false));
  assert.equal(c.requests.length, 0);
  assert.equal(c.entry(c.node(prompt())), null, "a task that has not started has no steps to follow");
  c.draw(prompt(), steer(), typing());
  const live = c.node(typing());
  c.entry(live).onclick();
  const steers = [{ steer_id: "s", sent_at: events[1].at, message: "先看深色", delivery_status: "delivered_to_runtime" }];
  await c.answer(page(events, { steers, status: "succeeded", final: { output: "你好，世界" } }));
  assert.equal(c.list()[0].closest(".msg"), live.el);
  assert.equal(c.node(steer()).el.hasAttribute("data-timeline-covered"), false, "the supervisor's words keep their own bubble");
  assert.equal(c.list()[0].querySelector('[data-kind="steer"]'), null);
  c.draw(prompt(), steer(), reply());
  assert.ok(c.shown(c.list()[0]));
  assert.equal(c.list()[0].closest(".bub"), null);
  assert.equal(c.list()[0].closest(".msg"), c.node(reply()).el);
  assert.ok(c.list()[0].querySelector('[data-kind="steer"]'), "the finished record has them in their place");
  assert.equal(c.node(reply()).md.textContent, "你好，世界");
  assert.doesNotMatch(c.list()[0].textContent, /你好，世界/, "the result is told once");
});

test("a desk's next turn takes over the typing bubble without the last one's steps or words", async () => {
  const c = conversation();
  const { prompt, typing, reply } = c.message;
  c.draw(prompt(), typing());
  const live = c.node(typing());
  await c.answer(page(work));
  assert.deepEqual(c.words(live), ["先看配色", "两份文件都已核对"]);
  c.draw(prompt(), reply(), prompt("t457"), typing("t457", "第二轮"));
  assert.equal(c.node(typing()), live, "the bubble is the same one");
  assert.deepEqual([c.strip(live), c.words(live)], ["Read", ["第二轮"]]);
  assert.equal(live.el.querySelectorAll(".execution").length, 1);
  assert.equal(live.el.querySelector(".execution"), c.node(prompt("t457")).flow.section);
  assert.equal(c.node(reply()).el.querySelector(".execution"), c.node(prompt()).flow.section);
});

test("a task that ends with only a notice keeps its steps under the dispatch, folded and in a bubble", async () => {
  const c = conversation();
  const { prompt, typing, notice } = c.message;
  c.draw(prompt(), typing());
  await c.answer(page(events.slice(0, 5)));
  c.draw(prompt(), notice());
  const [list] = c.list();
  assert.equal(list.closest(".msg"), c.node(prompt()).el);
  assert.equal(c.shown(list), false);
  assert.ok(c.entry(c.node(prompt())));
  const css = fs.readFileSync(path.join(__dirname, "../chat-timeline.css"), "utf8");
  const bubble = /^\.execution-flow \{([^}]*)\}/m.exec(css)[1];
  assert.match(bubble, /border-radius: 6px; background: var\(--im-member\)/);
  assert.match(bubble, /padding: 4px var\(--pad\)/);
});

test("every running member of a group has its own line and words, and each closes when its own answer comes", async () => {
  const c = conversation();
  const { prompt, typing, reply } = c.message;
  const other = (m) => ({ ...m, desk: "y", id: m.id.replace("x:c123", "y:c123") });
  const second = other(typing("t457", "另一位"));
  c.draw(prompt(), prompt("t457"), typing(), second);
  assert.deepEqual(c.requests.map((r) => r.url.split("/").at(-1)), ["t456", "t457"]);
  c.requests[0].resolve(page(work));
  await tick();
  assert.deepEqual([typing(), second].map((m) => c.words(c.node(m)).at(-1)), ["两份文件都已核对", "另一位"]);
  assert.deepEqual(c.list().map((list) => [list.closest(".msg"), c.shown(list)]), [[c.node(typing()).el, false], [c.node(second).el, false]]);
  c.draw(prompt(), prompt("t457"), reply(), second);
  assert.deepEqual(c.list().map((list) => list.closest(".msg")), [c.node(reply()).el, c.node(second).el]);
  assert.deepEqual(c.words(c.node(second)), ["另一位"]);
});

test("steps that come in above what is being read do not move it, and a member just picked is brought into view all the way", async () => {
  // [the running bubble's box before, its height after, whether a message was just picked, how far the list scrolls to make up]
  for (const [box, after, pick, moved] of [
    [{ top: -300, bottom: -100, height: 200 }, 260, false, 60],
    [{ top: 100, bottom: 300, height: 200 }, 260, false, 0],
    [{ top: 100, bottom: 300, height: 200 }, 260, true, "picked"],
  ]) {
    const c = conversation();
    const { prompt, typing } = c.message;
    c.draw(prompt(), typing());
    c.context.nearBottom = () => pick; // the end of the list does not take a picked message away either
    if (pick) c.state.flashId = prompt().id;
    c.tl.scrollTop = 1000;
    let grown = false;
    const draw = c.context.drawTyping;
    c.context.drawTyping = (rec) => { draw(rec); grown = true; };
    const live = c.node(typing()).el;
    c.node(prompt()).el.scrollIntoView = () => { c.tl.scrollTop = "picked"; };
    Object.getPrototypeOf(c.document.body).getBoundingClientRect = function () {
      return this === live ? (grown ? { ...box, height: after } : box) : { top: 0, bottom: 400 };
    };
    await c.answer(page(events.slice(0, 5)));
    assert.equal(pick ? c.tl.scrollTop : c.tl.scrollTop - 1000, moved);
  }
});

test("someone reading inside the steps lands on the result, someone below them does not move", async () => {
  // Where the running bubble was, where the finished one lands, and how far the reader is moved. The view is 0–400.
  for (const [was, now, moved] of [
    [{ top: -300, bottom: 500 }, { top: -300, bottom: -200 }, -312],
    [{ top: -900, bottom: -100 }, { top: -900, bottom: -800 }, -700],
    [{ top: 40, bottom: 500 }, { top: 40, bottom: 140 }, 0],
  ]) {
    const c = conversation();
    const { prompt, typing, reply } = c.message;
    c.draw(prompt(), typing());
    await c.answer(page(events.slice(0, 6)));
    c.tl.scrollTop = 1000;
    const rects = [was, now, { top: 0, bottom: 400 }];
    Object.getPrototypeOf(c.document.body).getBoundingClientRect = () => rects.shift();
    c.draw(prompt(), reply());
    assert.equal(c.tl.scrollTop - 1000, moved);
  }
});

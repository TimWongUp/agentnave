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
      setAttribute(k, v) { this[k] = v; }, toggleAttribute(k, v) { this[k] = v; } };
  }
  const state = { scopeKey: "one", selected: "office", convVisible: true, unseen: 0, nodes: new Map() };
  const tl = { scrollTop: 150, scrollHeight: 2000 };
  const context = { h, state, el: { tl }, document: {}, AbortController,
    AN: { fetchJson(url, { signal }) { return new Promise(resolve => requests.push({ url, signal, resolve })); } },
    setText(node, text) { node.text = text; }, L: zh => zh, steerDelivery: value => value, nearBottom: () => false,
    updateJump() {}, reconcile(node, children) { node.children = children; tl.scrollTop = 800; } };
  vm.runInNewContext(source, context);
  const api = context.ChatTimeline;
  function mount(desk = true, thread = "desk") {
    const message = { id: "c123:task:t456:prompt", conversation: task.cid, task_id: task.tid, kind: "prompt", thread: { kind: thread } };
    const rec = { id: message.id, el: h("div"), message };
    state.nodes.set(message.id, rec);
    api.sync(rec, message, desk);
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

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

const source = name => readFileSync(`${__dirname}/../${name}`, "utf8");

function bubble(fetch) {
  function h(tag, attributes, ...children) {
    const tokens = new Set();
    return {
      tag, children, ...attributes, dataset: {}, listeners: {},
      isConnected: true, offsetParent: {}, scrollHeight: 1,
      classList: { toggle(name, yes) { if (yes) tokens.add(name); else tokens.delete(name); } },
      addEventListener(name, fn) { this.listeners[name] = fn; },
      setAttribute() {}, toggleAttribute() {},
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
    };
  }
  const state = { expanded: new Set(), messageBodies: new Map() };
  const announce = { textContent: "" };
  const context = vm.createContext({
    AN: { L: zh => zh }, state, fetch, h, L: zh => zh, setInterval() {},
    document: { getElementById: () => announce },
  });
  const chat = source("chat.js");
  vm.runInContext(chat.slice(0, chat.indexOf("function measureAll")), context);
  vm.runInContext(source("message-body.js"), context);
  vm.runInContext(source("chat-messages.js"), context);
  const message = {
    id: "msg", kind: "reply", conversation: "conv", text: "preview",
    truncated: true, full_chars: 9000, body_locator: { kind: "entry", position: 0 },
  };
  const record = context.createMessage(message);
  Object.assign(record, { id: message.id, message, bodyKey: context.bodyKey(message) });
  context.renderMessageBody(record, message, false);
  context.applyFolds([record]);
  return { record, state, announce, click: () => record.more.listeners.click() };
}

test("a truncated message stays expandable at wide width and fetches its body only once", async () => {
  const requests = [];
  const { record, click } = bubble(async path => {
    requests.push(path);
    return { ok: true, json: async () => ({ text: "preview\n...\noriginal ending 🪶" }) };
  });
  assert.equal(record.more.hidden, false);
  assert.equal(record.text, "preview");
  assert.deepEqual(requests, []);
  await click();
  assert.match(record.text, /original ending 🪶/);
  assert.equal(record.more.textContent, "收起");
  await click();
  assert.equal(record.text, "preview");
  await click();
  assert.match(record.text, /original ending 🪶/);
  assert.deepEqual(requests, ["/app/conversations/conv/body/entry/0"]);
});

test("a failed load preserves the preview and retries via the same button", async () => {
  let fail = true;
  const { record, announce, click } = bubble(async () => ({
    ok: !fail, json: async () => ({ text: "full" }),
  }));
  await click();
  assert.equal(record.text, "preview");
  assert.equal(record.more.textContent, "重试全文");
  assert.match(announce.textContent, /加载失败/);
  fail = false;
  await click();
  assert.equal(record.text, "full");
});

test("an old fetch cannot fill the cache after changing conversations", async () => {
  let finish;
  const { record, state, click } = bubble(() => new Promise(resolve => { finish = resolve; }));
  const pending = click();
  state.messageBodies = new Map();
  state.expanded.clear();
  finish({ ok: true, json: async () => ({ text: "old conversation" }) });
  await pending;
  assert.equal(state.messageBodies.size, 0);
  assert.equal(state.expanded.size, 0);
  assert.equal(record.text, "preview");
});

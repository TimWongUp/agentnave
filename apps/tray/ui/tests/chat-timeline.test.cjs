"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../chat-timeline.js"), "utf8");
const events = fs
  .readFileSync(path.join(__dirname, "../../../../tests/fixtures/app-files/timeline/valid-v1.jsonl"), "utf8")
  .trim()
  .split(/\r?\n/)
  .map(JSON.parse);
const task = { cid: "c123", tid: "t456" };
const page = (list, snapshot = {}) => ({
  v: 1,
  conversation_id: task.cid,
  task_id: task.tid,
  cursor: "abc",
  events: list,
  snapshot: { status: "running", turn_index: 2, ...snapshot },
});
const tick = () => new Promise((resolve) => setImmediate(resolve));

function createTimelineEnv({ io = false } = {}) {
  const pageObj = require("./helpers/dom.cjs").createPage({});
  const { context, add, document } = pageObj;
  const proto = Object.getPrototypeOf(document.body);
  Object.defineProperty(proto, "isConnected", {
    configurable: true,
    get() {
      return document.documentElement.contains(this);
    },
  });
  Object.assign(proto, {
    contains(node) {
      for (; node; node = node.parentNode) if (node === this) return true;
      return false;
    },
    getBoundingClientRect: () => ({ top: 0, bottom: 20, height: 20 }),
  });
  const tl = Object.assign(add("div"), { scrollTop: 0, scrollHeight: 900, clientHeight: 400 });
  tl.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 });
  const requests = [];
  const foldCalls = [];
  const state = {
    nodes: new Map(),
    expanded: new Set(),
    peers: new Set(),
    drawer: { kind: "channel", lead: null },
    scopeKey: "one",
    selected: "office",
    convVisible: true,
    unseen: 0,
    messageBodies: new Map(),
  };
  let ioCallback = null;
  const ioTargets = new Set();
  const FakeIO = io
    ? class IntersectionObserver {
        constructor(cb) {
          ioCallback = cb;
        }
        observe(target) {
          ioTargets.add(target);
        }
        unobserve(target) {
          ioTargets.delete(target);
        }
        disconnect() {
          ioTargets.clear();
        }
      }
    : undefined;
  Object.assign(context, context.AN, {
    AbortController,
    IntersectionObserver: FakeIO,
    state,
    el: { tl },
    nearBottom: () => true,
    updateJump() {},
    applyFolds(records) {
      foldCalls.push([...records]);
      for (const rec of records) {
        if (!rec.more || !rec.bub || (rec.kind === "notice" && !rec.el.classList.contains("has-progress"))) continue;
        const open = state.expanded.has(rec.id);
        const overflows = rec.message?.truncated === true || (rec.bub.scrollHeight || 0) > 326;
        rec.more.hidden = !overflows;
        rec.more.textContent = open ? "收起" : "展开全文";
        rec.bub.classList.toggle("fold", !open && overflows);
      }
    },
    deskChar: () => "codex",
    ART: { ...context.AN.art, character: () => "codex", head: () => add("span"), version: () => 1 },
  });
  context.AN.fetchJson = (url, { signal }) => new Promise((resolve, reject) => requests.push({ url, signal, resolve, reject }));
  pageObj.load("chat-messages.js");
  pageObj.load("chat-timeline.js");
  const speaker = { role: "member", provider: "codex", model: "m" };
  const base = { conversation: "c123", desk: "x", thread: { kind: "desk", key: "x" }, visibility: "private", time: events[0].at, to: [] };
  const id = (tid, end) => `c123:task:${tid}:${end}`;
  const message = {
    prompt: (tid = "t456", has_timeline = true, extra = {}) => ({
      ...base,
      id: id(tid, "prompt"),
      kind: "prompt",
      task_id: tid,
      turn_index: 1,
      text: "核对两份文件",
      has_timeline,
      speaker: { role: "manager" },
      ...extra,
    }),
    typing: (tid = "t456", text = "片段", extra = {}) => ({
      ...base,
      id: "typing:x:c123:",
      kind: "typing",
      task_id: tid,
      text,
      tools: ["Read"],
      speaker,
      reply_to: id(tid, "prompt"),
      ...extra,
    }),
    reply: (tid = "t456", text = "你好，世界", extra = {}) => ({
      ...base,
      id: id(tid, "result"),
      kind: "reply",
      task_id: tid,
      status: "succeeded",
      text,
      speaker,
      reply_to: id(tid, "prompt"),
      ...extra,
    }),
    notice: (tid = "t456", extra = {}) => ({
      ...base,
      id: id(tid, "result"),
      kind: "notice",
      task_id: tid,
      status: "failed",
      text: "失败",
      detail: "exit 1",
      speaker,
      reply_to: id(tid, "prompt"),
      ...extra,
    }),
  };
  const draw = (...messages) => {
    const ctx = {
      c: { group: "ws", host: "pi", messages },
      desks: new Map([["x", { key: "x", provider: "codex", role: "" }]]),
      rooms: new Map(),
      aliases: new Map(),
      sources: new Map(),
      delegations: new Map(),
    };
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
  const answer = async (body, index = -1) => {
    requests.at(index).resolve(body);
    await tick();
  };
  const intersect = (target, isIntersecting = true) => {
    ioCallback?.([{ target, isIntersecting }]);
  };
  return {
    ...pageObj,
    api: context.ChatTimeline,
    state,
    tl,
    requests,
    foldCalls,
    ioTargets,
    intersect,
    message,
    draw,
    node,
    answer,
    strip: (rec) => {
      assert.equal(rec.roll.children.length, 1, "one line, never a list");
      return rec.roll.textContent;
    },
    plain: (node) => {
      const read = (cur) =>
        (cur.childNodes || [])
          .map((child) => (child.tagName ? (child.classList?.contains?.("seg-at") ? "" : read(child)) : child.text))
          .join("");
      return read(node);
    },
    words: (rec) =>
      rec.stream.children.map((part) => {
        const read = (cur) =>
          (cur.childNodes || [])
            .map((child) => (child.tagName ? (child.classList?.contains?.("seg-at") ? "" : read(child)) : child.text))
            .join("");
        return read(part);
      }),
    progressWords: (rec) =>
      rec.progress.hidden
        ? []
        : rec.progress.children.map((part) => {
            const read = (cur) =>
              (cur.childNodes || [])
                .map((child) => (child.tagName ? (child.classList?.contains?.("seg-at") ? "" : read(child)) : child.text))
                .join("");
            return read(part);
          }),
  };
}

const at = (seq, kind, op, state, item, data = {}) => ({
  ...events[0],
  seq,
  at: `2026-12-24T00:00:${String(seq).padStart(2, "0")}.000+00:00`,
  kind,
  op,
  state,
  item_id: item,
  data,
});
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

test("golden file merges append chunks, deduplicates matching final assistant text, and resets cursor", () => {
  const { api } = createTimelineEnv();
  const flow = { ...task };
  api.merge(flow, page(events.slice(0, 5)));
  assert.equal(flow.items.get(events[2].item_id).state, "running");
  assert.equal(flow.items.get(events[3].item_id).state, "failed");
  api.merge(flow, page(events, { status: "succeeded", final: { output: "你好，世界" } }));
  assert.deepEqual(
    [...api.progress(flow, { kind: "reply", message: { text: "你好，世界" } })],
    [],
    "final text identical to the sole assistant entry leaves no duplicate intermediate text",
  );
  assert.deepEqual(
    [...api.progress(flow, { kind: "reply", message: { text: "最终交付" } })].map((item) => item.text),
    ["你好，世界"],
  );
  api.merge(flow, { ...page([events[0]]), reset: true });
  assert.equal(flow.items.size, 1);
  assert.equal(flow.seq, 1);
});

test("permanent gaps survive empty pages and reset recovers from an incomplete tail", () => {
  const { api } = createTimelineEnv();
  const flow = { ...task };
  api.merge(flow, { ...page([]), incomplete: true, damaged: true });
  api.merge(flow, page([]));
  assert.equal(flow.incomplete, true);
  api.merge(flow, { ...page([]), reset: true, incomplete: true });
  api.merge(flow, page([events[0]]));
  assert.equal(flow.incomplete, false);
  assert.equal(flow.items.get(events[0].item_id).kind, "thinking");
});

test("running bubble rolls one line and streams intermediate text, then transitions into progress + divider + result with no execution drawer", async () => {
  const c = createTimelineEnv();
  const { prompt, typing, reply } = c.message;
  c.draw(prompt(), typing());
  assert.equal(c.requests.length, 1);
  const live = c.node(typing());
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
  assert.equal(live.stream.querySelector("strong").textContent, "配色");
  assert.equal(c.tl.querySelector(".execution, .execution-flow"), null, "execution drawer is completely removed");
  assert.doesNotMatch(c.tl.textContent, /查看执行过程|收起执行过程|View execution|Hide execution/);

  // Task finishes: reply synchronously keeps already-loaded intermediate text above divider + final result.
  c.draw(prompt(), reply());
  const done = c.node(reply());
  assert.deepEqual(c.progressWords(done), ["先看配色", "两份文件都已核对"]);
  assert.equal(done.divider.hidden, false);
  assert.equal(c.plain(done.md), "你好，世界");
  assert.equal(done.md.querySelector(".seg-at")?.textContent, c.context.clock(events[0].at));
  assert.equal(done.bub.querySelector(".run-strip, .run-text, .execution"), null);
  assert.ok(done.progress.closest(".bub") === done.bub && done.divider.closest(".bub") === done.bub);
  assert.ok(done.bub.children.indexOf(done.progress) < done.bub.children.indexOf(done.divider));
  assert.ok(done.bub.children.indexOf(done.divider) < done.bub.children.indexOf(done.md));

  // Catch-up page brings final assistant message identical to final result: deduplicated, not shown twice.
  await c.answer(
    page(
      [
        at(9, "assistant", "finish", "succeeded", "a-final", { text: "你好，世界" }),
        at(10, "phase", "finish", "", "p", { phase: "finished" }),
      ],
      { status: "succeeded", final: { output: "你好，世界" } },
    ),
  );
  assert.deepEqual(c.progressWords(done), ["先看配色", "两份文件都已核对"]);
  assert.equal(done.divider.hidden, false);
  const countBefore = c.requests.length;
  c.draw(prompt(), reply());
  assert.equal(c.requests.length, countBefore, "settled task stops polling");
});

test("the line rolls: a new step pushes the old one up and one line is left, with less motion it just changes", () => {
  for (const reduced of [false, true]) {
    const c = createTimelineEnv();
    const { prompt, typing } = c.message;
    const runs = [];
    c.context.ANMotion = { EASE_OUT: "ease", visibleAndFocused: () => true, reduced: () => reduced, ms: () => 0 };
    Object.getPrototypeOf(c.document.body).animate = function (frames) {
      const run = { frames, node: this, cancel() {} };
      runs.push(run);
      return run;
    };
    c.draw(prompt(), typing("t456", "", { doing: "tool:Read", doing_since: events[0].at }));
    const { roll } = c.node(typing());
    c.draw(prompt(), typing("t456", "", { doing: "tool:Read", doing_since: events[0].at }));
    assert.equal(runs.length, 0);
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
  assert.match(css, /\.run-text \{[^}]*max-height: [^;]+;[^}]*overflow: hidden auto/);
  assert.doesNotMatch(css, /\.execution-flow|\.execution\b|data-timeline-covered/);
});

test("finished tasks load intermediate text on demand only when visible, skip old tasks and meetings, and drop late responses after switching", async () => {
  const c = createTimelineEnv({ io: true });
  const { prompt, reply } = c.message;
  // t1: legacy task (no timeline); t2 & t3: recorded finished tasks; r1: meeting room reply
  const roomPrompt = { ...prompt("r1", true), thread: { kind: "room", id: "m1" } };
  const roomReply = { ...reply("r1", "会议答复"), thread: { kind: "room", id: "m1" } };
  c.draw(prompt("t1", false), reply("t1", "旧结果"), prompt("t2", true), reply("t2", "结果二"), prompt("t3", true), reply("t3", "结果三"), roomPrompt, roomReply);
  assert.equal(c.requests.length, 0, "opening a long conversation must not fetch offscreen finished records up front");
  assert.equal(c.ioTargets.has(c.node(reply("t1", "旧结果")).el), false, "legacy tasks are never observed");
  assert.equal(c.ioTargets.has(c.node(roomReply).el), false, "meetings are never observed");
  assert.equal(c.ioTargets.has(c.node(reply("t2", "结果二")).el), true);
  assert.equal(c.ioTargets.has(c.node(reply("t3", "结果三")).el), true);

  // Only t2 enters the viewport -> only t2 is fetched.
  c.intersect(c.node(reply("t2", "结果二")).el, true);
  assert.equal(c.requests.length, 1);
  assert.match(c.requests[0].url, /\/timeline\/t2$/);
  await c.answer(
    {
      ...page([at(1, "assistant", "finish", "succeeded", "a1", { text: "先查配置" })], { status: "succeeded", final: { output: "结果二" } }),
      task_id: "t2",
      events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "先查配置" }), task_id: "t2" }],
    },
    0,
  );
  const r2 = c.node(reply("t2", "结果二"));
  assert.deepEqual(c.progressWords(r2), ["先查配置"]);
  assert.equal(r2.divider.hidden, false);
  assert.equal(c.requests.length, 1, "t3 stays unfetched until visible");

  // t3 enters viewport, then user switches scope before response arrives -> aborted and dropped.
  c.intersect(c.node(reply("t3", "结果三")).el, true);
  assert.equal(c.requests.length, 2);
  c.state.scopeKey = "another";
  c.api.refresh();
  assert.ok(c.requests[1].signal.aborted);
  await c.answer(
    {
      ...page([], { status: "succeeded" }),
      task_id: "t3",
      events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "不应渲染" }), task_id: "t3" }],
    },
    1,
  );
  assert.deepEqual(c.progressWords(c.node(reply("t3", "结果三"))), []);
  assert.doesNotMatch(source, /innerHTML|\.post\(|method:\s*['"]POST|<textarea|contenteditable/i);
});

test("no divider when finished task has no intermediate text or only matches final output", async () => {
  const c = createTimelineEnv();
  const { prompt, reply } = c.message;
  c.draw(prompt("t1", true), reply("t1", "最终答案"));
  assert.equal(c.requests.length, 1);
  await c.answer({
    ...page([], { status: "succeeded", final: { output: "最终答案" } }),
    task_id: "t1",
    events: [
      { ...at(1, "tool", "finish", "succeeded", "tool-1", { name: "Read" }), task_id: "t1" },
      { ...at(2, "assistant", "finish", "succeeded", "a1", { text: "最终答案" }), task_id: "t1" },
    ],
  });
  const done = c.node(reply("t1", "最终答案"));
  assert.deepEqual(c.progressWords(done), []);
  assert.equal(done.progress.hidden, true);
  assert.equal(done.divider.hidden, true);
});

test("failed or cancelled tasks preserve intermediate text above the divider and keep the failure reason", async () => {
  // 1. Failure without partial output (notice only)
  const c = createTimelineEnv();
  const { prompt, typing, notice } = c.message;
  c.draw(prompt(), typing());
  await c.answer(page(work.slice(0, 7)));
  c.draw(prompt(), notice());
  const failed = c.node(notice());
  assert.ok(failed.el.classList.contains("has-progress"));
  assert.deepEqual(c.progressWords(failed), ["先看配色", "两份文件"]);
  assert.equal(failed.divider.hidden, false);
  assert.equal(failed.text_.textContent, "失败");
  assert.equal(failed.detail.textContent, "exit 1");

  // 2. Failure without any intermediate text keeps the compact notice pill with no divider
  const plain = createTimelineEnv();
  plain.draw(prompt("t2", false), notice("t2", { status: "cancelled", text: "已取消", detail: "用户中断" }));
  const cancelled = plain.node(notice("t2"));
  assert.equal(plain.requests.length, 0);
  assert.equal(cancelled.el.classList.contains("has-progress"), false);
  assert.equal(cancelled.divider.hidden, true);
  assert.equal(cancelled.text_.textContent, "已取消");

  // 3. Failure WITH partial output (reply + notice): reply holds progress, notice stays compact
  const partial = createTimelineEnv();
  const outReply = { ...c.message.reply("t3", "已完成一半"), id: "c123:task:t3:output", status: "failed" };
  const errNotice = c.message.notice("t3");
  partial.draw(prompt("t3", true), outReply, errNotice);
  assert.equal(partial.requests.length, 1);
  await partial.answer({
    ...page([], { status: "failed", final: { output: "已完成一半", error: "exit 1" } }),
    task_id: "t3",
    events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "先检查环境" }), task_id: "t3" }],
  });
  assert.deepEqual(partial.progressWords(partial.node(outReply)), ["先检查环境"]);
  assert.equal(partial.node(outReply).divider.hidden, false);
  assert.equal(partial.node(errNotice).el.classList.contains("has-progress"), false);
});

test("folded finished bubbles keep divider and final result visible across all four overflow combinations and failed long progress", async () => {
  const chatSrc = fs.readFileSync(path.join(__dirname, "../chat.js"), "utf8");
  const applyFoldsSrc = chatSrc.slice(chatSrc.indexOf("function applyFolds("), chatSrc.indexOf("function measureAll("));
  const css = fs.readFileSync(path.join(__dirname, "../chat-timeline.css"), "utf8");

  const runCase = async ({ kind = "reply", progHeight, bodyHeight, truncated = false, hasProgress = true }) => {
    const c = createTimelineEnv();
    c.context.FOLD_PX = 320;
    c.context.PROGRESS_FOLD_PX = 82;
    vm.runInContext(applyFoldsSrc, c.context);
    const { prompt, reply, notice } = c.message;
    const msg =
      kind === "notice"
        ? notice("t1", { status: "failed", text: "失败", detail: "测试失败原因", has_timeline: hasProgress })
        : reply("t1", "最终结论开头", { truncated, has_timeline: hasProgress });
    c.draw(prompt("t1", hasProgress), msg);
    const rec = c.node(msg);
    rec.el.offsetParent = c.tl;
    rec.progress.scrollHeight = progHeight;
    if (rec.md) rec.md.scrollHeight = bodyHeight;
    if (rec.detail) rec.detail.scrollHeight = bodyHeight;
    rec.bub.scrollHeight = progHeight + bodyHeight + 24;
    if (hasProgress) {
      await c.answer({
        ...page([], { status: kind === "notice" ? "failed" : "succeeded", final: { output: kind === "notice" ? "" : "最终结论开头", truncated } }),
        task_id: "t1",
        events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "很长的中间过程文字" }), task_id: "t1" }],
      });
    } else {
      c.context.applyFolds([rec]);
    }
    return { c, rec };
  };

  // 1. Only intermediate text overflows -> progress folds separately, whole bubble is NOT clipped, divider & result stay visible.
  const onlyProg = await runCase({ progHeight: 420, bodyHeight: 40 });
  assert.equal(onlyProg.rec.bub.classList.contains("has-progress"), true);
  assert.equal(onlyProg.rec.bub.classList.contains("fold"), false, "whole bubble must not clip divider & final result");
  assert.equal(onlyProg.rec.progress.classList.contains("fold"), true, "long progress folds separately");
  assert.equal(onlyProg.rec.md.classList.contains("fold"), false, "short result must not fold or fade");
  assert.equal(onlyProg.rec.divider.hidden, false);
  assert.deepEqual([onlyProg.rec.more.hidden, onlyProg.rec.more.textContent], [false, "展开全文"]);
  await onlyProg.rec.more.click();
  assert.equal(onlyProg.rec.progress.classList.contains("fold"), false, "single button expands progress");
  assert.equal(onlyProg.rec.more.textContent, "收起");

  // 2. Only final result overflows -> progress stays full, result folds at FOLD_PX, single button expands both.
  const onlyBody = await runCase({ progHeight: 40, bodyHeight: 480 });
  assert.equal(onlyBody.rec.bub.classList.contains("fold"), false);
  assert.equal(onlyBody.rec.progress.classList.contains("fold"), false);
  assert.equal(onlyBody.rec.md.classList.contains("fold"), true);
  assert.equal(onlyBody.rec.more.hidden, false);
  await onlyBody.rec.more.click();
  assert.equal(onlyBody.rec.md.classList.contains("fold"), false);

  // 3. Both overflow -> progress folds separately AND result folds at FOLD_PX; single button expands both.
  const both = await runCase({ progHeight: 420, bodyHeight: 480 });
  assert.equal(both.rec.bub.classList.contains("fold"), false);
  assert.equal(both.rec.progress.classList.contains("fold"), true);
  assert.equal(both.rec.md.classList.contains("fold"), true);
  assert.equal(both.rec.more.hidden, false);
  await both.rec.more.click();
  assert.equal(both.rec.progress.classList.contains("fold"), false);
  assert.equal(both.rec.md.classList.contains("fold"), false);

  // 4. Neither overflows -> no fold, button hidden.
  const neither = await runCase({ progHeight: 40, bodyHeight: 40 });
  assert.equal(neither.rec.bub.classList.contains("fold"), false);
  assert.equal(neither.rec.progress.classList.contains("fold"), false);
  assert.equal(neither.rec.md.classList.contains("fold"), false);
  assert.equal(neither.rec.more.hidden, true);

  // 5. Truncated final result with short progress still shows expand button, loads full body on click, and folds back on collapse.
  const trunc = await runCase({ progHeight: 36, bodyHeight: 120, truncated: true });
  let fetchedUrl = null;
  trunc.c.context.AN.messageBody = {
    path: () => "/app/body/t1",
    fetchText: async (url) => {
      fetchedUrl = url;
      return "完整最终结果正文内容";
    },
  };
  trunc.rec.bodyKey = "k-trunc";
  assert.equal(trunc.rec.progress.classList.contains("fold"), false);
  assert.equal(trunc.rec.md.classList.contains("fold"), true);
  assert.equal(trunc.rec.more.hidden, false);
  await trunc.rec.more.click();
  await tick();
  assert.equal(fetchedUrl, "/app/body/t1");
  assert.equal(trunc.c.plain(trunc.rec.md), "完整最终结果正文内容");
  assert.equal(trunc.rec.md.querySelector(".seg-at")?.textContent, trunc.c.context.clock(events[0].at));
  assert.equal(trunc.rec.md.classList.contains("fold"), false);
  assert.equal(trunc.rec.more.textContent, "收起");
  await trunc.rec.more.click();
  assert.equal(trunc.rec.md.classList.contains("fold"), true);
  assert.equal(trunc.rec.more.textContent, "展开全文");

  // 6. Failed notice with very long progress keeps divider & failure reason visible below folded progress.
  const failedLong = await runCase({ kind: "notice", progHeight: 420, bodyHeight: 28 });
  assert.equal(failedLong.rec.el.classList.contains("has-progress"), true);
  assert.equal(failedLong.rec.bub.classList.contains("fold"), false);
  assert.equal(failedLong.rec.progress.classList.contains("fold"), true);
  assert.equal(failedLong.rec.divider.hidden, false);
  assert.equal(failedLong.rec.more.hidden, false);
  await failedLong.rec.more.click();
  assert.equal(failedLong.rec.progress.classList.contains("fold"), false);
  assert.equal(failedLong.rec.more.textContent, "收起");

  // 7. CSS caps .bub-progress.fold separately with a fade, and never clips .bub.has-progress as a whole.
  assert.match(css, /\.bub-progress\.fold \{[^}]*max-height:/);
  assert.match(css, /\.bub-progress\.fold::after \{/);
  assert.match(css, /\.bub\.has-progress > \.md\.fold \{[^}]*max-height: 320px/);
});

test("multi-turn continuations isolate intermediate text per turn and reset the reused typing bubble", async () => {
  const c = createTimelineEnv();
  const { prompt, typing, reply } = c.message;
  c.draw(prompt(), typing());
  const live = c.node(typing());
  await c.answer(page(work));
  assert.deepEqual(c.words(live), ["先看配色", "两份文件都已核对"]);

  c.draw(prompt(), reply(), prompt("t457"), typing("t457", "第二轮片段"));
  assert.equal(c.node(typing()), live, "the typing bubble node is reused");
  assert.deepEqual([c.strip(live), c.words(live)], ["Read", ["第二轮片段"]]);
  const turn1 = c.node(reply());
  assert.deepEqual(c.progressWords(turn1), ["先看配色", "两份文件都已核对"]);
  assert.equal(turn1.divider.hidden, false);
});

test("wrong task and mixed event payloads cannot populate a bubble, and waiting leads keep polling", async () => {
  const c = createTimelineEnv();
  const { prompt, typing } = c.message;
  c.draw(prompt(), typing());
  await c.answer({ ...page(events), task_id: "foreign" });
  assert.deepEqual(c.words(c.node(typing())), ["片段"]);

  const lead = createTimelineEnv();
  lead.draw(prompt(), typing());
  await lead.answer(page([], { status: "succeeded", waiting_for_children: true }));
  lead.api.refresh();
  assert.equal(lead.requests.length, 2, "waiting lead keeps polling");
  await lead.answer(page([{ ...events[0], kind: "phase", data: { phase: "waiting_children" } }], { status: "succeeded", waiting_for_children: true }));
  lead.api.refresh();
  assert.equal(lead.requests.length, 3);
  await lead.answer(page([{ ...events[1], kind: "gap", data: { reason: "overflow" } }], { status: "succeeded" }));
  lead.api.refresh();
  assert.equal(lead.requests.length, 3, "stops once waiting_for_children clears");
});

test("every running member of a group has its own line and words, and each closes when its own answer comes", async () => {
  const c = createTimelineEnv();
  const { prompt, typing, reply } = c.message;
  const other = (m) => ({ ...m, desk: "y", id: m.id.replace("x:c123", "y:c123") });
  const second = other(typing("t457", "另一位"));
  c.draw(prompt(), prompt("t457"), typing(), second);
  assert.deepEqual(c.requests.map((r) => r.url.split("/").at(-1)), ["t456", "t457"]);
  await c.answer(page(work), 0);
  assert.deepEqual([typing(), second].map((m) => c.words(c.node(m)).at(-1)), ["两份文件都已核对", "另一位"]);
  c.draw(prompt(), prompt("t457"), reply(), second);
  assert.deepEqual(c.progressWords(c.node(reply())), ["先看配色", "两份文件都已核对"]);
  assert.equal(c.node(reply()).divider.hidden, false);
  assert.deepEqual(c.words(c.node(second)), ["另一位"]);
});

test("layer-3 reviewers (depth=2, role=null, seat=review-main/verify) work in the row of the lead's list, their own list, and all messages (running & finished)", async () => {
  const pageObj = require("./helpers/dom.cjs").createPage({});
  const { context, add, document } = pageObj;
  const proto = Object.getPrototypeOf(document.body);
  Object.defineProperty(proto, "isConnected", { configurable: true, get() { return document.documentElement.contains(this); } });
  Object.assign(proto, {
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    getBoundingClientRect: () => ({ top: 0, bottom: 20, height: 20 }),
  });
  const tl = Object.assign(add("div"), { scrollTop: 0, scrollHeight: 900, clientHeight: 400 });
  tl.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 });
  const requests = [];
  const state = {
    nodes: new Map(), expanded: new Set(), peers: new Set(), drawer: { kind: "channel", lead: "thread:lead", key: "thread:lead" },
    scopeKey: "ws:lead", selected: "ws", convVisible: true, unseen: 0, messageBodies: new Map(),
  };
  Object.assign(context, context.AN, {
    AbortController, state, el: { tl }, nearBottom: () => true, updateJump() {}, applyFolds() {},
    deskChar: () => "antigravity", deskName: (d) => d?.role || d?.model || "member", accountOf: () => "",
    ART: { ...context.AN.art, character: () => "antigravity", head: () => add("span"), version: () => 1 },
  });
  context.AN.fetchJson = (url, { signal }) => new Promise((resolve) => requests.push({ url, signal, resolve }));
  pageObj.load("office-look.js");
  pageObj.load("chat-swarm.js");
  pageObj.load("chat-topics.js");
  pageObj.load("chat-messages.js");
  pageObj.load("chat-timeline.js");

  const leadDesk = { key: "thread:lead", provider: "claude", model: "claude-opus-5-6", role: "组长·CLI 冻结工具", swarm: { lead: null, status: "succeeded", asking: 0 } };
  const rev1Desk = { key: "thread:rev1", provider: "antigravity", model: "gemini-4-neon-medium", role: null, swarm: { lead: "thread:lead", status: "running", asking: 0, review: true } };
  const rev2Desk = { key: "thread:rev2", provider: "antigravity", model: "gemini-4-neon-high", role: null, swarm: { lead: "thread:lead", status: "running", asking: 0, review: true } };
  const delegations = new Map([
    ["inv-lead", { invocation_id: "inv-lead", parent_invocation_id: null, root_invocation_id: "inv-lead", swarm_role: "sub_boss", desk: "thread:lead", message: "c-lead:task:t-lead:prompt" }],
    ["inv-rev1", { invocation_id: "inv-rev1", parent_invocation_id: "inv-lead", root_invocation_id: "inv-lead", swarm_role: "worker", desk: "thread:rev1", message: "c-rev1:task:t-rev1:prompt", depth: 2, seat: "review-main" }],
    ["inv-rev2", { invocation_id: "inv-rev2", parent_invocation_id: "inv-lead", root_invocation_id: "inv-lead", swarm_role: "worker", desk: "thread:rev2", message: "c-rev2:task:t-rev2:prompt", depth: 2, seat: "review-verify" }],
  ]);
  const rev1Prompt = {
    id: "c-rev1:task:t-rev1:prompt", conversation: "c-rev1", task_id: "t-rev1", kind: "prompt", desk: "thread:rev1",
    thread: { kind: "desk", key: "thread:rev1" }, time: "2026-12-25T10:01:00Z", text: "独立评审改动", has_timeline: true,
    speaker: { role: "delegator", desk: "thread:lead", label: "组长·CLI 冻结工具" }, to: [{ key: "thread:rev1" }],
    delegation: { invocation_id: "inv-rev1", parent_invocation_id: "inv-lead", root_invocation_id: "inv-lead", depth: 2, seat: "review-main" },
  };
  const rev1Typing = {
    id: "typing:thread:rev1:c-rev1:", conversation: "c-rev1", task_id: "t-rev1", kind: "typing", desk: "thread:rev1",
    thread: { kind: "desk", key: "thread:rev1" }, time: "2026-12-25T10:01:10Z", text: "检查锁边界", doing: "tool:Read", tools: ["Read"],
    speaker: { role: "member", provider: "antigravity", model: "gemini-4-neon-medium" }, reply_to: rev1Prompt.id, has_timeline: true,
    delegation: rev1Prompt.delegation,
  };
  const rev1Reply = {
    id: "c-rev1:task:t-rev1:result", conversation: "c-rev1", task_id: "t-rev1", kind: "reply", desk: "thread:rev1", status: "succeeded",
    thread: { kind: "desk", key: "thread:rev1" }, time: "2026-12-25T10:02:00Z", text: "评审通过，无阻塞项。",
    speaker: rev1Typing.speaker, reply_to: rev1Prompt.id, has_timeline: true, delegation: rev1Prompt.delegation,
  };
  const ChatSwarm = pageObj.run("ChatSwarm");
  const buildCtx = (messages) => {
    const ctx = {
      c: { group: "ws", host: "claude", messages },
      desks: new Map([leadDesk, rev1Desk, rev2Desk].map((d) => [d.key, d])),
      rooms: new Map(), aliases: new Map(), sources: new Map(), delegations,
    };
    ctx.channels = ChatSwarm.channels(ctx);
    return ctx;
  };
  const renderScope = (scope, messages) => {
    const ctx = buildCtx(messages);
    state.drawer = scope;
    state.scopeKey = `ws:${scope.kind}:${scope.lead || ""}:${scope.key || ""}`;
    state.nodes.clear();
    context.ChatTimeline.clear();
    const shown = ChatSwarm.channelMessages(ctx, scope);
    for (const m of shown) {
      const rec = context.createMessage(m);
      state.nodes.set(m.id, rec);
      context.updateMessage(rec, m, ctx, m.id);
    }
    tl.replaceChildren(...shown.map((m) => state.nodes.get(m.id).el));
    context.ChatTimeline.refresh();
    return { ctx, shown };
  };

  // Entry 1: the lead's list has no bubble of theirs, only their face, which says that they are at work.
  for (const msgs of [[rev1Prompt, rev1Typing], [rev1Typing]]) {
    const { ctx, shown } = renderScope({ kind: "channel", lead: "thread:lead", key: "thread:lead" }, msgs);
    assert.deepEqual(shown, []);
    const [{ topic }] = context.teamPlan(ctx, "thread:lead").entries;
    assert.deepEqual([...topic.members.values()].map((one) => [one.key, context.memberState(one, ctx).tone]), [["thread:rev1", "run"]]);
  }
  // Entry 2: worker's own chat shows running layer-3 bubble (even when prompt fell out of window!)
  for (const [label, scope, msgs] of [
    ["worker own chat", { kind: "channel", lead: "thread:lead", key: "thread:rev1" }, [rev1Prompt, rev1Typing]],
    ["trimmed window (prompt absent)", { kind: "channel", lead: "thread:lead", key: "thread:rev1" }, [rev1Typing]],
  ]) {
    requests.length = 0;
    const { shown } = renderScope(scope, msgs);
    assert.ok(shown.some((m) => m.id === rev1Typing.id), `${label} must include running layer-3 typing message`);
    assert.equal(requests.length, 1, `${label} must poll layer-3 timeline`);
    requests[0].resolve({
      v: 1, conversation_id: "c-rev1", task_id: "t-rev1", cursor: "1",
      events: [
        { ...at(1, "tool", "start", "running", "t1", { name: "Grep" }), conversation_id: "c-rev1", task_id: "t-rev1" },
        { ...at(2, "assistant", "append", "running", "a1", { text: "已定位锁逻辑，准备核对竞态。" }), conversation_id: "c-rev1", task_id: "t-rev1" },
      ],
      snapshot: { status: "running", turn_index: 1 },
    });
    await tick();
    const rec = state.nodes.get(rev1Typing.id);
    const plain = (cur) =>
      (cur.childNodes || [])
        .map((child) => (child.tagName ? (child.classList?.contains?.("seg-at") ? "" : plain(child)) : child.text))
        .join("");
    assert.equal(rec.roll.textContent, "Grep", label);
    assert.deepEqual(rec.stream.children.map(plain), ["已定位锁逻辑，准备核对竞态。"], label);
    assert.equal(rec.stream.querySelector(".seg-at")?.textContent, context.clock(at(2, "assistant", "append", "running", "a1").at), label);
  }

  // Entry 3: All messages directory shows running layer-3 card as "进行中" with live progress, and finished as "已完成"
  const runningCtx = buildCtx([rev1Prompt, rev1Typing]);
  const [runCard] = context.tpDirectory(runningCtx.c, runningCtx);
  assert.match(runCard.textContent, /进行中/);
  assert.match(runCard.textContent, /检查锁边界/);

  // Finished layer-3 reviewer in worker's own chat: intermediate text + divider + final result
  for (const scope of [{ kind: "channel", lead: "thread:lead", key: "thread:rev1" }]) {
    requests.length = 0;
    renderScope(scope, [rev1Prompt, rev1Reply]);
    assert.equal(requests.length, 1);
    requests[0].resolve({
      v: 1, conversation_id: "c-rev1", task_id: "t-rev1", cursor: "2",
      events: [
        { ...at(1, "assistant", "finish", "succeeded", "a1", { text: "已定位锁逻辑，准备核对竞态。" }), conversation_id: "c-rev1", task_id: "t-rev1" },
        { ...at(2, "assistant", "finish", "succeeded", "a2", { text: "评审通过，无阻塞项。" }), conversation_id: "c-rev1", task_id: "t-rev1" },
      ],
      snapshot: { status: "succeeded", turn_index: 1, final: { output: "评审通过，无阻塞项。" } },
    });
    await tick();
    const done = state.nodes.get(rev1Reply.id);
    const plain = (cur) =>
      (cur.childNodes || [])
        .map((child) => (child.tagName ? (child.classList?.contains?.("seg-at") ? "" : plain(child)) : child.text))
        .join("");
    assert.deepEqual(done.progress.children.map(plain), ["已定位锁逻辑，准备核对竞态。"]);
    assert.equal(done.divider.hidden, false);
    assert.equal(plain(done.md), "评审通过，无阻塞项。");
    assert.equal(done.md.querySelector(".seg-at")?.textContent, context.clock(at(2, "assistant", "finish", "succeeded", "a2").at));
  }
});

test("steps that come in above what is being read do not move it, and a member just picked is brought into view all the way", async () => {
  for (const [box, after, pick, moved] of [
    [{ top: -300, bottom: -100, height: 200 }, 260, false, 60],
    [{ top: 100, bottom: 300, height: 200 }, 260, false, 0],
    [{ top: 100, bottom: 300, height: 200 }, 260, true, "picked"],
  ]) {
    const c = createTimelineEnv();
    const { prompt, typing } = c.message;
    c.draw(prompt(), typing());
    c.context.nearBottom = () => pick;
    if (pick) c.state.flashId = prompt().id;
    c.tl.scrollTop = 1000;
    let grown = false;
    const draw = c.context.drawTyping;
    c.context.drawTyping = (rec) => {
      draw(rec);
      grown = true;
    };
    const live = c.node(typing()).el;
    c.node(prompt()).el.scrollIntoView = () => {
      c.tl.scrollTop = "picked";
    };
    Object.getPrototypeOf(c.document.body).getBoundingClientRect = function () {
      return this === live ? (grown ? { ...box, height: after } : box) : { top: 0, bottom: 400 };
    };
    await c.answer(page(events.slice(0, 5)));
    assert.equal(pick ? c.tl.scrollTop : c.tl.scrollTop - 1000, moved);
  }
});

test("someone reading inside the steps lands on the result, someone below them does not move", async () => {
  for (const [was, now, moved] of [
    [{ top: -300, bottom: 500 }, { top: -300, bottom: -200 }, -312],
    [{ top: -900, bottom: -100 }, { top: -900, bottom: -800 }, -700],
    [{ top: 40, bottom: 500 }, { top: 40, bottom: 140 }, 0],
  ]) {
    const c = createTimelineEnv();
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

test("stale in-flight missing response from running phase cannot suppress finished intermediate text", async () => {
  const c = createTimelineEnv();
  const { prompt, typing, reply } = c.message;
  // Task starts running; first fetch is still in flight while the 250ms timeline buffer has not flushed yet.
  c.draw(prompt("t456", false), typing("t456", ""));
  assert.equal(c.requests.length, 1);

  // Task settles and flushes its timeline before the in-flight running fetch returns.
  c.draw(prompt("t456", true), reply("t456", "最终答复", { has_timeline: true }));
  assert.ok(c.requests[0].signal.aborted, "in-flight running fetch is aborted on transition to finished");
  assert.equal(c.requests.length, 2, "fresh settled fetch starts immediately");

  // Even if the stale running-phase missing response resolves afterward, it is ignored.
  await c.answer({ ...page([], { status: "running" }), missing: true }, 0);
  // Fresh fetch returns the newly flushed intermediate text; bubble renders it above the divider.
  await c.answer(
    page(
      [
        at(1, "assistant", "finish", "succeeded", "a1", { text: "先核对配置。" }),
        at(2, "assistant", "finish", "succeeded", "a2", { text: "最终答复" }),
        at(3, "phase", "finish", "", "p", { phase: "finished" }),
      ],
      { status: "succeeded", final: { output: "最终答复" } },
    ),
    1,
  );
  const done = c.node(reply("t456", "最终答复"));
  assert.deepEqual(c.progressWords(done), ["先核对配置。"]);
  assert.equal(done.divider.hidden, false);

  // Also verify unsettled missing response directly does not mark a finished bubble done.
  const c2 = createTimelineEnv();
  c2.draw(c2.message.prompt("t9", true), c2.message.reply("t9", "结论", { has_timeline: true }));
  await c2.answer({ ...page([], { status: "running" }), task_id: "t9", missing: true }, 0);
  c2.api.refresh();
  assert.equal(c2.requests.length, 2, "unsettled missing response keeps the finished bubble eligible to retry");
  await c2.answer({ ...page([], { status: "succeeded" }), task_id: "t9", missing: true }, 1);
  c2.api.refresh();
  assert.equal(c2.requests.length, 2, "settled missing response stops polling");
});

test("expanded truncated reply deduplicates using full cached text instead of 200-char prefix", () => {
  const c = createTimelineEnv();
  const prefix = "A".repeat(210);
  const flow = { ...task, snapshot: { status: "succeeded", final: { output: prefix, truncated: true } } };
  c.api.merge(flow, page([at(1, "assistant", "finish", "succeeded", "a1", { text: prefix + "中间版本" })], flow.snapshot));
  const rec = { id: "r1", kind: "reply", bodyKey: "k1", message: { text: prefix, truncated: true } };
  // Before full text is cached, 200-char prefix match deduplicates as expected.
  assert.deepEqual([...c.api.progress(flow, rec)], []);
  // Once full text is cached and differs after 200 chars, intermediate text is preserved.
  c.state.messageBodies.set("r1", { key: "k1", text: prefix + "最终版本" });
  assert.deepEqual(
    [...c.api.progress(flow, rec)].map((x) => x.text),
    [prefix + "中间版本"],
  );
});

test("F1/F2/F3/F4: running bubble sign carries data-live until waiting/ended, caret animates and stops on reduced motion, tail shares bubble border, and ART.head frames full heads", async () => {
  const c = createTimelineEnv();
  c.load("office-look.js");
  const { prompt, typing, reply } = c.message;
  for (const theme of ["clockwork", "tide", "fan"]) {
    c.api.clear();
    c.document.documentElement.dataset.officeTheme = theme;
    c.draw(prompt(), typing(undefined, "输出中", { doing: "tool:Read" }));
    const live = c.node(typing());
    assert.equal(live.sign.hasAttribute("data-live"), true, `${theme}: running bubble sign animates`);
    // Waiting step clears data-live and marks waiting state on message root.
    await c.answer(page([at(1, "phase", "start", "waiting", "p1", { phase: "waiting_answer" })]));
    assert.equal(live.sign.hasAttribute("data-live"), false, `${theme}: waiting bubble sign stops`);
    assert.equal(live.el.getAttribute("data-state"), "waiting");
    // Finished reply removes the running sign altogether.
    c.draw(prompt(), reply(undefined, "结束"));
    assert.equal(c.node(reply()).el.querySelector(".run-dot"), null);
  }

  // F2: caret keyframes & reduced-motion stop exist in chat-timeline.css.
  const tlCss = fs.readFileSync(path.join(__dirname, "../chat-timeline.css"), "utf8");
  assert.match(tlCss, /@keyframes caret\s*\{\s*to\s*\{\s*visibility:\s*hidden;\s*\}\s*\}/);
  assert.match(tlCss, /animation:\s*caret 1s steps\(2, start\) infinite/);
  assert.match(tlCss, /:root\[data-still\][\s\S]*animation:\s*none;\s*visibility:\s*visible;/);
  assert.match(tlCss, /@media \(prefers-reduced-motion: reduce\)[\s\S]*animation:\s*none;\s*visibility:\s*visible;/);

  // F3: the tail is of the bubble's own fill, and neither has a line around it.
  const chatCss = fs.readFileSync(path.join(__dirname, "../chat.css"), "utf8");
  assert.match(chatCss, /\.tp-im \.m-h::after, \.tp-im \.msg\[data-cont\]::before \{(?![^}]*(?:border(?!-radius)[\w-]*|box-shadow|outline):)[^}]*background: var\(--im-bub\);/);
  assert.match(chatCss, /\.tp-im :is\(\.msg, \.note\.said\) > \.bub \{(?![^}]*(?:border(?!-radius)[\w-]*|box-shadow|outline):)[^}]*background: var\(--im-bub\);/);

  // F4/Item 5: ART.head renders smooth <img> layers from art/m (320px) with explicit full-head framing.
  const headEl = c.context.AN.art.head("codex", "idle");
  const headImg = headEl.querySelector("img");
  assert.ok(headImg, "ART.head mounts an <img> layer for smooth Chromium/Edge downsampling");
  assert.match(headImg.getAttribute("src"), /\/art\/m\/codex\/idle\.webp/);
  assert.match(headImg.style.width, /\d+(\.\d+)?%/);
  assert.match(headImg.style.left, /-?\d+(\.\d+)?%/);
  assert.match(headImg.style.top, /-?\d+(\.\d+)?%/);
});

test("only what somebody has to answer turns a bubble to asking: waiting for reports and working through them look like work", async () => {
  const c = createTimelineEnv(), { prompt, typing } = c.message;
  c.load("office-look.js");
  for (const theme of ["clockwork", "tide", "fan"]) {
    c.document.documentElement.dataset.officeTheme = theme;
    for (const [data, look, text] of [
      [{ phase: "waiting_children" }, "run", "等待下级回报"],
      [{ phase: "waiting_children", pending_asks: 0 }, "run", "等待下级回报"],
      [{ phase: "processing_updates" }, "run", "处理下级回报"],
      [{ phase: "waiting_children", pending_asks: 1 }, "ask", "等待下级回报 · 1 项待答复"],
      [{ phase: "waiting_answer" }, "ask", "等待答复"],
    ]) {
      c.api.clear();
      c.draw(prompt(), typing(undefined, ""));
      await c.answer(page([at(1, "phase", "point", "waiting", "p1", data)]));
      const { el, bub, sign, roll } = c.node(typing()), state = look === "ask" ? "waiting" : "running";
      assert.deepEqual([roll.textContent, sign.getAttribute("data-tone"), sign.hasAttribute("data-live"), el.getAttribute("data-state"), bub.getAttribute("data-state")],
        [text, look, look === "run", state, state], `${theme}: ${JSON.stringify(data)}`);
    }
  }
});

test("F6: segment timestamps keep first-seen at across streaming appends, support same-minute & non-today stamps, and avoid redundant markdown renders", async () => {
  const c = createTimelineEnv();
  const { prompt, typing } = c.message;
  const t1 = "2025-03-04T06:07:08.000Z";
  const t1Later = "2025-03-04T06:12:30.000Z";
  const t2SameMinute = "2025-03-04T06:07:45.000Z";
  c.draw(prompt(), typing());
  const live = c.node(typing());
  assert.equal(live.stream.querySelector(".seg-at"), null, "fallback typing tail without timeline invents no timestamp");

  await c.answer(
    page([
      { ...at(1, "assistant", "append", "running", "a1", { text: "先看**配色**" }), at: t1 },
    ]),
  );
  const seg1 = live.stream.children[0];
  const p1 = seg1.children[0];
  const stamp1 = p1.querySelector(".seg-at");
  assert.ok(stamp1, "inline timestamp rendered on first paragraph");
  assert.equal(p1.childNodes[0], stamp1, "timestamp precedes leading text node");
  assert.equal(stamp1.className, "seg-at");
  assert.equal(stamp1.textContent, c.context.clock(t1));
  assert.equal(stamp1.getAttribute("title"), c.context.fullTime(t1));
  assert.equal(stamp1.getAttribute("aria-label"), c.context.fullTime(t1));
  assert.equal(c.plain(seg1), "先看配色");

  // Subsequent append to the same item_id with a later timestamp keeps first-seen t1 unchanged.
  c.draw(prompt(), typing());
  await c.answer(
    page([
      { ...at(2, "assistant", "append", "running", "a1", { text: "和对比度" }), at: t1Later },
      { ...at(3, "assistant", "append", "running", "a2", { text: "再查字体" }), at: t2SameMinute },
    ]),
  );
  const stamps = live.stream.querySelectorAll(".seg-at");
  assert.equal(stamps.length, 2, "two segments in the same minute each show their timestamp");
  assert.equal(stamps[0].textContent, c.context.clock(t1), "first-seen at stays fixed across appends");
  assert.equal(stamps[0].getAttribute("datetime"), t1);
  assert.equal(stamps[1].textContent, c.context.clock(t2SameMinute));
  assert.deepEqual(c.words(live), ["先看配色和对比度", "再查字体"]);

  // Updating only `at` on an already-rendered progress segment (e.g. initial event lacked `at`, later event supplies it)
  // triggers `applySegTime` via `progressKey` WITHOUT re-running `renderMarkdown`.
  const c2 = createTimelineEnv();
  const { reply } = c2.message;
  let mdCalls = 0;
  const origMd = c2.context.renderMarkdown;
  c2.context.renderMarkdown = (root, text) => {
    mdCalls += 1;
    return origMd(root, text);
  };
  c2.draw(c2.message.prompt("t9", true), reply("t9", "最终结论"));
  const done = c2.node(reply("t9", "最终结论"));
  await c2.answer({
    ...page([], { status: "running" }),
    task_id: "t9",
    events: [{ ...at(1, "assistant", "finish", "succeeded", "s1", { text: "中间一步" }), task_id: "t9", at: "" }],
  });
  assert.equal(done.progress.querySelector(".seg-at"), null, "no timestamp rendered while at is missing");
  const callsAfterFirst = mdCalls;
  c2.draw(c2.message.prompt("t9", true), reply("t9", "最终结论"));
  await c2.answer({
    ...page([], { status: "succeeded", final: { output: "最终结论" } }),
    task_id: "t9",
    events: [{ ...at(2, "assistant", "finish", "succeeded", "s1", { text: "中间一步" }), task_id: "t9", at: t1 }],
  });
  assert.equal(mdCalls, callsAfterFirst, "timestamp-only update must not re-render Markdown");
  assert.equal(done.progress.querySelector(".seg-at")?.textContent, c2.context.clock(t1), "timestamp applied in place without re-rendering Markdown");
});

test("F6: finished reply uses deduplicated assistant at, falls back to m.time when unmatched, and omits timestamps on legacy/boss/user messages", async () => {
  // 1. Matched final entry: deduplicated and its `at` is applied to final result.
  const c1 = createTimelineEnv();
  const tMid = "2026-12-24T01:02:00.000Z";
  const tFinal = "2026-12-24T01:05:00.000Z";
  const tMsg = "2026-12-24T01:09:00.000Z";
  c1.draw(c1.message.prompt("t1", true), c1.message.reply("t1", "最终答案", { time: tMsg }));
  await c1.answer({
    ...page([], { status: "succeeded", final: { output: "最终答案" } }),
    task_id: "t1",
    events: [
      { ...at(1, "assistant", "finish", "succeeded", "a1", { text: "先查目录" }), task_id: "t1", at: tMid },
      { ...at(2, "assistant", "finish", "succeeded", "a2", { text: "最终答案" }), task_id: "t1", at: tFinal },
    ],
  });
  const r1 = c1.node(c1.message.reply("t1", "最终答案"));
  assert.equal(r1.progress.querySelector(".seg-at")?.textContent, c1.context.clock(tMid));
  assert.equal(r1.md.querySelector(".seg-at")?.textContent, c1.context.clock(tFinal));
  assert.equal(r1.md.querySelector(".seg-at")?.getAttribute("datetime"), tFinal);

  // 2. Unmatched final output with progress present: falls back to message's own time.
  const c2 = createTimelineEnv();
  c2.draw(c2.message.prompt("t2", true), c2.message.reply("t2", "整理后的结论", { time: tMsg }));
  await c2.answer({
    ...page([], { status: "succeeded", final: { output: "整理后的结论" } }),
    task_id: "t2",
    events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "原始草稿" }), task_id: "t2", at: tMid }],
  });
  const r2 = c2.node(c2.message.reply("t2", "整理后的结论"));
  assert.equal(r2.md.querySelector(".seg-at")?.textContent, c2.context.clock(tMsg));
  assert.equal(r2.md.querySelector(".seg-at")?.getAttribute("datetime"), tMsg);

  // 3. Single-segment timeline matching final output: no divider, final result still carries that segment's `at`.
  const c3 = createTimelineEnv();
  c3.draw(c3.message.prompt("t3", true), c3.message.reply("t3", "一步到位", { time: tMsg }));
  await c3.answer({
    ...page([], { status: "succeeded", final: { output: "一步到位" } }),
    task_id: "t3",
    events: [{ ...at(1, "assistant", "finish", "succeeded", "a1", { text: "一步到位" }), task_id: "t3", at: tFinal }],
  });
  const r3 = c3.node(c3.message.reply("t3", "一步到位"));
  assert.equal(r3.divider.hidden, true);
  assert.equal(r3.md.querySelector(".seg-at")?.textContent, c3.context.clock(tFinal));

  // 4. Legacy message without timeline, supervisor prompt, and user message never render `.seg-at`.
  const c4 = createTimelineEnv();
  const bossPrompt = c4.message.prompt("old", false);
  const oldReply = c4.message.reply("old", "旧记录答复", { has_timeline: false });
  const userMsg = { ...c4.message.prompt("u1", false), id: "c123:user:1", kind: "instruction", speaker: { role: "user" }, text: "用户的指令" };
  c4.draw(bossPrompt, oldReply, userMsg);
  assert.equal(c4.requests.length, 0);
  assert.equal(c4.node(bossPrompt).el.querySelector(".seg-at"), null);
  assert.equal(c4.node(oldReply).el.querySelector(".seg-at"), null);
  assert.equal(c4.node(userMsg).el.querySelector(".seg-at"), null);
});

test("F6: block-level markdown openings place timestamp on its own line above headings, lists, code blocks, tables, and blockquotes", async () => {
  const c = createTimelineEnv();
  const cases = [
    ["heading", "## 小节标题\n正文", "P", "md-h"],
    ["unordered list", "- 第一项\n- 第二项", "UL", null],
    ["ordered list", "1. 第一步\n2. 第二步", "OL", null],
    ["code block", "```js\nconst a = 1;\n```", "PRE", null],
    ["table", "| 列一 | 列二 |\n| --- | --- |\n| 1 | 2 |", "DIV", "md-table"],
    ["blockquote", "> 引用一段原文\n续行", "P", null],
  ];
  const t = "2026-12-24T09:15:00.000Z";
  for (const [label, mdText, tag, cls] of cases) {
    const box = c.document.createElement("div");
    c.context.renderMarkdown(box, mdText);
    c.context.applySegTime(box, t, mdText, {});
    const stamp = box.childNodes[0];
    assert.equal(stamp?.tagName, "TIME", `${label}: timestamp is direct first child of container`);
    assert.equal(stamp.classList.contains("seg-at"), true, label);
    assert.equal(stamp.classList.contains("seg-at-block"), true, `${label}: uses block-level timestamp class`);
    assert.equal(stamp.textContent, c.context.clock(t), label);
    const block = box.children[1];
    assert.equal(block?.tagName, tag, `${label}: markdown block stays intact right below timestamp`);
    if (cls) assert.equal(block.classList.contains(cls), true, `${label}: preserves ${cls}`);
    assert.equal(block.querySelector(".seg-at"), null, `${label}: timestamp is not injected inside block element`);
  }

  // Plain paragraph keeps inline timestamp inside <p> before text.
  const para = c.document.createElement("div");
  c.context.renderMarkdown(para, "普通段落内容");
  c.context.applySegTime(para, t, "普通段落内容", {});
  assert.equal(para.children.length, 1);
  assert.equal(para.children[0].tagName, "P");
  assert.equal(para.children[0].childNodes[0]?.tagName, "TIME");
  assert.equal(para.children[0].childNodes[0]?.className, "seg-at");

  // CSS contract: 12px muted tabular-nums, non-selectable, overrides `.chat-page time` & `.tp-im .note time`, block variant on own line.
  const css = fs.readFileSync(path.join(__dirname, "../chat-timeline.css"), "utf8");
  assert.match(css, /\.seg-at,\s*\.chat-page time\.seg-at,\s*\.tp-im \.note\.has-progress time\.seg-at \{[^}]*font-size:\s*var\(--text-xs\);[^}]*font-variant-numeric:\s*tabular-nums;[^}]*color:\s*var\(--muted\);[^}]*user-select:\s*none;/);
  assert.match(css, /\.seg-at\.seg-at-block,\s*\.chat-page time\.seg-at\.seg-at-block,\s*\.tp-im \.note\.has-progress time\.seg-at\.seg-at-block \{[^}]*display:\s*block;/);
});

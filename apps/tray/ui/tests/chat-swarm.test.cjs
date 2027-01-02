const test = require("node:test");
const assert = require("node:assert/strict");
const { createPage } = require("./helpers/dom.cjs");
const { office, at, desk, lead, worker, chat } = require("./helpers/office.cjs");

// Newest first, as the payload orders drawn desks.
const team = () => [desk("new"), worker("w2", "running"), worker("w1", "idle"), lead(), desk("old")];

test("a team stands in one frame at its lead's place and ordinary desks stay as they are", () => {
  const o = office();
  o.draw(chat(team()), true);
  assert.deepEqual(o.top(), ["new", "pod", "old"]);
  const [pod] = o.pods();
  const inside = pod.querySelector(".pod-grid").children;
  assert.deepEqual(inside, ["lead", "w1", "w2"].map(o.desk), "the lead first, then workers as they joined");
  assert.equal(pod.querySelector(".pod-name").textContent, "职责", "that they lead is what their place says");
  assert.equal(pod.querySelector(".pod-tally").textContent, "1 进行中1 已结束");
  assert.equal(o.state.deskRecs.get("lead").say.textContent, "", "nothing stands over a lead in the usual course of things");
  assert.match(o.desk("lead").getAttribute("aria-label"), /等 1 位员工/, "it is read out all the same");
  assert.equal(o.state.deskRecs.get("lead").lead.hidden, false);
  assert.equal(o.state.deskRecs.get("lead").lead.textContent, "组长");
  assert.match(pod.querySelector(".pod-toggle").getAttribute("aria-label"), /组长 @lead · 2 位员工/);
  assert.equal(o.state.deskRecs.get("w1").lead.hidden, true);
  assert.match(o.desk("w1").getAttribute("aria-label"), /由 @lead 派出/);
  assert.doesNotMatch(o.desk("old").getAttribute("aria-label"), /派出/);

  // The same desks without a swarm draw the plain office.
  const plain = office();
  plain.draw(chat(team().map((d) => ({ ...d, swarm: null }))), true);
  assert.deepEqual(plain.top(), ["new", "w2", "w1", "lead", "old"]);
  assert.equal(plain.pods().length, 0);
});

test("legacy payloads retain all desks and a split team follows its lead on either side of the limit", () => {
  const o = office();
  const legacy = team().map(({ swarm, ...d }) => d);
  o.draw(chat(legacy), true);
  assert.equal(o.pods().length, 0);
  assert.equal(o.top().length, 5);
  // Even a legacy split payload cannot create orphaned or duplicate desks.
  o.state.optimizedOpen = true;
  o.draw(chat([worker("w1", "idle"), desk("old")], { optimized: { count: 1, desks: [lead()] } }));
  assert.deepEqual(o.top().slice(0, 1), ["old"]);
  assert.equal(o.pods().length, 0);
  assert.equal(o.el.desks.querySelectorAll(".folded-team .desk").length, 2);
  o.draw(chat([lead(), desk("old")], { optimized: { count: 1, desks: [worker("w1", "idle")] } }));
  assert.equal(o.pods().length, 1);
  assert.equal(o.state.deskRecs.get("lead").lead.hidden, false);
  assert.equal(o.el.desks.querySelector(".optimized"), null);
  assert.equal(o.pods()[0].querySelector(".worker"), o.desk("w1"));
  o.draw(chat([lead(), desk("old")]));
  assert.equal(o.pods().length, 1, "a childless lead still has its group chat");
  assert.equal(o.pods()[0].querySelector(".desk"), o.desk("lead"));
});

test("progress counts every ended worker together, also those past the running limit", () => {
  const o = office();
  const desks = [worker("stop", "idle", { status: "cancelled" }), worker("cut", "unknown", { status: "interrupted" }), worker("ask", "running", { asking: 2 }), lead()];
  o.draw(chat(desks, { optimized: { count: 1, desks: [worker("gone", "idle")] } }), true);
  const [pod] = o.pods();
  assert.equal(pod.querySelector(".pod-tally").textContent, "3 已结束");
  assert.equal(pod.querySelector(".pod-ask").textContent, "1");
  assert.match(pod.querySelector(".pod-ask").getAttribute("aria-label"), /1 个工位待答复/);
  assert.equal(o.state.deskRecs.get("ask").say.textContent, "?");
  assert.match(o.desk("ask").getAttribute("aria-label"), /等待答复/);
  assert.equal(o.state.deskRecs.get("stop").say.textContent, "");
  assert.match(o.desk("stop").getAttribute("aria-label"), /已取消/);
  const retired = o.desk("gone");
  assert.equal(retired.closest(".pod"), pod);
  assert.equal(retired.querySelector(".role").textContent, "职责 gone");
  retired.click();
  assert.equal(o.state.drawer.key, "gone");
});

test("unchanged polls move nothing, and a desk keeps its node and focus as it joins and leaves a team", () => {
  const o = office();
  const loose = team().map((d) => (d.key === "w2" ? { ...d, swarm: null } : d));
  o.draw(chat(loose), true);
  const node = o.desk("w2");
  node.focus();
  o.draw(chat(team()));
  assert.equal(node.parentNode, o.pods()[0].querySelector(".pod-grid"));
  assert.equal(o.document.activeElement, node);
  const frame = o.pods()[0];
  const chips = frame.querySelectorAll(".pod-n");
  o.draw(chat(team()));
  assert.equal(o.moves.length, 0, "an unchanged poll takes nothing out of the page");
  assert.equal(o.pods()[0], frame);
  assert.deepEqual(frame.querySelectorAll(".pod-n"), chips);
  // A worker that joins is added behind the others.
  o.draw(chat([worker("w3", "running"), ...team()]));
  assert.equal(o.moves.length, 0);
  assert.deepEqual(frame.querySelector(".pod-grid").children, ["lead", "w1", "w2", "w3"].map(o.desk));
  // The session goes on with ordinary work: the team dissolves around the same desks.
  o.draw(chat(team().map((d) => ({ ...d, swarm: null }))));
  assert.equal(o.desk("w2"), node);
  assert.equal(o.document.activeElement, node);
  assert.deepEqual(o.top(), ["new", "w2", "w1", "lead", "old"]);
});

test("only leads and direct employees get scenes, workers keep their button and status avatar", () => {
  const o = office();
  const specialist = { ...worker("art", "idle"), bot: "artist" };
  o.draw(chat([...team(), specialist, desk("solo", "idle", null, { bot: "artist" }),
    worker("wait", "running", { asking: 1 }), worker("fail", "failed"), worker("audit", "idle", { review: true })]), true);
  const done = o.desk("w1");
  // A face and, around it, the line that carries the state: nothing else marks who is done.
  const cell = (key) => o.desk(key).querySelector(".finished-face").children.map((n) => n.getAttribute("class"));
  const [, line] = cell("w1");
  assert.equal(line, "frame");
  for (const [key, tone] of Object.entries({ art: "done", w1: "done", w2: "run", fail: "done", wait: "ask", audit: "done" })) {
    assert.equal(o.desk(key).dataset.tone, tone);
    assert.equal(o.desk(key).querySelector(".scene"), null);
    assert.deepEqual([cell(key).length, cell(key)[1]], [2, "frame"]);
    assert.doesNotMatch(o.desk(key).textContent, /✓/);
  }
  assert.equal(o.desk("art").querySelector(".worker-badge").textContent, "专业");
  assert.equal(o.desk("audit").querySelector(".worker-badge").textContent, "评审");
  for (const key of ["lead", "solo", "new", "old"]) {
    const node = o.desk(key);
    assert.ok(node.querySelector(".scene .l-chair"));
    assert.ok(node.querySelector(".scene .l-desk"));
  }
  assert.equal(o.state.deskRecs.get("art").specialist.hidden, false);
  o.draw(chat([worker("w1", "running"), lead()]));
  assert.equal(o.desk("w1"), done);
  assert.equal(done.querySelector(".scene"), null);
  assert.equal(done.dataset.tone, "run");
  // Leads and direct employees who fail still alert with data-tone="bad" and "!".
  o.draw(chat([lead("failed", { status: "failed" }), desk("directFail", "failed"), worker("fail", "failed")]));
  assert.deepEqual([o.desk("lead").dataset.tone, o.state.deskRecs.get("lead").say.textContent], ["bad", "!"]);
  assert.deepEqual([o.desk("directFail").dataset.tone, o.state.deskRecs.get("directFail").say.textContent], ["bad", "!"]);
  assert.deepEqual([o.desk("fail").dataset.tone, o.state.deskRecs.get("fail").say.textContent], ["done", ""]);
});

test("folded Orbit workers place specialist and review captions below their names", () => {
  const o = office();
  o.el.floor.dataset.layout = "orbit";
  o.state.optimizedOpen = true;
  const pro = { ...worker("pro", "idle"), bot: "artist" };
  const audit = worker("audit", "idle", { review: true });
  o.draw(chat([], { optimized: { count: 3, desks: [lead(), pro, audit] } }), true);
  const badges = o.el.desks.querySelectorAll(".folded-team .worker .desk-tags .worker-badge");
  assert.deepEqual(Array.from(badges, badge => badge.textContent).sort(), ["专业", "评审"]);
  const css = require("node:fs").readFileSync(__dirname + "/../chat.css", "utf8");
  // In orbit's corner list a member is a face in a cell; what the mark says is in the name read out for it.
  assert.match(css, /\.corner \.worker :is\(\.label, \.desk-tags\) \{ display: none; \}/);
  assert.match(css, /\.corner \.desk:not\(\.worker\) \.desk-tags \{ position: static; order: 2; flex: none; flex-direction: row; gap: 5px; max-width: none; \}/);
  const spoken = o.el.desks.querySelectorAll(".folded-team .worker").map((n) => n.getAttribute("aria-label"));
  for (const word of ["专业", "评审"]) assert.ok(spoken.some((label) => label.includes(word)), `${word}: ${spoken}`);
});

test("swarm preview distinguishes undeclared, read and write access on visible and folded desks", async () => {
  const page = createPage({}, { Response, setTimeout() {}, location: new URL("http://localhost/preview.html?mock&scene=swarm&history&limit=3") });
  page.context.window.fetch = page.context.fetch;
  page.load("mock.js");
  const data = await (await page.context.window.fetch("/app/chats/swarm-office")).json();
  const access = Object.fromEntries([...data.desks, ...data.optimized.desks].map(d => [d.key, d.access]));
  for (const key of ["ui", "design", "docs"]) assert.equal(access[key], null);
  assert.equal(access.review, "read");
  assert.equal(access.links, "read");
  assert.equal(access.palette, "write");
});

test("the preview's demo is one round of ordinary work: people come, ask, fail, hand in and meet, and it can be held", async () => {
  let now = Date.parse("2026-01-01T00:00:00Z"), hold = null;
  const Clock = class extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } };
  const page = createPage({}, { Response, setTimeout() {}, Date: Clock, addEventListener: (type, fn) => { if (type === "agentnave:demo") hold = fn; }, location: new URL("http://localhost/preview.html?mock&demo") });
  page.context.window.fetch = page.context.fetch;
  page.load("mock.js");
  const begin = now, look = async (second) => { now = begin + second * 1000; return (await page.context.window.fetch("/app/chats/swarm-office")).json(); };
  const team = (c) => c.desks.filter((d) => d.swarm?.lead === "ui");
  assert.deepEqual((await look(0)).desks, []);
  const steps = { 9: await look(9), 22: await look(22), 29: await look(29), 35: await look(35), 44: await look(44), 55: await look(55) };
  assert.equal(steps[9].desks.filter((d) => !d.swarm?.lead).length, 5, "five direct reports");
  assert.equal(steps[22].desks.find((d) => d.key === "palette").swarm.asking, 1);
  assert.deepEqual([steps[29].desks.find((d) => d.key === "palette").swarm.asking, steps[29].desks.find((d) => d.key === "review").status], [0, "failed"]);
  assert.equal(team(steps[35]).length, 10, "more than the canvas has faces for");
  assert.equal(steps[44].rooms[0].status, "running");
  assert.ok(steps[55].desks.every((d) => d.status !== "running"));
  for (const c of Object.values(steps)) assert.equal(new Set(c.messages.map((m) => m.id)).size, c.messages.length);
  // The next round begins anew, with messages the page has not seen.
  const next = await look(69), seen = new Set(steps[9].messages.map((m) => m.id));
  assert.ok(next.messages.length && next.messages.every((m) => !seen.has(m.id)));
  hold({ detail: { paused: true } });
  assert.equal((await look(95)).desks.length, next.desks.length, "held, it stays where it is");
  hold({ detail: { paused: false } });
  assert.ok((await look(110)).desks.length > next.desks.length);
});

test("role labels follow the language and the worker's current assignment", () => {
  const o = office();
  const pro = { ...worker("pro", "idle"), bot: "artist", access: "read" };
  const reviewer = worker("audit", "idle", { review: true });
  o.draw(chat([lead(), pro, reviewer]), true); // in linear they are read out: chat-linear.test.cjs
  const tag = (who, name) => o.desk(who).querySelector(".desk-tags .tag-" + name);
  for (const [who, name, label] of [
    ["lead", "role", "组长"], ["pro", "specialist", "专业"], ["pro", "access", "只读"], ["audit", "review", "评审"],
  ]) {
    assert.equal(tag(who, name).hidden, false);
    assert.equal(tag(who, name).textContent, label);
  }
  o.document.documentElement.lang = "en";
  o.draw();
  assert.equal(tag("pro", "specialist").textContent, "Specialist");
  assert.equal(tag("audit", "review").textContent, "Review");
  assert.equal(o.desk("audit").querySelector(".worker-badge").textContent, "Review");
  o.draw(chat([lead(), pro, worker("audit", "idle")]));
  assert.equal(o.desk("audit").querySelector(".worker-badge"), null);
  assert.equal(tag("audit", "review").hidden, true);
});

test("a finished face follows replacement and restoration of its character set", async () => {
  const routes = { "/app/characters": {} };
  const o = office(routes);
  const { context } = o.page;
  context.window.Avatars = { family: () => "gpt", custom: () => false };
  context.ART = { ...context.ART, head: context.AN.art.head, roundHead: context.AN.art.roundHead };
  context.deskChar = d => context.AN.art.character(d.provider, d.model);
  const face = () => o.desk("w1").querySelector(".finished-face").children[0].dataset.char;
  o.draw(chat(team()), true);
  const original = face();
  for (const version of ["1", "2", null]) {
    routes["/app/characters"] = version ? { gpt: version } : {};
    await context.AN.art.charactersChanged();
    o.draw();
    assert.equal(face(), version ? "@gpt@" + version : original);
  }
});

test("a member sitting in a meeting still reads as in the meeting", () => {
  const o = office();
  const seated = { ...lead(), room: "r", activities: [{ kind: "meeting", room: "r", seat: "s", status: "running" }] };
  o.draw(chat([worker("w", "running"), seated], { rooms: [{ id: "r", title: "评审", status: "running", seats: [{ seat: "s", desk: "lead" }], round: null }] }), true);
  assert.equal(o.state.deskRecs.get("lead").say.textContent, "");
  assert.match(o.desk("lead").getAttribute("aria-label"), /在会议室「评审」/);
  assert.equal(o.desk("lead").classList.contains("away"), true);
  assert.equal(o.el.rooms.children.length, 1);
});

test("several questions from one desk count as that one desk, from the office's own answer", () => {
  const o = office();
  // The payload data/tests/swarm.rs holds the App to.
  o.draw(chat(require("./fixtures/swarm-questions.json")), true);
  const ask = o.pods()[0].querySelector(".pod-ask");
  assert.deepEqual([ask.textContent, ask.getAttribute("title")], ["1", "1 个待答复"]);
  assert.equal(ask.getAttribute("aria-label"), "1 个工位待答复，查看");
  assert.equal(o.pods()[0].querySelector(".pod-tally").textContent, "1 进行中");
  for (let press = 0; press < 2; press++) {
    ask.click();
    assert.equal(o.state.drawer.key, "thread:asks", "the one desk, however often it is pressed");
  }
});

test("the number at work is the same people wherever it is told: whoever waits for an answer is not at work, a seat is while it answers", () => {
  const o = office(), seat = (key, status) => desk(key, status === "running" ? "running" : "idle", null, { room: "r", activities: status && [{ kind: "meeting", room: "r", seat: key, status }] });
  const people = [lead("running"), worker("run", "running"), worker("ask", "running", { asking: 1 }), worker("end", "idle"), desk("solo", "pending"), seat("s1", "running"), seat("s2", "review"), seat("s3", null)];
  o.draw(chat(people, { rooms: [{ id: "r", status: "running", title: "讨论", seats: ["s1", "s2", "s3"].map((key) => ({ seat: key, desk: key })) }] }), true);
  const { context } = o.page, n = { ...context.counts(o.state.chat || context.state.ctx.c, context.state.ctx) };
  assert.deepEqual([n.running, n.asking], [4, 1]);
});

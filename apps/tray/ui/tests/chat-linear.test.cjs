"use strict";
// The linear view: who is in the list and in which order, what a row says in either language and to a screen reader, and that
// nothing moves while people start and stop. Driven through the real chat-office.js, chat-swarm.js and chat-linear.js.
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { office, desk, lead, worker, chat } = require("./helpers/office.cjs");

const MIN = 60e3, ago = (minutes) => new Date(Date.now() - minutes * MIN).toISOString();
const read = (name) => readFileSync(`${__dirname}/../${name}`, "utf8").replace(/\r\n/g, "\n");
// Someone who joined so many minutes ago and was last active so many minutes ago.
const since = (one, joined, active = joined) => ({ ...one, first_seen: ago(joined), last_active: ago(active), last_prompted: ago(active) });
const meeting = (id, status = "idle", active = 5, extra = {}) => ({ id, title: `会 ${id}`, status, shown: false, seats: [], round: { number: 2, order: "parallel", status: status === "running" ? "running" : "finished" }, pending_review: 0, last_active: ago(active), ...extra });

// The page in linear. What it stores goes to `store`; the clock for what is put off is the test's.
function linear({ store = {}, lang } = {}) {
  const late = [], o = office({}, { store, later: (fn) => late.push(fn) }), { context } = o.page;
  if (lang) o.document.documentElement.lang = lang;
  o.el.floor.dataset.layout = "linear";
  const root = o.document.getElementById("roster"), view = o.page.run("Linear");
  const sections = () => root.children.filter((n) => n.tagName === "SECTION" && !n.hidden);
  const row = (key) => root.querySelectorAll(".ln").find((n) => n.dataset.key === key), fold = (key) => row(key).querySelector(".ln-fold");
  const keys = (title) => sections().find((n) => n.children[0].textContent === title)?.querySelectorAll(".ln").map((n) => n.dataset.key) ?? null;
  const earlier = () => root.querySelectorAll(".ln-h");
  return { ...o, context, store, root, view, sections, row, fold, keys, earlier,
    people: () => keys(lang === "en" ? "Workers" : "员工"), rooms: () => keys(lang === "en" ? "Meetings" : "会议"),
    how: (key) => row(key).querySelector(".ln-how").textContent, read: (key) => row(key).querySelector(".ln-go").getAttribute("aria-label"),
    later: () => { for (const fn of late.splice(0)) fn(); } };
}

test("the supervisor heads the page, whoever answers to them is one list of one kind of row, and meetings are a list of their own", () => {
  const o = linear();
  o.context.window.Avatars = { family: () => "gpt", custom: () => false, create: () => o.document.createElement("img") };
  const seats = [desk("s1", "idle", null, { room: "r" }), desk("s2", "idle", null, { room: "r" })];
  const people = [since(desk("solo"), 30), since(lead(), 20), since(worker("w1", "idle"), 19), since(worker("w2", "running"), 18), since(desk("late", "running"), 10), ...seats];
  o.draw(chat(people, { rooms: [meeting("r", "idle", 5, { seats: seats.map((d) => ({ seat: d.key, desk: d.key })) })] }), true);
  const [boss, ...rest] = o.root.children;
  assert.deepEqual([boss.className, boss.querySelector("small").textContent, rest.map((n) => n.tagName)], ["ln boss sel", "主管", ["SECTION", "SECTION"]]);
  assert.equal(boss.querySelector(".model-logo"), null, "the supervisor has the mark of their app");
  assert.deepEqual(o.sections().map((n) => [n.children[0].textContent, n.getAttribute("aria-labelledby") === n.children[0].getAttribute("id")]), [["员工", true], ["会议", true]]);
  assert.deepEqual([o.people(), o.rooms()], [["solo", "lead", "late"], ["room:r"]], "leads and direct reports as they joined; members and seats have no row");
  const shape = (key) => o.row(key).children.map((n) => n.className);
  for (const key of ["lead", "late", "room:r"]) assert.deepEqual(shape(key), shape("solo"), `${key} has the same columns`);
  assert.deepEqual(shape("solo"), ["ln-go", "ln-logo", "ln-name", "ln-side", "ln-how"]);
  for (const key of ["solo", "lead", "late"]) assert.equal(o.row(key).querySelectorAll(".ln-logo .model-logo").length, 1, key);
  assert.deepEqual([o.row("room:r").querySelector(".ln-name small").textContent, o.row("room:r").querySelectorAll(".ln-side .model-logo").length], ["2 人 · 2 轮", 2], "a meeting has its people where the others have their model");
  // "Lead" is said of leads alone; one who has called nobody has nothing to open.
  assert.deepEqual([o.fold("lead").textContent, o.fold("lead").hidden, o.fold("solo").hidden], ["组长 · 2 人", false, true]);
  o.draw(chat([since(lead(), 20), since(desk("solo"), 30)]));
  assert.deepEqual([o.fold("lead").hidden, o.row("lead").querySelector(".ln-name small").textContent, o.row("solo").querySelector(".ln-name small").textContent], [true, "组长", ""]);
  assert.equal(o.rooms(), null, "without a meeting there is no list of them");
  // Nothing of the canvas is drawn beside it.
  assert.deepEqual([o.el.boss.children.length, o.el.desks.children.length, o.root.querySelectorAll(".desk, .pod, .gear, .scene").length], [0, 0, 0]);
  // Every row leads to its conversation.
  for (const [key, scope] of [["solo", { kind: "desk", key: "solo" }], ["lead", { kind: "desk", key: "lead" }]]) {
    o.row(key).querySelector(".ln-go").click();
    assert.deepEqual([{ ...o.state.drawer }, o.row(key).classList.contains("sel")], [scope, true]);
  }
});

const STATES = [
  // what the data says, [what stands at the end of the row in Chinese, in English], [what is read out, where that is more], has it a dot
  ["at work", desk("x", "running"), 9, ["工作中 9 分钟", "Working 9m"], null, true],
  ["for hours", desk("x", "running"), 80, ["工作中 1 小时 20 分", "Working 1h 20m"], null, true],
  ["for days", desk("x", "running"), 51 * 60, ["工作中 2 天 3 小时", "Working 2d 3h"], null, true],
  ["just begun", desk("x", "running"), 0, ["刚开始工作", "Just started"], null, true],
  ["queued", desk("x", "pending"), 3, ["排队中", "Queued"]],
  ["done", desk("x"), 13, ["13 分钟前", "13m ago"], ["已完成，13 分钟前", "Done, 13m ago"]],
  ["just done", desk("x"), 0, ["刚结束", "Just ended"], ["已完成，刚刚", "Done, just now"]],
  ["failed", desk("x", "failed"), 13, ["没成功 · 13 分钟前", "Didn’t succeed · 13m ago"]],
  ["unknown", desk("x", "unknown"), 13, ["结果未知 · 13 分钟前", "Result unknown · 13m ago"]],
  ["to review", desk("x", "review"), 13, ["等主管审阅 · 13 分钟前", "In review · 13m ago"]],
  ["asking", lead("running", { asking: 1 }), 2, ["等主管答复 · 2 分钟前", "Asked supervisor · 2m ago"]],
  ["blocked", lead("idle", { status: "blocked" }), 13, ["受阻 · 13 分钟前", "Blocked · 13m ago"]],
  ["cancelled", lead("idle", { status: "cancelled" }), 13, ["已取消 · 13 分钟前", "Cancelled · 13m ago"]],
  ["interrupted", lead("idle", { status: "interrupted" }), 13, ["结果未知 · 13 分钟前", "Result unknown · 13m ago"]],
];
test("how someone stands is one phrase at the end of the row: only who is at work has a dot, who is done has the time alone, and all of it is read out", () => {
  for (const [i, lang] of ["zh-CN", "en"].entries()) {
    const o = linear({ lang });
    for (const [what, one, minutes, said, full, dot = false] of STATES) {
      o.draw(chat([since({ ...one, key: "x" }, 5000, minutes)]), true);
      assert.equal(o.how("x"), said[i], what);
      assert.ok(o.read("x").includes((full || said)[i]), `${what}: ${o.read("x")}`);
      assert.equal(o.row("x").dataset.tone === "run", dot, what);
    }
    const talks = [["running", "running", {}, ["开会中 5 分钟", "In meeting 5m"], true], ["review", "review", { pending_review: 1 }, ["等主管审阅 · 5 分钟前", "In review · 5m ago"]], ["over", "idle", {}, ["5 分钟前", "5m ago"]],
      ["failed", "failed", {}, ["没成功 · 5 分钟前", "Didn’t succeed · 5m ago"]], ["between", "waiting", {}, ["等下一轮 · 5 分钟前", "Between rounds · 5m ago"]], ["new", "idle", { round: null }, ["还没开始", "Not started"]]];
    for (const [id, status, extra, said, dot = false] of talks) {
      o.draw(chat([], { rooms: [meeting(id, status, 5, extra)], messages: [{ kind: "prompt", thread: { kind: "room", id }, conversation: id, time: ago(5) }] }), true);
      assert.deepEqual([o.how(`room:${id}`), o.row(`room:${id}`).dataset.tone === "run"], [said[i], dot], id);
      if (id === "over") assert.ok(o.read("room:over").includes(["已结束，5 分钟前", "Ended, 5m ago"][i]), "a meeting that is over says so to a screen reader");
    }
  }
  const css = read("chat.css");
  assert.match(css, /\.ln-how i \{ display: none;/);
  assert.match(css, /\.ln\[data-tone="run"\] \.ln-how i \{ display: block; \}/);
  assert.match(css, /\.ln:is\(\[data-tone="done"\], \[data-tone="bad"\]\) \.ln-name > b \{ font-weight: var\(--fw-regular\); color: var\(--muted\); \}/, "nobody has to go by colour alone");
  assert.doesNotMatch(css.slice(css.indexOf("/* ---- linear:"), css.indexOf("/* ---- conversation column")), /--(ask|bad|warn|danger)\b/, "a question or a failure is the supervisor's to see to: words, no colour");
});

test("a team is told once: on its row what the members do, or beside the lead's name while the end of the row is the lead's own", () => {
  const o = linear(), say = (...people) => { o.draw(chat(people.map((d, i) => since(d, 60 - i, d.status === "running" ? 9 : 13))), true); return [o.how("lead"), o.fold("lead").textContent, o.fold("lead").getAttribute("aria-label")]; };
  const two = [worker("a", "running"), worker("b", "running")], over = worker("c", "idle"), asks = worker("d", "running", { asking: 1 });
  assert.deepEqual(say(lead(), ...two, over), ["2 名组员在工作", "组长 · 3 人", "职责 lead，3 位组员，2 人在工作，1 人已结束"]);
  assert.equal(o.row("lead").dataset.tone, "run");
  assert.deepEqual(say(lead("running"), ...two, over), ["工作中 9 分钟", "组长 · 3 人，2 人在工作", "职责 lead，3 位组员，2 人在工作，1 人已结束"]);
  assert.deepEqual(say(lead(), asks, over), ["1 名组员等答复", "组长 · 2 人", "职责 lead，2 位组员，1 人等答复，1 人已结束"]);
  assert.equal(o.row("lead").dataset.tone, "wait");
  assert.deepEqual(say(lead(), over), ["13 分钟前", "组长 · 1 人", "职责 lead，1 位组员，1 人已结束"]);
  // The time of a folded lead is the last of any of them; opened, everyone has their own.
  o.draw(chat([since(lead(), 60, 40), since(over, 50, 13)]), true);
  assert.equal(o.how("lead"), "13 分钟前");
  o.fold("lead").click();
  assert.deepEqual([o.how("lead"), o.how("c")], ["40 分钟前", "13 分钟前"]);
  o.draw(chat([since(lead(), 60, 40), since(worker("a", "running"), 50, 9), since(asks, 45, 2)]));
  assert.deepEqual([o.how("lead"), o.row("lead").dataset.tone, o.how("a"), o.how("d")], ["1 名组员在工作", "wait", "工作中 9 分钟", "等组长答复 · 2 分钟前"], "opened, the dots are the members'");
  // One and many, in English.
  const en = linear({ lang: "en" });
  en.draw(chat([since(lead(), 60), since(worker("a", "running"), 50)]), true);
  assert.deepEqual([en.how("lead"), en.fold("lead").textContent], ["1 member working", "Lead of 1"]);
  en.draw(chat([since(lead("running"), 60, 9), since(worker("a", "running"), 50), since(worker("b", "running"), 49)]));
  assert.deepEqual([en.how("lead"), en.fold("lead").textContent, en.fold("lead").getAttribute("aria-label")], ["Working 9m", "Lead of 2, 2 working", "职责 lead, 2 members, 2 working"]);
});

test("members are behind their lead's row; what the reader opened stays so across polls, a new session name and a reload", () => {
  const store = {}, o = linear({ store }), people = () => [since(lead(), 60), since(worker("late", "running"), 20), since(worker("early", "idle"), 40)];
  const members = () => o.root.querySelector(".ln-team")?.querySelectorAll(".ln").map((n) => n.dataset.key) ?? [];
  o.draw(chat(people()), true);
  assert.deepEqual([members(), o.fold("lead").getAttribute("aria-expanded")], [[], "false"]);
  o.fold("lead").focus();
  o.fold("lead").click();
  assert.deepEqual([members(), o.fold("lead").getAttribute("aria-expanded")], [["early", "late"], "true"], "in the order they joined");
  assert.equal(o.document.activeElement, o.fold("lead"));
  o.draw(chat(people()));
  assert.deepEqual(members(), ["early", "late"]);
  const node = o.row("lead");
  o.draw(chat(people().map((d) => (d.key === "lead" ? { ...d, key: "thread", aliases: ["lead"] } : { ...d, swarm: { ...d.swarm, lead: "thread" } }))));
  assert.deepEqual([members(), o.row("thread") === node], [["early", "late"], true], "its session has a name now: the same row");
  const again = linear({ store });
  again.draw(chat(people()), true);
  assert.equal(again.fold("lead").getAttribute("aria-expanded"), "true");
  again.fold("lead").click();
  assert.deepEqual(store, {}, "closed again, nothing is left behind");
  // Folded around whoever is read, the lead's row shows it.
  again.fold("lead").click();
  again.row("late").querySelector(".ln-go").click();
  again.fold("lead").click();
  assert.deepEqual([again.row("lead").classList.contains("holds"), again.state.drawer.key], [true, "late"]);
});

test("what is stored of the opened stays small: sixty of them, the longest ago goes first", () => {
  const store = {}, o = linear({ store }), teams = Array.from({ length: 70 }, (_, i) => [since(lead("running", {}, { key: `l${i}` }), 200 - i, 1), since({ ...worker(`w${i}`, "idle"), swarm: { lead: `l${i}`, status: "succeeded", asking: 0 } }, 100)]).flat();
  o.draw(chat(teams), true);
  for (let i = 0; i < 70; i++) o.fold(`l${i}`).click();
  assert.deepEqual(Object.keys(store), ["agentnave.office.linear.open"]);
  const kept = store["agentnave.office.linear.open"].split("\n");
  assert.deepEqual([kept.length, kept[0], kept.at(-1)], [60, "l10", "l69"]);
  assert.equal(o.fold("l0").getAttribute("aria-expanded"), "false", "the page goes by the same");
});

test("in the list are all who are at work or wait, whoever was within half an hour, and the latest up to six people and three meetings; the rest wait below", () => {
  const o = linear(), old = Array.from({ length: 9 }, (_, i) => since(desk(`old${i}`), 1000 - i, 100 + i * 10));
  o.draw(chat(old), true);
  assert.deepEqual(o.people(), ["old0", "old1", "old2", "old3", "old4", "old5"], "the six latest, as they joined");
  assert.equal(o.earlier()[0].textContent, "更早的 3 人");
  // At work, asking or queued: always, and past the limit.
  const busy = [...Array.from({ length: 7 }, (_, i) => since(desk(`run${i}`, "running"), 500 - i, 200)), since(desk("wait", "pending"), 400, 200), since(lead("running", { asking: 1 }), 390, 200)];
  o.draw(chat([...old, ...busy]), true);
  assert.deepEqual(o.people(), busy.map((d) => d.key));
  // A lead is at work as long as a member is, and was active when a member was.
  o.draw(chat([...old, since(lead(), 990, 900), since(worker("m", "running"), 980, 2)]), true);
  assert.ok(o.people().includes("lead"));
  // Near the limit nobody goes in and out: to be active once is to stay half an hour.
  const near = (minutes) => [...old.slice(0, 2), ...Array.from({ length: 8 }, (_, i) => since(desk(`n${i}`), 300 - i, minutes + i * 0.1))];
  o.draw(chat(near(20)), true);
  assert.equal(o.people().length, 8);
  o.draw(chat(near(31)), true);
  assert.deepEqual(o.people(), ["n0", "n1", "n2", "n3", "n4", "n5"]);
  // Below they are the latest first, with the members counted, and say how many the office did not list.
  o.draw(chat(old.slice(0, 6), { optimized: { count: 9, desks: [since(lead(), 2000, 700), since(worker("m", "idle"), 1990, 800), since(desk("far"), 3000, 600)] } }), true);
  assert.deepEqual([o.earlier()[0].textContent, o.earlier()[0].getAttribute("aria-expanded")], ["更早的 9 人", "false"]);
  o.earlier()[0].click();
  assert.deepEqual(o.people().slice(6), ["far", "lead"]);
  assert.equal(o.root.querySelector(".ln-note").textContent, "还有 6 人更早，没有列出");
  // Meetings have a limit of their own, in the order they were called.
  o.draw(chat([], { rooms: ["a", "b", "c", "d", "e"].map((id, i) => meeting(id, id === "b" ? "running" : "idle", 300 - i * 20)) }), true);
  assert.deepEqual([o.rooms(), o.earlier().map((n) => n.textContent)], [["room:b", "room:d", "room:e"], ["更早的 2 场"]]);
  assert.equal(o.people(), null);
});

test("whoever is read stays in sight until the reader goes on, and someone out of sight is brought out when they are to be read", () => {
  const o = linear(), crowd = (n) => Array.from({ length: n }, (_, i) => since(desk(`n${i}`), 900 - i, 40 + i));
  const late = since(desk("x"), 1000, 29), gone = since(desk("x"), 1000, 200), reveal = (scope) => { o.state.drawer = scope; o.view.reveal(scope, o.state.ctx); o.draw(); };
  o.draw(chat([late, ...crowd(6)]), true);
  o.row("x").querySelector(".ln-go").click();
  o.draw(chat([gone, ...crowd(6)]));
  assert.ok(o.people().includes("x"), "past the limit, but being read");
  o.row("n0").querySelector(".ln-go").click();
  assert.equal(o.people().includes("x"), false);
  reveal({ kind: "channel", lead: null, key: "x" });
  assert.deepEqual([o.earlier()[0].getAttribute("aria-expanded"), o.view.find({ kind: "channel", key: "x" }) === o.row("x"), o.row("x").classList.contains("sel")], ["true", true, true]);
  // A member, from under a folded lead among the earlier; a meeting likewise.
  const rooms = ["a", "b", "c", "d"].map((id, i) => meeting(id, "idle", 300 - i));
  o.draw(chat([...crowd(6), since(lead(), 2000, 700), since(worker("m", "idle"), 1990, 800)], { rooms }), true);
  reveal({ kind: "channel", lead: "lead", key: "m" });
  assert.ok(o.row("m")?.classList.contains("sel"));
  assert.equal(o.row("room:a"), undefined);
  reveal({ kind: "room", id: "a" });
  assert.equal(o.view.find({ kind: "room", id: "a" }), o.row("room:a"));
  assert.ok(o.row("room:a").classList.contains("sel"));
});

// Two teams of four, four on their own and three meetings, each starting and stopping in a rhythm of its own.
const busyAt = (step, i) => (step + i * 3) % (5 + (i % 4)) < 3;
function floor(step, { extra = [] } = {}) {
  const say = (one, i, joined) => { const on = busyAt(step, i), bad = !on && (step + i) % 7 === 0, asking = on && one.swarm && (step + i) % 5 === 0;
    return since({ ...one, status: on ? "running" : bad ? "failed" : "idle", activities: on ? [{ kind: "private", status: "running" }] : [], ...(one.swarm && { swarm: { ...one.swarm, status: on ? "running" : bad ? "failed" : "succeeded", asking: Number(asking) } }) }, joined, on ? 0 : (i % 5) / 2); };
  const people = [lead("idle", {}, { key: "A" }), desk("s1"), lead("idle", {}, { key: "B" }), desk("s2"), desk("s3"), desk("s4"), ...["A", "B"].flatMap((of) => [1, 2, 3, 4].map((n) => ({ ...worker(`${of}${n}`, "idle"), swarm: { lead: of, status: "succeeded", asking: 0 } })))];
  const old = Array.from({ length: 8 }, (_, i) => since(desk(`old${i}`), 900 - i, 400 + i));
  const all = people.map((one, i) => say(one, i, 100 - i));
  // The service lists whoever was active last first.
  return chat([...all, ...extra].sort((a, b) => (step % 2 ? 1 : -1) * (a.key < b.key ? -1 : 1)), { optimized: { count: 8, desks: old }, rooms: ["a", "b", "c"].map((id, i) => meeting(id, busyAt(step, i + 20) ? "running" : "idle", (i * step) % 9)) });
}

test("people start and stop forty times and no row changes places, leaves or is taken out of the page; a newcomer comes in last, and a reload has the same order", () => {
  const o = linear();
  o.draw(floor(0), true);
  o.fold("A").click();
  o.fold("B").click();
  const order = () => o.root.querySelectorAll(".ln").map((n) => n.dataset.key), first = order(), nodes = o.root.querySelectorAll(".ln"), said = new Set();
  assert.deepEqual(first, [undefined, "A", "A1", "A2", "A3", "A4", "s1", "B", "B1", "B2", "B3", "B4", "s2", "s3", "s4", "room:a", "room:b", "room:c"]);
  for (let step = 1; step <= 40; step++) {
    o.draw(floor(step));
    assert.deepEqual(order(), first, `step ${step}`);
    assert.equal(o.moves.length, 0, `step ${step}: every row was patched where it is`);
    for (const key of first.slice(1)) said.add(o.row(key).dataset.tone);
  }
  assert.ok(o.root.querySelectorAll(".ln").every((n, i) => n === nodes[i]));
  assert.deepEqual([...said].sort(), ["bad", "done", "run", "wait"], "and it was not for want of something happening");
  o.draw(floor(41, { extra: [since(desk("new", "running"), 0)] }));
  assert.deepEqual(order().filter((key) => key !== "new"), first);
  assert.equal(o.people().at(-1), "new");
  const again = linear({ store: o.store });
  again.draw(floor(42, { extra: [since(desk("new", "running"), 1)] }), true);
  assert.deepEqual(again.root.querySelectorAll(".ln").map((n) => n.dataset.key), order());
});

test("with the pointer or the keyboard on the list nobody comes or goes; once it has left they do, and not under a click that is on its way", () => {
  const o = linear(), { root } = o, listed = () => o.people();
  const before = [since(desk("a"), 50, 29), ...Array.from({ length: 6 }, (_, i) => since(desk(`b${i}`), 40 - i, 1))], after = [since(desk("a"), 50, 90), ...before.slice(1), since(desk("new", "running"), 0)];
  const all = before.map((d) => d.key), then = [...all.slice(1), "new"];
  root.emit("pointerenter", { pointerType: "mouse" });
  o.draw(chat(before), true);
  root.emit("pointerenter", { pointerType: "mouse" });
  o.draw(chat(after));
  assert.deepEqual(listed(), all);
  root.emit("pointerleave");
  assert.deepEqual(listed(), all, "not at once");
  o.later();
  assert.deepEqual(listed(), then);
  // The keyboard likewise. A state is told all the same.
  o.draw(chat(before), true);
  o.row("b0").querySelector(".ln-go").focus();
  o.draw(chat(after.map((d) => (d.key === "b1" ? { ...d, status: "running", last_prompted: new Date().toISOString() } : d))));
  assert.deepEqual([listed(), o.how("b1")], [all, "刚开始工作"]);
  o.document.activeElement = o.document.body;
  root.emit("focusout");
  o.later();
  assert.deepEqual(listed(), then);
  // A finger leaves no pointer behind.
  o.draw(chat(before), true);
  root.emit("pointerenter", { pointerType: "touch" });
  o.draw(chat(after));
  assert.deepEqual(listed(), then);
});

test("whoever opens a team while on the list sees who is in it by now, and who has gone to another lead is not said to be the first one's", () => {
  const o = linear(), under = (key, leader, status = "idle") => ({ ...worker(key, status), swarm: { lead: leader, status: status === "idle" ? "succeeded" : status, asking: 0 } });
  const head = (key, joined) => since(lead("idle", {}, { key, role: `组 ${key}` }), joined), members = (key) => o.row(key).parentNode.querySelectorAll(".ln-team .ln").map((n) => n.dataset.key);
  const enter = () => o.root.emit("pointerenter", { pointerType: "mouse" }), leave = () => { o.root.emit("pointerleave"); o.later(); };
  // Folded: a member more, and one whose lead had none.
  o.draw(chat([head("A", 60), since(under("old", "A"), 50), head("B", 59)]), true);
  enter();
  o.draw(chat([head("A", 60), since(under("old", "A"), 50), since(under("new", "A", "running"), 1), head("B", 59), since(under("first", "B", "running"), 1)]));
  assert.deepEqual([o.fold("A").textContent, o.fold("B").textContent], ["组长 · 2 人", "组长 · 1 人"]);
  for (const key of ["A", "B"]) o.fold(key).click();
  assert.deepEqual([members("A"), members("B")], [["old", "new"], ["first"]]);
  // Opened, nobody comes under the pointer.
  o.draw(chat([head("A", 60), since(under("old", "A"), 50), since(under("new", "A", "running"), 1), since(under("later", "A", "running"), 0), head("B", 59), since(under("first", "B", "running"), 1)]));
  assert.deepEqual(members("A"), ["old", "new"]);
  leave();
  assert.deepEqual(members("A"), ["old", "new", "later"]);
  // Another lead has called one of them, or the supervisor has: they stay where they are read, and are told as they are.
  o.fold("B").click();
  enter();
  const moved = (own) => chat([head("A", 60), since(under("old", "A"), 50), since(own, 50), head("B", 59), since(under("first", "B"), 1)]);
  o.draw(moved(under("new", "B", "running")));
  assert.ok(members("A").includes("new"));
  assert.match(o.read("new"), /由 组 B 派出/);
  assert.doesNotMatch(o.read("new"), /由 组 A 派出/);
  o.fold("B").click();
  assert.deepEqual([members("A").includes("new"), members("B").includes("new")], [false, true], "that team opened, they are there, and nowhere twice");
  o.fold("B").click();
  assert.deepEqual([members("A"), members("B"), o.fold("A").textContent], [["old"], [], "组长 · 1 人"], "folded again, they do not go back");
  o.draw(moved(under("new", "B", "running")));
  assert.deepEqual(members("A"), ["old"], "nor with the next poll");
  o.fold("B").click();
  assert.deepEqual([members("A"), members("B").includes("new")], [["old"], true]);
  o.draw(moved({ ...desk("new", "running"), swarm: null }));
  assert.doesNotMatch(o.read("new"), /派出/, "the supervisor's own by now");
  // The same where the row they go to is above the one they were read in.
  leave();
  o.draw(moved(under("new", "B", "running")));
  o.fold("A").click();
  enter();
  o.draw(moved(under("new", "A", "running")));
  assert.deepEqual([members("A"), members("B").includes("new")], [[], true]);
  o.fold("A").click();
  assert.deepEqual([members("A").includes("new"), members("B").includes("new")], [true, false]);
  o.fold("A").click();
  assert.deepEqual([members("A"), members("B").includes("new")], [[], false]);
  o.fold("A").click();
  o.draw(moved({ ...desk("new", "running"), swarm: null }));
  leave();
  assert.deepEqual([o.people(), members("A"), members("B")].map((keys) => keys.filter((key) => key === "new").length), [1, 0, 0]);
});

test("a member who has yet to start is listed, but not said to be at work", () => {
  const o = linear(), say = (...people) => { o.draw(chat(people.map((d, i) => since(d, 60 - i, 9))), true); return [o.how("lead"), o.row("lead").dataset.tone, o.fold("lead").textContent, o.fold("lead").getAttribute("aria-label")]; };
  const over = worker("c", "idle"), queued = worker("q", "pending"), runs = worker("a", "running");
  assert.deepEqual(say(lead(), queued, over), ["1 名组员排队中", "wait", "组长 · 2 人", "职责 lead，2 位组员，1 人排队中，1 人已结束"]);
  o.fold("lead").click();
  assert.deepEqual([o.how("q"), o.row("q").dataset.tone], ["排队中", "wait"]);
  o.fold("lead").click();
  assert.deepEqual(say(lead(), queued, runs), ["1 名组员在工作", "run", "组长 · 2 人", "职责 lead，2 位组员，1 人在工作，1 人排队中"]);
  assert.deepEqual(say(lead("running"), queued, over).slice(2), ["组长 · 2 人", "职责 lead，2 位组员，1 人排队中，1 人已结束"]);
  const en = linear({ lang: "en" });
  en.draw(chat([since(lead(), 60), since(queued, 50)]), true);
  assert.deepEqual([en.how("lead"), en.fold("lead").getAttribute("aria-label")], ["1 member queued", "职责 lead, 1 member, 1 queued"]);
});

test("whoever waits for an answer has done so since they asked, and not since they were given the task", () => {
  const o = linear(), ask = (id, key, minutes, status = "pending") => ({ id, kind: "approval", desk: key, time: ago(minutes), text: "？", approval: { status } });
  const people = [since(lead("running", { asking: 1 }), 35), since(worker("m", "running", { asking: 1 }), 30), since(desk("solo", "running"), 40)];
  o.draw(chat(people, { messages: [ask("a", "lead", 20, "answered"), ask("b", "lead", 2), ask("c", "lead", 1), ask("d", "m", 4), ask("e", "solo", 3)] }), true);
  o.fold("lead").click();
  assert.deepEqual([o.how("lead"), o.how("m"), o.how("solo")], ["等主管答复 · 2 分钟前", "等组长答复 · 4 分钟前", "等主管答复 · 3 分钟前"]);
  assert.match(o.read("solo"), /等主管答复 · 3 分钟前/);
  // Where the question itself is not among what was sent, it is when they were last heard of.
  o.draw(chat(people.slice(0, 1)), true);
  assert.equal(o.how("lead"), "等主管答复 · 35 分钟前");
});

test("what a row leaves out is read out: model, CLI, account, what they may do, whose they are", () => {
  const o = linear(), account = { name: "Hotmail", clean: true };
  for (const [access, word] of [["read", "只读"], ["write", "可写"], [null, null], ["read", "只读"]]) {
    o.draw(chat([since(lead(), 60), since({ ...worker("m", "idle"), access, account, bot: "artist" }, 50), since({ ...worker("audit", "idle", { review: true }) }, 40), since(desk("solo", "idle", null, { brief: "核对扇形主题是否保存" }), 30), since(desk("plain", "idle", null, { role: "", brief: "核对设置页排版" }), 20)]), !o.row("lead"));
    if (o.fold("lead").getAttribute("aria-expanded") === "false") o.fold("lead").click();
    assert.match(o.read("m"), /Codex，Hotmail · 干净，专业员工，/);
    assert.match(o.read("m"), /由 职责 lead 派出/);
    for (const one of ["只读", "可写"]) assert.equal(o.read("m").includes(one), one === word, `${access}: ${one}`);
    assert.doesNotMatch(o.row("m").textContent, /Hotmail|干净|只读|可写|专业/);
    assert.match(o.read("audit"), /评审/);
    assert.doesNotMatch(o.read("solo"), /只读|可写|派出|专业|评审/);
    assert.match(o.read("lead"), /^职责 lead，组长，/);
    // What they are to do, where their name does not say it.
    assert.match(o.read("solo"), /^职责 solo，任务 核对扇形主题是否保存，/);
    assert.match(o.read("plain"), /^核对设置页排版，/);
    assert.doesNotMatch(o.read("plain") + o.read("lead"), /任务/);
  }
  o.document.documentElement.lang = "en";
  o.draw();
  assert.match(o.read("m"), /Specialist, .*Read-only, Dispatched by 职责 lead, /);
  assert.equal(o.sections()[0].children[0].textContent, "Workers", "another language is there with the next drawing");
});

test("a theme changes nothing of it, nothing in it moves by itself, and it has no style attribute for the tray to throw away", () => {
  const o = linear(), root = o.document.documentElement;
  const seen = () => o.root.querySelectorAll("*").map((n) => [n.tagName, n.className, JSON.stringify(n.attributes), n.children.length ? "" : n.textContent]);
  o.draw(floor(3), true);
  const plain = seen(), sign = () => o.page.run('OfficeLook.sign(document.createElement("i"), "run", true)');
  const dot = sign();
  for (const theme of ["tide", "clockwork"]) {
    root.dataset.officeTheme = theme;
    o.draw(floor(3), true);
    assert.deepEqual(seen(), plain, theme);
    assert.deepEqual([sign().children.map((n) => JSON.stringify(n.attributes)), sign().hasAttribute("data-live")], [dot.children.map((n) => JSON.stringify(n.attributes)), false], `${theme}: nor the signs beside it`);
  }
  o.el.floor.dataset.layout = "orbit";
  assert.equal(sign().hasAttribute("data-live"), true, "on the canvas they turn");
  const css = read("chat.css"), part = css.slice(css.indexOf("/* ---- linear:"), css.indexOf("/* ---- conversation column"));
  assert.ok(part.length > 1000);
  assert.doesNotMatch(part, /animation|transition|data-office-theme/);
  for (const file of ["office-look.css"]) assert.doesNotMatch(read(file), /\.ln\b|\.roster\b|data-layout="linear"/, file);
  assert.doesNotMatch(read("chat-linear.js"), /style=|setAttribute\("style"|\.style\b/);
  assert.equal(o.root.querySelectorAll("*").filter((n) => n.hasAttribute("style")).length, 0);
});

test("the marks of every family fit their box and look equally large at each of its sizes", () => {
  const css = read("chat.css"), base = Number(/\.roster \.model-logo > \.avatar \{ --logo-inset: ([\d.]+)%;/.exec(css)[1]) / 100;
  const mono = /\.roster \.model-logo > \.avatar\[data-mono\] \{ --logo-inset: ([\d.]+)%; transform: scale\(([\d.]+)\);/.exec(css).slice(1).map(Number);
  assert.match(css, /\.roster \.model-logo, \.roster \.model-logo > :is\(\.avatar, img\) \{ width: var\(--logo-box\); height: var\(--logo-box\);/);
  const sizes = [/\.ln \{ --logo-box: (\d+)px;/, /\.ln-team \.ln \{ --logo-box: (\d+)px; \}/, /\.ln-faces \{ --logo-box: (\d+)px;/].map((one) => Number(one.exec(css)[1]));
  assert.deepEqual(sizes, [24, 20, 16]);
  for (const [family, flat] of Object.entries({ claude: 0, gpt: 1, gemini: 0, grok: 1, deepseek: 0, glm: 1, qwen: 0, kimi: 1, minimax: 0, hunyuan: 0, doubao: 0, muse: 0 })) {
    const own = new RegExp(`\\.roster \\.model-logo > \\.avatar(?:\\[data-mono\\])?\\[data-family="${family}"\\] \\{ --logo-inset: ([\\d.]+)%;`).exec(css);
    const inset = own ? Number(own[1]) / 100 : flat ? mono[0] / 100 : base;
    assert.ok(inset > 0 && inset < 0.35, `${family}: inset ${inset} stays strictly inside the box`);
    for (const box of sizes) assert.ok(box * (flat ? mono[1] : 1) * (1 - 2 * inset) < box, `${family} at ${box}`);
  }
});

test("from one view to the other and back: each leaves nothing behind, and who is read stays", () => {
  const o = linear();
  o.draw(chat([since(lead(), 60), since(worker("m", "running"), 50), since(desk("solo"), 40)], { rooms: [meeting("r")] }), true);
  o.row("solo").querySelector(".ln-go").click();
  for (let i = 0; i < 2; i++) {
    o.el.floor.dataset.layout = "orbit";
    o.draw();
    assert.deepEqual([o.root.children.length, o.pods().length, o.state.drawer.key], [0, 1, "solo"]);
    assert.ok(o.el.boss.children.length);
    o.el.floor.dataset.layout = "linear";
    o.draw();
    assert.deepEqual([o.el.boss.children.length, o.el.desks.children.length, o.people(), o.state.drawer.key], [0, 0, ["lead", "solo"], "solo"]);
    assert.ok(o.row("solo").classList.contains("sel"));
  }
  const css = read("chat.css");
  assert.match(css, /\.floor\[data-layout="linear"\] > :not\(\.roster\), \.floor:not\(\[data-layout="linear"\]\) > \.roster \{ display: none; \}/);
});

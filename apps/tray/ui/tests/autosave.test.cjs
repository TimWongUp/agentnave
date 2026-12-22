const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

// The page's one runner with made-up sections: each has a value on the page and one on disk.
function runner(...names) {
  const notices = [], sent = [], redraws = [];
  const context = vm.createContext({ AN: { settings: {
    L: (zh) => zh, showNotice: (text, bad) => notices.push([text, bad]), updateControls() {},
    redrawOrchestration: () => redraws.push("page"), renderRules: () => redraws.push("rules"),
  } } });
  vm.runInContext(readFileSync(`${__dirname}/../autosave.js`, "utf8"), context);
  const S = context.AN.settings;
  const parts = Object.fromEntries(names.map((name) => {
    const part = { shown: 0, disk: 0, replies: [], typed: false };
    S.addSaveSection({
      name, label: name, get typed() { return part.typed; },
      due: () => part.shown !== part.disk, draft: () => [part.shown], revert: () => { part.shown = part.disk; },
      save: async () => {
        const value = part.shown;
        sent.push(`${name}=${value}`);
        const reply = await part.replies.shift()?.();
        if (reply?.status) throw Object.assign(new Error(reply.message), { status: reply.status });
        part.disk = value;
        return reply || {};
      },
    });
    return [name, part];
  }));
  const edit = (name, value) => { parts[name].shown = value; return S.autoSave(); };
  return { S, parts, edit, sent, notices, redraws };
}
const held = () => {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  return [() => wait, release];
};

test("sections save one at a time in the page's order, and an edit made meanwhile gets the next pass", async () => {
  const { S, parts, edit, sent, notices } = runner("orchestration", "seats");
  const [wait, release] = held();
  parts.seats.replies.push(wait);
  parts.orchestration.shown = 1;
  const saving = edit("seats", 1);
  assert.deepEqual(sent, ["seats=1"], "the table goes first and alone");
  void edit("seats", 2);
  void edit("seats", 0); // Back to what the disk still held when the save began.
  release();
  await saving;
  assert.deepEqual(sent, ["seats=1", "orchestration=1", "seats=0"]);
  assert.equal(parts.seats.disk, 0, "the last edit is what stays on disk");
  assert.equal(S.savingNow(), null);
  assert.deepEqual(notices, [["设置已保存", false]]);
});

test("a failed save goes back to what is saved, unless a later edit came in", async () => {
  const { parts, edit, sent, notices, redraws } = runner("seats");
  parts.seats.replies.push(() => ({ status: 500, message: "磁盘已满" }));
  await edit("seats", 1);
  assert.equal(parts.seats.shown, 0);
  assert.deepEqual(notices.at(-1), ["seats：磁盘已满", true]);
  assert.deepEqual(redraws, ["page"]);

  const [wait, release] = held();
  parts.seats.replies.push(async () => { await wait; return { status: 500, message: "磁盘已满" }; });
  const saving = edit("seats", 1);
  void edit("seats", 2);
  release();
  await saving;
  assert.deepEqual(sent, ["seats=1", "seats=1", "seats=2"]);
  assert.equal(parts.seats.disk, 2);
  assert.deepEqual(notices.at(-1), ["设置已保存", false], "the failure was made good by the later edit");
});

test("a refused value stays where it was typed with its reason, and is not sent again until edited", async () => {
  const { S, parts, edit, sent } = runner("seats", "orchestration");
  parts.seats.typed = true;
  parts.seats.replies.push(() => ({ status: 400, message: "名称太长" }));
  await edit("seats", 1);
  assert.equal(parts.seats.shown, 1);
  assert.equal(S.refusedSave("seats"), "名称太长");
  await edit("orchestration", 1);
  assert.deepEqual(sent, ["seats=1", "orchestration=1"], "another part still saves");
  void edit("seats", 2);
  assert.equal(S.refusedSave("seats"), null);
  await S.savingNow();
  assert.equal(parts.seats.disk, 2);
});

test("rules files that could not be written are told although the choice is saved", async () => {
  const { parts, edit, notices } = runner("orchestration");
  parts.orchestration.replies.push(() => ({ failures: [{ path: "/a/CLAUDE.md", error: "只读" }] }));
  await edit("orchestration", 1);
  assert.equal(parts.orchestration.shown, 1);
  assert.deepEqual(notices, [["已保存，但 /a/CLAUDE.md（只读） 未能写入", true]]);
});

test("a section left incomplete while an earlier one was saved is not sent", async () => {
  const { S, parts, edit, sent } = runner("review", "model");
  const [wait, release] = held();
  parts.review.replies.push(wait);
  parts.model.shown = 1;
  const saving = edit("review", 1);
  parts.model.shown = 0;
  release();
  assert.equal(await saving, true);
  assert.deepEqual(sent, ["review=1"]);
  parts.review.replies.push(() => ({ status: 500, message: "磁盘已满" }));
  assert.equal(await edit("review", 2), false, "whoever waits for the save learns that it failed");
  assert.equal(S.savingNow(), null);
});

test("a read waits for the save under way and is taken again when one began meanwhile", async () => {
  const { S, parts, edit } = runner("seats");
  const [wait, release] = held();
  parts.seats.replies.push(wait);
  void edit("seats", 1);
  const reads = [];
  const late = S.readSettled(async () => { reads.push(parts.seats.disk); return parts.seats.disk; });
  await new Promise(setImmediate);
  assert.deepEqual(reads, []);
  release();
  assert.equal(await late, 1);

  const answer = await S.readSettled(async () => {
    const seen = parts.seats.disk;
    if (seen === 1) await edit("seats", 2);
    return seen;
  });
  assert.equal(answer, 2);
});

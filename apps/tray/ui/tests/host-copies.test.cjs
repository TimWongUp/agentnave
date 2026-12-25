const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

function load() {
  const context = vm.createContext({
    AN: { h: (tag, attrs, ...kids) => ({ tag, attrs, kids }), L: (zh) => zh, post: async () => ({}) },
  });
  vm.runInContext(readFileSync(`${__dirname}/../host-copies.js`, "utf8"), context);
  return context.AN.hostCopies;
}

const copy = { kind: "cli", pid: 4210, since: 1_700_000_000_000, cwd: "D:/Code/agentnave", terminal: "PowerShell" };

test("only hosts that can end sessions offer the action", () => {
  const { cliCopyAction } = load();
  assert.equal(cliCopyAction({ cli_copy_stop: true, reopen: { cli: "重开" } }, copy)[0], "结束");
  assert.equal(cliCopyAction({ cli_copy_stop: false, reopen: { cli: "重开" } }, copy), null);
  assert.equal(cliCopyAction({}, copy), null);
});

test("ending a session names the window and working directory", () => {
  const { cliCopyAction } = load();
  const [, , , consequence] = cliCopyAction({ cli_copy_stop: true, reopen: { cli: "重开" } }, copy);
  assert.match(consequence, /PowerShell/);
  assert.match(consequence, /D:\/Code\/agentnave/);
});

test("Windows user paths are shortened to ~ in both copy action text and cwd display", () => {
  const { cliCopyAction, cliCopyCwd } = load();
  const winCopy = { ...copy, cwd: "C:\\Users\\Tim\\repo" };
  const [, , , consequence] = cliCopyAction({ cli_copy_stop: true, reopen: { cli: "重开" } }, winCopy);
  assert.match(consequence, /~\\repo/);
  assert.doesNotMatch(consequence, /C:\\Users\\Tim/);
  const cwdNode = cliCopyCwd(winCopy);
  assert.equal(cwdNode.kids[0].attrs.title, "C:\\Users\\Tim\\repo");
  assert.equal(cwdNode.kids[0].kids[0], "~\\repo");
});

const test = require("node:test");
const assert = require("node:assert/strict");
const { common } = require("./helpers/common.cjs");

test("boss and employees are required, Bots optional, each with its one-line note", () => {
  for (const [english, tags] of [[false, ["必选", "必选", "可选"]], [true, ["Required", "Required", "Optional"]]]) {
    const { ROLES, roleTag } = common(english);
    assert.deepEqual(Object.keys(ROLES), ["boss", "employee", "bot"]);
    assert.deepEqual(Object.keys(ROLES).map((key) => roleTag(key).textContent), tags);
    assert.deepEqual(Object.values(ROLES).map((role) => role.required), [true, true, false]);
    for (const role of Object.values(ROLES)) assert.ok(role.note.length > 10);
  }
});
